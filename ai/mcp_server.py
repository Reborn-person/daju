"""官方 MCP stdio 服务端入口：python -m ai.mcp_server [--db PATH] [--mode read|preview|write]

- stdout 严格只输出 MCP JSON-RPC 协议（stdio_server 内部强制 UTF-8 编码，支持中文）。
- 授权模式（--mode）只能由操作者在启动时配置，模型无法通过工具参数提权。
- 写工具 request_id 必填且透传给业务层做幂等（source='mcp'）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from .tools import MODES, TOOL_SPECS, ToolDispatcher

SERVER_NAME = "daju-inventory-mcp"
SERVER_VERSION = "1.1.0"


def default_db_path() -> str:
    """优先环境变量 DAJU_DB，否则项目根/data/inventory.sqlite3。"""
    env_db = os.environ.get("DAJU_DB")
    if env_db and env_db.strip():
        return env_db.strip()
    root = Path(__file__).resolve().parent.parent
    return str(root / "data" / "inventory.sqlite3")


def build_instructions(mode: str) -> str:
    if mode not in MODES:
        raise ValueError(f"无效 mode: {mode!r}，必须为 {MODES} 之一")
    mode_desc = {
        "read": "当前为只读模式(read)：只允许查询工具，所有写操作（含建档、购销、调拨、盘点、退货、仓库档案保存）都会被拒绝。",
        "preview": "当前为预演模式(preview)：所有写操作自动以整单 dry_run 预演执行，整单回滚、不累积库存、不真正落账。",
        "write": "当前为记账模式(write)：写操作会真实过账改变库存或档案；同一业务指令重试必须沿用同一个 request_id（<=128字符）。",
    }[mode]
    tool_names = "、".join(sorted(TOOL_SPECS))
    return (
        f"大橘进销存 MCP 服务（当前已注册工具：{tool_names}）。\n"
        "核心工具：商品查询 list_products、库存查询 get_stock（带 warehouse_id/location_id 时查范围库存并标明 global_stock）、"
        "商品建档 create_product、采购 purchase、销售 sale（支持旧单行字段或多行 lines，互斥不能混传）；"
        "仓库与库位 list_warehouses、save_warehouse、get_warehouse_map、get_location_stock、list_warehouse_movements；"
        "仓库作业 transfer_stock（调拨/同仓移位，全局库存不变、源位减目标位加、整单原子）、stocktake（盘点，expected_revision 来自 get_location_stock，禁止猜版本）、"
        "return_goods（sale_return 销退入库 / purchase_return 采退出库，关联 ref_document_id）；"
        "单据追溯 list_documents / get_document（kind 支持 purchase/sale/transfer/stocktake/sale_return/purchase_return）、流水查询 list_movements。\n"
        "金额单位一律为人民币分（unit_price_cents、total_cents 为整数分，1元=100分，调拨/盘点金额为0分）；"
        "交易行 quantity 按交易单位 unit，基础库存、库位余额、盘点 counted_quantity 与流水 delta 按商品基础单位。\n"
        "sku 与 name 必须且只能传一个，精确匹配；partner_id 与自由文本 partner 互斥；"
        "跨仓找货可能返回多个库位，不要自动替用户挑库位扣货，也不要把调拨拆成采购和销售两笔。\n"
        "空值、同名歧义、缺少价格、缺少仓位或缺少 expected_revision 时不要猜，先调用只读工具查询或向用户确认。\n"
        "写操作必须提供非空且不超过 128 字符的 request_id（同一业务指令重试沿用同一 request_id），可选 dry_run=true 只能进一步降权为预演。"
        "模型不能批准特批、不能操作打印任务、不能执行 SQL 或文件操作。\n"
        + mode_desc
    )


def build_server(
    db_path: str | os.PathLike[str] | None = None,
    *,
    mode: str = "read",
    service: Any | None = None,
) -> Server:
    """构建低层 MCP Server 实例；service 可注入用于测试，默认延迟加载 InventoryService。"""
    if mode not in MODES:
        raise ValueError(f"无效 mode: {mode!r}，必须为 {MODES} 之一")
    if service is None:
        from inventory.service import InventoryService  # 延迟导入，便于独立测试

        resolved_db = str(db_path) if db_path else default_db_path()
        service = InventoryService(resolved_db)

    dispatcher = ToolDispatcher(service, mode=mode, source="mcp")
    server: Server = Server(SERVER_NAME, version=SERVER_VERSION, instructions=build_instructions(mode))

    @server.list_tools()
    async def _list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name=spec.name,
                description=spec.description,
                inputSchema=spec.input_schema,
                annotations=types.ToolAnnotations(**spec.annotations),
            )
            for spec in TOOL_SPECS.values()
        ]

    @server.call_tool(validate_input=False)
    async def _call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        # 统一走 ToolDispatcher 校验，保证错误结构一致（VALIDATION 错误也带结构化 error）
        envelope = await asyncio.to_thread(dispatcher.call, name, arguments or {})
        text = json.dumps(envelope, ensure_ascii=False)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)],
            structuredContent=envelope,
            isError=not bool(envelope.get("ok")),
        )

    return server


async def _serve(db_path: str, mode: str) -> None:
    server = build_server(db_path, mode=mode)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main(argv: list[str] | None = None, *, service: Any | None = None) -> None:
    parser = argparse.ArgumentParser(description="大橘进销存 MCP stdio 服务")
    parser.add_argument("--db", default=None, help="SQLite 数据库路径（默认取环境变量 DAJU_DB 或 项目根/data/inventory.sqlite3）")
    parser.add_argument("--mode", choices=list(MODES), default="read", help="授权模式（默认 read，仅操作者可配置）")
    args = parser.parse_args(argv)
    db_path = args.db or default_db_path()

    if service is not None:
        # 测试/脚本注入 service 的分支
        async def _run_injected() -> None:
            server = build_server(db_path, mode=args.mode, service=service)
            async with stdio_server() as (r, w):
                await server.run(r, w, server.create_initialization_options())

        asyncio.run(_run_injected())
        return

    asyncio.run(_serve(db_path, args.mode))


if __name__ == "__main__":
    main()

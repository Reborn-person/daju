"""AI 工具注册、JSON Schema 与统一调度（MCP 与 Chat 共用）。

约定：
- 只暴露商品、库存、仓库/库位、采购、销售、调拨、盘点、退货、单据、流水等业务工具，绝不暴露文件或任意 SQL 工具。
- 可选模块（inventory.trade.integration / inventory.printing.integration）的 tool_specs() 可汇入 TOOL_SPECS；
  模块不存在按未接入处理，模块内部导入错误必须显式报错，不静默吞掉。
- mode 由操作者/宿主决定：read 禁止写，preview 将写转为 dry_run（整单预演、回滚不累积），write 才允许真实过账。
- 工具参数中的 dry_run 只能进一步降权（True），不能提权（在 preview 下传 False 仍为 dry_run=True）。
- source 与 dry_run 只通过 service.execute 的关键字参数传递，绝不混入 args。
"""

from __future__ import annotations

import copy
import importlib
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable

import jsonschema
from jsonschema.exceptions import best_match

MODES = ("read", "preview", "write")
SOURCES = ("mcp", "chat")

OPTIONAL_TOOL_MODULES = (
    "inventory.brands.integration",
    "inventory.trade.integration",
    "inventory.printing.integration",
    "inventory.reports.integration",
)

DOCUMENT_KINDS = ("purchase", "sale", "transfer", "stocktake", "sale_return", "purchase_return")
RETURN_KINDS = ("sale_return", "purchase_return")

MAX_REQUEST_ID_LEN = 128

_CENTS_NOTE = "金额单位均为人民币分（整数，1元=100分，如12.50元=1250分），单价 unit_price_cents 与总额 total_cents 均以分为单位。"
_UNIT_NOTE = (
    "交易行的 quantity 单位为该行的交易计量单位 unit（如件、箱、瓶）；"
    "基础库存 base_quantity、库位余额、盘点 counted_quantity 与基础流水 delta 以商品基础单位（products.unit）计。"
)
_RETRY_NOTE = (
    "request_id 为幂等键（必填字符串，1~128 字符）：同一笔业务指令重试必须沿用同一 request_id；"
    "参数完全相同的重复请求由系统幂等去重（返回 replayed:true），同一 request_id 换不同参数会返回 IDEMPOTENCY_CONFLICT。"
)
_PREVIEW_NOTE = "可选 dry_run=true 表示仅预演不记账（只能降权，在 preview 模式下始终为预演，整单回滚且不累积）。"


def _obj_schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_SKU_OR_NAME = {
    "sku": {"type": "string", "minLength": 1, "maxLength": 64, "description": "商品货号（精确匹配）。与 name 二选一，必须且只能传一个。"},
    "name": {"type": "string", "minLength": 1, "maxLength": 200, "description": "商品名称（精确匹配，不支持模糊猜名）。与 sku 二选一，必须且只能传一个。"},
}

_STR_ITEM = {"type": "string", "minLength": 1, "maxLength": 64, "description": "商品货号"}
_STR_NAME = {"type": "string", "minLength": 1, "maxLength": 200, "description": "商品名称"}
_STR_UNIT = {"type": "string", "minLength": 1, "maxLength": 32, "description": "交易计量单位，如 件、箱、瓶；须与商品或包装单位一致，不能猜"}
_REQUEST_ID_PROP = {
    "type": "string",
    "minLength": 1,
    "maxLength": MAX_REQUEST_ID_LEN,
    "description": "幂等请求ID（如 UUID，最长128字符）。同一业务指令重试必须沿用同一个值。" + _RETRY_NOTE,
}
_DRY_RUN_PROP = {"type": "boolean", "description": _PREVIEW_NOTE}
_WAREHOUSE_ID_PROP = {"type": "string", "minLength": 1, "maxLength": 64, "description": "仓库ID（如 WH-A）。"}
_LOCATION_ID_PROP = {"type": "string", "minLength": 1, "maxLength": 64, "description": "库位ID（必须属于所选仓库）。"}

_PRODUCT_INPUT_PROPS = dict(_SKU_OR_NAME)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    is_write: bool
    summary: str

    @property
    def annotations(self) -> dict[str, Any]:
        return {
            "readOnlyHint": not self.is_write,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }

    def openai_tool(self, *, include_request_id: bool = True) -> dict[str, Any]:
        schema = copy.deepcopy(self.input_schema)
        if not include_request_id and self.is_write:
            if "request_id" in schema.get("required", []):
                schema["required"].remove("request_id")
            props = schema.get("properties", {})
            if isinstance(props.get("request_id"), dict):
                # 保留属性说明但告诉模型无需填写，调度层会强制覆盖为服务端派生值
                props["request_id"]["description"] = "由服务端自动派生，模型无需填写（即使填写也会被忽略）。"
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": schema,
            },
        }


TOOL_SPECS: dict[str, ToolSpec] = {}
_VALIDATORS: dict[str, jsonschema.Draft202012Validator] = {}


def _register(spec: ToolSpec, *, replace: bool = False) -> None:
    if not isinstance(spec, ToolSpec):
        raise TypeError("工具规格必须是 ToolSpec 实例")
    if not spec.name or not isinstance(spec.input_schema, dict):
        raise ValueError("ToolSpec 名称和 input_schema 不合法")
    if spec.name in TOOL_SPECS and not replace:
        raise ValueError(f"工具重名，拒绝重复注册: {spec.name}")
    TOOL_SPECS[spec.name] = spec
    _VALIDATORS[spec.name] = jsonschema.Draft202012Validator(spec.input_schema)


def register_tool_spec(spec: ToolSpec) -> None:
    """动态注册扩展工具（供已接入模块或受信任的宿主扩展调用），拒绝重名。"""
    _register(spec, replace=False)


def _coerce_spec(raw: Any, module_name: str) -> ToolSpec:
    if isinstance(raw, ToolSpec):
        return raw
    try:
        spec = ToolSpec(
            name=str(raw.name),
            description=str(raw.description),
            input_schema=copy.deepcopy(raw.input_schema),
            is_write=bool(raw.is_write),
            summary=str(getattr(raw, "summary", raw.name)),
        )
    except Exception as exc:
        raise RuntimeError(f"模块 {module_name} 返回了非法的 ToolSpec: {exc}") from exc
    return spec


def load_module_tool_specs(modules: Iterable[str] = OPTIONAL_TOOL_MODULES) -> list[str]:
    """加载已安装模块导出的 tool_specs() 并汇入 TOOL_SPECS。

    仅当模块本身（或其上级包）确实不存在时按未接入跳过；模块内部依赖缺失或执行异常抛 RuntimeError 并指明模块名。
    返回本次新汇入的工具名列表。
    """
    loaded: list[str] = []
    for module_name in modules:
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            missing = exc.name or ""
            if missing and (module_name == missing or module_name.startswith(missing + ".")):
                continue
            raise RuntimeError(f"加载模块 {module_name} 失败（缺少内部依赖 {missing}）：{exc}") from exc
        except Exception as exc:
            raise RuntimeError(f"加载模块 {module_name} 时发生内部导入错误：{type(exc).__name__}: {exc}") from exc

        factory = getattr(module, "tool_specs", None)
        if not callable(factory):
            raise RuntimeError(f"模块 {module_name} 未导出可调用的 tool_specs()")
        try:
            specs = list(factory())
        except Exception as exc:
            raise RuntimeError(f"模块 {module_name} 的 tool_specs() 执行失败：{type(exc).__name__}: {exc}") from exc

        specs = [_coerce_spec(s, module_name) for s in specs]
        names = [s.name for s in specs]
        if len(set(names)) != len(names):
            raise RuntimeError(f"模块 {module_name} 的 tool_specs() 内部存在重名工具")
        conflicts = [n for n in names if n in TOOL_SPECS]
        if conflicts:
            raise RuntimeError(f"模块 {module_name} 的工具与已有工具重名：{', '.join(conflicts)}")

        for spec in specs:
            _register(spec, replace=False)
            loaded.append(spec.name)
    return loaded


_register(ToolSpec(
    name="list_products",
    description="查询商品（只读）。按名称、品牌、条码、规格或 SKU 搜索，返回 data.items 和 total。同条码可能有不同包装，开单前须确认 SKU。档案价格仅供参考，不可替代 resolve_price 报价。" + _CENTS_NOTE,
    input_schema=_obj_schema({
        "query": {"type": "string", "maxLength": 100, "description": "商品检索词"},
        "brand": {"type": "string", "maxLength": 80},
        "category": {"type": "string", "maxLength": 80},
        "barcode": {"type": "string", "maxLength": 64},
        "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        "offset": {"type": "integer", "minimum": 0},
    }, []),
    is_write=False,
    summary="查询商品列表",
))

_register(ToolSpec(
    name="get_stock",
    description=(
        "按精确 sku 或精确 name 查询商品库存（只读）。sku 和 name 必须且只能传一个；"
        "不带 warehouse_id/location_id 时返回全局库存；指定仓库或库位时只查该范围，并标明查询范围与 global_stock（全局库存）。"
        "跨仓找货可能返回多个位置，不要替用户自动挑一个库位扣货。"
        "不支持模糊匹配：若不确定商品或存在同名歧义，先用 list_products 查询并让用户确认，不要猜测。" + _UNIT_NOTE
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_SKU_OR_NAME,
            "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="可选，限定查询仓库；不填表示全局库存。"),
            "location_id": dict(_LOCATION_ID_PROP, description="可选，限定查询库位；不填表示该仓或全局库存。"),
        },
        "required": [],
        "oneOf": [
            {"required": ["sku"], "not": {"required": ["name"]}},
            {"required": ["name"], "not": {"required": ["sku"]}},
        ],
        "additionalProperties": False,
    },
    is_write=False,
    summary="查询商品库存",
))

_create_props = {
    "sku": _STR_ITEM,
    "name": _STR_NAME,
    "unit": _STR_UNIT,
    "low_stock": {"type": "integer", "minimum": 0, "description": "低库存预警阈值（非负整数，单位同 unit，默认 0），不要传小数或负数。"},
    "request_id": dict(_REQUEST_ID_PROP),
    "dry_run": dict(_DRY_RUN_PROP),
}
_register(ToolSpec(
    name="create_product",
    description=(
        "商品建档（写操作，会新增商品）。sku 货号（唯一）、name 名称、unit 基础计量单位均必填且不能为空，不确定时不要猜。"
        "low_stock 为可选非负整数（默认0）。" + _CENTS_NOTE + _RETRY_NOTE + _PREVIEW_NOTE + "preview 模式自动整单预演不落库，read 模式禁止调用。"
    ),
    input_schema=_obj_schema(_create_props, ["sku", "name", "unit", "request_id"]),
    is_write=True,
    summary="商品建档",
))

_PO_SP_COMMON = {
    "unit": _STR_UNIT,
    "quantity": {"type": "integer", "minimum": 1, "description": "交易数量（正整数，单位为该行交易单位 unit），不接受 0、负数或小数。"},
    "unit_price_cents": {
        "type": "integer", "minimum": 1,
        "description": "成交单价，单位为人民币分（正整数，1元=100分，如 12.50元=1250分）。未提供报价/price_mode 时缺少价格必须向用户追问，绝不能猜测或填0。",
    },
    "partner": {"type": "string", "maxLength": 200, "description": "可选自由文本往来单位（供应商或客户名称）；与 partner_id 互斥。"},
    "partner_id": {"type": "string", "minLength": 1, "maxLength": 64, "description": "可选往来方档案ID（需已接入客户供应商模块）；与 partner 互斥。"},
    "note": {"type": "string", "maxLength": 500, "description": "可选备注。"},
    "request_id": dict(_REQUEST_ID_PROP),
    "dry_run": dict(_DRY_RUN_PROP),
}

_ORDER_LINE_PROPS = {
    **_SKU_OR_NAME,
    "unit": _STR_UNIT,
    "quantity": {"type": "integer", "minimum": 1, "description": "该行交易数量（正整数，单位为该交易行 unit）。"},
    "unit_price_cents": {"type": "integer", "minimum": 1, "description": "该行成交单价（人民币分，正整数）；与 price_mode 至少提供一项。"},
    "price_mode": {"type": "string", "enum": ["auto", "manual"], "description": "价格模式：auto 使用已确认的报价（必须提供 quote_ref），manual 使用明确 unit_price_cents。"},
    "quote_ref": {"type": "string", "minLength": 1, "maxLength": 100, "description": "可选报价引用标识（来自价格试算）。"},
    "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="可选，该行出入库仓库；不填沿用单据头或默认仓。"),
    "location_id": dict(_LOCATION_ID_PROP, description="可选，该行库位；不填使用该仓默认位（回执会明示）。"),
}


def _order_line_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": copy.deepcopy(_ORDER_LINE_PROPS),
        "required": ["unit", "quantity"],
        "anyOf": [
            {"required": ["unit_price_cents"], "properties": {"price_mode": {"const": "manual"}}, "not": {"required": ["quote_ref"]}},
            {"required": ["price_mode", "quote_ref"], "properties": {"price_mode": {"const": "auto"}}, "not": {"required": ["unit_price_cents"]}},
        ],
        "oneOf": [
            {"required": ["sku"], "not": {"required": ["name"]}},
            {"required": ["name"], "not": {"required": ["sku"]}},
        ],
        "additionalProperties": False,
    }


def _order_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            **_PRODUCT_INPUT_PROPS,
            **copy.deepcopy(_PO_SP_COMMON),
            "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="可选，单据默认出入库仓库；不填使用默认仓 WH-DEFAULT。"),
            "location_id": dict(_LOCATION_ID_PROP, description="可选，单据默认库位；必须属于 warehouse_id 指定仓库。"),
            "lines": {
                "type": "array",
                "minItems": 1,
                "maxItems": 200,
                "items": _order_line_schema(),
                "description": "多行明细数组。传入 lines 时严禁同时传顶层 sku/name/unit/quantity/unit_price_cents；一张单只生成一张完整单据。",
            },
        },
        "required": ["request_id"],
        "oneOf": [
            {
                "required": ["unit", "quantity", "unit_price_cents"],
                "not": {"required": ["lines"]},
                "oneOf": [
                    {"required": ["sku"], "not": {"required": ["name"]}},
                    {"required": ["name"], "not": {"required": ["sku"]}},
                ],
            },
            {
                "required": ["lines"],
                "not": {
                    "anyOf": [
                        {"required": ["sku"]},
                        {"required": ["name"]},
                        {"required": ["unit"]},
                        {"required": ["quantity"]},
                        {"required": ["unit_price_cents"]},
                    ]
                },
            },
        ],
        "not": {"required": ["partner_id", "partner"]},
        "additionalProperties": False,
    }


_ORDER_DESC_COMMON = (
    "支持两种互斥格式：旧单行顶层字段（sku 或 name + unit/quantity/unit_price_cents），或多行 lines 数组（每行 sku 或 name 二选一、unit、quantity 及 unit_price_cents 或 price_mode）。"
    "传入 lines 时不得混传顶层商品/数量/单价字段。partner_id 与自由文本 partner 互斥。"
    "不指定仓库/库位时只走默认仓默认位；仅指定仓库时使用该仓默认位并在回执明示；出库只扣所选库位，绝不跨仓借货。"
    "一张请求生成一张完整单据（整单成功或整单回滚）。" + _CENTS_NOTE + _UNIT_NOTE + _RETRY_NOTE + _PREVIEW_NOTE
)

_register(ToolSpec(
    name="purchase",
    description="采购入库并记账（写操作，write 模式下真实增加库存并生成单据，preview 模式整单预演回滚不累积，read 模式禁止）。" + _ORDER_DESC_COMMON,
    input_schema=_order_schema(),
    is_write=True,
    summary="采购入库",
))

_register(ToolSpec(
    name="sale",
    description="销售出库并记账（写操作，write 模式下真实扣减所选库位库存并生成单据，库存不足整单失败）。严禁超卖。" + _ORDER_DESC_COMMON,
    input_schema=_order_schema(),
    is_write=True,
    summary="销售出库",
))

_register(ToolSpec(
    name="list_warehouses",
    description="查询仓库列表（只读）。返回 data.items 仓库数组（含 id、code、name、address、active、layout_revision、是否精细管理库位等）。可按 query 搜索编码/名称，或按 active 过滤启停状态。",
    input_schema=_obj_schema({
        "query": {"type": "string", "maxLength": 100, "description": "可选搜索词，匹配仓库编码或名称。"},
        "active": {"type": "boolean", "description": "可选，按启用（true）或停用（false）状态过滤。"},
    }, []),
    is_write=False,
    summary="查询仓库列表",
))

_register(ToolSpec(
    name="save_warehouse",
    description=(
        "新建或保存仓库基础档案（写操作，write 模式过账保存，preview 预演回滚，read 禁止）。"
        "新建需提供唯一 code 与 name；更新时还需提供已有仓库 id。可选 address、active、平面尺寸 width/depth/height（毫米正整数）与 grid_size（网格间距毫米）。"
        "本操作只改仓库档案，不修改任何库存数量；涉及金额单位均为人民币分（本工具无金额参数）。"
        + _RETRY_NOTE + _PREVIEW_NOTE
    ),
    input_schema={
        "type": "object",
        "properties": {
            "id": {"type": "string", "minLength": 1, "maxLength": 64, "description": "已有仓库ID（更新时提供）。"},
            "code": {"type": "string", "minLength": 1, "maxLength": 64, "description": "仓库唯一编码，如 WH-A。"},
            "name": {"type": "string", "minLength": 1, "maxLength": 200, "description": "仓库名称。"},
            "address": {"type": "string", "maxLength": 300, "description": "可选仓库地址。"},
            "active": {"type": "boolean", "description": "可选启停状态（停用前须无库存余额）。"},
            "width": {"type": "integer", "minimum": 1, "description": "仓库平面宽度，毫米整数。"},
            "depth": {"type": "integer", "minimum": 1, "description": "仓库平面深度，毫米整数。"},
            "height": {"type": "integer", "minimum": 1, "description": "仓库高度，毫米整数。"},
            "grid_size": {"type": "integer", "minimum": 1, "description": "布局网格间距，毫米整数。"},
            "request_id": dict(_REQUEST_ID_PROP),
            "dry_run": dict(_DRY_RUN_PROP),
        },
        "required": ["request_id", "code", "name"],
        "additionalProperties": False,
    },
    is_write=True,
    summary="保存仓库档案",
))

_register(ToolSpec(
    name="get_warehouse_map",
    description=(
        "按 warehouse_id 读取仓库平面图与库位占用摘要（只读）。返回 data 含 warehouse、layout_revision、locations（含空间坐标毫米、层级、容量与父子关系）和 summary。"
        "布局几何编辑由网页设计器负责，本工具不修改布局或库存。"
    ),
    input_schema=_obj_schema({
        "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="必填，要查询平面图的仓库ID。"),
    }, ["warehouse_id"]),
    is_write=False,
    summary="查询仓库平面图",
))

_register(ToolSpec(
    name="get_location_stock",
    description=(
        "查询库位库存明细（只读）。可按 warehouse_id、location_id、sku 组合过滤（不传条件则按服务默认范围返回），limit/offset 分页。"
        "返回各位置 SKU、基础数量 qty_base（基础单位）、revision（盘点 expected_revision 须取自此值）及 global_stock。数量单位为基础单位，金额单位均为人民币分（如返回货值）。"
    ),
    input_schema=_obj_schema({
        "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="可选，按仓库过滤。"),
        "location_id": dict(_LOCATION_ID_PROP, description="可选，按库位过滤。"),
        "sku": {"type": "string", "minLength": 1, "maxLength": 64, "description": "可选，按商品货号过滤。"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "返回条数上限（1~500）。"},
        "offset": {"type": "integer", "minimum": 0, "description": "分页偏移量（非负整数）。"},
    }, []),
    is_write=False,
    summary="查询库位库存",
))

_register(ToolSpec(
    name="list_warehouse_movements",
    description=(
        "查询仓库/库位维度库存流水（只读）。可按 warehouse_id、location_id、sku、document_id 过滤并分页。"
        "流水 delta 以基础单位表示（入库为正、出库为负）；调拨在同一行/单据下产生源位减少与目标位增加两条方向相反的流水。金额单位均为人民币分（如返回金额字段）。"
    ),
    input_schema=_obj_schema({
        "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="可选，按仓库过滤流水。"),
        "location_id": dict(_LOCATION_ID_PROP, description="可选，按库位过滤流水。"),
        "sku": {"type": "string", "minLength": 1, "maxLength": 64, "description": "可选，按商品货号过滤流水。"},
        "document_id": {"type": "string", "minLength": 1, "maxLength": 100, "description": "可选，按来源单据ID过滤流水。"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "返回条数上限（1~500）。"},
        "offset": {"type": "integer", "minimum": 0, "description": "分页偏移量（非负整数）。"},
    }, []),
    is_write=False,
    summary="查询库位库存流水",
))

_register(ToolSpec(
    name="transfer_stock",
    description=(
        "库存调拨/移库（写操作）：同仓移位或跨仓调拨，源库位减少、目标库位增加，全局库存不变，单据金额 0（非金额单，不计购销额；金额单位约定为人民币分）。"
        "必须在同一个完整单据内原子执行，不允许拆成采购和销售两笔。每行指定 sku（或 name）、交易单位 unit、正整数 quantity，"
        "以及 from_warehouse_id/from_location_id 与 to_warehouse_id/to_location_id（源与目标不能相同）。" + _RETRY_NOTE + _PREVIEW_NOTE + "read 模式禁止调用。"
    ),
    input_schema=_obj_schema({
        "lines": {
            "type": "array",
            "minItems": 1,
            "maxItems": 200,
            "description": "调拨明细行数组（一张调拨单可含多行，整批过账或整批回滚）。",
            "items": {
                "type": "object",
                "properties": {
                    **_SKU_OR_NAME,
                    "unit": dict(_STR_UNIT, description="调拨交易计量单位（如 箱、瓶）。"),
                    "quantity": {"type": "integer", "minimum": 1, "description": "调拨数量（正整数，单位 unit）。"},
                    "from_warehouse_id": dict(_WAREHOUSE_ID_PROP, description="源仓库ID。"),
                    "from_location_id": dict(_LOCATION_ID_PROP, description="源库位ID。"),
                    "to_warehouse_id": dict(_WAREHOUSE_ID_PROP, description="目标仓库ID（可与源仓相同表示同仓移位）。"),
                    "to_location_id": dict(_LOCATION_ID_PROP, description="目标库位ID（不能与源库位相同）。"),
                },
                "required": ["unit", "quantity", "from_warehouse_id", "from_location_id", "to_warehouse_id", "to_location_id"],
                "oneOf": [
                    {"required": ["sku"], "not": {"required": ["name"]}},
                    {"required": ["name"], "not": {"required": ["sku"]}},
                ],
                "additionalProperties": False,
            },
        },
        "note": {"type": "string", "maxLength": 500, "description": "可选调拨备注。"},
        "request_id": dict(_REQUEST_ID_PROP),
        "dry_run": dict(_DRY_RUN_PROP),
    }, ["lines", "request_id"]),
    is_write=True,
    summary="库存调拨移库",
))

_register(ToolSpec(
    name="stocktake",
    description=(
        "库存盘点（写操作）：按基础单位登记实盘数量与账面差异。仓级 warehouse_id 必填；每行提供 sku（或 name）、location_id、非负整数 counted_quantity（实盘基础数量，可为0）、"
        "expected_revision（来自最近一次 get_location_stock 查询的库位余额版本，严禁写死猜测，版本不符返回 STOCK_CHANGED）与可选 reason。"
        "差异为0时不生成虚假流水；整单过账或整批回滚，不计购销金额（金额单位约定为人民币分）。" + _RETRY_NOTE + _PREVIEW_NOTE + "read 模式禁止调用。"
    ),
    input_schema=_obj_schema({
        "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="必填，盘点所在仓库ID。"),
        "lines": {
            "type": "array",
            "minItems": 1,
            "maxItems": 200,
            "description": "盘点明细行（按基础单位盘点）。",
            "items": {
                "type": "object",
                "properties": {
                    **_SKU_OR_NAME,
                    "location_id": dict(_LOCATION_ID_PROP, description="盘点库位ID。"),
                    "counted_quantity": {"type": "integer", "minimum": 0, "description": "实盘数量（非负整数，基础单位，可为0）。"},
                    "expected_revision": {"type": "integer", "minimum": 0, "description": "查询库位余额时获得的 revision，用于并发防覆盖。"},
                    "reason": {"type": "string", "maxLength": 500, "description": "可选盘点差异原因说明。"},
                },
                "required": ["location_id", "counted_quantity", "expected_revision"],
                "oneOf": [
                    {"required": ["sku"], "not": {"required": ["name"]}},
                    {"required": ["name"], "not": {"required": ["sku"]}},
                ],
                "additionalProperties": False,
            },
        },
        "note": {"type": "string", "maxLength": 500, "description": "可选盘点单备注。"},
        "request_id": dict(_REQUEST_ID_PROP),
        "dry_run": dict(_DRY_RUN_PROP),
    }, ["warehouse_id", "lines", "request_id"]),
    is_write=True,
    summary="库存盘点",
))

_register(ToolSpec(
    name="return_goods",
    description=(
        "退货过账（写操作）：kind 为 sale_return（客户销退，入库）或 purchase_return（供应商采退，出库）。"
        "必须传 ref_document_id 关联原单据，lines 每行提供整数量退的 quantity（正整数，原交易单位），可附 ref_line_no（原单行号，>=1）、location_id、unit 等；"
        "累计退货不得超过原行可退余量，销退入库、采退出库校验库存。金额按原成交单价以人民币分保存为正数，报表按类型冲减。" + _RETRY_NOTE + _PREVIEW_NOTE + "read 模式禁止调用。"
    ),
    input_schema=_obj_schema({
        "kind": {"type": "string", "enum": list(RETURN_KINDS), "description": "退货类型：sale_return（销退入库）或 purchase_return（采退出库）。"},
        "ref_document_id": {"type": "string", "minLength": 1, "maxLength": 100, "description": "原销售单或原采购单ID。"},
        "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="可选，退货入/出库仓库。"),
        "lines": {
            "type": "array",
            "minItems": 1,
            "maxItems": 200,
            "description": "退货明细行（按原成交单位整数量退）。",
            "items": {
                "type": "object",
                "properties": {
                    "warehouse_id": dict(_WAREHOUSE_ID_PROP),
                    "ref_line_no": {"type": "integer", "minimum": 1, "description": "原单据行号 line_no（可选，建议多行原单明确指定）。"},
                    "sku": {"type": "string", "minLength": 1, "maxLength": 64, "description": "可选商品货号（与 name 不同时传）。"},
                    "name": {"type": "string", "minLength": 1, "maxLength": 200, "description": "可选商品名称（与 sku 不同时传）。"},
                    "unit": {"type": "string", "minLength": 1, "maxLength": 32, "description": "可选原交易计量单位。"},
                    "quantity": {"type": "integer", "minimum": 1, "description": "本次退货数量（正整数，交易单位）。"},
                    "location_id": dict(_LOCATION_ID_PROP, description="可选退货库位ID。"),
                },
                "required": ["quantity"],
                "not": {"required": ["sku", "name"]},
                "additionalProperties": False,
            },
        },
        "note": {"type": "string", "maxLength": 500, "description": "可选退货原因备注。"},
        "request_id": dict(_REQUEST_ID_PROP),
        "dry_run": dict(_DRY_RUN_PROP),
    }, ["kind", "ref_document_id", "lines", "request_id"]),
    is_write=True,
    summary="退货过账",
))

_register(ToolSpec(
    name="list_documents",
    description=(
        "查询历史单据列表用于追溯（只读）。可按 sku 精确过滤、kind（purchase 采购、sale 销售、transfer 调拨、stocktake 盘点、"
        "sale_return 销退、purchase_return 采退）或 warehouse_id 过滤，limit 1~500、offset 分页。"
        "多行新单的明细在返回项 lines 数组中（单行旧字段可能仅在单商品单据上提供）。" + _CENTS_NOTE
    ),
    input_schema=_obj_schema({
        "sku": {"type": "string", "minLength": 1, "maxLength": 64, "description": "可选，按货号过滤。"},
        "kind": {"type": "string", "enum": list(DOCUMENT_KINDS), "description": "可选单据类型：purchase / sale / transfer / stocktake / sale_return / purchase_return。"},
        "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="可选，按仓库过滤。"),
        "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "返回条数上限，1~500 的整数。"},
        "offset": {"type": "integer", "minimum": 0, "description": "分页偏移量（非负整数）。"},
    }, []),
    is_write=False,
    summary="查询单据列表",
))

_register(ToolSpec(
    name="get_document",
    description="按单据 id 精确追溯单张单据详情（只读）。支持购销、调拨、盘点、销退、采退等单据。返回完整单据（含 lines 明细快照、warehouse/location 快照、金额人民币分；非金额单金额为0分，多行商品字段只在 lines 中）。",
    input_schema=_obj_schema({
        "id": {"type": "string", "minLength": 1, "maxLength": 200, "description": "单据ID（非空字符串）。"},
    }, ["id"]),
    is_write=False,
    summary="追溯单据详情",
))

_register(ToolSpec(
    name="list_movements",
    description=(
        "查询全局库存流水（只读），用于追溯库存增减来源单据。可按 sku、warehouse_id、location_id、document_id 过滤，limit 1~500、offset 分页。"
        "返回 data.items 流水数组，含 document_id、sku、unit（基础单位）、delta（基础库存变化量，入库为正出库为负）、stock_before/stock_after、created_at、source、request_id。" + _UNIT_NOTE
    ),
    input_schema=_obj_schema({
        "sku": {"type": "string", "minLength": 1, "maxLength": 64, "description": "可选，按货号过滤流水。"},
        "warehouse_id": dict(_WAREHOUSE_ID_PROP, description="可选，按仓库过滤流水。"),
        "location_id": dict(_LOCATION_ID_PROP, description="可选，按库位过滤流水。"),
        "document_id": {"type": "string", "minLength": 1, "maxLength": 100, "description": "可选，按单据ID过滤流水。"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "返回条数上限，1~500 的整数。"},
        "offset": {"type": "integer", "minimum": 0, "description": "分页偏移量（非负整数）。"},
    }, []),
    is_write=False,
    summary="查询库存流水",
))


# 内置规格注册完成后，汇入明确配置的模块 tool_specs()；模块不存在时静默按未接入处理，内部错误显式抛出。
BUILTIN_TOOL_NAMES = frozenset(TOOL_SPECS)
load_module_tool_specs()

_NON_BLANK_REQUIRED = {
    "sku", "name", "unit", "request_id", "id", "warehouse_id", "location_id",
    "from_warehouse_id", "from_location_id", "to_warehouse_id", "to_location_id",
    "ref_document_id", "partner_id",
}


def error_envelope(code: str, message: str, **extra: Any) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if extra:
        err["details"] = extra
    return {"ok": False, "error": err}


def _format_validation_error(error: jsonschema.ValidationError) -> str:
    path = ".".join(str(p) for p in error.absolute_path)
    schema_obj = error.schema if isinstance(error.schema, dict) else {}
    if error.validator == "required":
        missing = re.findall(r"'([^']+)' is a required property", error.message)
        field = missing[0] if missing else (path or "未知字段")
        if field == "request_id":
            return "缺少必填参数 request_id（幂等请求ID，1~128字符，同一业务指令重试须沿用同一 request_id）。"
        return f"缺少必填参数 {field}。"
    if error.validator in ("oneOf", "anyOf"):
        if path:
            return f"参数 {path} 的组合不符合要求（如 sku 与 name 二选一、单价或价格模式必填其一）。"
        return "参数组合不符合要求：请检查单行字段与多行 lines 是否互斥且必填项齐全（不能混传）。"
    if error.validator == "additionalProperties":
        unknown = re.findall(r"'([^']+)'", error.message)
        return f"存在不允许的参数: {', '.join(unknown) or error.message}（禁止传 source、任意 SQL 或未知字段）。"
    if error.validator == "maxLength" and path.endswith("request_id"):
        return f"参数 request_id 长度不能超过 {MAX_REQUEST_ID_LEN} 个字符。"
    labels = {
        "type": "类型不正确（整数参数不能传小数、字符串或布尔值）",
        "minimum": f"数值过小（要求 >= {schema_obj.get('minimum')}）",
        "maximum": f"数值过大（要求 <= {schema_obj.get('maximum')}）",
        "minLength": "不能为空字符串",
        "maxLength": f"长度超限（最多 {schema_obj.get('maxLength')} 个字符）",
        "minItems": "数组元素不能少于要求数量",
        "enum": f"取值不在允许范围内（允许值：{', '.join(map(str, schema_obj.get('enum', [])))}）",
    }
    reason = labels.get(error.validator, error.message)
    return f"参数 {path or '(根对象)'} {reason}：{error.message}"


def _has_both(d: dict[str, Any], a: str, b: str) -> bool:
    return a in d and b in d


def _precheck_args(spec: ToolSpec, clean: dict[str, Any]) -> dict[str, Any] | None:
    """在 JSON Schema 前给出明确中文错误（sku/name、lines 混传、partner 互斥等）。"""
    rid = clean.get("request_id")
    if isinstance(rid, str) and len(rid) > MAX_REQUEST_ID_LEN:
        return error_envelope("INVALID_ARGUMENTS", f"参数 request_id 长度不能超过 {MAX_REQUEST_ID_LEN} 个字符。")

    if "partner_id" in clean and "partner" in clean:
        return error_envelope("INVALID_ARGUMENTS", "partner_id 与自由文本 partner 互斥，不能同时传。")

    if spec.name in ("get_stock",):
        if ("sku" in clean) == ("name" in clean):
            return error_envelope("INVALID_ARGUMENTS", "sku 与 name 必须且只能提供一个（不能同时传，也不能都不传），不要猜测。")

    if spec.name in ("purchase", "sale"):
        if "lines" in clean:
            legacy_keys = [k for k in ("sku", "name", "unit", "quantity", "unit_price_cents") if k in clean]
            if legacy_keys:
                return error_envelope(
                    "INVALID_ARGUMENTS",
                    f"多行 lines 与顶层字段 {', '.join(legacy_keys)} 不能混传，请把商品与数量单价全部放进 lines 各行。",
                )
            lines = clean.get("lines")
            if isinstance(lines, list):
                for i, line in enumerate(lines):
                    if not isinstance(line, dict):
                        continue
                    if ("sku" in line) == ("name" in line):
                        return error_envelope("INVALID_ARGUMENTS", f"第 {i + 1} 行 lines 的 sku 与 name 必须且只能提供一个。")
        elif ("sku" in clean) == ("name" in clean):
            return error_envelope("INVALID_ARGUMENTS", "sku 与 name 必须且只能提供一个（单行与 lines 二选一）。")

    if spec.name in ("transfer_stock", "stocktake"):
        lines = clean.get("lines")
        if isinstance(lines, list):
            for i, line in enumerate(lines):
                if not isinstance(line, dict):
                    continue
                if ("sku" in line) == ("name" in line):
                    return error_envelope("INVALID_ARGUMENTS", f"第 {i + 1} 行明细的 sku 与 name 必须且只能提供一个。")
                if spec.name == "transfer_stock" and (
                    line.get("from_warehouse_id") is not None
                    and line.get("from_warehouse_id") == line.get("to_warehouse_id")
                    and line.get("from_location_id") == line.get("to_location_id")
                    and "from_location_id" in line
                ):
                    return error_envelope("INVALID_ARGUMENTS", f"第 {i + 1} 行调拨的源库位与目标库位不能相同。")

    return None


def _validator_for(name: str, spec: ToolSpec) -> jsonschema.Draft202012Validator:
    validator = _VALIDATORS.get(name)
    cached_schema = getattr(validator, "_daju_schema", None) if validator is not None else None
    if validator is None or cached_schema != spec.input_schema:
        validator = jsonschema.Draft202012Validator(spec.input_schema)
        try:
            setattr(validator, "_daju_schema", spec.input_schema)
        except Exception:
            pass
        _VALIDATORS[name] = validator
    return validator


def validate_tool_args(spec: ToolSpec, args: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """校验并返回清理后的业务参数（不含 source / dry_run），错误时返回 (None, envelope)。动态跟随当前 spec.input_schema。"""
    if not isinstance(args, dict):
        return None, error_envelope("INVALID_ARGUMENTS", "工具参数必须是 JSON 对象（dict）。")

    clean = dict(args)
    # source 只能由调度层决定，绝不透传给业务 args
    clean.pop("source", None)
    tool_dry_run = clean.pop("dry_run", False)
    if not isinstance(tool_dry_run, bool):
        return None, error_envelope("INVALID_ARGUMENTS", "参数 dry_run 必须是布尔值（true 或 false）。")

    pre_err = _precheck_args(spec, clean)
    if pre_err is not None:
        return None, pre_err

    validator = _validator_for(spec.name, spec)
    err = best_match(validator.iter_errors(clean))
    if err is not None:
        return None, error_envelope("INVALID_ARGUMENTS", _format_validation_error(err))

    for key in _NON_BLANK_REQUIRED & clean.keys():
        val = clean[key]
        if isinstance(val, str) and not val.strip():
            return None, error_envelope("INVALID_ARGUMENTS", f"参数 {key} 不能为空或纯空白。")
    if isinstance(clean.get("lines"), list):
        for line in clean["lines"]:
            if not isinstance(line, dict):
                continue
            for key in ("sku", "name", "unit", "location_id"):
                if key in line and isinstance(line[key], str) and not line[key].strip():
                    return None, error_envelope("INVALID_ARGUMENTS", f"明细行参数 {key} 不能为空或纯空白。")
    for key in ("query", "partner", "note", "reason"):
        if key in clean and clean[key] is None:
            return None, error_envelope("INVALID_ARGUMENTS", f"参数 {key} 不能为 null，不需要时请省略该字段。")
    return clean, None


class ToolDispatcher:
    """共用调度器：负责模式门禁、参数校验、幂等键注入与调用 InventoryService.execute。"""

    def __init__(self, service: Any, *, mode: str = "read", source: str = "mcp") -> None:
        if mode not in MODES:
            raise ValueError(f"无效 mode: {mode!r}，必须是 {MODES} 之一")
        if source not in SOURCES:
            raise ValueError(f"无效 source: {source!r}，必须是 {SOURCES} 之一")
        self.service = service
        self.mode = mode
        self.source = source

    def openai_tools(self, *, include_request_id: bool = True) -> list[dict[str, Any]]:
        return [spec.openai_tool(include_request_id=include_request_id) for spec in TOOL_SPECS.values()]

    def call(
        self,
        name: str,
        args: dict[str, Any] | None = None,
        *,
        mode: str | None = None,
        request_id: str | None = None,
        tool_dry_run: bool | None = None,
    ) -> dict[str, Any]:
        # 运行期传入 mode 仅允许进一步降权（如 read/preview），绝不提升 dispatcher 自身授权
        if mode is not None and mode not in MODES:
            return error_envelope("INVALID_MODE", f"无效模式 {mode!r}，仅支持 read/preview/write。")
        privilege = {"read": 0, "preview": 1, "write": 2}
        effective_mode = self.mode
        if mode is not None and privilege[mode] < privilege[self.mode]:
            effective_mode = mode
        if effective_mode not in MODES:
            return error_envelope("INVALID_MODE", f"无效模式 {effective_mode!r}，仅支持 read/preview/write。")

        spec = TOOL_SPECS.get(name) if isinstance(name, str) else None
        if spec is None:
            return error_envelope("UNKNOWN_TOOL", f"未知或不允许的工具: {name!r}。仅支持预定义的商品/库存/仓库/单据/流水业务工具。")

        # read 模式硬禁写（在参数校验前拦截，保证 read 绝不触发任何写逻辑）
        if spec.is_write and effective_mode == "read":
            return error_envelope(
                "MODE_FORBIDDEN",
                f"当前为只读模式(read)，禁止执行 {name} 写操作。请向用户说明需要由操作者开启 preview 或 write 模式。",
            )

        raw_args = dict(args) if isinstance(args, dict) else args
        # request_id 由宿主（如 ChatAssistant）派生时强制覆盖模型给值
        if isinstance(raw_args, dict) and request_id is not None:
            raw_args["request_id"] = request_id

        if tool_dry_run is None and isinstance(raw_args, dict) and "dry_run" in raw_args:
            tool_dry_run = raw_args["dry_run"]
        clean, verr = validate_tool_args(spec, raw_args)
        if verr is not None:
            return verr
        assert clean is not None

        if not isinstance(tool_dry_run, bool):
            tool_dry_run = bool(tool_dry_run) if tool_dry_run is not None else False

        # 关键：dry_run 与 source 只走关键字参数，绝不混入 args
        effective_dry_run = (True if effective_mode == "preview" else bool(tool_dry_run)) if spec.is_write else False
        try:
            result = self.service.execute(
                spec.name, clean, source=self.source, dry_run=effective_dry_run
            )
        except Exception as exc:  # 业务异常转为结构化错误，不泄露堆栈/敏感信息
            return error_envelope("SERVICE_EXCEPTION", f"业务执行异常（已中止本次调用）: {type(exc).__name__}: {_safe_exc_text(exc)}")

        if not isinstance(result, dict) or "ok" not in result:
            return error_envelope("INVALID_SERVICE_RESPONSE", "业务层返回了无法识别的响应格式。")

        out = dict(result)
        if out.get('ok') and isinstance(out.get('data'), dict):
            # The shared warehouse receipts also serve the local operator. Never send
            # contact or internal price snapshots along with an AI tool result.
            def public_fields(value):
                if isinstance(value, list):
                    return [public_fields(item) for item in value]
                if isinstance(value, dict):
                    private = {'partner_snapshot', 'price_snapshot', 'approver', 'review_note', 'phone', 'address', 'contact'}
                    return {k: public_fields(v) for k, v in value.items() if k not in private}
                return value
            out['data'] = public_fields(out['data'])
        if effective_dry_run and out.get("ok") is True and "dry_run" not in out:
            out["dry_run"] = True
        return out


def _safe_exc_text(exc: Exception) -> str:
    text = str(exc)
    return text[:300] if text else "(无消息)"


def call_tool(service: Any, name: str, args: dict[str, Any] | None = None, *, mode: str = "read", source: str = "mcp") -> dict[str, Any]:
    """便捷函数：单次调度。"""
    return ToolDispatcher(service, mode=mode, source=source).call(name, args or {})

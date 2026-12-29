"""Trade integration entry points for host (02), warehouse posting and MCP.

Exports:
- VERSION
- install(conn): creates trade_* tables/indexes only (no commit, no executescript, no user_version change)
- actions(service): {name: handler(args, source, dry_run)} returning {ok, data|error} envelopes
- tool_specs(): lazy ToolSpec list for MCP/AI (read tools + partner/unit write tools; NO special approval)
- unit_factor(conn, sku, unit) -> {base_unit, unit_factor}
- prepare_trade(conn, kind, partner_id, partner, lines, *, as_of, source) -> {partner_id, partner, partner_snapshot, lines}
"""

from __future__ import annotations

import sqlite3
from typing import Any

from inventory.warehouse.common import (
    MAX_NAME_LEN,
    MAX_NOTE_LEN,
    MAX_PRICE_CENTS,
    MAX_QUANTITY,
    MAX_REQUEST_ID_LEN,
    MAX_SKU_LEN,
    MAX_UNIT_LEN,
    BizError,
    _check_keys,
    _clean_text,
    _int_in_range,
    _require_dict,
)

from . import core, pricing
from .schema import install as _install_schema

VERSION = "1.1.0"

__all__ = ["VERSION", "install", "actions", "tool_specs", "unit_factor", "prepare_trade", "BizError"]

unit_factor = core.unit_factor
prepare_trade = pricing.prepare_trade


def install(conn: sqlite3.Connection) -> None:
    _install_schema(conn)


def _handler_wrapper(svc: Any, tool: str, fn) -> Any:
    """Uniform envelope wrapper; service.execute handles uncaught exceptions too."""

    def handler(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        try:
            _require_dict(args)
            if "source" in args:
                raise BizError("INVALID_ARGUMENT", "source 只能由宿主传入，不能放在 args 内", {"field": "source"})
            return fn(svc, args, source, dry_run)
        except BizError as exc:
            return {"ok": False, "error": exc.to_dict()}
        except sqlite3.Error as exc:
            return {"ok": False, "error": {"code": "DATABASE_ERROR", "message": f"数据库操作失败：{exc}"}}

    return handler


def _make_write(svc: Any, tool: str, validate_fn, run_fn) -> Any:
    def _call(s: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        request_id = _clean_text(args.get("request_id"), "request_id", MAX_REQUEST_ID_LEN)
        params = validate_fn(args)
        # Build canonical params with explicit request_id retained by _write_op separately.
        clean_args = {k: v for k, v in args.items() if k != "request_id"}
        return s._write_op(tool, request_id, params, source, dry_run, lambda conn: run_fn(conn, clean_args, source))

    return _handler_wrapper(svc, tool, _call)


# ---------------------------------------------------------------------------
# Action definitions (validation + _write_op + cross-domain logic)
# ---------------------------------------------------------------------------

def _validate_save_partner(args: dict[str, Any]) -> dict[str, Any]:
    allowed = {"id", "kind", "code", "name", "contact", "phone", "address", "note", "price_group", "active", "expected_revision", "request_id", "credit_limit_cents", "payment_term_days"}
    _check_keys(args, {"request_id"}, allowed - {"request_id"})
    # Pre-validate field types outside write txn so obvious errors don't even open txn.
    if "id" in args and args["id"] is not None:
        _clean_text(args["id"], "id", 64)
    if "expected_revision" in args and args["expected_revision"] is not None:
        _int_in_range(args["expected_revision"], "expected_revision", 1, MAX_QUANTITY)
    if args.get("credit_limit_cents") is not None:
        _int_in_range(args["credit_limit_cents"], "credit_limit_cents", 0, MAX_PRICE_CENTS)
    if args.get("payment_term_days") is not None:
        _int_in_range(args["payment_term_days"], "payment_term_days", 0, 3650)
    params = {k: v for k, v in args.items() if k != "request_id"}
    return params


def _validate_save_unit(args: dict[str, Any]) -> dict[str, Any]:
    allowed = {"sku", "unit", "unit_factor", "barcode", "purchase_default", "sale_default", "active", "expected_revision", "id", "request_id"}
    _check_keys(args, {"sku", "unit", "request_id"}, allowed - {"sku", "unit", "request_id"})
    _clean_text(args["sku"], "sku", MAX_SKU_LEN)
    _clean_text(args["unit"], "unit", MAX_UNIT_LEN)
    if "expected_revision" in args and args["expected_revision"] is not None:
        _int_in_range(args["expected_revision"], "expected_revision", 1, MAX_QUANTITY)
    return {k: v for k, v in args.items() if k != "request_id"}


def _validate_save_price_list(args: dict[str, Any]) -> dict[str, Any]:
    allowed = {"id", "kind", "code", "name", "partner_id", "price_group", "valid_from", "valid_to", "active", "reason", "rules", "expected_revision", "request_id"}
    required = {'id', 'active', 'expected_revision', 'request_id'}
    if set(args) != required:
        required = {'kind', 'code', 'name', 'rules', 'request_id'}
    _check_keys(args, required, allowed - required)
    if "expected_revision" in args and args["expected_revision"] is not None:
        _int_in_range(args["expected_revision"], "expected_revision", 1, MAX_QUANTITY)
    return {k: v for k, v in args.items() if k != "request_id"}


def _validate_review_special(args: dict[str, Any]) -> dict[str, Any]:
    _check_keys(args, {"id", "expected_revision", "action", "request_id"}, {"approver", "note"})
    _int_in_range(args["expected_revision"], "expected_revision", 1, MAX_QUANTITY)
    return {k: v for k, v in args.items() if k != "request_id"}


def actions(service: Any) -> dict[str, Any]:
    def _list_partners(svc, args, source, dry_run):
        _check_keys(args, set(), {"kind", "query", "active", "id"})
        with svc.store.read() as conn:
            data = core.list_partners_data(conn, args, source)
            # Standard list response: data.items; when filtering by id also expose history & net_cents.
            if "id" in args and args.get("id") is not None and "history" in data:
                out = {k: data[k] for k in ("items", "item", "history", "net_cents")}
                return {"ok": True, "data": out}
            return {"ok": True, "data": {"items": data["items"]}}

    def _list_units(svc, args, source, dry_run):
        _check_keys(args, {"sku"})
        with svc.store.read() as conn:
            data = core.list_product_units_data(conn, args)
            return {"ok": True, "data": data}

    def _list_price_lists(svc, args, source, dry_run):
        _check_keys(args, set(), {"kind", "query", "id", "active"})
        with svc.store.read() as conn:
            data = core.list_price_lists_data(conn, args, source)
            if "id" in args and args.get("id") is not None:
                return {"ok": True, "data": {"items": data["items"], "item": data.get("item"), "history": data["history"]}}
            return {"ok": True, "data": {"items": data["items"]}}

    def _get_options(svc, args, source, dry_run):
        _check_keys(args, {"kind", "sku"}, {"query"})
        with svc.store.read() as conn:
            return {"ok": True, "data": core.get_trade_options_data(conn, args)}

    def _resolve_price(svc, args, source, dry_run):
        _check_keys(args, {"sku", "unit", "quantity"}, {"partner_id", "partner", "as_of", "price_mode", "unit_price_cents"})
        with svc.store.read() as conn:
            return {"ok": True, "data": pricing.resolve_price_data(conn, args, source)}

    _save_partner = _make_write(
        service, "save_partner", _validate_save_partner,
        lambda conn, args, source: core.save_partner_data(conn, args, source),
    )
    _save_unit = _make_write(
        service, "save_product_unit", _validate_save_unit,
        lambda conn, args, source: core.save_product_unit_data(conn, args),
    )
    _save_price_list = _make_write(
        service, "save_price_list", _validate_save_price_list,
        lambda conn, args, source: core.save_price_list_data(conn, args, source),
    )
    def _save_price_batch(svc, args, source, dry_run):
        _check_keys(args, {'request_id', 'items'})
        request_id = _clean_text(args['request_id'], 'request_id', MAX_REQUEST_ID_LEN)
        items = args['items']
        if not isinstance(items, list) or not 1 <= len(items) <= 200:
            raise BizError('INVALID_ARGUMENT', '每批请选择 1–200 张价表。')
        seen = set()
        for item in items:
            _require_dict(item)
            _check_keys(item, {'id', 'expected_revision', 'rules'})
            lid = _clean_text(item['id'], 'id', 80)
            if lid in seen:
                raise BizError('INVALID_ARGUMENT', '同一批次不能重复修改同一张价表。')
            seen.add(lid)

        def run(conn):
            saved = []
            for item in items:
                row = conn.execute('SELECT * FROM trade_price_lists WHERE id=?', (item['id'],)).fetchone()
                if row is None:
                    raise BizError('PRICE_LIST_NOT_FOUND', '选中的价表不存在，请刷新列表。')
                header = {k: row[k] for k in ('kind', 'code', 'name', 'valid_from', 'valid_to', 'partner_id', 'price_group', 'reason')}
                if row['kind'] == 'special':
                    raise BizError('INVALID_ARGUMENT', '特批价请逐表修改后重新提交审批。')
                rules = item['rules']
                if not isinstance(rules, list):
                    raise BizError('INVALID_ARGUMENT', '调价明细格式无效。')
                previous = core._list_row_to_dict(conn, row)['rules']
                tiers = lambda rule: (rule.get('sku'), rule.get('unit'), rule.get('min_base_quantity', 1))
                if len(rules) != len(previous) or any(not isinstance(r, dict) or tiers(r) != tiers(before)
                                                     for r, before in zip(rules, previous)):
                    raise BizError('REVISION_CONFLICT', f'价表 {row["code"]} 的商品档次已变更，请重新预览。')
                saved.append(core.save_price_list_data(conn, {**header, **item}, source))
            return {'items': saved}

        return svc._write_op('save_price_batch', request_id, {'items': items}, source, dry_run, run)

    _review_special = _make_write(
        service, "review_special_price", _validate_review_special,
        lambda conn, args, source: core.review_special_price_data(conn, args, source),
    )

    def _list_units_bulk(svc, args, source, dry_run):
        _check_keys(args, {"skus"})
        with svc.store.read() as conn:
            return {"ok": True, "data": core.list_product_units_bulk_data(conn, args.get("skus"))}

    def _next_partner_code(svc, args, source, dry_run):
        _check_keys(args, {"kind"})
        with svc.store.read() as conn:
            return {"ok": True, "data": {"kind": args["kind"], "code": core.next_partner_code(conn, args["kind"])}}

    return {
        "list_partners": _handler_wrapper(service, "list_partners", _list_partners),
        "next_partner_code": _handler_wrapper(service, "next_partner_code", _next_partner_code),
        "save_partner": _save_partner,
        "list_product_units": _handler_wrapper(service, "list_product_units", _list_units),
        "list_product_units_bulk": _handler_wrapper(service, "list_product_units_bulk", _list_units_bulk),
        "save_product_unit": _save_unit,
        "list_price_lists": _handler_wrapper(service, "list_price_lists", _list_price_lists),
        "save_price_list": _save_price_list,
        "save_price_batch": _handler_wrapper(service, 'save_price_batch', _save_price_batch),
        "review_special_price": _review_special,
        "get_trade_options": _handler_wrapper(service, "get_trade_options", _get_options),
        "resolve_price": _handler_wrapper(service, "resolve_price", _resolve_price),
    }


# ---------------------------------------------------------------------------
# MCP ToolSpec declarations (lazy import of ToolSpec)
# ---------------------------------------------------------------------------

def tool_specs() -> list[Any]:
    from ai.tools import ToolSpec

    req_id = {
        "type": "string", "minLength": 1, "maxLength": MAX_REQUEST_ID_LEN,
        "description": "幂等请求ID（同一笔业务指令重试沿用同一 request_id，参数不同则返回 IDEMPOTENCY_CONFLICT）。",
    }
    dry_run_prop = {"type": "boolean", "description": "可选 true 表示仅预演不写入（宿主 preview 模式或 read 模式限制仍优先）。"}
    cents_note = "所有金额与单价字段（unit_price_cents、total_cents）单位均为人民币分（整数，1元=100分）。"

    list_partners_spec = ToolSpec(
        name="list_partners",
        description="查询往来单位档案（只读，按 source 脱敏联系方式与备注）。可按 kind=customer/supplier、query 编码/名称/电话搜索、active 过滤；传 id 查询单户详情与历史单据、净额。",
        input_schema={
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["customer", "supplier"], "description": "customer 客户或 supplier 供应商"},
                "query": {"type": "string", "maxLength": 200},
                "active": {"type": "boolean"},
                "id": {"type": "string", "minLength": 1, "maxLength": 64},
            },
            "required": [],
            "additionalProperties": False,
        },
        is_write=False,
        summary="查询往来单位",
    )

    get_options_spec = ToolSpec(
        name="get_trade_options",
        description=f"查询开单选项（只读）：返回指定 kind(purchase/sale)、sku 下可用包装单位 units(unit,unit_factor)、base_unit、default_unit 以及启用状态的往来方 partners(id,code,name)。{cents_note}",
        input_schema={
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["purchase", "sale"]},
                "sku": {"type": "string", "minLength": 1, "maxLength": MAX_SKU_LEN},
                "query": {"type": "string", "maxLength": 200},
            },
            "required": ["kind", "sku"],
            "additionalProperties": False,
        },
        is_write=False,
        summary="查询开单单位与客户选项",
    )

    resolve_price_spec = ToolSpec(
        name="resolve_price",
        description=f"销售报价试算（只读，不要求写权限、不生成单据）：按 partner_id（可选）、sku、unit、quantity 计算成交单价与合计、unit_factor、base_quantity、price_source 和报价指纹 quote_ref。{cents_note}",
        input_schema={
            "type": "object",
            "properties": {
                "partner_id": {"type": "string", "minLength": 1, "maxLength": 64},
                "sku": {"type": "string", "minLength": 1, "maxLength": MAX_SKU_LEN},
                "unit": {"type": "string", "minLength": 1, "maxLength": MAX_UNIT_LEN},
                "quantity": {"type": "integer", "minimum": 1, "maximum": MAX_QUANTITY},
            },
            "required": ["sku", "unit", "quantity"],
            "additionalProperties": False,
        },
        is_write=False,
        summary="销售报价试算",
    )

    save_partner_spec = ToolSpec(
        name="save_partner",
        description=(
            "新增或编辑往来单位（写操作，需写权限或预览模式；编辑须带 id 与 expected_revision）。"
            "kind 为 customer 或 supplier，code 分类内唯一且保留前导零，新增时可省略自动分配，允许同名单位；客户可设 price_group。"
            "模型无权审批特批价格。"
        ) + cents_note,
        input_schema={
            "type": "object",
            "properties": {
                "id": {"type": "string", "minLength": 1, "maxLength": 64},
                "kind": {"type": "string", "enum": ["customer", "supplier"]},
                "code": {"type": "string", "minLength": 1, "maxLength": 64, "description": "可选；留空或不传时按现有编码自动分配"},
                "name": {"type": "string", "minLength": 1, "maxLength": MAX_NAME_LEN},
                "contact": {"type": "string", "maxLength": 100},
                "phone": {"type": "string", "maxLength": 50},
                "address": {"type": "string", "maxLength": 300},
                "note": {"type": "string", "maxLength": MAX_NOTE_LEN},
                "price_group": {"type": "string", "maxLength": 64},
                "active": {"type": "boolean"},
                "expected_revision": {"type": "integer", "minimum": 1},
                "request_id": req_id,
                "dry_run": dry_run_prop,
            },
            "required": ["kind", "name", "request_id"],
            "additionalProperties": False,
        },
        is_write=True,
        summary="保存往来单位",
    )

    save_unit_spec = ToolSpec(
        name="save_product_unit",
        description=(
            "保存商品包装换算单位（写操作；以 sku+unit 定位，编辑已有包装须带 expected_revision）。"
            "unit_factor 为每包装单位包含的基础单位正整数倍率（如 箱=24 瓶），直接相对基础单位；基础单位倍率固定为 1 且不可停用；"
            "已入账包装倍率不可修改。模型无权审批特批价格。"
        ) + cents_note,
        input_schema={
            "type": "object",
            "properties": {
                "sku": {"type": "string", "minLength": 1, "maxLength": MAX_SKU_LEN},
                "unit": {"type": "string", "minLength": 1, "maxLength": MAX_UNIT_LEN},
                "unit_factor": {"type": "integer", "minimum": 1, "maximum": MAX_QUANTITY},
                "barcode": {"type": ["string", "null"], "maxLength": 64},
                "purchase_default": {"type": "boolean"},
                "sale_default": {"type": "boolean"},
                "active": {"type": "boolean"},
                "expected_revision": {"type": "integer", "minimum": 1},
                "request_id": req_id,
                "dry_run": dry_run_prop,
            },
            "required": ["sku", "unit", "unit_factor", "request_id"],
            "additionalProperties": False,
        },
        is_write=True,
        summary="保存商品包装单位",
    )

    # NOTE: review_special_price is intentionally NEVER exposed to MCP/AI.
    # list_price_lists / save_price_list / list_product_units full internals are kept on the web side
    # to avoid leaking internal price policies to the model.
    return [list_partners_spec, get_options_spec, resolve_price_spec, save_partner_spec, save_unit_spec]

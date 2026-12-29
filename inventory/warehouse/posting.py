"""Unified multi-line warehouse posting: purchase, sale, transfer, stocktake, returns."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from .common import (
    MAX_LIMIT,
    MAX_NAME_LEN,
    MAX_NOTE_LEN,
    MAX_PARTNER_LEN,
    MAX_PRICE_CENTS,
    MAX_QUANTITY,
    MAX_REQUEST_ID_LEN,
    MAX_SKU_LEN,
    MAX_UNIT_LEN,
    BizError,
    _check_keys,
    _clean_text,
    _int_in_range,
    _lookup_product,
    _opt_text,
    _product_selector,
    _validate_limit,
    _validate_offset,
    get_trade_module,
    local_biz_date,
)
from .warehouses import (
    BALANCE_TYPES,
    check_location_usable,
    get_balance,
    resolve_warehouse_and_location,
    row_to_warehouse,
    set_balance,
)

ORDER_KINDS = ("purchase", "sale", "transfer", "stocktake", "sale_return", "purchase_return")

TRADE_LINE = {"sku", "name", "unit", "quantity", "unit_price_cents", "price_mode", "quote_ref", "warehouse_id", "location_id"}
RETURN_LINE = {"ref_line_no", "quantity", "sku", "name", "unit", "warehouse_id", "location_id"}
TRANSFER_FIELDS = {"from_warehouse_id", "from_location_id", "to_warehouse_id", "to_location_id"}
LINE_FIELDS = {
    "purchase": TRADE_LINE, "sale": TRADE_LINE,
    "transfer": TRANSFER_FIELDS | {"sku", "name", "unit", "quantity"},
    "stocktake": {"sku", "name", "location_id", "counted_quantity", "expected_revision", "reason"},
    "sale_return": RETURN_LINE, "purchase_return": RETURN_LINE,
}
MAX_SAFE_INTEGER = 9_007_199_254_740_991


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


SHORT_DOC_PREFIX = {
    "purchase": "CG",
    "sale": "XS",
    "transfer": "DB",
    "stocktake": "PD",
    "sale_return": "XT",
    "purchase_return": "CT",
}


def _new_doc_id(kind: str, conn: sqlite3.Connection | None = None) -> str:
    """Short, readable daily sequence id e.g. XS20261227-001 (no long timestamps or hex noise)."""
    prefix_map = SHORT_DOC_PREFIX
    prefix = prefix_map.get(kind, "DJ")
    day = datetime.now().strftime("%Y%m%d")
    head = f"{prefix}{day}-"
    if conn is not None:
        row = conn.execute(
            "SELECT MAX(CAST(SUBSTR(id, ?) AS INTEGER)) FROM wh_documents WHERE id LIKE ?",
            (len(head) + 1, head + "%"),
        ).fetchone()
        seq = int(row[0] or 0) + 1 if row and row[0] is not None else 1
        while seq < 100000:
            cand = f"{head}{seq:03d}"
            if conn.execute("SELECT 1 FROM wh_documents WHERE id = ?", (cand,)).fetchone() is None:
                return cand
            seq += 1
    return f"{head}{uuid.uuid4().hex[:4].upper()}"


def _partner_fields(args: dict[str, Any]) -> tuple[str | None, str | None]:
    partner_id = _opt_text(args, "partner_id", 64)
    partner = _opt_text(args, "partner", MAX_PARTNER_LEN)
    if partner_id is not None and partner is not None:
        raise BizError("INVALID_ARGUMENT", "partner_id 与 partner 互斥，不能同时传")
    return partner_id, partner


def _resolve_location(conn: sqlite3.Connection, wh_id: Any, loc_id: Any) -> tuple[sqlite3.Row, sqlite3.Row, bool]:
    defaulted = False
    if loc_id is None:
        defaulted = True
    wh_row, loc_row = resolve_warehouse_and_location(
        conn, warehouse_id=wh_id, location_id=loc_id, require_active=True
    )
    if loc_row["object_type"] not in BALANCE_TYPES:
        raise BizError("LOCATION_NOT_STOCKABLE", f"库位 {loc_row['code']} 不可持有库存")
    return wh_row, loc_row, defaulted


def _unit_factor_for(conn: sqlite3.Connection, product: sqlite3.Row, unit: str, trade_mod: Any) -> int:
    if trade_mod is not None and hasattr(trade_mod, "unit_factor"):
        res = trade_mod.unit_factor(conn, product["sku"], unit)
        factor = _int_in_range(res["unit_factor"], "unit_factor", 1, MAX_QUANTITY)
        if res.get("base_unit") != product["unit"]:
            raise BizError("UNIT_MISMATCH", f"商品 {product['sku']} 单位 {unit} 的倍率非法")
        return factor
    if unit != product["unit"]:
        raise BizError(
            "UNIT_MISMATCH",
            f"商品计量单位不符（未接入 trade 包装模块，仅支持基础单位“{product['unit']}”）：填写为“{unit}”",
            {"expected_unit": product["unit"], "given_unit": unit},
        )
    return 1


def _check_capacity(
    conn: sqlite3.Connection,
    loc_row: sqlite3.Row,
    product: sqlite3.Row,
    incoming_base: int,
) -> None:
    cap = loc_row["capacity"]
    cap_unit = loc_row["capacity_unit"]
    if cap_unit is not None and cap_unit != product["unit"]:
        if cap is not None or incoming_base > 0:
            raise BizError(
                "CAPACITY_UNIT_MISMATCH",
                f"库位 {loc_row['code']} 限定容量单位 {cap_unit}，不能存放基础单位为 {product['unit']} 的商品",
                {"location_id": loc_row["id"], "capacity_unit": cap_unit, "base_unit": product["unit"]},
            )
    if cap is not None:
        total = 0
        for r in conn.execute(
            "SELECT b.qty_base, p.unit FROM wh_balances b JOIN products p ON p.sku = b.sku WHERE b.location_id = ?",
            (loc_row["id"],),
        ).fetchall():
            if r["unit"] == (cap_unit or product["unit"]):
                total += r["qty_base"]
        if total + incoming_base > cap:
            raise BizError(
                "CAPACITY_EXCEEDED",
                f"库位 {loc_row['code']} 容量不足：上限 {cap} {cap_unit or product['unit']}，现有 {total}，本次入库 {incoming_base}",
                {"location_id": loc_row["id"], "capacity": cap, "current": total, "incoming": incoming_base},
            )


def _apply_stock_change(
    conn: sqlite3.Connection,
    *,
    doc_id: str,
    line_no: int,
    product: sqlite3.Row,
    loc_row: sqlite3.Row,
    kind: str,
    base_delta: int,
    now: str,
    source: str,
    request_id: str,
    emit_movement: bool = True,
) -> dict[str, int]:
    """Apply location & global stock delta for a non-transfer movement.

    base_delta > 0 means inbound; base_delta < 0 means outbound.
    """
    loc_before, _ = get_balance(conn, loc_row["warehouse_id"], loc_row["id"], product["sku"])
    loc_after = loc_before + base_delta
    if loc_after < 0:
        raise BizError(
            "INSUFFICIENT_STOCK",
            f"库位 {loc_row['code']} 库存不足：现有 {loc_before} {product['unit']}，需出库 {-base_delta} {product['unit']}",
            {"line_no": line_no, "sku": product["sku"], "location_id": loc_row["id"], "stock": loc_before, "requested": -base_delta},
        )
    prod_now = conn.execute("SELECT stock FROM products WHERE sku = ?", (product["sku"],)).fetchone()["stock"]
    global_after = prod_now + base_delta
    if global_after > MAX_SAFE_INTEGER:
        raise BizError("INVALID_ARGUMENT", "库存数量超出可精确处理范围")
    if global_after < 0:
        raise BizError("INSUFFICIENT_STOCK", f"全局库存不足：{product['sku']}", {"line_no": line_no, "sku": product["sku"]})

    if base_delta > 0:
        _check_capacity(conn, loc_row, product, base_delta)

    new_rev = set_balance(conn, loc_row["warehouse_id"], loc_row["id"], product["sku"], loc_after, now)
    conn.execute("UPDATE products SET stock = ?, updated_at = ? WHERE sku = ?", (global_after, now, product["sku"]))

    if emit_movement and base_delta != 0:
        conn.execute(
            "INSERT INTO wh_movements (document_id, line_no, warehouse_id, location_id, sku, name, unit, base_unit, kind, "
            "delta, location_before, location_after, stock_before, stock_after, source, request_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (doc_id, line_no, loc_row["warehouse_id"], loc_row["id"], product["sku"], product["name"],
             product["unit"], product["unit"], kind, base_delta, loc_before, loc_after, prod_now, global_after,
             source, request_id, now),
        )
    return {
        "location_before": loc_before,
        "location_after": loc_after,
        "stock_before": prod_now,
        "stock_after": global_after,
        "location_revision": new_rev,
    }


def _insert_document(
    conn: sqlite3.Connection,
    *,
    doc_id: str,
    kind: str,
    created_at: str,
    source: str,
    request_id: str,
    partner_id: str | None,
    partner: str | None,
    partner_snapshot: Any,
    warehouse_id: str,
    warehouse_name: str,
    note: str | None,
    total_cents: int,
    ref_document_id: str | None,
    lines: list[dict[str, Any]],
) -> None:
    ps_json = json.dumps(partner_snapshot, ensure_ascii=False, sort_keys=True) if partner_snapshot is not None else None
    conn.execute(
        "INSERT INTO wh_documents (id, kind, created_at, source, request_id, partner_id, partner, partner_snapshot, "
        "warehouse_id, warehouse_name, note, total_cents, ref_document_id, legacy) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
        (doc_id, kind, created_at, source, request_id, partner_id, partner, ps_json,
         warehouse_id, warehouse_name, note, total_cents, ref_document_id),
    )
    cols = (
        "document_id, line_no, sku, name, unit, quantity, unit_factor, base_unit, base_quantity, "
        "unit_price_cents, total_cents, price_source, price_rule_id, price_snapshot, warehouse_id, warehouse_name, "
        "location_id, location_code, location_name, stock_before, stock_after, location_before, location_after, "
        "from_warehouse_id, from_warehouse_name, from_location_id, from_location_code, "
        "to_warehouse_id, to_warehouse_name, to_location_id, to_location_code, "
        "book_quantity, counted_quantity, delta, reason, ref_document_id, ref_line_no, "
        "cost_unit_micros, cost_total_micros"
    )
    placeholders = ",".join(["?"] * len(cols.split(",")))
    for ln in lines:
        ps = ln.get("price_snapshot")
        ps_s = json.dumps(ps, ensure_ascii=False, sort_keys=True) if isinstance(ps, (dict, list)) else ps
        conn.execute(
            f"INSERT INTO wh_lines ({cols}) VALUES ({placeholders})",
            (
                doc_id, ln["line_no"], ln["sku"], ln["name"], ln["unit"], ln["quantity"], ln["unit_factor"],
                ln["base_unit"], ln["base_quantity"], ln.get("unit_price_cents", 0), ln.get("total_cents", 0),
                ln.get("price_source", "manual"), ln.get("price_rule_id"), ps_s,
                ln["warehouse_id"], ln.get("warehouse_name"), ln["location_id"], ln.get("location_code"),
                ln.get("location_name"), ln.get("stock_before", 0), ln.get("stock_after", 0),
                ln.get("location_before", 0), ln.get("location_after", 0),
                ln.get("from_warehouse_id"), ln.get("from_warehouse_name"),
                ln.get("from_location_id"), ln.get("from_location_code"),
                ln.get("to_warehouse_id"), ln.get("to_warehouse_name"),
                ln.get("to_location_id"), ln.get("to_location_code"),
                ln.get("book_quantity"), ln.get("counted_quantity"), ln.get("delta"),
                ln.get("reason"), ln.get("ref_document_id"), ln.get("ref_line_no"),
                ln.get("cost_unit_micros"), ln.get("cost_total_micros"),
            ),
        )
    try:
        from inventory.printing.share import ensure_tokens_in_conn
        ensure_tokens_in_conn(conn, [doc_id])
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Order normalization & execution
# ---------------------------------------------------------------------------

_ORDER_TOP_REQUIRED = {"request_id"}
_ORDER_TOP_OPTIONAL = {
    "sku", "name", "unit", "quantity", "unit_price_cents", "partner", "partner_id", "note",
    "warehouse_id", "location_id", "price_mode", "quote_ref", "lines", "reason", "ref_document_id", "ref_line_no",
}


def _normalize_order_input(kind: str, args: dict[str, Any]) -> tuple[dict[str, Any], str, str, list[dict[str, Any]], bool]:
    """Validate strict keys & line structure outside write txn. Returns (params, request_id, note, raw_lines, is_legacy_call)."""
    if kind == 'transfer':
        _check_keys(args, {'request_id', 'lines'}, {'note'})
    elif kind == 'stocktake':
        _check_keys(args, {'request_id', 'warehouse_id', 'lines'}, {'note', 'reason'})
        _clean_text(args["warehouse_id"], "warehouse_id", 64)
    elif kind.endswith('_return'):
        _check_keys(args, {'request_id', 'ref_document_id', 'lines'}, {'note', 'warehouse_id'})
    else:
        _check_keys(args, _ORDER_TOP_REQUIRED, _ORDER_TOP_OPTIONAL - {'reason', 'ref_document_id', 'ref_line_no'})
    if 'lines' in args and not isinstance(args['lines'], list):
        raise BizError('INVALID_ARGUMENT', 'lines 必须是明细数组')
    request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
    note = _opt_text(args, "note", MAX_NOTE_LEN)
    partner_id, partner = _partner_fields(args)
    if kind in ("transfer", "stocktake") and (partner_id is not None or partner is not None):
        raise BizError("INVALID_ARGUMENT", f"{kind} 不支持往来方字段 partner/partner_id")
    if "reason" in args and args["reason"] is not None and kind != "stocktake":
        raise BizError("INVALID_ARGUMENT", "字段 reason 仅用于 stocktake")

    has_lines = "lines" in args and args["lines"] is not None
    top_product_keys = {"sku", "name", "quantity", "unit_price_cents", "unit", "price_mode", "quote_ref"} & set(args)
    if has_lines and top_product_keys:
        raise BizError("INVALID_ARGUMENT", "不能同时传顶层商品字段与 lines；请只使用其中一种格式")
    if kind in ("transfer", "stocktake") and not has_lines:
        raise BizError("INVALID_ARGUMENT", f"{kind} 必须使用 lines 提交明细")

    raw_lines: list[dict[str, Any]] = []
    is_legacy_call = False
    if has_lines:
        if not isinstance(args["lines"], list) or not args["lines"]:
            raise BizError("INVALID_ARGUMENT", "lines 必须是非空数组")
        if len(args["lines"]) > 500:
            raise BizError("INVALID_ARGUMENT", "单次单据明细不能超过 500 行")
        for raw in args["lines"]:
            if not isinstance(raw, dict):
                raise BizError("INVALID_ARGUMENT", "lines 的每一行必须是对象")
            if kind == "transfer":
                _check_keys(raw, TRANSFER_FIELDS | {"unit", "quantity"}, {"sku", "name"})
            elif kind == "stocktake":
                _check_keys(raw, {"location_id", "counted_quantity", "expected_revision"}, {"sku", "name", "reason"})
            elif kind in ("purchase", "sale"):
                _check_keys(raw, {"unit", "quantity"}, TRADE_LINE)
            unknown = sorted(set(raw) - LINE_FIELDS[kind])
            if unknown:
                raise BizError("INVALID_ARGUMENT", f"明细行存在未知字段：{', '.join(unknown)}", {"unknown_fields": unknown})
            raw_lines.append(dict(raw))
    else:
        is_legacy_call = True
        legacy_required = {"quantity", "request_id"} if kind in ("sale_return", "purchase_return") else {"unit", "quantity", "request_id"}
        missing = sorted(legacy_required - set(args))
        if missing:
            raise BizError("INVALID_ARGUMENT", f"缺少必填字段：{', '.join(missing)}", {"missing_fields": missing})
        line_in = {k: args[k] for k in ("sku", "name", "unit", "quantity", "unit_price_cents", "price_mode", "quote_ref", "warehouse_id", "location_id", "ref_line_no") if k in args}
        raw_lines.append(line_in)

    # Top-level line defaults merged into each line where applicable.
    top_loc = args.get("location_id")
    top_wh = args.get("warehouse_id")
    header_wh_id = _clean_text(top_wh, "warehouse_id", 64) if top_wh is not None else None
    header_loc_id = _clean_text(top_loc, "location_id", 64) if top_loc is not None else None
    header_unit_price = args.get("unit_price_cents")
    if header_unit_price is not None:
        header_unit_price = _int_in_range(header_unit_price, "unit_price_cents", 1, MAX_PRICE_CENTS)
    header_reason = _opt_text(args, "reason", MAX_NOTE_LEN)

    norm_input_lines = []
    for raw in raw_lines:
        if kind == "stocktake":
            sel_key, sel_val = _product_selector(raw)
            counted = _int_in_range(raw.get("counted_quantity"), "counted_quantity", 0, MAX_QUANTITY)
            exp_rev = _int_in_range(raw["expected_revision"], "expected_revision", 0, MAX_QUANTITY)
            _clean_text(raw["location_id"], "location_id", 64)
            reason = _opt_text(raw, "reason", MAX_NOTE_LEN) or header_reason
            loc = raw.get("location_id", header_loc_id)
            loc = _clean_text(loc, "location_id", 64) if loc is not None else None
            norm_input_lines.append({
                sel_key: sel_val, "counted_quantity": counted, "expected_revision": exp_rev,
                "reason": reason, "location_id": loc, "warehouse_id": header_wh_id,
            })
        elif kind == "transfer":
            sel_key, sel_val = _product_selector(raw)
            unit = _clean_text(raw["unit"], "unit", MAX_UNIT_LEN) if raw.get("unit") is not None else None
            qty = _int_in_range(raw.get("quantity"), "quantity", 1, MAX_QUANTITY)
            for field in TRANSFER_FIELDS | {"unit"}:
                _clean_text(raw[field], field, 64)
            fwh = raw.get("from_warehouse_id", header_wh_id)
            floc = raw.get("from_location_id", header_loc_id)
            twh = raw.get("to_warehouse_id")
            tloc = raw.get("to_location_id")
            fwh = _clean_text(fwh, "from_warehouse_id", 64) if fwh is not None else None
            floc = _clean_text(floc, "from_location_id", 64) if floc is not None else None
            twh = _clean_text(twh, "to_warehouse_id", 64) if twh is not None else None
            tloc = _clean_text(tloc, "to_location_id", 64) if tloc is not None else None
            norm_input_lines.append({
                sel_key: sel_val, "unit": unit, "quantity": qty,
                "from_warehouse_id": fwh, "from_location_id": floc,
                "to_warehouse_id": twh, "to_location_id": tloc,
            })
        elif kind in ("sale_return", "purchase_return"):
            if "sku" in raw and "name" in raw:
                raise BizError("INVALID_ARGUMENT", "退货明细只能指定一种商品标识")
            ref_line = _int_in_range(raw["ref_line_no"], "ref_line_no", 1, 100000) if "ref_line_no" in raw else None
            qty = _int_in_range(raw.get("quantity"), "quantity", 1, MAX_QUANTITY)
            sku = _clean_text(raw["sku"], "sku", MAX_SKU_LEN) if raw.get("sku") is not None else None
            unit = _clean_text(raw["unit"], "unit", MAX_UNIT_LEN) if raw.get("unit") is not None else None
            loc = raw.get("location_id")
            wh = raw.get("warehouse_id", header_wh_id)
            norm_input_lines.append({
                "name": _opt_text(raw, "name", MAX_NAME_LEN), "ref_line_no": ref_line, "quantity": qty, "sku": sku, "unit": unit,
                "warehouse_id": _clean_text(wh, "warehouse_id", 64) if wh is not None else None,
                "location_id": _clean_text(loc, "location_id", 64) if loc is not None else None,
            })
        else:
            # purchase / sale
            _clean_text(raw.get("unit"), "unit", MAX_UNIT_LEN)
            sel_key, sel_val = _product_selector(raw)
            unit = _clean_text(raw["unit"], "unit", MAX_UNIT_LEN) if raw.get("unit") is not None else None
            qty = _int_in_range(raw.get("quantity"), "quantity", 1, MAX_QUANTITY)
            price = raw.get("unit_price_cents", header_unit_price if header_unit_price is not None else None)
            if price is not None:
                price = _int_in_range(price, "unit_price_cents", 1, MAX_PRICE_CENTS)
            pm = _opt_text(raw, "price_mode", 16) or ("manual" if price is not None else "auto")
            if pm not in ("manual", "auto"):
                raise BizError("INVALID_ARGUMENT", "price_mode 只能是 manual 或 auto")
            quote_ref = _opt_text(raw, "quote_ref", 200)
            if pm == "manual" and (price is None or quote_ref is not None):
                raise BizError("INVALID_ARGUMENT", "手工价必须提供成交单价且不附自动报价引用")
            loc = raw.get("location_id", header_loc_id)
            wh = raw.get("warehouse_id", header_wh_id)
            loc = _clean_text(loc, "location_id", 64) if loc is not None else None
            wh = _clean_text(wh, "warehouse_id", 64) if wh is not None else None
            norm_input_lines.append({
                sel_key: sel_val, "unit": unit, "quantity": qty, "unit_price_cents": price,
                "price_mode": pm, "quote_ref": quote_ref, "warehouse_id": wh, "location_id": loc,
            })

    ref_doc_id = None
    if kind in ("sale_return", "purchase_return"):
        ref_doc_id = args.get("ref_document_id") or (raw_lines[0].get("ref_document_id") if raw_lines else None)
        if not ref_doc_id:
            raise BizError("INVALID_ARGUMENT", "退货必须提供原单引用 ref_document_id")
        ref_doc_id = _clean_text(ref_doc_id, "ref_document_id", 100)

    # Build canonical params preserving legacy exact hash when legacy single-line shape is used.
    if is_legacy_call and kind in ("purchase", "sale") and header_wh_id is None and header_loc_id is None \
        and partner_id is None and norm_input_lines[0]["price_mode"] == "manual" and not norm_input_lines[0]["quote_ref"]:
        params = {
            "selector": {next(k for k in ("sku", "name") if k in norm_input_lines[0]): norm_input_lines[0][next(k for k in ("sku", "name") if k in norm_input_lines[0])]},
            "unit": norm_input_lines[0]["unit"],
            "quantity": norm_input_lines[0]["quantity"],
            "unit_price_cents": norm_input_lines[0]["unit_price_cents"],
            "partner": partner,
            "note": note,
        }
    else:
        params = {
            "kind": kind, "partner_id": partner_id, "partner": partner, "note": note,
            "lines": norm_input_lines, "ref_document_id": ref_doc_id,
        }
        if kind in ("purchase", "sale"):
            params["warehouse_id"] = header_wh_id
            params["location_id"] = header_loc_id
    return params, request_id, note, norm_input_lines, is_legacy_call


def _execute_posting(
    svc: Any,
    kind: str,
    params: dict[str, Any],
    request_id: str,
    note: str | None,
    raw_lines: list[dict[str, Any]],
    source: str,
    dry_run: bool,
    _tool_override: str | None = None,
    preferred_doc_id: str | None = None,
) -> dict[str, Any]:
    def run(conn: sqlite3.Connection) -> dict[str, Any]:
        # Resolve optional integrations only after the idempotency check.
        trade_mod = get_trade_module() if kind in ("purchase", "sale", "transfer") else None
        from inventory.cost import integration as cost_mod
        if kind in ("purchase", "sale"):
            for ln in raw_lines:
                if trade_mod is None and (params.get("partner_id") is not None or ln.get("price_mode") == "auto"):
                    raise BizError("TRADE_MODULE_REQUIRED", "未接入客户价格模块，请使用基础单位和明确的手工价。")
                if ln.get("price_mode") == "auto" and (not ln.get("quote_ref") or ln.get("unit_price_cents") is not None):
                    raise BizError("INVALID_ARGUMENT", "自动价需提供有效的报价引用，不得同时传入手工价。")
        now = _now_iso()
        if preferred_doc_id and not dry_run:
            doc_id = preferred_doc_id
            if conn.execute("SELECT 1 FROM wh_documents WHERE id = ?", (doc_id,)).fetchone() is not None:
                raise BizError("DOC_NO_CONFLICT", f"单据编号已存在：{doc_id}，请修改单据编号后再过账", {"doc_no": doc_id})
        else:
            doc_id = _new_doc_id(kind, conn)
        partner_id = params.get("partner_id")
        partner = params.get("partner")
        partner_snapshot = None
        lines_out: list[dict[str, Any]] = []
        main_wh_row = None
        default_loc_used = False

        if kind in ("purchase", "sale"):
            trade_result = None
            if trade_mod is not None:
                prepared_input = []
                for raw in raw_lines:
                    sel_key = "sku" if "sku" in raw else "name"
                    prod = _lookup_product(conn, sel_key, raw[sel_key])
                    row_in = {
                        "sku": prod["sku"],
                        "unit": raw["unit"] if raw.get("unit") is not None else prod["unit"],
                        "quantity": raw["quantity"],
                        "price_mode": raw["price_mode"],
                    }
                    if raw.get("unit_price_cents") is not None:
                        row_in["unit_price_cents"] = raw["unit_price_cents"]
                    if raw.get("quote_ref"):
                        row_in["quote_ref"] = raw["quote_ref"]
                    if raw.get("warehouse_id"):
                        row_in["warehouse_id"] = raw["warehouse_id"]
                    if raw.get("location_id"):
                        row_in["location_id"] = raw["location_id"]
                    prepared_input.append(row_in)
                trade_result = trade_mod.prepare_trade(
                    conn, kind, partner_id, partner, prepared_input, as_of=local_biz_date(), source=source
                )
                if trade_result.get("partner_id") is not None or trade_result.get("partner") is not None:
                    partner_id = trade_result.get("partner_id")
                    partner = trade_result.get("partner")
                    partner_snapshot = trade_result.get("partner_snapshot")
                t_lines = trade_result["lines"]
                if len(t_lines) != len(raw_lines):
                    raise BizError("INVALID_TRADE_RESULT", "报价与开单行数不一致")
            else:
                t_lines = None

            total_cents = 0
            for idx, raw in enumerate(raw_lines):
                line_no = idx + 1
                try:
                    if t_lines is not None:
                        tln = dict(t_lines[idx])
                        prod = _lookup_product(conn, "sku", tln["sku"])
                        unit = tln["unit"]
                        qty = _int_in_range(tln["quantity"], "quantity", 1, MAX_QUANTITY)
                        factor = _int_in_range(tln["unit_factor"], "unit_factor", 1, MAX_QUANTITY)
                        base_unit = tln["base_unit"]
                        base_qty = _int_in_range(tln["base_quantity"], "base_quantity", 1, MAX_SAFE_INTEGER)
                        price = _int_in_range(tln["unit_price_cents"], "unit_price_cents", 1, MAX_PRICE_CENTS)
                        total = qty * price
                        if (tln["sku"] != prepared_input[idx]["sku"] or unit != raw["unit"] or qty != raw["quantity"]
                                or base_unit != prod["unit"] or base_qty != qty * factor or total != tln["total_cents"]):
                            raise BizError("INVALID_TRADE_RESULT", "成交明细与原请求、换算数量或行金额不符")
                        price_source = tln.get("price_source", "manual")
                        price_rule_id = tln.get("price_rule_id")
                        price_snapshot = tln.get("price_snapshot")
                        name = tln.get("name", prod["name"])
                        wh_in, loc_in = raw.get("warehouse_id"), raw.get("location_id")
                    else:
                        prod = _lookup_product(conn, "sku" if "sku" in raw else "name", raw.get("sku", raw.get("name")))
                        unit = raw["unit"] or prod["unit"]
                        factor = _unit_factor_for(conn, prod, unit, None)
                        qty = raw["quantity"]
                        base_unit = prod["unit"]
                        base_qty = qty * factor
                        price = raw.get("unit_price_cents")
                        if price is None or price <= 0:
                            raise BizError("INVALID_ARGUMENT", "未接入 trade 模块时必须显式提供正整数 unit_price_cents")
                        total = qty * price
                        price_source, price_rule_id, price_snapshot = "manual", None, None
                        name = prod["name"]
                        wh_in, loc_in = raw.get("warehouse_id"), raw.get("location_id")

                    wh_row, loc_row, defaulted = _resolve_location(conn, wh_in, loc_in)
                    if defaulted:
                        default_loc_used = True
                    if main_wh_row is None:
                        main_wh_row = wh_row

                    if total_cents + total > MAX_SAFE_INTEGER:
                        raise BizError("INVALID_ARGUMENT", "整单金额超出可精确处理范围，请拆单")
                    delta_base = base_qty if kind == "purchase" else -base_qty
                    st = _apply_stock_change(
                        conn, doc_id=doc_id, line_no=line_no, product=prod, loc_row=loc_row,
                        kind=kind, base_delta=delta_base, now=now, source=source, request_id=request_id,
                    )
                    if kind == "purchase":
                        cost_info = cost_mod.on_purchase(conn, prod["sku"], base_qty, total)
                        cost_total_signed = cost_info["cost_total_micros"]
                    else:
                        cost_info = cost_mod.on_outbound(conn, prod["sku"], base_qty)
                        cost_total_signed = -cost_info["cost_total_micros"]
                    total_cents += total
                    lines_out.append({
                        "line_no": line_no, "sku": prod["sku"], "name": name, "unit": unit, "quantity": qty,
                        "unit_factor": factor, "base_unit": base_unit, "base_quantity": base_qty,
                        "unit_price_cents": price, "total_cents": total, "price_source": price_source,
                        "price_rule_id": price_rule_id, "price_snapshot": price_snapshot,
                        "warehouse_id": wh_row["id"], "warehouse_name": wh_row["name"],
                        "location_id": loc_row["id"], "location_code": loc_row["code"], "location_name": loc_row["name"],
                        "cost_unit_micros": cost_info["cost_unit_micros"], "cost_total_micros": cost_total_signed,
                        **st,
                    })
                except BizError as exc:
                    details = dict(exc.details) if isinstance(exc.details, dict) else {}
                    details["line_no"] = line_no
                    raise BizError(exc.code, f"第 {line_no} 行：{exc.message}", details) from exc

            if kind == "sale" and partner_id:
                from inventory.finance.service import check_credit_limit
                check_credit_limit(conn, partner_id, total_cents)
            _insert_document(
                conn, doc_id=doc_id, kind=kind, created_at=now, source=source, request_id=request_id,
                partner_id=partner_id, partner=partner, partner_snapshot=partner_snapshot,
                warehouse_id=main_wh_row["id"], warehouse_name=main_wh_row["name"], note=note,
                total_cents=total_cents, ref_document_id=None, lines=lines_out,
            )
            out = _load_document(conn, doc_id)
            if default_loc_used:
                out["default_location_used"] = True
            return out

        if kind == "transfer":
            total_cents = 0
            for idx, raw in enumerate(raw_lines):
                line_no = idx + 1
                try:
                    prod = _lookup_product(conn, "sku" if "sku" in raw else "name", raw.get("sku", raw.get("name")))
                    unit = raw.get("unit") or prod["unit"]
                    factor = _unit_factor_for(conn, prod, unit, trade_mod)
                    qty = raw["quantity"]
                    base_qty = qty * factor
                    if base_qty <= 0 or base_qty > 10**15:
                        raise BizError("INVALID_ARGUMENT", "基础数量超出安全范围")
                    fwh, floc, _ = _resolve_location(conn, raw.get("from_warehouse_id"), raw.get("from_location_id"))
                    twh, tloc, _ = _resolve_location(conn, raw.get("to_warehouse_id"), raw.get("to_location_id"))
                    if floc["id"] == tloc["id"]:
                        raise BizError("INVALID_ARGUMENT", "调拨源库位与目标库位不能相同")
                    if main_wh_row is None:
                        main_wh_row = fwh

                    # Global stock unchanged; verify source location stock sufficient.
                    loc_before_f, _ = get_balance(conn, fwh["id"], floc["id"], prod["sku"])
                    loc_after_f = loc_before_f - base_qty
                    if loc_after_f < 0:
                        raise BizError(
                            "INSUFFICIENT_STOCK",
                            f"源库位 {floc['code']} 库存不足：现有 {loc_before_f} {prod['unit']}，调拨 {base_qty} {prod['unit']}",
                            {"line_no": line_no, "location_id": floc["id"], "stock": loc_before_f, "requested": base_qty},
                        )
                    _check_capacity(conn, tloc, prod, base_qty)
                    loc_before_t, _ = get_balance(conn, twh["id"], tloc["id"], prod["sku"])
                    loc_after_t = loc_before_t + base_qty
                    global_stock = prod["stock"]  # unchanged

                    set_balance(conn, fwh["id"], floc["id"], prod["sku"], loc_after_f, now)
                    set_balance(conn, twh["id"], tloc["id"], prod["sku"], loc_after_t, now)
                    conn.execute("UPDATE products SET updated_at = ? WHERE sku = ?", (now, prod["sku"]))

                    # Two opposite movements on the same line_no, in the same transaction.
                    for loc_r, delta, lb, la in (
                        (floc, -base_qty, loc_before_f, loc_after_f),
                        (tloc, base_qty, loc_before_t, loc_after_t),
                    ):
                        conn.execute(
                            "INSERT INTO wh_movements (document_id, line_no, warehouse_id, location_id, sku, name, unit, base_unit, kind, "
                            "delta, location_before, location_after, stock_before, stock_after, source, request_id, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'transfer', ?, ?, ?, ?, ?, ?, ?, ?)",
                            (doc_id, line_no, loc_r["warehouse_id"], loc_r["id"], prod["sku"], prod["name"],
                             prod["unit"], prod["unit"], delta, lb, la, global_stock, global_stock, source, request_id, now),
                        )

                    lines_out.append({
                        "line_no": line_no, "sku": prod["sku"], "name": prod["name"], "unit": unit, "quantity": qty,
                        "unit_factor": factor, "base_unit": prod["unit"], "base_quantity": base_qty,
                        "unit_price_cents": 0, "total_cents": 0, "price_source": "manual",
                        "warehouse_id": fwh["id"], "warehouse_name": fwh["name"],
                        "location_id": floc["id"], "location_code": floc["code"], "location_name": floc["name"],
                        "stock_before": global_stock, "stock_after": global_stock,
                        "location_before": loc_before_f, "location_after": loc_after_f,
                        "from_warehouse_id": fwh["id"], "from_warehouse_name": fwh["name"],
                        "from_location_id": floc["id"], "from_location_code": floc["code"],
                        "to_warehouse_id": twh["id"], "to_warehouse_name": twh["name"],
                        "to_location_id": tloc["id"], "to_location_code": tloc["code"],
                    })
                except BizError as exc:
                    details = dict(exc.details) if isinstance(exc.details, dict) else {}
                    details["line_no"] = line_no
                    raise BizError(exc.code, f"第 {line_no} 行：{exc.message}", details) from exc

            _insert_document(
                conn, doc_id=doc_id, kind="transfer", created_at=now, source=source, request_id=request_id,
                partner_id=None, partner=None, partner_snapshot=None,
                warehouse_id=main_wh_row["id"], warehouse_name=main_wh_row["name"], note=note,
                total_cents=0, ref_document_id=None, lines=lines_out,
            )
            return _load_document(conn, doc_id)

        if kind == "stocktake":
            counted_keys = set()
            for idx, raw in enumerate(raw_lines):
                line_no = idx + 1
                try:
                    prod = _lookup_product(conn, "sku" if "sku" in raw else "name", raw.get("sku", raw.get("name")))
                    wh_row, loc_row, defaulted = _resolve_location(conn, raw.get("warehouse_id"), raw.get("location_id"))
                    if defaulted:
                        default_loc_used = True
                    if main_wh_row is None:
                        main_wh_row = wh_row
                    key = (loc_row["id"], prod["sku"])
                    if key in counted_keys:
                        raise BizError("INVALID_ARGUMENT", "同一商品和库位不可在一张盘点单内重复盘点")
                    counted_keys.add(key)
                    book_qty, cur_rev = get_balance(conn, wh_row["id"], loc_row["id"], prod["sku"])
                    exp_rev = raw.get("expected_revision")
                    if exp_rev is not None and exp_rev != cur_rev:
                        raise BizError(
                            "STOCK_CHANGED",
                            f"库位 {loc_row['code']} 商品 {prod['sku']} 库存版本已变化：期望 revision={exp_rev}，当前 {cur_rev}，请重新盘点复核",
                            {"line_no": line_no, "sku": prod["sku"], "location_id": loc_row["id"], "expected_revision": exp_rev, "current_revision": cur_rev},
                        )
                    counted = raw["counted_quantity"]
                    delta = counted - book_qty
                    prod_row_now = conn.execute("SELECT stock FROM products WHERE sku = ?", (prod["sku"],)).fetchone()
                    g_before = prod_row_now["stock"]
                    g_after = g_before + delta
                    if delta != 0:
                        if loc_row["object_type"] not in BALANCE_TYPES:
                            raise BizError("LOCATION_NOT_STOCKABLE", f"库位 {loc_row['code']} 不可持有库存")
                        st = _apply_stock_change(
                            conn, doc_id=doc_id, line_no=line_no, product=prod, loc_row=loc_row,
                            kind="stocktake", base_delta=delta, now=now, source=source, request_id=request_id,
                            emit_movement=True,
                        )
                        # Override movement kind label already 'stocktake'; adjust location_before/after for clarity.
                        loc_after_val = st["location_after"]
                    else:
                        loc_after_val = book_qty
                        # Difference 0: record audit line, no fake movement.
                    cost_info = cost_mod.on_stocktake(conn, prod["sku"], delta)

                    lines_out.append({
                        "line_no": line_no, "sku": prod["sku"], "name": prod["name"], "unit": prod["unit"],
                        "quantity": counted, "unit_factor": 1, "base_unit": prod["unit"], "base_quantity": counted,
                        "unit_price_cents": 0, "total_cents": 0, "price_source": "manual",
                        "warehouse_id": wh_row["id"], "warehouse_name": wh_row["name"],
                        "location_id": loc_row["id"], "location_code": loc_row["code"], "location_name": loc_row["name"],
                        "book_quantity": book_qty, "counted_quantity": counted, "delta": delta,
                        "reason": raw.get("reason"), "stock_before": g_before, "stock_after": g_after,
                        "location_before": book_qty, "location_after": loc_after_val,
                        "cost_unit_micros": cost_info["cost_unit_micros"], "cost_total_micros": cost_info["cost_total_micros"],
                    })
                except BizError as exc:
                    details = dict(exc.details) if isinstance(exc.details, dict) else {}
                    details["line_no"] = line_no
                    raise BizError(exc.code, f"第 {line_no} 行：{exc.message}", details) from exc

            _insert_document(
                conn, doc_id=doc_id, kind="stocktake", created_at=now, source=source, request_id=request_id,
                partner_id=None, partner=None, partner_snapshot=None,
                warehouse_id=main_wh_row["id"], warehouse_name=main_wh_row["name"], note=note,
                total_cents=0, ref_document_id=None, lines=lines_out,
            )
            out = _load_document(conn, doc_id)
            if default_loc_used:
                out["default_location_used"] = True
            return out

        if kind in ("sale_return", "purchase_return"):
            ref_doc_id = params["ref_document_id"]
            orig_doc = conn.execute("SELECT * FROM wh_documents WHERE id = ?", (ref_doc_id,)).fetchone()
            expected_orig_kind = "sale" if kind == "sale_return" else "purchase"
            if orig_doc is None:
                raise BizError("DOCUMENT_NOT_FOUND", f"退货原单不存在：{ref_doc_id}", {"ref_document_id": ref_doc_id})
            if orig_doc["kind"] != expected_orig_kind:
                raise BizError(
                    "DOCUMENT_KIND_MISMATCH",
                    f"{kind} 只能关联原 {expected_orig_kind} 单，原单 {ref_doc_id} 类型为 {orig_doc['kind']}",
                    {"ref_document_id": ref_doc_id, "ref_kind": orig_doc["kind"]},
                )
            partner_id = orig_doc["partner_id"]
            partner = orig_doc["partner"]
            partner_snapshot = json.loads(orig_doc["partner_snapshot"]) if orig_doc["partner_snapshot"] else None
            total_cents = 0

            # The current return is not yet in wh_lines; include its earlier rows in the cap.
            current_returns: dict[int, int] = {}
            for idx, raw in enumerate(raw_lines):
                line_no = idx + 1
                ref_line_no = raw["ref_line_no"]
                if ref_line_no is None:
                    if conn.execute("SELECT 1 FROM wh_lines WHERE document_id=? AND line_no>1", (ref_doc_id,)).fetchone():
                        raise BizError("INVALID_ARGUMENT", "多行原单退货需指定原单行号", {"line_no": line_no})
                    ref_line_no = 1
                try:
                    orig_ln = conn.execute(
                        "SELECT * FROM wh_lines WHERE document_id = ? AND line_no = ?",
                        (ref_doc_id, ref_line_no),
                    ).fetchone()
                    if orig_ln is None:
                        raise BizError("DOCUMENT_LINE_NOT_FOUND", f"原单 {ref_doc_id} 不存在第 {ref_line_no} 行", {"ref_line_no": ref_line_no})
                    if raw.get("name") is not None and raw["name"] != orig_ln["name"]:
                        raise BizError("INVALID_ARGUMENT", "退货商品名称与原单行不一致")
                    if raw.get("sku") is not None and raw["sku"] != orig_ln["sku"]:
                        raise BizError("INVALID_ARGUMENT", f"退货商品 {raw['sku']} 与原行商品 {orig_ln['sku']} 不一致")
                    if raw.get("unit") is not None and raw["unit"] != orig_ln["unit"]:
                        raise BizError("UNIT_MISMATCH", f"退货须按原交易单位“{orig_ln['unit']}”退，不支持“{raw['unit']}”")

                    qty = raw["quantity"]
                    factor = orig_ln["unit_factor"]
                    base_qty = qty * factor
                    orig_base_qty = orig_ln["base_quantity"]
                    returned_row = conn.execute(
                        "SELECT COALESCE(SUM(l.base_quantity), 0) AS s FROM wh_lines l "
                        "JOIN wh_documents d ON d.id = l.document_id "
                        "WHERE d.kind = ? AND l.ref_document_id = ? AND l.ref_line_no = ?",
                        (kind, ref_doc_id, ref_line_no),
                    ).fetchone()
                    already_returned = int(returned_row["s"]) + current_returns.get(ref_line_no, 0)
                    current_returns[ref_line_no] = current_returns.get(ref_line_no, 0) + base_qty
                    if already_returned + base_qty > orig_base_qty:
                        raise BizError(
                            "RETURN_EXCEEDS_ORIGINAL",
                            f"原单第 {ref_line_no} 行可退余量不足：原基础数量 {orig_base_qty}，已退 {already_returned}，本次 {base_qty}（{orig_ln['base_unit']}）",
                            {"ref_document_id": ref_doc_id, "ref_line_no": ref_line_no,
                             "original_base_quantity": orig_base_qty, "returned_base_quantity": already_returned, "requested_base_quantity": base_qty},
                        )

                    # Resolve location: override or original line's warehouse/location.
                    wh_in = raw.get("warehouse_id") or orig_ln["warehouse_id"]
                    loc_in = raw.get("location_id")
                    if loc_in is None and wh_in == orig_ln["warehouse_id"]:
                        loc_in = orig_ln["location_id"]
                    wh_row, loc_row, _ = _resolve_location(conn, wh_in, loc_in)
                    if main_wh_row is None:
                        main_wh_row = wh_row

                    prod = _lookup_product(conn, "sku", orig_ln["sku"])
                    # sale_return puts stock back (inbound); purchase_return takes stock out to supplier (outbound).
                    base_delta = base_qty if kind == "sale_return" else -base_qty
                    st = _apply_stock_change(
                        conn, doc_id=doc_id, line_no=line_no, product=prod, loc_row=loc_row,
                        kind=kind, base_delta=base_delta, now=now, source=source, request_id=request_id,
                    )
                    orig_cost_unit = orig_ln["cost_unit_micros"] if "cost_unit_micros" in orig_ln.keys() else None
                    if kind == "sale_return":
                        unit_cost = orig_cost_unit if orig_cost_unit is not None else cost_mod.current_state(conn, prod["sku"])["avg_cost_micros"]
                        cost_info = cost_mod.on_inbound_at(conn, prod["sku"], base_qty, unit_cost)
                        cost_total_signed = cost_info["cost_total_micros"]
                    else:
                        if orig_cost_unit is not None:
                            cost_info = cost_mod.on_outbound_at(conn, prod["sku"], base_qty, orig_cost_unit)
                        else:
                            cost_info = cost_mod.on_outbound(conn, prod["sku"], base_qty)
                        cost_total_signed = -cost_info["cost_total_micros"]
                    price = orig_ln["unit_price_cents"]
                    total = qty * price
                    total_cents += total
                    lines_out.append({
                        "line_no": line_no, "sku": prod["sku"], "name": orig_ln["name"], "unit": orig_ln["unit"],
                        "quantity": qty, "unit_factor": factor, "base_unit": orig_ln["base_unit"], "base_quantity": base_qty,
                        "unit_price_cents": price, "total_cents": total, "price_source": orig_ln["price_source"],
                        "price_rule_id": orig_ln["price_rule_id"],
                        "price_snapshot": json.loads(orig_ln["price_snapshot"]) if orig_ln["price_snapshot"] and orig_ln["price_snapshot"].startswith(("{", "[")) else orig_ln["price_snapshot"],
                        "warehouse_id": wh_row["id"], "warehouse_name": wh_row["name"],
                        "location_id": loc_row["id"], "location_code": loc_row["code"], "location_name": loc_row["name"],
                        "ref_document_id": ref_doc_id, "ref_line_no": ref_line_no,
                        "cost_unit_micros": cost_info["cost_unit_micros"], "cost_total_micros": cost_total_signed,
                        **st,
                    })
                except BizError as exc:
                    details = dict(exc.details) if isinstance(exc.details, dict) else {}
                    details["line_no"] = line_no
                    raise BizError(exc.code, f"第 {line_no} 行：{exc.message}", details) from exc

            _insert_document(
                conn, doc_id=doc_id, kind=kind, created_at=now, source=source, request_id=request_id,
                partner_id=partner_id, partner=partner, partner_snapshot=partner_snapshot,
                warehouse_id=main_wh_row["id"], warehouse_name=main_wh_row["name"], note=note,
                total_cents=total_cents, ref_document_id=ref_doc_id, lines=lines_out,
            )
            return _load_document(conn, doc_id)

        raise BizError("INVALID_ARGUMENT", f"不支持的单据类型：{kind}")

    return svc._write_op(_tool_override or kind, request_id, params, source, dry_run, run)


# ---------------------------------------------------------------------------
# Read helpers: unified documents and movements (never double count legacy)
# ---------------------------------------------------------------------------

def _line_from_row(r: sqlite3.Row) -> dict[str, Any]:
    ps = r["price_snapshot"]
    if isinstance(ps, str) and ps:
        try:
            ps = json.loads(ps)
        except json.JSONDecodeError:
            pass
    d = {
        "line_no": r["line_no"], "sku": r["sku"], "name": r["name"], "unit": r["unit"],
        "quantity": r["quantity"], "unit_factor": r["unit_factor"], "base_unit": r["base_unit"],
        "base_quantity": r["base_quantity"], "unit_price_cents": r["unit_price_cents"],
        "total_cents": r["total_cents"], "price_source": r["price_source"], "price_rule_id": r["price_rule_id"],
        "price_snapshot": ps, "warehouse_id": r["warehouse_id"], "warehouse_name": r["warehouse_name"],
        "location_id": r["location_id"], "location_code": r["location_code"],
    }
    for extra in ("location_name", "stock_before", "stock_after", "location_before", "location_after",
                  "from_warehouse_id", "from_warehouse_name", "from_location_id", "from_location_code",
                  "to_warehouse_id", "to_warehouse_name", "to_location_id", "to_location_code",
                  "book_quantity", "counted_quantity", "delta", "reason", "ref_document_id", "ref_line_no",
                  "cost_unit_micros", "cost_total_micros"):
        val = r[extra]
        if val is not None:
            d[extra] = val
    return d


def _doc_from_row(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    lines = [_line_from_row(r) for r in conn.execute(
        "SELECT * FROM wh_lines WHERE document_id = ? ORDER BY line_no ASC", (row["id"],)
    ).fetchall()]
    ps = json.loads(row["partner_snapshot"]) if row["partner_snapshot"] else None
    d = {
        "id": row["id"], "kind": row["kind"], "created_at": row["created_at"], "source": row["source"],
        "request_id": row["request_id"], "partner_id": row["partner_id"], "partner": row["partner"],
        "partner_snapshot": ps, "warehouse_id": row["warehouse_id"], "warehouse_name": row["warehouse_name"],
        "note": row["note"], "total_cents": row["total_cents"], "lines": lines,
    }
    if row["ref_document_id"] is not None:
        d["ref_document_id"] = row["ref_document_id"]
    if len(lines) == 1:
        ln = lines[0]
        for k in ("sku", "name", "unit", "quantity", "unit_price_cents", "total_cents", "stock_before", "stock_after",
                  "location_before", "location_after"):
            if k in ln:
                d[k] = ln[k]
    return d


def _load_document(conn: sqlite3.Connection, doc_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM wh_documents WHERE id = ?", (doc_id,)).fetchone()
    if row is None:
        raise BizError("DOCUMENT_NOT_FOUND", f"未找到单据：{doc_id}", {"id": doc_id})
    return _doc_from_row(conn, row)


def get_document(svc: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
    _check_keys(args, {"id"})
    doc_id = _clean_text(args["id"], "id", 100)
    with svc.store.read() as conn:
        row = conn.execute("SELECT * FROM wh_documents WHERE id = ?", (doc_id,)).fetchone()
        if row is None:
            raise BizError("DOCUMENT_NOT_FOUND", f"未找到单据：{doc_id}", {"id": doc_id})
        return {"ok": True, "data": _doc_from_row(conn, row)}


def list_documents(svc: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
    _check_keys(args, set(), {"sku", "kind", "limit", "warehouse_id", "offset"})
    clauses, bind = [], []
    if args.get("kind") is not None:
        kind = args["kind"]
        if kind not in ORDER_KINDS:
            raise BizError("INVALID_ARGUMENT", f"字段 kind 只能是 {'/'.join(ORDER_KINDS)} 之一")
        clauses.append("d.kind = ?")
        bind.append(kind)
    if args.get("warehouse_id") is not None:
        wh_id = _clean_text(args["warehouse_id"], "warehouse_id", 64)
        clauses.append("EXISTS (SELECT 1 FROM wh_lines w WHERE w.document_id=d.id AND (w.warehouse_id=? OR w.to_warehouse_id=?))")
        bind.extend((wh_id, wh_id))
    sku = _opt_text(args, "sku", MAX_SKU_LEN)
    if sku is not None:
        clauses.append("EXISTS (SELECT 1 FROM wh_lines l WHERE l.document_id = d.id AND l.sku = ?)")
        bind.append(sku)
    sql = "SELECT d.* FROM wh_documents d"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY d.created_at DESC, d.rowid DESC"
    limit = _validate_limit(args)
    offset = _validate_offset(args)
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    if offset:
        sql += ("" if limit is not None else " LIMIT -1") + f" OFFSET {int(offset)}"
    with svc.store.read() as conn:
        rows = conn.execute(sql, bind).fetchall()
        return {"ok": True, "data": {"items": [_doc_from_row(conn, r) for r in rows]}}


def list_movements(svc: Any, args: dict[str, Any], warehouse_filtered: bool = False) -> dict[str, Any]:
    allowed = {"sku", "limit", "warehouse_id", "location_id", "document_id", "kind", "offset"}
    _check_keys(args, set(), allowed)
    clauses, bind = [], []
    if args.get("sku") is not None:
        clauses.append("sku = ?")
        bind.append(_clean_text(args["sku"], "sku", MAX_SKU_LEN))
    if args.get("warehouse_id") is not None:
        clauses.append("warehouse_id = ?")
        bind.append(_clean_text(args["warehouse_id"], "warehouse_id", 64))
    if args.get("location_id") is not None:
        clauses.append("location_id = ?")
        bind.append(_clean_text(args["location_id"], "location_id", 64))
    if args.get("document_id") is not None:
        clauses.append("document_id = ?")
        bind.append(_clean_text(args["document_id"], "document_id", 100))
    if args.get("kind") is not None:
        kind = args["kind"]
        if kind not in ORDER_KINDS:
            raise BizError("INVALID_ARGUMENT", f"字段 kind 非法：{kind}")
        clauses.append("kind = ?")
        bind.append(kind)
    sql = ("SELECT m.*, l.location_code, l.warehouse_name, l.to_location_id, l.to_location_code, l.to_warehouse_name "
           "FROM wh_movements m JOIN wh_lines l ON l.document_id=m.document_id AND l.line_no=m.line_no")
    clauses = ["m." + clause for clause in clauses]
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC"
    limit = _validate_limit(args)
    offset = _validate_offset(args)
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    if offset:
        sql += ("" if limit is not None else " LIMIT -1") + f" OFFSET {int(offset)}"
    with svc.store.read() as conn:
        rows = conn.execute(sql, bind).fetchall()
        items = []
        for r in rows:
            d = {
                "id": r["id"], "document_id": r["document_id"], "line_no": r["line_no"],
                "sku": r["sku"], "name": r["name"], "unit": r["unit"], "base_unit": r["base_unit"],
                "kind": r["kind"], "delta": r["delta"],
                "stock_before": r["stock_before"], "stock_after": r["stock_after"],
                "location_before": r["location_before"], "location_after": r["location_after"],
                "warehouse_id": r["warehouse_id"], "location_id": r["location_id"],
                "created_at": r["created_at"], "source": r["source"], "request_id": r["request_id"],
            }
            target = r["kind"] == "transfer" and r["location_id"] == r["to_location_id"]
            d["location_code"] = r["to_location_code"] if target else r["location_code"]
            d["warehouse_name"] = r["to_warehouse_name"] if target else r["warehouse_name"]
            items.append(d)
        return {"ok": True, "data": {"items": items}}


def register_posting_actions(handlers: dict[str, Any], svc: Any) -> None:
    def _make(kind: str):
        def handler(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
            tool_name = "transfer_stock" if kind == "transfer" else kind
            params, request_id, note, raw_lines, _ = _normalize_order_input(kind, args)
            return _execute_posting(svc, kind, params, request_id, note, raw_lines, source, dry_run, _tool_override=tool_name)
        return handler

    # For return_goods, use a dedicated wrapper passing tool='return_goods' so idempotency key is uniform.
    def _return_goods(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, set(), _ORDER_TOP_OPTIONAL | {"kind", "request_id"})
        rkind = args.get("kind")
        if rkind not in ("sale_return", "purchase_return"):
            raise BizError("INVALID_ARGUMENT", "return_goods 的 kind 必须是 sale_return 或 purchase_return")
        sub = {k: v for k, v in args.items() if k != "kind"}
        params, request_id, note, raw_lines, _ = _normalize_order_input(rkind, sub)
        params["kind"] = rkind
        return _execute_posting(svc, rkind, params, request_id, note, raw_lines, source, dry_run, _tool_override="return_goods")

    handlers["purchase"] = _make("purchase")
    handlers["sale"] = _make("sale")
    handlers["transfer_stock"] = _make("transfer")
    handlers["stocktake"] = _make("stocktake")
    handlers["return_goods"] = _return_goods

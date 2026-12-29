"""Historical print payload builder — reads ONLY get_document snapshots, never reprices.

Also provides RMB uppercase conversion, quantity grouping by unit, amount-consistency
guards and redacted summaries for MCP tools.
"""

from __future__ import annotations

import sqlite3
import json
from datetime import datetime
from typing import Any

from inventory.warehouse.common import BizError

from .fields import KIND_LABELS

CN_DIGITS = "零壹贰叁肆伍陆柒捌玖"
CN_SMALL_UNITS = ["", "拾", "佰", "仟"]
CN_SECTION_UNITS = ["", "万", "亿", "万亿"]


def rmb_upper(cents: int) -> str:
    """Convert integer fen to formal RMB uppercase (e.g. 2400 -> 贰拾肆元整)."""
    if not isinstance(cents, int) or isinstance(cents, bool):
        raise ValueError("cents must be int")
    neg = cents < 0
    cents = abs(int(cents))
    if cents == 0:
        return "零元整"

    integer_part = cents // 100
    jiao = (cents // 10) % 10
    fen = cents % 10

    def section_to_cn(sec: int) -> str:
        s = ""
        zero_pending = False
        for pos in range(3, -1, -1):
            d = (sec // (10 ** pos)) % 10
            if d == 0:
                if s:
                    zero_pending = True
            else:
                if zero_pending:
                    s += "零"
                    zero_pending = False
                s += CN_DIGITS[d] + CN_SMALL_UNITS[pos]
        return s

    sections: list[int] = []
    v = integer_part
    while v > 0:
        sections.append(v % 10000)
        v //= 10000
    int_cn = ""
    prev_written_idx: int | None = None
    for idx in range(len(sections) - 1, -1, -1):
        sec = sections[idx]
        if sec == 0:
            continue
        if prev_written_idx is not None:
            # Insert 零 when sections are non-adjacent or the next section starts below 1000.
            if idx != prev_written_idx - 1 or sec < 1000:
                if not int_cn.endswith("零"):
                    int_cn += "零"
        int_cn += section_to_cn(sec) + (CN_SECTION_UNITS[idx] if idx < len(CN_SECTION_UNITS) else "")
        prev_written_idx = idx

    if int_cn:
        out = int_cn + "元"
    else:
        out = ""
    if jiao == 0 and fen == 0:
        out += "整"
    else:
        if jiao:
            out += CN_DIGITS[jiao] + "角"
        elif integer_part > 0 and fen > 0:
            out += "零"
        if fen:
            out += CN_DIGITS[fen] + "分"
    return ("负" if neg else "") + (out or "零元整")


def format_local_time(iso_str: Any) -> str:
    if not iso_str or not isinstance(iso_str, str):
        return ""
    s = iso_str.strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return s[:40]


def qty_group_summary(lines: list[dict[str, Any]], field: str = "quantity", unit_field: str = "unit") -> str:
    """Aggregate quantities separately per unit — never add bottles and boxes together."""
    order: list[str] = []
    sums: dict[str, int] = {}
    for ln in lines:
        u = str(ln.get(unit_field) or ln.get("base_unit") or ln.get("unit") or "件")
        q = ln.get(field)
        if q is None or q == "" or isinstance(q, bool) or not isinstance(q, (int, float)):
            continue
        if u not in sums:
            order.append(u)
            sums[u] = 0
        sums[u] += int(q)
    return " / ".join(f"{sums[u]}{u}" for u in order)


def build_print_payload(service: Any, args: dict[str, Any], source: str) -> dict[str, Any]:
    """Fetch via get_document and normalize a safe print data contract v1."""
    allowed = {"id"}
    unknown = sorted(set(args) - allowed)
    if unknown or "id" not in args or not isinstance(args.get("id"), str) or not args["id"].strip():
        raise BizError("INVALID_ARGUMENT", "get_print_payload 需要单据 id 字符串参数", {"unknown_fields": unknown})
    doc_id = args["id"].strip()[:100]

    res = service.execute("get_document", {"id": doc_id}, source=source if source in ("web", "mcp", "chat", "demo") else "web")
    if not res.get("ok"):
        err = res.get("error") or {}
        if err.get("code") in ("DOCUMENT_NOT_FOUND", "NOT_FOUND"):
            raise BizError("DOCUMENT_NOT_FOUND", f"未找到单据：{doc_id}（不会用样张冒充真实单据）", {"id": doc_id})
        raise BizError(err.get("code") or "GET_DOCUMENT_FAILED", err.get("message") or "读取单据失败", err.get("details"))
    doc = res["data"]
    payload = normalize_document(doc)
    _attach_product_traits(service, payload)
    _attach_maker(service, payload)
    return payload


def _attach_maker(service: Any, payload: dict[str, Any]) -> None:
    if payload.get("maker"):
        return
    try:
        with service.store.read() as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "doc_drafts" in tables:
                row = conn.execute(
                    "SELECT maker FROM doc_drafts WHERE posted_document_id = ? OR doc_no = ? ORDER BY CASE WHEN posted_document_id = ? THEN 0 ELSE 1 END LIMIT 1",
                    (payload.get("id"), payload.get("id"), payload.get("id")),
                ).fetchone()
                if row and row[0]:
                    payload["maker"] = str(row[0])
                    return
            if "app_settings" in tables:
                import json
                row = conn.execute("SELECT value FROM app_settings WHERE key = 'operator_name'").fetchone()
                if row and row[0]:
                    try:
                        v = json.loads(row[0])
                    except Exception:
                        v = row[0]
                    if isinstance(v, str) and v.strip():
                        payload["maker"] = v.strip()
    except sqlite3.Error:
        pass
    # Merge shop header/footer branding settings from app_settings (only fills missing keys)
    defaults = {
        "shop_title": "惠来县佳津调味食品商行销售单",
        "shop_tel": "订货电话：6516898 6516358 传真6513635 手机：13500164089",
        "shop_foot_note": "注：货物当面点清，过后概不退补。单据说明（白色：存根联 红色：结算联）",
        "shop_return_note": "所有货物：非我方原因，概不退换",
        "shop_simple_title": "销售单",
        "shop_simple_tel": "订货电话：13500164089",
        "shop_normal_title": "销售单",
        "shop_normal_tel": "13500164089",
    }
    try:
        with service.store.read() as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            saved = {}
            if "app_settings" in tables:
                marks = ",".join("?" * len(defaults))
                for row in conn.execute(f"SELECT key, value FROM app_settings WHERE key IN ({marks})", list(defaults.keys())):
                    try:
                        val = json.loads(row[1])
                    except Exception:
                        val = row[1]
                    if isinstance(val, str) and val.strip():
                        saved[row[0]] = val.strip()
            for k, dv in defaults.items():
                payload[k] = saved.get(k) or dv
    except sqlite3.Error:
        for k, dv in defaults.items():
            payload.setdefault(k, dv)


def _attach_product_traits(service: Any, payload: dict[str, Any]) -> None:
    """Fill line-level ``spec`` / ``barcode`` from the product archive.

    Documents snapshot name, unit and price but not these two identifiers, so a barcode or
    spec column would print empty. A packaging barcode (trade_units) wins over the product's
    own barcode. Best-effort: a lookup failure never blocks printing.
    """
    lines = payload.get("lines") or []
    skus = sorted({str(ln.get("sku") or "").strip() for ln in lines if ln.get("sku")})
    if not skus:
        return
    specs: dict[str, str] = {}
    product_barcodes: dict[str, str] = {}
    unit_barcodes: dict[tuple[str, str], str] = {}
    try:
        with service.store.read() as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for start in range(0, len(skus), 200):
                chunk = skus[start:start + 200]
                marks = ",".join("?" * len(chunk))
                if "products" in tables:
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)")}
                    want = [c for c in ("spec", "barcode") if c in cols]
                    if want:
                        for row in conn.execute(f"SELECT sku, {', '.join(want)} FROM products WHERE sku IN ({marks})", chunk):
                            rec = dict(zip(["sku", *want], row))
                            specs[rec["sku"]] = str(rec.get("spec") or "")
                            product_barcodes[rec["sku"]] = str(rec.get("barcode") or "")
                if "trade_units" in tables:
                    for row in conn.execute(
                        f"SELECT sku, unit, barcode FROM trade_units WHERE barcode IS NOT NULL AND barcode != '' AND sku IN ({marks})", chunk,
                    ):
                        unit_barcodes[(row[0], row[1])] = str(row[2])
    except sqlite3.Error:
        return
    for ln in lines:
        sku = str(ln.get("sku") or "").strip()
        if not sku:
            continue
        ln.setdefault("spec", specs.get(sku, ""))
        ln.setdefault("barcode", unit_barcodes.get((sku, str(ln.get("unit") or "")), product_barcodes.get(sku, "")))


def normalize_document(doc: dict[str, Any]) -> dict[str, Any]:
    """Whitelist and normalize an already-read get_document payload."""
    kind = doc.get("kind") or "sale"
    raw_lines = doc.get("lines")
    has_lines_key = "lines" in doc and isinstance(raw_lines, list) and len(raw_lines) > 0
    # Spec: old docs without lines -> wrap single top-level line with unit_factor=1.
    # New docs with lines -> use lines once, NEVER append top-level compatibility row.
    if not has_lines_key:
        raw_lines = [{
            "line_no": 1,
            "sku": doc.get("sku", ""),
            "name": doc.get("name", ""),
            "unit": doc.get("unit", ""),
            "quantity": doc.get("quantity", 0),
            "unit_factor": 1,
            "base_quantity": doc.get("quantity", 0),
            "base_unit": doc.get("unit", ""),
            "unit_price_cents": doc.get("unit_price_cents", 0),
            "total_cents": doc.get("total_cents", 0),
            "warehouse_id": doc.get("warehouse_id"),
            "warehouse_name": doc.get("warehouse_name"),
            "location_id": doc.get("location_id"),
            "location_code": doc.get("location_code"),
            "ref_document_id": doc.get("ref_document_id"),
            "ref_line_no": doc.get("ref_line_no"),
            "book_quantity": doc.get("book_quantity"),
            "counted_quantity": doc.get("counted_quantity"),
            "delta": doc.get("delta"),
            "from_warehouse_id": doc.get("from_warehouse_id"),
            "from_location_id": doc.get("from_location_id"),
            "to_warehouse_id": doc.get("to_warehouse_id"),
            "to_location_id": doc.get("to_location_id"),
        }]
        from_legacy = True
    else:
        from_legacy = False

    sorted_raw = sorted(raw_lines, key=lambda r: r.get("line_no") if isinstance(r.get("line_no"), int) else 0)
    lines: list[dict[str, Any]] = []
    computed_total = 0
    for idx, r in enumerate(sorted_raw, start=1):
        unit_price = r.get("unit_price_cents")
        line_total = r.get("total_cents")
        qty = r.get("quantity")
        uf = r.get("unit_factor") if isinstance(r.get("unit_factor"), (int, float)) and r.get("unit_factor") > 0 else 1
        bqty = r.get("base_quantity")
        if bqty is None and isinstance(qty, (int, float)):
            bqty = int(qty * uf)

        # Line display fields; strictly omit price_source, price_rule_id, price_snapshot, notes internals.
        ln: dict[str, Any] = {
            "line_no": r.get("line_no") if isinstance(r.get("line_no"), int) else idx,
            "sku": r.get("sku") or "",
            "name": r.get("name") or "",
            "unit": r.get("unit") or "",
            "quantity": qty if qty is not None else "",
            "unit_factor": uf,
            "base_quantity": bqty if bqty is not None else "",
            "base_unit": r.get("base_unit") or r.get("unit") or "",
            "warehouse_id": r.get("warehouse_id") or "",
            "warehouse_name": r.get("warehouse_name") or "",
            "location_id": r.get("location_id") or "",
            "location_code": r.get("location_code") or r.get("location_id") or "",
            "unit_price_cents": unit_price if isinstance(unit_price, (int, float)) else None,
            "total_cents": line_total if isinstance(line_total, (int, float)) else None,
            "ref_document_id": r.get("ref_document_id") or "",
            "ref_line_no": r.get("ref_line_no"),
            "line_note": r.get("line_note") or r.get("note") or (r.get("reason") if kind == "stocktake" else "") or "",
            "from_warehouse_id": r.get("from_warehouse_id") or "",
            "from_warehouse_name": r.get("from_warehouse_name") or r.get("from_warehouse_id") or "",
            "from_location_id": r.get("from_location_id") or "",
            "from_location_code": r.get("from_location_code") or r.get("from_location_id") or "",
            "to_warehouse_id": r.get("to_warehouse_id") or "",
            "to_warehouse_name": r.get("to_warehouse_name") or r.get("to_warehouse_id") or "",
            "to_location_id": r.get("to_location_id") or "",
            "to_location_code": r.get("to_location_code") or r.get("to_location_id") or "",
        }
        if r.get("counted_quantity") is not None:
            ln["counted_quantity"] = r.get("counted_quantity")
            ln["counted_input"] = r.get("counted_quantity")
        else:
            ln["counted_quantity"] = None
            ln["counted_input"] = ""
        for k in ("book_quantity", "delta", "reason"):
            if r.get(k) is not None:
                ln[k] = r.get(k)
            elif k != "reason":
                ln[k] = None

        # Returns: refund amount shown as positive with direction noted (never double-negative).
        if kind in ("sale_return", "purchase_return"):
            if isinstance(ln["total_cents"], (int, float)):
                ln["total_cents"] = abs(int(ln["total_cents"]))
            if isinstance(ln["unit_price_cents"], (int, float)):
                ln["unit_price_cents"] = abs(int(ln["unit_price_cents"]))
            if isinstance(ln["quantity"], (int, float)):
                ln["quantity"] = abs(int(ln["quantity"]))

        if isinstance(ln["total_cents"], (int, float)) and kind not in ("transfer", "stocktake"):
            computed_total += int(ln["total_cents"])
        lines.append(ln)

    header_total = doc.get("total_cents")
    has_amount = kind not in ("transfer", "stocktake")
    if has_amount and isinstance(header_total, (int, float)):
        header_total = abs(int(header_total))
        if computed_total != header_total and lines:
            raise BizError(
                "AMOUNT_MISMATCH",
                f"单据 {doc.get('id')} 的单头合计（{header_total / 100:.2f} 元）与明细合计（{computed_total / 100:.2f} 元）不一致，已阻止打印",
                {"id": doc.get("id"), "header_total_cents": header_total, "computed_total_cents": computed_total},
            )
    elif not has_amount:
        header_total = None

    ps = doc.get("partner_snapshot") if isinstance(doc.get("partner_snapshot"), dict) else {}
    payload: dict[str, Any] = {
        "id": str(doc.get("id") or ""),
        "kind": kind,
        "kind_label": KIND_LABELS.get(kind, "单据"),
        "created_at": format_local_time(doc.get("created_at")),
        "created_at_raw": doc.get("created_at") or "",
        "partner_id": doc.get("partner_id") or "",
        "partner": doc.get("partner") or "",
        "warehouse_id": doc.get("warehouse_id") or "",
        "warehouse_name": doc.get("warehouse_name") or "",
        "note": doc.get("note") or "",
        "maker": str(doc.get("maker") or ""),
        "total_cents": header_total,
        "total_upper": rmb_upper(int(header_total)) if isinstance(header_total, (int, float)) else "",
        "ref_document_id": doc.get("ref_document_id") or next((ln["ref_document_id"] for ln in lines if ln.get("ref_document_id")), ""),
        "direction_label": {"sale_return": "销售退货（退回入库）", "purchase_return": "采购退货（退回供应商）",
                            "sale": "销售出库", "purchase": "采购入库", "transfer": "仓库/库位调拨", "stocktake": "库存盘点"}.get(kind, ""),
        "lines": lines,
        "qty_summary": qty_group_summary(lines, "quantity", "unit"),
        "qty_total": sum(int(ln.get("quantity")) for ln in lines if isinstance(ln.get("quantity"), (int, float))),
        "debt": int(doc.get("debt_cents") or 0),
        "base_qty_summary": qty_group_summary(lines, "base_quantity", "base_unit"),
        "line_count": len(lines),
        "_compat_single_line": from_legacy,
    }
    # Sensitive snapshot fields kept in nested snapshot and exposed as separate binds only when template explicitly binds them.
    # Never flattened into default header prints.
    payload["partner_snapshot"] = {
        k: ps[k] for k in ("code", "contact", "phone", "address") if isinstance(ps.get(k), str)
    }

    # Fill header transfer endpoints from first line if header does not carry them.
    first = lines[0] if lines else {}
    for k in ("from_warehouse_id", "from_warehouse_name", "from_location_id", "from_location_code",
              "to_warehouse_id", "to_warehouse_name", "to_location_id", "to_location_code"):
        val = doc.get(k) or first.get(k)
        if val:
            payload[k] = val
    for k in ("book_quantity", "counted_quantity", "delta"):
        if len(lines) == 1 and lines[0].get(k) is not None:
            payload[k] = lines[0][k]
    return payload


def redacted_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Summary for MCP tools: no phone/address/contact/internal price rule info."""
    return {
        "id": payload.get("id"),
        "kind": payload.get("kind"),
        "kind_label": payload.get("kind_label"),
        "created_at": payload.get("created_at"),
        "partner": payload.get("partner"),
        "partner_id": payload.get("partner_id"),
        "warehouse_name": payload.get("warehouse_name"),
        "total_cents": payload.get("total_cents"),
        "total_upper": payload.get("total_upper"),
        "line_count": len(payload.get("lines") or []),
        "qty_summary": payload.get("qty_summary"),
        "has_amount": payload.get("total_cents") is not None,
    }

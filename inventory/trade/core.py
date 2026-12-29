"""Business logic for partners, product units, price lists, special approvals and quotes.

All cross-domain functions take the caller's sqlite3 connection, never open a new
connection, never commit and never write stock. Business failures raise BizError
(imported from inventory.warehouse.common and re-exported by inventory.service).
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import date, datetime, timezone
from typing import Any

from inventory.warehouse.common import (
    ALLOWED_SOURCES,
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
    local_biz_date,
)

PARTNER_KINDS = ("customer", "supplier")
ORDER_KINDS = ("purchase", "sale")
PRICE_KINDS = ("standard", "customer", "special", "discount")
SPECIAL_STATUSES = ("draft", "pending", "approved", "rejected", "revoked")
REVIEW_ACTIONS = ("submit", "approve", "reject", "revoke")
AI_SOURCES = frozenset({"mcp", "chat"})

MAX_SAFE_INTEGER = 9_007_199_254_740_991
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12].upper()}"


def opt_bool(args: dict[str, Any], field: str, default: Any = None) -> bool | None:
    if field not in args or args[field] is None:
        return default
    if not isinstance(args[field], bool):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是布尔值", {"field": field})
    return args[field]


def opt_bool_strict(args: dict[str, Any], field: str) -> bool | None:
    if field not in args:
        return None
    if not isinstance(args[field], bool):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是布尔值", {"field": field})
    return args[field]


def clean_date(value: Any, field: str) -> str:
    text = _clean_text(value, field, 10)
    if not _DATE_RE.match(text):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是 YYYY-MM-DD 日期格式", {"field": field, "value": text})
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 不是有效日期：{text}", {"field": field}) from exc
    return text


def opt_date(args: dict[str, Any], field: str, current: str | None = None) -> str | None:
    if field not in args:
        return current
    val = args[field]
    if val is None or val == "":
        return None
    return clean_date(val, field)


def like_pattern(query: str) -> str:
    esc = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{esc}%"


# ---------------------------------------------------------------------------
# Partners
# ---------------------------------------------------------------------------

def partner_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "code": row["code"],
        "name": row["name"],
        "contact": row["contact"],
        "phone": row["phone"],
        "address": row["address"],
        "note": row["note"],
        "price_group": row["price_group"],
        "credit_limit_cents": int(row["credit_limit_cents"] or 0) if "credit_limit_cents" in row.keys() else 0,
        "payment_term_days": int(row["payment_term_days"] or 0) if "payment_term_days" in row.keys() else 0,
        "active": bool(row["active"]),
        "revision": row["revision"],
    }


def _partner_public(row: sqlite3.Row, source: str | None = None) -> dict[str, Any]:
    d = partner_to_dict(row)
    if source in AI_SOURCES:
        # AI 默认查询只给必要档案信息，不输出联系方式、地址和内部备注
        for k in ("contact", "phone", "address", "note"):
            d.pop(k, None)
    return d


def _get_partner_row(conn: sqlite3.Connection, partner_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM trade_partners WHERE id = ?", (partner_id,)).fetchone()
    if row is None:
        raise BizError("PARTNER_NOT_FOUND", f"未找到往来单位：{partner_id}", {"partner_id": partner_id})
    return row


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def _partner_history(conn: sqlite3.Connection, partner_id: str) -> tuple[list[dict[str, Any]], int]:
    if not _table_exists(conn, "wh_documents"):
        return [], 0
    rows = conn.execute(
        "SELECT d.id, d.created_at, d.kind, d.total_cents, d.partner, "
        "COALESCE((SELECT SUM(l.base_quantity) FROM wh_lines l WHERE l.document_id = d.id), "
        "         (SELECT l.quantity FROM wh_lines l WHERE l.document_id = d.id ORDER BY l.line_no LIMIT 1), 0) AS qty "
        "FROM wh_documents d WHERE d.partner_id = ? AND d.kind IN ('purchase','sale','purchase_return','sale_return') "
        "ORDER BY d.created_at DESC, d.rowid DESC",
        (partner_id,),
    ).fetchall()
    history = [
        {
            "id": r["id"],
            "created_at": r["created_at"],
            "kind": r["kind"],
            "quantity": int(r["qty"] or 0),
            "total_cents": int(r["total_cents"]),
            "partner": r["partner"],
        }
        for r in rows
    ]
    net_row = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind IN ('sale', 'purchase') THEN total_cents ELSE -total_cents END), 0) AS net "
        "FROM wh_documents WHERE partner_id = ? AND kind IN ('purchase','sale','purchase_return','sale_return')",
        (partner_id,),
    ).fetchone()
    return history, int(net_row["net"])


def list_partners_data(conn: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    _check_keys(args, set(), {"kind", "query", "active", "id"})
    kind = _opt_text(args, "kind", 16)
    if kind is not None and kind not in PARTNER_KINDS:
        raise BizError("INVALID_ARGUMENT", "kind 只能是 customer 或 supplier")
    query = _opt_text(args, "query", MAX_NAME_LEN)
    active = opt_bool_strict(args, "active")
    pid = _opt_text(args, "id", 64)

    if pid is not None:
        row = _get_partner_row(conn, pid)
        item = _partner_public(row, source)
        history, net_cents = _partner_history(conn, pid)
        data = dict(item)
        data["items"] = [item]
        data["item"] = item
        data["history"] = history
        data["net_cents"] = net_cents
        return data

    clauses: list[str] = []
    bind: list[Any] = []
    if kind is not None:
        clauses.append("kind = ?")
        bind.append(kind)
    if active is not None:
        clauses.append("active = ?")
        bind.append(1 if active else 0)
    if query:
        like = like_pattern(query)
        clauses.append("(code LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\' OR contact LIKE ? ESCAPE '\\' OR phone LIKE ? ESCAPE '\\')")
        bind.extend([like, like, like, like])
    sql = "SELECT * FROM trade_partners"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY kind ASC, code ASC, id ASC"
    rows = conn.execute(sql, bind).fetchall()
    return {"items": [_partner_public(r, source) for r in rows]}


def save_partner_data(conn: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    _check_keys(
        args,
        set(),
        {"id", "kind", "code", "name", "contact", "phone", "address", "note", "price_group", "active", "expected_revision",
         "credit_limit_cents", "payment_term_days"},
    )
    pid_arg = args.get("id")
    now = now_iso()

    if pid_arg is not None:
        pid = _clean_text(pid_arg, "id", 64)
        existing = conn.execute("SELECT * FROM trade_partners WHERE id = ?", (pid,)).fetchone()
        if existing is not None:
            if "expected_revision" not in args:
                raise BizError("INVALID_ARGUMENT", "编辑往来单位必须提供 expected_revision", {"field": "expected_revision"})
            exp_rev = _int_in_range(args["expected_revision"], "expected_revision", 1, MAX_QUANTITY)
            if exp_rev != existing["revision"]:
                raise BizError(
                    "REVISION_CONFLICT",
                    "往来单位已被其他人修改，请刷新后重试",
                    {"expected_revision": exp_rev, "current_revision": existing["revision"]},
                )
            new_kind = existing["kind"]
            if "kind" in args and args["kind"] is not None and args["kind"] != existing["kind"]:
                raise BizError("PARTNER_KIND_IMMUTABLE", "往来单位类型（客户/供应商）不可更改")
            new_code = _clean_text(args["code"], "code", 64) if args.get("code") is not None else existing["code"]
            new_name = _clean_text(args["name"], "name", MAX_NAME_LEN) if args.get("name") is not None else existing["name"]
            new_contact = _opt_text(args, "contact", 100) if "contact" in args else existing["contact"]
            new_phone = _opt_text(args, "phone", 50) if "phone" in args else existing["phone"]
            new_addr = _opt_text(args, "address", 300) if "address" in args else existing["address"]
            new_note = _opt_text(args, "note", MAX_NOTE_LEN) if "note" in args else existing["note"]
            new_group = _opt_text(args, "price_group", 64) if "price_group" in args else existing["price_group"]
            new_active = opt_bool_strict(args, "active")
            new_active_val = existing["active"] if new_active is None else (1 if new_active else 0)
            new_credit = existing["credit_limit_cents"] if "credit_limit_cents" not in args or args["credit_limit_cents"] is None else _int_in_range(args["credit_limit_cents"], "credit_limit_cents", 0, MAX_PRICE_CENTS)
            new_term = existing["payment_term_days"] if "payment_term_days" not in args or args["payment_term_days"] is None else _int_in_range(args["payment_term_days"], "payment_term_days", 0, 3650)

            has_biz = _table_exists(conn, "wh_documents") and (
                conn.execute("SELECT 1 FROM wh_documents WHERE partner_id = ? LIMIT 1", (pid,)).fetchone() is not None
            )
            if has_biz and new_code != existing["code"]:
                raise BizError("PARTNER_CODE_IMMUTABLE", "该往来单位已发生业务，编码不可更改")

            dup = conn.execute(
                "SELECT id FROM trade_partners WHERE kind = ? AND code = ? AND id != ?",
                (new_kind, new_code, pid),
            ).fetchone()
            if dup is not None:
                raise BizError("PARTNER_CODE_EXISTS", f"同类往来单位编码已存在：{new_code}", {"code": new_code})

            conn.execute(
                "UPDATE trade_partners SET code=?, name=?, contact=?, phone=?, address=?, note=?, price_group=?, "
                "active=?, credit_limit_cents=?, payment_term_days=?, revision=revision+1, updated_at=? WHERE id=?",
                (new_code, new_name, new_contact or "", new_phone or "", new_addr or "", new_note or "",
                 new_group or None, new_active_val, new_credit, new_term, now, pid),
            )
            return partner_to_dict(_get_partner_row(conn, pid))

        # Explicit id supplied for a brand-new partner (useful for stable fixtures/imports).
        if "expected_revision" in args:
            raise BizError("PARTNER_NOT_FOUND", f"未找到往来单位：{pid}", {"partner_id": pid})
        return _insert_partner(conn, args, pid, now)

    return _insert_partner(conn, args, None, now)


def next_partner_code(conn: sqlite3.Connection, kind: str) -> str:
    """Suggest the next free partner code for ``kind`` (read-only).

    Continues the numbering style already used for this kind: ``C001``/``S001`` prefixes by
    default, or plain digits when only plain-digit codes exist. Codes with other prefixes or
    mixed text do not consume the sequence; the returned code never collides with an existing one.
    """
    if kind not in PARTNER_KINDS:
        raise BizError("INVALID_ARGUMENT", "kind 只能是 customer 或 supplier")
    prefix = "C" if kind == "customer" else "S"
    codes = {str(r[0]) for r in conn.execute("SELECT code FROM trade_partners WHERE kind = ?", (kind,))}
    prefixed = re.compile(r"^" + prefix + r"(\d+)$")
    plain = re.compile(r"^(\d+)$")
    max_prefixed, max_plain, plain_width = 0, 0, 0
    for c in codes:
        m = prefixed.match(c)
        if m:
            max_prefixed = max(max_prefixed, int(m.group(1)))
            continue
        m = plain.match(c)
        if m:
            max_plain = max(max_plain, int(m.group(1)))
            plain_width = max(plain_width, len(c))
    if max_prefixed == 0 and max_plain > 0:
        width = max(4, plain_width)
        n = max_plain + 1
        while f"{n:0{width}d}" in codes:
            n += 1
        return f"{n:0{width}d}"
    n = max_prefixed + 1
    while f"{prefix}{n:03d}" in codes:
        n += 1
    return f"{prefix}{n:03d}"


def _insert_partner(conn: sqlite3.Connection, args: dict[str, Any], pid: str | None, now: str) -> dict[str, Any]:
    if "kind" not in args or "name" not in args:
        raise BizError("INVALID_ARGUMENT", "新增往来单位必须提供 kind、name（编码留空可自动生成）")
    kind = args["kind"]
    if kind not in PARTNER_KINDS:
        raise BizError("INVALID_ARGUMENT", "kind 只能是 customer 或 supplier")
    raw_code = args.get("code")
    code = next_partner_code(conn, kind) if raw_code is None or not str(raw_code).strip() else _clean_text(raw_code, "code", 64)
    name = _clean_text(args["name"], "name", MAX_NAME_LEN)
    contact = (_opt_text(args, "contact", 100) or "") if "contact" in args else ""
    phone = (_opt_text(args, "phone", 50) or "") if "phone" in args else ""
    addr = (_opt_text(args, "address", 300) or "") if "address" in args else ""
    note = (_opt_text(args, "note", MAX_NOTE_LEN) or "") if "note" in args else ""
    group = _opt_text(args, "price_group", 64) if "price_group" in args else None
    active = opt_bool_strict(args, "active")
    active_val = 1 if active is None else (1 if active else 0)
    credit = _int_in_range(args["credit_limit_cents"], "credit_limit_cents", 0, MAX_PRICE_CENTS) if args.get("credit_limit_cents") is not None else 0
    term = _int_in_range(args["payment_term_days"], "payment_term_days", 0, 3650) if args.get("payment_term_days") is not None else 0
    dup = conn.execute("SELECT id FROM trade_partners WHERE kind = ? AND code = ?", (kind, code)).fetchone()
    if dup is not None:
        raise BizError("PARTNER_CODE_EXISTS", f"同类往来单位编码已存在：{code}", {"code": code})
    if pid is None:
        prefix = "C" if kind == "customer" else "S"
        pid = f"{prefix}-{uuid.uuid4().hex[:10].upper()}"
        while conn.execute("SELECT 1 FROM trade_partners WHERE id = ?", (pid,)).fetchone():
            pid = f"{prefix}-{uuid.uuid4().hex[:10].upper()}"
    elif conn.execute("SELECT 1 FROM trade_partners WHERE id = ?", (pid,)).fetchone() is not None:
        raise BizError("PARTNER_ALREADY_EXISTS", f"往来单位 ID 已存在：{pid}")
    conn.execute(
        "INSERT INTO trade_partners (id, kind, code, name, contact, phone, address, note, price_group, active, credit_limit_cents, payment_term_days, revision, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (pid, kind, code, name, contact, phone, addr, note, group or None, active_val, credit, term, now, now),
    )
    return partner_to_dict(_get_partner_row(conn, pid))


# ---------------------------------------------------------------------------
# Product units / packaging
# ---------------------------------------------------------------------------

def unit_row_to_dict(row: sqlite3.Row, base_unit: str) -> dict[str, Any]:
    is_base = bool(row["is_base"]) or row["unit"] == base_unit
    return {
        "sku": row["sku"],
        "unit": row["unit"],
        "unit_factor": 1 if is_base else int(row["unit_factor"]),
        "barcode": row["barcode"],
        "purchase_default": bool(row["purchase_default"]),
        "sale_default": bool(row["sale_default"]),
        "active": True if is_base else bool(row["active"]),
        "revision": int(row["revision"]),
        "is_base": is_base,
    }


def unit_factor(conn: sqlite3.Connection, sku: str, unit: str) -> dict[str, Any]:
    if not isinstance(sku, str) or not sku.strip():
        raise BizError("INVALID_ARGUMENT", "sku 必须是非空字符串")
    if not isinstance(unit, str) or not unit.strip():
        raise BizError("UNIT_MISMATCH", "交易单位 unit 必须是非空字符串", {"sku": sku, "unit": unit})
    prod = _lookup_product(conn, "sku", sku)
    base_unit = prod["unit"]
    if unit == base_unit:
        return {"base_unit": base_unit, "unit_factor": 1}
    row = conn.execute("SELECT * FROM trade_units WHERE sku = ? AND unit = ?", (sku, unit)).fetchone()
    if row is None:
        raise BizError(
            "UNIT_MISMATCH",
            f"商品 {sku} 未配置包装单位“{unit}”（基础单位：{base_unit}）",
            {"sku": sku, "unit": unit, "base_unit": base_unit},
        )
    if not row["active"]:
        raise BizError("UNIT_MISMATCH", f"商品 {sku} 的包装单位“{unit}”已停用", {"sku": sku, "unit": unit})
    factor = int(row["unit_factor"])
    if factor < 1:
        raise BizError("UNIT_MISMATCH", f"商品 {sku} 单位 {unit} 倍率非法")
    return {"base_unit": base_unit, "unit_factor": factor}


def list_product_units_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    _check_keys(args, {"sku"})
    sku = _clean_text(args["sku"], "sku", MAX_SKU_LEN)
    prod = _lookup_product(conn, "sku", sku)
    base_unit = prod["unit"]
    rows = conn.execute("SELECT * FROM trade_units WHERE sku = ? ORDER BY is_base DESC, unit ASC", (sku,)).fetchall()
    base_row = next((r for r in rows if r["unit"] == base_unit), None)
    non_base = [unit_row_to_dict(r, base_unit) for r in rows if r["unit"] != base_unit]
    if base_row is not None:
        b = unit_row_to_dict(base_row, base_unit)
        # Barcode defaults to the product's archive barcode when not set explicitly on base unit.
        if b["barcode"] is None:
            b["barcode"] = prod["barcode"]
    else:
        b = {
            "sku": sku, "unit": base_unit, "unit_factor": 1, "barcode": prod["barcode"],
            "purchase_default": False, "sale_default": False, "active": True, "revision": 1, "is_base": True,
        }
    return {"items": [b] + non_base, "base_unit": base_unit, "stock": int(prod["stock"])}


def list_product_units_bulk_data(conn: sqlite3.Connection, skus: Any) -> dict[str, Any]:
    """批量读取多个商品的可用单位（基础单位 + 启用的包装单位），供库存列表展示单位切换。"""
    if not isinstance(skus, list) or not 1 <= len(skus) <= 200:
        raise BizError("INVALID_ARGUMENT", "skus 必须是包含 1 至 200 个商品编码的数组")
    clean: list[str] = []
    for s in skus:
        c = _clean_text(s, "skus[]", MAX_SKU_LEN)
        if c not in clean:
            clean.append(c)
    marks = ",".join("?" * len(clean))
    products = {
        r["sku"]: r
        for r in conn.execute(f"SELECT sku, unit, barcode FROM products WHERE sku IN ({marks})", clean).fetchall()
    }
    non_base: dict[str, list[dict[str, Any]]] = {sku: [] for sku in clean}
    base_overrides: dict[str, dict[str, Any]] = {}
    for r in conn.execute(f"SELECT * FROM trade_units WHERE sku IN ({marks})", clean).fetchall():
        sku = r["sku"]
        prod = products.get(sku)
        if prod is None:
            continue
        if r["unit"] == prod["unit"]:
            base_overrides[sku] = {
                "barcode": r["barcode"], "sale_default": bool(r["sale_default"]),
                "purchase_default": bool(r["purchase_default"]),
            }
            continue
        if not r["active"]:
            continue
        non_base[sku].append({
            "unit": r["unit"], "unit_factor": int(r["unit_factor"] or 1), "is_base": False,
            "barcode": r["barcode"], "sale_default": bool(r["sale_default"]),
            "purchase_default": bool(r["purchase_default"]), "active": True,
        })
    result: dict[str, list[dict[str, Any]]] = {}
    for sku in clean:
        prod = products.get(sku)
        if prod is None:
            continue
        ov = base_overrides.get(sku, {})
        base_unit = {
            "unit": prod["unit"], "unit_factor": 1, "is_base": True,
            "barcode": ov.get("barcode") or prod["barcode"],
            "sale_default": bool(ov.get("sale_default", False)),
            "purchase_default": bool(ov.get("purchase_default", False)), "active": True,
        }
        extras = sorted(non_base.get(sku, []), key=lambda u: (u["unit_factor"], u["unit"]))
        result[sku] = [base_unit] + extras
    return {"units": result, "base_unit": "unit"}


def _check_barcode_unique(conn: sqlite3.Connection, sku: str, unit: str, barcode: str | None) -> None:
    if not barcode:
        return
    _clean_text(barcode, 'barcode', 64)
    other_u = conn.execute(
        "SELECT sku, unit FROM trade_units WHERE barcode = ? AND NOT (sku = ? AND unit = ?) LIMIT 1",
        (barcode, sku, unit),
    ).fetchone()
    if other_u is not None:
        raise BizError("BARCODE_EXISTS", f"包装条码已被占用：{barcode}", {"barcode": barcode})
    other_p = conn.execute(
        "SELECT sku FROM products WHERE barcode = ? AND NOT (sku = ? AND unit = ?) LIMIT 1",
        (barcode, sku, unit),
    ).fetchone()
    if other_p is not None:
        raise BizError("BARCODE_EXISTS", f"包装条码与商品 {other_p['sku']} 的条码重复：{barcode}", {"barcode": barcode})


def save_product_unit_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    _check_keys(
        args,
        {"sku", "unit"},
        {"unit_factor", "barcode", "purchase_default", "sale_default", "active", "expected_revision", "id"},
    )
    sku = _clean_text(args["sku"], "sku", MAX_SKU_LEN)
    unit = _clean_text(args["unit"], "unit", MAX_UNIT_LEN)
    prod = _lookup_product(conn, "sku", sku)
    base_unit = prod["unit"]
    is_base = unit == base_unit
    now = now_iso()
    existing = conn.execute("SELECT * FROM trade_units WHERE sku = ? AND unit = ?", (sku, unit)).fetchone()

    purchase_default = opt_bool_strict(args, "purchase_default")
    sale_default = opt_bool_strict(args, "sale_default")
    active_arg = opt_bool_strict(args, "active")
    barcode = _opt_text(args, "barcode", 64) if "barcode" in args else None
    if barcode == "":
        barcode = None

    if existing is not None:
        if "expected_revision" not in args:
            raise BizError("INVALID_ARGUMENT", "编辑商品包装单位必须提供 expected_revision", {"field": "expected_revision"})
        exp_rev = _int_in_range(args["expected_revision"], "expected_revision", 1, MAX_QUANTITY)
        if exp_rev != existing["revision"]:
            raise BizError(
                "REVISION_CONFLICT",
                "商品包装单位已被修改，请刷新后重试",
                {"expected_revision": exp_rev, "current_revision": existing["revision"]},
            )
        new_factor = int(existing["unit_factor"]) if "unit_factor" not in args or args["unit_factor"] is None \
            else _int_in_range(args["unit_factor"], "unit_factor", 1, MAX_QUANTITY)
        new_active = existing["active"] if active_arg is None else (1 if active_arg else 0)
        new_barcode = barcode if "barcode" in args else existing["barcode"]
        new_pdef = existing["purchase_default"] if purchase_default is None else (1 if purchase_default else 0)
        new_sdef = existing["sale_default"] if sale_default is None else (1 if sale_default else 0)
    else:
        if 'expected_revision' in args and (not is_base or args['expected_revision'] != 1):
            raise BizError('REVISION_CONFLICT', '包装档案版本已变化，请刷新后重试。')
        if is_base and "unit_factor" in args and args["unit_factor"] is not None:
            raw_bf = _int_in_range(args["unit_factor"], "unit_factor", 1, MAX_QUANTITY)
            if raw_bf != 1:
                raise BizError("INVALID_ARGUMENT", "基础单位倍率固定为 1，不可修改", {"field": "unit_factor"})
        new_factor = 1 if is_base else _int_in_range(
            args.get("unit_factor"), "unit_factor", 1, MAX_QUANTITY
        )
        new_active = 1 if active_arg is None else (1 if active_arg else 0)
        new_barcode = barcode
        new_pdef = 1 if purchase_default else 0
        new_sdef = 1 if sale_default else 0

    if is_base:
        if new_factor != 1:
            raise BizError("INVALID_ARGUMENT", "基础单位倍率固定为 1，不可修改", {"field": "unit_factor"})
        if not new_active:
            raise BizError("UNIT_BASE_IMMUTABLE", "基础单位不可停用")
        new_active = 1
        is_base_val = 1
    else:
        is_base_val = 0
        if new_factor > MAX_SAFE_INTEGER // 1_000_000_000:
            raise BizError("INVALID_ARGUMENT", "包装倍率过大，换算基础数量可能超出安全整数范围", {"field": "unit_factor"})

    if existing is not None and new_factor != int(existing["unit_factor"]):
        used = _table_exists(conn, "wh_lines") and conn.execute(
            "SELECT 1 FROM wh_lines WHERE sku = ? AND unit = ? LIMIT 1",
            (sku, unit),
        ).fetchone()
        if used is not None:
            raise BizError(
                "UNIT_FACTOR_LOCKED",
                f"包装单位“{unit}”已有入账单据，倍率不可直接改写；请停用并新建包装单位",
                {"sku": sku, "unit": unit},
            )

    # A base-unit barcode inherited from an old product is not a new packaging
    # identifier. In particular, legacy carton and individual rows can share it.
    if is_base and new_barcode == prod['barcode']:
        new_barcode = None
    _check_barcode_unique(conn, sku, unit, new_barcode)

    # Defaults: at most one active default per direction per SKU.
    if new_pdef and not new_active:
        new_pdef = 0
    if new_sdef and not new_active:
        new_sdef = 0

    if existing is None:
        conn.execute(
            "INSERT INTO trade_units (sku, unit, unit_factor, barcode, purchase_default, sale_default, active, is_base, revision, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (sku, unit, new_factor, new_barcode, new_pdef, new_sdef, new_active, is_base_val, now, now),
        )
    else:
        conn.execute(
            "UPDATE trade_units SET unit_factor=?, barcode=?, purchase_default=?, sale_default=?, active=?, is_base=?, "
            "revision=revision+1, updated_at=? WHERE sku=? AND unit=?",
            (new_factor, new_barcode, new_pdef, new_sdef, new_active, is_base_val, now, sku, unit),
        )
    if new_pdef or new_sdef:
        conn.execute(
            'UPDATE trade_units SET purchase_default=CASE WHEN ? THEN 0 ELSE purchase_default END, '
            'sale_default=CASE WHEN ? THEN 0 ELSE sale_default END, revision=revision+1, updated_at=? '
            'WHERE sku=? AND unit!=? AND ((? AND purchase_default=1) OR (? AND sale_default=1))',
            (new_pdef, new_sdef, now, sku, unit, new_pdef, new_sdef),
        )
    saved = conn.execute("SELECT * FROM trade_units WHERE sku = ? AND unit = ?", (sku, unit)).fetchone()
    out = unit_row_to_dict(saved, base_unit)
    if is_base and out["barcode"] is None:
        out["barcode"] = prod["barcode"]
    return out


def get_trade_options_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    _check_keys(args, {"kind", "sku"}, {"query"})
    kind = args.get("kind")
    if kind not in ORDER_KINDS:
        raise BizError("INVALID_ARGUMENT", "kind 必须是 purchase 或 sale")
    sku = _clean_text(args["sku"], "sku", MAX_SKU_LEN)
    prod = _lookup_product(conn, "sku", sku)
    base_unit = prod["unit"]
    query = _opt_text(args, "query", MAX_NAME_LEN)

    urows = conn.execute(
        "SELECT * FROM trade_units WHERE sku = ? AND active = 1 ORDER BY is_base DESC, unit ASC", (sku,)
    ).fetchall()
    seen = set()
    units = []
    default_unit = base_unit
    for r in urows:
        f = 1 if r["unit"] == base_unit else int(r["unit_factor"])
        seen.add(r["unit"])
        units.append({"unit": r["unit"], "unit_factor": f})
        is_def = r["sale_default"] if kind == "sale" else r["purchase_default"]
        if is_def:
            default_unit = r["unit"]
    if base_unit not in seen:
        units.insert(0, {"unit": base_unit, "unit_factor": 1})

    pkind = "customer" if kind == "sale" else "supplier"
    clauses = ["kind = ?", "active = 1"]
    bind: list[Any] = [pkind]
    if query:
        like = like_pattern(query)
        clauses.append("(code LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\' OR contact LIKE ? ESCAPE '\\' OR phone LIKE ? ESCAPE '\\')")
        bind.extend([like, like, like, like])
    prows = conn.execute(
        "SELECT id, code, name FROM trade_partners WHERE " + " AND ".join(clauses) + " ORDER BY code ASC, id ASC",
        bind,
    ).fetchall()
    partners = [{"id": r["id"], "code": r["code"], "name": r["name"]} for r in prows]
    return {"partners": partners, "units": units, "base_unit": base_unit, "default_unit": default_unit}


# ---------------------------------------------------------------------------
# Price lists, rules, history & special approval workflow
# ---------------------------------------------------------------------------

def _list_row_to_dict(conn: sqlite3.Connection, row: sqlite3.Row, source: str | None = None) -> dict[str, Any]:
    rrows = conn.execute(
        "SELECT * FROM trade_price_rules WHERE list_id = ? ORDER BY rowid ASC", (row["id"],)
    ).fetchall()
    rules = []
    for r in rrows:
        rd = {
            "id": r["id"],
            "sku": r["sku"],
            "unit": r["unit"],
            "min_base_quantity": int(r["min_base_quantity"]),
            "unit_price_cents": r["unit_price_cents"],
            "discount_bps": r["discount_bps"],
        }
        rules.append(rd)
    out = {
        "id": row["id"],
        "kind": row["kind"],
        "code": row["code"],
        "name": row["name"],
        "partner_id": row["partner_id"],
        "price_group": row["price_group"],
        "valid_from": row["valid_from"],
        "valid_to": row["valid_to"],
        "active": bool(row["active"]),
        "status": row["status"],
        "reason": row["reason"],
        "approver": row["approver"],
        "approved_at": row["approved_at"],
        "note": row["review_note"],
        "review_note": row["review_note"],
        "revision": int(row["revision"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "rules": rules,
    }
    if source in AI_SOURCES:
        # 内部审批原因不暴露给模型
        out.pop("reason", None)
        out["reason"] = None
        out.pop("approver", None)
        out["approver"] = None
    return out


def _scope_key(kind: str, partner_id: str | None, price_group: str | None) -> tuple[Any, Any, Any]:
    # Group tier uses customer + price_group; customer-specific tier uses partner_id.
    return (kind, partner_id, price_group if not partner_id else None)


def _same_scope(row: sqlite3.Row, partner_id: str | None, price_group: str | None) -> bool:
    rp, rgp = row["partner_id"], row["price_group"]
    if rp != partner_id:
        return False
    if partner_id is not None:
        return True
    return (rgp or None) == (price_group or None)


def _dates_overlap(a_from: str, a_to: str | None, b_from: str, b_to: str | None) -> bool:
    hi_a = a_to or "9999-12-31"
    hi_b = b_to or "9999-12-31"
    return a_from <= hi_b and b_from <= hi_a


def _validate_and_norm_rules(conn: sqlite3.Connection, kind: str, rules_raw: Any) -> list[dict[str, Any]]:
    if not isinstance(rules_raw, list):
        raise BizError("INVALID_ARGUMENT", "rules 必须是数组", {"field": "rules"})
    if len(rules_raw) > 2000:
        raise BizError("INVALID_ARGUMENT", "单张价格表明细不能超过 2000 条", {"field": "rules"})
    out: list[dict[str, Any]] = []
    seen_tiers: set[tuple[str, str, int]] = set()
    seen_ids: set[str] = set()
    for idx, raw in enumerate(rules_raw):
        if not isinstance(raw, dict):
            raise BizError("INVALID_ARGUMENT", f"rules 第 {idx + 1} 项必须是对象")
        _check_keys(
            raw,
            {"sku", "unit"},
            {"id", "min_base_quantity", "unit_price_cents", "discount_bps"},
        )
        sku = _clean_text(raw["sku"], "sku", MAX_SKU_LEN)
        unit = _clean_text(raw["unit"], "unit", MAX_UNIT_LEN)
        prod = _lookup_product(conn, "sku", sku)
        # Validate that the rule unit is a known unit (base unit always valid).
        unit_factor(conn, sku, unit)
        if prod["unit"] != unit:
            # unit_factor already verified row exists and is active; fetch factor to bound min_base_quantity
            uf = unit_factor(conn, sku, unit)["unit_factor"]
        else:
            uf = 1
        min_q = _int_in_range(raw.get("min_base_quantity", 1), "min_base_quantity", 1, MAX_SAFE_INTEGER)
        if min_q > MAX_SAFE_INTEGER // max(1, uf):
            raise BizError("INVALID_ARGUMENT", "最低数量门槛过大", {"field": "min_base_quantity"})
        tier = (sku, unit, min_q)
        if tier in seen_tiers:
            raise BizError(
                "PRICE_CONFLICT",
                f"同一价格表内存在相同商品、单位和数量门槛的规则：{sku} / {unit} / ≥{min_q}",
                {"sku": sku, "unit": unit, "min_base_quantity": min_q},
            )
        seen_tiers.add(tier)

        if kind == "discount":
            if "discount_bps" not in raw or raw["discount_bps"] is None:
                raise BizError("INVALID_ARGUMENT", "折扣价格表规则必须提供 discount_bps（如九折=9000）", {"field": "discount_bps"})
            bps = _int_in_range(raw["discount_bps"], "discount_bps", 1, 10000)
            price = None
            if raw.get("unit_price_cents") is not None:
                raise BizError("INVALID_ARGUMENT", "折扣价格表规则只填 discount_bps，不填 unit_price_cents", {"field": "unit_price_cents"})
        else:
            if "unit_price_cents" not in raw or raw["unit_price_cents"] is None:
                raise BizError("INVALID_ARGUMENT", "价格表规则必须提供正整数单价 unit_price_cents", {"field": "unit_price_cents"})
            price = _int_in_range(raw["unit_price_cents"], "unit_price_cents", 1, MAX_PRICE_CENTS)
            bps = None
            if raw.get("discount_bps") is not None:
                raise BizError("INVALID_ARGUMENT", "固定价规则不能填 discount_bps", {"field": "discount_bps"})

        rid = raw.get("id")
        if rid is not None:
            rid = _clean_text(rid, "id", 80)
            if rid in seen_ids:
                raise BizError("PRICE_CONFLICT", f"价格表内规则 ID 重复：{rid}")
        else:
            rid = new_id("R")
        seen_ids.add(rid)
        out.append({
            "id": rid, "sku": sku, "unit": unit, "min_base_quantity": min_q,
            "unit_price_cents": price, "discount_bps": bps,
        })
    return out


def _check_cross_list_conflicts(
    conn: sqlite3.Connection,
    kind: str,
    exclude_id: str,
    partner_id: str | None,
    price_group: str | None,
    valid_from: str,
    valid_to: str | None,
    rules: list[dict[str, Any]],
    *,
    only_approved_special: bool = False,
) -> None:
    rows = conn.execute(
        "SELECT * FROM trade_price_lists WHERE kind = ? AND id != ? AND active = 1",
        (kind, exclude_id or ""),
    ).fetchall()
    new_tiers = {(r["sku"], r["unit"], r["min_base_quantity"]) for r in rules}
    if not new_tiers:
        return
    for other in rows:
        if not _same_scope(other, partner_id, price_group):
            continue
        if not _dates_overlap(other["valid_from"], other["valid_to"], valid_from, valid_to):
            continue
        if kind == "special":
            # Only approved special prices compete in effective pricing; check status accordingly.
            if only_approved_special and other["status"] != "approved":
                continue
            if not only_approved_special and other["status"] not in ("draft", "pending"):
                continue
        orows = conn.execute(
            "SELECT sku, unit, min_base_quantity FROM trade_price_rules WHERE list_id = ?", (other["id"],)
        ).fetchall()
        clash = new_tiers.intersection((o['sku'], o['unit'], o['min_base_quantity']) for o in orows)
        if clash:
            sku, unit, min_q = sorted(clash)[0]
            raise BizError(
                "PRICE_CONFLICT",
                f"与有效价格表 {other['code']}（{other['name']}）存在同范围、同单位、同数量门槛且日期重叠的规则",
                {"conflict_list_id": other["id"], "conflict_list_code": other["code"], "sku": sku, "unit": unit, "min_base_quantity": min_q},
            )


def _insert_history(conn: sqlite3.Connection, list_id: str, revision: int, snapshot: dict[str, Any], ts: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO trade_price_list_history (list_id, revision, snapshot_json, created_at) VALUES (?, ?, ?, ?)",
        (list_id, revision, json.dumps(snapshot, ensure_ascii=False, sort_keys=True), ts),
    )


def list_price_lists_data(conn: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    _check_keys(args, set(), {"kind", "query", "id", "active"})
    kind = _opt_text(args, "kind", 16)
    if kind is not None and kind not in PRICE_KINDS:
        raise BizError("INVALID_ARGUMENT", f"kind 必须是 {'/'.join(PRICE_KINDS)} 之一")
    query = _opt_text(args, "query", MAX_NAME_LEN)
    active = opt_bool_strict(args, "active")
    lid = _opt_text(args, "id", 80)

    if lid is not None:
        row = conn.execute("SELECT * FROM trade_price_lists WHERE id = ?", (lid,)).fetchone()
        if row is None:
            raise BizError("PRICE_LIST_NOT_FOUND", f"未找到价格表：{lid}", {"id": lid})
        obj = _list_row_to_dict(conn, row, source)
        hrows = conn.execute(
            "SELECT revision, snapshot_json FROM trade_price_list_history WHERE list_id = ? ORDER BY revision DESC",
            (lid,),
        ).fetchall()
        history = [json.loads(h["snapshot_json"]) for h in hrows]
        out = dict(obj)
        out["item"] = obj
        out["history"] = history
        out["items"] = [obj]
        return out

    clauses: list[str] = []
    bind: list[Any] = []
    if kind is not None:
        clauses.append("kind = ?")
        bind.append(kind)
    if active is not None:
        clauses.append("active = ?")
        bind.append(1 if active else 0)
    if query:
        like = like_pattern(query)
        clauses.append("(code LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\')")
        bind.extend([like, like])
    sql = "SELECT * FROM trade_price_lists"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY kind ASC, updated_at DESC, code ASC"
    rows = conn.execute(sql, bind).fetchall()
    return {"items": [_list_row_to_dict(conn, r, source) for r in rows]}


def save_price_list_data(conn: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    if set(args) == {'id', 'active', 'expected_revision'}:
        lid = _clean_text(args['id'], 'id', 80)
        row = conn.execute('SELECT * FROM trade_price_lists WHERE id=?', (lid,)).fetchone()
        if row is None:
            raise BizError('PRICE_LIST_NOT_FOUND', '未找到价格表')
        snapshot = _list_row_to_dict(conn, row)
        args = {**args, **{k: snapshot[k] for k in ('kind', 'code', 'name', 'valid_from', 'valid_to',
                                                'rules', 'partner_id', 'price_group', 'reason')}}
    _check_keys(
        args,
        {"kind", "code", "name", "rules"},
        {"id", "partner_id", "price_group", "valid_from", "valid_to", "active", "reason", "expected_revision"},
    )
    kind = args["kind"]
    if kind not in PRICE_KINDS:
        raise BizError("INVALID_ARGUMENT", f"kind 必须是 {'/'.join(PRICE_KINDS)} 之一", {"field": "kind"})
    lid_arg = args.get("id")
    existing = None
    if lid_arg is not None:
        lid = _clean_text(lid_arg, "id", 80)
        existing = conn.execute("SELECT * FROM trade_price_lists WHERE id = ?", (lid,)).fetchone()
        if existing is not None:
            if "expected_revision" not in args:
                raise BizError("INVALID_ARGUMENT", "编辑价格表必须提供 expected_revision", {"field": "expected_revision"})
            exp_rev = _int_in_range(args["expected_revision"], "expected_revision", 1, MAX_QUANTITY)
            if exp_rev != existing["revision"]:
                raise BizError(
                    "REVISION_CONFLICT",
                    "价格表已被他人修改，请刷新后重试",
                    {"expected_revision": exp_rev, "current_revision": existing["revision"]},
                )
            if existing["kind"] != kind:
                raise BizError("INVALID_ARGUMENT", "价格表类型 kind 不可更改")
        elif "expected_revision" in args:
            raise BizError("PRICE_LIST_NOT_FOUND", f"未找到价格表：{lid}", {"id": lid})
    else:
        lid = None

    code = _clean_text(args["code"], "code", 64)
    name = _clean_text(args["name"], "name", MAX_NAME_LEN)
    dup = conn.execute(
        "SELECT id FROM trade_price_lists WHERE kind = ? AND code = ? AND id != ?",
        (kind, code, lid or ""),
    ).fetchone()
    if dup is not None:
        raise BizError("PRICE_LIST_CODE_EXISTS", f"同类型价格表编号已存在：{code}", {"code": code})

    partner_id = _opt_text(args, "partner_id", 64)
    if partner_id is not None:
        prow = _get_partner_row(conn, partner_id)
        if prow["kind"] != "customer":
            raise BizError("PARTNER_KIND_MISMATCH", "销售价格表只能关联客户档案（供应商不能套用客户价）", {"partner_id": partner_id})
    if kind == "standard" and (partner_id is not None or (args.get("price_group") or "")):
        raise BizError("INVALID_ARGUMENT", "标准售价表为通用基准价，不能限定客户或客户组")
    if kind == "special" and partner_id is None:
        raise BizError("INVALID_ARGUMENT", "特批价格表必须指定客户 partner_id")

    price_group = _opt_text(args, 'price_group', 64) or None
    if price_group:
        _clean_text(price_group, 'price_group', 64)
    if partner_id is not None:
        price_group = None

    valid_from = clean_date(args["valid_from"], "valid_from") if args.get("valid_from") is not None \
        else (existing["valid_from"] if existing else local_biz_date())
    valid_to = opt_date(args, "valid_to", existing["valid_to"] if existing else None)
    if valid_to is not None and valid_to < valid_from:
        raise BizError("INVALID_ARGUMENT", "截止日期 valid_to 不能早于生效日期 valid_from", {"field": "valid_to"})

    active_arg = opt_bool_strict(args, "active")
    active = active_arg if active_arg is not None else (bool(existing["active"]) if existing else True)
    reason = _opt_text(args, "reason", MAX_NOTE_LEN) if "reason" in args else (existing["reason"] if existing else None)
    if reason is not None and not reason.strip():
        reason = ""

    if kind == 'customer' and not (partner_id or price_group):
        raise BizError('INVALID_ARGUMENT', '客户价必须绑定客户或价格组，通用价格请使用标准售价。', {'field': 'partner_id'})
    if partner_id and args.get('price_group'):
        raise BizError('INVALID_ARGUMENT', '不能同时限定客户和客户组。', {'field': 'price_group'})
    rules = _validate_and_norm_rules(conn, kind, args["rules"])
    if not rules and active and kind != 'special':
        raise BizError('INVALID_ARGUMENT', '启用前请至少填写一条价格明细。', {'field': 'rules'})
    for rule in rules:
        owner = conn.execute('SELECT list_id FROM trade_price_rules WHERE id=?', (rule['id'],)).fetchone()
        if owner and owner['list_id'] != lid:
            raise BizError('PRICE_CONFLICT', '明细编号已由其他价格表使用，请重新生成。', {'field': 'rules'})

    now = now_iso()
    if kind == "special":
        status = existing["status"] if existing else "draft"
        approver = existing["approver"] if existing else None
        approved_at = existing["approved_at"] if existing else None
        review_note = existing["review_note"] if existing else None
        # Any content modification to a non-draft special price requires re-approval.
        content_changed = True
        if existing is not None:
            old_rules = [
                {"sku": r["sku"], "unit": r["unit"], "min_base_quantity": r["min_base_quantity"],
                 "unit_price_cents": r["unit_price_cents"], "discount_bps": r["discount_bps"]}
                for r in conn.execute("SELECT * FROM trade_price_rules WHERE list_id = ? ORDER BY rowid ASC", (lid,)).fetchall()
            ]
            new_rules_cmp = [
                {k: r[k] for k in ("sku", "unit", "min_base_quantity", "unit_price_cents", "discount_bps")}
                for r in rules
            ]
            content_changed = (
                existing["code"] != code or existing["name"] != name
                or existing["partner_id"] != partner_id or (existing["price_group"] or None) != price_group
                or existing["valid_from"] != valid_from or (existing["valid_to"] or None) != valid_to
                or (existing["reason"] or "") != (reason or "")
                or old_rules != new_rules_cmp
            )
        if status != "draft" and content_changed:
            status = "draft"
            approver = None
            approved_at = None
        if status == "approved" and (not reason or not valid_to):
            raise BizError("INVALID_ARGUMENT", "特批价格必须有原因和有效期（valid_to）")
        # Cross-list conflict check only for already-approved content remaining approved.
        if status == "approved" and active and rules:
            _check_cross_list_conflicts(
                conn, kind, lid, partner_id, price_group, valid_from, valid_to, rules,
                only_approved_special=True,
            )
    else:
        status = "published"
        approver = None
        approved_at = None
        review_note = None
        if active and rules:
            _check_cross_list_conflicts(conn, kind, lid, partner_id, price_group, valid_from, valid_to, rules)

    if existing is None:
        if lid is None:
            lid = new_id("PL")
            while conn.execute("SELECT 1 FROM trade_price_lists WHERE id = ?", (lid,)).fetchone():
                lid = new_id("PL")
        elif conn.execute("SELECT 1 FROM trade_price_lists WHERE id = ?", (lid,)).fetchone():
            raise BizError("PRICE_LIST_ALREADY_EXISTS", f"价格表 ID 已存在：{lid}")
        rev = 1
        conn.execute(
            "INSERT INTO trade_price_lists (id, kind, code, name, partner_id, price_group, valid_from, valid_to, active, "
            "status, reason, approver, approved_at, review_note, revision, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (lid, kind, code, name, partner_id, price_group, valid_from, valid_to, 1 if active else 0,
             status, reason, approver, approved_at, review_note, rev, now, now),
        )
    else:
        rev = int(existing["revision"]) + 1
        lid = existing["id"]
        conn.execute(
            "UPDATE trade_price_lists SET code=?, name=?, partner_id=?, price_group=?, valid_from=?, valid_to=?, active=?, "
            "status=?, reason=?, approver=?, approved_at=?, review_note=?, revision=?, updated_at=? WHERE id=?",
            (code, name, partner_id, price_group, valid_from, valid_to, 1 if active else 0,
             status, reason, approver, approved_at, review_note, rev, now, lid),
        )
        conn.execute("DELETE FROM trade_price_rules WHERE list_id = ?", (lid,))

    for r in rules:
        conn.execute(
            "INSERT INTO trade_price_rules (id, list_id, sku, unit, min_base_quantity, unit_price_cents, discount_bps, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (r["id"], lid, r["sku"], r["unit"], r["min_base_quantity"], r["unit_price_cents"], r["discount_bps"], now),
        )

    saved_row = conn.execute("SELECT * FROM trade_price_lists WHERE id = ?", (lid,)).fetchone()
    snap = _list_row_to_dict(conn, saved_row)
    _insert_history(conn, lid, rev, snap, now)
    # Return full object directly (contains id and revision).
    return _list_row_to_dict(conn, saved_row, source)


def review_special_price_data(conn: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    _check_keys(args, {"id", "expected_revision", "action"}, {"approver", "note"})
    if source in AI_SOURCES:
        # Defense in depth: models may never run special-price review transitions.
        raise BizError("FORBIDDEN", "AI 模型无权提交或审批特批价格，请由人工操作", {"source": source})
    lid = _clean_text(args["id"], "id", 80)
    action = args["action"]
    if action not in REVIEW_ACTIONS:
        raise BizError("INVALID_ARGUMENT", "action 只能是 submit / approve / reject / revoke")
    row = conn.execute("SELECT * FROM trade_price_lists WHERE id = ?", (lid,)).fetchone()
    if row is None:
        raise BizError("PRICE_LIST_NOT_FOUND", f"未找到价格表：{lid}", {"id": lid})
    if row["kind"] != "special":
        raise BizError("INVALID_ARGUMENT", "review_special_price 仅适用于特批价格表（kind=special）")

    exp_rev = _int_in_range(args["expected_revision"], "expected_revision", 1, MAX_QUANTITY)
    if exp_rev != row["revision"]:
        raise BizError(
            "REVISION_CONFLICT",
            "特批价格表已被修改，请刷新后重试",
            {"expected_revision": exp_rev, "current_revision": row["revision"]},
        )

    approver = _opt_text(args, "approver", 100)
    note = _opt_text(args, "note", MAX_NOTE_LEN)
    from_status = row["status"]

    if action == "submit":
        if from_status not in ("draft", "rejected", "revoked"):
            raise BizError("INVALID_STATUS", f"当前状态 {from_status} 不能提交审批（仅草稿、已驳回或已撤销状态可提交）", {"status": from_status})
        rules = conn.execute("SELECT * FROM trade_price_rules WHERE list_id = ?", (lid,)).fetchall()
        if not rules:
            raise BizError("INVALID_ARGUMENT", "特批价格表为空，不能提交审批")
        if not (row["reason"] or "").strip():
            raise BizError("INVALID_ARGUMENT", "特批价格必须填写原因（reason）后才能提交")
        if not row["valid_to"]:
            raise BizError("INVALID_ARGUMENT", "特批价格必须设置截止日期 valid_to（有效期）后才能提交")
        to_status = "pending"

    elif action == "approve":
        if from_status != "pending":
            raise BizError("INVALID_STATUS", f"当前状态 {from_status} 不能批准（须先提交为 pending 待批状态）", {"status": from_status})
        if not approver or not approver.strip():
            raise BizError("INVALID_ARGUMENT", "批准特批价格必须提供批准人标识 approver", {"field": "approver"})
        if not (row["reason"] or "").strip() or not row["valid_to"] or not row["valid_from"]:
            raise BizError("INVALID_ARGUMENT", "特批价格缺少原因或有效期，不能批准")
        orules = [
            {"sku": r["sku"], "unit": r["unit"], "min_base_quantity": r["min_base_quantity"]}
            for r in conn.execute("SELECT * FROM trade_price_rules WHERE list_id = ?", (lid,)).fetchall()
        ]
        # Only check rules overlapping by SKU/unit/tier to allow disjoint products on same partner
        _check_special_approve_conflicts(conn, row, orules)
        to_status = "approved"
        approver_val = approver.strip()
        approved_at_val = now_iso()
        conn.execute(
            "UPDATE trade_price_lists SET status=?, approver=?, approved_at=?, review_note=?, active=1, revision=revision+1, updated_at=? WHERE id=?",
            (to_status, approver_val, approved_at_val, note, now_iso(), lid),
        )
        new_row = conn.execute("SELECT * FROM trade_price_lists WHERE id = ?", (lid,)).fetchone()
        snap = _list_row_to_dict(conn, new_row)
        _insert_history(conn, lid, snap["revision"], snap, now_iso())
        _log_approval(conn, lid, action, from_status, to_status, approver_val, note, source)
        return _list_row_to_dict(conn, new_row, source)

    elif action == "reject":
        if from_status != "pending":
            raise BizError("INVALID_STATUS", f"当前状态 {from_status} 不能驳回（须为 pending）", {"status": from_status})
        to_status = "rejected"

    else:  # revoke
        if from_status != "approved":
            raise BizError("INVALID_STATUS", f"当前状态 {from_status} 不能撤销（仅已批准状态可撤销）", {"status": from_status})
        to_status = "revoked"

    if to_status == "pending":
        conn.execute(
            "UPDATE trade_price_lists SET status=?, approver=NULL, approved_at=NULL, review_note=COALESCE(?, review_note), revision=revision+1, updated_at=? WHERE id=?",
            (to_status, note, now_iso(), lid),
        )
    else:
        conn.execute(
            "UPDATE trade_price_lists SET status=?, review_note=COALESCE(?, review_note), revision=revision+1, updated_at=? WHERE id=?",
            (to_status, note, now_iso(), lid),
        )
    new_row = conn.execute("SELECT * FROM trade_price_lists WHERE id = ?", (lid,)).fetchone()
    snap = _list_row_to_dict(conn, new_row)
    _insert_history(conn, lid, snap["revision"], snap, now_iso())
    _log_approval(conn, lid, action, from_status, to_status, approver, note, source)
    return _list_row_to_dict(conn, new_row, source)


def _check_special_approve_conflicts(conn: sqlite3.Connection, row: sqlite3.Row, orules: list[dict[str, Any]]) -> None:
    if not row["valid_to"]:
        raise BizError("INVALID_ARGUMENT", "特批价格必须有截止日期 valid_to")
    others = conn.execute(
        "SELECT * FROM trade_price_lists WHERE kind='special' AND status='approved' AND active=1 AND id != ? AND partner_id = ?",
        (row["id"], row["partner_id"]),
    ).fetchall()
    new_tiers = {(r["sku"], r["unit"], r["min_base_quantity"]) for r in orules}
    for o in others:
        if not _dates_overlap(o["valid_from"], o["valid_to"], row["valid_from"], row["valid_to"]):
            continue
        for r in conn.execute("SELECT sku, unit, min_base_quantity FROM trade_price_rules WHERE list_id = ?", (o["id"],)).fetchall():
            if (r["sku"], r["unit"], r["min_base_quantity"]) in new_tiers:
                raise BizError(
                    "PRICE_CONFLICT",
                    f"特批规则与其他已批准特批价格表 {o['code']} 存在重叠（同商品、同交易单位、同门槛、日期重叠）",
                    {"conflict_list_id": o["id"], "conflict_list_code": o["code"], "sku": r["sku"], "unit": r["unit"]},
                )


def _log_approval(conn, lid, action, from_status, to_status, approver, note, source) -> None:
    conn.execute(
        "INSERT INTO trade_approvals (id, list_id, action, from_status, to_status, approver, note, source, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (new_id("AP"), lid, action, from_status, to_status, approver, note, source or "web", now_iso()),
    )

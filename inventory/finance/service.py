"""收付款单、单据核销与往来对账。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from inventory.warehouse.common import (
    MAX_LIMIT,
    MAX_NOTE_LEN,
    MAX_PRICE_CENTS,
    MAX_QUANTITY,
    MAX_REQUEST_ID_LEN,
    BizError,
    _check_keys,
    _clean_text,
    _int_in_range,
    _opt_text,
)

PAY_METHODS = ("cash", "bank", "wechat", "alipay", "other")
PAY_KINDS = ("receipt", "payment")
DOC_KINDS_FOR = {"receipt": ("sale", "sale_return"), "payment": ("purchase", "purchase_return")}
OPEN_DOC_KIND = {"receipt": "sale", "payment": "purchase"}
PARTNER_KIND_FOR = {"receipt": "customer", "payment": "supplier"}
ID_PREFIX = {"receipt": "SK", "payment": "FK"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _local_date(iso: str | None) -> str:
    if not iso:
        return ""
    s = str(iso)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return s[:10]


def _validate_date(value: Any, field: str, *, required: bool = False) -> str | None:
    if value is None or value == "":
        if required:
            raise BizError("INVALID_ARGUMENT", f"字段 {field} 不能为空")
        return None
    if not isinstance(value, str):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是 YYYY-MM-DD 日期字符串")
    s = value.strip()
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError as exc:
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是 YYYY-MM-DD 格式的有效日期") from exc
    return s


def _like(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _partner_row(conn: sqlite3.Connection, partner_id: str) -> sqlite3.Row:
    try:
        row = conn.execute("SELECT * FROM trade_partners WHERE id = ?", (partner_id,)).fetchone()
    except sqlite3.OperationalError as exc:
        raise BizError("TRADE_MODULE_REQUIRED", "未接入往来单位模块，无法登记收付款。") from exc
    if row is None:
        raise BizError("PARTNER_NOT_FOUND", f"未找到往来单位：{partner_id}", {"partner_id": partner_id})
    return row


def _new_payment_id(conn: sqlite3.Connection, kind: str) -> str:
    head = f"{ID_PREFIX[kind]}{datetime.now().strftime('%Y%m%d')}-"
    row = conn.execute(
        "SELECT MAX(CAST(SUBSTR(id, ?) AS INTEGER)) FROM fin_payments WHERE id LIKE ?",
        (len(head) + 1, head + "%"),
    ).fetchone()
    seq = int(row[0] or 0) + 1 if row and row[0] is not None else 1
    while seq < 100000:
        cand = f"{head}{seq:03d}"
        if conn.execute("SELECT 1 FROM fin_payments WHERE id = ?", (cand,)).fetchone() is None:
            return cand
        seq += 1
    return head + "99999"


def _allocations_for(conn: sqlite3.Connection, payment_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT a.document_id, a.amount_cents, d.kind AS document_kind, d.total_cents AS document_total_cents "
        "FROM fin_payment_allocations a LEFT JOIN wh_documents d ON d.id = a.document_id "
        "WHERE a.payment_id = ? ORDER BY a.document_id",
        (payment_id,),
    ).fetchall()
    return [
        {
            "document_id": r["document_id"],
            "amount_cents": int(r["amount_cents"]),
            "document_kind": r["document_kind"],
            "document_total_cents": r["document_total_cents"],
        }
        for r in rows
    ]


def _payment_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    allocs = _allocations_for(conn, row["id"])
    allocated = sum(a["amount_cents"] for a in allocs)
    snapshot = json.loads(row["partner_snapshot"]) if row["partner_snapshot"] else None
    return {
        "id": row["id"], "kind": row["kind"], "partner_id": row["partner_id"],
        "partner": row["partner_name"], "partner_name": row["partner_name"],
        "partner_snapshot": snapshot, "amount_cents": int(row["amount_cents"]),
        "method": row["method"], "paid_at": row["paid_at"], "note": row["note"],
        "status": row["status"], "void_reason": row["void_reason"], "voided_at": row["voided_at"],
        "allocations": allocs, "allocated_cents": allocated,
        "unallocated_cents": int(row["amount_cents"]) - allocated,
        "created_at": row["created_at"], "source": row["source"], "request_id": row["request_id"],
    }


def _doc_allocated_cents(conn: sqlite3.Connection, document_id: str, as_of: str | None = None) -> int:
    sql = (
        "SELECT COALESCE(SUM(a.amount_cents), 0) AS s FROM fin_payment_allocations a "
        "JOIN fin_payments p ON p.id = a.payment_id WHERE a.document_id = ? AND p.status = 'active'"
    )
    bind: list[Any] = [document_id]
    if as_of:
        sql += " AND p.paid_at <= ?"
        bind.append(as_of)
    row = conn.execute(sql, bind).fetchone()
    return int(row["s"] or 0)


def _outstanding_docs(conn: sqlite3.Connection, partner_id: str, kind: str, as_of: str | None = None) -> list[dict[str, Any]]:
    open_kind = OPEN_DOC_KIND[kind]
    rows = conn.execute(
        "SELECT * FROM wh_documents WHERE partner_id = ? AND kind = ? ORDER BY created_at ASC, rowid ASC",
        (partner_id, open_kind),
    ).fetchall()
    out = []
    for r in rows:
        day = _local_date(r["created_at"])
        if as_of and day > as_of:
            continue
        total = int(r["total_cents"])
        paid = _doc_allocated_cents(conn, r["id"], as_of)
        outstanding = max(0, total - paid)
        if outstanding <= 0:
            continue
        out.append({
            "document_id": r["id"], "kind": r["kind"], "date": day,
            "total_cents": total, "allocated_cents": paid, "outstanding_cents": outstanding,
            "note": r["note"],
        })
    out.sort(key=lambda x: (x["date"], x["document_id"]))
    return out


def save_payment_data(conn: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    kind = args["kind"]
    partner = _partner_row(conn, args["partner_id"])
    expected_partner_kind = PARTNER_KIND_FOR[kind]
    if partner["kind"] != expected_partner_kind:
        raise BizError(
            "PARTNER_KIND_MISMATCH",
            "收款只能选择客户，付款只能选择供应商。",
            {"partner_id": partner["id"], "partner_kind": partner["kind"], "expected_kind": expected_partner_kind},
        )
    if not partner["active"]:
        raise BizError("PARTNER_INACTIVE", f"往来单位「{partner['name']}」已停用，不能登记新的收付款。", {"partner_id": partner["id"]})

    amount = args["amount_cents"]
    allocations_in = args.get("allocations")
    if args.get("document_id"):
        allocations_in = [{"document_id": args["document_id"], "amount_cents": amount}]
    allocations = []
    seen = set()
    total_alloc = 0
    for idx, item in enumerate(allocations_in or []):
        doc_id = item["document_id"]
        alloc = item["amount_cents"]
        if doc_id in seen:
            raise BizError("INVALID_ARGUMENT", f"同一单据不能重复核销：{doc_id}")
        seen.add(doc_id)
        total_alloc += alloc
        if total_alloc > amount:
            raise BizError("ALLOCATION_EXCEEDS_AMOUNT", "核销金额合计不能超过收付款金额。", {"amount_cents": amount, "allocated_cents": total_alloc})
        doc = conn.execute("SELECT * FROM wh_documents WHERE id = ?", (doc_id,)).fetchone()
        if doc is None:
            raise BizError("DOCUMENT_NOT_FOUND", f"核销单据不存在：{doc_id}", {"document_id": doc_id})
        expected_doc_kind = OPEN_DOC_KIND[kind]
        if doc["kind"] != expected_doc_kind:
            raise BizError(
                "DOCUMENT_KIND_MISMATCH",
                f"只能核销{'销售出库单' if kind == 'receipt' else '采购入库单'}，{doc_id} 是 {doc['kind']}。",
                {"document_id": doc_id, "document_kind": doc["kind"], "expected_kind": expected_doc_kind},
            )
        if doc["partner_id"] != args["partner_id"]:
            raise BizError("DOCUMENT_PARTNER_MISMATCH", f"单据 {doc_id} 不属于所选往来单位，不能核销。", {"document_id": doc_id})
        outstanding = int(doc["total_cents"]) - _doc_allocated_cents(conn, doc_id)
        if alloc > outstanding:
            raise BizError(
                "ALLOCATION_EXCEEDS_OUTSTANDING",
                f"单据 {doc_id} 未结金额只剩 {outstanding} 分，不能核销 {alloc} 分。",
                {"document_id": doc_id, "outstanding_cents": max(0, outstanding), "amount_cents": alloc},
            )
        allocations.append({"document_id": doc_id, "amount_cents": alloc})

    now = _now_iso()
    payment_id = _new_payment_id(conn, kind)
    snapshot = json.dumps({"id": partner["id"], "code": partner["code"], "name": partner["name"], "kind": partner["kind"]}, ensure_ascii=False, sort_keys=True)
    conn.execute(
        "INSERT INTO fin_payments (id, kind, partner_id, partner_name, partner_snapshot, amount_cents, method, paid_at, "
        "note, status, request_id, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
        (payment_id, kind, partner["id"], partner["name"], snapshot, amount, args["method"], args["paid_at"],
         args.get("note"), args["request_id"], source, now),
    )
    for a in allocations:
        conn.execute(
            "INSERT INTO fin_payment_allocations (payment_id, document_id, amount_cents) VALUES (?, ?, ?)",
            (payment_id, a["document_id"], a["amount_cents"]),
        )
    row = conn.execute("SELECT * FROM fin_payments WHERE id = ?", (payment_id,)).fetchone()
    return _payment_dict(conn, row)


def void_payment_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    payment_id = args["payment_id"]
    row = conn.execute("SELECT * FROM fin_payments WHERE id = ?", (payment_id,)).fetchone()
    if row is None:
        raise BizError("PAYMENT_NOT_FOUND", f"未找到收付款单据：{payment_id}", {"id": payment_id})
    if row["status"] != "active":
        raise BizError("ALREADY_VOID", f"收付款单据 {payment_id} 已作废，不能重复作废。", {"id": payment_id})
    conn.execute(
        "UPDATE fin_payments SET status = 'void', void_reason = ?, voided_at = ? WHERE id = ?",
        (args.get("reason"), _now_iso(), payment_id),
    )
    row = conn.execute("SELECT * FROM fin_payments WHERE id = ?", (payment_id,)).fetchone()
    return _payment_dict(conn, row)


def get_payment_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM fin_payments WHERE id = ?", (args["id"],)).fetchone()
    if row is None:
        raise BizError("PAYMENT_NOT_FOUND", f"未找到收付款单据：{args['id']}", {"id": args["id"]})
    return _payment_dict(conn, row)


def list_payments_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    clauses, bind = [], []
    if args.get("kind"):
        clauses.append("kind = ?")
        bind.append(args["kind"])
    if args.get("partner_id"):
        clauses.append("partner_id = ?")
        bind.append(args["partner_id"])
    status = args.get("status") or "all"
    if status != "all":
        clauses.append("status = ?")
        bind.append(status)
    if args.get("date_from"):
        clauses.append("paid_at >= ?")
        bind.append(args["date_from"])
    if args.get("date_to"):
        clauses.append("paid_at <= ?")
        bind.append(args["date_to"])
    query = args.get("query")
    if query:
        clauses.append("(id LIKE ? ESCAPE '\\' OR partner_name LIKE ? ESCAPE '\\' OR COALESCE(note,'') LIKE ? ESCAPE '\\')")
        pat = _like(query)
        bind.extend([pat, pat, pat])
    sql = "SELECT * FROM fin_payments"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY paid_at DESC, created_at DESC, id DESC"
    limit = args.get("limit")
    offset = args.get("offset") or 0
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    if offset:
        sql += ("" if limit is not None else " LIMIT -1") + f" OFFSET {int(offset)}"
    rows = conn.execute(sql, bind).fetchall()
    items = [_payment_dict(conn, r) for r in rows]
    active = [i for i in items if i["status"] == "active"]
    return {
        "items": items,
        "total": len(items),
        "active_amount_cents": sum(i["amount_cents"] for i in active),
    }


def get_partner_account_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    kind = args["kind"]
    partner = _partner_row(conn, args["partner_id"])
    expected = PARTNER_KIND_FOR[kind]
    if partner["kind"] != expected:
        raise BizError("PARTNER_KIND_MISMATCH", "收款对账只能查客户，付款对账只能查供应商。")
    date_from = args.get("date_from")
    date_to = args.get("date_to")
    doc_kinds = DOC_KINDS_FOR[kind]

    events: list[dict[str, Any]] = []
    for r in conn.execute(
        "SELECT * FROM wh_documents WHERE partner_id = ? AND kind IN (?, ?) ORDER BY created_at ASC, rowid ASC",
        (partner["id"], doc_kinds[0], doc_kinds[1]),
    ).fetchall():
        day = _local_date(r["created_at"])
        is_return = r["kind"].endswith("_return")
        amount = -int(r["total_cents"]) if is_return else int(r["total_cents"])
        events.append({
            "date": day, "sort": r["created_at"], "order": 0, "type": r["kind"],
            "ref_id": r["id"], "label": ("退货" if is_return else ("销售" if kind == "receipt" else "采购")) + " " + r["id"],
            "amount_cents": amount, "note": r["note"], "timestamp": r["created_at"],
        })
    for p in conn.execute(
        "SELECT * FROM fin_payments WHERE partner_id = ? AND kind = ? AND status = 'active' ORDER BY paid_at ASC, created_at ASC",
        (partner["id"], kind),
    ).fetchall():
        events.append({
            "date": p["paid_at"], "sort": p["paid_at"] + "T" + _now_iso(), "order": 1, "type": kind,
            "ref_id": p["id"], "label": ("收款" if kind == "receipt" else "付款") + " " + p["id"],
            "amount_cents": -int(p["amount_cents"]), "note": p["note"], "timestamp": p["created_at"],
            "methods": p["method"],
        })
    events.sort(key=lambda e: (e["date"], e["order"], e["sort"], e["ref_id"]))

    opening = 0
    if date_from:
        opening = sum(e["amount_cents"] for e in events if e["date"] < date_from)
    balance = opening
    lines = []
    total_docs = 0
    total_returns = 0
    total_paid = 0
    for e in events:
        in_range = (not date_from or e["date"] >= date_from) and (not date_to or e["date"] <= date_to)
        if not in_range:
            continue
        balance += e["amount_cents"]
        if e["type"] in ("sale", "purchase"):
            total_docs += e["amount_cents"]
        elif e["type"].endswith("_return"):
            total_returns += -e["amount_cents"]
        else:
            total_paid += -e["amount_cents"]
        lines.append({
            "date": e["date"], "type": e["type"], "ref_id": e["ref_id"], "label": e["label"],
            "amount_cents": e["amount_cents"], "balance_cents": balance, "note": e["note"],
        })
    return {
        "kind": kind,
        "partner": {"id": partner["id"], "code": partner["code"], "name": partner["name"], "kind": partner["kind"], "active": bool(partner["active"])},
        "date_from": date_from, "date_to": date_to,
        "opening_cents": opening, "closing_cents": balance,
        "total_docs_cents": total_docs, "total_returns_cents": total_returns, "paid_cents": total_paid,
        "balance_cents": balance, "advance_cents": max(0, -balance),
        "lines": lines,
        "outstanding": _outstanding_docs(conn, partner["id"], kind, date_to),
    }


def list_partner_accounts_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    kind = args["kind"]
    expected = PARTNER_KIND_FOR[kind]
    date_from = args.get("date_from")
    date_to = args.get("date_to")
    doc_kinds = DOC_KINDS_FOR[kind]
    partners = conn.execute("SELECT * FROM trade_partners WHERE kind = ? ORDER BY code", (expected,)).fetchall()

    docs_by: dict[str, dict[str, Any]] = {}
    for r in conn.execute(
        "SELECT partner_id, kind, total_cents, created_at FROM wh_documents WHERE partner_id IS NOT NULL AND kind IN (?, ?)",
        doc_kinds,
    ).fetchall():
        day = _local_date(r["created_at"])
        if date_from and day < date_from:
            continue
        if date_to and day > date_to:
            continue
        agg = docs_by.setdefault(r["partner_id"], {"docs": 0, "returns": 0, "last": "", "count": 0})
        if r["kind"].endswith("_return"):
            agg["returns"] += int(r["total_cents"])
        else:
            agg["docs"] += int(r["total_cents"])
            agg["count"] += 1
        if day > agg["last"]:
            agg["last"] = day

    pays_by: dict[str, dict[str, Any]] = {}
    for p in conn.execute(
        "SELECT partner_id, amount_cents, paid_at FROM fin_payments WHERE kind = ? AND status = 'active'", (kind,)
    ).fetchall():
        day = p["paid_at"]
        if date_from and day < date_from:
            continue
        if date_to and day > date_to:
            continue
        agg = pays_by.setdefault(p["partner_id"], {"paid": 0, "last": ""})
        agg["paid"] += int(p["amount_cents"])
        if day > agg["last"]:
            agg["last"] = day

    items = []
    for p in partners:
        d = docs_by.get(p["id"])
        pa = pays_by.get(p["id"])
        if not d and not pa and not args.get("include_zero"):
            continue
        docs_total = d["docs"] if d else 0
        returns_total = d["returns"] if d else 0
        paid = pa["paid"] if pa else 0
        balance = docs_total - returns_total - paid
        last = max(d["last"] if d else "", pa["last"] if pa else "")
        items.append({
            "partner_id": p["id"], "code": p["code"], "name": p["name"], "active": bool(p["active"]),
            "total_docs_cents": docs_total, "total_returns_cents": returns_total, "paid_cents": paid,
            "balance_cents": balance, "advance_cents": max(0, -balance),
            "doc_count": d["count"] if d else 0, "last_activity": last,
        })
    items.sort(key=lambda x: (-x["balance_cents"], x["code"]))
    total_balance = sum(i["balance_cents"] for i in items)
    return {
        "kind": kind, "date_from": date_from, "date_to": date_to, "items": items,
        "totals": {
            "total_docs_cents": sum(i["total_docs_cents"] for i in items),
            "total_returns_cents": sum(i["total_returns_cents"] for i in items),
            "paid_cents": sum(i["paid_cents"] for i in items),
            "balance_cents": total_balance,
            "positive_cents": sum(max(0, i["balance_cents"]) for i in items),
            "advance_cents": sum(i["advance_cents"] for i in items),
        },
    }


def customer_balance_cents(conn: sqlite3.Connection, partner_id: str) -> int:
    """客户当前应收余额（销售 − 销退 − 有效收款），正数为欠款。"""
    docs = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind = 'sale' THEN total_cents ELSE -total_cents END), 0) AS s "
        "FROM wh_documents WHERE partner_id = ? AND kind IN ('sale', 'sale_return')",
        (partner_id,),
    ).fetchone()
    paid = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) AS s FROM fin_payments "
        "WHERE partner_id = ? AND kind = 'receipt' AND status = 'active'",
        (partner_id,),
    ).fetchone()
    return int(docs["s"]) - int(paid["s"])


def check_credit_limit(conn: sqlite3.Connection, partner_id: str, new_sale_cents: int) -> None:
    """销售过账前校验客户信用额度：额度为 0 表示不限制。超限抛 CREDIT_LIMIT_EXCEEDED 回滚整单。"""
    try:
        row = conn.execute("SELECT * FROM trade_partners WHERE id = ?", (partner_id,)).fetchone()
    except sqlite3.OperationalError:
        return
    if row is None or "credit_limit_cents" not in row.keys():
        return
    limit = int(row["credit_limit_cents"] or 0)
    if limit <= 0:
        return
    balance = customer_balance_cents(conn, partner_id)
    if balance + new_sale_cents > limit:
        raise BizError(
            "CREDIT_LIMIT_EXCEEDED",
            f"客户「{row['name']}」超出信用额度：当前欠款 {balance} 分，本单 {new_sale_cents} 分，信用额度 {limit} 分。请先收款或调整额度。",
            {"partner_id": partner_id, "balance_cents": balance, "new_sale_cents": new_sale_cents,
             "credit_limit_cents": limit, "over_cents": balance + new_sale_cents - limit},
        )

"""通知提醒：待审核、补货建议、信用额度/账期逾期、今日/本月经营简报（只读）。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from inventory.warehouse.common import BizError, _check_keys

VERSION = "1.0.0"
COST_SCALE = 10_000

__all__ = ["VERSION", "install", "actions", "tool_specs"]


def install(conn: sqlite3.Connection) -> None:
    return None


def tool_specs() -> list[Any]:
    return []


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


def _today_str() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _round_micros(micros: int) -> int:
    return (int(micros) + COST_SCALE // 2) // COST_SCALE


def _period_brief(conn: sqlite3.Connection, date_from: str, date_to: str) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT d.id, d.kind, d.created_at, d.total_cents FROM wh_documents d "
        "WHERE d.kind IN ('sale','sale_return','purchase','purchase_return')"
    ).fetchall()
    docs_in = []
    for r in rows:
        day = _local_date(r["created_at"])
        if date_from <= day <= date_to:
            docs_in.append(r)
    sale = sum(int(r["total_cents"] or 0) for r in docs_in if r["kind"] == "sale")
    sale_ret = sum(int(r["total_cents"] or 0) for r in docs_in if r["kind"] == "sale_return")
    purchase = sum(int(r["total_cents"] or 0) for r in docs_in if r["kind"] == "purchase")
    purchase_ret = sum(int(r["total_cents"] or 0) for r in docs_in if r["kind"] == "purchase_return")
    doc_ids = [r["id"] for r in docs_in if r["kind"] in ("sale", "sale_return")]
    cost_micros = 0
    estimated = 0
    if doc_ids:
        states = {r["sku"]: int(r["avg_cost_micros"] or 0) for r in conn.execute("SELECT sku, avg_cost_micros FROM inv_cost_state").fetchall()}
        marks = ",".join("?" * len(doc_ids))
        for ln in conn.execute(
            f"SELECT d.kind, l.sku, l.base_quantity, l.cost_total_micros FROM wh_lines l "
            f"JOIN wh_documents d ON d.id = l.document_id WHERE l.document_id IN ({marks}) "
            f"AND d.kind IN ('sale','sale_return')",
            doc_ids,
        ).fetchall():
            is_ret = ln["kind"] == "sale_return"
            qty = int(ln["base_quantity"] or 0)
            if ln["cost_total_micros"] is None:
                est = states.get(ln["sku"], 0) * qty
                cost_micros += est if is_ret else -est
                estimated += 1
            else:
                cost_micros += -int(ln["cost_total_micros"])
    cost_cents = _round_micros(cost_micros)
    revenue = sale - sale_ret
    return {
        "sales_cents": sale, "sales_return_cents": sale_ret, "sales_net_cents": revenue,
        "purchase_cents": purchase, "purchase_return_cents": purchase_ret,
        "purchase_net_cents": purchase - purchase_ret,
        "cost_cents": cost_cents, "profit_cents": revenue - cost_cents, "has_estimated": estimated > 0,
        "doc_count": len([r for r in docs_in if r["kind"] in ("sale", "purchase")]),
        "sale_doc_count": len([r for r in docs_in if r["kind"] == "sale"]),
        "purchase_doc_count": len([r for r in docs_in if r["kind"] == "purchase"]),
    }


def _overdue_docs(conn: sqlite3.Connection, today: str, limit: int) -> list[dict[str, Any]]:
    out = []
    partners = conn.execute(
        "SELECT * FROM trade_partners WHERE payment_term_days > 0"
    ).fetchall()
    for p in partners:
        if "payment_term_days" not in p.keys():
            continue
        term = int(p["payment_term_days"] or 0)
        if term <= 0:
            continue
        kind = "receipt" if p["kind"] == "customer" else "payment"
        doc_kind = "sale" if p["kind"] == "customer" else "purchase"
        docs = conn.execute(
            "SELECT * FROM wh_documents WHERE partner_id = ? AND kind = ? ORDER BY created_at ASC",
            (p["id"], doc_kind),
        ).fetchall()
        for d in docs:
            day = _local_date(d["created_at"])
            if not day or day > today:
                continue
            alloc = conn.execute(
                "SELECT COALESCE(SUM(a.amount_cents), 0) AS s FROM fin_payment_allocations a "
                "JOIN fin_payments f ON f.id = a.payment_id WHERE a.document_id = ? AND f.status = 'active'",
                (d["id"],),
            ).fetchone()
            outstanding = int(d["total_cents"] or 0) - int(alloc["s"] or 0)
            if outstanding <= 0:
                continue
            try:
                due = datetime.strptime(day, "%Y-%m-%d").date() + timedelta(days=term)
            except ValueError:
                continue
            if due >= datetime.strptime(today, "%Y-%m-%d").date():
                continue
            overdue_days = (datetime.strptime(today, "%Y-%m-%d").date() - due).days
            out.append({
                "type": "overdue", "severity": "danger" if overdue_days > 30 else "warn",
                "title": f"{'客户' if p['kind'] == 'customer' else '供应商'}「{p['name']}」账款逾期",
                "detail": f"{d['id']} 未结 {outstanding} 分（¥{outstanding // 100}.{outstanding % 100:02d}），已逾期 {overdue_days} 天（账期 {term} 天）",
                "partner_id": p["id"], "partner_name": p["name"], "document_id": d["id"],
                "outstanding_cents": outstanding, "overdue_days": overdue_days, "term_days": term, "link": "finance",
            })
    out.sort(key=lambda x: (-x["overdue_days"], -x["outstanding_cents"]))
    return out[:limit]


def _credit_alerts(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    from inventory.finance.service import customer_balance_cents
    out = []
    for p in conn.execute("SELECT * FROM trade_partners WHERE kind = 'customer' AND credit_limit_cents > 0").fetchall():
        if "credit_limit_cents" not in p.keys():
            continue
        limit_cents = int(p["credit_limit_cents"] or 0)
        if limit_cents <= 0:
            continue
        balance = customer_balance_cents(conn, p["id"])
        if balance > limit_cents:
            over = balance - limit_cents
            out.append({
                "type": "credit_limit", "severity": "danger",
                "title": f"客户「{p['name']}」超出信用额度",
                "detail": f"当前欠款 ¥{balance // 100}.{balance % 100:02d}，信用额度 ¥{limit_cents // 100}.{limit_cents % 100:02d}，超 {over // 100}.{over % 100:02d} 元；新的销售过账会被阻止",
                "partner_id": p["id"], "partner_name": p["name"], "balance_cents": balance,
                "credit_limit_cents": limit_cents, "over_cents": over, "link": "finance",
            })
    out.sort(key=lambda x: -x["over_cents"])
    return out[:limit]


def notifications_data(conn: sqlite3.Connection, args: dict[str, Any], user: dict[str, Any] | None = None) -> dict[str, Any]:
    _check_keys(args, set(), {"limit"})
    limit = args.get("limit") if isinstance(args.get("limit"), int) and 1 <= args.get("limit") <= 50 else 8
    today = _today_str()
    today_dt = datetime.strptime(today, "%Y-%m-%d").date()
    month_from = today_dt.replace(day=1).strftime("%Y-%m-%d")

    # 待审核单据
    draft_rows = conn.execute(
        "SELECT id, doc_no, kind, partner, maker, total_cents, updated_at FROM doc_drafts "
        "WHERE status = 'draft' ORDER BY updated_at DESC"
    ).fetchall()
    draft_items = [{
        "type": "pending_draft", "severity": "info", "title": f"待审核单据 {r['doc_no']}",
        "detail": f"{r['maker'] or '制单人'} 提交" + (f" · {r['partner']}" if r["partner"] else "") + f" · ¥{int(r['total_cents'] or 0) // 100}.{int(r['total_cents'] or 0) % 100:02d}",
        "document_id": r["doc_no"], "draft_id": r["id"], "kind": r["kind"], "link": "audit",
    } for r in draft_rows[:limit]]

    # 低库存 / 补货建议
    low_rows = conn.execute(
        "SELECT sku, name, unit, stock, low_stock FROM products "
        "WHERE low_stock > 0 AND stock <= low_stock ORDER BY (stock * 1.0 / low_stock) ASC, sku ASC"
    ).fetchall()
    low_items = [{
        "type": "low_stock", "severity": "warn" if int(r["stock"]) > 0 else "danger",
        "title": f"{r['name']}（{r['sku']}）库存不足",
        "detail": f"当前 {r['stock']} {r['unit']}，预警线 {r['low_stock']} {r['unit']}；建议补货 {max(int(r['low_stock']) * 2 - int(r['stock']), 1)} {r['unit']}",
        "sku": r["sku"], "stock": int(r["stock"]), "low_stock": int(r["low_stock"]),
        "suggest_qty": max(int(r["low_stock"]) * 2 - int(r["stock"]), 1), "unit": r["unit"], "link": "products",
    } for r in low_rows[:limit]]

    # 应收提醒：权限限制 finance 的用户不展示
    perms = (user or {}).get("permissions") if isinstance(user, dict) else None
    allow_finance = True
    if isinstance(perms, dict) and isinstance(perms.get("modules"), dict):
        allow_finance = perms["modules"].get("finance", True) is not False
    credit_items = _credit_alerts(conn, limit) if allow_finance else []
    overdue_items = _overdue_docs(conn, today, limit) if allow_finance else []
    receivable_items = (credit_items + overdue_items)[:limit]

    today_brief = _period_brief(conn, today, today)
    month_brief = _period_brief(conn, month_from, today)
    counts = {
        "pending_drafts": len(draft_rows), "low_stock": len(low_rows),
        "credit_limit": len(credit_items), "overdue": len(overdue_items),
        "receivables": len(credit_items) + len(overdue_items),
    }
    counts["total"] = counts["pending_drafts"] + counts["low_stock"] + counts["receivables"]
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "month_from": month_from,
        "counts": counts,
        "pending_drafts": {"count": len(draft_rows), "items": draft_items},
        "low_stock": {"count": len(low_rows), "items": low_items},
        "receivables": {"count": len(credit_items) + len(overdue_items), "items": receivable_items},
        "brief": {"today": today_brief, "month": month_brief},
    }


def actions(service: Any) -> dict[str, Any]:
    def _get(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        try:
            if not isinstance(args, dict):
                raise BizError("INVALID_ARGUMENT", "参数必须是对象（字典）")
            if "source" in args:
                raise BizError("INVALID_ARGUMENT", "source 只能由宿主传入，不能放在 args 内")
            from inventory.oplog.context import get_user
            user = get_user()
            with service.store.read() as conn:
                return {"ok": True, "data": notifications_data(conn, args, user)}
        except BizError as exc:
            return {"ok": False, "error": exc.to_dict()}
        except sqlite3.Error as exc:
            return {"ok": False, "error": {"code": "DATABASE_ERROR", "message": f"数据库操作失败：{exc}"}}

    return {"get_notifications": _get}

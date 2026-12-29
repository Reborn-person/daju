"""经营报表：销售/采购汇总、进销存汇总、库存货值与毛利（只读）。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from inventory.warehouse.common import (
    BizError,
    _check_keys,
    _opt_text,
)

VERSION = "1.0.0"
COST_SCALE = 10_000

__all__ = ["VERSION", "install", "actions", "tool_specs"]


def install(conn: sqlite3.Connection) -> None:
    # 纯查询模块，无需建表。
    return None


def tool_specs() -> list[Any]:
    from ai.tools import ToolSpec

    date_range = {
        "date_from": {"type": "string", "description": "开始日期 YYYY-MM-DD（含当天）；省略表示不限起始"},
        "date_to": {"type": "string", "description": "结束日期 YYYY-MM-DD（含当天）；省略表示到今天"},
    }

    def obj(props: dict[str, Any]) -> dict[str, Any]:
        return {"type": "object", "properties": props, "required": [], "additionalProperties": False}

    group_prop = {"type": "string", "enum": ["day", "partner", "product"], "description": "分组方式：day 按日期、partner 按客户/供应商、product 按商品"}
    return [
        ToolSpec(
            name="report_sales_summary",
            description="查询销售报表（只读）：销售出库减退货的金额、数量与单据数，可按日期/客户/商品分组；金额单位为分。返回 data.items 与 data.totals。",
            input_schema=obj({**date_range, "group_by": group_prop, "partner_id": {"type": "string"}, "sku": {"type": "string"}}),
            is_write=False, summary="销售报表",
        ),
        ToolSpec(
            name="report_purchase_summary",
            description="查询采购报表（只读）：采购入库减退货的金额、数量与单据数，可按日期/供应商/商品分组；金额单位为分。返回 data.items 与 data.totals。",
            input_schema=obj({**date_range, "group_by": group_prop, "partner_id": {"type": "string"}, "sku": {"type": "string"}}),
            is_write=False, summary="采购报表",
        ),
        ToolSpec(
            name="report_profit",
            description="查询毛利报表（只读）：销售收入、销售成本、毛利、毛利率（margin_bps，10000=100%），可按商品/客户/日期分组；金额单位为分。历史旧单据成本可能按当前均价估算（totals.has_estimated）。",
            input_schema=obj({**date_range, "group_by": {"type": "string", "enum": ["day", "partner", "product"]}}),
            is_write=False, summary="毛利报表",
        ),
        ToolSpec(
            name="report_inventory",
            description="查询库存货值表（只读）：每个 SKU 的当前库存、移动加权均价、库存成本货值与参考价；金额单位为分。可按仓库或关键词筛选。",
            input_schema=obj({"warehouse_id": {"type": "string"}, "query": {"type": "string"}}),
            is_write=False, summary="库存货值",
        ),
        ToolSpec(
            name="report_stock_summary",
            description="查询进销存汇总（只读）：按 SKU 统计期初、入库、出库、期末数量以及采购净额、销售净额；金额单位为分，数量为基础单位。",
            input_schema=obj({**date_range, "warehouse_id": {"type": "string"}, "sku": {"type": "string"}}),
            is_write=False, summary="进销存汇总",
        ),
    ]


def _wrap(fn):
    def handler(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        try:
            if not isinstance(args, dict):
                raise BizError("INVALID_ARGUMENT", "参数必须是对象（字典）")
            if "source" in args:
                raise BizError("INVALID_ARGUMENT", "source 只能由宿主传入，不能放在 args 内")
            return {"ok": True, "data": fn(args, source, dry_run)}
        except BizError as exc:
            return {"ok": False, "error": exc.to_dict()}
        except sqlite3.Error as exc:
            return {"ok": False, "error": {"code": "DATABASE_ERROR", "message": f"数据库操作失败：{exc}"}}

    return handler


def _validate_date(value: Any, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是 YYYY-MM-DD 日期字符串")
    s = value.strip()
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError as exc:
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是 YYYY-MM-DD 格式的有效日期") from exc
    return s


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


def _round_micros(micros: int) -> int:
    return (int(micros) + COST_SCALE // 2) // COST_SCALE


def _fetch_lines(conn: sqlite3.Connection, kinds: tuple[str, ...], date_from: str | None, date_to: str | None):
    marks = ",".join("?" * len(kinds))
    rows = conn.execute(
        f"SELECT d.id AS doc_id, d.kind, d.created_at, d.partner_id, d.partner, d.total_cents AS doc_total_cents, "
        f"l.line_no, l.sku, l.name, l.unit, l.base_quantity, l.quantity, l.unit_price_cents, "
        f"l.total_cents AS line_total_cents, l.warehouse_id, l.cost_unit_micros, l.cost_total_micros, "
        f"l.ref_document_id, l.ref_line_no "
        f"FROM wh_documents d JOIN wh_lines l ON l.document_id = d.id "
        f"WHERE d.kind IN ({marks}) ORDER BY d.created_at ASC, d.id ASC, l.line_no ASC",
        kinds,
    ).fetchall()
    out = []
    for r in rows:
        day = _local_date(r["created_at"])
        if date_from and day < date_from:
            continue
        if date_to and day > date_to:
            continue
        d = dict(r)
        d["_day"] = day
        out.append(d)
    return out


def _partner_label(row: dict[str, Any]) -> str:
    if row.get("partner"):
        return str(row["partner"])
    if row.get("partner_id"):
        return str(row["partner_id"])
    return "未指定往来方"


def _check_range(date_from: str | None, date_to: str | None) -> None:
    if date_from and date_to and date_from > date_to:
        raise BizError("INVALID_ARGUMENT", "开始日期不能晚于结束日期")


# ---------------------------------------------------------------------------
# 销售 / 采购汇总
# ---------------------------------------------------------------------------

def _summary_report(conn: sqlite3.Connection, args: dict[str, Any], *, side: str) -> dict[str, Any]:
    _check_keys(args, set(), {"date_from", "date_to", "group_by", "partner_id", "sku"})
    date_from = _validate_date(args.get("date_from"), "date_from")
    date_to = _validate_date(args.get("date_to"), "date_to")
    _check_range(date_from, date_to)
    group_by = args.get("group_by") or "day"
    if group_by not in ("day", "partner", "product"):
        raise BizError("INVALID_ARGUMENT", "group_by 只能是 day / partner / product")
    partner_filter = _opt_text(args, "partner_id", 64)
    sku_filter = _opt_text(args, "sku", 64)
    kinds = ("sale", "sale_return") if side == "sales" else ("purchase", "purchase_return")
    return_kind = kinds[1]

    lines = _fetch_lines(conn, kinds, date_from, date_to)
    groups: dict[Any, dict[str, Any]] = {}
    totals = {"sale_cents": 0, "return_cents": 0, "net_cents": 0, "doc_count": 0}
    seen_docs: dict[Any, set[str]] = {}
    all_docs: set[str] = set()

    for ln in lines:
        if partner_filter and ln.get("partner_id") != partner_filter:
            continue
        if sku_filter and ln.get("sku") != sku_filter:
            continue
        is_return = ln["kind"] == return_kind
        amount = int(ln["line_total_cents"] or 0)
        if group_by == "day":
            key = label = ln["_day"]
        elif group_by == "partner":
            key = ln.get("partner_id") or ("text:" + str(ln.get("partner") or ""))
            label = _partner_label(ln)
        else:
            key, label = ln["sku"], ln["name"]
        g = groups.get(key)
        if g is None:
            g = {
                "key": key, "label": label,
                "sale_cents": 0, "return_cents": 0, "net_cents": 0, "doc_count": 0,
                "sale_qty": 0, "return_qty": 0, "net_qty": 0,
            }
            if group_by == "day":
                g["date"] = label
            elif group_by == "partner":
                g["partner_id"] = ln.get("partner_id")
                g["partner_name"] = _partner_label(ln)
            else:
                g["sku"] = ln["sku"]
                g["name"] = ln["name"]
                g["unit"] = ln["unit"]
            groups[key] = g
        qty = int(ln["base_quantity"] or 0)
        if is_return:
            g["return_cents"] += amount
            g["return_qty"] += qty
            totals["return_cents"] += amount
        else:
            g["sale_cents"] += amount
            g["sale_qty"] += qty
            totals["sale_cents"] += amount
        g["net_cents"] = g["sale_cents"] - g["return_cents"]
        g["net_qty"] = g["sale_qty"] - g["return_qty"]
        seen_docs.setdefault(key, set()).add(ln["doc_id"])
        all_docs.add(ln["doc_id"])
    totals["net_cents"] = totals["sale_cents"] - totals["return_cents"]
    totals["doc_count"] = len(all_docs)
    items = list(groups.values())
    for g in items:
        g["doc_count"] = len(seen_docs.get(g["key"], set()))
    if group_by == "day":
        items.sort(key=lambda x: x["key"])
    else:
        items.sort(key=lambda x: (-x["net_cents"], str(x["label"])))
    return {
        "report": side, "group_by": group_by, "date_from": date_from, "date_to": date_to,
        "items": items, "totals": totals,
    }


# ---------------------------------------------------------------------------
# 毛利报表
# ---------------------------------------------------------------------------

def _profit_report(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    _check_keys(args, set(), {"date_from", "date_to", "group_by"})
    date_from = _validate_date(args.get("date_from"), "date_from")
    date_to = _validate_date(args.get("date_to"), "date_to")
    _check_range(date_from, date_to)
    group_by = args.get("group_by") or "product"
    if group_by not in ("day", "partner", "product"):
        raise BizError("INVALID_ARGUMENT", "group_by 只能是 day / partner / product")

    lines = _fetch_lines(conn, ("sale", "sale_return"), date_from, date_to)
    cost_states = {
        r["sku"]: int(r["avg_cost_micros"] or 0)
        for r in conn.execute("SELECT sku, avg_cost_micros FROM inv_cost_state").fetchall()
    }
    groups: dict[Any, dict[str, Any]] = {}
    estimated_lines = 0
    total_rev = 0
    total_cost_micros = 0
    seen_docs: dict[Any, set[str]] = {}

    for ln in lines:
        is_return = ln["kind"] == "sale_return"
        revenue = int(ln["line_total_cents"] or 0)
        qty = int(ln["base_quantity"] or 0)
        if is_return:
            revenue = -revenue
            qty = -qty
        cost_total = ln.get("cost_total_micros")
        if cost_total is None:
            # 升级前旧单据没有成本快照，按当前移动加权均价估算
            cost_micros = cost_states.get(ln["sku"], 0) * abs(qty)
            cost_micros = -cost_micros if is_return else cost_micros
            estimated_lines += 1
        else:
            # cost_total_micros 记录库存价值变动（销售为负、退货为正），销售成本取相反数
            cost_micros = -int(cost_total)
        if group_by == "day":
            key = label = ln["_day"]
        elif group_by == "partner":
            key = ln.get("partner_id") or ("text:" + str(ln.get("partner") or ""))
            label = _partner_label(ln)
        else:
            key, label = ln["sku"], ln["name"]
        g = groups.get(key)
        if g is None:
            g = {
                "key": key, "label": label, "revenue_cents": 0, "cost_micros": 0, "cost_cents": 0,
                "profit_cents": 0, "margin_bps": 0, "net_qty": 0, "doc_count": 0,
            }
            if group_by == "day":
                g["date"] = label
            elif group_by == "partner":
                g["partner_id"] = ln.get("partner_id")
                g["partner_name"] = label
            else:
                g["sku"] = ln["sku"]
                g["name"] = ln["name"]
                g["unit"] = ln["unit"]
            groups[key] = g
        g["revenue_cents"] += revenue
        g["cost_micros"] += cost_micros
        g["net_qty"] += qty
        seen_docs.setdefault(key, set()).add(ln["doc_id"])
        total_rev += revenue
        total_cost_micros += cost_micros
    for key, g in groups.items():
        g["cost_cents"] = _round_micros(g["cost_micros"])
        g["profit_cents"] = g["revenue_cents"] - g["cost_cents"]
        g["margin_bps"] = (g["profit_cents"] * 10000 // g["revenue_cents"]) if g["revenue_cents"] > 0 else 0
        g["doc_count"] = len(seen_docs.get(key, set()))
        g.pop("cost_micros", None)
    items = list(groups.values())
    if group_by == "day":
        items.sort(key=lambda x: x["key"])
    else:
        items.sort(key=lambda x: (-x["profit_cents"], str(x["label"])))
    total_cost = _round_micros(total_cost_micros)
    total_profit = total_rev - total_cost
    totals = {
        "revenue_cents": total_rev, "cost_cents": total_cost, "profit_cents": total_profit,
        "margin_bps": (total_profit * 10000 // total_rev) if total_rev > 0 else 0,
        "estimated_lines": estimated_lines, "has_estimated": estimated_lines > 0,
        "net_qty": sum(g["net_qty"] for g in items),
    }
    return {
        "report": "profit", "group_by": group_by, "date_from": date_from, "date_to": date_to,
        "items": items, "totals": totals,
    }


# ---------------------------------------------------------------------------
# 库存货值
# ---------------------------------------------------------------------------

def _inventory_report(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    _check_keys(args, set(), {"warehouse_id", "query"})
    warehouse_id = _opt_text(args, "warehouse_id", 64)
    query = _opt_text(args, "query", 200)
    if warehouse_id:
        wh = conn.execute("SELECT id FROM wh_warehouses WHERE id = ?", (warehouse_id,)).fetchone()
        if wh is None:
            raise BizError("WAREHOUSE_NOT_FOUND", f"未找到仓库：{warehouse_id}", {"warehouse_id": warehouse_id})
    products = conn.execute("SELECT * FROM products ORDER BY sku").fetchall()
    if warehouse_id:
        stock_map = {p["sku"]: 0 for p in products}
        for r in conn.execute(
            "SELECT sku, COALESCE(SUM(qty_base), 0) AS qty FROM wh_balances WHERE warehouse_id = ? GROUP BY sku",
            (warehouse_id,),
        ).fetchall():
            if r["sku"] in stock_map:
                stock_map[r["sku"]] = int(r["qty"])
    else:
        stock_map = {p["sku"]: int(p["stock"] or 0) for p in products}
    states = {
        r["sku"]: (int(r["avg_cost_micros"] or 0), int(r["value_micros"] or 0))
        for r in conn.execute("SELECT sku, avg_cost_micros, value_micros FROM inv_cost_state").fetchall()
    }
    items = []
    total_stock = 0
    total_value = 0
    for p in products:
        if query:
            q = query.lower()
            keys = p.keys()
            hay = " ".join(str(p[k] or "") for k in ("sku", "name", "brand", "category", "spec", "barcode") if k in keys).lower()
            if q not in hay:
                continue
        qty = stock_map.get(p["sku"], 0)
        avg_micros, value_micros = states.get(p["sku"], (0, 0))
        value = _round_micros(avg_micros * qty) if warehouse_id else _round_micros(value_micros)
        items.append({
            "sku": p["sku"], "name": p["name"], "unit": p["unit"], "stock": qty,
            "low_stock": int(p["low_stock"] or 0),
            "avg_cost_cents": _round_micros(avg_micros), "cost_value_cents": value,
            "purchase_price_cents": p["purchase_price_cents"] if "purchase_price_cents" in p.keys() else None,
            "sale_price_cents": p["sale_price_cents"] if "sale_price_cents" in p.keys() else None,
        })
        total_stock += qty
        total_value += value
    items.sort(key=lambda x: (-x["cost_value_cents"], x["sku"]))
    return {
        "report": "inventory", "warehouse_id": warehouse_id,
        "items": items,
        "totals": {"sku_count": len(items), "total_stock": total_stock, "total_cost_value_cents": total_value},
    }


# ---------------------------------------------------------------------------
# 进销存汇总
# ---------------------------------------------------------------------------

def _stock_summary_report(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    _check_keys(args, set(), {"date_from", "date_to", "warehouse_id", "sku"})
    date_from = _validate_date(args.get("date_from"), "date_from")
    date_to = _validate_date(args.get("date_to"), "date_to")
    _check_range(date_from, date_to)
    warehouse_id = _opt_text(args, "warehouse_id", 64)
    sku_filter = _opt_text(args, "sku", 64)
    if warehouse_id and conn.execute("SELECT 1 FROM wh_warehouses WHERE id = ?", (warehouse_id,)).fetchone() is None:
        raise BizError("WAREHOUSE_NOT_FOUND", f"未找到仓库：{warehouse_id}", {"warehouse_id": warehouse_id})

    products = {p["sku"]: p for p in conn.execute("SELECT sku, name, unit FROM products ORDER BY sku").fetchall()}
    qty_agg: dict[str, dict[str, int]] = {}

    def bucket(sku: str) -> dict[str, int]:
        return qty_agg.setdefault(sku, {"opening": 0, "in": 0, "out": 0})

    sql = "SELECT m.sku, m.delta, m.created_at FROM wh_movements m"
    clauses, bind = [], []
    if warehouse_id:
        clauses.append("m.warehouse_id = ?")
        bind.append(warehouse_id)
    if sku_filter:
        clauses.append("m.sku = ?")
        bind.append(sku_filter)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    for m in conn.execute(sql, bind).fetchall():
        day = _local_date(m["created_at"])
        if date_from and day < date_from:
            bucket(m["sku"])["opening"] += int(m["delta"])
            continue
        if date_to and day > date_to:
            continue
        delta = int(m["delta"])
        b = bucket(m["sku"])
        if delta >= 0:
            b["in"] += delta
        else:
            b["out"] += -delta

    amount_agg: dict[str, dict[str, int]] = {}
    lines = _fetch_lines(conn, ("purchase", "purchase_return", "sale", "sale_return"), date_from, date_to)
    for ln in lines:
        if warehouse_id and ln.get("warehouse_id") != warehouse_id:
            continue
        if sku_filter and ln.get("sku") != sku_filter:
            continue
        a = amount_agg.setdefault(ln["sku"], {"purchase": 0, "purchase_return": 0, "sale": 0, "sale_return": 0})
        a[ln["kind"]] += int(ln["line_total_cents"] or 0)

    items = []
    totals = {"opening_qty": 0, "in_qty": 0, "out_qty": 0, "closing_qty": 0,
              "purchase_net_cents": 0, "sale_net_cents": 0}
    for sku in sorted(set(qty_agg) | set(amount_agg)):
        q = qty_agg.get(sku, {"opening": 0, "in": 0, "out": 0})
        a = amount_agg.get(sku, {"purchase": 0, "purchase_return": 0, "sale": 0, "sale_return": 0})
        closing = q["opening"] + q["in"] - q["out"]
        p = products.get(sku)
        item = {
            "sku": sku, "name": p["name"] if p else sku, "unit": p["unit"] if p else "",
            "opening_qty": q["opening"], "in_qty": q["in"], "out_qty": q["out"], "closing_qty": closing,
            "purchase_net_cents": a["purchase"] - a["purchase_return"],
            "sale_net_cents": a["sale"] - a["sale_return"],
            "purchase_cents": a["purchase"], "purchase_return_cents": a["purchase_return"],
            "sale_cents": a["sale"], "sale_return_cents": a["sale_return"],
        }
        if not any(int(item[k] or 0) != 0 for k in (
            "opening_qty", "in_qty", "out_qty", "closing_qty",
            "purchase_cents", "purchase_return_cents", "sale_cents", "sale_return_cents",
        )):
            continue
        items.append(item)
        totals["opening_qty"] += q["opening"]
        totals["in_qty"] += q["in"]
        totals["out_qty"] += q["out"]
        totals["closing_qty"] += closing
        totals["purchase_net_cents"] += item["purchase_net_cents"]
        totals["sale_net_cents"] += item["sale_net_cents"]
    return {
        "report": "stock", "date_from": date_from, "date_to": date_to, "warehouse_id": warehouse_id,
        "items": items, "totals": totals,
    }


def actions(service: Any) -> dict[str, Any]:
    def _with_conn(fn):
        def run(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
            with service.store.read() as conn:
                return fn(conn, args)
        return _wrap(run)

    return {
        "report_sales_summary": _with_conn(lambda conn, args: _summary_report(conn, args, side="sales")),
        "report_purchase_summary": _with_conn(lambda conn, args: _summary_report(conn, args, side="purchase")),
        "report_profit": _with_conn(lambda conn, args: _profit_report(conn, args)),
        "report_inventory": _with_conn(lambda conn, args: _inventory_report(conn, args)),
        "report_stock_summary": _with_conn(lambda conn, args: _stock_summary_report(conn, args)),
    }

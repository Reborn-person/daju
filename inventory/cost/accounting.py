"""移动加权平均成本（按 SKU 基础单位）。

成本以“分 × COST_SCALE”的整数微分为单位保存，避免浮点误差：
  - 入库：库存价值增加 采购金额×COST_SCALE，数量增加，重新计算均价；
  - 出库：按出库前均价结转成本，数量、价值同时减少；清零时价值归零；
  - 退货按原单成本冲回；盘点盈亏按当前均价调整。
所有函数都在调用方的写事务内执行，不做提交，dry-run 时随事务一起回滚。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .schema import COST_SCALE


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _get_state(conn: sqlite3.Connection, sku: str) -> dict[str, int]:
    row = conn.execute(
        "SELECT qty_base, value_micros, avg_cost_micros FROM inv_cost_state WHERE sku = ?", (sku,)
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT OR IGNORE INTO inv_cost_state (sku, qty_base, value_micros, avg_cost_micros, updated_at) "
            "VALUES (?, 0, 0, 0, ?)",
            (sku, _now()),
        )
        return {"qty_base": 0, "value_micros": 0, "avg_cost_micros": 0}
    return {"qty_base": int(row["qty_base"]), "value_micros": int(row["value_micros"]), "avg_cost_micros": int(row["avg_cost_micros"])}


def _save_state(conn: sqlite3.Connection, sku: str, qty: int, value: int) -> dict[str, int]:
    qty = max(0, int(qty))
    value = max(0, int(value))
    avg = value // qty if qty > 0 else 0
    conn.execute(
        "INSERT INTO inv_cost_state (sku, qty_base, value_micros, avg_cost_micros, updated_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(sku) DO UPDATE SET qty_base=excluded.qty_base, value_micros=excluded.value_micros, "
        "avg_cost_micros=excluded.avg_cost_micros, updated_at=excluded.updated_at",
        (sku, qty, value, avg, _now()),
    )
    return {"qty_base": qty, "value_micros": value, "avg_cost_micros": avg}


def current_state(conn: sqlite3.Connection, sku: str) -> dict[str, int]:
    return _get_state(conn, sku)


def on_purchase(conn: sqlite3.Connection, sku: str, base_qty: int, line_total_cents: int) -> dict[str, int]:
    """采购入库：增加数量与采购金额价值。返回计入该行的成本（微分为单位）。"""
    st = _get_state(conn, sku)
    added_value = int(line_total_cents) * COST_SCALE
    unit_cost = added_value // base_qty if base_qty > 0 else 0
    _save_state(conn, sku, st["qty_base"] + base_qty, st["value_micros"] + added_value)
    return {"cost_unit_micros": unit_cost, "cost_total_micros": added_value}


def on_inbound_at(conn: sqlite3.Connection, sku: str, base_qty: int, unit_cost_micros: int) -> dict[str, int]:
    """按指定单位成本入库（例如销售退货按原销售成本冲回）。"""
    st = _get_state(conn, sku)
    unit = max(0, int(unit_cost_micros))
    added_value = unit * base_qty
    _save_state(conn, sku, st["qty_base"] + base_qty, st["value_micros"] + added_value)
    return {"cost_unit_micros": unit, "cost_total_micros": added_value}


def on_outbound(conn: sqlite3.Connection, sku: str, base_qty: int) -> dict[str, int]:
    """按当前移动加权均价出库，返回结转成本。"""
    st = _get_state(conn, sku)
    qty_before, value = st["qty_base"], st["value_micros"]
    if qty_before <= 0 or value <= 0:
        unit = st["avg_cost_micros"] if qty_before <= 0 else value // qty_before
        cost = unit * base_qty
        _save_state(conn, sku, qty_before - base_qty, value)
        return {"cost_unit_micros": unit, "cost_total_micros": cost}
    qty_after = qty_before - base_qty
    if qty_after <= 0:
        cost = value  # 最后一批出库把剩余价值全部结转，避免尾差挂账
        unit = cost // base_qty if base_qty > 0 else 0
        _save_state(conn, sku, 0, 0)
        return {"cost_unit_micros": unit, "cost_total_micros": cost}
    cost = (value * base_qty + qty_before // 2) // qty_before
    if cost > value:
        cost = value
    unit = cost // base_qty if base_qty > 0 else 0
    _save_state(conn, sku, qty_after, value - cost)
    return {"cost_unit_micros": unit, "cost_total_micros": cost}


def on_outbound_at(conn: sqlite3.Connection, sku: str, base_qty: int, unit_cost_micros: int) -> dict[str, int]:
    """按指定单位成本出库（例如采购退货按原采购成本冲减），价值不足时按账面剩余价值结转。"""
    st = _get_state(conn, sku)
    qty_before, value = st["qty_base"], st["value_micros"]
    unit = max(0, int(unit_cost_micros))
    cost = min(value, unit * base_qty)
    qty_after = max(0, qty_before - base_qty)
    _save_state(conn, sku, qty_after, value - cost)
    return {"cost_unit_micros": unit, "cost_total_micros": cost}


def on_stocktake(conn: sqlite3.Connection, sku: str, delta: int) -> dict[str, int]:
    """盘点调整：盘盈按当前均价增加价值，盘亏按当前均价减少价值。cost_total_micros 带方向。"""
    if delta >= 0:
        st = _get_state(conn, sku)
        unit = st["avg_cost_micros"] if st["qty_base"] > 0 else (st["value_micros"] // st["qty_base"] if st["qty_base"] else 0)
        added = unit * delta
        _save_state(conn, sku, st["qty_base"] + delta, st["value_micros"] + added)
        return {"cost_unit_micros": unit, "cost_total_micros": added}
    res = on_outbound(conn, sku, -delta)
    return {"cost_unit_micros": res["cost_unit_micros"], "cost_total_micros": -res["cost_total_micros"]}


def cost_cents(micros: int | None) -> int | None:
    """微分为单位的成本四舍五入到分。"""
    if micros is None:
        return None
    return (int(micros) + COST_SCALE // 2) // COST_SCALE

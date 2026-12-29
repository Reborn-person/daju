"""成本核算模块的 DDL 与安装（在同一迁移事务内执行，不提交、不执行 scripts）。"""

from __future__ import annotations

import sqlite3

COST_SCALE = 10_000  # 1 分 = 10,000 微分为成本计算单位

DDL = (
    """
    CREATE TABLE IF NOT EXISTS inv_cost_state (
        sku TEXT PRIMARY KEY REFERENCES products(sku),
        qty_base INTEGER NOT NULL DEFAULT 0 CHECK (qty_base >= 0),
        value_micros INTEGER NOT NULL DEFAULT 0 CHECK (value_micros >= 0),
        avg_cost_micros INTEGER NOT NULL DEFAULT 0 CHECK (avg_cost_micros >= 0),
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_inv_cost_state_sku ON inv_cost_state(sku)",
)


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl_type: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}")


def _initial_unit_cost_micros(conn: sqlite3.Connection, product: sqlite3.Row) -> int:
    """升级前已有库存的初始成本：优先参考进价，其次最近一次采购行的基础单位成本。"""
    price = product["purchase_price_cents"] if "purchase_price_cents" in product.keys() else None
    if price is not None and int(price) > 0:
        return int(price) * COST_SCALE
    row = conn.execute(
        "SELECT l.unit_price_cents, l.unit_factor FROM wh_lines l JOIN wh_documents d ON d.id = l.document_id "
        "WHERE l.sku = ? AND d.kind = 'purchase' ORDER BY d.created_at DESC, l.line_no DESC LIMIT 1",
        (product["sku"],),
    ).fetchone()
    if row is not None and row["unit_price_cents"] and row["unit_factor"]:
        return (int(row["unit_price_cents"]) * COST_SCALE) // int(row["unit_factor"])
    return 0


def install(conn: sqlite3.Connection) -> None:
    for stmt in DDL:
        conn.execute(stmt)
    _ensure_column(conn, "wh_lines", "cost_unit_micros", "INTEGER")
    _ensure_column(conn, "wh_lines", "cost_total_micros", "INTEGER")
    # 只补建缺失的成本状态，不覆盖已运行期间的成本记录。
    for product in conn.execute("SELECT sku, stock, purchase_price_cents FROM products").fetchall():
        if conn.execute("SELECT 1 FROM inv_cost_state WHERE sku = ?", (product["sku"],)).fetchone():
            continue
        qty = int(product["stock"] or 0)
        unit = _initial_unit_cost_micros(conn, product)
        conn.execute(
            "INSERT INTO inv_cost_state (sku, qty_base, value_micros, avg_cost_micros, updated_at) "
            "VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))",
            (product["sku"], qty, qty * unit, unit if qty > 0 else unit),
        )

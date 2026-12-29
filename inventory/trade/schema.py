"""DDL for trade domain tables (trade_ prefix only).

install(conn) executes statements one by one on the caller's connection.
It never commits, never uses executescript and never modifies PRAGMA user_version.
"""

from __future__ import annotations

import sqlite3

DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS trade_partners (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('customer', 'supplier')),
        code TEXT NOT NULL,
        name TEXT NOT NULL,
        contact TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        address TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        price_group TEXT,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (kind, code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_trade_partners_kind_active ON trade_partners(kind, active)",
    "CREATE INDEX IF NOT EXISTS idx_trade_partners_name ON trade_partners(name)",
    """
    CREATE TABLE IF NOT EXISTS trade_units (
        sku TEXT NOT NULL,
        unit TEXT NOT NULL,
        unit_factor INTEGER NOT NULL CHECK (unit_factor >= 1),
        barcode TEXT,
        purchase_default INTEGER NOT NULL DEFAULT 0 CHECK (purchase_default IN (0, 1)),
        sale_default INTEGER NOT NULL DEFAULT 0 CHECK (sale_default IN (0, 1)),
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        is_base INTEGER NOT NULL DEFAULT 0 CHECK (is_base IN (0, 1)),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (sku, unit)
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_trade_units_barcode ON trade_units(barcode) WHERE barcode IS NOT NULL AND barcode != ''",
    "CREATE INDEX IF NOT EXISTS idx_trade_units_sku ON trade_units(sku)",
    """
    CREATE TABLE IF NOT EXISTS trade_price_lists (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('standard', 'customer', 'special', 'discount')),
        code TEXT NOT NULL,
        name TEXT NOT NULL,
        partner_id TEXT,
        price_group TEXT,
        valid_from TEXT NOT NULL,
        valid_to TEXT,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        status TEXT NOT NULL DEFAULT 'published',
        reason TEXT,
        approver TEXT,
        approved_at TEXT,
        review_note TEXT,
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (kind, code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_trade_price_lists_kind ON trade_price_lists(kind, active)",
    "CREATE INDEX IF NOT EXISTS idx_trade_price_lists_partner ON trade_price_lists(partner_id)",
    """
    CREATE TABLE IF NOT EXISTS trade_price_rules (
        id TEXT PRIMARY KEY,
        list_id TEXT NOT NULL,
        sku TEXT NOT NULL,
        unit TEXT NOT NULL,
        min_base_quantity INTEGER NOT NULL DEFAULT 1 CHECK (min_base_quantity >= 1),
        unit_price_cents INTEGER,
        discount_bps INTEGER,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_trade_price_rules_list ON trade_price_rules(list_id)",
    "CREATE INDEX IF NOT EXISTS idx_trade_price_rules_sku ON trade_price_rules(sku, unit)",
    """
    CREATE TABLE IF NOT EXISTS trade_price_list_history (
        list_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        snapshot_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (list_id, revision)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS trade_approvals (
        id TEXT PRIMARY KEY,
        list_id TEXT NOT NULL,
        action TEXT NOT NULL,
        from_status TEXT NOT NULL,
        to_status TEXT NOT NULL,
        approver TEXT,
        note TEXT,
        source TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_trade_approvals_list ON trade_approvals(list_id)",
)


def install(conn: sqlite3.Connection) -> None:
    for stmt in DDL_STATEMENTS:
        conn.execute(stmt)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(trade_partners)").fetchall()}
    if "credit_limit_cents" not in cols:
        conn.execute("ALTER TABLE trade_partners ADD COLUMN credit_limit_cents INTEGER NOT NULL DEFAULT 0")
    if "payment_term_days" not in cols:
        conn.execute("ALTER TABLE trade_partners ADD COLUMN payment_term_days INTEGER NOT NULL DEFAULT 0")

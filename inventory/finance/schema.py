"""收付款与往来核销表结构（fin_ 前缀）。"""

from __future__ import annotations

import sqlite3

DDL = (
    """
    CREATE TABLE IF NOT EXISTS fin_payments (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('receipt', 'payment')),
        partner_id TEXT NOT NULL,
        partner_name TEXT NOT NULL,
        partner_snapshot TEXT,
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        method TEXT NOT NULL DEFAULT 'cash',
        paid_at TEXT NOT NULL,
        note TEXT,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'void')),
        void_reason TEXT,
        voided_at TEXT,
        request_id TEXT NOT NULL,
        source TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_fin_payments_partner ON fin_payments(partner_id, paid_at)",
    "CREATE INDEX IF NOT EXISTS idx_fin_payments_paid_at ON fin_payments(paid_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS fin_payment_allocations (
        payment_id TEXT NOT NULL REFERENCES fin_payments(id),
        document_id TEXT NOT NULL,
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        PRIMARY KEY (payment_id, document_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_fin_alloc_doc ON fin_payment_allocations(document_id)",
)


def install(conn: sqlite3.Connection) -> None:
    for stmt in DDL:
        conn.execute(stmt)

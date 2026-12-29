"""审计日志表结构（audit_logs）。"""

from __future__ import annotations

import sqlite3

DDL = (
    """
    CREATE TABLE IF NOT EXISTS audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        actor_id TEXT,
        actor_name TEXT NOT NULL DEFAULT '系统',
        actor_role TEXT,
        category TEXT NOT NULL DEFAULT 'other',
        action TEXT NOT NULL,
        entity_type TEXT,
        entity_id TEXT,
        summary TEXT NOT NULL,
        detail_json TEXT,
        source TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs(created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audit_logs_category ON audit_logs(category, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audit_logs_actor ON audit_logs(actor_id, created_at DESC)",
)


def install(conn: sqlite3.Connection) -> None:
    for stmt in DDL:
        conn.execute(stmt)

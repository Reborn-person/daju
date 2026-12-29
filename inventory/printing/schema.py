"""DDL for the printing domain (print_ tables only).

Executed statement by statement on the caller's connection inside its migration
transaction. Never commits, never calls executescript, never touches user_version.
"""

from __future__ import annotations

import sqlite3

DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS print_templates (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        kind TEXT NOT NULL,
        paper_type TEXT NOT NULL DEFAULT 'A4',
        copy_label TEXT NOT NULL DEFAULT '',
        is_builtin INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0, 1)),
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        latest_version_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_print_templates_kind ON print_templates(kind, archived)",
    """
    CREATE TABLE IF NOT EXISTS print_template_versions (
        id TEXT PRIMARY KEY,
        template_id TEXT NOT NULL REFERENCES print_templates(id),
        revision INTEGER NOT NULL CHECK (revision >= 1),
        schema_version INTEGER NOT NULL DEFAULT 1,
        definition_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        UNIQUE (template_id, revision)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_print_template_versions_tid ON print_template_versions(template_id, revision DESC)",
    """
    CREATE TABLE IF NOT EXISTS print_defaults (
        scope_key TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        paper_type TEXT NOT NULL,
        copy_label TEXT NOT NULL DEFAULT '',
        partner_id TEXT NOT NULL DEFAULT '',
        template_id TEXT NOT NULL REFERENCES print_templates(id),
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_print_defaults_scope ON print_defaults(kind, paper_type, copy_label, partner_id)",
    """
    CREATE TABLE IF NOT EXISTS print_profiles (
        id TEXT PRIMARY KEY,
        device_alias TEXT NOT NULL,
        paper_type TEXT NOT NULL,
        width_mm REAL NOT NULL,
        height_mm REAL NOT NULL,
        orientation TEXT NOT NULL DEFAULT 'portrait',
        offset_x_mm REAL NOT NULL DEFAULT 0,
        offset_y_mm REAL NOT NULL DEFAULT 0,
        background_json TEXT,
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        updated_at TEXT NOT NULL,
        UNIQUE (device_alias, paper_type, orientation, width_mm, height_mm)
    )
    """,
)


def install(conn: sqlite3.Connection) -> None:
    for stmt in DDL_STATEMENTS:
        conn.execute(stmt)

"""SQLite storage layer for the inventory core.

Each operation opens a fresh connection (safe across threads and processes),
enforces a busy timeout and foreign keys, and uses BEGIN IMMEDIATE for writes.
Schema initialization and warehouse migration happen atomically inside BEGIN IMMEDIATE
without executescript, so concurrent openers cannot half-migrate a database.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

BUSY_TIMEOUT_MS = 10_000
TARGET_USER_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    unit TEXT NOT NULL,
    stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    low_stock INTEGER NOT NULL DEFAULT 0 CHECK (low_stock >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_products_name ON products(name);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('purchase', 'sale')),
    sku TEXT NOT NULL REFERENCES products(sku),
    name TEXT NOT NULL,
    unit TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents > 0),
    total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
    partner TEXT,
    note TEXT,
    stock_before INTEGER NOT NULL,
    stock_after INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    request_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_sku ON documents(sku);
CREATE INDEX IF NOT EXISTS idx_documents_created ON documents(created_at DESC);

CREATE TABLE IF NOT EXISTS movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL REFERENCES documents(id),
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    unit TEXT NOT NULL,
    kind TEXT NOT NULL,
    delta INTEGER NOT NULL,
    stock_before INTEGER NOT NULL,
    stock_after INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    request_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_movements_sku ON movements(sku);

CREATE TABLE IF NOT EXISTS idempotency (
    source TEXT NOT NULL,
    request_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source, request_id)
);
"""


def utc_now_iso() -> str:
    """Current time as timezone-aware ISO-8601 string (UTC)."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _run_script_statements(conn: sqlite3.Connection, script: str) -> None:
    """Execute DDL statements one by one without implicit commits."""
    buf = ""
    for raw_line in script.splitlines():
        line = raw_line.strip()
        if line.startswith("--"):
            continue
        buf += raw_line + "\n"
        if line.endswith(";"):
            stmt = buf.strip().rstrip(";").strip()
            if stmt:
                conn.execute(stmt)
            buf = ""
    tail = buf.strip().rstrip(";").strip()
    if tail:
        conn.execute(tail)


class Store:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=BUSY_TIMEOUT_MS / 1000.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = %d" % BUSY_TIMEOUT_MS)
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _init_db(self) -> None:
        from inventory.warehouse.schema import migrate as warehouse_migrate

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            # Re-check version inside BEGIN IMMEDIATE (concurrent initializer may have finished).
            version_row = conn.execute("PRAGMA user_version").fetchone()
            version = int(version_row[0])
            if version > TARGET_USER_VERSION:
                raise RuntimeError("账本版本高于本程序支持的版本，已停止升级。")
            _run_script_statements(conn, SCHEMA)
            warehouse_migrate(conn)
            if version < TARGET_USER_VERSION:
                conn.execute(f"PRAGMA user_version = {TARGET_USER_VERSION}")
            conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN")  # A map and its balances belong to the same snapshot.
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """Open a write transaction. Caller handles rollback/commit via commit/rollback below."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield conn
            conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def rollback_connection(self, conn: sqlite3.Connection) -> None:
        try:
            conn.rollback()
        finally:
            conn.close()

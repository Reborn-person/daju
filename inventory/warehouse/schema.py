"""WH schema DDL and transactional, re-entrant legacy database migration.

All functions here execute on a caller-provided connection already inside an open
transaction. They never commit, never run executescript and never touch PRAGMA
user_version directly (Store._init_db manages user_version).
"""

from __future__ import annotations

import importlib
import json
import sqlite3
from datetime import datetime, timezone

DEFAULT_WAREHOUSE_ID = "WH-DEFAULT"
DEFAULT_LOCATION_ID = "DEFAULT"
DEFAULT_WAREHOUSE_NAME = "默认仓库"
DEFAULT_LOCATION_NAME = "默认暂存位"
WAREHOUSE_MIGRATION_KEY = "warehouse_core_v1"

DOC_KINDS = ("purchase", "sale", "transfer", "stocktake", "sale_return", "purchase_return")
OBJECT_TYPES = ("zone", "shelf", "bin", "staging", "aisle", "gate", "obstacle")

BASE_DDL = (
    """
    CREATE TABLE IF NOT EXISTS wh_warehouses (
        id TEXT PRIMARY KEY,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        address TEXT NOT NULL DEFAULT '',
        width INTEGER NOT NULL DEFAULT 20000 CHECK (width > 0),
        depth INTEGER NOT NULL DEFAULT 12000 CHECK (depth > 0),
        height INTEGER NOT NULL DEFAULT 6000 CHECK (height > 0),
        grid_size INTEGER NOT NULL DEFAULT 100 CHECK (grid_size > 0),
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        fine_management INTEGER NOT NULL DEFAULT 0 CHECK (fine_management IN (0, 1)),
        default_location_id TEXT,
        layout_revision INTEGER NOT NULL DEFAULT 1 CHECK (layout_revision >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wh_locations (
        id TEXT PRIMARY KEY,
        warehouse_id TEXT NOT NULL REFERENCES wh_warehouses(id),
        parent_id TEXT,
        object_type TEXT NOT NULL CHECK (object_type IN ('zone', 'shelf', 'bin', 'staging', 'aisle', 'gate', 'obstacle')),
        code TEXT NOT NULL,
        name TEXT NOT NULL,
        x INTEGER NOT NULL DEFAULT 0,
        y INTEGER NOT NULL DEFAULT 0,
        z INTEGER NOT NULL DEFAULT 0,
        width INTEGER NOT NULL DEFAULT 1000 CHECK (width >= 0),
        depth INTEGER NOT NULL DEFAULT 1000 CHECK (depth >= 0),
        height INTEGER NOT NULL DEFAULT 1000 CHECK (height >= 0),
        rotation_x INTEGER NOT NULL DEFAULT 0 CHECK (rotation_x = 0),
        rotation_y INTEGER NOT NULL DEFAULT 0 CHECK (rotation_y = 0),
        rotation_z INTEGER NOT NULL DEFAULT 0,
        level INTEGER NOT NULL DEFAULT 1,
        sort_order INTEGER NOT NULL DEFAULT 0,
        color TEXT,
        capacity INTEGER CHECK (capacity IS NULL OR capacity >= 0),
        capacity_unit TEXT,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        model_key TEXT,
        UNIQUE (warehouse_id, code),
        UNIQUE (id, warehouse_id),
        FOREIGN KEY (parent_id, warehouse_id) REFERENCES wh_locations(id, warehouse_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_wh_locations_wh ON wh_locations(warehouse_id, active)",
    """
    CREATE TABLE IF NOT EXISTS wh_balances (
        warehouse_id TEXT NOT NULL,
        location_id TEXT NOT NULL,
        sku TEXT NOT NULL REFERENCES products(sku),
        qty_base INTEGER NOT NULL DEFAULT 0 CHECK (qty_base >= 0),
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        updated_at TEXT NOT NULL,
        PRIMARY KEY (warehouse_id, location_id, sku),
        FOREIGN KEY (location_id, warehouse_id) REFERENCES wh_locations(id, warehouse_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_wh_balances_sku ON wh_balances(sku)",
    """
    CREATE TABLE IF NOT EXISTS wh_documents (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('purchase', 'sale', 'transfer', 'stocktake', 'sale_return', 'purchase_return')),
        created_at TEXT NOT NULL,
        source TEXT NOT NULL,
        request_id TEXT NOT NULL,
        partner_id TEXT,
        partner TEXT,
        partner_snapshot TEXT,
        warehouse_id TEXT NOT NULL,
        warehouse_name TEXT NOT NULL,
        note TEXT,
        total_cents INTEGER NOT NULL DEFAULT 0 CHECK (total_cents >= 0),
        ref_document_id TEXT,
        legacy INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_wh_documents_created ON wh_documents(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_wh_documents_kind ON wh_documents(kind)",
    "CREATE INDEX IF NOT EXISTS idx_wh_documents_ref ON wh_documents(ref_document_id)",
    """
    CREATE TABLE IF NOT EXISTS wh_lines (
        document_id TEXT NOT NULL REFERENCES wh_documents(id),
        line_no INTEGER NOT NULL,
        sku TEXT NOT NULL,
        name TEXT NOT NULL,
        unit TEXT NOT NULL,
        quantity INTEGER NOT NULL,
        unit_factor INTEGER NOT NULL DEFAULT 1 CHECK (unit_factor >= 1),
        base_unit TEXT NOT NULL,
        base_quantity INTEGER NOT NULL,
        unit_price_cents INTEGER NOT NULL DEFAULT 0,
        total_cents INTEGER NOT NULL DEFAULT 0,
        price_source TEXT NOT NULL DEFAULT 'manual',
        price_rule_id TEXT,
        price_snapshot TEXT,
        warehouse_id TEXT NOT NULL,
        warehouse_name TEXT,
        location_id TEXT NOT NULL,
        location_code TEXT NOT NULL,
        location_name TEXT,
        stock_before INTEGER NOT NULL DEFAULT 0,
        stock_after INTEGER NOT NULL DEFAULT 0,
        location_before INTEGER NOT NULL DEFAULT 0,
        location_after INTEGER NOT NULL DEFAULT 0,
        from_warehouse_id TEXT,
        from_warehouse_name TEXT,
        from_location_id TEXT,
        from_location_code TEXT,
        to_warehouse_id TEXT,
        to_warehouse_name TEXT,
        to_location_id TEXT,
        to_location_code TEXT,
        book_quantity INTEGER,
        counted_quantity INTEGER,
        delta INTEGER,
        reason TEXT,
        ref_document_id TEXT,
        ref_line_no INTEGER,
        PRIMARY KEY (document_id, line_no)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_wh_lines_sku ON wh_lines(sku)",
    "CREATE INDEX IF NOT EXISTS idx_wh_lines_loc ON wh_lines(warehouse_id, location_id)",
    """
    CREATE TABLE IF NOT EXISTS wh_movements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        document_id TEXT NOT NULL REFERENCES wh_documents(id) DEFERRABLE INITIALLY DEFERRED,
        line_no INTEGER NOT NULL DEFAULT 1,
        warehouse_id TEXT NOT NULL,
        location_id TEXT NOT NULL,
        sku TEXT NOT NULL,
        name TEXT NOT NULL,
        unit TEXT NOT NULL,
        base_unit TEXT NOT NULL,
        kind TEXT NOT NULL,
        delta INTEGER NOT NULL,
        location_before INTEGER NOT NULL,
        location_after INTEGER NOT NULL,
        stock_before INTEGER NOT NULL,
        stock_after INTEGER NOT NULL,
        source TEXT NOT NULL,
        request_id TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_wh_movements_sku ON wh_movements(sku, id)",
    "CREATE INDEX IF NOT EXISTS idx_wh_movements_loc ON wh_movements(warehouse_id, location_id, id)",
    """
    CREATE TABLE IF NOT EXISTS wh_schema_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wh_module_versions (
        module TEXT PRIMARY KEY,
        version TEXT NOT NULL,
        installed_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS product_sku_aliases (
        old_sku TEXT PRIMARY KEY,
        new_sku TEXT NOT NULL,
        name TEXT,
        unit TEXT,
        unit_factor INTEGER NOT NULL DEFAULT 1,
        barcode TEXT,
        merged_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_product_sku_aliases_new ON product_sku_aliases(new_sku)",
)

INTEGRATION_MODULES = (
    "inventory.brands.integration",
    "inventory.trade.integration",
    "inventory.printing.integration",
    "inventory.cost.integration",
    "inventory.finance.integration",
    "inventory.reports.integration",
    "inventory.oplog.integration",
    "inventory.notify.integration",
)


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl_type: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}")


def _ensure_catalog_columns(conn: sqlite3.Connection) -> None:
    for name, ddl in (
        ("brand", "TEXT"), ("category", "TEXT"), ("subcategory", "TEXT"),
        ("spec", "TEXT"), ("barcode", "TEXT"),
        ("purchase_price_cents", "INTEGER"), ("sale_price_cents", "INTEGER"),
        ("sale_price2_cents", "INTEGER"),
        ("classification_source", "TEXT"), ("source_file", "TEXT"), ("imported_at", "TEXT"),
        ("catalog_warnings", "TEXT NOT NULL DEFAULT '{}'"),
        ("image_file", "TEXT"), ("image_updated_at", "TEXT"),
    ):
        _ensure_column(conn, "products", name, ddl)
    _ensure_column(conn, "wh_locations", "category", "TEXT")
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_products_brand ON products(brand)",
        "CREATE INDEX IF NOT EXISTS idx_products_category ON products(category)",
        "CREATE INDEX IF NOT EXISTS idx_products_barcode ON products(barcode)",
    ):
        conn.execute(stmt)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def create_default_location(conn: sqlite3.Connection, wh_row: sqlite3.Row, *, loc_id: str | None = None) -> str:
    if loc_id is None:
        if wh_row["id"] == DEFAULT_WAREHOUSE_ID:
            loc_id = DEFAULT_LOCATION_ID
        else:
            candidate = wh_row["id"][:48] + "-DEFAULT"
            loc_id = candidate
            n = 1
            while conn.execute("SELECT 1 FROM wh_locations WHERE id = ?", (loc_id,)).fetchone() is not None:
                n += 1
                loc_id = f"{candidate}-{n}"
    now = _now()
    # Place the staging bay near the entrance, leaving the centre free for racks.
    width = min(1000, wh_row["width"] // 2 * 2)
    depth = min(1000, wh_row["depth"] // 2 * 2)
    if not width or not depth:
        raise ValueError("仓库长宽不足以放置默认暂存位")
    height = min(1000, wh_row["height"])
    cx, cy = width // 2, depth // 2
    conn.execute(
        "INSERT INTO wh_locations (id, warehouse_id, parent_id, object_type, code, name, x, y, z, width, depth, height, "
        "rotation_x, rotation_y, rotation_z, level, sort_order, color, capacity, capacity_unit, active, model_key) "
        "VALUES (?, ?, NULL, 'staging', 'DEFAULT', ?, ?, ?, 0, ?, ?, ?, 0, 0, 0, 1, 0, NULL, NULL, NULL, 1, 'staging-default')",
        (loc_id, wh_row["id"], DEFAULT_LOCATION_NAME, cx, cy, width, depth, height),
    )
    conn.execute(
        "UPDATE wh_warehouses SET default_location_id = ? WHERE id = ?",
        (loc_id, wh_row["id"]),
    )
    return loc_id


def ensure_default_warehouse(conn: sqlite3.Connection) -> tuple[str, str]:
    row = conn.execute("SELECT * FROM wh_warehouses WHERE id = ?", (DEFAULT_WAREHOUSE_ID,)).fetchone()
    if row is None:
        now = _now()
        conn.execute(
            "INSERT INTO wh_warehouses (id, code, name, address, width, depth, height, grid_size, active, "
            "fine_management, default_location_id, layout_revision, created_at, updated_at) "
            "VALUES (?, ?, ?, '', 20000, 12000, 6000, 100, 1, 0, NULL, 1, ?, ?)",
            (DEFAULT_WAREHOUSE_ID, DEFAULT_WAREHOUSE_ID, DEFAULT_WAREHOUSE_NAME, now, now),
        )
        row = conn.execute("SELECT * FROM wh_warehouses WHERE id = ?", (DEFAULT_WAREHOUSE_ID,)).fetchone()
    loc_id = row["default_location_id"]
    if loc_id is None or conn.execute("SELECT 1 FROM wh_locations WHERE id = ?", (loc_id,)).fetchone() is None:
        existing = conn.execute(
            "SELECT id FROM wh_locations WHERE warehouse_id = ? AND code = 'DEFAULT'",
            (DEFAULT_WAREHOUSE_ID,),
        ).fetchone()
        if existing is not None:
            loc_id = existing["id"]
            conn.execute(
                "UPDATE wh_warehouses SET default_location_id = ? WHERE id = ?",
                (loc_id, DEFAULT_WAREHOUSE_ID),
            )
        else:
            loc_id = create_default_location(conn, row)
    return DEFAULT_WAREHOUSE_ID, loc_id


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def _backfill_legacy(conn: sqlite3.Connection) -> None:
    wh_id, loc_id = ensure_default_warehouse(conn)
    wh_row = conn.execute("SELECT * FROM wh_warehouses WHERE id = ?", (wh_id,)).fetchone()
    now = _now()

    # 1. Migrate product stock snapshots exactly once into default staging balance.
    products = conn.execute("SELECT sku, stock FROM products ORDER BY sku").fetchall()
    for p in products:
        conn.execute(
            "INSERT INTO wh_balances (warehouse_id, location_id, sku, qty_base, revision, updated_at) "
            "VALUES (?, ?, ?, ?, 1, ?) "
            "ON CONFLICT(warehouse_id, location_id, sku) DO NOTHING",
            (wh_id, loc_id, p["sku"], p["stock"], now),
        )

    # 2. Convert legacy documents into 1-header / 1-line unified documents (no stock replay).
    legacy_docs = conn.execute("SELECT *, rowid AS _rid FROM documents ORDER BY created_at ASC, rowid ASC").fetchall()
    for d in legacy_docs:
        conn.execute(
            "INSERT INTO wh_documents (id, kind, created_at, source, request_id, partner_id, partner, partner_snapshot, "
            "warehouse_id, warehouse_name, note, total_cents, ref_document_id, legacy) "
            "VALUES (?, ?, ?, ?, ?, NULL, ?, NULL, ?, ?, ?, ?, NULL, 1) "
            "ON CONFLICT(id) DO NOTHING",
            (d["id"], d["kind"], d["created_at"], d["source"], d["request_id"], d["partner"],
             wh_id, wh_row["name"], d["note"], d["total_cents"]),
        )
        conn.execute(
            "INSERT INTO wh_lines (document_id, line_no, sku, name, unit, quantity, unit_factor, base_unit, base_quantity, "
            "unit_price_cents, total_cents, price_source, price_rule_id, price_snapshot, warehouse_id, warehouse_name, "
            "location_id, location_code, location_name, stock_before, stock_after, location_before, location_after) "
            "VALUES (?, 1, ?, ?, ?, ?, 1, ?, ?, ?, ?, 'manual', NULL, NULL, ?, ?, ?, 'DEFAULT', ?, ?, ?, ?, ?) "
            "ON CONFLICT(document_id, line_no) DO NOTHING",
            (d["id"], d["sku"], d["name"], d["unit"], d["quantity"], d["unit"], d["quantity"],
             d["unit_price_cents"], d["total_cents"], wh_id, wh_row["name"], loc_id, DEFAULT_LOCATION_NAME,
             d["stock_before"], d["stock_after"], d["stock_before"], d["stock_after"]),
        )

    # 3. Preserve every legacy movement once, with reconstructed location before/after.
    migrated_movs = 0
    for m in conn.execute("SELECT * FROM movements ORDER BY id ASC").fetchall():
        before, after = m["stock_before"], m["stock_after"]
        if before + m["delta"] != after:
            raise RuntimeError(f"历史库存流水不平：{m['document_id']}")
        line_row = conn.execute(
            "SELECT line_no FROM wh_lines WHERE document_id = ? LIMIT 1", (m["document_id"],)
        ).fetchone()
        line_no = int(line_row["line_no"]) if line_row is not None else 1
        conn.execute(
            "INSERT INTO wh_movements (document_id, line_no, warehouse_id, location_id, sku, name, unit, base_unit, kind, "
            "delta, location_before, location_after, stock_before, stock_after, source, request_id, created_at) "
            "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? "
            "WHERE NOT EXISTS (SELECT 1 FROM wh_movements WHERE document_id = ? AND line_no = ? AND created_at = ? "
            "AND location_before = ? AND delta = ?)",
            (m["document_id"], line_no, wh_id, loc_id, m["sku"], m["name"], m["unit"], m["unit"], m["kind"],
             m["delta"], before, after, m["stock_before"], m["stock_after"], m["source"], m["request_id"],
             m["created_at"], m["document_id"], line_no, m["created_at"], before, m["delta"]),
        )
        migrated_movs += 1

    # 4. Verify row counts, totals, per-SKU balance equality, foreign keys.
    doc_cnt_old = conn.execute("SELECT COUNT(*) AS c FROM documents").fetchone()["c"]
    doc_cnt_new = conn.execute("SELECT COUNT(*) AS c FROM wh_documents WHERE legacy = 1").fetchone()["c"]
    if doc_cnt_old != doc_cnt_new:
        raise RuntimeError(f"仓库迁移校验失败：单据行数不一致 old={doc_cnt_old} new={doc_cnt_new}")

    legacy_mov_cnt = conn.execute("SELECT COUNT(*) AS c FROM movements").fetchone()["c"]
    # Count movements belonging to migrated legacy docs that match legacy rows.
    new_legacy_movs = conn.execute(
        "SELECT COUNT(*) AS c FROM wh_movements m JOIN wh_documents d ON d.id = m.document_id WHERE d.legacy = 1"
    ).fetchone()["c"]
    if legacy_mov_cnt != new_legacy_movs:
        raise RuntimeError(
            f"仓库迁移校验失败：流水行数不一致 old={legacy_mov_cnt} new={new_legacy_movs} (inserted={migrated_movs})"
        )

    sum_old = conn.execute("SELECT COALESCE(SUM(total_cents), 0) AS s FROM documents").fetchone()["s"]
    sum_new = conn.execute("SELECT COALESCE(SUM(total_cents), 0) AS s FROM wh_documents WHERE legacy = 1").fetchone()["s"]
    if sum_old != sum_new:
        raise RuntimeError(f"仓库迁移校验失败：单据金额不一致 old={sum_old} new={sum_new}")

    mismatches = []
    for r in conn.execute(
        "SELECT p.sku, p.stock AS global_stock, "
        "(SELECT COALESCE(SUM(qty_base), 0) FROM wh_balances b WHERE b.sku = p.sku) AS bal_sum "
        "FROM products p"
    ).fetchall():
        if r["global_stock"] != r["bal_sum"]:
            mismatches.append({"sku": r["sku"], "stock": r["global_stock"], "balances": r["bal_sum"]})
    if mismatches:
        raise RuntimeError(f"仓库迁移校验失败：SKU 库存与库位余额不一致：{json.dumps(mismatches, ensure_ascii=False)}")

    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise RuntimeError(f"仓库迁移校验失败：外键错误 {len(fk_errors)} 条：{[tuple(r) for r in fk_errors[:3]]}")
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise RuntimeError("仓库迁移校验失败：数据库完整性检查未通过")


def _install_modules(conn: sqlite3.Connection) -> None:
    for mod_name in INTEGRATION_MODULES:
        already = conn.execute(
            "SELECT version FROM wh_module_versions WHERE module = ?", (mod_name,)
        ).fetchone()
        try:
            mod = importlib.import_module(mod_name)
        except ModuleNotFoundError as exc:
            pkg_name = mod_name.rpartition(".")[0]
            if exc.name in (mod_name, pkg_name):
                continue  # Module genuinely absent.
            raise RuntimeError(f"模块 {mod_name} 内部导入依赖失败：{exc}") from exc
        except Exception as exc:
            raise RuntimeError(f"模块 {mod_name} 导入失败：{exc}") from exc

        version = str(getattr(mod, "VERSION", "1"))
        if already is not None and already["version"] == version:
            continue
        try:
            install = getattr(mod, "install", None)
            if not callable(install):
                raise RuntimeError(f"模块 {mod_name} 缺少可调用的 install(conn)")
            install(conn)
        except Exception as exc:
            raise RuntimeError(f"模块 {mod_name} 安装失败，已回滚：{exc}") from exc
        conn.execute(
            "INSERT OR REPLACE INTO wh_module_versions (module, version, installed_at) VALUES (?, ?, ?)",
            (mod_name, version, _now()),
        )


DRAFT_DDL = (
    """
    CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS doc_drafts (
        id TEXT PRIMARY KEY,
        doc_no TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('purchase', 'sale', 'transfer', 'stocktake', 'sale_return', 'purchase_return')),
        status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'posting', 'posted', 'void')),
        partner_id TEXT,
        partner TEXT,
        warehouse_id TEXT,
        ref_document_id TEXT,
        note TEXT,
        maker TEXT,
        reviewer TEXT,
        total_cents INTEGER NOT NULL DEFAULT 0,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        posted_document_id TEXT,
        posted_at TEXT,
        void_reason TEXT,
        request_id TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_doc_drafts_status ON doc_drafts(status, updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_doc_drafts_doc_no ON doc_drafts(doc_no)",
)


def migrate(conn: sqlite3.Connection) -> None:
    """Idempotent migration step run by Store._init_db inside BEGIN IMMEDIATE."""
    for stmt in BASE_DDL:
        conn.execute(stmt)
    for stmt in DRAFT_DDL:
        conn.execute(stmt)
    # Recover any draft left in transient 'posting' state by an interrupted process.
    conn.execute("UPDATE doc_drafts SET status = 'draft' WHERE status = 'posting'")
    _ensure_catalog_columns(conn)

    row = conn.execute(
        "SELECT value FROM wh_schema_meta WHERE key = ?", (WAREHOUSE_MIGRATION_KEY,)
    ).fetchone()
    if row is None:
        ensure_default_warehouse(conn)
        _backfill_legacy(conn)
        conn.execute(
            "INSERT OR REPLACE INTO wh_schema_meta (key, value) VALUES (?, 'done')",
            (WAREHOUSE_MIGRATION_KEY,),
        )
    else:
        # Ensure default warehouse exists even on re-run.
        ensure_default_warehouse(conn)
        # Even after core migration, new legacy rows should never appear (old tables read-only),
        # so no balance backfill is repeated here.
    _install_modules(conn)

"""Brand catalog integration module.

Exposes the host integration contract:
  VERSION, install(conn), actions(service), tool_specs(),
  brand_key(value), brand_index(conn), ensure_brand(conn, name, *, aliases=()).

All write actions run inside ``service._write_op`` (idempotency, request replay and
dry-run rollback). ``install(conn)`` runs on the caller's connection inside an
already-open transaction and never commits or runs executescript.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
import uuid
from typing import Any, Iterable

from inventory import catalog_merge
from inventory.store import utc_now_iso
from inventory.warehouse.common import (
    MAX_NAME_LEN,
    MAX_NOTE_LEN,
    MAX_PRICE_CENTS,
    MAX_QUANTITY,
    MAX_REQUEST_ID_LEN,
    MAX_SKU_LEN,
    MAX_UNIT_LEN,
    BizError,
    _check_keys,
    _clean_text,
    _int_in_range,
    _opt_text,
    _require_dict,
)

VERSION = "1"

BRAND_MODULE_NAME = "inventory.brands.integration"
BACKFILL_META_KEY = "legacy_brand_backfill_v1"

MAX_BRAND_NAME_LEN = 80
MAX_BRAND_CODE_LEN = 64
MAX_ALIAS_COUNT = 50
MAX_ASSIGN_BATCH = 500

# Placeholder / non-brand bucket names that must never create brand records.
NON_BRAND_KEYS = frozenset({
    "",
    "未识别",
    "其它类",
    "其他类",
    "其他",
    "其它",
    "未分类",
    "无品牌",
    "无",
    "未知",
    "none",
    "null",
    "-",
})

# Columns added to products (all nullable except catalog_revision / manual_fields).
_PRODUCT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("brand_id", "TEXT"),
    ("brand_source", "TEXT"),
    ("catalog_revision", "INTEGER NOT NULL DEFAULT 1"),
    ("manual_fields", "TEXT NOT NULL DEFAULT '[]'"),
    ("min_sale_price_cents", "INTEGER"),
    ("source_brand", "TEXT"),
    ("source_function", "TEXT"),
    ("source_row", "INTEGER"),
)

_CATALOG_PRICE_FIELDS = (
    "purchase_price_cents",
    "min_sale_price_cents",
    "sale_price_cents",
    "sale_price2_cents",
)
_CATALOG_TEXT_FIELDS = {
    "category": 80,
    "subcategory": 80,
    "spec": 80,
    "barcode": 64,
}


# ---------------------------------------------------------------------------
# Normalization & row helpers
# ---------------------------------------------------------------------------

def brand_key(value: Any) -> str:
    """Canonical cross-brand dedup key: NFKC, remove all whitespace, casefold."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = re.sub(r"\s+", "", text, flags=re.UNICODE)
    return text.casefold()


def _rows_as_dicts(cur: sqlite3.Cursor, rows: Iterable[Any]) -> list[dict[str, Any]]:
    cols = [c[0] for c in (cur.description or ())]
    out = []
    for r in rows:
        if isinstance(r, sqlite3.Row):
            out.append({k: r[k] for k in r.keys()})
        elif isinstance(r, dict):
            out.append(dict(r))
        else:
            out.append(dict(zip(cols, r)))
    return out


def _fetch_one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict[str, Any] | None:
    cur = conn.execute(sql, params)
    row = cur.fetchone()
    if row is None:
        return None
    return _rows_as_dicts(cur, [row])[0]


def _fetch_all(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    cur = conn.execute(sql, params)
    return _rows_as_dicts(cur, cur.fetchall())


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return _fetch_one(
        conn, "SELECT 1 AS x FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ) is not None


def _product_columns(conn: sqlite3.Connection) -> set[str]:
    return {r["name"] for r in _fetch_all(conn, "PRAGMA table_info(products)")}


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = {r["name"] for r in _fetch_all(conn, f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


# ---------------------------------------------------------------------------
# Schema & migration
# ---------------------------------------------------------------------------

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS brand_brands (
        id TEXT PRIMARY KEY,
        code TEXT UNIQUE,
        name TEXT NOT NULL,
        name_key TEXT NOT NULL UNIQUE,
        note TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        merged_into TEXT,
        revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS brand_aliases (
        alias_key TEXT PRIMARY KEY,
        brand_id TEXT NOT NULL REFERENCES brand_brands(id),
        alias TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_brand_aliases_brand ON brand_aliases(brand_id)",
    "CREATE INDEX IF NOT EXISTS idx_brand_brands_merged ON brand_brands(merged_into)",
    """
    CREATE TABLE IF NOT EXISTS brand_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
)


def install(conn: sqlite3.Connection) -> None:
    """Idempotent schema + one-time legacy product backfill in caller's transaction."""
    for stmt in _DDL:
        conn.execute(stmt)
    for col, ddl in _PRODUCT_COLUMNS:
        _ensure_column(conn, "products", col, ddl)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_products_brand_id ON products(brand_id)")

    done = _fetch_one(conn, "SELECT value FROM brand_meta WHERE key = ?", (BACKFILL_META_KEY,))
    if done is None:
        _backfill_products(conn)
        conn.execute(
            "INSERT OR REPLACE INTO brand_meta (key, value) VALUES (?, 'done')",
            (BACKFILL_META_KEY,),
        )


def _load_brand_aliases_map() -> dict[str, str]:
    from inventory.catalog_rules import BRAND_ALIASES
    out = {}
    for k, v in BRAND_ALIASES.items():
        if k and v:
            out[brand_key(k)] = v
    return out


def _backfill_products(conn: sqlite3.Connection) -> None:
    cols = _product_columns(conn)
    if "brand" not in cols:
        return
    select_cols = ["sku", "brand", "classification_source"] if "classification_source" in cols else ["sku", "brand"]
    legacy = _fetch_all(
        conn,
        f"SELECT {', '.join(select_cols)} FROM products WHERE brand_id IS NULL AND brand_source IS NULL ORDER BY sku",
    )
    alias_map = _load_brand_aliases_map()
    now = utc_now_iso()
    for item in legacy:
        raw = (item.get("brand") or "").strip()
        key = brand_key(raw)
        cls_src = item.get("classification_source") or ""
        # Preserve original source label without ever overwriting a prior value.
        if key and key not in NON_BRAND_KEYS:
            conn.execute(
                "UPDATE products SET source_brand = COALESCE(source_brand, ?) WHERE sku = ?",
                (raw, item["sku"]),
            )
        # Never invent brands from placeholders, blanks or legacy inferred_prefix guesses.
        if not key or key in NON_BRAND_KEYS or "inferred_prefix" in cls_src:
            conn.execute("UPDATE products SET brand = NULL, brand_source = 'unknown' WHERE sku = ?", (item['sku'],))
            continue
        canonical = alias_map.get(key, raw)
        extra_aliases = [raw] if brand_key(canonical) != key else []
        brand = ensure_brand(conn, canonical, aliases=extra_aliases)
        if not brand["active"]:
            continue
        conn.execute(
            "UPDATE products SET brand_id = ?, brand = ?, brand_source = 'backfill' WHERE sku = ? AND brand_id IS NULL",
            (brand["id"], brand["name"], item["sku"]),
        )


# ---------------------------------------------------------------------------
# Brand index & ensure_brand (used by import / product creation)
# ---------------------------------------------------------------------------

def _brand_dict(row: dict[str, Any], aliases: list[str], product_count: int = 0) -> dict[str, Any]:
    return {
        "id": row["id"],
        "code": row["code"],
        "name": row["name"],
        "aliases": aliases,
        "note": row["note"] if row["note"] is not None else "",
        "active": bool(row["active"]) and row["merged_into"] is None,
        "revision": int(row["revision"]),
        "product_count": int(product_count),
        "merged_into": row["merged_into"],
    }


def _alias_map(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in _fetch_all(conn, "SELECT brand_id, alias, alias_key FROM brand_aliases ORDER BY alias_key"):
        grouped.setdefault(r["brand_id"], []).append(r)
    return grouped


def brand_index(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Map brand_key(name or alias) -> {id, name, active, revision} for non-merged brands.

    Inactive brands are included (with active=False) so callers can avoid creating
    duplicates or accidentally auto-enabling them.
    """
    index: dict[str, dict[str, Any]] = {}
    rows = _fetch_all(
        conn, "SELECT id, name, active, revision, merged_into FROM brand_brands WHERE merged_into IS NULL"
    )
    for r in rows:
        entry = {
            "id": r["id"],
            "name": r["name"],
            "active": bool(r["active"]),
            "revision": int(r["revision"]),
        }
        nk = brand_key(r["name"])
        if nk:
            index[nk] = dict(entry)
        for a in _fetch_all(
            conn, "SELECT alias_key FROM brand_aliases WHERE brand_id = ?", (r["id"],)
        ):
            if a["alias_key"]:
                index.setdefault(a["alias_key"], dict(entry))
    return index


def _next_code(conn: sqlite3.Connection) -> str:
    seq = 1
    row = _fetch_one(conn, "SELECT value FROM brand_meta WHERE key = 'code_seq'")
    if row is not None:
        try:
            seq = max(1, int(row["value"]))
        except (TypeError, ValueError):
            seq = 1
    while True:
        candidate = f"B{seq:04d}"
        if _fetch_one(conn, "SELECT 1 AS x FROM brand_brands WHERE code = ?", (candidate,)) is None:
            conn.execute(
                "INSERT OR REPLACE INTO brand_meta (key, value) VALUES ('code_seq', ?)",
                (str(seq + 1),),
            )
            return candidate
        seq += 1


def _new_brand_id(conn: sqlite3.Connection) -> str:
    while True:
        candidate = f"brand_{uuid.uuid4().hex[:16]}"
        if _fetch_one(conn, "SELECT 1 AS x FROM brand_brands WHERE id = ?", (candidate,)) is None:
            return candidate


def _clean_brand_name(value: Any, field: str = "name") -> str:
    if not isinstance(value, str):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是字符串")
    cleaned = value.strip()
    key = brand_key(cleaned)
    if not key or key in NON_BRAND_KEYS:
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 为空、纯空格或是保留占位名", {"value": value})
    if len(cleaned) > MAX_BRAND_NAME_LEN:
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 长度不能超过 {MAX_BRAND_NAME_LEN} 个字符")
    if any(ord(ch) < 32 for ch in cleaned):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 不能包含控制字符")
    return cleaned


def ensure_brand(conn: sqlite3.Connection, name: str, *, aliases: Iterable[str] = ()) -> dict[str, Any]:
    """Find brand by canonical name or alias (via brand_key), or create an active one.

    Never auto-enables a disabled brand. Runs inside the caller's transaction.
    """
    canonical = _clean_brand_name(name)
    key = brand_key(canonical)
    found = brand_index(conn).get(key)
    if found is not None:
        return found

    clean_aliases: list[tuple[str, str]] = []
    seen = {key}
    if aliases is None:
        aliases = ()
    if isinstance(aliases, (str, bytes)):
        raise BizError("INVALID_ARGUMENT", "aliases 必须是字符串数组")
    for a in aliases:
        if not isinstance(a, str):
            raise BizError("INVALID_ARGUMENT", "aliases 中的别名必须是字符串")
        ak = brand_key(a)
        if not ak or ak in NON_BRAND_KEYS or ak in seen:
            continue
        cleaned_a = a.strip()
        if len(cleaned_a) > MAX_BRAND_NAME_LEN:
            raise BizError("INVALID_ARGUMENT", f"别名长度不能超过 {MAX_BRAND_NAME_LEN} 个字符")
        seen.add(ak)
        clean_aliases.append((ak, cleaned_a))

    existing_keys = brand_index(conn)
    brand_id = _new_brand_id(conn)
    code = _next_code(conn)
    now = utc_now_iso()
    conn.execute(
        "INSERT INTO brand_brands (id, code, name, name_key, note, active, merged_into, revision, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, '', 1, NULL, 1, ?, ?)",
        (brand_id, code, canonical, key, now, now),
    )
    # Keep canonical name_key in brand_aliases so alias_key PK enforces global uniqueness.
    conn.execute(
        "INSERT OR IGNORE INTO brand_aliases (alias_key, brand_id, alias) VALUES (?, ?, ?)",
        (key, brand_id, canonical),
    )
    for ak, text in clean_aliases:
        if ak not in existing_keys:
            conn.execute(
                "INSERT OR IGNORE INTO brand_aliases (alias_key, brand_id, alias) VALUES (?, ?, ?)",
                (ak, brand_id, text),
            )
    return {"id": brand_id, "name": canonical, "active": True, "revision": 1}


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def _get_brand_row(conn: sqlite3.Connection, brand_id: Any, field: str = "id") -> dict[str, Any]:
    bid = _clean_text(brand_id, field, 64)
    row = _fetch_one(conn, "SELECT * FROM brand_brands WHERE id = ?", (bid,))
    if row is None:
        raise BizError("BRAND_NOT_FOUND", f"未找到品牌：{bid}", {"brand_id": bid})
    return row


def _check_revision(row: dict[str, Any], expected: Any, field: str, label: str) -> int:
    exp = _int_in_range(expected, field, 1, 2_000_000_000)
    current = int(row["catalog_revision"]) if "catalog_revision" in row else int(row["revision"])
    if current != exp:
        raise BizError(
            "REVISION_CONFLICT",
            f"{label}已被其他操作修改，请刷新后重试（当前修订号：{current}）",
            {"current_revision": current, "expected_revision": exp},
        )
    return exp


def _require_active_brand(conn: sqlite3.Connection, brand_id: Any, field: str = "brand_id") -> dict[str, Any]:
    row = _get_brand_row(conn, brand_id, field)
    if row["merged_into"] is not None:
        raise BizError(
            "BRAND_MERGED", f"品牌 {row['name']} 已合并至其他品牌，不能再关联",
            {"brand_id": row["id"], "merged_into": row["merged_into"]},
        )
    if not row["active"]:
        raise BizError("BRAND_INACTIVE", f"品牌 {row['name']} 已停用，不能用于新关联", {"brand_id": row["id"]})
    return row


def _brand_full(conn: sqlite3.Connection, brand_id: str) -> dict[str, Any]:
    row = _get_brand_row(conn, brand_id)
    amap = _alias_map(conn).get(brand_id, [])
    nkey = row["name_key"]
    aliases = sorted(a["alias"] for a in amap if a["alias_key"] != nkey)
    cnt = _fetch_one(conn, "SELECT COUNT(*) AS c FROM products WHERE brand_id = ?", (brand_id,))["c"]
    return _brand_dict(row, aliases, cnt)


def _parse_aliases(raw: Any) -> list[tuple[str, str]]:
    if not isinstance(raw, list):
        raise BizError("INVALID_ARGUMENT", "字段 aliases 必须是字符串数组")
    if len(raw) > MAX_ALIAS_COUNT:
        raise BizError("INVALID_ARGUMENT", f"字段 aliases 最多包含 {MAX_ALIAS_COUNT} 个别名")
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        text = _clean_brand_name(item, "aliases")
        ak = brand_key(text)
        if ak not in seen:
            seen.add(ak)
            out.append((ak, text))
    return out


def _validate_alias_ownership(
    conn: sqlite3.Connection, brand_id: str | None, keys: Iterable[str]
) -> None:
    for k in keys:
        owner = _fetch_one(conn, "SELECT brand_id FROM brand_aliases WHERE alias_key = ?", (k,))
        if owner is not None and owner["brand_id"] != brand_id:
            other = _fetch_one(conn, "SELECT name FROM brand_brands WHERE id = ?", (owner["brand_id"],))
            other_name = other["name"] if other else owner["brand_id"]
            raise BizError(
                "BRAND_CONFLICT",
                f"品牌名称或别名与已有品牌“{other_name}”冲突（去空格/NFKC/忽略大小写后重复）",
                {"conflict_brand_id": owner["brand_id"], "conflict_brand_name": other_name},
            )


def _read_manual_fields(row: dict[str, Any]) -> list[str]:
    raw = row.get("manual_fields")
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    out: list[str] = []
    for item in parsed:
        if isinstance(item, str) and item not in out:
            out.append(item)
    return out


def _product_catalog_out(conn: sqlite3.Connection, sku: str) -> dict[str, Any]:
    row = _fetch_one(conn, "SELECT * FROM products WHERE sku = ?", (sku,))
    if row is None:
        raise BizError("PRODUCT_NOT_FOUND", f"未找到商品（SKU：{sku}）", {"sku": sku})
    out = dict(row)
    out["manual_fields"] = _read_manual_fields(row)
    return out


def actions(service: Any) -> dict[str, Any]:
    def _list_brands(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, set(), {"query", "active"})
        query = _opt_text(args, "query", MAX_NAME_LEN)
        active_filter = args.get("active")
        if active_filter is not None and not isinstance(active_filter, bool):
            raise BizError("INVALID_ARGUMENT", "字段 active 必须是布尔值")
        q_key = (query or "").casefold()
        with service.store.read() as conn:
            brands = _fetch_all(conn, "SELECT * FROM brand_brands ORDER BY rowid ASC")
            amap = _alias_map(conn)
            counts = {
                r["brand_id"]: r["c"]
                for r in _fetch_all(
                    conn, "SELECT brand_id, COUNT(*) AS c FROM products WHERE brand_id IS NOT NULL GROUP BY brand_id"
                )
            }
            items = []
            for row in brands:
                is_active = bool(row["active"]) and row["merged_into"] is None
                if active_filter is not None and is_active != active_filter:
                    continue
                aliases = sorted(a["alias"] for a in amap.get(row["id"], []) if a["alias_key"] != row["name_key"])
                item = _brand_dict(row, aliases, counts.get(row["id"], 0))
                if q_key:
                    haystacks = [item["name"], item["code"] or "", item["note"], *aliases]
                    if not any(q_key in h.casefold() for h in haystacks):
                        continue
                items.append(item)
            unassigned = _fetch_one(
                conn, "SELECT COUNT(*) AS c FROM products WHERE brand_id IS NULL"
            )["c"]
            return {"ok": True, "data": {"items": items, "total": len(items), "unassigned_count": int(unassigned)}}

    def _save_brand(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _require_dict(args)
        _check_keys(
            args,
            {"request_id"},
            {"id", "code", "name", "aliases", "note", "active", "expected_revision"},
        )
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        brand_id_arg = _clean_text(args["id"], "id", 64) if args.get("id") is not None else None
        code_arg = None
        if "code" in args and args["code"] is not None:
            code_arg = _clean_text(args["code"], "code", MAX_BRAND_CODE_LEN)
        name_arg = _clean_brand_name(args["name"]) if "name" in args and args["name"] is not None else None
        aliases_arg = _parse_aliases(args["aliases"]) if "aliases" in args and args["aliases"] is not None else None
        note_arg = None
        if "note" in args:
            if args["note"] is None or args["note"] == "":
                note_arg = ""
            else:
                note_arg = _clean_text(args["note"], "note", MAX_NOTE_LEN, strip_required=False).strip()
                if len(note_arg) > MAX_NOTE_LEN:
                    raise BizError("INVALID_ARGUMENT", f"字段 note 长度不能超过 {MAX_NOTE_LEN} 个字符")
        active_arg = args.get("active")
        if active_arg is not None and not isinstance(active_arg, bool):
            raise BizError("INVALID_ARGUMENT", "字段 active 必须是布尔值")
        expected_rev = args.get("expected_revision")
        if expected_rev is not None:
            expected_rev = _int_in_range(expected_rev, "expected_revision", 1, 2_000_000_000)

        if brand_id_arg is None and name_arg is None:
            raise BizError("INVALID_ARGUMENT", "创建品牌时必须提供 name", {"missing_fields": ["name"]})
        if brand_id_arg is not None and expected_rev is None:
            raise BizError("INVALID_ARGUMENT", "更新品牌时必须提供 expected_revision", {"missing_fields": ["expected_revision"]})

        params = {
            "id": brand_id_arg, "code": code_arg, "name": name_arg,
            "aliases": None if aliases_arg is None else [x[1] for x in aliases_arg],
            "note": note_arg, "active": active_arg, "expected_revision": expected_rev,
        }

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            now = utc_now_iso()
            if brand_id_arg is None:
                nkey = brand_key(name_arg)
                assert name_arg is not None
                _validate_alias_ownership(conn, None, [nkey, *(k for k, _ in (aliases_arg or []))])
                if code_arg is None:
                    code = _next_code(conn)
                else:
                    code = code_arg
                dup_code = _fetch_one(conn, "SELECT id FROM brand_brands WHERE code = ?", (code,))
                if dup_code is not None:
                    raise BizError("BRAND_CONFLICT", f"品牌编码已存在：{code}", {"code": code})
                new_id = _new_brand_id(conn)
                conn.execute(
                    "INSERT INTO brand_brands (id, code, name, name_key, note, active, merged_into, revision, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, NULL, 1, ?, ?)",
                    (
                        new_id, code, name_arg, nkey, note_arg or "",
                        1 if (active_arg if active_arg is not None else True) else 0, now, now,
                    ),
                )
                conn.execute(
                    "INSERT INTO brand_aliases (alias_key, brand_id, alias) VALUES (?, ?, ?)",
                    (nkey, new_id, name_arg),
                )
                for ak, atext in (aliases_arg or []):
                    if ak != nkey:
                        conn.execute(
                            "INSERT INTO brand_aliases (alias_key, brand_id, alias) VALUES (?, ?, ?)",
                            (ak, new_id, atext),
                        )
                return {"brand": _brand_full(conn, new_id)}

            row = _get_brand_row(conn, brand_id_arg)
            assert row is not None
            _check_revision(row, expected_rev, "expected_revision", "品牌")
            if row["merged_into"] is not None:
                if active_arg:
                    raise BizError("BRAND_MERGED", "已合并的原品牌不能再启用", {"merged_into": row["merged_into"]})
                raise BizError("BRAND_MERGED", "品牌已合并，不能继续编辑", {"merged_into": row["merged_into"]})

            old_name = row["name"]
            new_name = name_arg if name_arg is not None else old_name
            new_nkey = brand_key(new_name)
            desired_aliases = aliases_arg if aliases_arg is not None else [
                (brand_key(a["alias"]), a["alias"])
                for a in _alias_map(conn).get(row["id"], [])
                if a["alias_key"] != row["name_key"]
            ]
            # Old canonical names stay as aliases on rename.
            if new_nkey != row["name_key"]:
                old_entry = next((a for a in _alias_map(conn).get(row["id"], []) if a["alias_key"] == row["name_key"]), None)
                old_label = old_entry["alias"] if old_entry else old_name
                if all(k != row["name_key"] for k, _ in desired_aliases):
                    desired_aliases.append((row["name_key"], old_label))

            check_keys = {new_nkey}
            for ak, _ in desired_aliases:
                if ak != new_nkey:
                    check_keys.add(ak)
            _validate_alias_ownership(conn, row["id"], check_keys)

            new_code = row["code"]
            if code_arg is not None:
                new_code = code_arg
                dup = _fetch_one(
                    conn, "SELECT id FROM brand_brands WHERE code = ? AND id != ?", (new_code, row["id"])
                )
                if dup is not None:
                    raise BizError("BRAND_CONFLICT", f"品牌编码已存在：{new_code}", {"code": new_code})

            new_note = note_arg if note_arg is not None else (row["note"] or "")
            new_active = (1 if active_arg else 0) if active_arg is not None else int(row["active"])

            # Sync brand_brands row.
            conn.execute(
                "UPDATE brand_brands SET code = ?, name = ?, name_key = ?, note = ?, active = ?, "
                "revision = revision + 1, updated_at = ? WHERE id = ?",
                (new_code, new_name, new_nkey, new_note, new_active, now, row["id"]),
            )
            # Rewrite alias membership (global alias_key uniqueness already verified).
            conn.execute("DELETE FROM brand_aliases WHERE brand_id = ?", (row["id"],))
            conn.execute(
                "INSERT INTO brand_aliases (alias_key, brand_id, alias) VALUES (?, ?, ?)",
                (new_nkey, row["id"], new_name),
            )
            for ak, atext in desired_aliases:
                if ak != new_nkey:
                    conn.execute(
                        "INSERT OR IGNORE INTO brand_aliases (alias_key, brand_id, alias) VALUES (?, ?, ?)",
                        (ak, row["id"], atext),
                    )

            # Keep products.brand canonical name synced; bump catalog_revision on rename.
            if new_name != old_name:
                conn.execute(
                    "UPDATE products SET brand = ?, catalog_revision = catalog_revision + 1, updated_at = ? WHERE brand_id = ?",
                    (new_name, now, row["id"]),
                )
            return {"brand": _brand_full(conn, row["id"])}

        return service._write_op("save_brand", request_id, params, source, dry_run, run)

    def _merge_brands(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, {"source_id", "target_id", "source_revision", "target_revision", "request_id"})
        source_id = _clean_text(args["source_id"], "source_id", 64)
        target_id = _clean_text(args["target_id"], "target_id", 64)
        if source_id == target_id:
            raise BizError("INVALID_ARGUMENT", "source_id 与 target_id 不能相同")
        source_rev = _int_in_range(args["source_revision"], "source_revision", 1, 2_000_000_000)
        target_rev = _int_in_range(args["target_revision"], "target_revision", 1, 2_000_000_000)
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        params = {
            "source_id": source_id, "target_id": target_id,
            "source_revision": source_rev, "target_revision": target_rev,
        }

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            src = _get_brand_row(conn, source_id, "source_id")
            tgt = _get_brand_row(conn, target_id, "target_id")
            assert src is not None and tgt is not None
            _check_revision(src, source_rev, "source_revision", "源品牌")
            _check_revision(tgt, target_rev, "target_revision", "目标品牌")
            if src["merged_into"] is not None:
                raise BizError("BRAND_MERGED", "源品牌已被合并，不能重复合并", {"merged_into": src["merged_into"]})
            if tgt["merged_into"] is not None:
                raise BizError("BRAND_MERGED", "目标品牌已被合并，不能作为合并目标", {"merged_into": tgt["merged_into"]})
            if not tgt["active"]:
                raise BizError("BRAND_INACTIVE", "目标品牌已停用，不能作为合并目标", {"brand_id": target_id})

            now = utc_now_iso()
            tgt_full_before = _fetch_one(conn, "SELECT name FROM brand_brands WHERE id = ?", (target_id,))
            target_name = tgt_full_before["name"]
            # Move linked products to target canonical name and bump their catalog_revision.
            before_rows = _fetch_all(conn, "SELECT sku FROM products WHERE brand_id = ?", (source_id,))
            conn.execute(
                "UPDATE products SET brand_id = ?, brand = ?, catalog_revision = catalog_revision + 1, updated_at = ? "
                "WHERE brand_id = ?",
                (target_id, target_name, now, source_id),
            )
            moved = len(before_rows)

            # Move source aliases (and source name, already in brand_aliases) to target.
            src_alias_rows = _fetch_all(
                conn, "SELECT alias_key, alias FROM brand_aliases WHERE brand_id = ?", (source_id,)
            )
            if all(a["alias_key"] != src["name_key"] for a in src_alias_rows):
                src_alias_rows.append({"alias_key": src["name_key"], "alias": src["name"]})
            conn.execute("DELETE FROM brand_aliases WHERE brand_id = ?", (source_id,))
            target_keys = {
                r["alias_key"] for r in _fetch_all(
                    conn, "SELECT alias_key FROM brand_aliases WHERE brand_id = ?", (target_id,)
                )
            }
            target_name_key = brand_key(target_name)
            for a in src_alias_rows:
                ak = a["alias_key"]
                if ak == target_name_key or ak in target_keys:
                    continue
                # Avoid colliding with canonical names of other brands (should not happen, guarded anyway).
                exists_key = _fetch_one(conn, "SELECT 1 AS x FROM brand_aliases WHERE alias_key = ?", (ak,))
                if exists_key is None:
                    conn.execute(
                        "INSERT INTO brand_aliases (alias_key, brand_id, alias) VALUES (?, ?, ?)",
                        (ak, target_id, a["alias"]),
                    )
                    target_keys.add(ak)

            # Tombstone source: cannot be re-enabled, cannot be target of new links.
            conn.execute(
                "UPDATE brand_brands SET active = 0, merged_into = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                (target_id, now, source_id),
            )
            conn.execute(
                "UPDATE brand_brands SET revision = revision + 1, updated_at = ? WHERE id = ?",
                (now, target_id),
            )
            return {"moved_products": moved, "target": _brand_full(conn, target_id)}

        return service._write_op("merge_brands", request_id, params, source, dry_run, run)

    def _assign_product_brand(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, {"brand_id", "items", "request_id"})
        raw_bid = args["brand_id"]
        brand_id_arg: str | None
        if raw_bid is None:
            brand_id_arg = None
        else:
            brand_id_arg = _clean_text(raw_bid, "brand_id", 64)
        raw_items = args["items"]
        if not isinstance(raw_items, list):
            raise BizError("INVALID_ARGUMENT", "字段 items 必须是数组")
        if len(raw_items) > MAX_ASSIGN_BATCH:
            raise BizError("INVALID_ARGUMENT", f"单批最多处理 {MAX_ASSIGN_BATCH} 个商品", {"count": len(raw_items)})
        items: list[tuple[str, int]] = []
        seen_skus: set[str] = set()
        for entry in raw_items:
            _require_dict(entry)
            _check_keys(entry, {"sku", "expected_revision"})
            sku = _clean_text(entry["sku"], "sku", MAX_SKU_LEN)
            rev = _int_in_range(entry["expected_revision"], "expected_revision", 1, 2_000_000_000)
            if sku in seen_skus:
                raise BizError("INVALID_ARGUMENT", f"items 中存在重复 SKU：{sku}", {"sku": sku})
            seen_skus.add(sku)
            items.append((sku, rev))
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        params = {
            "brand_id": brand_id_arg,
            "items": [{"sku": s, "expected_revision": r} for s, r in items],
        }

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            # Validate EVERYTHING first so any failure leaves the batch untouched.
            brand_row = _require_active_brand(conn, brand_id_arg) if brand_id_arg is not None else None
            targets: list[tuple[str, int, dict[str, Any]]] = []
            for sku, rev in items:
                prow = _fetch_one(conn, "SELECT sku, catalog_revision, manual_fields FROM products WHERE sku = ?", (sku,))
                if prow is None:
                    raise BizError("PRODUCT_NOT_FOUND", f"未找到商品（SKU：{sku}）", {"sku": sku})
                _check_revision(prow, rev, "expected_revision", f"商品 {sku} catalog_revision")
                targets.append((sku, rev, prow))

            now = utc_now_iso()
            for sku, _, prow in targets:
                mf = _read_manual_fields(prow)
                if "brand" not in mf:
                    mf.append("brand")
                if brand_row is None:
                    conn.execute(
                        "UPDATE products SET brand_id = NULL, brand = NULL, brand_source = 'manual', "
                        "manual_fields = ?, catalog_revision = catalog_revision + 1, updated_at = ? WHERE sku = ?",
                        (json.dumps(mf, ensure_ascii=False), now, sku),
                    )
                else:
                    conn.execute(
                        "UPDATE products SET brand_id = ?, brand = ?, brand_source = 'manual', "
                        "manual_fields = ?, catalog_revision = catalog_revision + 1, updated_at = ? WHERE sku = ?",
                        (brand_row["id"], brand_row["name"], json.dumps(mf, ensure_ascii=False), now, sku),
                    )
            return {"updated": len(targets)}

        return service._write_op("assign_product_brand", request_id, params, source, dry_run, run)

    def _save_catalog_product(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        optional = {
            "name", "brand_id", "category", "subcategory", "spec", "barcode", "low_stock",
            *_CATALOG_PRICE_FIELDS,
        }
        _check_keys(args, {"sku", "expected_revision", "request_id"}, optional)
        sku = _clean_text(args["sku"], "sku", MAX_SKU_LEN)
        expected_rev = _int_in_range(args["expected_revision"], "expected_revision", 1, 2_000_000_000)
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)

        clean: dict[str, Any] = {}
        if "name" in args:
            if args["name"] is None:
                raise BizError("INVALID_ARGUMENT", "字段 name 不能为 null")
            clean["name"] = _clean_text(args["name"], "name", MAX_NAME_LEN)
        if "brand_id" in args:
            if args["brand_id"] is None:
                clean["brand_id"] = None
            else:
                clean["brand_id"] = _clean_text(args["brand_id"], "brand_id", 64)
        for field, max_len in _CATALOG_TEXT_FIELDS.items():
            if field in args:
                val = args[field]
                if val is None:
                    clean[field] = None
                else:
                    clean[field] = _opt_text(args, field, max_len)
        if "low_stock" in args:
            clean["low_stock"] = _int_in_range(args["low_stock"], "low_stock", 0, MAX_QUANTITY)
        for field in _CATALOG_PRICE_FIELDS:
            if field in args:
                val = args[field]
                clean[field] = None if val is None else _int_in_range(val, field, 0, MAX_PRICE_CENTS)

        params = {"sku": sku, "expected_revision": expected_rev, **clean}

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            prow = _fetch_one(conn, "SELECT * FROM products WHERE sku = ?", (sku,))
            if prow is None:
                raise BizError("PRODUCT_NOT_FOUND", f"未找到商品（SKU：{sku}）", {"sku": sku})
            _check_revision(prow, expected_rev, "expected_revision", f"商品 {sku} catalog_revision")

            manual_fields = _read_manual_fields(prow)
            assignments: list[str] = []
            bind: list[Any] = []

            for field, value in clean.items():
                if field == "brand_id":
                    if value is None:
                        assignments += ["brand_id = NULL", "brand = NULL", "brand_source = 'manual'"]
                        # Both NULL assignments are SQL literals, not placeholders.
                    else:
                        brand_obj = _require_active_brand(conn, value)
                        assignments += ["brand_id = ?", "brand = ?", "brand_source = 'manual'"]
                        bind += [brand_obj["id"], brand_obj["name"]]
                    mf_name = "brand"
                else:
                    assignments.append(f"{field} = ?")
                    bind.append(value)
                    mf_name = field
                if mf_name not in manual_fields:
                    manual_fields.append(mf_name)

            now = utc_now_iso()
            if assignments:
                assignments += ["manual_fields = ?", "catalog_revision = catalog_revision + 1", "updated_at = ?"]
                bind += [json.dumps(manual_fields, ensure_ascii=False), now, sku]
                conn.execute(f"UPDATE products SET {', '.join(assignments)} WHERE sku = ?", tuple(bind))

            out = _product_catalog_out(conn, sku)
            return {
                "sku": sku,
                "catalog_revision": int(out["catalog_revision"]),
                "name": out["name"],
                "brand_id": out.get("brand_id"),
                "brand": out.get("brand"),
                "category": out.get("category"),
                "subcategory": out.get("subcategory"),
                "spec": out.get("spec"),
                "barcode": out.get("barcode"),
                "low_stock": out["low_stock"],
                "purchase_price_cents": out.get("purchase_price_cents"),
                "min_sale_price_cents": out.get("min_sale_price_cents"),
                "sale_price_cents": out.get("sale_price_cents"),
                "sale_price2_cents": out.get("sale_price2_cents"),
                "manual_fields": out["manual_fields"],
            }

        return service._write_op("save_catalog_product", request_id, params, source, dry_run, run)

    def _delete_products(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, {"skus", "request_id"}, set())
        raw_skus = args["skus"]
        if not isinstance(raw_skus, list) or not raw_skus or len(raw_skus) > 500:
            raise BizError("INVALID_ARGUMENT", "skus 必须是包含 1 至 500 个商品编码的数组")
        skus: list[str] = []
        seen: set[str] = set()
        for s in raw_skus:
            clean_sku = _clean_text(s, "sku", MAX_SKU_LEN)
            if clean_sku not in seen:
                seen.add(clean_sku)
                skus.append(clean_sku)
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        params = {"skus": skus}

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            has_wh_bal = _table_exists(conn, "wh_balances")
            has_wh_lines = _table_exists(conn, "wh_lines")
            has_legacy_doc = _table_exists(conn, "documents")
            has_price_rules = _table_exists(conn, "trade_price_rules")
            has_units = _table_exists(conn, "trade_units")
            has_drafts = _table_exists(conn, "doc_drafts")

            deletable: list[dict[str, Any]] = []
            blocked: list[dict[str, Any]] = []
            missing: list[str] = []

            for sku in skus:
                row = _fetch_one(conn, "SELECT sku, name, unit, stock FROM products WHERE sku = ?", (sku,))
                if row is None:
                    missing.append(sku)
                    continue
                unit = row.get("unit") or ""
                stock = int(row.get("stock") or 0)
                if has_wh_bal:
                    bal_row = _fetch_one(conn, "SELECT COALESCE(SUM(qty_base), 0) AS s FROM wh_balances WHERE sku = ?", (sku,))
                    bal_sum = int((bal_row or {}).get("s") or 0)
                else:
                    bal_sum = 0
                if stock != 0 or bal_sum != 0:
                    blocked.append({"sku": sku, "name": row["name"], "reason": f"当前库存为 {max(stock, bal_sum)} {unit}，请先出库或盘点清零后再删除"})
                    continue

                posted_refs = 0
                if has_wh_lines:
                    posted_refs += int(_fetch_one(conn, "SELECT COUNT(*) AS c FROM wh_lines WHERE sku = ?", (sku,))["c"])
                if has_legacy_doc:
                    posted_refs += int(_fetch_one(conn, "SELECT COUNT(*) AS c FROM documents WHERE sku = ?", (sku,))["c"])
                if posted_refs > 0:
                    blocked.append({"sku": sku, "name": row["name"], "reason": f"已被 {posted_refs} 条正式出入库明细引用，为保护历史账务不可删除"})
                    continue
                deletable.append({"sku": sku, "name": row["name"]})

            deleted_skus = [d["sku"] for d in deletable]
            updated_drafts: list[str] = []
            if deleted_skus:
                del_set = set(deleted_skus)
                if has_drafts:
                    draft_rows = _fetch_all(conn, "SELECT id, doc_no, payload_json FROM doc_drafts WHERE status = 'draft'")
                    for dr in draft_rows:
                        try:
                            pj = json.loads(dr["payload_json"] or "{}")
                        except Exception:
                            continue
                        lines = pj.get("lines") if isinstance(pj, dict) else None
                        if not isinstance(lines, list):
                            continue
                        kept = [ln for ln in lines if not (isinstance(ln, dict) and str(ln.get("sku") or "") in del_set)]
                        if len(kept) != len(lines):
                            pj["lines"] = kept
                            total = 0
                            for ln in kept:
                                if isinstance(ln, dict):
                                    q = ln.get("quantity") or 0
                                    p = ln.get("unit_price_cents") or 0
                                    total += int(q) * int(p)
                            pj["total_cents"] = total
                            conn.execute(
                                "UPDATE doc_drafts SET payload_json = ?, total_cents = ?, updated_at = ? WHERE id = ? AND status = 'draft'",
                                (json.dumps(pj, ensure_ascii=False, sort_keys=True), total, utc_now_iso(), dr["id"]),
                            )
                            updated_drafts.append(dr["doc_no"] or dr["id"])
                if has_price_rules:
                    for sku in deleted_skus:
                        conn.execute("DELETE FROM trade_price_rules WHERE sku = ?", (sku,))
                if has_units:
                    for sku in deleted_skus:
                        conn.execute("DELETE FROM trade_units WHERE sku = ?", (sku,))
                if has_wh_bal:
                    for sku in deleted_skus:
                        conn.execute("DELETE FROM wh_balances WHERE sku = ? AND qty_base = 0", (sku,))
                for sku in deleted_skus:
                    conn.execute("DELETE FROM products WHERE sku = ?", (sku,))

            return {
                "deleted_skus": deleted_skus,
                "deleted_count": len(deleted_skus),
                "blocked": blocked,
                "missing": missing,
                "updated_drafts": updated_drafts,
            }

        return service._write_op("delete_products", request_id, params, source, dry_run, run)

    def _save_pack_ratio(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, {"sku", "left_unit", "right_unit", "count", "request_id"}, set())
        sku = _clean_text(args["sku"], "sku", MAX_SKU_LEN)
        left_unit = _clean_text(args["left_unit"], "left_unit", MAX_UNIT_LEN)
        right_unit = _clean_text(args["right_unit"], "right_unit", MAX_UNIT_LEN)
        count = _int_in_range(args["count"], "count", 2, 1_000_000)
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        params = {"sku": sku, "left_unit": left_unit, "right_unit": right_unit, "count": count}

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            if left_unit == right_unit:
                raise BizError("INVALID_ARGUMENT", "换算两边的单位不能相同（如左边是「件」，右边就是「包」或「袋」）")
            row = _fetch_one(conn, "SELECT sku, unit, stock FROM products WHERE sku = ?", (sku,))
            if not row:
                raise BizError("PRODUCT_NOT_FOUND", f"未找到商品（SKU：{sku}）", {"sku": sku})
            base_unit = row["unit"]
            now = utc_now_iso()

            def upsert_unit(u_name: str, factor: int) -> None:
                ex = _fetch_one(conn, "SELECT unit, unit_factor FROM trade_units WHERE sku = ? AND unit = ?", (sku, u_name))
                if ex:
                    used = _table_exists(conn, "wh_lines") and conn.execute(
                        "SELECT 1 FROM wh_lines WHERE sku = ? AND unit = ? LIMIT 1", (sku, u_name)
                    ).fetchone()
                    if used and int(ex["unit_factor"]) != factor:
                        raise BizError("UNIT_FACTOR_LOCKED", f"包装单位「{u_name}」已有入账单据，倍率不可改写")
                    conn.execute(
                        "UPDATE trade_units SET unit_factor = ?, active = 1, revision = revision + 1, updated_at = ? WHERE sku = ? AND unit = ?",
                        (factor, now, sku, u_name),
                    )
                else:
                    conn.execute(
                        "INSERT INTO trade_units (sku, unit, unit_factor, barcode, purchase_default, sale_default, active, is_base, revision, created_at, updated_at) "
                        "VALUES (?,?,?,NULL,0,0,1,0,1,?,?)",
                        (sku, u_name, factor, now, now),
                    )

            if left_unit != base_unit and right_unit != base_unit:
                raise BizError(
                    "INVALID_ARGUMENT",
                    f"当前库存基础单位是「{base_unit}」。请把换算式里「1 个」那一边设为比它大的包装（如 1箱 = {count}{base_unit}），或把「= N 个」那一边设为基础单位（如 1{base_unit} = {count}{right_unit}）",
                )

            if right_unit == base_unit:
                # Case 1: 1 left_unit = count base_unit -> add/update bigger pack unit with integer factor
                upsert_unit(left_unit, count)
                out_msg = f"已添加换算：1 {left_unit} = {count} {base_unit}"
            else:
                # Case 2: 1 base_unit(left_unit) = count right_unit (user wants smaller inner unit on slider)
                if int(row.get("stock") or 0) != 0:
                    raise BizError("UNIT_BASE_HAS_STOCK", f"当前商品还有 {row['stock']} {base_unit} 库存，库存不为 0 时不能把记账基础单位改为更小的「{right_unit}」，请先出入库结清库存后再设置")
                has_lines = _table_exists(conn, "wh_lines") and conn.execute(
                    "SELECT 1 FROM wh_lines WHERE sku = ? LIMIT 1", (sku,)
                ).fetchone()
                if has_lines:
                    raise BizError("UNIT_BASE_HAS_TXNS", f"「{left_unit}」已发生出入库记账，不能把基础单位改为「{right_unit}」，建议直接在选品里搜同名包装商品联动换算")

                # Existing trade_units factors are relative to old base_unit (left_unit).
                # After base becomes right_unit, each old unit needs unit_factor = old_factor * count.
                old_units = _fetch_all(conn, "SELECT unit, unit_factor FROM trade_units WHERE sku = ? AND unit != ?", (sku, left_unit))
                if _table_exists(conn, "trade_units"):
                    conn.execute("DELETE FROM trade_units WHERE sku = ? AND unit = ?", (sku, right_unit))
                # Convert archive reference prices from per-left_unit to per-right_unit so unit prices stay consistent
                prow_full = _fetch_one(conn, "SELECT purchase_price_cents, sale_price_cents, sale_price2_cents, min_sale_price_cents FROM products WHERE sku = ?", (sku,))
                if prow_full:
                    new_prices = []
                    for pk in ("purchase_price_cents", "sale_price_cents", "sale_price2_cents", "min_sale_price_cents"):
                        pv = prow_full.get(pk)
                        new_prices.append(int(round(int(pv) / count)) if pv is not None else None)
                    conn.execute(
                        "UPDATE products SET unit = ?, purchase_price_cents = ?, sale_price_cents = ?, sale_price2_cents = ?, min_sale_price_cents = ?, updated_at = ? WHERE sku = ?",
                        (right_unit, *new_prices, now, sku),
                    )
                for ou in old_units:
                    new_f = int(ou["unit_factor"]) * count
                    conn.execute(
                        "UPDATE trade_units SET unit_factor = ?, revision = revision + 1, updated_at = ? WHERE sku = ? AND unit = ?",
                        (new_f, now, sku, ou["unit"]),
                    )
                upsert_unit(left_unit, count)
                out_msg = f"已把最小记账单位设为「{right_unit}」，并建立换算 1 {left_unit} = {count} {right_unit}"

            eff_base = right_unit if left_unit == base_unit else base_unit
            if _table_exists(conn, "trade_units"):
                conn.execute("UPDATE trade_units SET is_base = 0 WHERE sku = ? AND unit != ?", (sku, eff_base))
            conn.execute(
                "INSERT INTO trade_units (sku, unit, unit_factor, barcode, purchase_default, sale_default, active, is_base, revision, created_at, updated_at) "
                "VALUES (?,?,1,NULL,0,0,1,1,1,?,?) ON CONFLICT(sku, unit) DO UPDATE SET is_base=1, unit_factor=1, active=1",
                (sku, eff_base, now, now),
            )
            return {"ok_message": out_msg, "sku": sku, "base_unit": eff_base, "left_unit": left_unit, "right_unit": right_unit, "count": count}

        return service._write_op("save_pack_ratio", request_id, params, source, dry_run, run)

    def _preview_duplicates(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, set(), {"include_auto", "limit"})
        include_auto = bool(args.get("include_auto", False))
        limit = _int_in_range(args["limit"], "limit", 1, 500) if args.get("limit") is not None else 200
        with service.store.read() as conn:
            data = catalog_merge.analyze_duplicate_groups(conn)
            out = {
                "summary": data["summary"],
                "ambiguous_groups": data["ambiguous_groups"][:limit],
            }
            if include_auto:
                out["auto_groups"] = data["auto_groups"][:limit]
            return {"ok": True, "data": out}

    def _merge_duplicates(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _require_dict(args)
        _check_keys(args, {"request_id"}, {"barcodes", "include_ambiguous"})
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        params = {
            "barcodes": args.get("barcodes"),
            "include_ambiguous": bool(args.get("include_ambiguous", False)),
        }
        return service._write_op(
            "merge_duplicate_products", request_id, params, source, dry_run,
            lambda conn: catalog_merge.merge_duplicate_products_data(conn, params, source),
        )

    def _merge_duplicate_group(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _require_dict(args)
        _check_keys(args, {"request_id", "barcode"})
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        barcode = _clean_text(args["barcode"], "barcode", 64)
        params = {"barcode": barcode}
        return service._write_op(
            "merge_duplicate_group", request_id, params, source, dry_run,
            lambda conn: catalog_merge.merge_single_group_data(conn, params, source),
        )

    return {
        "list_brands": _list_brands,
        "save_brand": _save_brand,
        "merge_brands": _merge_brands,
        "assign_product_brand": _assign_product_brand,
        "save_catalog_product": _save_catalog_product,
        "delete_products": _delete_products,
        "save_pack_ratio": _save_pack_ratio,
        "preview_duplicate_products": _preview_duplicates,
        "merge_duplicate_products": _merge_duplicates,
        "merge_duplicate_group": _merge_duplicate_group,
    }


def tool_specs() -> list[Any]:
    """Expose ONLY list_brands to MCP / AI (read-only)."""
    from ai.tools import ToolSpec

    return [
        ToolSpec(
            name="list_brands",
            description=(
                "查询品牌档案列表（只读）。可按 query 搜索品牌名称、编码、备注或别名子串，按 active 过滤启用/停用；"
                "返回品牌编码、名称、别名、备注、启用状态、修订号、关联商品数 product_count、合并去向 merged_into，"
                "以及未分配品牌的商品总数 unassigned_count。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 200, "description": "可选搜索词，匹配品牌名称、编码、备注或别名。"},
                    "active": {"type": "boolean", "description": "可选，true 仅返回启用品牌，false 仅返回未启用品牌。"},
                },
                "required": [],
                "additionalProperties": False,
            },
            is_write=False,
            summary="查询品牌列表",
        )
    ]

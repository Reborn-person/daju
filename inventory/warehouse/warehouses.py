"""Warehouse, layout and stock query operations (pure functions on service/conn)."""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from .common import (
    BizError,
    MAX_NAME_LEN,
    MAX_QUANTITY,
    MAX_SKU_LEN,
    _check_keys,
    _clean_text,
    _int_in_range,
    _opt_text,
    _validate_limit,
    _validate_offset,
)
from .geometry import compute_world_locations, validate_layout_geometry
from .schema import OBJECT_TYPES, create_default_location

BALANCE_TYPES = ("bin", "staging")


def row_to_warehouse(row: sqlite3.Row) -> dict[str, Any]:
    d = {k: row[k] for k in row.keys() if k != "fine_management"}
    d["active"] = bool(row["active"])
    d["fine_management"] = bool(row["fine_management"])
    return d


def row_to_location(row: sqlite3.Row, world: dict[str, Any] | None = None) -> dict[str, Any]:
    d = {
        "id": row["id"],
        "warehouse_id": row["warehouse_id"],
        "parent_id": row["parent_id"],
        "object_type": row["object_type"],
        "code": row["code"],
        "name": row["name"],
        "x": row["x"],
        "y": row["y"],
        "z": row["z"],
        "width": row["width"],
        "depth": row["depth"],
        "height": row["height"],
        "rotation_x": row["rotation_x"],
        "rotation_y": row["rotation_y"],
        "rotation_z": row["rotation_z"],
        "level": row["level"],
        "sort_order": row["sort_order"],
        "color": row["color"],
        "capacity": row["capacity"],
        "capacity_unit": row["capacity_unit"],
        "active": bool(row["active"]),
        "model_key": row["model_key"],
        "category": row["category"] if "category" in row.keys() else None,
    }
    if world and row["id"] in world:
        w = world[row["id"]]
        d["world_x"] = round(w["x"], 6)
        d["world_y"] = round(w["y"], 6)
        d["world_z"] = round(w["z"], 6)
        d["world_rotation_z"] = round(w["rotation_z"] % 360.0, 6)
    return d


def _get_warehouse(conn: sqlite3.Connection, wh_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM wh_warehouses WHERE id = ?", (wh_id,)).fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM wh_warehouses WHERE code = ?", (wh_id,)).fetchone()
    if row is None:
        raise BizError("WAREHOUSE_NOT_FOUND", f"未找到仓库：{wh_id}", {"warehouse_id": wh_id})
    return row


def get_balance(conn: sqlite3.Connection, warehouse_id: str, location_id: str, sku: str) -> tuple[int, int]:
    row = conn.execute(
        "SELECT qty_base, revision FROM wh_balances WHERE warehouse_id = ? AND location_id = ? AND sku = ?",
        (warehouse_id, location_id, sku),
    ).fetchone()
    if row is None:
        return 0, 0
    return int(row["qty_base"]), int(row["revision"])


def set_balance(
    conn: sqlite3.Connection,
    warehouse_id: str,
    location_id: str,
    sku: str,
    new_qty: int,
    now: str,
) -> int:
    _, rev = get_balance(conn, warehouse_id, location_id, sku)
    new_rev = rev + 1
    conn.execute(
        "INSERT INTO wh_balances (warehouse_id, location_id, sku, qty_base, revision, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(warehouse_id, location_id, sku) DO UPDATE SET qty_base = excluded.qty_base, "
        "revision = excluded.revision, updated_at = excluded.updated_at",
        (warehouse_id, location_id, sku, new_qty, new_rev, now),
    )
    return new_rev


def check_location_usable(conn: sqlite3.Connection, loc_row: sqlite3.Row, *, allow_balance_type: bool = True) -> None:
    """Check active chain and object_type; returns nothing, raises BizError."""
    if not allow_balance_type or loc_row["object_type"] not in BALANCE_TYPES:
        raise BizError(
            "LOCATION_NOT_STOCKABLE",
            f"库位 {loc_row['code']} 类型为 {loc_row['object_type']}，只有 bin/staging 可持有库存",
            {"location_id": loc_row["id"], "object_type": loc_row["object_type"]},
        )
    cur = loc_row
    seen = set()
    while cur is not None:
        if cur["id"] in seen:
            raise BizError("INVALID_LOCATION", f"库位父子关系存在循环：{cur['id']}")
        seen.add(cur["id"])
        if not cur["active"]:
            raise BizError(
                "LOCATION_INACTIVE",
                f"库位或其上级已停用：{cur['code']}",
                {"location_id": loc_row["id"], "inactive_id": cur["id"]},
            )
        if cur["parent_id"] is None:
            break
        cur = conn.execute("SELECT * FROM wh_locations WHERE id = ?", (cur["parent_id"],)).fetchone()
        if cur is None or cur["warehouse_id"] != loc_row["warehouse_id"]:
            raise BizError("INVALID_LOCATION", f"库位 {loc_row['code']} 的父级异常")


def resolve_warehouse_and_location(
    conn: sqlite3.Connection,
    *,
    warehouse_id: Any = None,
    location_id: Any = None,
    require_active: bool = True,
) -> tuple[sqlite3.Row, sqlite3.Row]:
    """Resolve warehouse/location defaults per §4.1."""
    if location_id is not None:
        loc_id = _clean_text(location_id, "location_id", MAX_SKU_LEN)
        loc_row = conn.execute("SELECT * FROM wh_locations WHERE id = ?", (loc_id,)).fetchone()
        if loc_row is None:
            # Also allow (warehouse-scoped) code lookup when warehouse specified.
            if warehouse_id is not None:
                wh_tmp = _get_warehouse(conn, _clean_text(warehouse_id, "warehouse_id", MAX_SKU_LEN))
                loc_row = conn.execute(
                    "SELECT * FROM wh_locations WHERE warehouse_id = ? AND code = ?",
                    (wh_tmp["id"], loc_id),
                ).fetchone()
            if loc_row is None:
                raise BizError("LOCATION_NOT_FOUND", f"未找到库位：{loc_id}", {"location_id": loc_id})
        if warehouse_id is not None:
            wh_row = _get_warehouse(conn, _clean_text(warehouse_id, "warehouse_id", MAX_SKU_LEN))
            if loc_row["warehouse_id"] != wh_row["id"]:
                raise BizError(
                    "LOCATION_WAREHOUSE_MISMATCH",
                    f"库位 {loc_row['code']} 不属于仓库 {wh_row['code']}",
                    {"location_id": loc_row["id"], "warehouse_id": wh_row["id"]},
                )
        else:
            wh_row = _get_warehouse(conn, loc_row["warehouse_id"])
    else:
        if warehouse_id is not None:
            wh_row = _get_warehouse(conn, _clean_text(warehouse_id, "warehouse_id", MAX_SKU_LEN))
        else:
            wh_row = _get_warehouse(conn, "WH-DEFAULT")
        loc_row = conn.execute("SELECT * FROM wh_locations WHERE id = ?", (wh_row["default_location_id"],)).fetchone()
        if loc_row is None:
            raise BizError("LOCATION_NOT_FOUND", f"仓库 {wh_row['code']} 缺少默认暂存位")
    if require_active:
        if not wh_row["active"]:
            raise BizError("WAREHOUSE_INACTIVE", f"仓库 {wh_row['name']} 已停用", {"warehouse_id": wh_row["id"]})
        check_location_usable(conn, loc_row)
    return wh_row, loc_row


def _build_map_payload(conn: sqlite3.Connection, wh_row: sqlite3.Row) -> dict[str, Any]:
    loc_rows = conn.execute(
        "SELECT * FROM wh_locations WHERE warehouse_id = ? ORDER BY sort_order ASC, level ASC, code ASC, id ASC",
        (wh_row["id"],),
    ).fetchall()
    locs_raw = [row_to_location(r) for r in loc_rows]
    try:
        world = compute_world_locations(locs_raw)
    except ValueError:
        world = {}
    locations = [row_to_location(r, world) for r in loc_rows]

    balances = conn.execute(
        "SELECT b.warehouse_id, b.location_id, b.sku, p.name, p.unit AS base_unit, b.qty_base, b.revision, "
        "p.brand, p.category, p.subcategory, p.spec, p.barcode "
        "FROM wh_balances b JOIN products p ON p.sku = b.sku "
        "WHERE b.warehouse_id = ? ORDER BY b.location_id, b.sku",
        (wh_row["id"],),
    ).fetchall()
    stocks = [
        {
            "warehouse_id": r["warehouse_id"],
            "location_id": r["location_id"],
            "sku": r["sku"],
            "name": r["name"],
            "base_unit": r["base_unit"],
            "qty_base": r["qty_base"],
            "revision": r["revision"],
            "brand": r["brand"], "category": r["category"], "subcategory": r["subcategory"],
            "spec": r["spec"], "barcode": r["barcode"],
        }
        for r in balances
    ]
    # Attach stocks into location dicts for convenience.
    by_loc: dict[str, list[dict[str, Any]]] = {}
    for s in stocks:
        if s["qty_base"] != 0:
            by_loc.setdefault(s["location_id"], []).append(s)
    occupied_locs = 0
    sku_set = set()
    for l in locations:
        l["stocks"] = by_loc.get(l["id"], [])
        units = {s["base_unit"] for s in l["stocks"]}
        l["qty_total"] = sum(s["qty_base"] for s in l["stocks"]) if len(units) <= 1 else None
        if l["stocks"]:
            occupied_locs += 1
            for s in l["stocks"]:
                sku_set.add(s["sku"])
    category_counts: dict[str, int] = {}
    for s in stocks:
        if s["qty_base"] > 0:
            c = s.get("category") or "未分类"
            category_counts[c] = category_counts.get(c, 0) + (s["qty_base"] or 0)
    summary = {
        "location_count": len(locations),
        "active_location_count": sum(1 for l in locations if l["active"]),
        "occupied_locations": occupied_locs,
        "sku_count": len(sku_set),
        "categories": category_counts,
    }
    return {
        "warehouse": row_to_warehouse(wh_row),
        "locations": locations,
        "layout_revision": wh_row["layout_revision"],
        "stocks": stocks,
        "summary": summary,
    }


def register_warehouse_actions(handlers: dict[str, Any], svc: Any) -> None:
    from . import posting

    def _list_warehouses(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, set(), {"query", "active"})
        query = _opt_text(args, "query", MAX_NAME_LEN)
        active_filter = args.get("active")
        if active_filter is not None and not isinstance(active_filter, bool):
            raise BizError("INVALID_ARGUMENT", "active 必须是布尔值")
        sql = "SELECT * FROM wh_warehouses"
        clauses, bind = [], []
        if query:
            clauses.append("(code LIKE ? OR name LIKE ?)")
            like = f"%{query}%"
            bind.extend([like, like])
        if active_filter is not None:
            clauses.append("active = ?")
            bind.append(1 if active_filter else 0)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id ASC"
        with svc.store.read() as conn:
            rows = conn.execute(sql, bind).fetchall()
            items = []
            for r in rows:
                w = row_to_warehouse(r)
                bsum = conn.execute(
                    "SELECT COUNT(DISTINCT location_id) AS n FROM wh_balances WHERE warehouse_id = ? AND qty_base > 0", (r["id"],)
                ).fetchone()["n"]
                w["occupied_locations"] = bsum
                items.append(w)
            return {"ok": True, "data": {"items": items}}

    def _save_warehouse(args: dict[str, Any], source: str, dry_run: bool, tool="save_warehouse") -> dict[str, Any]:
        _check_keys(
            args,
            {"code", "name", "request_id"},
            {"id", "address", "width", "depth", "height", "grid_size", "active", "fine_management"},
        )
        code = _clean_text(args["code"], "code", 64)
        name = _clean_text(args["name"], "name", MAX_NAME_LEN)
        address = _opt_text(args, "address", 500)
        address = "" if address is None else address.strip()
        wh_id_arg = _clean_text(args["id"], "id", 64) if "id" in args else None
        request_id = _clean_text(args["request_id"], "request_id", 128)
        width = _int_in_range(args["width"], "width", 1, 100_000_000) if "width" in args and args["width"] is not None else None
        depth = _int_in_range(args["depth"], "depth", 1, 100_000_000) if "depth" in args and args["depth"] is not None else None
        height = _int_in_range(args["height"], "height", 1, 100_000_000) if "height" in args and args["height"] is not None else None
        grid_size = _int_in_range(args["grid_size"], "grid_size", 1, 1_000_000) if "grid_size" in args and args["grid_size"] is not None else None
        active = args.get("active")
        if active is not None and not isinstance(active, bool):
            raise BizError("INVALID_ARGUMENT", "active 必须是布尔值")
        fine = args.get("fine_management")
        if fine is not None and not isinstance(fine, bool):
            raise BizError("INVALID_ARGUMENT", "fine_management 必须是布尔值")

        params = {
            "code": code, "name": name, "address": address, "id": wh_id_arg,
            "width": width, "depth": depth, "height": height, "grid_size": grid_size,
            "active": active, "fine_management": fine,
        }

        def do_save(conn: sqlite3.Connection) -> dict[str, Any]:
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            row = None
            if wh_id_arg is not None:
                row = conn.execute("SELECT * FROM wh_warehouses WHERE id = ?", (wh_id_arg,)).fetchone()
                if row is None:
                    by_code = conn.execute("SELECT id FROM wh_warehouses WHERE code = ?", (code,)).fetchone()
                    if by_code is not None:
                        raise BizError("WAREHOUSE_CODE_EXISTS", f"仓库编码已被其他仓库占用：{code}", {"id": by_code["id"]})

            if row is not None and tool == "create_warehouse":
                raise BizError("WAREHOUSE_ALREADY_EXISTS", "仓库已存在，请用保存仓库修改")
            if row is not None:
                new_wh = width if width is not None else row["width"]
                new_dp = depth if depth is not None else row["depth"]
                new_ht = height if height is not None else row["height"]
                new_act = (1 if active else 0) if active is not None else row["active"]
                if not new_act:
                    bal = conn.execute(
                        "SELECT COALESCE(SUM(qty_base), 0) AS s FROM wh_balances WHERE warehouse_id = ?",
                        (row["id"],),
                    ).fetchone()["s"]
                    if bal != 0:
                        raise BizError("WAREHOUSE_NOT_EMPTY", "仓库仍有余额，不能停用", {"stock": bal})
                dup = conn.execute("SELECT id FROM wh_warehouses WHERE code = ? AND id != ?", (code, row["id"])).fetchone()
                if dup:
                    raise BizError("WAREHOUSE_CODE_EXISTS", f"仓库编码已存在：{code}")
                # Validate existing layout fits new dimensions.
                locs = [row_to_location(r) for r in conn.execute("SELECT * FROM wh_locations WHERE warehouse_id = ?", (row["id"],)).fetchall()]
                try:
                    validate_layout_geometry(
                        {"width": new_wh, "depth": new_dp, "height": new_ht}, locs
                    )
                except ValueError as exc:
                    raise BizError("LAYOUT_INVALID", f"仓库尺寸调整导致现有布局越界：{exc}") from exc
                conn.execute(
                    "UPDATE wh_warehouses SET code = ?, name = ?, address = ?, width = ?, depth = ?, height = ?, "
                    "grid_size = ?, active = ?, fine_management = ?, updated_at = ?, layout_revision = layout_revision + 1 WHERE id = ?",
                    (code, name, address, new_wh, new_dp, new_ht,
                     grid_size if grid_size is not None else row["grid_size"],
                     new_act,
                     (1 if fine else 0) if fine is not None else row["fine_management"],
                     now, row["id"]),
                )
                updated = conn.execute("SELECT * FROM wh_warehouses WHERE id = ?", (row["id"],)).fetchone()
                return row_to_warehouse(updated)

            if wh_id_arg is not None:
                new_id = wh_id_arg
            elif code.upper().startswith("WH-"):
                new_id = code
            else:
                new_id = f"WH-{code}"
            clash = conn.execute("SELECT id FROM wh_warehouses WHERE id = ?", (new_id,)).fetchone()
            if clash:
                raise BizError("WAREHOUSE_ALREADY_EXISTS", f"仓库 ID 已存在：{new_id}", {"id": new_id})
            if len(new_id) > 64:
                raise BizError("INVALID_ARGUMENT", "自动生成的仓库 ID 过长，请缩短仓库编码")
            if conn.execute("SELECT 1 FROM wh_warehouses WHERE code=?", (code,)).fetchone():
                raise BizError("WAREHOUSE_CODE_EXISTS", f"仓库编码已存在：{code}")
            w_val = width if width is not None else 20000
            d_val = depth if depth is not None else 12000
            h_val = height if height is not None else 6000
            g_val = grid_size if grid_size is not None else 100
            conn.execute(
                "INSERT INTO wh_warehouses (id, code, name, address, width, depth, height, grid_size, active, "
                "fine_management, default_location_id, layout_revision, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 1, ?, ?)",
                (new_id, code, name, address, w_val, d_val, h_val, g_val,
                 1 if active is None else (1 if active else 0),
                 1 if fine else 0, now, now),
            )
            wh_row = conn.execute("SELECT * FROM wh_warehouses WHERE id = ?", (new_id,)).fetchone()
            loc_id = create_default_location(conn, wh_row)
            created = conn.execute("SELECT * FROM wh_warehouses WHERE id = ?", (new_id,)).fetchone()
            out = row_to_warehouse(created)
            out["default_location_id"] = loc_id
            return out

        return svc._write_op(tool, request_id, params, source, dry_run, do_save)

    def _get_warehouse_map(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, set(), {"warehouse_id"})
        wh_key = _clean_text(args["warehouse_id"], "warehouse_id", 64) if args.get("warehouse_id") else "WH-DEFAULT"
        with svc.store.read() as conn:
            wh_row = _get_warehouse(conn, wh_key)
            return {"ok": True, "data": _build_map_payload(conn, wh_row)}

    def _save_warehouse_layout(args: dict[str, Any], source: str, dry_run: bool, tool="save_warehouse_layout") -> dict[str, Any]:
        _check_keys(args, {"warehouse_id", "expected_revision", "request_id"}, {"upserts", "archive_ids"})
        wh_id = _clean_text(args["warehouse_id"], "warehouse_id", 64)
        expected_rev = _int_in_range(args["expected_revision"], "expected_revision", 1, MAX_QUANTITY)
        request_id = _clean_text(args["request_id"], "request_id", 128)
        upserts = args.get("upserts", [])
        archive_ids = args.get("archive_ids", [])
        if not isinstance(upserts, list) or not isinstance(archive_ids, list):
            raise BizError("INVALID_ARGUMENT", "upserts 与 archive_ids 必须是数组")
        for aid in archive_ids:
            if not isinstance(aid, str) or not aid.strip():
                raise BizError("INVALID_ARGUMENT", "archive_ids 中的元素必须是非空字符串")

        params = {
            "warehouse_id": wh_id,
            "expected_revision": expected_rev,
            "upserts": upserts,
            "archive_ids": sorted(set(archive_ids)),
        }

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            wh_row = _get_warehouse(conn, wh_id)
            if not wh_row["active"]:
                raise BizError("WAREHOUSE_INACTIVE", f"仓库 {wh_row['code']} 已停用")
            if wh_row["layout_revision"] != expected_rev:
                raise BizError(
                    "LAYOUT_CONFLICT",
                    f"布局版本已变化：当前 {wh_row['layout_revision']}，提交 {expected_rev}，请刷新后重试",
                    {"expected_revision": expected_rev, "layout_revision": wh_row["layout_revision"]},
                )

            # Load current rows as dicts, merge upserts, apply archive_ids (disable, never hard delete history).
            existing_rows = conn.execute("SELECT * FROM wh_locations WHERE warehouse_id = ?", (wh_row["id"],)).fetchall()
            merged: dict[str, dict[str, Any]] = {r["id"]: row_to_location(r) for r in existing_rows}

            touched = set()
            fields = {"id", "warehouse_id", "parent_id", "object_type", "code", "name", "x", "y", "z",
                      "width", "depth", "height", "rotation_x", "rotation_y", "rotation_z", "level",
                      "sort_order", "color", "capacity", "capacity_unit", "active", "model_key", "category"}

            def _loc_error(loc_id: str, field: str, msg: str) -> BizError:
                return BizError("LAYOUT_INVALID", msg, {"location_id": loc_id, "field": field, "message": msg})

            for item in upserts:
                if not isinstance(item, dict):
                    raise BizError("INVALID_ARGUMENT", "upserts 中的每一项必须是对象")
                _check_keys(item, set(), fields)
                if item.get("warehouse_id", wh_row["id"]) != wh_row["id"]:
                    raise BizError("INVALID_LOCATION", "布局对象不能跨仓保存")
                raw_id = item.get("id")
                lid = _clean_text(raw_id, "id", 64) if raw_id is not None else None
                # Cross-warehouse move is forbidden.
                other = conn.execute("SELECT warehouse_id FROM wh_locations WHERE id = ?", (lid,)).fetchone() if lid else None
                if other is not None and other["warehouse_id"] != wh_row["id"]:
                    raise BizError("INVALID_LOCATION", f"库位 {lid} 属于其他仓库，不能换仓或跨仓覆盖")
                if lid is None:
                    # generate deterministic-ish id within txn
                    import uuid
                    lid = f"LOC-{uuid.uuid4().hex[:12]}"
                if lid in touched or lid in archive_ids:
                    raise _loc_error(lid, "id", "同一对象不能重复提交或同时归档")
                touched.add(lid)
                base = dict(merged.get(lid) or {})
                base.update(item)
                base["id"] = lid
                base["warehouse_id"] = wh_row["id"]

                if not isinstance(base.get("object_type"), str) or base["object_type"] not in OBJECT_TYPES:
                    raise _loc_error(lid, "object_type", f"非法 object_type：{base.get('object_type')}")
                code = _clean_text(base.get("code"), "code", 64)
                name = _clean_text(base.get("name", code), "name", MAX_NAME_LEN)
                base["code"] = code
                base["name"] = name
                for f in ("x", "y", "z", "width", "depth", "height", "rotation_x", "rotation_y", "rotation_z", "level", "sort_order"):
                    if f in base and base[f] is not None:
                        minimum = -100_000_000 if f in ("x", "y", "z", "sort_order", "rotation_z") else 0
                        base[f] = _int_in_range(base[f], f, minimum, 100_000_000)
                base["x"] = int(base.get("x", 0) if base.get("x") is not None else 0)
                base["y"] = int(base.get("y", 0) if base.get("y") is not None else 0)
                base["z"] = int(base.get("z", 0) if base.get("z") is not None else 0)
                base["rotation_z"] = int(base.get("rotation_z", 0) if base.get("rotation_z") is not None else 0)
                base["width"] = _int_in_range(base.get("width", 1000), "width", 1, 100_000_000)
                base["depth"] = _int_in_range(base.get("depth", 1000), "depth", 1, 100_000_000)
                base["height"] = _int_in_range(base.get("height", 1000), "height", 1, 100_000_000)
                base["level"] = int(base.get("level", 1) if base.get("level") is not None else 1)
                base["sort_order"] = int(base.get("sort_order", 0) if base.get("sort_order") is not None else 0)
                if base.get("rotation_x", 0) != 0 or base.get("rotation_y", 0) != 0:
                    raise _loc_error(lid, "rotation_x", "rotation_x 与 rotation_y 固定为 0，平面旋转请使用 rotation_z")
                act = base.get("active", True)
                if not isinstance(act, bool):
                    raise _loc_error(lid, "active", "active 必须是布尔值")
                base["active"] = act
                cap = base.get("capacity")
                if cap is not None:
                    cap = _int_in_range(cap, "capacity", 0, MAX_QUANTITY)
                base["capacity"] = cap
                cap_unit = _opt_text(base, "capacity_unit", 32)
                base["capacity_unit"] = cap_unit if cap is not None else None
                if cap is not None and (cap_unit is None or not str(cap_unit).strip()):
                    raise _loc_error(lid, "capacity_unit", f"库位 {code} 设置有限容量时必须指定 capacity_unit")
                mk = base.get("model_key")
                if mk is not None:
                    mk = _clean_text(mk, "model_key", 64)
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", mk):
                        raise _loc_error(lid, "model_key", "model_key 只能是本地标准模型标识，不能是路径或外部地址")
                    base["model_key"] = mk
                parent_id = base.get("parent_id")
                if parent_id is not None:
                    parent_id = _clean_text(parent_id, "parent_id", 64)
                    if parent_id == lid:
                        raise _loc_error(lid, "parent_id", "父级不能是自身")
                    base["parent_id"] = parent_id
                color = base.get("color")
                if color is not None and (not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color)):
                    raise _loc_error(lid, "color", "颜色应为 #RRGGBB")
                if base.get("category") is not None:
                    base["category"] = _clean_text(base["category"], "category", 80)
                merged[lid] = base

            for aid in archive_ids:
                if aid not in merged:
                    raise BizError("LOCATION_NOT_FOUND", f"归档的库位不存在：{aid}", {"location_id": aid})
                bal_row = conn.execute(
                    "SELECT COALESCE(SUM(qty_base), 0) AS s FROM wh_balances WHERE location_id = ? AND qty_base != 0",
                    (aid,),
                ).fetchone()["s"]
                if bal_row != 0:
                    raise BizError("LOCATION_NOT_EMPTY", f"库位 {merged[aid]['code']} 仍有余额，不能删除/停用", {"location_id": aid})
                merged[aid]["active"] = False

            final_list = list(merged.values())
            by_id_final = {l["id"]: l for l in final_list}

            # Archived codes remain reserved for historical references.
            code_owner: dict[str, str] = {}
            for l in final_list:
                if l["code"] in code_owner and code_owner[l["code"]] != l["id"]:
                    raise BizError("LOCATION_CODE_EXISTS", f"同仓库位编码重复：{l['code']}", {"code": l["code"]})
                code_owner[l["code"]] = l["id"]

            # Parent existence and same-warehouse check.
            for l in final_list:
                pid = l.get("parent_id")
                if pid:
                    if pid not in by_id_final:
                        raise _loc_error(l["id"], "parent_id", f"父级库位不存在：{pid}")
                    if by_id_final[pid]["warehouse_id"] != wh_row["id"]:
                        raise _loc_error(l["id"], "parent_id", "父子库位必须在同一仓库")

            # A disabled ancestor or a type change must never strand live stock.
            default = merged[wh_row["default_location_id"]]
            if not default["active"] or default["object_type"] != "staging" or default.get("parent_id"):
                raise _loc_error(default["id"], "active", "默认暂存位必须保持启用并直属仓库")
            for l in final_list:
                if l.get("parent_id") and l["active"] and not merged[l["parent_id"]]["active"]:
                    raise _loc_error(l["id"], "parent_id", "请先停用下级对象，再停用其父级")
                stocks = conn.execute(
                    "SELECT sku, qty_base FROM wh_balances WHERE location_id = ? AND qty_base > 0", (l["id"],)
                ).fetchall()
                if stocks and (not l["active"] or l["object_type"] not in BALANCE_TYPES):
                    raise BizError("LOCATION_NOT_EMPTY", f"库位 {l['code']} 仍有库存，请先移库", {"location_id": l["id"]})
                total = sum(s["qty_base"] for s in stocks)
                if l["capacity"] is not None and total > l["capacity"]:
                    raise BizError("CAPACITY_EXCEEDED", f"库位 {l['code']} 容量 {l['capacity']} 低于现存量 {total}")
                if l["capacity_unit"] is not None:
                    for s in stocks:
                        punit = conn.execute("SELECT unit FROM products WHERE sku = ?", (s["sku"],)).fetchone()["unit"]
                        if punit != l["capacity_unit"]:
                            raise BizError("CAPACITY_UNIT_MISMATCH", f"库位 {l['code']} 容量单位为 {l['capacity_unit']}，与商品单位 {punit} 不符")

            try:
                validate_layout_geometry(dict(wh_row), final_list)
            except ValueError as exc:
                # Attach first location if parseable, otherwise generic.
                raise BizError("LAYOUT_INVALID", str(exc)) from exc

            # The UI may submit a child before its new parent.
            conn.execute("PRAGMA defer_foreign_keys = ON")
            # Allow two existing codes to swap in one validated save.
            for old in existing_rows:
                if merged[old["id"]]["code"] != old["code"]:
                    conn.execute("UPDATE wh_locations SET code = ? WHERE id = ?", ("" + old["id"], old["id"]))
            for l in final_list:
                conn.execute(
                    "INSERT INTO wh_locations (id, warehouse_id, parent_id, object_type, code, name, x, y, z, width, depth, height, "
                    "rotation_x, rotation_y, rotation_z, level, sort_order, color, capacity, capacity_unit, active, model_key, category) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET parent_id=excluded.parent_id, object_type=excluded.object_type, code=excluded.code, "
                    "name=excluded.name, x=excluded.x, y=excluded.y, z=excluded.z, width=excluded.width, depth=excluded.depth, "
                    "height=excluded.height, rotation_x=excluded.rotation_x, rotation_y=excluded.rotation_y, rotation_z=excluded.rotation_z, "
                    "level=excluded.level, sort_order=excluded.sort_order, color=excluded.color, capacity=excluded.capacity, "
                    "capacity_unit=excluded.capacity_unit, active=excluded.active, model_key=excluded.model_key, category=excluded.category",
                    (l["id"], wh_row["id"], l.get("parent_id"), l["object_type"], l["code"], l["name"],
                     l["x"], l["y"], l["z"], l["width"], l["depth"], l["height"],
                     l.get("rotation_x", 0), l.get("rotation_y", 0), l.get("rotation_z", 0),
                     l.get("level", 1), l.get("sort_order", 0), l.get("color"), l.get("capacity"), l.get("capacity_unit"),
                     1 if l.get("active", True) else 0, l.get("model_key"), l.get("category")),
                )
            new_rev = wh_row["layout_revision"] + 1
            conn.execute(
                "UPDATE wh_warehouses SET layout_revision = ?, updated_at = ? WHERE id = ?",
                (new_rev, now, wh_row["id"]),
            )
            fresh_wh = conn.execute("SELECT * FROM wh_warehouses WHERE id = ?", (wh_row["id"],)).fetchone()
            payload = _build_map_payload(conn, fresh_wh)
            # Add world coordinates cleanly for upserted nodes.
            world = compute_world_locations(payload["locations"])
            for l in payload["locations"]:
                w = world[l["id"]]
                l["world_x"], l["world_y"], l["world_z"] = round(w["x"], 6), round(w["y"], 6), round(w["z"], 6)
                l["world_rotation_z"] = round(w["rotation_z"] % 360.0, 6)
            return payload

        return svc._write_op(tool, request_id, params, source, dry_run, run)

    def _get_location_stock(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, set(), {"warehouse_id", "location_id", "sku", "limit", "offset"})
        wh_id = _opt_text(args, "warehouse_id", 64)
        loc_id = _opt_text(args, "location_id", 64)
        sku = _opt_text(args, "sku", MAX_SKU_LEN)
        limit = _validate_limit(args)
        offset = _validate_offset(args)
        with svc.store.read() as conn:
            wh_row = None
            if wh_id:
                wh_row = _get_warehouse(conn, wh_id)
                wh_id = wh_row["id"]
            if loc_id:
                loc = conn.execute("SELECT * FROM wh_locations WHERE id = ?", (loc_id,)).fetchone()
                if loc is None and wh_row is not None:
                    loc = conn.execute("SELECT * FROM wh_locations WHERE warehouse_id = ? AND code = ?", (wh_row["id"], loc_id)).fetchone()
                if loc is None:
                    raise BizError("LOCATION_NOT_FOUND", f"未找到库位：{loc_id}")
                if wh_row is not None and loc["warehouse_id"] != wh_row["id"]:
                    raise BizError("LOCATION_WAREHOUSE_MISMATCH", "指定库位不属于该仓库")
                wh_row = _get_warehouse(conn, loc["warehouse_id"])
                wh_id = wh_row["id"]
                loc_id = loc["id"]

            scope: dict[str, Any] = {}
            if wh_id:
                scope["warehouse_id"] = wh_id
            if loc_id:
                scope["location_id"] = loc_id
            if sku:
                scope["sku"] = sku

            sql = (
                "SELECT b.warehouse_id, b.location_id, b.sku, p.name, p.unit AS base_unit, b.qty_base, b.revision, "
                "p.brand, p.category, p.subcategory, p.spec, p.barcode "
                "FROM wh_balances b JOIN products p ON p.sku = b.sku"
            )
            clauses, bind = [], []
            if wh_id:
                clauses.append("b.warehouse_id = ?")
                bind.append(wh_id)
            if loc_id:
                clauses.append("b.location_id = ?")
                bind.append(loc_id)
            if sku:
                clauses.append("b.sku = ?")
                bind.append(sku)
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            sql += " ORDER BY b.location_id, b.sku"
            rows = conn.execute(sql, bind).fetchall()
            items = [dict(r) for r in rows]

            # Single exact (warehouse/location, sku) query with no balance row: revision=0, qty_base=0.
            if not items and loc_id and sku:
                prod = conn.execute("SELECT sku, name, unit FROM products WHERE sku = ?", (sku,)).fetchone()
                if prod is not None:
                    items.append({
                        "warehouse_id": wh_row["id"],
                        "location_id": loc_id,
                        "sku": sku,
                        "name": prod["name"],
                        "base_unit": prod["unit"],
                        "qty_base": 0,
                        "revision": 0,
                    })
            total_items = len(items)
            if offset:
                items = items[offset:]
            if limit is not None:
                items = items[:limit]

            global_stock = None
            if sku:
                p = conn.execute("SELECT stock, unit FROM products WHERE sku = ?", (sku,)).fetchone()
                if p is not None:
                    global_stock = p["stock"]

            # For default-warehouse staging scope, balances are base units (note unit_factor=1 historical semantics).
            data = {
                "items": items,
                "total": total_items,
                "global_stock": global_stock,
                "scope": scope,
                "unit": "base_unit",
            }
            if loc_id and sku and items and items[0]["location_id"] == loc_id:
                data["qty_base"] = items[0]["qty_base"]
                data["revision"] = items[0]["revision"]
                data["base_unit"] = items[0]["base_unit"]
            return {"ok": True, "data": data}

    def _list_warehouse_movements(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        return posting.list_movements(svc, args, warehouse_filtered=True)

    def _list_locations(args, source, dry_run):
        data = _get_warehouse_map(args, source, dry_run)["data"]
        return {"ok": True, "data": {"items": data["locations"], "layout_revision": data["layout_revision"]}}

    def _save_location(args, source, dry_run):
        _check_keys(args, {"warehouse_id", "location", "expected_revision", "request_id"})
        return _save_warehouse_layout({"warehouse_id": args["warehouse_id"], "expected_revision": args["expected_revision"],
                                       "upserts": [args["location"]], "request_id": args["request_id"]}, source, dry_run, "save_location")

    def _create_warehouse(args, source, dry_run):
        return _save_warehouse(args, source, dry_run, "create_warehouse")

    handlers.update({
        "list_locations": _list_locations, "save_location": _save_location,
        "list_warehouses": _list_warehouses,
        "create_warehouse": _create_warehouse,
        "save_warehouse": _save_warehouse,
        "get_warehouse_map": _get_warehouse_map,
        "save_warehouse_layout": _save_warehouse_layout,
        "get_location_stock": _get_location_stock,
        "list_warehouse_movements": _list_warehouse_movements,
    })

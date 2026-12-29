"""重复商品合并：同一商品因按不同单位导入产生的多个 SKU，合并为一个基础单位商品 + 包装单位换算。

规则：
- 只合并同一条码（barcode 非空）的多行商品；
- 通过各行规格（如「12瓶/件」「10支/件」）推断基础单位与各包装单位相对基础单位的倍率；
- 默认自动合并「规范化名称相同」（忽略大小写、空白、全半角括号与标点）的组；不同名的组列为待人工确认；
- 选择基础单位的行作为主商品 SKU，其余行转为包装单位（写入 trade_units），并删除重复商品行；
- 被删 SKU 记录到 product_sku_aliases（扫码/查询旧编码仍可定位到主商品），历史草稿中的 SKU 引用同步改为新 SKU；
- 重复商品若已有库存、库位余额、单据明细或包装单位数据，则拒绝合并并说明原因，避免误伤已发生业务的数据。
"""

from __future__ import annotations

import collections
import json
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from typing import Any

from inventory.warehouse.common import BizError, _clean_text

SPEC_RE = re.compile(r"^\s*(\d+)\s*([^\s/]+)\s*/\s*([^\s/]+)\s*$")
_PUNCT_RE = re.compile(r"[\s()（）\[\]【】{}·・\-_/\\,，.。:：;；]+")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def normalize_name(name: Any) -> str:
    s = unicodedata.normalize("NFKC", str(name or "")).strip().lower()
    return _PUNCT_RE.sub("", s)


def _parse_spec(spec: Any) -> tuple[int, str, str] | None:
    m = SPEC_RE.match(str(spec or ""))
    if not m:
        return None
    try:
        num = int(m.group(1))
    except ValueError:
        return None
    inner, outer = m.group(2).strip(), m.group(3).strip()
    if num < 1 or not inner or not outer:
        return None
    return num, inner, outer


def infer_unit_factors(rows: list[sqlite3.Row]) -> tuple[str | None, dict[str, int] | None, list[dict[str, Any]]]:
    """从规格说明推断基础单位与各包装单位倍率。返回 (base_unit, factors, packaging)。"""
    units = sorted({str(r["unit"] or "") for r in rows if r["unit"]})
    if not units:
        return None, None, []
    edges: dict[tuple[str, str], int] = {}
    for r in rows:
        parsed = _parse_spec(r["spec"])
        if not parsed:
            continue
        num, inner, outer = parsed
        if num < 2 or inner == outer:
            continue
        if outer == r["unit"]:
            edges[(inner, outer)] = num
    if len(units) == 1:
        return units[0], {units[0]: 1}, []
    adj: dict[str, list[tuple[str, int]]] = collections.defaultdict(list)
    for (inner, outer), f in edges.items():
        adj[inner].append((outer, f))
        adj[outer].append((inner, f))  # 允许反向推导校验？仅用于路径，不用于倍率除法
    # 只允许从内到外的方向求倍率（外层倍率 = 内层倍率 × 数量）
    forward: dict[str, list[tuple[str, int]]] = collections.defaultdict(list)
    for (inner, outer), f in edges.items():
        forward[inner].append((outer, f))
    candidates: list[tuple[int, str, dict[str, int]]] = []
    for base in units:
        vals: dict[str, int] = {base: 1}
        queue = collections.deque([base])
        while queue:
            u = queue.popleft()
            for v, f in forward.get(u, []):
                if v in vals:
                    continue
                vals[v] = vals[u] * f
                queue.append(v)
        if not all(u in vals for u in units):
            continue
        if any(vals[o] != vals[i] * f for (i, o), f in edges.items() if i in vals and o in vals):
            continue
        if any(v <= 0 or v > 1_000_000_000 for v in vals.values()):
            continue
        score = 0
        for r in rows:
            if r["unit"] == base:
                sp = str(r["spec"] or "").strip()
                if sp == f"1{base}" or sp == f"1 {base}" or sp == base:
                    score += 5
        candidates.append((score, base, vals))
    if not candidates:
        return None, None, []
    candidates.sort(key=lambda x: (-x[0], x[1]))
    _, base, vals = candidates[0]
    packaging = [
        {"unit": u, "factor": int(vals[u])}
        for u in sorted((u for u in units if u != base), key=lambda u: (vals[u], u))
        if vals[u] > 1
    ]
    return base, vals, packaging


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _draft_references(conn: sqlite3.Connection) -> dict[str, int]:
    """统计 doc_drafts 的 payload_json 中每个 SKU 被引用的草稿数量（用于主商品选择参考）。"""
    out: dict[str, int] = collections.Counter()
    try:
        rows = conn.execute("SELECT payload_json FROM doc_drafts WHERE status IN ('draft','posting')").fetchall()
    except sqlite3.Error:
        return {}
    for r in rows:
        try:
            payload = json.loads(r["payload_json"] or "{}")
        except (TypeError, ValueError):
            continue
        for ln in payload.get("lines") or []:
            if isinstance(ln, dict) and isinstance(ln.get("sku"), str):
                out[ln["sku"]] += 1
    return dict(out)


def _build_group(conn: sqlite3.Connection, barcode: str, rows: list[sqlite3.Row], draft_refs: dict[str, int]) -> dict[str, Any]:
    base_unit, factors, packaging = infer_unit_factors(rows)
    is_auto = len({normalize_name(r["name"]) for r in rows}) == 1
    infer_ok = base_unit is not None and factors is not None and all(p["factor"] > 1 for p in packaging)
    canonical = None
    if infer_ok:
        base_rows = [r for r in rows if r["unit"] == base_unit]
        if base_rows:
            def score(r: sqlite3.Row) -> tuple:
                return (
                    1 if int(r["stock"] or 0) > 0 else 0,
                    1 if draft_refs.get(r["sku"], 0) > 0 else 0,
                    1 if r["sale_price_cents"] not in (None, 0) else 0,
                    -len(str(r["sku"])),
                    str(r["sku"]),
                )
            canonical = max(base_rows, key=score)
        else:
            infer_ok = False
    if canonical is None:
        canonical = rows[0]
    canonical_sku = str(canonical["sku"])
    duplicates = [r for r in rows if str(r["sku"]) != canonical_sku]

    block_reason = None
    if not infer_ok:
        block_reason = "无法从规格推断单位换算（例如规格缺少「N个/件」等换算关系）"
    elif len(duplicates) == 0:
        block_reason = "没有可合并的重复行"
    else:
        tables = {
            "bal": _table_exists(conn, "wh_balances"),
            "lines": _table_exists(conn, "wh_lines"),
            "units": _table_exists(conn, "trade_units"),
            "cost": _table_exists(conn, "inv_cost_state"),
            "legacy_docs": _table_exists(conn, "documents"),
        }
        for r in duplicates:
            sku = str(r["sku"])
            if int(r["stock"] or 0) != 0:
                block_reason = f"重复商品 {sku} 还有库存 {int(r['stock'] or 0)}，需先处理库存后再合并"
                break
            if tables["bal"] and conn.execute("SELECT 1 FROM wh_balances WHERE sku = ? LIMIT 1", (sku,)).fetchone():
                block_reason = f"重复商品 {sku} 已有库位库存记录"
                break
            if tables["lines"] and conn.execute("SELECT 1 FROM wh_lines WHERE sku = ? LIMIT 1", (sku,)).fetchone():
                block_reason = f"重复商品 {sku} 已被历史单据引用"
                break
            if tables["units"] and conn.execute("SELECT 1 FROM trade_units WHERE sku = ? LIMIT 1", (sku,)).fetchone():
                block_reason = f"重复商品 {sku} 已维护独立包装单位"
                break
            if tables["legacy_docs"] and conn.execute("SELECT 1 FROM documents WHERE sku = ? LIMIT 1", (sku,)).fetchone():
                block_reason = f"重复商品 {sku} 已被旧版单据引用"
                break
            if tables["cost"]:
                cs = conn.execute("SELECT qty_base, value_micros FROM inv_cost_state WHERE sku = ?", (sku,)).fetchone()
                if cs is not None and (int(cs["qty_base"] or 0) != 0 or int(cs["value_micros"] or 0) != 0):
                    block_reason = f"重复商品 {sku} 已有成本结存，需人工处理成本结转"
                    break
        if block_reason is None and tables["units"]:
            for p in packaging:
                ex = conn.execute("SELECT * FROM trade_units WHERE sku = ? AND unit = ?", (canonical_sku, p["unit"])).fetchone()
                if ex is not None:
                    if not ex["active"]:
                        block_reason = f"主商品 {canonical_sku} 的包装单位「{p['unit']}」已停用"
                        break
                    if int(ex["unit_factor"] or 1) != int(p["factor"]):
                        block_reason = f"主商品 {canonical_sku} 的包装单位「{p['unit']}」已有不同倍率（{ex['unit_factor']} ≠ {p['factor']}）"
                        break

    members = []
    for r in rows:
        members.append({
            "sku": str(r["sku"]), "name": str(r["name"] or ""), "unit": str(r["unit"] or ""),
            "spec": str(r["spec"] or ""), "barcode": str(r["barcode"] or ""),
            "stock": int(r["stock"] or 0),
            "sale_price_cents": r["sale_price_cents"], "purchase_price_cents": r["purchase_price_cents"],
            "is_canonical": str(r["sku"]) == canonical_sku,
            "unit_factor": int(factors.get(str(r["unit"]), 1)) if factors else 1,
        })
    return {
        "barcode": barcode,
        "auto": is_auto,
        "infer_ok": infer_ok,
        "base_unit": base_unit,
        "canonical_sku": canonical_sku,
        "name": str(canonical["name"] or ""),
        "packaging": packaging if infer_ok else [],
        "members": members,
        "mergeable": block_reason is None,
        "block_reason": block_reason,
    }


def analyze_duplicate_groups(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT sku, name, unit, spec, barcode, brand, stock, sale_price_cents, purchase_price_cents FROM products ORDER BY sku"
    ).fetchall()
    by_barcode: dict[str, list[sqlite3.Row]] = collections.defaultdict(list)
    for r in rows:
        bc = str(r["barcode"] or "").strip()
        if bc:
            by_barcode[bc].append(r)
    draft_refs = _draft_references(conn)
    auto_groups: list[dict[str, Any]] = []
    ambiguous_groups: list[dict[str, Any]] = []
    for bc, group_rows in by_barcode.items():
        if len(group_rows) < 2:
            continue
        g = _build_group(conn, bc, group_rows, draft_refs)
        if g["auto"]:
            auto_groups.append(g)
        else:
            ambiguous_groups.append(g)
    auto_groups.sort(key=lambda g: (-len(g["members"]), g["barcode"]))
    ambiguous_groups.sort(key=lambda g: (-len(g["members"]), g["barcode"]))
    removed_auto = sum(len(g["members"]) - 1 for g in auto_groups if g["mergeable"])
    removed_amb = sum(len(g["members"]) - 1 for g in ambiguous_groups if g["mergeable"])
    return {
        "summary": {
            "auto_groups": len(auto_groups),
            "auto_mergeable_groups": sum(1 for g in auto_groups if g["mergeable"]),
            "auto_products": sum(len(g["members"]) for g in auto_groups),
            "auto_will_remove": removed_auto,
            "ambiguous_groups": len(ambiguous_groups),
            "ambiguous_products": sum(len(g["members"]) for g in ambiguous_groups),
            "ambiguous_mergeable_groups": sum(1 for g in ambiguous_groups if g["mergeable"]),
            "ambiguous_will_remove": removed_amb,
        },
        "auto_groups": auto_groups,
        "ambiguous_groups": ambiguous_groups,
    }


def _replace_skus_in_payload(obj: Any, mapping: dict[str, str]) -> bool:
    changed = False
    if isinstance(obj, list):
        for item in obj:
            changed = _replace_skus_in_payload(item, mapping) or changed
    elif isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k == "sku" and isinstance(v, str) and v in mapping:
                obj[k] = mapping[v]
                changed = True
            else:
                changed = _replace_skus_in_payload(v, mapping) or changed
    return changed


def _merge_one_group(conn: sqlite3.Connection, group: dict[str, Any], now: str) -> dict[str, int]:
    canonical_sku = group["canonical_sku"]
    canonical = conn.execute("SELECT * FROM products WHERE sku = ?", (canonical_sku,)).fetchone()
    if canonical is None:
        raise BizError("PRODUCT_NOT_FOUND", f"主商品不存在：{canonical_sku}")
    old_skus = [m["sku"] for m in group["members"] if m["sku"] != canonical_sku]
    if not old_skus:
        return {"removed": 0, "packaging_added": 0, "aliases": 0, "drafts_updated": 0}

    # 补齐主商品缺失的档案字段
    fill_fields = (
        "brand_id", "brand", "brand_source", "category", "subcategory", "spec", "barcode",
        "purchase_price_cents", "sale_price_cents", "sale_price2_cents", "min_sale_price_cents",
        "classification_source",
    )
    updates: dict[str, Any] = {}
    max_low = int(canonical["low_stock"] or 0)
    for old in old_skus:
        dup = conn.execute("SELECT * FROM products WHERE sku = ?", (old,)).fetchone()
        if dup is None:
            continue
        max_low = max(max_low, int(dup["low_stock"] or 0))
        for f in fill_fields:
            if f in canonical.keys() and f in dup.keys():
                if canonical[f] in (None, "") and dup[f] not in (None, ""):
                    updates[f] = dup[f]
    if max_low != int(canonical["low_stock"] or 0):
        updates["low_stock"] = max_low

    # 写入包装单位（不写 barcode，避免与商品条码/其它包装冲突）
    packaging_added = 0
    for p in group.get("packaging") or []:
        unit = str(p["unit"])
        factor = int(p["factor"])
        ex = conn.execute("SELECT 1 FROM trade_units WHERE sku = ? AND unit = ?", (canonical_sku, unit)).fetchone()
        if ex is not None:
            continue
        conn.execute(
            "INSERT INTO trade_units (sku, unit, unit_factor, barcode, purchase_default, sale_default, active, is_base, revision, created_at, updated_at) "
            "VALUES (?, ?, ?, NULL, 0, 0, 1, 0, 1, ?, ?)",
            (canonical_sku, unit, factor, now, now),
        )
        packaging_added += 1

    # 更新草稿中的旧 SKU 引用
    mapping = {old: canonical_sku for old in old_skus}
    drafts_updated = 0
    try:
        drafts = conn.execute("SELECT id, payload_json FROM doc_drafts WHERE status IN ('draft','posting')").fetchall()
    except sqlite3.Error:
        drafts = []
    for d in drafts:
        try:
            payload = json.loads(d["payload_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if _replace_skus_in_payload(payload, mapping):
            conn.execute(
                "UPDATE doc_drafts SET payload_json = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False), now, d["id"]),
            )
            drafts_updated += 1

    # 旧 SKU 别名
    member_by_sku = {m["sku"]: m for m in group["members"]}
    for old in old_skus:
        m = member_by_sku.get(old, {})
        conn.execute(
            "INSERT OR REPLACE INTO product_sku_aliases (old_sku, new_sku, name, unit, unit_factor, barcode, merged_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (old, canonical_sku, m.get("name") or "", m.get("unit") or "", int(m.get("unit_factor") or 1),
             group.get("barcode") or m.get("barcode") or "", now),
        )
        if _table_exists(conn, "inv_cost_state"):
            conn.execute("DELETE FROM inv_cost_state WHERE sku = ?", (old,))
        conn.execute("DELETE FROM products WHERE sku = ?", (old,))

    updates["catalog_revision"] = int(canonical["catalog_revision"] or 1) + 1
    updates["updated_at"] = now
    sets = ", ".join(f"{k} = ?" for k in updates)
    conn.execute(f"UPDATE products SET {sets} WHERE sku = ?", (*updates.values(), canonical_sku))
    return {"removed": len(old_skus), "packaging_added": packaging_added, "aliases": len(old_skus), "drafts_updated": drafts_updated}


def merge_duplicate_products_data(conn: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    barcodes = args.get("barcodes")
    include_ambiguous = bool(args.get("include_ambiguous", False))
    barcode_filter = None
    if barcodes is not None:
        if not isinstance(barcodes, list) or not 1 <= len(barcodes) <= 500:
            raise BizError("INVALID_ARGUMENT", "barcodes 必须是包含 1 至 500 个条码的数组")
        barcode_filter = {str(_clean_text(b, "barcodes[]", 64)).strip() for b in barcodes}
    analysis = analyze_duplicate_groups(conn)
    candidates = list(analysis["auto_groups"]) + (list(analysis["ambiguous_groups"]) if include_ambiguous else [])
    if barcode_filter is not None:
        candidates = [g for g in candidates if g["barcode"] in barcode_filter]
    now = _now_iso()
    merged_groups = 0
    removed = 0
    packaging_added = 0
    aliases = 0
    drafts_updated = 0
    skipped: list[dict[str, Any]] = []
    for g in candidates:
        if not g["mergeable"]:
            skipped.append({"barcode": g["barcode"], "canonical_sku": g["canonical_sku"], "reason": g["block_reason"]})
            continue
        try:
            res = _merge_one_group(conn, g, now)
        except BizError as exc:
            skipped.append({"barcode": g["barcode"], "canonical_sku": g["canonical_sku"], "reason": exc.message})
            continue
        merged_groups += 1
        removed += res["removed"]
        packaging_added += res["packaging_added"]
        aliases += res["aliases"]
        drafts_updated += res["drafts_updated"]
    after = analyze_duplicate_groups(conn)
    return {
        "merged_groups": merged_groups, "removed_products": removed,
        "packaging_units_added": packaging_added, "aliases_created": aliases,
        "drafts_updated": drafts_updated, "skipped": skipped[:200],
        "remaining": after["summary"],
    }


def merge_single_group_data(conn: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    barcode = str(_clean_text(args.get("barcode"), "barcode", 64)).strip()
    analysis = analyze_duplicate_groups(conn)
    group = next((g for g in analysis["auto_groups"] + analysis["ambiguous_groups"] if g["barcode"] == barcode), None)
    if group is None:
        raise BizError("DUPLICATE_GROUP_NOT_FOUND", f"未找到条码为 {barcode} 的重复商品组")
    if not group["mergeable"]:
        raise BizError("MERGE_BLOCKED", group["block_reason"] or "该组重复商品当前不能合并")
    now = _now_iso()
    res = _merge_one_group(conn, group, now)
    after = analyze_duplicate_groups(conn)
    return {"barcode": barcode, "canonical_sku": group["canonical_sku"], **res, "remaining": after["summary"]}

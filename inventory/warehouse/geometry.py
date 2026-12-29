"""2D/3D-shared warehouse layout geometry contract (mm, degrees, bottom-center anchor).

World transform: x/y of a child are offsets relative to its parent's bottom-center
anchor, rotated by the parent's accumulated world rotation around Z (CCW from above).
World rotation_z is the sum of rotation_z along the ancestor chain.
"""

from __future__ import annotations

import math
from typing import Any


def _rot(x: float, y: float, deg: float) -> tuple[float, float]:
    if not deg:
        return x, y
    r = math.radians(deg % 360.0)
    c, s = math.cos(r), math.sin(r)
    return (x * c - y * s, x * s + y * c)


def compute_world_locations(locations: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Given candidate location dicts (id, parent_id, x, y, z, width, depth, height, rotation_z),
    return {id: {'x','y','z','rotation_z','corners'}} in world coordinates.
    """
    by_id = {loc["id"]: loc for loc in locations}
    cache: dict[str, dict[str, Any]] = {}

    def resolve(lid: str, stack: set[str]) -> dict[str, Any]:
        if lid in cache:
            return cache[lid]
        if lid in stack:
            raise ValueError(f"库位父子关系存在循环：{lid}")
        stack.add(lid)
        loc = by_id[lid]
        px, py, pz, prot = 0.0, 0.0, 0.0, 0.0
        pid = loc.get("parent_id")
        if pid:
            if pid not in by_id:
                raise ValueError(f"父级库位不存在：{pid}（子级 {lid}）")
            parent = resolve(pid, stack)
            px, py, pz, prot = parent["x"], parent["y"], parent["z"], parent["rotation_z"]
        dx, dy = _rot(float(loc.get("x", 0)), float(loc.get("y", 0)), prot)
        wx = px + dx
        wy = py + dy
        wz = pz + float(loc.get("z", 0))
        wrot = prot + float(loc.get("rotation_z", 0))
        hw = float(loc.get("width", 0)) / 2.0
        hd = float(loc.get("depth", 0)) / 2.0
        corners = []
        for cx, cy in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)):
            ox, oy = _rot(cx, cy, wrot)
            corners.append((wx + ox, wy + oy))
        info = {"x": wx, "y": wy, "z": wz, "rotation_z": wrot, "corners": corners}
        cache[lid] = info
        stack.discard(lid)
        return info

    for lid in by_id:
        resolve(lid, set())
    return cache


def _point_in_obb(px: float, py: float, rect: dict[str, Any]) -> bool:
    # corners order: (-hw,-hd), (hw,-hd), (hw,hd), (-hw,hd)
    c = rect["corners"]
    cross_signs = []
    for i in range(4):
        x1, y1 = c[i]
        x2, y2 = c[(i + 1) % 4]
        cross = (x2 - x1) * (py - y1) - (y2 - y1) * (px - x1)
        cross_signs.append(cross)
    eps = 1e-4
    return (all(v >= -eps for v in cross_signs)) or (all(v <= eps for v in cross_signs))


def _obbs_overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    eps = 1e-4
    axes = []
    for rect in (a, b):
        c = rect["corners"]
        for i in (0, 1):
            dx, dy = c[i + 1][0] - c[i][0], c[i + 1][1] - c[i][1]
            length = math.hypot(dx, dy)
            if length > 0:
                axes.append((-dy / length, dx / length))
    for ax, ay in axes:
        pa = [cx * ax + cy * ay for cx, cy in a["corners"]]
        pb = [cx * ax + cy * ay for cx, cy in b["corners"]]
        if max(pa) - min(pb) <= eps or max(pb) - min(pa) <= eps:
            return False
    return True


def _is_ancestor(ancestor_id: str, child_id: str, by_id: dict[str, dict[str, Any]]) -> bool:
    cur = by_id[child_id].get("parent_id")
    seen = set()
    while cur:
        if cur == ancestor_id:
            return True
        if cur in seen or cur not in by_id:
            return False
        seen.add(cur)
        cur = by_id[cur].get("parent_id")
    return False


def validate_layout_geometry(
    warehouse: dict[str, Any],
    locations: list[dict[str, Any]],
    *,
    active_by_default: bool = True,
) -> dict[str, dict[str, Any]]:
    """Validate boundary, cycles, cross-warehouse parents, parent containment and overlaps.

    Returns world coordinate map on success; raises ValueError with details on failure.
    """
    ww, wd, wh = float(warehouse["width"]), float(warehouse["depth"]), float(warehouse["height"])
    by_id = {loc["id"]: loc for loc in locations}

    # Check cycles first (ValueError from compute_world_locations on cycle or missing parent).
    for loc in locations:
        pid = loc.get("parent_id")
        if pid and pid not in by_id:
            raise ValueError(f"库位 {loc['code']} 的父级 {pid} 不存在或已被删除")
    world = compute_world_locations(locations)
    # Keep archived nodes for history and cycle checks, not as physical obstacles.
    locations = [loc for loc in locations if loc.get('active', active_by_default)]

    eps = 1e-4
    errors: list[dict[str, Any]] = []
    for loc in locations:
        lid = loc["id"]
        w = world[lid]
        if loc.get("width", 0) <= 0 or loc.get("depth", 0) <= 0 or loc.get("height", 0) <= 0:
            errors.append({"id": lid, "code": loc["code"], "field": "width", "message": "长宽高的尺寸必须为正数"})
            continue
        if loc.get("rotation_x", 0) != 0 or loc.get("rotation_y", 0) != 0:
            errors.append({"id": lid, "code": loc["code"], "field": "rotation_x", "message": "rotation_x/rotation_y 固定为 0"})
        if w["z"] < -eps or w["z"] + loc["height"] > wh + eps:
            errors.append({"id": lid, "code": loc["code"], "field": "z", "message": f"高度超出仓库范围（{w['z']:.1f}~{w['z'] + loc['height']:.1f} mm）"})
        for cx, cy in w["corners"]:
            if cx < -eps or cx > ww + eps or cy < -eps or cy > wd + eps:
                errors.append({"id": lid, "code": loc["code"], "field": "x", "message": f"对象超出仓库边界（角点 {cx:.1f}, {cy:.1f} mm）"})
                break
        pid = loc.get("parent_id")
        if pid and pid in by_id and pid != lid:
            parent = by_id[pid]
            # Parent containment: all child corners inside parent OBB and vertical span within parent.
            if parent["object_type"] not in ("zone", "shelf"):
                raise ValueError(f"{parent['code']} 不是分区或货架，不能作为父级")
            if any(not _point_in_obb(cx, cy, world[pid]) for cx, cy in w["corners"]):
                errors.append({"id": lid, "field": "parent_id", "message": f"子级 {loc['code']} 超出父级 {parent['code']} 平面范围"})
            if parent["object_type"] == "shelf" and (loc["z"] < 0 or loc["z"] + loc["height"] > parent["height"]):
                errors.append({"id": lid, "field": "z", "message": f"子级 {loc['code']} 高度超出父级 {parent['code']}"})

    # Solid overlap checks between non-ancestor/descendant pairs.
    n = len(locations)
    for i in range(n):
        a = locations[i]
        if a.get("object_type") in ("zone",):
            continue
        wa = world[a["id"]]
        for j in range(i + 1, n):
            b = locations[j]
            if b.get("object_type") in ("zone",):
                continue
            if _is_ancestor(a["id"], b["id"], by_id) or _is_ancestor(b["id"], a["id"], by_id):
                continue
            wb = world[b["id"]]
            # Vertical intervals must strictly overlap to collide (touching heights OK).
            if wa["z"] >= wb["z"] + b["height"] - eps or wb["z"] >= wa["z"] + a["height"] - eps:
                continue
            if _obbs_overlap(wa, wb):
                errors.append({
                    "id": b["id"],
                    "code": b["code"],
                    "other_id": a["id"],
                    "other_code": a["code"],
                    "field": "x",
                    "message": f"库位 {b['code']} 与 {a['code']} 发生空间重叠",
                })

    if errors:
        raise ValueError(f"布局几何校验未通过（{len(errors)} 处）：" + errors[0]["message"])
    return world


def local_to_world_offset(loc: dict[str, Any], parent_world: dict[str, Any]) -> tuple[float, float, float]:
    dx, dy = _rot(float(loc.get("x", 0)), float(loc.get("y", 0)), parent_world["rotation_z"])
    return parent_world["x"] + dx, parent_world["y"] + dy, parent_world["z"] + float(loc.get("z", 0))


def world_to_local_offset(wx: float, wy: float, wz: float, parent_world: dict[str, Any] | None) -> tuple[float, float, float]:
    if parent_world is None:
        return wx, wy, wz
    dx, dy = _rot(wx - parent_world["x"], wy - parent_world["y"], -parent_world["rotation_z"])
    return dx, dy, wz - parent_world["z"]

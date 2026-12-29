"""SQLite persistence & business rules for templates, defaults and calibration profiles."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from inventory.store import utc_now_iso
from inventory.warehouse.common import BizError, _int_in_range, _clean_text

from .fields import KINDS, PAPER_PRESETS, build_builtin_templates, sample_payload
from .payload import normalize_document, redacted_summary
from .validator import IMAGE_RE, compute_overflows, require_valid_template, validate_template

BUILTIN_PREFIX = "bt-"
MAX_OFFSET_MM = 100.0


def _new_id(prefix: str = "pt") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _paper_type_for(definition: dict[str, Any]) -> str:
    p = definition.get("paper") or {}
    pt = p.get("paper_type")
    if isinstance(pt, str) and pt:
        # Verify dimensions roughly match preset when it is a preset name.
        if pt in PAPER_PRESETS:
            pw, ph = PAPER_PRESETS[pt]
            w, h = float(p.get("width_mm", pw)), float(p.get("height_mm", ph))
            if (abs(w - pw) < 1.5 and abs(h - ph) < 2.0) or (abs(w - ph) < 1.5 and abs(h - pw) < 2.0):
                return pt
        elif re.fullmatch(r"[A-Za-z0-9_\-x×\.]{1,40}", pt):
            return pt
    w = round(float(p.get("width_mm", 210)), 1)
    h = round(float(p.get("height_mm", 297)), 1)
    return f"CUSTOM-{w}x{h}"


def _copy_label_for(definition: dict[str, Any], fallback: str = "") -> str:
    p = definition.get("paper") or {}
    cl = definition.get("copy_label", p.get("copy_label", fallback))
    return str(cl or "")[:40]


def _version_payload(definition: dict[str, Any], name: str, kind: str, paper_type: str, copy_label: str) -> dict[str, Any]:
    clean = dict(definition)
    clean["name"] = name
    clean["kind"] = kind
    clean["schema_version"] = 1
    paper = dict(clean.get("paper") or {})
    paper["paper_type"] = paper_type
    paper["copy_label"] = copy_label
    clean["paper"] = paper
    clean["paper_type"] = paper_type
    clean["copy_label"] = copy_label
    return clean


def ensure_builtin_seed(conn) -> None:
    """Insert or refresh builtin templates idempotently on the caller's connection (no commit).

    Builtin rows are read-only in the app, so the code definition is their source of truth: when
    it changes, a new version row is written and the template points at it. The archive flag and
    default-template references are left alone. Only reachable through install(), which the host
    runs when the module VERSION changes — so bump VERSION whenever a builtin changes.
    """
    now = utc_now_iso()
    for bt in build_builtin_templates():
        bid = bt["id"]
        defn = {
            "schema_version": 1, "name": bt["name"], "kind": bt["kind"],
            "paper": bt["paper"], "elements": bt["elements"],
            "paper_type": bt["paper_type"], "copy_label": bt["copy_label"],
        }
        defn_json = json.dumps(defn, ensure_ascii=False, sort_keys=True)
        row = conn.execute("SELECT revision, latest_version_id FROM print_templates WHERE id = ?", (bid,)).fetchone()
        if row is None:
            vid = f"{bid}-v1"
            conn.execute(
                "INSERT INTO print_templates (id, name, kind, paper_type, copy_label, is_builtin, archived, revision, latest_version_id, created_at, updated_at) "
                "VALUES (?,?,?,?,?,1,0,1,?,?,?)",
                (bid, bt["name"], bt["kind"], bt["paper_type"], bt["copy_label"], vid, now, now),
            )
            conn.execute(
                "INSERT INTO print_template_versions (id, template_id, revision, schema_version, definition_json, created_at, note) "
                "VALUES (?,?,?,?,?,?,?)",
                (vid, bid, 1, 1, defn_json, now, "内置模板"),
            )
            continue
        current = conn.execute("SELECT definition_json FROM print_template_versions WHERE id = ?", (row[1],)).fetchone()
        if current is not None and current[0] == defn_json:
            continue
        new_rev = int(row[0]) + 1
        vid = f"{bid}-v{new_rev}"
        conn.execute(
            "INSERT INTO print_template_versions (id, template_id, revision, schema_version, definition_json, created_at, note) "
            "VALUES (?,?,?,?,?,?,?)",
            (vid, bid, new_rev, 1, defn_json, now, "内置模板更新"),
        )
        conn.execute(
            "UPDATE print_templates SET name = ?, kind = ?, paper_type = ?, copy_label = ?, latest_version_id = ?, revision = ?, updated_at = ? WHERE id = ?",
            (bt["name"], bt["kind"], bt["paper_type"], bt["copy_label"], vid, new_rev, now, bid),
        )


def _load_row(conn, template_id: str):
    row = conn.execute("SELECT * FROM print_templates WHERE id = ?", (template_id,)).fetchone()
    if row is None:
        raise BizError("TEMPLATE_NOT_FOUND", f"未找到打印模板：{template_id}", {"id": template_id})
    return row


def _load_version_def(conn, row, revision: int | None = None) -> tuple[int, dict[str, Any]]:
    rev = revision if revision is not None else int(row["revision"])
    vr = conn.execute(
        "SELECT definition_json, revision FROM print_template_versions WHERE template_id = ? AND revision = ?",
        (row["id"], rev),
    ).fetchone()
    if vr is None:
        raise BizError("TEMPLATE_VERSION_NOT_FOUND", f"模板 {row['name']} 不存在版本 {rev}", {"id": row["id"], "revision": rev})
    return int(vr["revision"]), json.loads(vr["definition_json"])


def _row_summary(conn, row, include_template: bool = True, revision: int | None = None) -> dict[str, Any]:
    rev, defn = _load_version_def(conn, row, revision)
    defaults = [dict(r) for r in conn.execute("SELECT * FROM print_defaults WHERE template_id = ?", (row["id"],)).fetchall()]
    out = {
        "id": row["id"], "name": row["name"], "kind": row["kind"],
        "paper_type": row["paper_type"], "copy_label": row["copy_label"],
        "width_mm": defn["paper"]["width_mm"], "height_mm": defn["paper"]["height_mm"],
        "is_builtin": bool(row["is_builtin"]), "archived": bool(row["archived"]),
        "revision": int(row["revision"]), "version_revision": rev,
        "latest_version_id": row["latest_version_id"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "element_count": len(defn.get("elements") or []),
        "default_scopes": defaults,
    }
    if include_template:
        out["template"] = defn
    return out


def _check_paper_compat(template_row, paper_type: str | None) -> None:
    if paper_type and template_row["paper_type"] != paper_type:
        raise BizError(
            "TEMPLATE_PAPER_MISMATCH",
            f"模板「{template_row['name']}」纸型为 {template_row['paper_type']}，与目标纸型 {paper_type} 不兼容",
            {"template_paper_type": template_row["paper_type"], "paper_type": paper_type},
        )


# ---------------------------------------------------------------------------
# Read operations
# ---------------------------------------------------------------------------

def list_templates_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    clauses = ["archived = 0"]
    bind: list[Any] = []
    if args.get("include_archived"):
        clauses = ["1=1"]
    kind = args.get("kind")
    if kind:
        if kind not in KINDS:
            raise BizError("INVALID_ARGUMENT", f"单据类型 kind 非法：{kind}")
        clauses.append("kind = ?")
        bind.append(kind)
    pt = args.get("paper_type")
    if pt:
        clauses.append("paper_type = ?")
        bind.append(str(pt)[:40])
    sql = "SELECT * FROM print_templates WHERE " + " AND ".join(clauses) + " ORDER BY is_builtin DESC, updated_at DESC, name ASC"
    rows = conn.execute(sql, bind).fetchall()
    q = str(args.get("query") or "").strip().lower()
    summaries = []
    for r in rows:
        item = _row_summary(conn, r, include_template=True)
        if q and q not in item["name"].lower() and q not in item["id"].lower():
            continue
        summaries.append(item)
    defaults = [dict(r) for r in conn.execute("SELECT * FROM print_defaults ORDER BY scope_key").fetchall()]
    return {"items": summaries, "defaults": defaults, "total": len(summaries)}


def get_template_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    tid = _clean_text(args.get("id"), "id", 80)
    row = _load_row(conn, tid)
    rev_arg = args.get("revision")
    if rev_arg is not None:
        _int_in_range(rev_arg, "revision", 1, 1000000)
    item = _row_summary(conn, row, include_template=True, revision=rev_arg)
    versions = [
        {"id": v["id"], "revision": v["revision"], "created_at": v["created_at"], "note": v["note"], "schema_version": v["schema_version"]}
        for v in conn.execute("SELECT * FROM print_template_versions WHERE template_id = ? ORDER BY revision DESC", (tid,)).fetchall()
    ]
    return {"item": item, "versions": versions, "is_builtin": bool(row["is_builtin"])}


def resolve_default_template(conn, args: dict[str, Any]) -> dict[str, Any]:
    kind = args.get("kind")
    if kind not in KINDS:
        raise BizError("INVALID_ARGUMENT", f"单据类型 kind 非法：{kind}")
    paper_type = str(args.get("paper_type") or "A4")
    copy_label = str(args.get("copy_label") or "")
    partner_id = str(args.get("partner_id") or "") if args.get("partner_id") is not None else ""

    # 1. Explicit template_id (never overridden by defaults)
    explicit_id = args.get("template_id")
    if explicit_id:
        row = _load_row(conn, str(explicit_id))
        if row["archived"]:
            raise BizError("TEMPLATE_ARCHIVED", f"模板「{row['name']}」已归档，请选择其他模板或取消归档", {"id": row["id"]})
        if row["kind"] != kind:
            raise BizError("TEMPLATE_KIND_MISMATCH", f"模板「{row['name']}」适用于 {row['kind']}，不能用于 {kind}", {"id": row["id"], "kind": row["kind"]})
        _check_paper_compat(row, paper_type)
        item = _row_summary(conn, row, include_template=True)
        return {"template_id": row["id"], "source": "explicit", "item": item}

    candidates = []
    if partner_id:
        candidates.append(("partner", f"{kind}|{paper_type}|{copy_label}|{partner_id}"))
        if copy_label:
            candidates.append(("partner", f"{kind}|{paper_type}||{partner_id}"))
    candidates.append(("type_paper_copy", f"{kind}|{paper_type}|{copy_label}|"))
    if copy_label:
        candidates.append(("type_paper", f"{kind}|{paper_type}||"))
    candidates.append(("type_default", f"{kind}|||"))

    for source, skey in candidates:
        d = conn.execute("SELECT * FROM print_defaults WHERE scope_key = ?", (skey,)).fetchone()
        if d:
            row = conn.execute("SELECT * FROM print_templates WHERE id = ? AND archived = 0", (d["template_id"],)).fetchone()
            if row and row["kind"] == kind and row["paper_type"] == paper_type:
                return {"template_id": row["id"], "source": source, "item": _row_summary(conn, row, True)}

    # Operator-set default for this kind + paper type (any copy_label scope saved from the UI).
    any_copy = conn.execute(
        "SELECT * FROM print_defaults WHERE kind = ? AND paper_type = ? AND partner_id = '' "
        "ORDER BY CASE WHEN copy_label = '' THEN 0 ELSE 1 END, updated_at DESC LIMIT 1",
        (kind, paper_type),
    ).fetchone()
    if any_copy:
        row = conn.execute("SELECT * FROM print_templates WHERE id = ? AND archived = 0", (any_copy["template_id"],)).fetchone()
        if row and row["kind"] == kind and row["paper_type"] == paper_type:
            return {"template_id": row["id"], "source": "type_paper_anycopy", "item": _row_summary(conn, row, True)}

    # Fallback builtin: exact kind + paper_type first, else first builtin of that kind.
    brow = conn.execute(
        "SELECT * FROM print_templates WHERE is_builtin = 1 AND kind = ? AND paper_type = ? ORDER BY id LIMIT 1",
        (kind, paper_type),
    ).fetchone()
    if brow is None:
        brow = conn.execute(
            "SELECT * FROM print_templates WHERE is_builtin = 1 AND kind = ? ORDER BY CASE WHEN id LIKE '%a4%' THEN 0 ELSE 1 END, id LIMIT 1",
            (kind,),
        ).fetchone()
    if brow is None:
        raise BizError("NO_BUILTIN_TEMPLATE", f"没有找到 {kind} 的可用模板")
    return {
        "template_id": brow["id"],
        "source": "builtin_fallback",
        "paper_fallback": brow["paper_type"] != paper_type,
        "item": _row_summary(conn, brow, True),
    }


# ---------------------------------------------------------------------------
# Write operations (called inside service._write_op -> run(conn))
# ---------------------------------------------------------------------------

def save_template_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    tid = args.get("id")
    save_as_copy = bool(args.get("save_as_copy", False))
    now = utc_now_iso()

    raw_def = args.get("template") or args.get("definition")
    if raw_def is None:
        # Allow direct definition fields at top-level.
        keys = {k: args[k] for k in ("schema_version", "name", "kind", "paper", "elements", "paper_type", "copy_label") if k in args}
        raw_def = keys
    elif not isinstance(raw_def, dict):
        raise BizError("INVALID_TEMPLATE", "template 必须是模板 JSON 对象")
    else:
        raw_def = dict(raw_def)

    # Duplicate / edit base: if copying from builtin or another template via copy_of / from_id
    copy_of = args.get("copy_of")
    if raw_def.get("elements") is None and copy_of:
        src = _load_row(conn, str(copy_of))
        _, raw_def = _load_version_def(conn, src)

    name_arg = args.get("name")
    if isinstance(name_arg, str) and name_arg.strip():
        raw_def["name"] = name_arg.strip()
    elif not raw_def.get("name") and copy_of:
        src = _load_row(conn, str(copy_of))
        raw_def["name"] = src["name"] + "（副本）"
    elif not raw_def.get("name"):
        raw_def["name"] = "未命名模板"

    if raw_def.get("copy_label") is not None and "paper" in raw_def and isinstance(raw_def["paper"], dict):
        raw_def["paper"]["copy_label"] = str(raw_def["copy_label"])
    if raw_def.get("paper_type") and isinstance(raw_def.get("paper"), dict):
        raw_def["paper"]["paper_type"] = str(raw_def["paper_type"])

    clean = require_valid_template(raw_def)
    kind = clean["kind"]
    paper_type = _paper_type_for(clean)
    copy_label = _copy_label_for(clean, str(args.get("copy_label") or ""))
    clean = _version_payload(clean, clean["name"], kind, paper_type, copy_label)

    existing = None
    if tid and not save_as_copy:
        tid_str = str(tid)
        row = conn.execute("SELECT * FROM print_templates WHERE id = ?", (tid_str,)).fetchone()
        if row is not None:
            if row["is_builtin"]:
                raise BizError("BUILTIN_READONLY", f"内置模板「{row['name']}」为只读，请使用「另存为」保存副本", {"id": tid_str})
            expected = args.get("expected_revision")
            if expected is None:
                raise BizError("EXPECTED_REVISION_REQUIRED", "修改已有模板必须提供 expected_revision")
            _int_in_range(expected, "expected_revision", 1, 1000000)
            if int(row["revision"]) != int(expected):
                raise BizError(
                    "REVISION_CONFLICT",
                    f"模板「{row['name']}」已被其他保存更新（当前版本 {row['revision']}，你编辑的是 {expected}）。请加载最新版本或另存为副本。",
                    {"id": tid_str, "current_revision": int(row["revision"]), "expected_revision": int(expected), "updated_at": row["updated_at"]},
                )
            existing = row

    if existing is not None:
        new_rev = int(existing["revision"]) + 1
        vid = f"{existing['id']}-r{new_rev}-{uuid.uuid4().hex[:6]}"
        defn_json = json.dumps(clean, ensure_ascii=False)
        conn.execute(
            "INSERT INTO print_template_versions (id, template_id, revision, schema_version, definition_json, created_at, note) "
            "VALUES (?,?,?,?,?,?,?)",
            (vid, existing["id"], new_rev, 1, defn_json, now, str(args.get("note") or "")[:200]),
        )
        conn.execute(
            "UPDATE print_templates SET name=?, kind=?, paper_type=?, copy_label=?, archived=0, revision=?, latest_version_id=?, updated_at=? WHERE id=?",
            (clean["name"], kind, paper_type, copy_label, new_rev, vid, now, existing["id"]),
        )
        saved_row = _load_row(conn, existing["id"])
    else:
        new_id = _new_id("pt")
        new_rev = 1
        vid = f"{new_id}-r1"
        clean["id"] = new_id
        defn_json = json.dumps(clean, ensure_ascii=False)
        conn.execute(
            "INSERT INTO print_templates (id, name, kind, paper_type, copy_label, is_builtin, archived, revision, latest_version_id, created_at, updated_at) "
            "VALUES (?,?,?,?,?,0,0,1,?,?,?)",
            (new_id, clean["name"], kind, paper_type, copy_label, vid, now, now),
        )
        conn.execute(
            "INSERT INTO print_template_versions (id, template_id, revision, schema_version, definition_json, created_at, note) "
            "VALUES (?,?,?,?,?,?,?)",
            (vid, new_id, 1, 1, defn_json, now, str(args.get("note") or ("另存副本" if copy_of or tid else "新建模板"))[:200]),
        )
        saved_row = _load_row(conn, new_id)

    # Optional default assignment (partner_id only if explicitly provided and non-empty).
    set_default = args.get("set_default")
    default_scopes: list[str] = []
    if set_default or isinstance(set_default, dict):
        spec_d = set_default if isinstance(set_default, dict) else {}
        d_copy = str(spec_d.get("copy_label", copy_label))
        d_partner = str(spec_d.get("partner_id") or args.get("partner_id") or "")
        if spec_d.get("paper_type") and str(spec_d["paper_type"]) != paper_type:
            raise BizError("TEMPLATE_PAPER_MISMATCH", "设为默认时的纸型与模板纸型不一致")
        res = set_default_data(conn, {
            "template_id": saved_row["id"], "kind": kind, "paper_type": paper_type,
            "copy_label": d_copy, "partner_id": d_partner,
        })
        default_scopes.append(res["scope_key"])

    item = _row_summary(conn, saved_row, include_template=True)
    return {"item": item, "default_scopes": default_scopes}


def set_default_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    tid = _clean_text(args.get("template_id"), "template_id", 80)
    row = _load_row(conn, tid)
    if row["archived"]:
        raise BizError("TEMPLATE_ARCHIVED", "已归档模板不能设为默认")
    kind = str(args.get("kind") or row["kind"])
    if kind != row["kind"]:
        raise BizError("TEMPLATE_KIND_MISMATCH", f"模板类型为 {row['kind']}，不能设为 {kind} 的默认模板")
    pt = str(args.get("paper_type") or row["paper_type"])
    if pt != row["paper_type"]:
        raise BizError("TEMPLATE_PAPER_MISMATCH", f"默认范围纸型 {pt} 必须与模板纸型 {row['paper_type']} 一致")
    copy_label = str(args.get("copy_label") if args.get("copy_label") is not None else row["copy_label"])[:40]
    partner_id = str(args.get("partner_id") or "")[:64]

    if args.get("clear"):
        if partner_id:
            # Clear partner default only
            scope = f"{kind}|{pt}|{copy_label}|{partner_id}"
            conn.execute("DELETE FROM print_defaults WHERE scope_key = ?", (scope,))
            return {"cleared": scope}
        scope = f"{kind}|{pt}|{copy_label}|"
        conn.execute("DELETE FROM print_defaults WHERE scope_key = ?", (scope,))
        return {"cleared": scope}

    scope_key = f"{kind}|{pt}|{copy_label}|{partner_id}"
    now = utc_now_iso()
    # Single active default per scope_key guaranteed by PK upsert.
    conn.execute(
        "INSERT INTO print_defaults (scope_key, kind, paper_type, copy_label, partner_id, template_id, updated_at) "
        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(scope_key) DO UPDATE SET template_id=excluded.template_id, updated_at=excluded.updated_at",
        (scope_key, kind, pt, copy_label, partner_id, tid, now),
    )
    return {"scope_key": scope_key, "template_id": tid}


def archive_template_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    tid = _clean_text(args.get("id"), "id", 80)
    row = _load_row(conn, tid)
    archive = bool(args.get("archived", True))
    if not archive:
        conn.execute("UPDATE print_templates SET archived = 0, updated_at = ? WHERE id = ?", (utc_now_iso(), tid))
        return {"item": _row_summary(conn, _load_row(conn, tid))}

    if row["is_builtin"]:
        raise BizError("BUILTIN_READONLY", "内置模板不可归档（它是默认兜底模板）")

    defaults = conn.execute("SELECT * FROM print_defaults WHERE template_id = ?", (tid,)).fetchall()
    replacement_id = args.get("replacement_id")
    fallback_builtin = bool(args.get("fallback_builtin", False))
    if defaults and not replacement_id and not fallback_builtin:
        raise BizError(
            "DEFAULT_NEEDS_FALLBACK",
            f"模板「{row['name']}」是 {len(defaults)} 个范围的默认模板。归档前请指定替代模板（replacement_id）或选择回退内置模板（fallback_builtin=true）。",
            {"default_count": len(defaults), "scopes": [d["scope_key"] for d in defaults]},
        )

    now = utc_now_iso()
    if replacement_id:
        rrow = _load_row(conn, str(replacement_id))
        if rrow["archived"] or rrow["id"] == tid:
            raise BizError("INVALID_ARGUMENT", "替代模板不可用或不能是被归档模板本身")
        if rrow["kind"] != row["kind"] or rrow["paper_type"] != row["paper_type"]:
            raise BizError("TEMPLATE_PAPER_MISMATCH", "替代模板的单据类型和纸型必须与被归档模板一致")
        for d in defaults:
            # Preserve partner-specific scope only if valid; move default to replacement.
            skey = f"{d['kind']}|{d['paper_type']}|{d['copy_label']}|{d['partner_id']}"
            conn.execute(
                "INSERT INTO print_defaults (scope_key, kind, paper_type, copy_label, partner_id, template_id, updated_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(scope_key) DO UPDATE SET template_id=excluded.template_id, updated_at=excluded.updated_at",
                (skey, d["kind"], d["paper_type"], d["copy_label"], d["partner_id"], rrow["id"], now),
            )
    else:
        for d in defaults:
            # Fall back to builtin (remove custom default entry only for this template's exact scope).
            conn.execute(
                "DELETE FROM print_defaults WHERE template_id = ? AND scope_key = ?",
                (tid, d["scope_key"]),
            )

    conn.execute("UPDATE print_templates SET archived = 1, updated_at = ? WHERE id = ?", (now, tid))
    return {
        "item": _row_summary(conn, _load_row(conn, tid)),
        "cleared_or_replaced_defaults": len(defaults),
        "fallback": "replacement" if replacement_id else ("builtin" if defaults else None),
    }


def restore_version_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    tid = _clean_text(args.get("id"), "id", 80)
    target_rev = _int_in_range(args.get("target_revision"), "target_revision", 1, 1000000)
    row = _load_row(conn, tid)
    if row["is_builtin"]:
        raise BizError("BUILTIN_READONLY", "内置模板不可直接修改，请另存副本")
    _, target_def = _load_version_def(conn, row, target_rev)
    # Restore creates a NEW revision (history untouched), with expected_revision guard.
    return save_template_data(conn, {
        "id": tid,
        "expected_revision": row["revision"],
        "template": target_def,
        "note": f"恢复历史版本 r{target_rev}",
    })


def export_template_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    tid = _clean_text(args.get("id"), "id", 80)
    row = _load_row(conn, tid)
    rev_arg = args.get("revision")
    rev, defn = _load_version_def(conn, row, rev_arg)
    # Strip internal keys starting with '_' and template id/name only — layout and bindings ONLY.
    clean = json.loads(json.dumps(defn))
    clean.pop("_sample", None)
    clean.pop("_sample_label", None)
    return {
        "format": "daju-print-template",
        "export_version": 1,
        "schema_version": clean.get("schema_version", 1),
        "exported_at": utc_now_iso(),
        "meta": {
            "name": clean["name"], "kind": clean["kind"],
            "paper_type": row["paper_type"], "revision": rev,
            "component_count": len(clean.get("elements") or []),
            "width_mm": clean["paper"]["width_mm"], "height_mm": clean["paper"]["height_mm"],
        },
        "template": clean,
    }


def import_template_preview(conn, package: Any) -> dict[str, Any]:
    if not isinstance(package, dict):
        raise BizError("INVALID_IMPORT", "导入文件必须是 JSON 对象")
    if package.get("format") not in (None, "daju-print-template"):
        raise BizError("INVALID_IMPORT", f"不是本系统的打印模板导出文件（format={package.get('format')!r}）")
    raw_def = package.get("template") if isinstance(package.get("template"), dict) else package
    chk = validate_template(raw_def)
    meta = {
        "name": chk["template"]["name"] if chk["template"] else str(raw_def.get("name", ""))[:120],
        "kind": chk["template"]["kind"] if chk["template"] else raw_def.get("kind"),
        "paper_type": chk["template"] and _paper_type_for(chk["template"]),
        "schema_version": raw_def.get("schema_version"),
        "component_count": len((chk["template"] or {}).get("elements") or raw_def.get("elements") or []),
        "width_mm": (chk["template"] or raw_def.get("paper") or {}).get("width_mm") if isinstance(chk["template"] or raw_def.get("paper"), dict) else None,
        "height_mm": (chk["template"] or raw_def.get("paper") or {}).get("height_mm") if isinstance(chk["template"] or raw_def.get("paper"), dict) else None,
    }
    return {"valid": chk["valid"], "errors": chk["errors"], "warnings": chk["warnings"], "meta": meta, "template": chk["template"]}


def import_template_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    pkg = args.get("package")
    if pkg is None:
        raise BizError("INVALID_IMPORT", "缺少导入内容 package")
    prev = import_template_preview(conn, pkg)
    if not prev["valid"]:
        raise BizError("INVALID_IMPORT", "导入模板校验失败，原模板未被改动", {"errors": prev["errors"], "meta": prev["meta"]})
    # Default is ALWAYS a new copy, never overwriting existing templates.
    return save_template_data(conn, {
        "template": prev["template"],
        "name": str(args.get("name") or prev["meta"]["name"]) + ("（导入）" if args.get("as_copy", True) else ""),
        "note": "导入模板副本",
    })


# ---------------------------------------------------------------------------
# Calibration profiles (套打校准)
# ---------------------------------------------------------------------------

def list_profiles_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    sql = "SELECT * FROM print_profiles ORDER BY device_alias, paper_type, orientation"
    bind: tuple = ()
    if args.get("device_alias"):
        sql = "SELECT * FROM print_profiles WHERE device_alias = ? ORDER BY paper_type, orientation"
        bind = (str(args["device_alias"]),)
    items = []
    for r in conn.execute(sql, bind).fetchall():
        bg = None
        if r["background_json"]:
            try:
                bg = json.loads(r["background_json"])
            except json.JSONDecodeError:
                bg = None
        items.append({
            "id": r["id"], "device_alias": r["device_alias"], "paper_type": r["paper_type"],
            "width_mm": r["width_mm"], "height_mm": r["height_mm"], "orientation": r["orientation"],
            "offset_x_mm": r["offset_x_mm"], "offset_y_mm": r["offset_y_mm"],
            "background": bg, "revision": r["revision"], "updated_at": r["updated_at"],
        })
    return {"items": items}


def save_profile_data(conn, args: dict[str, Any]) -> dict[str, Any]:
    alias = _clean_text(args.get("device_alias"), "device_alias", 120)
    pt = _clean_text(args.get("paper_type") or "A4", "paper_type", 40)
    width = float(args.get("width_mm") or PAPER_PRESETS.get(pt, (210, 297))[0])
    height = float(args.get("height_mm") or PAPER_PRESETS.get(pt, (210, 297))[1])
    if not (20 <= width <= 2000 and 20 <= height <= 5000):
        raise BizError("INVALID_ARGUMENT", "校准纸型宽高超出合理范围")
    orientation = args.get("orientation", "portrait")
    if orientation not in ("portrait", "landscape"):
        raise BizError("INVALID_ARGUMENT", "orientation 只能是 portrait 或 landscape")
    ox = float(args.get("offset_x_mm") or 0)
    oy = float(args.get("offset_y_mm") or 0)
    if not (-MAX_OFFSET_MM <= ox <= MAX_OFFSET_MM and -MAX_OFFSET_MM <= oy <= MAX_OFFSET_MM):
        raise BizError("INVALID_ARGUMENT", f"套打偏移须在 ±{MAX_OFFSET_MM:.0f} mm 以内")

    bg_json = None
    bg = args.get("background")
    if bg is not None:
        if not isinstance(bg, dict):
            raise BizError("INVALID_ARGUMENT", "background 必须是对象或 null")
        src = bg.get("src") or ""
        if src:
            if not IMAGE_RE.match(src) or len(src) > 620_000:
                raise BizError("INVALID_ARGUMENT", "底图仅支持本地 PNG/JPEG 且大小不能超过约 450 KiB")
        clean_bg = {
            "src": src, "name": str(bg.get("name") or "")[:120],
            "width_mm": float(bg.get("width_mm") or width),
            "height_mm": float(bg.get("height_mm") or height),
            "x_mm": float(bg.get("x_mm") or 0), "y_mm": float(bg.get("y_mm") or 0),
            "opacity": max(0.0, min(1.0, float(bg.get("opacity", 0.35)))),
            "locked": bool(bg.get("locked", True)),
            "print_background": bool(bg.get("print_background", False)),  # default NEVER printed
        }
        bg_json = json.dumps(clean_bg, ensure_ascii=False)

    pid = str(args.get("id") or "")
    row = conn.execute(
        "SELECT * FROM print_profiles WHERE id = ?", (pid,)
    ).fetchone() if pid else conn.execute(
        "SELECT * FROM print_profiles WHERE device_alias = ? AND paper_type = ? AND orientation = ? AND width_mm = ? AND height_mm = ?",
        (alias, pt, orientation, width, height),
    ).fetchone()
    now = utc_now_iso()
    if row:
        expected = args.get("expected_revision")
        if expected is not None and int(expected) != int(row["revision"]):
            raise BizError("REVISION_CONFLICT", f"校准配置已被更新（当前版本 {row['revision']}）", {"current_revision": int(row["revision"])})
        new_rev = int(row["revision"]) + 1
        conn.execute(
            "UPDATE print_profiles SET device_alias=?, paper_type=?, width_mm=?, height_mm=?, orientation=?, offset_x_mm=?, offset_y_mm=?, background_json=?, revision=?, updated_at=? WHERE id=?",
            (alias, pt, width, height, orientation, ox, oy, bg_json, new_rev, now, row["id"]),
        )
        pid = row["id"]
    else:
        pid = pid or _new_id("pp")
        new_rev = 1
        conn.execute(
            "INSERT INTO print_profiles (id, device_alias, paper_type, width_mm, height_mm, orientation, offset_x_mm, offset_y_mm, background_json, revision, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (pid, alias, pt, width, height, orientation, ox, oy, bg_json, 1, now),
        )
    items = list_profiles_data(conn, {})["items"]
    item = next(i for i in items if i["id"] == pid)
    return {"item": item}

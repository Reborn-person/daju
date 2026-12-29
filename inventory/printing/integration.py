"""Printing integration entry points for host (02) and MCP.

Exports:
- VERSION
- install(conn): creates print_* tables/indexes and seeds builtin templates in
  print_* tables only. No commit, no executescript, no PRAGMA user_version change.
- actions(service): {name: handler(args, source, dry_run)} returning {ok, data|error}
- tool_specs(): readonly MCP ToolSpec list (template catalogue & redacted summaries).
  NEVER exposes physical printing, template approval or arbitrary file/code tools.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from inventory.warehouse.common import (
    MAX_REQUEST_ID_LEN,
    BizError,
    _check_keys,
    _clean_text,
    _require_dict,
)

from . import store_ops
from .fields import KINDS, all_field_definitions
from .payload import build_print_payload, redacted_summary
from .schema import install as _install_schema
from .validator import compute_overflows, validate_template

VERSION = "1.0.6"

__all__ = ["VERSION", "install", "actions", "tool_specs", "BizError"]


def install(conn: sqlite3.Connection) -> None:
    _install_schema(conn)
    store_ops.ensure_builtin_seed(conn)


_READY_CACHE: set[int] = set()


def _ensure_ready(service: Any) -> None:
    key = id(service)
    if key in _READY_CACHE:
        return
    # Check table existence quickly without mutating on a read-only connection.
    try:
        with service.store.read() as conn:
            row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='print_templates'").fetchone()
            has_bt = False
            if row:
                has_bt = conn.execute("SELECT 1 FROM print_templates WHERE is_builtin = 1 LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        row, has_bt = None, False
    if row is None or not has_bt:
        with service.store.write(immediate=True) as conn:
            install(conn)
    _READY_CACHE.add(key)


def _wrap(fn):
    def handler(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        try:
            _require_dict(args)
            if "source" in args:
                raise BizError("INVALID_ARGUMENT", "source 只能由宿主传入，不能放在 args 内", {"field": "source"})
            return fn(args, source, dry_run)
        except BizError as exc:
            return {"ok": False, "error": exc.to_dict()}
        except sqlite3.Error as exc:
            return {"ok": False, "error": {"code": "DATABASE_ERROR", "message": f"数据库操作失败：{exc}"}}
    return handler


def _make_write(service: Any, tool: str, validate_fn, run_fn) -> Any:
    def _inner(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _ensure_ready(service)
        request_id = _clean_text(args.get("request_id"), "request_id", MAX_REQUEST_ID_LEN)
        params = validate_fn(args)
        # Canonical params exclude request_id and dry_run (service._write_op passes dry_run separately).
        clean_params = {k: v for k, v in args.items() if k not in ("request_id", "dry_run")}
        return service._write_op(tool, request_id, clean_params, source, dry_run, lambda conn: run_fn(conn, args, source))
    return _wrap(_inner)


def _get_print_qr_urls(service, args: dict) -> dict:
    if not isinstance(args, dict):
        return {"ok": False, "error": {"code": "INVALID_ARGUMENT", "message": "args 必须是对象"}}
    raw_ids = args.get("ids") or []
    if not isinstance(raw_ids, list) or len(raw_ids) > 200:
        return {"ok": False, "error": {"code": "INVALID_ARGUMENT", "message": "ids 必须是不超过 200 项的数组"}}
    origin = str(args.get("origin") or "")[:200]
    from . import share
    urls = share.get_or_create_tokens(service, [str(x) for x in raw_ids], origin)
    return {"ok": True, "data": {"urls": urls}}


def actions(service: Any) -> dict[str, Any]:
    # ------------------------------------------------------------------
    # Templates
    # ------------------------------------------------------------------
    def _list(args, source, dry_run):
        _check_keys(args, set(), {"kind", "paper_type", "query", "include_archived"})
        _ensure_ready(service)
        if "include_archived" in args and not isinstance(args["include_archived"], bool):
            raise BizError("INVALID_ARGUMENT", "include_archived 必须是布尔值")
        with service.store.read() as conn:
            data = store_ops.list_templates_data(conn, args)
        data["fields"] = all_field_definitions()
        return {"ok": True, "data": data}

    def _get(args, source, dry_run):
        _check_keys(args, {"id"}, {"revision"})
        _ensure_ready(service)
        with service.store.read() as conn:
            return {"ok": True, "data": store_ops.get_template_data(conn, args)}

    def _validate_save_template(a: dict[str, Any]) -> dict[str, Any]:
        _check_keys(a, {"request_id"}, {"id", "template", "definition", "name", "kind", "paper", "elements",
                                      "paper_type", "copy_label", "expected_revision", "save_as_copy",
                                      "copy_of", "set_default", "partner_id", "note", "schema_version"})
        return {"ok": True}

    def _save_run(conn, a, source):
        return store_ops.save_template_data(conn, a)

    _save_template = _make_write(service, "save_print_template", _validate_save_template, _save_run)

    def _resolve(args, source, dry_run):
        _check_keys(args, {"kind"}, {"paper_type", "copy_label", "partner_id", "template_id"})
        _ensure_ready(service)
        with service.store.read() as conn:
            return {"ok": True, "data": store_ops.resolve_default_template(conn, args)}

    def _validate_default(a):
        _check_keys(a, {"template_id", "request_id"}, {"kind", "paper_type", "copy_label", "partner_id", "clear"})
        return {"ok": True}

    def _default_run(conn, a, source):
        return store_ops.set_default_data(conn, a)

    _set_default = _make_write(service, "set_print_default", _validate_default, _default_run)

    def _validate_archive(a):
        _check_keys(a, {"id", "request_id"}, {"archived", "replacement_id", "fallback_builtin"})
        return {"ok": True}

    def _archive_run(conn, a, source):
        return store_ops.archive_template_data(conn, a)

    _archive = _make_write(service, "archive_print_template", _validate_archive, _archive_run)

    def _validate_restore(a):
        _check_keys(a, {"id", "target_revision", "request_id"}, set())
        return {"ok": True}

    def _restore_run(conn, a, source):
        return store_ops.restore_version_data(conn, a)

    _restore = _make_write(service, "restore_print_template", _validate_restore, _restore_run)

    def _export(args, source, dry_run):
        _check_keys(args, {"id"}, {"revision"})
        _ensure_ready(service)
        with service.store.read() as conn:
            return {"ok": True, "data": store_ops.export_template_data(conn, args)}

    def _import_preview(args, source, dry_run):
        _check_keys(args, {"package"})
        _ensure_ready(service)
        with service.store.read() as conn:
            return {"ok": True, "data": store_ops.import_template_preview(conn, args["package"])}

    def _validate_import(a):
        _check_keys(a, {"package", "request_id"}, {"name", "as_copy"})
        return {"ok": True}

    def _import_run(conn, a, source):
        return store_ops.import_template_data(conn, a)

    _import = _make_write(service, "import_print_template", _validate_import, _import_run)

    def _validate_print(a):
        # Pure local validation helper (not a template DB write) — supports dry_run safely.
        _check_keys(a, set(), {"template", "kind"})
        tpl = a.get("template")
        chk = validate_template(tpl)
        # Also check band overflows / element specifics for informational display.
        return {"ok": True, "data": {
            "valid": chk["valid"], "errors": chk["errors"], "warnings": chk["warnings"],
            "overflows": chk.get("overflows") or [],
            "paper_type": store_ops._paper_type_for(chk["template"]) if chk["template"] else None,
        }}

    # ------------------------------------------------------------------
    # Print payload (historical snapshot only)
    # ------------------------------------------------------------------
    def _get_payload(args, source, dry_run):
        _check_keys(args, {"id"})
        payload = build_print_payload(service, args, source)
        return {"ok": True, "data": payload}

    def _get_batch_payload(args, source, dry_run):
        _check_keys(args, {"ids"}, {"unique_only"})
        ids = args.get("ids")
        if not isinstance(ids, list) or not (1 <= len(ids) <= 200) or any(not isinstance(x, str) or not x.strip() for x in ids):
            raise BizError("INVALID_ARGUMENT", "ids 必须为 1–200 个非空单号字符串")
        if not isinstance(args.get("unique_only", True), bool):
            raise BizError("INVALID_ARGUMENT", "unique_only 必须是布尔值")
        dedup = args.get("unique_only", True)
        ordered: list[str] = []
        seen: set[str] = set()
        duplicates: list[str] = []
        for raw in ids:
            s = raw.strip()
            if dedup and s in seen:
                duplicates.append(s)
                continue
            seen.add(s)
            ordered.append(s)
        items = []
        errors = []
        for doc_id in ordered:
            try:
                items.append(build_print_payload(service, {"id": doc_id}, source))
            except BizError as exc:
                errors.append({"id": doc_id, "error": exc.to_dict()})
        return {"ok": True, "data": {"items": items, "duplicates_removed": duplicates, "errors": errors}}

    # ------------------------------------------------------------------
    # Calibration profiles
    # ------------------------------------------------------------------
    def _list_profiles(args, source, dry_run):
        _check_keys(args, set(), {"device_alias"})
        _ensure_ready(service)
        with service.store.read() as conn:
            return {"ok": True, "data": store_ops.list_profiles_data(conn, args)}

    def _validate_profile(a):
        _check_keys(a, {"device_alias", "request_id"}, {"id", "paper_type", "width_mm", "height_mm", "orientation",
                                                       "offset_x_mm", "offset_y_mm", "background", "expected_revision"})
        return {"ok": True}

    def _profile_run(conn, a, source):
        return store_ops.save_profile_data(conn, a)

    _save_profile = _make_write(service, "save_print_profile", _validate_profile, _profile_run)

    return {
        "list_print_templates": _wrap(_list),
        "get_print_template": _wrap(_get),
        "save_print_template": _save_template,
        "set_print_default": _set_default,
        "archive_print_template": _archive,
        "restore_print_template": _restore,
        "export_print_template": _wrap(_export),
        "import_print_template": _import,
        "preview_import_print_template": _wrap(_import_preview),
        "validate_print_template": _wrap(_validate_print),
        "resolve_print_template": _wrap(_resolve),
        "get_print_payload": _wrap(_get_payload),
        "get_batch_print_payload": _wrap(_get_batch_payload),
        "get_print_qr_urls": _wrap(lambda a, _s, _d: _get_print_qr_urls(service, a)),
        "list_print_profiles": _wrap(_list_profiles),
        "save_print_profile": _save_profile,
    }


# ---------------------------------------------------------------------------
# MCP / AI ToolSpec — READ ONLY, redacted summaries, no printing / no template code
# ---------------------------------------------------------------------------

def tool_specs() -> list[Any]:
    from ai.tools import ToolSpec

    return [
        ToolSpec(
            name="list_print_templates",
            description="查询打印模板目录（只读）：按单据类型 kind、纸型 paper_type 或关键字筛选可用模板名称、纸型、联次与版本号。不返回真实客户数据。",
            input_schema={
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "paper_type": {"type": "string", "maxLength": 40},
                    "query": {"type": "string", "maxLength": 100},
                    "include_archived": {"type": "boolean"},
                },
                "required": [],
                "additionalProperties": False,
            },
            is_write=False,
            summary="查询打印模板目录",
        ),
        ToolSpec(
            name="get_print_payload",
            description="查询指定单据的脱敏打印摘要（只读）：读取已过账历史快照的单号、往来方名称、仓库、合计金额与大写、数量合计和明细行数。不含电话、地址、审批或内部价表规则，也不能调起打印机。",
            input_schema={
                "type": "object",
                "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 100, "description": "已过账单据号"},
                },
                "required": ["id"],
                "additionalProperties": False,
            },
            is_write=False,
            summary="查询单据打印摘要",
        ),
    ]

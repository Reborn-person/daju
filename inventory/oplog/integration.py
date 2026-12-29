"""操作日志模块接入点。"""

from __future__ import annotations

import sqlite3
from typing import Any

from inventory.warehouse.common import BizError

from . import service as log_service
from .schema import install as _install_schema

VERSION = "1.0.0"

__all__ = ["VERSION", "install", "actions", "tool_specs"]


def install(conn: sqlite3.Connection) -> None:
    _install_schema(conn)


def tool_specs() -> list[Any]:
    return []


def actions(service: Any) -> dict[str, Any]:
    def _list_logs(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        try:
            if not isinstance(args, dict):
                raise BizError("INVALID_ARGUMENT", "参数必须是对象（字典）")
            if "source" in args:
                raise BizError("INVALID_ARGUMENT", "source 只能由宿主传入，不能放在 args 内")
            with service.store.read() as conn:
                return {"ok": True, "data": log_service.list_logs_data(conn, args)}
        except BizError as exc:
            return {"ok": False, "error": exc.to_dict()}
        except sqlite3.Error as exc:
            return {"ok": False, "error": {"code": "DATABASE_ERROR", "message": f"数据库操作失败：{exc}"}}

    return {"list_audit_logs": _list_logs}

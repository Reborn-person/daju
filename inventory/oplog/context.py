"""当前请求的操作人上下文（按线程隔离）。"""

from __future__ import annotations

import contextvars
from typing import Any

_actor: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("daju_audit_actor", default=None)
_ip: contextvars.ContextVar[str | None] = contextvars.ContextVar("daju_audit_ip", default=None)


def set_actor(user: dict[str, Any] | None, ip: str | None = None):
    token_a = _actor.set(dict(user) if isinstance(user, dict) else None)
    token_i = _ip.set(ip)
    return token_a, token_i


def reset_actor(tokens) -> None:
    token_a, token_i = tokens
    _actor.reset(token_a)
    _ip.reset(token_i)


def get_actor(source: str | None = None) -> dict[str, Any]:
    user = _actor.get()
    if isinstance(user, dict) and (user.get("display_name") or user.get("username") or user.get("id")):
        return {
            "id": str(user.get("id") or ""),
            "name": str(user.get("display_name") or user.get("username") or "未知"),
            "role": str(user.get("role_label") or user.get("role") or ""),
        }
    if source == "mcp":
        return {"id": "", "name": "MCP 外部智能体", "role": "MCP"}
    if source == "chat":
        return {"id": "", "name": "AI 助手", "role": "AI"}
    if source == "demo":
        return {"id": "", "name": "系统", "role": "系统"}
    return {"id": "", "name": "系统", "role": "系统"}


def get_ip() -> str | None:
    return _ip.get()


def get_user() -> dict[str, Any] | None:
    user = _actor.get()
    return dict(user) if isinstance(user, dict) else None

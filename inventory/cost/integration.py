"""成本核算模块接入点：Schema 安装 + 供过账/报表调用的成本函数。"""

from __future__ import annotations

import sqlite3
from typing import Any

from . import accounting
from .schema import COST_SCALE, install as _install_schema

VERSION = "1.0.0"

__all__ = [
    "VERSION", "install", "actions", "tool_specs", "COST_SCALE",
    "current_state", "on_purchase", "on_inbound_at", "on_outbound", "on_outbound_at",
    "on_stocktake", "cost_cents",
]


def install(conn: sqlite3.Connection) -> None:
    _install_schema(conn)


def actions(service: Any) -> dict[str, Any]:
    # 成本由过账事务自动维护，不对外暴露写动作。
    return {}


def tool_specs() -> list[Any]:
    return []


current_state = accounting.current_state
on_purchase = accounting.on_purchase
on_inbound_at = accounting.on_inbound_at
on_outbound = accounting.on_outbound
on_outbound_at = accounting.on_outbound_at
on_stocktake = accounting.on_stocktake
cost_cents = accounting.cost_cents

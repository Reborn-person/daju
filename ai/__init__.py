"""大橘进销存 AI 接入包（MCP stdio 服务 + OpenAI 兼容工具调用助手）。"""

from __future__ import annotations

from typing import Any

__all__ = ["ChatAssistant", "ToolDispatcher", "TOOL_SPECS", "MODES"]
__version__ = "1.0.0"


def __getattr__(name: str) -> Any:
    # 延迟导入，避免仅引用工具定义时强制加载 openai/httpx
    if name == "ChatAssistant":
        from .chat import ChatAssistant

        return ChatAssistant
    if name in ("ToolDispatcher", "TOOL_SPECS", "MODES"):
        from .tools import MODES, TOOL_SPECS, ToolDispatcher

        return {"ToolDispatcher": ToolDispatcher, "TOOL_SPECS": TOOL_SPECS, "MODES": MODES}[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

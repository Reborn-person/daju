"""Protocol adapters so ChatAssistant's tool-calling loop can speak Anthropic Messages
and [OI] Responses while keeping its internal [OI]-shaped message representation.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx


def _to_anthropic_messages(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []
    pending_tools: list[dict[str, Any]] = []

    def flush_tools() -> None:
        nonlocal pending_tools
        if pending_tools:
            if out and out[-1]["role"] == "user":
                out[-1]["content"].extend(pending_tools)
            else:
                out.append({"role": "user", "content": list(pending_tools)})
            pending_tools = []

    for m in messages:
        role = m.get("role")
        content = m.get("content")
        if role == "system":
            if content:
                system_parts.append(str(content))
        elif role == "user":
            flush_tools()
            text = str(content or "")
            if out and out[-1]["role"] == "user":
                out[-1]["content"].append({"type": "text", "text": text})
            else:
                out.append({"role": "user", "content": [{"type": "text", "text": text}]})
        elif role == "assistant":
            flush_tools()
            blocks: list[dict[str, Any]] = []
            if content:
                blocks.append({"type": "text", "text": str(content)})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = {}
                blocks.append({"type": "tool_use", "id": tc.get("id") or "", "name": fn.get("name") or "", "input": args})
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        elif role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": m.get("tool_call_id") or "",
                "content": str(content or ""),
            }
            pending_tools.append(block)
    flush_tools()
    return "\n\n".join(system_parts), out


def _to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for t in tools or []:
        fn = t.get("function") or {}
        out.append({
            "name": fn.get("name") or "",
            "description": fn.get("description") or "",
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
        })
    return out


def _anthropic_response_to_chat(data: dict[str, Any]) -> SimpleNamespace:
    text_parts: list[str] = []
    tool_calls: list[Any] = []
    for block in data.get("content") or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            text_parts.append(str(block.get("text") or ""))
        elif block.get("type") == "tool_use":
            args = json.dumps(block.get("input") or {}, ensure_ascii=False)
            tool_calls.append(SimpleNamespace(
                id=str(block.get("id") or ""),
                type="function",
                function=SimpleNamespace(name=str(block.get("name") or ""), arguments=args),
            ))
    msg = SimpleNamespace(content="\n".join(text_parts).strip() or None, tool_calls=tool_calls or None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def _to_responses_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        content = m.get("content")
        if role in ("system", "developer"):
            out.append({"role": "system", "content": [{"type": "input_text", "text": str(content or "")}]})
        elif role == "user":
            out.append({"role": "user", "content": [{"type": "input_text", "text": str(content or "")}]})
        elif role == "assistant":
            if content:
                out.append({"role": "assistant", "content": [{"type": "output_text", "text": str(content)}]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                out.append({
                    "type": "function_call",
                    "call_id": tc.get("id") or "",
                    "name": fn.get("name") or "",
                    "arguments": fn.get("arguments") or "{}",
                })
        elif role == "tool":
            out.append({
                "type": "function_call_output",
                "call_id": m.get("tool_call_id") or "",
                "output": str(content or ""),
            })
    return out


def _to_responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "name": (t.get("function") or {}).get("name") or "",
            "description": (t.get("function") or {}).get("description") or "",
            "parameters": (t.get("function") or {}).get("parameters") or {"type": "object", "properties": {}},
        }
        for t in tools or []
    ]


def _responses_to_chat(data: dict[str, Any]) -> SimpleNamespace:
    text_parts: list[str] = []
    tool_calls: list[Any] = []
    output = data.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "message":
                for c in item.get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "output_text":
                        text_parts.append(str(c.get("text") or ""))
            elif item.get("type") == "function_call":
                tool_calls.append(SimpleNamespace(
                    id=str(item.get("call_id") or item.get("id") or ""),
                    type="function",
                    function=SimpleNamespace(name=str(item.get("name") or ""), arguments=str(item.get("arguments") or "{}")),
                ))
    msg = SimpleNamespace(content="\n".join(text_parts).strip() or (data.get("output_text") if not tool_calls else None), tool_calls=tool_calls or None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class ProtocolChatClient:
    """Drop-in object exposing .chat.completions.create(...) for non-OpenAI chat protocols."""

    def __init__(self, base_url: str, api_key: str, protocol: str, http_client: httpx.Client, timeout: float) -> None:
        self.base_url = str(base_url).strip().rstrip("/")
        self.api_key = str(api_key or "").strip()
        self.protocol = protocol
        self.http_client = http_client
        self.timeout = timeout
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, *, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None, timeout: float | None = None, **_: Any) -> Any:
        eff_timeout = timeout or self.timeout
        if self.protocol == "anthropic-messages":
            root = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
            system, msgs = _to_anthropic_messages(messages)
            payload: dict[str, Any] = {"model": model, "max_tokens": 2048, "messages": msgs}
            if system:
                payload["system"] = system
            if tools:
                payload["tools"] = _to_anthropic_tools(tools)
            resp = self.http_client.post(
                root + "/v1/messages",
                headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json=payload,
                timeout=eff_timeout,
            )
            resp.raise_for_status()
            return _anthropic_response_to_chat(resp.json())

        # openai-responses
        payload = {
            "model": model,
            "input": _to_responses_input(messages),
            "max_output_tokens": 2048,
        }
        if tools:
            payload["tools"] = _to_responses_tools(tools)
            payload["tool_choice"] = "auto"
        resp = self.http_client.post(
            self.base_url + "/responses",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=eff_timeout,
        )
        resp.raise_for_status()
        return _responses_to_chat(resp.json())

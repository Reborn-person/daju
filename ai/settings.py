"""Persistent AI model settings stored beside the local ledger, plus model-list lookup.

The API key is stored only in a local JSON file on the operator's machine (best-effort 0600)
and is NEVER returned in full by public_config(). Environment variables still work as fallback.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

import httpx

MODES = ("read", "preview", "write")


def load_config_file(path: Path | None) -> dict[str, Any]:
    if path is None or not path.exists() or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_config_file(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # Windows ACLs are managed by the OS.


def merged_ai_config(config_path: Path | None = None, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if env is None else env
    saved = load_config_file(config_path)

    def pick(saved_key: str, env_key: str, default: str = "") -> str:
        if saved_key in saved and saved[saved_key] is not None:
            return str(saved[saved_key]).strip()
        return str(env.get(env_key, default)).strip()

    base_url = pick("base_url", "DAJU_BASE_URL")
    api_key = pick("api_key", "DAJU_API_KEY")
    model = pick("model", "DAJU_MODEL")
    mode = pick("mode", "DAJU_AI_MODE", "read").lower() or "read"
    if mode not in MODES:
        mode = "read"
    confirm_writes = saved.get("confirm_writes")
    if not isinstance(confirm_writes, bool):
        confirm_writes = str(env.get("DAJU_AI_CONFIRM", "1")).strip().lower() not in ("0", "false", "no", "off")

    return {
        "configured": bool(base_url and api_key and model),
        "mode": mode,
        "model": model,
        "base_url": base_url,
        "api_key": api_key,
        "confirm_writes": confirm_writes,
        "has_saved_file": bool(saved),
        "saved_api_key": bool(saved.get("api_key")),
    }


def public_ai_config(cfg: dict[str, Any]) -> dict[str, Any]:
    key = cfg.get("api_key") or ""
    preview = ""
    if key:
        preview = ("•" * 6 + key[-4:]) if len(key) >= 8 else "••••••"
    return {
        "configured": bool(cfg.get("configured")),
        "mode": cfg.get("mode", "read"),
        "model": cfg.get("model", ""),
        "base_url": cfg.get("base_url", ""),
        "confirm_writes": bool(cfg.get("confirm_writes", True)),
        "has_api_key": bool(key),
        "api_key_preview": preview,
    }


def list_remote_models(base_url: str, api_key: str, timeout: float = 15.0, http_client: Any = None) -> list[str]:
    base_url = str(base_url or "").strip()
    api_key = str(api_key or "").strip()
    if not base_url or not api_key:
        raise ValueError("请先填写接口地址（Base URL）和 API Key，再获取模型列表")
    if not (base_url.startswith("https://") or base_url.startswith("http://")):
        raise ValueError("接口地址必须以 https:// 或 http:// 开头")
    url = base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}"}
    close_client = False
    client = http_client
    if client is None:
        client = httpx.Client(timeout=timeout)
        close_client = True
    try:
        resp = client.get(url, headers=headers)
        if resp.status_code in (401, 403):
            raise ValueError(f"接口拒绝了密钥（HTTP {resp.status_code}），请检查 API Key 是否正确或有权限")
        if resp.status_code == 404:
            raise ValueError("该服务商接口不支持 /models 列表（HTTP 404），可直接在「模型名称」里手工填写模型 ID")
        if resp.status_code >= 400:
            raise ValueError(f"获取模型列表失败（HTTP {resp.status_code}），请检查接口地址或手工填写模型名称")
        data = resp.json()
    except ValueError:
        raise
    except httpx.TimeoutException as exc:
        raise ValueError("连接模型服务超时，请检查网络、代理或接口地址") from exc
    except Exception as exc:
        msg = str(exc).replace(api_key, "***")
        raise ValueError(f"无法连接模型服务：{type(exc).__name__}: {msg[:200]}") from exc
    finally:
        if close_client:
            client.close()

    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("模型服务返回格式不是标准的模型列表（缺少 data 数组），可直接手工填写模型名称")
    models = sorted({str(it["id"]).strip() for it in items if isinstance(it, dict) and isinstance(it.get("id"), str) and it.get("id").strip()})
    if not models:
        raise ValueError("模型服务返回了空的模型列表，可直接手工填写模型名称")
    return models

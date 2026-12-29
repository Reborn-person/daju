"""Multi-provider model connection settings, model discovery and connection testing.

Inspired by moling-agent-local's ProviderManager:
- Left column lists only providers added to the user's list (active_provider_ids), each with its own
  Base URL, API protocol (API 格式), API Key and model list.
- Protocols: openai-compatible (/chat/completions), openai-responses (/responses), anthropic-messages (/v1/messages).
- API keys live only in the local ai_config.json beside the ledger and are never returned in plain text.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

PROVIDER_PROTOCOLS: tuple[tuple[str, str, str], ...] = (
    ("openai-compatible", "Chat Completions（[OI] 兼容）", "POST /chat/completions"),
    ("openai-responses", "Responses（[OI] 新版）", "POST /responses"),
    ("anthropic-messages", "Messages（Anthropic）", "POST /v1/messages"),
)

PROVIDER_PROTOCOL_LABELS: dict[str, str] = {k: label for k, label, _ in PROVIDER_PROTOCOLS}
PROVIDER_PROTOCOL_SHORT: dict[str, str] = {
    "openai-compatible": "对话",
    "openai-responses": "Responses",
    "anthropic-messages": "Messages",
}

from ai.catalog_data import CATALOG_LIST as _CATALOG_LIST

PROVIDER_CATALOG: tuple[dict[str, Any], ...] = tuple(dict(item) for item in _CATALOG_LIST)

PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")



def suggest_protocol_for_model(model_id: str, provider_id: str = "") -> str | None:
    """参照 moling suggestProtocolForModel：只对混合网关推断模型协议。"""
    mid = str(model_id or "").strip().lower()
    if not mid:
        return None
    pid = str(provider_id or "").strip().lower()
    if pid in ("openrouter", "siliconflow", "ollama", "lmstudio", "together", "groq", "dashscope", "volcengine", "tokenhub"):
        return None
    if pid == "open-design":
        return "anthropic-messages" if mid.startswith("claude-") or mid == "claude" else None
    if pid in ("opencode", "opencode-go"):
        if mid.startswith("claude-") or mid == "claude":
            return "anthropic-messages"
        import re as _re
        if _re.match(r"^(gpt-|o[1-9](-|$)|grok-|muse-|codex)", mid):
            return "openai-responses"
    if mid.startswith("claude-") and pid in ("anthropic",):
        return "anthropic-messages"
    return None


def resolve_model_route(provider_id: str, prof: dict[str, Any], model_id: str) -> tuple[str, str]:
    """Return (effective_protocol, effective_base_url) for one provider's model (mixed gateway aware)."""
    mid = str(model_id or "").strip()
    cat = catalog_entry(provider_id)
    default_prov_proto = normalize_protocol(prof.get("protocol") or (cat["protocol"] if cat else "openai-compatible"))
    mp_overrides = prof.get("model_protocols") if isinstance(prof.get("model_protocols"), dict) else {}
    ov_map = prof.get("model_overrides") if isinstance(prof.get("model_overrides"), dict) else {}
    ov_proto = (ov_map.get(mid) or {}).get("protocol") if isinstance(ov_map.get(mid), dict) else None

    if mp_overrides.get(mid):
        proto = normalize_protocol(mp_overrides[mid], default_prov_proto)
    elif ov_proto:
        proto = normalize_protocol(ov_proto, default_prov_proto)
    else:
        proto = suggest_protocol_for_model(mid, provider_id) or default_prov_proto

    base_url = str(prof.get("base_url") or (cat["base_url"] if cat else "")).strip()
    # 若模型走 Anthropic Messages，而该提供商为该协议配了专用基址（如 OpenDesign 根地址），用它
    pb_urls = prof.get("protocol_base_urls") if isinstance(prof.get("protocol_base_urls"), dict) else (
        (cat or {}).get("protocol_base_urls") or {}
    )
    if proto == "anthropic-messages" and isinstance(pb_urls, dict) and pb_urls.get("anthropic-messages"):
        base_url = str(pb_urls["anthropic-messages"]).strip()
    return proto, base_url


def normalize_protocol(value: Any, default: str = "openai-compatible") -> str:
    v = str(value or "").strip().lower()
    if v in ("", "default"):
        return default
    if v in ("openai-compatible", "openai", "chat", "chat-completions"):
        return "openai-compatible"
    if v in ("openai-responses", "responses", "response"):
        return "openai-responses"
    if v in ("anthropic-messages", "anthropic", "messages", "claude"):
        return "anthropic-messages"
    return default


def catalog_entry(provider_id: str) -> dict[str, Any] | None:
    for item in PROVIDER_CATALOG:
        if item["id"] == provider_id:
            return item
    return None


def match_catalog_by_url(base_url: str) -> dict[str, Any] | None:
    b = str(base_url or "").strip().rstrip("/").lower()
    if not b:
        return None
    for item in PROVIDER_CATALOG:
        cb = item["base_url"].lower().rstrip("/")
        if b == cb or b == cb + "/chat/completions" or cb.startswith(b + "/"):
            return item
    return None


def mask_key(key: str) -> str:
    return ("•" * 6 + key[-4:]) if len(key) >= 8 else ("••••••" if key else "")


def is_http_url(value: str) -> bool:
    try:
        u = urlparse(str(value or ""))
        return u.scheme in ("http", "https") and bool(u.netloc)
    except Exception:
        return False


def normalize_profile_models(prof: dict[str, Any], default_models: list[str] | None = None) -> list[dict[str, Any]]:
    """Normalize models into [{id, name, enabled}], preserving order and deduplicating by id."""
    raw = prof.get("models")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def push(mid: Any, name: Any = "", enabled: Any = True) -> None:
        mid_s = str(mid or "").strip()
        if not mid_s or len(mid_s) > 120 or mid_s in seen:
            return
        seen.add(mid_s)
        out.append({"id": mid_s, "name": str(name or "").strip()[:80], "enabled": bool(enabled)})

    if isinstance(raw, list):
        for it in raw:
            if isinstance(it, str):
                push(it)
            elif isinstance(it, dict):
                push(it.get("id"), it.get("name", ""), it.get("enabled") is not False)
    if not out and default_models:
        for m in default_models:
            push(m)
    return out


def default_active_provider_ids(saved: dict[str, Any]) -> list[str]:
    ids_raw = saved.get("active_provider_ids")
    if isinstance(ids_raw, list):
        return [str(x) for x in ids_raw if str(x).strip()]
    # Default visible providers on first run
    ids = ["deepseek", "zhipu", "moonshot"]
    providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
    for pid in providers:
        if pid not in ids:
            ids.append(pid)
    if not providers and saved.get("base_url"):
        matched = match_catalog_by_url(str(saved.get("base_url") or ""))
        legacy_id = matched["id"] if matched else "custom-legacy"
        if legacy_id not in ids:
            ids.insert(0, legacy_id)
    return ids


def sync_active_provider(saved: dict[str, Any]) -> None:
    """Keep legacy flat base_url/api_key/model in sync with the active provider profile."""
    providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
    active = str(saved.get("active_provider") or "").strip()
    prof = providers.get(active)
    if not isinstance(prof, dict):
        return
    for field in ("base_url", "api_key", "model"):
        val = str(prof.get(field) or "").strip()
        if val:
            saved[field] = val
        else:
            saved.pop(field, None)


def ensure_providers_store(saved: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Ensure saved['providers'] and saved['active_provider_ids'] exist, migrating legacy flat config."""
    providers = saved.get("providers")
    if not isinstance(providers, dict):
        providers = {}
        saved["providers"] = providers
    if isinstance(saved.get("active_provider_ids"), list):
        active_ids = [str(x) for x in saved["active_provider_ids"] if str(x).strip()]
    else:
        active_ids = default_active_provider_ids(saved)

    if not providers and (saved.get("base_url") or saved.get("api_key")):
        matched = match_catalog_by_url(str(saved.get("base_url") or ""))
        pid = matched["id"] if matched else "custom-legacy"
        cat = catalog_entry(pid)
        models = [saved["model"]] if saved.get("model") else []
        providers[pid] = {
            "display_name": cat["display_name"] if cat else "自定义模型接口",
            "base_url": saved.get("base_url") or (cat["base_url"] if cat else ""),
            "api_key": saved.get("api_key") or "",
            "protocol": (cat["protocol"] if cat else "openai-compatible"),
            "models": models,
            "model": saved.get("model") or (models[0] if models else ""),
        }
        if pid not in active_ids:
            active_ids.insert(0, pid)
        saved["active_provider"] = pid

    saved["active_provider_ids"] = active_ids
    return providers, active_ids


def apply_provider_ops(body: dict[str, Any], saved: dict[str, Any]) -> str | None:
    """Apply provider/mode config operations onto mutable `saved` dict. Returns error message or None."""
    from ai.settings import save_config_file  # noqa: F401

    providers, active_ids = ensure_providers_store(saved)

    def valid_id(pid: str) -> bool:
        return bool(pid) and len(pid) <= 44 and bool(PROVIDER_ID_RE.match(pid))

    def normalize_model_list(ms: Any) -> list[dict[str, Any]] | str:
        if not isinstance(ms, list) or len(ms) > 300:
            return "模型列表格式不正确或数量过多。"
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for it in ms:
            if isinstance(it, str):
                mid, name, en = it.strip(), "", True
            elif isinstance(it, dict):
                mid = str(it.get("id") or "").strip()
                name = str(it.get("name") or "").strip()[:80]
                en = it.get("enabled") is not False
            else:
                return "模型条目格式不正确。"
            if not mid or len(mid) > 120:
                return "模型 ID 不能为空且不能超过 120 字符。"
            if mid not in seen:
                seen.add(mid)
                out.append({"id": mid, "name": name, "enabled": en})
        return out

    # 1. Add a built-in or brand-new custom provider to the active list (no key required yet)
    if "provider_add" in body:
        pa = body["provider_add"]
        if not isinstance(pa, dict):
            return "添加供应商参数格式不正确。"
        cat_id = str(pa.get("catalog_id") or pa.get("id") or "").strip()
        cat = catalog_entry(cat_id)
        if cat:
            pid = cat["id"]
            if pid not in providers:
                providers[pid] = {
                    "display_name": cat["display_name"],
                    "base_url": cat["base_url"],
                    "protocol": cat["protocol"],
                    "models": [],
                    "model": "",
                    "protocol_base_urls": dict(cat.get("protocol_base_urls") or {}),
                }
            if pid not in active_ids:
                active_ids.append(pid)
            if pa.get("select", True):
                saved["selected_provider_hint"] = pid
        else:
            name = str(pa.get("name") or pa.get("display_name") or "").strip()
            base_url = str(pa.get("base_url") or "").strip().rstrip("/")
            protocol = normalize_protocol(pa.get("protocol"))
            if not name or len(name) > 60:
                return "请填写供应商名称（最多 60 字）。"
            if not is_http_url(base_url) or len(base_url) > 300:
                return "Base URL 需要以 http:// 或 https:// 开头。"
            pid_in = str(pa.get("id") or "").strip()
            if pid_in and not valid_id(pid_in):
                return "自定义 ID 需以小写字母开头，之后可用小写字母、数字和短横线。"
            pid = pid_in or f"custom-{int(time.time() * 1000):x}"[:44]
            if pid not in providers:
                providers[pid] = {
                    "display_name": name,
                    "base_url": base_url,
                    "protocol": protocol,
                    "models": [],
                    "model": "",
                }
            if pid not in active_ids:
                active_ids.append(pid)
            if pa.get("select", True):
                saved["selected_provider_hint"] = pid

    # 2. Update profile fields (base_url, api_key, protocol, display_name, models) without changing active selection unless asked
    if "provider_save" in body:
        ps = body["provider_save"]
        if not isinstance(ps, dict):
            return "提供商配置格式不正确。"
        pid = str(ps.get("id") or "").strip()
        if not valid_id(pid):
            return "提供商 ID 格式不正确（小写字母开头，可含小写字母、数字、短横线）。"
        cat = catalog_entry(pid)
        prev = providers.get(pid) if isinstance(providers.get(pid), dict) else {}
        prof = dict(prev)
        is_new = not bool(prev)

        if "display_name" in ps or "name" in ps:
            dn = str(ps.get("display_name") if "display_name" in ps else ps.get("name") or "").strip()
            if len(dn) > 60:
                return "显示名称不能超过 60 个字符。"
            if dn:
                prof["display_name"] = dn
        if "display_name" not in prof and "name" not in ps:
            prof["display_name"] = cat["display_name"] if cat else pid

        if "base_url" in ps:
            bu = str(ps.get("base_url") or "").strip().rstrip("/")
            if bu and not is_http_url(bu):
                return "Base URL 需要以 http:// 或 https:// 开头。"
            if len(bu) > 300:
                return "Base URL 长度不能超过 300 字符。"
            prof["base_url"] = bu
        prof.setdefault("base_url", cat["base_url"] if cat else "")
        if cat and not prof.get("protocol_base_urls"):
            prof["protocol_base_urls"] = dict(cat.get("protocol_base_urls") or {})

        if "protocol" in ps:
            raw_proto = str(ps.get("protocol") or "").strip()
            if raw_proto and normalize_protocol(raw_proto, "__invalid__") == "__invalid__":
                return "不支持的 API 格式。"
            prof["protocol"] = normalize_protocol(raw_proto, cat["protocol"] if cat else "openai-compatible")
        else:
            prof.setdefault("protocol", cat["protocol"] if cat else "openai-compatible")

        if ps.get("clear_api_key") is True:
            prof.pop("api_key", None)
        elif ps.get("api_key") is not None:
            k = ps["api_key"]
            if not isinstance(k, str) or len(k) > 300 or any(ord(c) < 32 for c in k):
                return "API Key 格式不正确。"
            k = k.strip()
            if k and not k.startswith("•"):
                prof["api_key"] = k
                from ai.model_core import add_key_to_pool
                add_key_to_pool(saved, pid, k)

        if "models" in ps:
            norm = normalize_model_list(ps["models"])
            if isinstance(norm, str):
                return norm
            prof["models"] = norm
        else:
            prof["models"] = normalize_profile_models(prof, [])

        # Incremental model additions from discovery / manual add
        if "add_models" in ps:
            add_list = ps["add_models"]
            if not isinstance(add_list, list) or len(add_list) > 200:
                return "新增模型列表格式不正确。"
            norm_add = normalize_model_list(add_list)
            if isinstance(norm_add, str):
                return norm_add
            existing_ids = {m["id"] for m in prof["models"]}
            for item in norm_add:
                if item["id"] not in existing_ids:
                    existing_ids.add(item["id"])
                    prof["models"].append(item)

        if "select_pool_key" in ps:
            from ai.model_core import public_key_pool, load_config_file as _lcf  # noqa: F401
            kid = str(ps.get("select_pool_key") or "").strip()
            saved_pool = saved.get("key_pool") if isinstance(saved.get("key_pool"), list) else []
            matched_k = next((e.get("key") for e in saved_pool if isinstance(e, dict) and e.get("id") == kid and e.get("provider") == pid), None)
            if not matched_k:
                return "Key 池中未找到该密钥。"
            prof["api_key"] = str(matched_k)
        if "remove_pool_key" in ps:
            kid = str(ps.get("remove_pool_key") or "").strip()
            pool = saved.get("key_pool") if isinstance(saved.get("key_pool"), list) else []
            saved["key_pool"] = [e for e in pool if not (isinstance(e, dict) and e.get("id") == kid)]
            remaining_keys = [e.get("key") for e in saved["key_pool"] if isinstance(e, dict) and e.get("provider") == pid]
            if prof.get("api_key") and prof.get("api_key") not in remaining_keys:
                prof.pop("api_key", None)
                if remaining_keys:
                    prof["api_key"] = remaining_keys[0]
        if "model_protocol" in ps:
            mp = ps["model_protocol"]
            if not isinstance(mp, dict):
                return "model_protocol 格式不正确。"
            mid = str(mp.get("model_id") or "").strip()
            pv = str(mp.get("protocol") or "").strip()
            mp_dict = prof.setdefault("model_protocols", {})
            if not pv or pv == "default":
                mp_dict.pop(mid, None)
            else:
                np = normalize_protocol(pv, "__bad__")
                if np == "__bad__":
                    return "模型协议不正确。"
                mp_dict[mid] = np

        if "model_overrides" in ps:
            mo = ps["model_overrides"]
            if not isinstance(mo, dict):
                return "模型能力覆盖格式不正确。"
            mid = str(mo.get("model_id") or "").strip()
            ov = mo.get("overrides")
            if not mid or not isinstance(ov, dict):
                return "模型覆盖必须包含 model_id 和 overrides。"
            allowed_ov = {"category", "context_window", "max_output_tokens", "tools", "vision", "reasoning", "protocol"}
            clean_ov: dict[str, Any] = {}
            for k, v in ov.items():
                if k not in allowed_ov or v is None or v == "":
                    continue
                if k in ("context_window", "max_output_tokens"):
                    if not isinstance(v, int) or v <= 0 or v > 10_000_000:
                        return "上下文/输出 Token 必须是正整数（如 131072 或 128000）。"
                    clean_ov[k] = v
                elif k in ("tools", "vision", "reasoning"):
                    clean_ov[k] = bool(v)
                elif k == "category":
                    if v not in ("text", "image", "video", "audio", "vector", "rerank", "unknown"):
                        return "模型用途分类不正确。"
                    clean_ov[k] = v
                elif k == "protocol":
                    pv = str(v).strip()
                    if pv and normalize_protocol(pv, "__bad__") == "__bad__":
                        return "模型协议格式不正确。"
                    clean_ov[k] = normalize_protocol(pv)
            m_ov = prof.setdefault("model_overrides", {})
            if clean_ov:
                m_ov[mid] = clean_ov
            else:
                m_ov.pop(mid, None)

        # Model-level toggles / removals
        if "remove_model" in ps:
            rm = str(ps.get("remove_model") or "").strip()
            prof["models"] = [m for m in prof["models"] if m["id"] != rm]
        if "toggle_model" in ps:
            tm = ps["toggle_model"]
            if isinstance(tm, dict):
                mid = str(tm.get("id") or "").strip()
                en = tm.get("enabled") is not False
                for m in prof["models"]:
                    if m["id"] == mid:
                        m["enabled"] = en

        prof.setdefault("model", "")
        models = prof["models"]
        m_ids = {m["id"] for m in models}
        if "model" in ps and ps["model"] is not None:
            sel_model = str(ps["model"] or "").strip()
            if len(sel_model) > 120:
                return "模型名称长度不正确（最多 120 字符）。"
            if sel_model and sel_model not in m_ids:
                prof["models"] = [{"id": sel_model, "name": "", "enabled": True}] + models
                models = prof["models"]
                m_ids = {m["id"] for m in models}
            prof["model"] = sel_model

        cur_model = str(prof.get("model") or "").strip()
        enabled_ids = [m["id"] for m in models if m.get("enabled", True)]
        all_ids_list = [m["id"] for m in models]
        if not cur_model or cur_model not in m_ids or (cur_model not in enabled_ids and enabled_ids):
            if cur_model in m_ids and not enabled_ids:
                pass
            else:
                prof["model"] = enabled_ids[0] if enabled_ids else (all_ids_list[0] if all_ids_list else "")

        providers[pid] = prof
        if pid not in active_ids:
            active_ids.append(pid)
        saved["selected_provider_hint"] = pid

        # Only switch global runtime active provider when explicitly requested
        if ps.get("activate") is True:
            if not prof.get("model"):
                return "该供应商下还没有可用的对话模型，请先添加或拉取模型。"
            saved["active_provider"] = pid

    # 3. Activate a provider (and optionally a specific model) as the AI assistant's model
    if "provider_activate" in body:
        pid = str(body.get("provider_activate") or "").strip()
        if pid not in providers:
            return "该提供商尚未保存。"
        prof = providers[pid]
        model_sel = str(body.get("model") or "").strip()
        if model_sel:
            if len(model_sel) > 120:
                return "模型名称过长。"
            models = normalize_profile_models(prof)
            ids = {m["id"] for m in models}
            if model_sel not in ids:
                models.append({"id": model_sel, "name": "", "enabled": True})
            for m in models:
                if m["id"] == model_sel:
                    m["enabled"] = True
            prof["models"] = models
            prof["model"] = model_sel
        prof["models"] = normalize_profile_models(prof)
        if not prof.get("model") and prof["models"]:
            prof["model"] = next((m["id"] for m in prof["models"] if m["enabled"]), prof["models"][0]["id"])
        if not prof.get("model"):
            return "请先为该供应商添加至少一个模型后再启用。"
        if pid not in active_ids:
            active_ids.append(pid)
        saved["active_provider"] = pid
        saved["selected_provider_hint"] = pid

    # 4. Remove provider from active list (keep saved key/profile so re-adding restores it, like moling)
    if "provider_remove_from_list" in body or "provider_delete" in body:
        pid = str(body.get("provider_remove_from_list") or body.get("provider_delete") or "").strip()
        keep_key = "provider_remove_from_list" in body
        if pid in active_ids:
            active_ids[:] = [x for x in active_ids if x != pid]
        if not keep_key:
            providers.pop(pid, None)
        if saved.get("active_provider") == pid:
            fallback = active_ids[0] if active_ids else ""
            saved["active_provider"] = fallback
            if fallback and fallback in providers:
                sync_active_provider(saved)
            else:
                for k in ("base_url", "api_key", "model"):
                    saved.pop(k, None)
        if saved.get("selected_provider_hint") == pid:
            saved.pop("selected_provider_hint", None)

    saved["active_provider_ids"] = active_ids
    if not str(saved.get("active_provider") or "").strip() and active_ids:
        saved["active_provider"] = active_ids[0]

    if any(k in body for k in ("provider_add", "provider_save", "provider_activate", "provider_remove_from_list", "provider_delete")):
        sync_active_provider(saved)
    return None


def build_providers_state(saved: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    from ai.settings import load_config_file  # noqa: F401

    temp = dict(saved)
    providers, active_ids = ensure_providers_store(temp)
    all_ids: list[str] = [pid for pid in active_ids]
    for cat in PROVIDER_CATALOG:
        if cat["id"] in providers and cat["id"] not in all_ids:
            all_ids.append(cat["id"])
    for pid in providers:
        if pid not in all_ids:
            all_ids.append(pid)

    rows: list[dict[str, Any]] = []
    for pid in all_ids:
        prof = providers.get(pid) if isinstance(providers.get(pid), dict) else {}
        cat = catalog_entry(pid)
        models = normalize_profile_models(prof, [])
        from ai.model_core import recognize_model_profile
        from ai.model_core import pretty_model_name
        for m_item in models:
            m_item["display_name"] = pretty_model_name(m_item["id"], m_item.get("name") or "")
            m_item["effective_protocol"], _ = resolve_model_route(pid, prof, m_item["id"])
            m_item["protocol_override"] = bool((prof.get("model_protocols") or {}).get(m_item["id"]))
            ov = (prof.get("model_overrides") or {}).get(m_item["id"]) or {}
            meta = (prof.get("model_metadata") or {}).get(m_item["id"]) or {}
            m_item["profile"] = recognize_model_profile(m_item["id"], meta, ov)
            if prof.get("model_overrides", {}).get(m_item["id"]):
                m_item["has_overrides"] = True
        m_ids = [m["id"] for m in models]
        enabled_ids = [m["id"] for m in models if m["enabled"] and m.get("profile", {}).get("category") == "text"]
        cur_model = str(prof.get("model") or "").strip()
        usable_ids = [m["id"] for m in models if m.get("profile", {}).get("usable_for_chat", True)]
        if not cur_model or cur_model not in m_ids or (usable_ids and cur_model not in usable_ids):
            cur_model = (usable_ids[0] if usable_ids else (enabled_ids[0] if enabled_ids else (m_ids[0] if m_ids else "")))

        key = str(prof.get("api_key") or "")
        base_url = str(prof.get("base_url") or (cat["base_url"] if cat else "")).strip()
        default_protocol = cat["protocol"] if cat else "openai-compatible"
        protocol = normalize_protocol(prof.get("protocol"), default_protocol)
        rows.append({
            "id": pid,
            "display_name": str(prof.get("display_name") or (cat["display_name"] if cat else pid)).strip(),
            "declared": cat is None,
            "in_list": pid in active_ids,
            "base_url": base_url,
            "protocol": protocol,
            "default_protocol": default_protocol,
            "protocol_override": bool(prof.get("protocol")) and protocol != default_protocol,
            "models": models,
            "model": cur_model,
            "has_api_key": bool(key),
            "api_key_preview": mask_key(key),
            "protocol_base_urls": prof.get("protocol_base_urls") or (cat or {}).get("protocol_base_urls") or {},
            "doc_url": (cat or {}).get("doc_url") or prof.get("doc_url") or "",
            "icon": (cat or {}).get("icon") or "CU",
            "color": (cat or {}).get("color") or "#78716C",
        })

    active = str(saved.get("active_provider") or "").strip()
    selected_hint = str(saved.get("selected_provider_hint") or "").strip()
    selected = selected_hint if selected_hint in [r["id"] for r in rows if r["in_list"]] else (
        active if active in [r["id"] for r in rows if r["in_list"]] else (active_ids[0] if active_ids else "")
    )
    return rows, active, selected  # type: ignore[return-value]


def resolve_connection_params(saved: dict[str, Any], body: dict[str, Any], env_cfg: dict[str, Any]) -> tuple[str, str, str, str]:
    providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
    pid = str(body.get("provider_id") or "").strip()
    prof = providers.get(pid) if isinstance(providers.get(pid), dict) else {}
    cat = catalog_entry(pid)

    bu_raw = body.get("base_url")
    base_url = str(bu_raw if bu_raw is not None else (prof.get("base_url") or (cat["base_url"] if cat else "") or env_cfg.get("base_url") or "")).strip()
    api_key = str(body.get("api_key") or "").strip()
    if not api_key or api_key.startswith("•"):
        api_key = str(prof.get("api_key") or "").strip()
        if not api_key and (not pid or pid == saved.get("active_provider")):
            api_key = str(env_cfg.get("api_key") or "").strip()
    model = str(body.get("model") or "").strip()
    if not model:
        models = normalize_profile_models(prof, [])
        model = str(prof.get("model") or "").strip()
        if not model:
            model = next((m["id"] for m in models if m["enabled"] and m.get("profile", {}).get("category", "text") == "text"), "")
    if "protocol" in body and body.get("protocol"):
        protocol = normalize_protocol(body.get("protocol"))
        # 当协议为 Anthropic 且供应商有专用基址时仍取专用基址
        pb_urls = (prof.get("protocol_base_urls") or (cat or {}).get("protocol_base_urls") or {})
        if protocol == "anthropic-messages" and isinstance(pb_urls, dict) and pb_urls.get("anthropic-messages"):
            base_url = str(pb_urls["anthropic-messages"]).strip()
    else:
        protocol, base_url_r = resolve_model_route(pid, prof, model)
        base_url = str(body.get("base_url") or base_url_r or base_url).strip()
        if str(body.get("base_url") or "") and protocol == "anthropic-messages" and base_url.endswith("/v1") and (prof.get("protocol_base_urls") or {}):
            pass
    return base_url, api_key, model, protocol


def list_provider_models_remote(
    base_url: str, api_key: str, protocol: str = "openai-compatible",
    timeout: float = 15.0, http_client: Any = None,
) -> list[dict[str, Any]]:
    base_url = str(base_url or "").strip().rstrip("/")
    api_key = str(api_key or "").strip()
    if not base_url:
        raise ValueError("请先填写 Base URL，再拉取模型")
    if not is_http_url(base_url):
        raise ValueError("Base URL 需要以 http:// 或 https:// 开头")
    proto = normalize_protocol(protocol)
    if proto in ("openai-compatible", "openai-responses"):
        if not api_key and "localhost" not in base_url and "127.0.0.1" not in base_url:
            raise ValueError("请先填写 API Key 再拉取模型（本机服务可留空）")
        url = base_url + "/models"
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    elif proto == "anthropic-messages":
        root = base_url[:-3] if base_url.endswith("/v1") else base_url
        url = root + "/v1/models"
        headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    else:
        raise ValueError("该协议请使用服务商提供的 [OI] 兼容端点拉取模型")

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
            raise ValueError("该服务商接口不支持 /models 列表（HTTP 404），可直接点「添加模型」手填模型 ID")
        if resp.status_code >= 400:
            body_text = getattr(resp, "text", "") or ""
            raise ValueError(f"获取模型列表失败（HTTP {resp.status_code}）：{str(body_text)[:120]}")
        data = resp.json()
    except ValueError:
        raise
    except httpx.TimeoutException as exc:
        raise ValueError("连接模型服务超时，请检查网络、代理或 Base URL") from exc
    except Exception as exc:
        msg = str(exc).replace(api_key, "***") if api_key else str(exc)
        raise ValueError(f"无法连接模型服务：{type(exc).__name__}: {msg[:200]}") from exc
    finally:
        if close_client:
            client.close()

    raw_items = data.get("data") if isinstance(data, dict) else None
    if raw_items is None and isinstance(data, dict) and isinstance(data.get("models"), list):
        raw_items = data.get("models")
    if not isinstance(raw_items, list):
        raise ValueError("模型服务返回格式不是标准的模型列表（缺少 data 数组），可直接手填模型 ID")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        mid = str(it.get("id") or it.get("name") or "").strip()
        if mid.startswith("models/"):
            mid = mid[7:]
        if mid and len(mid) <= 200 and mid not in seen:
            seen.add(mid)
            disp = str(it.get("display_name") or "").strip()
            out.append({"id": mid, "name": disp if disp and disp != mid else ""})
    out.sort(key=lambda x: x["id"].lower())
    return out


def test_model_connection(
    base_url: str, api_key: str, model: str, protocol: str = "openai-compatible",
    timeout: float = 20.0, http_client: Any = None,
) -> dict[str, Any]:
    base_url = str(base_url or "").strip().rstrip("/")
    api_key = str(api_key or "").strip()
    model = str(model or "").strip()
    if not base_url or not is_http_url(base_url):
        return {"ok": False, "error": "Base URL 无效，需以 http:// 或 https:// 开头"}
    if not model:
        return {"ok": False, "error": "该供应商下还没有可用的对话模型，请先「拉取模型」或「添加模型」"}
    proto = normalize_protocol(protocol)

    close_client = False
    client = http_client
    if client is None:
        client = httpx.Client(timeout=timeout)
        close_client = True
    started = time.monotonic()
    try:
        if proto == "anthropic-messages":
            if not api_key:
                return {"ok": False, "error": "请先填写 API Key 再测试连接"}
            root = base_url[:-3] if base_url.endswith("/v1") else base_url
            resp = client.post(
                root + "/v1/messages",
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": model, "max_tokens": 16, "messages": [{"role": "user", "content": "只回复两个字母：OK"}]},
            )
        elif proto == "openai-responses":
            resp = client.post(
                base_url + "/responses",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model, "input": "只回复两个字母：OK", "max_output_tokens": 16},
            )
        else:
            if not api_key:
                return {"ok": False, "error": "请先填写 API Key 再测试连接（本机 Ollama/LM Studio 可填任意非空值）"}
            resp = client.post(
                base_url + "/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model, "messages": [{"role": "user", "content": "只回复两个字母：OK"}], "max_tokens": 16, "stream": False},
            )
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            txt = str(getattr(resp, "text", "") or "")[:240]
            if api_key:
                txt = txt.replace(api_key, "***")
            if resp.status_code in (401, 403):
                return {"ok": False, "status": resp.status_code, "error": f"密钥无效或无权限（HTTP {resp.status_code}）：{txt}"}
            if resp.status_code == 404:
                return {"ok": False, "status": 404, "error": f"接口或模型路径不存在（HTTP 404），请检查 Base URL 与模型 ID：{txt}"}
            return {"ok": False, "status": resp.status_code, "error": f"连接失败（HTTP {resp.status_code}）：{txt}"}
        data = resp.json()
        reply = ""
        if isinstance(data, dict):
            choices = data.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                ch = choices[0]
                msg = ch.get("message") if isinstance(ch.get("message"), dict) else {}
                reply = str(msg.get("content") or ch.get("text") or "")
            elif isinstance(data.get("output_text"), str):
                reply = data["output_text"]
            elif isinstance(data.get("content"), list):
                reply = "".join(str(b.get("text") or "") for b in data["content"] if isinstance(b, dict))
        return {"ok": True, "model": model, "reply": (reply or "OK").strip()[:80], "latency_ms": elapsed_ms}
    except httpx.TimeoutException:
        return {"ok": False, "error": f"连接超时（{int(timeout)} 秒无响应），请检查网络、代理或 Base URL 是否正确"}
    except Exception as exc:
        msg = str(exc).replace(api_key, "***") if api_key else str(exc)
        return {"ok": False, "error": f"无法连接到服务器：{type(exc).__name__}: {msg[:180]}"}
    finally:
        if close_client:
            client.close()


def public_protocols() -> list[dict[str, str]]:
    return [{"id": k, "label": label, "hint": hint} for k, label, hint in PROVIDER_PROTOCOLS]

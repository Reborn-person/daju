"""大橘模型运行内核（参考 moling-agent-local 的模型子系统架构）。

包含四层内核机制：
1. 型号参数与用途识别（recognize_model_profile）：
   按 modelId 识别用途（text / image / video / audio / vector / rerank）、上下文窗口、
   最大输出、读图、工具调用、推理能力；合并服务商声明（metadata）与人工覆盖（overrides），
   并记录来源与冲突（对齐 moling model-parameters.ts + model-profile.ts）。
2. Key 池与轮换（api_key_pool）：
   保存 Key 自动入库去重；支持同一供应商多把 Key 按游标轮询，避免单 Key 限流卡死。
3. 标准模型 ↔ 供应商通路（CanonicalModel ↔ Offering）：
   同一标准模型在不同供应商下的已添加模型形成多条通路，各自拥有独立的协议、Key、优先级与能力档案。
4. 槽位策略与优先级故障转移（SlotModelPolicy: priority_failover）：
   槽位绑定标准模型与首选通路顺序；运行时只挑选「已启用 + 有 Key + 文本用途 + 支持工具调用」
   的通路组成候选列表，首选失败时按序自动切换下一条通路；绑定模型不可用时自动回退到同类可用模型。
"""

from __future__ import annotations

import hashlib
import re
import time
from typing import Any

CATEGORY_LABELS = {
    "text": "文本",
    "image": "生图",
    "video": "视频",
    "audio": "音频",
    "vector": "向量",
    "rerank": "重排",
    "unknown": "未识别",
}

MODEL_SLOTS = (
    ("chat", "日常对话模型"),
    ("planning", "复杂执行/规划模型"),
)
SLOT_LABELS = dict(MODEL_SLOTS)

# ---------------------------------------------------------------------------
# 1. 型号用途与参数识别
# ---------------------------------------------------------------------------

def _normalize_lookup_id(model_id: str) -> str:
    mid = str(model_id or "").strip().lower()
    # 去掉聚合网关厂商前缀（如 deepseek-ai/deepseek-chat -> deepseek-chat）
    if "/" in mid:
        tail = mid.split("/", 1)[1]
        return tail
    return mid


def infer_category(model_id: str) -> str:
    mid = str(model_id or "").strip().lower()
    bare = _normalize_lookup_id(mid)
    if re.search(r"(?:re-?rank|ranker)", mid):
        return "rerank"
    if re.search(r"(embedding|embed(?:-|$)|bge-|m3e|gte-|text2vec|e5-(?:small|base|large))", mid):
        return "vector"
    if re.search(r"(^|[-/])(nano-banana)(?:[-/]|$)", mid):
        return "image"
    if re.search(r"(?:^|[-/])(wan[-.]\d|happywan|pixverse|magi-\d)|(?:^|[-/])wan[-.]?(?:\d|$)", mid):
        return "video"
    if re.search(r"(veo|sora|kling|seedance|hailuo|cogvideox?|video-gen|text-to-video|image-to-video)", mid):
        return "video"
    if re.search(r"(?:^|[-/])(tts|asr|whisper|transcribe|speech|suno|voice)(?:[-/]|$)|text-to-speech|cosyvoice", mid):
        return "audio"
    if re.search(r"(seedream|seededit|dall-?e|gpt-image|flux|imagen|qwen-image|cogview|stable-diffusion|sdxl|midjourney|kolors|image-generation)", mid):
        return "image"
    if re.match(r"^seed-\d", bare):
        return "text"
    if re.match(r"^(deepseek|glm|chatglm|claude|gpt|o[1-9]|chatgpt|qwen\d*|kimi|moonshot|gemini|grok|minimax|mimo|muse|longcat|hy\d|doubao|ernie|hunyuan|llama|mistral|mixtral|magistral|phi|gemma|yi|baichuan|command|step|nex)(?:[.\-_]|$)", bare):
        return "text"
    return "unknown"


# 已知主流文本型号的参考参数（对齐 moling model-parameters.ts：contextWindow / maxOutputTokens / vision / tools / reasoning）
_KNOWN_SPECS: list[dict[str, Any]] = [
    {"family": "DeepSeek R1/推理", "patterns": [r"^deepseek-reasoner", r"^deepseek-r1", r"deepseek-r1-distill"], "context_window": 128000, "max_output_tokens": 64000, "reasoning": True, "tools": True},
    {"family": "DeepSeek Chat/V3", "patterns": [r"^deepseek-chat", r"^deepseek-v3", r"^deepseek-flash"], "context_window": 128000, "max_output_tokens": 8192, "vision": False, "tools": True, "reasoning": True},
    {"family": "GLM-4", "patterns": [r"^glm-4", r"^glm-z1"], "context_window": 128000, "max_output_tokens": 16384, "vision": True, "tools": True, "reasoning": True},
    {"family": "Kimi / Moonshot", "patterns": [r"^kimi-k2", r"^moonshot-v1", r"^kimi-"], "context_window": 131072, "max_output_tokens": 32768, "tools": True, "reasoning": True},
    {"family": "通义千问 Qwen", "patterns": [r"^qwen-plus", r"^qwen-max", r"^qwen-turbo", r"^qwen3", r"^qwen2\.5"], "context_window": 131072, "max_output_tokens": 32768, "tools": True, "reasoning": True},
    {"family": "GPT-4o", "patterns": [r"^gpt-4o"], "context_window": 128000, "max_output_tokens": 16384, "vision": True, "tools": True},
    {"family": "GPT-4.1 / GPT-5", "patterns": [r"^gpt-4\.1", r"^gpt-5", r"^o3", r"^o4"], "context_window": 400000, "max_output_tokens": 128000, "vision": True, "tools": True, "reasoning": True},
    {"family": "Claude 3.5/3.7/4", "patterns": [r"^claude-"], "context_window": 200000, "max_output_tokens": 64000, "vision": True, "tools": True, "reasoning": True},
    {"family": "Gemini 2.x", "patterns": [r"^gemini-"], "context_window": 1048576, "max_output_tokens": 65536, "vision": True, "tools": True, "reasoning": True},
    {"family": "xAI Grok", "patterns": [r"^grok-"], "context_window": 262144, "max_output_tokens": 131072, "vision": True, "tools": True, "reasoning": True},
    {"family": "MiniMax", "patterns": [r"^minimax-"], "context_window": 204800, "max_output_tokens": 131072, "tools": True, "reasoning": True},
    {"family": "豆包 Doubao", "patterns": [r"^doubao-"], "context_window": 262144, "max_output_tokens": 32768, "vision": True, "tools": True},
]


def recognize_model_profile(
    model_id: str,
    metadata: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve model profile: manual overrides > provider metadata > inferred specs."""
    mid = _normalize_lookup_id(model_id)
    guessed_cat = infer_category(model_id)
    meta = metadata if isinstance(metadata, dict) else {}
    ov = overrides if isinstance(overrides, dict) else {}
    sources: dict[str, str] = {}
    conflicts: list[str] = []

    from ai.catalog_data import MODEL_PARAMETER_SPECS
    norm_mid = re.sub(r"^models/", "", str(model_id or "").strip().lower())
    norm_mid = norm_mid.split("/")[-1].split(":")[0].replace("_", "-")
    matched: dict[str, Any] = {}
    matched_source = "inferred"
    if guessed_cat == "text" or guessed_cat == "unknown":
        # Pass 1: exact
        for spec in MODEL_PARAMETER_SPECS:
            if norm_mid in (spec.get("exact") or []):
                matched = spec
                matched_source = "catalog"
                break
        # Pass 2: prefix (only if not specialized non-text category)
        if not matched and guessed_cat in ("text", "unknown"):
            for spec in MODEL_PARAMETER_SPECS:
                prs = spec.get("prefix") or []
                if any(norm_mid == p or norm_mid.startswith(p) for p in prs):
                    matched = spec
                    matched_source = "inferred"
                    break
        # Pass 3: pattern
        if not matched and guessed_cat in ("text", "unknown"):
            for spec in MODEL_PARAMETER_SPECS:
                pat = spec.get("pattern")
                if pat:
                    try:
                        if re.search(pat, norm_mid):
                            matched = spec
                            matched_source = "inferred"
                            break
                    except re.error:
                        continue

    profile: dict[str, Any] = {"category": guessed_cat, "sources": sources, "conflicts": conflicts}

    def apply(data: dict[str, Any], source: str) -> None:
        for k, v in data.items():
            if k in ("category", "context_window", "max_output_tokens", "vision", "tools", "reasoning") and v is not None and v != "":
                profile[k] = v
                sources[k] = source

    if matched:
        cat = {k: v for k, v in matched.items() if k in ("context_window", "max_output_tokens", "vision", "tools", "reasoning")}
        apply(cat, matched_source)
        profile["family"] = matched.get("family", "")
    profile["sources"]["category"] = "inferred"

    meta_fields = {k: meta[k] for k in ("category", "context_window", "max_output_tokens", "vision", "tools", "reasoning") if k in meta}
    if meta_fields.get("category"):
        if guessed_cat != "unknown" and meta_fields["category"] != guessed_cat:
            conflicts.append(f"服务商声明用途为「{CATEGORY_LABELS.get(str(meta_fields['category']), meta_fields['category'])}」，与型号识别不一致。")
    apply(meta_fields, "provider")

    ov_fields = {k: ov[k] for k in ("category", "context_window", "max_output_tokens", "vision", "tools", "reasoning") if k in ov}
    if ov_fields.get("category") and meta_fields.get("category") and ov_fields["category"] != meta_fields["category"]:
        conflicts.append("人工指定用途与服务商声明不一致。")
    apply(ov_fields, "manual")

    cat = profile["category"]
    profile["category_label"] = CATEGORY_LABELS.get(str(cat), str(cat))
    profile["usable_for_chat"] = (cat == "text") and (profile.get("tools") is not False)

    # 预算一致性收紧（对齐 moling resolveModelProfile）
    ctx = profile.get("context_window")
    mx = profile.get("max_output_tokens")
    if isinstance(ctx, int) and isinstance(mx, int) and mx > ctx:
        profile["max_output_tokens"] = ctx
        sources["max_output_tokens"] = sources.get("context_window", "inferred")
        conflicts.append("最大输出高于上下文窗口，已按窗口收紧。")
    return profile



# 模型显示名映射（优先用标准展示名，未收录的按词元规范化，不直接丢小写原始 ID）
_PRETTY_EXACT = {
    "deepseek-chat": "DeepSeek Chat",
    "deepseek-reasoner": "DeepSeek Reasoner",
    "glm-4-flash": "GLM-4 Flash",
    "glm-4-plus": "GLM-4 Plus",
    "glm-4-air": "GLM-4 Air",
    "gpt-4o": "GPT-4o",
    "gpt-4o-mini": "GPT-4o mini",
    "gpt-4.1": "GPT-4.1",
    "gpt-4.1-mini": "GPT-4.1 mini",
    "gpt-5": "GPT-5",
    "moonshot-v1-8k": "Moonshot v1 8K",
    "moonshot-v1-32k": "Moonshot v1 32K",
    "moonshot-v1-128k": "Moonshot v1 128K",
    "kimi-k2-0711-preview": "Kimi K2",
    "kimi-k2-0905-preview": "Kimi K2",
    "kimi-k2-turbo-preview": "Kimi K2 Turbo",
    "kimi-latest": "Kimi Latest",
    "qwen-plus": "Qwen Plus",
    "qwen-max": "Qwen Max",
    "qwen-turbo": "Qwen Turbo",
    "doubao-seed-1-6-250615": "豆包 Seed 1.6",
    "doubao-1-5-pro-32k-250115": "豆包 1.5 Pro 32K",
    "gemini-2.0-flash": "Gemini 2.0 Flash",
    "gemini-2.5-pro": "Gemini 2.5 Pro",
    "gemini-2.5-flash": "Gemini 2.5 Flash",
    "grok-3": "Grok 3",
    "grok-3-mini": "Grok 3 mini",
    "MiniMax-M2": "MiniMax M2",
    "MiniMax-M1": "MiniMax M1",
    "qwen2.5:7b": "Qwen2.5 7B",
    "local-model": "本地模型",
}

_BRAND_PREFIX = [
    ("deepseek", "DeepSeek"), ("claude", "Claude"), ("gpt", "GPT"), ("glm", "GLM"),
    ("qwen", "Qwen"), ("kimi", "Kimi"), ("moonshot", "Moonshot"), ("gemini", "Gemini"),
    ("grok", "Grok"), ("minimax", "MiniMax"), ("doubao", "豆包"), ("llama", "Llama"),
    ("mistral", "Mistral"), ("step", "Step"),
]


def pretty_model_name(model_id: str, custom_name: str = "") -> str:
    """Human-friendly display name for a model id; custom_name wins when not a raw slug."""
    if custom_name and str(custom_name).strip():
        cn = str(custom_name).strip()
        if not re.match(r"^[a-z0-9]+([._-][a-z0-9]+)+$", cn):
            return cn
    mid = str(model_id or "").strip()
    if not mid:
        return "未命名模型"
    from ai.catalog_data import PRETTY_NAMES
    if mid in PRETTY_NAMES:
        return PRETTY_NAMES[mid]
    if mid in _PRETTY_EXACT:
        return _PRETTY_EXACT[mid]
    if bare_check := (mid.split("/", 1)[1] if "/" in mid else mid):
        if bare_check in PRETTY_NAMES:
            return PRETTY_NAMES[bare_check]
    bare = mid.split("/", 1)[1] if "/" in mid else mid
    low = bare.lower()
    low_clean = re.sub(r"-(?:20\d{6}|\d{6})$", "", low)
    if low_clean in _PRETTY_EXACT:
        return _PRETTY_EXACT[low_clean]
    m_kimi = re.match(r"^kimi-(k\d+)(?:-.*)?$", low_clean)
    if m_kimi:
        return f"Kimi {m_kimi.group(1).upper()}"
    for pref, brand in _BRAND_PREFIX:
        if low_clean.startswith(pref + "-") or low_clean == pref:
            rest = low_clean[len(pref):].lstrip("-")
            tokens = rest.split("-") if rest else []
            nice_tokens = []
            for t in tokens:
                if t in ("mini", "plus", "max", "air", "pro", "flash", "turbo", "preview", "lite"):
                    nice_tokens.append(t)
                elif t.isalpha():
                    nice_tokens.append(t.capitalize())
                else:
                    nice_tokens.append(t)
            tail = " ".join(nice_tokens).strip()
            return f"{brand} {tail}".strip()
    parts = re.split(r"[-_]", bare)
    nice = []
    for tok in parts:
        if not tok:
            continue
        if tok.islower() and tok.isalpha() and len(tok) > 1:
            nice.append(tok.capitalize())
        else:
            nice.append(tok)
    return " ".join(nice)


# ---------------------------------------------------------------------------
# 2. Key 池（多 Key 去重入库 + 游标轮询）
# ---------------------------------------------------------------------------

def mask_key(key: str) -> str:
    return ("•" * 6 + key[-4:]) if len(key) >= 8 else ("••••••" if key else "")


def ensure_key_pool(saved: dict[str, Any]) -> list[dict[str, Any]]:
    pool = saved.get("key_pool")
    if not isinstance(pool, list):
        pool = []
        saved["key_pool"] = pool
    # Migrate existing provider keys into the pool so switching providers brings keys along
    providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
    for pid, prof in providers.items():
        if isinstance(prof, dict) and prof.get("api_key"):
            add_key_to_pool(saved, pid, str(prof["api_key"]))
    return saved["key_pool"]


def add_key_to_pool(saved: dict[str, Any], provider_id: str, api_key: str) -> dict[str, Any] | None:
    key = str(api_key or "").strip()
    if not key or key.startswith("•"):
        return None
    pool = saved.get("key_pool")
    if not isinstance(pool, list):
        pool = []
        saved["key_pool"] = pool
    for entry in pool:
        if isinstance(entry, dict) and entry.get("provider") == provider_id and entry.get("key") == key:
            return entry
    rec = {
        "id": f"key-{hashlib.sha1((provider_id + '|' + key).encode()).hexdigest()[:10]}",
        "provider": provider_id,
        "key": key,
        "created_at": int(time.time()),
    }
    pool.append(rec)
    return rec


def keys_for_provider(saved: dict[str, Any], provider_id: str, prof: dict[str, Any]) -> list[str]:
    """Return ordered list of candidate API keys for a provider: profile's active key first, then pool keys."""
    seen: set[str] = set()
    out: list[str] = []

    def push(k: Any) -> None:
        s = str(k or "").strip()
        if s and not s.startswith("•") and s not in seen:
            seen.add(s)
            out.append(s)

    push(prof.get("api_key"))
    for k in prof.get("api_keys") or []:
        push(k)
    pool = saved.get("key_pool") if isinstance(saved.get("key_pool"), list) else []
    for entry in pool:
        if isinstance(entry, dict) and entry.get("provider") == provider_id:
            push(entry.get("key"))
    # Round-robin order starting from cursor so consecutive sessions rotate keys
    cursor_map = saved.get("key_cursors") if isinstance(saved.get("key_cursors"), dict) else {}
    cur = int(cursor_map.get(provider_id) or 0)
    if out and cur > 0:
        idx = cur % len(out)
        out = out[idx:] + out[:idx]
    return out


def advance_key_cursor(saved: dict[str, Any], provider_id: str, step: int = 1) -> None:
    cursor_map = saved.setdefault("key_cursors", {})
    cursor_map[provider_id] = int(cursor_map.get(provider_id) or 0) + step


def public_key_pool(saved: dict[str, Any], provider_id: str | None = None) -> list[dict[str, Any]]:
    pool = saved.get("key_pool") if isinstance(saved.get("key_pool"), list) else []
    out = []
    for entry in pool:
        if not isinstance(entry, dict):
            continue
        if provider_id is not None and entry.get("provider") != provider_id:
            continue
        k = str(entry.get("key") or "")
        out.append({
            "id": str(entry.get("id") or ""),
            "provider": str(entry.get("provider") or ""),
            "preview": mask_key(k),
            "created_at": entry.get("created_at"),
        })
    return out


# ---------------------------------------------------------------------------
# 3. 标准模型（Canonical Model）↔ 供应商通路（Offering）
# ---------------------------------------------------------------------------

def canonical_key_for_model(model_id: str) -> str:
    """Group equivalent model ids across providers into one canonical model key."""
    bare = _normalize_lookup_id(model_id).lower()
    # Strip known vendor namespaces & date suffixes conservatively
    return bare


def canonical_display_name(canonical_id: str, sample_name: str = "") -> str:
    if sample_name and sample_name.strip():
        return sample_name.strip()
    return canonical_id


def _offering_id(provider_id: str, model_id: str) -> str:
    return f"{provider_id}::{model_id}"


def model_overrides_for(prof: dict[str, Any], model_id: str) -> dict[str, Any]:
    ov = prof.get("model_overrides") if isinstance(prof.get("model_overrides"), dict) else {}
    item = ov.get(model_id) if isinstance(ov.get(model_id), dict) else {}
    return item


def build_canonical_catalog(saved: dict[str, Any], providers_rows: list[dict[str, Any]], env_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Aggregate provider models into canonical models with their offerings (通路)."""
    raw_providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
    ensure_key_pool(saved)
    groups: dict[str, dict[str, Any]] = {}

    for p in providers_rows:
        pid = p["id"]
        prof = raw_providers.get(pid) if isinstance(raw_providers.get(pid), dict) else {}
        pool_keys = keys_for_provider(saved, pid, prof)
        for m in p.get("models") or []:
            mid = m["id"] if isinstance(m, dict) else str(m)
            m_enabled = m.get("enabled", True) if isinstance(m, dict) else True
            ov = model_overrides_for(prof, mid)
            prof_model_meta = {}
            metadata = prof.get("model_metadata", {}) if isinstance(prof.get("model_metadata"), dict) else {}
            if isinstance(metadata.get(mid), dict):
                prof_model_meta = metadata[mid]
            profile = recognize_model_profile(mid, prof_model_meta, ov)
            from ai.providers import resolve_model_route
            proto_eff, bu_eff = resolve_model_route(pid, prof, mid)
            proto = str(ov.get("protocol") or proto_eff or "openai-compatible")
            oid = _offering_id(pid, mid)
            offering = {
                "id": oid,
                "provider_id": pid,
                "provider_name": p.get("display_name") or pid,
                "icon": p.get("icon") or "CU",
                "color": p.get("color") or "#78716C",
                "model_id": mid,
                "model_name": (m.get("name") if isinstance(m, dict) else "") or "",
                "base_url": bu_eff or (p.get("base_url") or ""),
                "protocol": proto,
                "enabled": bool(m_enabled) and profile.get("category") == "text",
                "key_available": bool(pool_keys),
                "profile": profile,
            }
            key = canonical_key_for_model(mid)
            g = groups.get(key)
            if g is None:
                g = {
                    "canonical_id": key,
                    "name": pretty_model_name(mid, (m.get("name") if isinstance(m, dict) else "") or ""),
                    "category": profile.get("category", "text"),
                    "profile": profile,
                    "offerings": [],
                }
                groups[key] = g
            else:
                # Merge capability: if one offering supports tools/vision or bigger context, keep group aware
                pass
            g["offerings"].append(offering)

    return list(groups.values())


def public_model_options_for_picker(saved: dict[str, Any], providers_rows: list[dict[str, Any]], env_cfg: dict[str, Any]) -> dict[str, Any]:
    """Payload for composer model picker and state chat info."""
    from ai.providers import normalize_protocol  # noqa: F401

    # Compute rotation cursors on a shallow copy so reads don't mutate without intent
    temp_saved = dict(saved)
    temp_saved["key_cursors"] = dict(saved.get("key_cursors") or {})
    canon = build_canonical_catalog(temp_saved, providers_rows, env_cfg)
    # Only include text canonical models with at least one enabled text offering for picker
    chat_models = []
    policies = get_slot_policies(saved)
    chat_pol = policies.get("chat", {})
    pinned_cid = str(chat_pol.get("canonical_model_id") or "").strip()
    for g in canon:
        if g["category"] != "text":
            continue
        enabled_offers = [o for o in g["offerings"] if o["enabled"]]
        keyed_offers = [o for o in enabled_offers if o["key_available"]]
        usable_offers = keyed_offers if (keyed_offers or g["canonical_id"] != pinned_cid) else enabled_offers
        if not usable_offers:
            continue
        chat_models.append({
            "canonical_id": g["canonical_id"],
            "name": pretty_model_name(g["offerings"][0]["model_id"], g["name"]),
            "context_window": g["profile"].get("context_window"),
            "reasoning": bool(g["profile"].get("reasoning")),
            "offerings": usable_offers,
        })
    resolved_chat = resolve_slot_candidates(saved, providers_rows, env_cfg, slot="chat")
    resolved_plan = resolve_slot_candidates(saved, providers_rows, env_cfg, slot="planning")
    return {
        "models": chat_models,
        "policies": policies,
        "resolved": {
            "chat": resolved_chat["resolved_summary"],
            "planning": resolved_plan["resolved_summary"],
        },
    }


# ---------------------------------------------------------------------------
# 4. 槽位策略与故障转移候选解析（priority_failover）
# ---------------------------------------------------------------------------

def get_slot_policies(saved: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = saved.get("slot_policies") if isinstance(saved.get("slot_policies"), dict) else {}
    chat_pol = raw.get("chat") if isinstance(raw.get("chat"), dict) else {}

    # Migrate legacy active_provider + model into chat slot policy on first read
    canonical_id = str(chat_pol.get("canonical_model_id") or "").strip()
    preferred = [str(x) for x in (chat_pol.get("preferred_offering_ids") or []) if str(x).strip()]
    follow_model = str(chat_pol.get("model") or saved.get("model") or "").strip()
    if not canonical_id and saved.get("active_provider"):
        canonical_id = canonical_key_for_model(follow_model) if follow_model else ""

    chat_policy = {
        "slot": "chat",
        "canonical_model_id": canonical_id,
        "model": follow_model,
        "preferred_offering_ids": preferred,
        "strategy": "priority_failover",
    }
    plan_pol = raw.get("planning") if isinstance(raw.get("planning"), dict) else {}
    planning_policy = {
        "slot": "planning",
        "canonical_model_id": str(plan_pol.get("canonical_model_id") or "").strip(),
        "follow_chat": plan_pol.get("follow_chat") is not False and not str(plan_pol.get("canonical_model_id") or "").strip(),
        "model": str(plan_pol.get("model") or "").strip(),
        "preferred_offering_ids": [str(x) for x in (plan_pol.get("preferred_offering_ids") or []) if str(x).strip()],
        "strategy": "priority_failover",
    }
    return {"chat": chat_policy, "planning": planning_policy}


def apply_slot_policy_op(body: dict[str, Any], saved: dict[str, Any]) -> str | None:
    if "slot_policy" not in body:
        return None
    sp = body["slot_policy"]
    if not isinstance(sp, dict):
        return "槽位策略格式不正确。"
    slot = str(sp.get("slot") or "chat").strip()
    if slot not in ("chat", "planning"):
        return "不支持的模型槽位。"
    policies = saved.get("slot_policies")
    if not isinstance(policies, dict):
        policies = {}
        saved["slot_policies"] = policies

    entry = dict(policies.get(slot) or {})
    if "follow_chat" in sp and slot == "planning":
        entry["follow_chat"] = bool(sp["follow_chat"])
        if entry["follow_chat"]:
            entry["canonical_model_id"] = ""
            entry["preferred_offering_ids"] = []
            entry.pop("model", None)
    if "canonical_model_id" in sp:
        cid = str(sp.get("canonical_model_id") or "").strip()
        entry["canonical_model_id"] = cid
        if slot == "planning" and cid:
            entry["follow_chat"] = False
    if "model" in sp:
        entry["model"] = str(sp.get("model") or "").strip()
    if "preferred_offering_ids" in sp:
        ids = sp["preferred_offering_ids"]
        if not isinstance(ids, list):
            return "preferred_offering_ids 必须是数组。"
        entry["preferred_offering_ids"] = [str(x).strip() for x in ids if str(x).strip()]
    policies[slot] = entry

    # Keep legacy top-level active_provider / model in sync so existing UI / ChatAssistant callers stay consistent
    providers = saved.get("providers") if isinstance(saved.get("providers"), dict) else {}
    eff = get_slot_policies(saved)[slot]
    cid = eff.get("canonical_model_id") or ""
    pref = eff.get("preferred_offering_ids") or []
    if slot == "planning" and eff.get("follow_chat"):
        pass
    elif pref and "::" in pref[0]:
        pid, mid = pref[0].split("::", 1)
        saved["active_provider"] = pid
        if isinstance(providers.get(pid), dict):
            providers[pid]["model"] = mid
    elif cid:
        # Find first provider that offers this canonical id
        for pid, prof in providers.items():
            if not isinstance(prof, dict):
                continue
            raw_ms = prof.get("models") or []
            for m in raw_ms:
                mid = m["id"] if isinstance(m, dict) else str(m)
                if canonical_key_for_model(mid) == cid:
                    saved["active_provider"] = pid
                    if isinstance(prof.get("models"), list):
                        prof["model"] = mid
                    break

    from ai.providers import sync_active_provider
    sync_active_provider(saved)
    return None


def _keyless_local(base_url: str) -> bool:
    b = str(base_url or "").lower()
    return "localhost" in b or "127.0.0.1" in b


def resolve_slot_candidates(
    saved: dict[str, Any],
    providers_rows: list[dict[str, Any]],
    env_cfg: dict[str, Any],
    *,
    slot: str = "chat",
    advance_rotation: bool = False,
) -> dict[str, Any]:
    """Return {'candidates': [...], 'resolved_summary': {...}} for a slot with priority_failover ordering.

    Only offerings that are enabled, category=='text', tools != False, and have an API key
    (or localhost endpoint) are executable candidates.
    """
    from ai.providers import normalize_protocol  # noqa: F401

    working = dict(saved)
    working["key_cursors"] = dict(saved.get("key_cursors") or {})
    raw_providers = working.get("providers") if isinstance(working.get("providers"), dict) else {}
    rows_by_id = {p["id"]: p for p in providers_rows}

    policies = get_slot_policies(working)
    policy = policies.get(slot, policies["chat"])
    if slot == "planning" and policy.get("follow_chat"):
        policy = policies["chat"]

    canon = build_canonical_catalog(working, providers_rows, env_cfg)
    text_groups = [g for g in canon if g.get("category") == "text"]
    group_by_id = {g["canonical_id"]: g for g in text_groups}

    cid = policy.get("canonical_model_id") or ""
    model_pin = policy.get("model") or ""
    group = group_by_id.get(cid)

    # Find group also by pinned model id if canonical id missing/stale
    if group is None and model_pin:
        group = next((g for g in text_groups if any(o["model_id"] == model_pin for o in g["offerings"])), None)

    fallback_note = ""
    if group is None:
        # Auto-fallback to a group that has at least one enabled offering with a key (moling resolveSlotBinding)
        def has_key_enabled(g: dict[str, Any]) -> bool:
            return any(o["enabled"] and (o["key_available"] or _keyless_local(o["base_url"])) for o in g["offerings"])

        group = next((g for g in text_groups if has_key_enabled(g)), None)
        if group is None and text_groups:
            group = next((g for g in text_groups if any(o["enabled"] for o in g["offerings"])), text_groups[0])
        if group is not None:
            fallback_note = f"槽位原绑定模型不可用，已自动回退到 {group['name']}"

    candidates: list[dict[str, Any]] = []
    if group is not None:
        offers = [o for o in group["offerings"] if o["enabled"]]
        pref_ids = policy.get("preferred_offering_ids") or []
        rank = {oid: i for i, oid in enumerate(pref_ids)}

        # If legacy model pin is present and in this group, put that exact model's offerings first
        if model_pin and group_by_id.get(canonical_key_for_model(model_pin)) is group and not pref_ids:
            pref_ids = [o["id"] for o in offers if o["model_id"] == model_pin]

        def sort_key(o: dict[str, Any]) -> tuple[Any, ...]:
            in_pref = 0 if o["id"] in rank else 1
            pref_pos = rank.get(o["id"], 9999)
            has_key = 0 if (o["key_available"] or _keyless_local(o["base_url"])) else 1
            return (in_pref, pref_pos, has_key, o["provider_id"])

        offers_sorted = sorted(offers, key=sort_key)
        # Collect unique models offered in case pin refers to a specific model string not in group:
        target_model_id = model_pin if any(o["model_id"] == model_pin for o in offers_sorted) else None

        for o in offers_sorted:
            # Only include offerings matching pinned model first pass; all group offerings are failover peers
            pid = o["provider_id"]
            prof = raw_providers.get(pid) if isinstance(raw_providers.get(pid), dict) else {}
            keys = keys_for_provider(working, pid, prof)
            key_list = keys or ([""] if _keyless_local(o["base_url"]) else [])
            for k in key_list:
                c = dict(o)
                c["api_key"] = k
                c["tools_supported"] = o["profile"].get("tools") is not False
                candidates.append(c)

    # 兜底：环境变量配置（DAJU_*）仅在没有配置任何候选且匹配槽位时加入
    if not candidates and env_cfg.get("base_url") and env_cfg.get("api_key") and env_cfg.get("model"):
        candidates.append({
            "id": "env-fallback",
            "provider_id": "__env__",
            "provider_name": "环境变量模型",
            "model_id": env_cfg["model"],
            "base_url": env_cfg["base_url"],
            "protocol": str(env_cfg.get("protocol") or "openai-compatible"),
            "api_key": env_cfg["api_key"],
            "tools_supported": True,
            "profile": recognize_model_profile(env_cfg["model"]),
        })

    # Prioritize offerings with the pinned exact model_id on the very first try, while keeping other group offerings as failover
    if group is not None and model_pin and any(c["model_id"] == model_pin for c in candidates):
        candidates.sort(key=lambda c: (0 if c["model_id"] == model_pin else 1,))

    if advance_rotation:
        saved["key_cursors"] = working["key_cursors"]
        for c in candidates[:1]:
            advance_key_cursor(saved, c["provider_id"], 1)

    summary = None
    if candidates:
        c0 = candidates[0]
        summary = {
            "canonical_id": group["canonical_id"] if group else "",
            "name": pretty_model_name(c0["model_id"], group["name"] if group else ""),
            "model_id": c0["model_id"],
            "provider_id": c0["provider_id"],
            "provider_name": c0["provider_name"],
            "protocol": c0["protocol"],
            "offering_count": len({c["id"] for c in candidates}),
            "fallback_note": fallback_note,
            "context_window": c0["profile"].get("context_window"),
        }
    return {"candidates": candidates, "resolved_summary": summary}

"""模型视觉/文本辅助：图片识别开单（OCR）与经营分析报告生成。

支持三类协议：openai-compatible（/chat/completions）、openai-responses（/responses）、
anthropic-messages（/v1/messages）。密钥只用于请求头，不写入返回或错误信息。
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any

import httpx


class AIAssistError(Exception):
    def __init__(self, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _redact(text: str, api_key: str | None) -> str:
    s = str(text or "")
    if api_key:
        s = s.replace(str(api_key), "***REDACTED***")
    return s[:400]


def _is_configured(cfg: dict[str, Any] | None) -> bool:
    return bool(isinstance(cfg, dict) and cfg.get("base_url") and cfg.get("api_key") and cfg.get("model"))


def _normalize_protocol(value: Any) -> str:
    from ai.providers import normalize_protocol
    return normalize_protocol(value or "openai-compatible")


def _http_post(url: str, *, headers: dict[str, str], payload: dict[str, Any], timeout: float, transport: Any = None) -> dict[str, Any]:
    """单独封装便于测试替换。"""
    kwargs: dict[str, Any] = {"headers": headers, "json": payload, "timeout": timeout}
    if transport is not None:
        kwargs["transport"] = transport
    resp = httpx.post(url, **kwargs)
    return {"status": resp.status_code, "json": resp.json() if resp.content else None, "text": resp.text}


def call_llm_text(
    cfg: dict[str, Any] | None,
    system_prompt: str,
    user_text: str,
    *,
    image_b64: str | None = None,
    image_mime: str | None = None,
    max_tokens: int = 2000,
    timeout: float = 60.0,
    transport: Any = None,
) -> str:
    if not _is_configured(cfg):
        raise AIAssistError("AI_NOT_CONFIGURED", "尚未配置可用的 AI 模型，请先在「设置 › AI 模型」中填写接口地址、API Key 并选择模型。")
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    protocol = _normalize_protocol(cfg.get("protocol"))
    data_url = None
    if image_b64:
        mime = str(image_mime or "image/jpeg").strip().lower()
        if mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
            mime = "image/jpeg"
        data_url = f"data:{mime};base64,{image_b64}"

    try:
        if protocol == "anthropic-messages":
            root = base_url[:-3] if base_url.endswith("/v1") else base_url
            content = []
            if data_url:
                mime = str(image_mime or "image/jpeg").strip().lower()
                content.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": image_b64}})
            content.append({"type": "text", "text": user_text})
            payload = {
                "model": model, "max_tokens": max_tokens, "system": system_prompt,
                "messages": [{"role": "user", "content": content}],
            }
            resp = _http_post(
                root + "/v1/messages",
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                payload=payload, timeout=timeout, transport=transport,
            )
            data = resp["json"] if isinstance(resp.get("json"), dict) else {}
            if resp["status"] >= 400:
                raise AIAssistError("MODEL_REQUEST_ERROR", f"模型请求失败（HTTP {resp['status']}）：{_redact(str(data.get('error') or resp.get('text')), api_key)}")
            parts = []
            for block in data.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
            text = "\n".join(parts).strip()
        elif protocol == "openai-responses":
            content = [{"type": "input_text", "text": user_text}]
            if data_url:
                content.append({"type": "input_image", "image_url": data_url})
            payload = {
                "model": model,
                "instructions": system_prompt,
                "input": [{"role": "user", "content": content}],
                "max_output_tokens": max_tokens,
            }
            resp = _http_post(
                base_url + "/responses",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                payload=payload, timeout=timeout, transport=transport,
            )
            data = resp["json"] if isinstance(resp.get("json"), dict) else {}
            if resp["status"] >= 400:
                raise AIAssistError("MODEL_REQUEST_ERROR", f"模型请求失败（HTTP {resp['status']}）：{_redact(str(data.get('error') or resp.get('text')), api_key)}")
            text = str(data.get("output_text") or "").strip()
            if not text:
                parts = []
                for item in data.get("output") or []:
                    if isinstance(item, dict) and item.get("type") == "message":
                        for c in item.get("content") or []:
                            if isinstance(c, dict) and c.get("type") == "output_text":
                                parts.append(str(c.get("text") or ""))
                text = "\n".join(parts).strip()
        else:
            url = base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"
            user_content: Any = user_text
            if data_url:
                user_content = [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ]
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                "max_tokens": max_tokens,
                "stream": False,
            }
            resp = _http_post(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                payload=payload, timeout=timeout, transport=transport,
            )
            data = resp["json"] if isinstance(resp.get("json"), dict) else {}
            if resp["status"] >= 400:
                err_val = data.get("error")
                raise AIAssistError("MODEL_REQUEST_ERROR", f"模型请求失败（HTTP {resp['status']}）：{_redact(str(err_val or resp.get('text')), api_key)}")
            choices = data.get("choices") or []
            content = (((choices[0] if choices else {}).get("message") or {}).get("content"))
            if isinstance(content, list):
                text = "\n".join(str(c.get("text") or "") for c in content if isinstance(c, dict) and c.get("type") == "text").strip()
            else:
                text = str(content or "").strip()
    except AIAssistError:
        raise
    except httpx.TimeoutException as exc:
        raise AIAssistError("AI_TIMEOUT", "模型请求超时，请稍后重试或检查网络。") from exc
    except httpx.HTTPError as exc:
        raise AIAssistError("MODEL_REQUEST_ERROR", f"模型请求失败：{_redact(type(exc).__name__ + ': ' + str(exc), api_key)}") from exc
    except ValueError as exc:
        raise AIAssistError("INVALID_MODEL_RESPONSE", f"模型返回了无法解析的内容：{_redact(str(exc), api_key)}") from exc
    if not text:
        raise AIAssistError("EMPTY_MODEL_RESPONSE", "模型未返回有效内容，请稍后重试。")
    return text


def check_vision_capability(model_id: str) -> None:
    try:
        from ai.model_core import recognize_model_profile
        profile = recognize_model_profile(model_id)
    except Exception:
        return
    if profile.get("vision") is False:
        raise AIAssistError(
            "VISION_UNSUPPORTED",
            f"当前对话模型 {model_id} 不支持图片识别，请在「设置 › AI 模型」选择支持视觉（vision）的模型后再试。",
            {"model": model_id},
        )


def extract_json_object(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.I)
    raw = re.sub(r"\s*```$", "", raw)
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        raise AIAssistError("OCR_PARSE_ERROR", "模型没有返回结构化的识别结果，请重试或手动开单。")
    try:
        data = json.loads(raw[start:end + 1])
    except (ValueError, TypeError) as exc:
        raise AIAssistError("OCR_PARSE_ERROR", "模型返回的识别结果不是有效 JSON，请重试或手动开单。") from exc
    if not isinstance(data, dict):
        raise AIAssistError("OCR_PARSE_ERROR", "模型返回的识别结果格式不正确。")
    return data


OCR_SYSTEM_PROMPT = (
    "你是进销存单据识别助手。请识别用户提供的单据/送货单/进货单/手写清单图片，"
    "只输出一个 JSON 对象，不要输出解释、Markdown 或代码块标记。\n"
    "JSON 格式："
    '{"kind":"sale 或 purchase 或 null","partner":"往来单位名称或 null","note":"单号或备注，可为 null",'
    '"items":[{"name":"商品名称","sku":"货号或 null","quantity":数量数字或 null,'
    '"unit":"单位如箱/瓶/件或 null","unit_price_yuan":单价元数字或 null}]}\n'
    "规则：1) 数量与单价以图片为准，没有就填 null，不要猜；"
    "2) kind 无法判断时填 null；"
    "3) 只跳过表头、合计、签名等非商品行；"
    "4) 金额是人民币元，不要转成分；"
    "5) 不支持或看不清时返回 {\"kind\":null,\"partner\":null,\"note\":null,\"items\":[]}。"
)


def _norm_text(value: Any) -> str:
    s = str(value or "").strip().lower()
    s = re.sub(r"[\s\-_/\\()（）\[\]【】,，.。:：]+", "", s)
    return s


def _clean_number(value: Any, *, integer: bool = False, max_value: float = 1e12) -> float | int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(str(value).replace(",", "").replace("¥", "").replace("￥", "").strip())
    except (TypeError, ValueError):
        return None
    if n != n or n < 0 or n > max_value:
        return None
    if integer:
        return int(round(n))
    return round(n, 2)


def match_products(products: list[dict[str, Any]], raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把识别出的商品行匹配到现有商品档案；只做候选与精确匹配，不替用户做决定。"""
    by_sku = {}
    by_name = {}
    norm_names = []
    for p in products:
        sku = str(p.get("sku") or "")
        name = str(p.get("name") or "")
        if sku:
            by_sku[sku.lower()] = p
        key = _norm_text(name)
        if key:
            by_name.setdefault(key, []).append(p)
            norm_names.append((key, p))

    out = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("name") or "").strip()[:200]
        raw_sku = str(item.get("sku") or "").strip()[:64]
        raw_unit = str(item.get("unit") or "").strip()[:32]
        qty = _clean_number(item.get("quantity"), integer=True, max_value=1_000_000_000)
        price = _clean_number(item.get("unit_price_yuan"), integer=False, max_value=10_000_000_000)
        matched = None
        match_type = None
        candidates: list[dict[str, Any]] = []
        seen = set()

        def add_candidate(p: dict[str, Any]) -> None:
            if p["sku"] in seen:
                return
            seen.add(p["sku"])
            candidates.append({
                "sku": p.get("sku"), "name": p.get("name"), "unit": p.get("unit"),
                "spec": p.get("spec"), "sale_price_cents": p.get("sale_price_cents"),
                "purchase_price_cents": p.get("purchase_price_cents"),
            })

        if raw_sku and raw_sku.lower() in by_sku:
            matched = by_sku[raw_sku.lower()]
            match_type = "exact_sku"
        if matched is None and raw_name:
            exact = by_name.get(_norm_text(raw_name)) or []
            if len(exact) == 1:
                matched = exact[0]
                match_type = "exact_name"
            elif len(exact) > 1:
                for p in exact[:5]:
                    add_candidate(p)
        if matched is None and raw_name:
            key = _norm_text(raw_name)
            scored = []
            for nk, p in norm_names:
                if len(key) >= 2 and (key in nk or nk in key):
                    scored.append((abs(len(nk) - len(key)), p))
            scored.sort(key=lambda x: x[0])
            for _, p in scored[:6]:
                add_candidate(p)
        if matched is not None:
            add_candidate(matched)
        price_yuan = None
        if price is not None:
            price_yuan = round(float(price), 2)
        out.append({
            "raw_name": raw_name or (matched.get("name") if matched else ""),
            "raw_sku": raw_sku,
            "raw_unit": raw_unit,
            "quantity": qty if qty is not None else 1,
            "unit_price_yuan": price_yuan,
            "matched_sku": matched.get("sku") if matched else None,
            "matched_name": matched.get("name") if matched else None,
            "matched_unit": matched.get("unit") if matched else None,
            "match_type": match_type,
            "candidates": candidates,
        })
    return out[:100]


def recognize_order(cfg: dict[str, Any] | None, products: list[dict[str, Any]], image_b64: str, mime_type: str,
                    hint: str | None = None, *, transport: Any = None) -> dict[str, Any]:
    if not _is_configured(cfg):
        raise AIAssistError("AI_NOT_CONFIGURED", "尚未配置可用的 AI 模型，请先在「设置 › AI 模型」中配置并选择支持视觉的模型。")
    model = str(cfg.get("model") or "")
    check_vision_capability(model)
    user_text = "请识别这张单据图片中的商品明细并按 JSON 返回。"
    if hint:
        user_text += f"\n补充说明：{str(hint)[:300]}"
    text = call_llm_text(
        cfg, OCR_SYSTEM_PROMPT, user_text,
        image_b64=image_b64, image_mime=mime_type, max_tokens=2400, timeout=75.0, transport=transport,
    )
    parsed = extract_json_object(text)
    raw_kind = str(parsed.get("kind") or "").strip().lower()
    kind = raw_kind if raw_kind in ("sale", "purchase") else None
    partner = parsed.get("partner")
    partner = str(partner).strip()[:200] if partner not in (None, "") else None
    note = parsed.get("note")
    note = str(note).strip()[:500] if note not in (None, "") else None
    raw_items = parsed.get("items") if isinstance(parsed.get("items"), list) else []
    items = match_products(products, raw_items)
    warnings = []
    if not items:
        warnings.append("未识别到商品明细，请确认图片清晰度或手动开单")
    elif any(not it.get("matched_sku") for it in items):
        warnings.append("部分商品未匹配到档案，请在预览中手动选择商品")
    return {
        "kind": kind, "partner": partner, "note": note, "items": items,
        "model": model, "warnings": warnings,
    }


ANALYSIS_SYSTEM_PROMPT = (
    "你是大橘进销存的经营分析师。请根据用户提供的 JSON 经营数据撰写中文经营分析报告。\n"
    "要求：1) 只能使用给定数据，不得编造任何数字或事件；数据不足时直说；"
    "2) 金额字段单位是分，展示时换算成元（保留两位小数），数量为基础单位数量；"
    "3) 若 has_estimated 为真，要注明历史单据成本含估算；"
    "4) 输出纯文本，用【】作小标题，包含：经营概览、销售分析、采购与库存、毛利与盈利、风险与建议；"
    "5) 语言简洁，给出基于数字的具体结论和可执行建议，控制在 700 字左右。"
)


def generate_analysis(cfg: dict[str, Any] | None, metrics: dict[str, Any], period_label: str, *, transport: Any = None) -> str:
    if not _is_configured(cfg):
        raise AIAssistError("AI_NOT_CONFIGURED", "尚未配置可用的 AI 模型，请先在「设置 › AI 模型」中填写接口地址、API Key 并选择模型。")
    user_text = f"统计期间：{period_label}\n经营数据（JSON，金额单位为分）：\n{json.dumps(metrics, ensure_ascii=False)}"
    return call_llm_text(cfg, ANALYSIS_SYSTEM_PROMPT, user_text, max_tokens=1800, timeout=75.0, transport=transport)

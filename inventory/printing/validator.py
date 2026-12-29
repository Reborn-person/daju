"""Strict template JSON validation and paper overflow checks.

Templates are data only: scripts, event handlers, arbitrary CSS keys, remote URLs,
executable HTML and oversized resources are rejected before saving or importing.
"""

from __future__ import annotations

import math
import re
from typing import Any

from inventory.warehouse.common import BizError

from .fields import FIELDS, KINDS, LINE_FIELDS, PAPER_PRESETS

SCHEMA_VERSION = 1
ELEMENT_TYPES = {"text", "field", "table", "sign", "line", "rect", "image", "barcode", "qrcode"}
BANDS = {"header", "detail", "footer", "body"}

# Keys that could execute code or inject arbitrary CSS/HTML in any renderer.
FORBIDDEN_KEY_RE = re.compile(r"^(on[a-z]+|innerhtml|outerhtml|html|style|css|classname|script|srcdoc|href)$", re.I)
DANGEROUS_VALUE_RE = re.compile(r"(<script\b|<iframe\b|<object\b|<embed\b|javascript\s*:|vbscript\s*:|data:text/html|expression\s*\()", re.I)
COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
IMAGE_RE = re.compile(r"^data:image/(png|jpeg);base64,([A-Za-z0-9+/=\r\n]+)$")
MAX_DEFINITION_BYTES = 720_000  # keeps JSON body comfortably under 1 MiB HTTP limit
MAX_IMAGE_BYTES = 450_000


def _num(val: Any, label: str, lo: float, hi: float, errors: list[str]) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        errors.append(f"{label} 必须是有限数字")
        return lo
    v = float(val)
    if v < lo or v > hi:
        errors.append(f"{label} 超出允许范围 [{lo}, {hi}]：{v}")
    return v


def _color(val: Any, label: str, errors: list[str], allow_none: bool = True) -> None:
    if val is None:
        if not allow_none:
            errors.append(f"{label} 颜色不能为空")
        return
    if not isinstance(val, str) or (val not in ("transparent", "none") and not COLOR_RE.match(val)):
        errors.append(f"{label} 不是合法颜色（仅支持 #RGB/#RRGGBB 或 transparent）：{val!r}")


def _scan_tree(node: Any, path: str, errors: list[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if not isinstance(k, str) or FORBIDDEN_KEY_RE.match(k):
                errors.append(f"模板包含禁止的属性键 {path}.{k}")
                continue
            _scan_tree(v, f"{path}.{k}", errors)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            _scan_tree(item, f"{path}[{i}]", errors)
    elif isinstance(node, str):
        if len(node) > 2000 and not node.startswith("data:image/"):
            errors.append(f"{path} 文本过长（最多 2000 字符）")
        if DANGEROUS_VALUE_RE.search(node):
            errors.append(f"{path} 包含禁止的脚本、HTML 或协议内容")
        if node.startswith(("http://", "https://", "//")) and path.endswith((".src", ".url", ".image", ".href")):
            errors.append(f"{path} 不允许远程图片或外部 URL")


def validate_template(raw: Any) -> dict[str, Any]:
    """Return {'valid': bool, 'errors': [...], 'warnings': [...], 'template': normalized_copy}.

    Raises nothing for bad templates; raises BizError only on wrong argument container.
    """
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(raw, dict):
        return {"valid": False, "errors": ["模板必须是 JSON 对象"], "warnings": [], "template": None}

    _scan_tree(raw, "template", errors)

    schema_version = raw.get("schema_version", 1)
    if schema_version != SCHEMA_VERSION or isinstance(schema_version, bool):
        errors.append(f"不支持的 schema_version：{schema_version!r}（当前支持 {SCHEMA_VERSION}）")

    name = raw.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
        errors.append("模板名称必须是非空字符串且不超过 120 字")
    else:
        if any(ord(c) < 32 for c in name):
            errors.append("模板名称不能包含控制字符")

    kind = raw.get("kind")
    if kind not in KINDS:
        errors.append(f"单据类型 kind 非法：{kind!r}")

    paper = raw.get("paper")
    if not isinstance(paper, dict):
        errors.append("缺少 paper 纸张属性")
        paper = {}
    width = _num(paper.get("width_mm"), "纸张宽度 width_mm", 20, 2000, errors)
    height = _num(paper.get("height_mm"), "纸张高度 height_mm", 20, 5000, errors)
    orientation = paper.get("orientation", "portrait")
    if orientation not in ("portrait", "landscape"):
        errors.append("orientation 只能是 portrait 或 landscape")

    margins = paper.get("margin_mm", [10, 10, 10, 10])
    if not isinstance(margins, list) or len(margins) != 4:
        errors.append("margin_mm 必须是 [上,右,下,左] 四个数字")
        margins = [10, 10, 10, 10]
    m_vals = [_num(m, f"边距 margin_mm[{i}]", 0, 300, errors) for i, m in enumerate(margins)]
    content_w = round(width - m_vals[1] - m_vals[3], 4)
    content_h = round(height - m_vals[0] - m_vals[2], 4)
    if content_w <= 10 or content_h <= 10:
        errors.append("左右或上下边距过大，可打印内容区不足 10 mm")

    header_mm = _num(paper.get("header_mm", 28), "页眉高度 header_mm", 0, max(1.0, height), errors)
    footer_mm = _num(paper.get("footer_mm", 14), "页脚高度 footer_mm", 0, max(1.0, height), errors)
    if header_mm + footer_mm >= content_h and content_h > 0:
        warnings.append("页眉与页脚高度之和超过单页可用高度，明细区可能放不下")

    font_pt = _num(paper.get("font_pt", 10), "默认字号 font_pt", 5, 72, errors)
    line_height = _num(paper.get("line_height", 1.35), "行距 line_height", 1.0, 3.0, errors)
    fixed_rows = paper.get("fixed_rows")
    if fixed_rows is not None and (isinstance(fixed_rows, bool) or not isinstance(fixed_rows, int) or not (1 <= fixed_rows <= 1000)):
        errors.append("fixed_rows 必须为 null 或 1–1000 的整数")
    font_family = paper.get("font_family", '"Microsoft YaHei", sans-serif')
    if not isinstance(font_family, str) or len(font_family) > 200 or ";" in font_family or "{" in font_family or "<" in font_family:
        errors.append("font_family 非法（只允许字体名称列表，不允许 CSS 声明或括号注入）")
        font_family = '"Microsoft YaHei", sans-serif'
    if paper.get("copy_label") is not None and not isinstance(paper.get("copy_label"), str):
        errors.append("copy_label 必须是字符串")

    allowed_paper_keys = {
        "width_mm", "height_mm", "paper_type", "orientation", "margin_mm", "font_family", "font_pt",
        "line_height", "header_mm", "footer_mm", "fixed_rows", "first_page_diff", "copy_label",
        "background_print", "segment_height_mm",
    }
    for pk in paper:
        if pk not in allowed_paper_keys:
            warnings.append(f"纸张属性 {pk} 不属于标准配置，已忽略")

    elements = raw.get("elements")
    if not isinstance(elements, list) or not elements:
        errors.append("elements 必须是非空数组（至少包含一个组件）")
        elements = []
    elif len(elements) > 500:
        errors.append("单模板组件数量不能超过 500 个")

    seen_ids: set[str] = set()
    table_count = 0
    clean_elements: list[dict[str, Any]] = []

    for idx, el in enumerate(elements):
        label = f"组件[{idx}]"
        if not isinstance(el, dict):
            errors.append(f"{label} 必须是对象")
            continue
        eid = el.get("id")
        if not isinstance(eid, str) or not ID_RE.match(eid):
            errors.append(f"{label} 的 id 非法（须以字母开头，仅含字母数字下划线短横线，≤64 位）：{eid!r}")
            eid = f"invalid-{idx}"
        elif eid in seen_ids:
            errors.append(f"组件 ID 重复：{eid}")
        seen_ids.add(eid)
        label = f"组件 {eid}"

        etype = el.get("type")
        if etype not in ELEMENT_TYPES:
            errors.append(f"{label} 类型无效：{etype!r}")
            continue
        band = el.get("band", "body")
        if band not in BANDS:
            errors.append(f"{label} band 非法：{band!r}（支持 header/detail/footer/body）")
        if etype == "table":
            table_count += 1
            if band != "detail":
                errors.append(f"明细表格 {eid} 必须放在 detail 数据区")
                band = "detail"
        if band == "header" and etype == "table":
            errors.append(f"明细表格 {eid} 不能放在页眉")

        x = _num(el.get("x_mm", 0), f"{label}.x_mm", -500, 5000, errors)
        y = _num(el.get("y_mm", 0), f"{label}.y_mm", -500, 10000, errors)
        w = _num(el.get("width_mm"), f"{label}.width_mm", 0.2, 2000, errors)
        h = _num(el.get("height_mm", 5), f"{label}.height_mm", 0.2, 5000, errors)
        if etype == "line":
            h = max(0.2, h)
        is_follow_elem = el.get("flow_mode") == "follow" and el.get("band") == "detail"
        margins = paper.get("margin_mm") or [10, 10, 10, 10]
        min_x = -float(margins[3]) if is_follow_elem else -0.01
        if x < min_x or y < -0.01:
            errors.append(f"{label} 坐标超出可打印左边界（x={x}, y={y}）")
        right_limit = float(paper.get("width_mm") or 210) - float(margins[3]) if is_follow_elem else content_w
        if x + w > right_limit + 0.01 and content_w > 10:
            errors.append(f"{label} 超出可打印宽度：右边缘 {round(x + w, 2)} mm > 允许宽 {round(right_limit, 2)} mm")

        clean: dict[str, Any] = {
            "id": eid, "type": etype, "band": band,
            "x_mm": round(x, 3), "y_mm": round(y, 3), "width_mm": round(w, 3), "height_mm": round(h, 3),
        }

        # Copy common style fields after validation.
        for k in ("font_pt", "border_width_mm", "radius_mm", "padding_mm", "opacity"):
            if k in el and el[k] is not None:
                limits = {"font_pt": (5, 72), "border_width_mm": (0, 10), "radius_mm": (0, 50), "padding_mm": (0, 20), "opacity": (0, 1)}[k]
                clean[k] = _num(el[k], f"{label}.{k}", limits[0], limits[1], errors)
        if "line_height" in el and el["line_height"] is not None:
            clean["line_height"] = _num(el["line_height"], f"{label}.line_height", 1.0, 3.0, errors)
        if "align" in el and el["align"] is not None:
            if el["align"] not in ("left", "center", "right"):
                errors.append(f"{label}.align 只能是 left/center/right")
            else:
                clean["align"] = el["align"]
        if "font_weight" in el and el["font_weight"] is not None:
            if el["font_weight"] not in ("normal", "bold", 400, 500, 600, 700):
                errors.append(f"{label}.font_weight 无效")
            else:
                clean["font_weight"] = "bold" if str(el["font_weight"]) in ("600", "700", "bold") else "normal"
        for ck in ("color", "border_color", "background"):
            if ck in el and el[ck] is not None:
                _color(el[ck], f"{label}.{ck}", errors)
                clean[ck] = el[ck]
        if "border_style" in el and el["border_style"] is not None:
            if el["border_style"] not in ("none", "solid", "dashed", "dotted"):
                errors.append(f"{label}.border_style 无效")
            else:
                clean["border_style"] = el["border_style"]

        for flag in ("bold", "wrap", "locked", "printable", "design_only", "show_header", "page_subtotal",
                     "grand_total", "receipt_mode", "fill_blank", "keep_aspect", "uppercase_money", "allow_sensitive", "prefix_on_empty"):
            if flag in el and el[flag] is not None:
                if not isinstance(el[flag], bool):
                    errors.append(f"{label}.{flag} 必须是布尔值")
                else:
                    clean[flag] = el[flag]

        if "pages" in el and el["pages"] is not None:
            if el["pages"] not in ("all", "first", "last", "not_first", "not_last"):
                errors.append(f"{label}.pages 取值无效：{el['pages']}")
            else:
                clean["pages"] = el["pages"]
        # flow_mode drives the engine's "跟随明细" stacking; only meaningful under the detail table.
        if "flow_mode" in el and el["flow_mode"] is not None:
            if el["flow_mode"] not in ("fixed", "follow"):
                errors.append(f"{label}.flow_mode 取值无效：{el['flow_mode']}")
            elif band == "detail" and etype != "table":
                clean["flow_mode"] = el["flow_mode"]

        if "flow_row" in el and el["flow_row"] is not None:
            if not isinstance(el["flow_row"], str) or len(el["flow_row"]) > 40:
                errors.append(f"{label}.flow_row 必须是 ≤40 字字符串")
            elif band == "detail" and etype != "table":
                clean["flow_row"] = el["flow_row"]
        if etype == "table" and el.get("summary_mode") is not None:
            if el["summary_mode"] not in ("default", "sales_slip", "sales_slip_simple", "normal_slip"):
                errors.append(f"{label}.summary_mode 取值无效")
            else:
                clean["summary_mode"] = el["summary_mode"]
        if etype == "table" and el.get("summary_row_height_mm") is not None:
            clean["summary_row_height_mm"] = _num(el["summary_row_height_mm"], f"{label}.summary_row_height_mm", 2, 50, errors)

        if "prefix" in el and el["prefix"] is not None:
            if not isinstance(el["prefix"], str) or len(el["prefix"]) > 80:
                errors.append(f"{label}.prefix 必须是 ≤80 字字符串")
            else:
                clean["prefix"] = el["prefix"]
        for tk in ("suffix", "empty_text", "format", "text"):
            if tk in el and el[tk] is not None:
                if not isinstance(el[tk], str) or len(el[tk]) > 2000:
                    errors.append(f"{label}.{tk} 必须是 ≤2000 字字符串")
                else:
                    clean[tk] = el[tk]

        if etype in ("field", "barcode", "qrcode"):
            bind = el.get("bind")
            valid_bind = bind in FIELDS or (isinstance(bind, str) and bind.startswith("line.") and bind[5:] in LINE_FIELDS)
            if etype != "field" and bind not in ("id", "sku", "partner_id", "line.sku", "barcode", "qr_url"):
                valid_bind = False
            if not valid_bind:
                errors.append(f"{label} 绑定的字段未登记或不允许用于{etype}：{bind!r}")
            else:
                clean["bind"] = bind
            if etype == "barcode":
                clean["barcode_format"] = el.get("barcode_format", "CODE128") if el.get("barcode_format", "CODE128") in ("CODE128", "EAN13") else "CODE128"
            if "show_text" in el and isinstance(el["show_text"], bool):
                clean["show_text"] = el["show_text"]

        if etype == "text" and "text" not in clean:
            errors.append(f"{label} 静态文字缺少 text 内容")

        if etype == "table":
            if el.get("bind", "lines") != "lines":
                errors.append(f"{label} 明细表 bind 必须为 'lines'")
            clean["bind"] = "lines"
            cols = el.get("columns")
            if not isinstance(cols, list) or not (1 <= len(cols) <= 40):
                errors.append(f"{label} 明细列必须为 1–40 列数组")
                cols = []
            clean_cols = []
            col_sum = 0.0
            for ci, col in enumerate(cols):
                if not isinstance(col, dict):
                    errors.append(f"{label} 第 {ci + 1} 列格式错误")
                    continue
                cbind = col.get("bind")
                if cbind not in LINE_FIELDS:
                    errors.append(f"{label} 第 {ci + 1} 列绑定了未登记字段：{cbind!r}")
                cmeta = LINE_FIELDS.get(cbind, {})
                if kind in KINDS and cmeta.get("kinds") and kind not in cmeta["kinds"]:
                    # Columns meant for another kind are flagged rather than silently dropped.
                    errors.append(f"{label} 第 {ci + 1} 列字段 {cbind} 不适用于单据类型 {kind}")
                cw = _num(col.get("width_mm"), f"{label} 第 {ci + 1} 列宽", 1, 1000, errors)
                col_sum = round(col_sum + cw, 4)
                cclean: dict[str, Any] = {"bind": cbind if cbind in LINE_FIELDS else "name", "width_mm": round(cw, 3)}
                if "label" in col and col["label"] is not None:
                    if not isinstance(col["label"], str) or len(col["label"]) > 40:
                        errors.append(f"{label} 第 {ci + 1} 列标题须为 ≤40 字字符串")
                    else:
                        cclean["label"] = col["label"]
                if "align" in col and col["align"] is not None:
                    if col["align"] not in ("left", "center", "right"):
                        errors.append(f"{label} 第 {ci + 1} 列对齐无效")
                    else:
                        cclean["align"] = col["align"]
                clean_cols.append(cclean)
            is_receipt = bool(el.get("receipt_mode"))
            if w > 0:
                if not is_receipt and col_sum > round(w, 3) + 0.01:
                    errors.append(f"{label} 列宽总和 {round(col_sum, 2)} mm 超过表宽 {round(w, 2)} mm")
                if is_receipt and clean_cols:
                    # Receipt mode renders 2 stacked sub-lines: [name] / [qty, unit_price, total]
                    line1 = sum(c["width_mm"] for c in clean_cols if c["bind"] == "name")
                    line2 = sum(c["width_mm"] for c in clean_cols if c["bind"] != "name")
                    if line1 > w + 0.01 or line2 > w + 0.01:
                        errors.append(f"{label} 小票单行宽度（第1行 {round(line1, 2)} mm / 第2行 {round(line2, 2)} mm）超过表宽 {round(w, 2)} mm")
            clean["columns"] = clean_cols
            if "row_height_mm" in el and el["row_height_mm"] is not None:
                clean["row_height_mm"] = _num(el["row_height_mm"], f"{label}.row_height_mm", 2, 200, errors)
            if "header_bg" in el and el["header_bg"] is not None:
                _color(el["header_bg"], f"{label}.header_bg", errors)
                clean["header_bg"] = el["header_bg"]

        if etype == "sign":
            labels = el.get("labels", ["经办", "复核", "签收"])
            if not isinstance(labels, list) or not (1 <= len(labels) <= 8) or any(not isinstance(s, str) or len(s) > 20 for s in labels):
                errors.append(f"{label} 签字栏 labels 须为 1–8 个 ≤20 字字符串")
            else:
                clean["labels"] = labels

        if etype == "line":
            clean["orientation"] = el.get("orientation", "horizontal") if el.get("orientation", "horizontal") in ("horizontal", "vertical") else "horizontal"
            clean["border_style"] = clean.get("border_style", "solid")

        if etype == "image":
            src = el.get("src", "")
            if src != "" and isinstance(src, str):
                m = IMAGE_RE.match(src)
                if not m:
                    errors.append(f"{label} 图片只支持本地 PNG/JPEG（data:image/png;base64 或 data:image/jpeg;base64），不支持远程地址或 SVG 脚本")
                else:
                    import base64
                    try:
                        raw_bytes = base64.b64decode(m.group(2), validate=False)
                        if len(raw_bytes) > MAX_IMAGE_BYTES:
                            errors.append(f"{label} 图片解码后超过 {MAX_IMAGE_BYTES // 1024} KiB，请压缩图片或分离资源")
                    except Exception:
                        errors.append(f"{label} 图片 base64 编码无效")
            elif not isinstance(src, str):
                errors.append(f"{label} 图片 src 必须是字符串")
            clean["src"] = src if isinstance(src, str) else ""
            if "src" not in clean:
                clean["src"] = ""

        if etype in ("line", "rect") and clean.get("border_width_mm") is None:
            clean["border_width_mm"] = 0.3

        clean_elements.append(clean)

    if table_count > 3:
        warnings.append("模板包含多个明细表，跨页排版将按声明顺序依次排布")

    # Band-fit warnings (specific component and overflow mm) — never silently clip.
    overflows = compute_overflows({"paper": {**paper, "width_mm": width, "height_mm": height, "margin_mm": m_vals,
                                              "header_mm": header_mm, "footer_mm": footer_mm},
                                   "elements": clean_elements})
    for ov in overflows:
        warnings.append(f"{ov['label']}：{ov['reason']}")

    import json
    norm = {
        "schema_version": SCHEMA_VERSION,
        "name": (name or "未命名模板").strip() if isinstance(name, str) else "未命名模板",
        "kind": kind if kind in KINDS else "sale",
        "paper": {
            **{k: v for k, v in paper.items() if k in allowed_paper_keys},
            "width_mm": width, "height_mm": height, "orientation": orientation, "margin_mm": m_vals,
            "font_family": font_family, "font_pt": font_pt, "line_height": line_height,
            "header_mm": header_mm, "footer_mm": footer_mm, "fixed_rows": fixed_rows,
            "first_page_diff": bool(paper.get("first_page_diff", False)),
        },
        "elements": clean_elements,
    }
    if "copy_label" in paper and isinstance(paper["copy_label"], str):
        norm["paper"]["copy_label"] = paper["copy_label"]
    try:
        if len(json.dumps(norm, ensure_ascii=False).encode("utf-8")) > MAX_DEFINITION_BYTES:
            errors.append(f"模板 JSON 编码后超过 {MAX_DEFINITION_BYTES // 1024} KiB 限制，请压缩图片资源或减少组件")
    except (TypeError, ValueError):
        errors.append("模板包含无法 JSON 序列化的值")

    return {"valid": not errors, "errors": errors, "warnings": warnings, "overflows": overflows, "template": norm}


def compute_overflows(template: dict[str, Any]) -> list[dict[str, Any]]:
    """List components exceeding printable width or band height with overflow mm."""
    out: list[dict[str, Any]] = []
    p = template.get("paper") or {}
    margins = p.get("margin_mm") or [10, 10, 10, 10]
    try:
        cw = float(p.get("width_mm", 210)) - float(margins[1]) - float(margins[3])
        ch = float(p.get("height_mm", 297)) - float(margins[0]) - float(margins[2])
    except (TypeError, ValueError, IndexError):
        return out
    hm = float(p.get("header_mm", 28) or 0)
    fm = float(p.get("footer_mm", 14) or 0)
    for el in template.get("elements") or []:
        if not isinstance(el, dict):
            continue
        eid = str(el.get("id") or "?")
        x = float(el.get("x_mm") or 0)
        y = float(el.get("y_mm") or 0)
        w = float(el.get("width_mm") or 0)
        h = float(el.get("height_mm") or 0)
        band = el.get("band", "body")
        if x < -0.05:
            out.append({"id": eid, "label": f"组件「{eid}」", "mm": round(-x, 2), "axis": "left",
                        "reason": f"左边缘超出可打印区 {round(-x, 2)} mm"})
        if x + w > cw + 0.05 and cw > 0:
            mm = round(x + w - cw, 2)
            out.append({"id": eid, "label": f"组件「{eid}」", "mm": mm, "axis": "right",
                        "reason": f"右边缘超出可打印宽度 {mm} mm"})
        if band == "header" and hm > 0 and y + h > hm + 0.5:
            out.append({"id": eid, "label": f"页眉组件「{eid}」", "mm": round(y + h - hm, 2), "axis": "header-bottom",
                        "reason": f"超出页眉高度 {round(y + h - hm, 2)} mm（可能压到明细区）"})
        if band == "footer" and fm > 0 and y + h > fm + 0.5:
            out.append({"id": eid, "label": f"页脚组件「{eid}」", "mm": round(y + h - fm, 2), "axis": "footer-bottom",
                        "reason": f"超出页脚高度 {round(y + h - fm, 2)} mm（超出纸张可打印区 {round(max(0, y + h - ch), 2)} mm）"})
    return out


def require_valid_template(raw: Any) -> dict[str, Any]:
    result = validate_template(raw)
    if not result["valid"]:
        raise BizError("INVALID_TEMPLATE", "模板校验未通过，未保存任何修改", {"errors": result["errors"], "warnings": result["warnings"]})
    return result["template"]

"""审计日志写入与查询。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from inventory.warehouse.common import (
    MAX_LIMIT,
    BizError,
    _check_keys,
    _int_in_range,
    _opt_text,
)

from . import context

CATEGORIES = {
    "auth": "登录与安全",
    "account": "账号管理",
    "document": "单据",
    "payment": "收付款",
    "catalog": "商品资料",
    "price": "价格",
    "partner": "往来单位",
    "warehouse": "仓库",
    "print": "打印模板",
    "settings": "系统设置",
    "other": "其他",
}
DOC_LABELS = {
    "purchase": "采购入库", "sale": "销售出库", "transfer": "库存调拨",
    "stocktake": "库存盘点", "sale_return": "销售退货", "purchase_return": "采购退货",
}
READ_ONLY_EXACT = frozenset({
    "catalog_health", "list_catalog_categories", "resolve_price", "get_trade_options",
    "next_partner_code", "validate_print_template", "export_print_template",
    "preview_catalog_import", "preview_import_print_template", "get_stock",
})
_SECRET_HINTS = ("password", "passwd", "secret", "token", "api_key", "apikey", "authorization", "content_base64")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _local_date(iso: str | None) -> str:
    if not iso:
        return ""
    s = str(iso)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return s[:10]


def _clean_detail(value: Any, depth: int = 0) -> Any:
    if depth > 4:
        return "…"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            key = str(k)
            if any(h in key.lower() for h in _SECRET_HINTS):
                out[key] = "***"
                continue
            out[key] = _clean_detail(v, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        if len(value) > 50:
            return [_clean_detail(x, depth + 1) for x in value[:50]] + [f"…共 {len(value)} 项"]
        return [_clean_detail(x, depth + 1) for x in value]
    if isinstance(value, str):
        return value if len(value) <= 500 else value[:500] + "…"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:500]


def _detail_json(detail: Any) -> str | None:
    if detail is None:
        return None
    try:
        s = json.dumps(_clean_detail(detail), ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        s = json.dumps({"value": str(detail)[:500]}, ensure_ascii=False)
    return s if len(s) <= 6000 else s[:6000] + "…"


def record(service: Any, *, category: str, action: str, summary: str, actor: dict[str, Any] | None = None,
           entity_type: str | None = None, entity_id: str | None = None, detail: Any = None,
           source: str | None = None) -> None:
    """写入一条审计日志；写入失败不影响主业务。"""
    try:
        who = actor or context.get_actor(source)
        if isinstance(who, dict):
            actor_id = str(who.get("id") or "")
            actor_name = str(who.get("name") or who.get("display_name") or who.get("username") or "系统")
            actor_role = str(who.get("role_label") or who.get("role") or "")
        else:
            actor_id, actor_name, actor_role = "", "系统", ""
        detail_data = _clean_detail(detail) if detail is not None else None
        if detail_data is not None and context.get_ip():
            if isinstance(detail_data, dict):
                detail_data.setdefault("ip", context.get_ip())
        with service.store.write() as conn:
            conn.execute(
                "INSERT INTO audit_logs (created_at, actor_id, actor_name, actor_role, category, action, "
                "entity_type, entity_id, summary, detail_json, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (_now_iso(), actor_id, actor_name, actor_role,
                 category if category in CATEGORIES else "other", action, entity_type, entity_id,
                 summary[:500], _detail_json(detail_data), source),
            )
    except Exception:
        # 日志失败不能阻断业务
        return None


def _money(cents: Any) -> str:
    try:
        n = int(cents or 0)
    except (TypeError, ValueError):
        return ""
    sign = "-" if n < 0 else ""
    n = abs(n)
    return f"{sign}¥{n // 100}.{n % 100:02d}"


def _result_id(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    for key in ("id", "document_id", "sku", "payment_id", "doc_no", "code"):
        val = data.get(key)
        if isinstance(val, str) and val:
            return val
    for sub in ("item", "document", "draft", "template", "warehouse", "location", "brand"):
        subv = data.get(sub)
        if isinstance(subv, dict):
            found = _result_id(subv)
            if found:
                return found
    return ""


def describe_action(name: str, args: dict[str, Any], result: dict[str, Any]) -> tuple[str, str, str | None, str | None, str, dict[str, Any]]:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    rid = _result_id(data)

    if name in ("purchase", "sale", "transfer_stock", "stocktake", "return_goods"):
        kind = data.get("kind") or {"transfer_stock": "transfer"}.get(name, name)
        label = DOC_LABELS.get(kind, "单据")
        doc_id = data.get("id") or rid
        total = data.get("total_cents", 0)
        summary = f"{label} {doc_id}" + (f"，金额 {_money(total)}" if total else "")
        return "document", "过账单据", "document", doc_id, summary, {"args": args, "result": {"id": doc_id, "kind": kind, "total_cents": total}}
    if name == "post_doc_draft":
        doc_id = data.get("id") or data.get("document_id") or rid
        summary = f"审核过账待审核单据 {args.get('id') or ''}" + (f" → {doc_id}" if doc_id else "")
        return "document", "审核过账", "document", doc_id or str(args.get("id") or ""), summary, {"args": args, "result": {"id": doc_id}}
    if name == "save_doc_draft":
        doc_no = data.get("doc_no") or data.get("id") or args.get("id") or ""
        kind = data.get("kind") or args.get("kind") or ""
        summary = f"保存待审核单据 {doc_no} {DOC_LABELS.get(kind, '')}".strip()
        return "document", "保存待审核", "draft", str(doc_no), summary, {"args": {k: v for k, v in args.items() if k != "lines"}, "lines": len(args.get("lines") or []) if isinstance(args.get("lines"), list) else 0}
    if name == "void_doc_draft":
        return "document", "作废待审核", "draft", str(args.get("id") or rid), f"作废待审核单据 {args.get('id') or rid}", {"args": args}
    if name in ("save_payment", "void_payment"):
        kind = data.get("kind") or args.get("kind") or ""
        label = "收款" if kind == "receipt" else "付款"
        pay_id = data.get("id") or rid or str(args.get("id") or "")
        if name == "void_payment":
            summary = f"作废{label}单 {pay_id}"
        else:
            summary = f"登记{label}单 {pay_id}，金额 {_money(data.get('amount_cents', args.get('amount_cents')))}"
        return "payment", ("作废收付款" if name == "void_payment" else "登记收付款"), "payment", str(pay_id), summary, {"args": args, "result": {"id": pay_id, "amount_cents": data.get("amount_cents")}}
    if name == "save_partner":
        kind_label = "客户" if (data.get("kind") or args.get("kind")) == "customer" else "供应商"
        pname = data.get("name") or args.get("name") or ""
        pid = data.get("id") or rid
        return "partner", "保存往来单位", "partner", str(pid), f"保存{kind_label}「{pname}」", {"args": args}
    if name == "save_product_unit":
        sku = data.get("sku") or args.get("sku") or ""
        unit = data.get("unit") or args.get("unit") or ""
        factor = data.get("unit_factor", args.get("unit_factor"))
        return "catalog", "保存包装单位", "product", str(sku), f"保存包装单位 {sku} {unit} ×{factor}", {"args": args}
    if name in ("create_product", "save_catalog_product"):
        sku = data.get("sku") or args.get("sku") or ""
        pname = data.get("name") or args.get("name") or ""
        return "catalog", ("新建商品" if name == "create_product" else "编辑商品"), "product", str(sku), f"{'新建' if name == 'create_product' else '编辑'}商品「{pname}」({sku})", {"args": args}
    if name == "delete_products":
        skus = args.get("skus") if isinstance(args.get("skus"), list) else []
        cnt = data.get("deleted_count", len(skus))
        return "catalog", "删除商品", "product", ",".join(str(x) for x in skus[:10]), f"删除商品 {cnt} 个", {"args": args}
    if name == "import_catalog":
        return "catalog", "导入商品资料", "catalog", "", f"导入商品资料：新增 {data.get('inserted', data.get('would_insert', 0))}，更新 {data.get('updated', data.get('would_update', 0))}", {"args": {k: v for k, v in args.items() if k != "content_base64"}, "result": {k: data.get(k) for k in ("inserted", "updated", "would_insert", "would_update")}}
    if name in ("save_price_list", "save_price_batch", "review_special_price"):
        if name == "save_price_batch":
            cnt = len(args.get("items") or []) if isinstance(args.get("items"), list) else 0
            return "price", "批量调价", "price_list", "", f"批量保存价表 {cnt} 张", {"args": args}
        pname = data.get("name") or args.get("name") or ""
        code = data.get("code") or args.get("code") or rid
        if name == "review_special_price":
            return "price", "审批特批价", "price_list", str(args.get("id") or rid), f"特批价审批（{args.get('action') or ''}）{args.get('id') or rid}", {"args": args}
        return "price", "保存价表", "price_list", str(data.get("id") or args.get("id") or code), f"保存价表「{pname}」({code})", {"args": args}
    if name in ("save_brand", "assign_product_brand", "merge_brands", "save_pack_ratio"):
        label = {"save_brand": "保存品牌", "assign_product_brand": "批量归属品牌", "merge_brands": "合并品牌", "save_pack_ratio": "保存包装比例"}[name]
        return "catalog", label, "brand", rid, f"{label} {args.get('name') or args.get('brand_id') or args.get('sku') or ''}".strip(), {"args": args}
    if name in ("create_warehouse", "save_warehouse", "save_location", "save_warehouse_layout"):
        label = {"create_warehouse": "新建仓库", "save_warehouse": "编辑仓库", "save_location": "保存库位", "save_warehouse_layout": "保存仓库布局"}[name]
        wid = args.get("warehouse_id") or args.get("id") or rid
        return "warehouse", label, "warehouse", str(wid), f"{label} {args.get('name') or wid or ''}".strip(), {"args": {k: v for k, v in args.items() if k not in ("upserts", "archive_ids")}, "upsert_count": len(args.get("upserts") or []) if isinstance(args.get("upserts"), list) else 0}
    if name in ("save_print_template", "archive_print_template", "restore_print_template", "import_print_template", "save_print_profile", "set_print_default"):
        label = {
            "save_print_template": "保存打印模板", "archive_print_template": "归档打印模板",
            "restore_print_template": "恢复打印模板", "import_print_template": "导入打印模板",
            "save_print_profile": "保存套打校准", "set_print_default": "设置默认打印模板",
        }[name]
        tid = args.get("id") or args.get("template_id") or rid
        return "print", label, "print_template", str(tid), f"{label} {args.get('name') or tid or ''}".strip(), {"args": args}
    if name == "save_app_settings":
        return "settings", "保存设置", "settings", "", "保存应用设置", {"args": args}
    label = name.replace("_", " ")
    return "other", "系统操作", "action", rid, f"执行操作 {label}" + (f"（{rid}）" if rid else ""), {"args": args}


def maybe_log_action(service: Any, name: str, args: dict[str, Any], result: dict[str, Any], source: str) -> None:
    if not isinstance(result, dict) or result.get("ok") is not True:
        return
    if result.get("dry_run") or result.get("replayed"):
        return
    if name.startswith(("list_", "get_", "report_", "preview_")) or name in READ_ONLY_EXACT:
        return
    try:
        category, action_label, entity_type, entity_id, summary, detail = describe_action(name, args, result)
        record(service, category=category, action=action_label, summary=summary,
               entity_type=entity_type, entity_id=entity_id, detail=detail, source=source)
    except Exception:
        return None


def _validate_date(value: Any, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是 YYYY-MM-DD 日期字符串")
    s = value.strip()
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError as exc:
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是 YYYY-MM-DD 格式的有效日期") from exc
    return s


def _like(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def list_logs_data(conn: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    _check_keys(args, set(), {"date_from", "date_to", "category", "query", "limit", "offset"})
    date_from = _validate_date(args.get("date_from"), "date_from")
    date_to = _validate_date(args.get("date_to"), "date_to")
    if date_from and date_to and date_from > date_to:
        raise BizError("INVALID_ARGUMENT", "开始日期不能晚于结束日期")
    category = _opt_text(args, "category", 32)
    if category and category not in CATEGORIES:
        raise BizError("INVALID_ARGUMENT", "category 非法")
    query = _opt_text(args, "query", 200)
    limit = _int_in_range(args["limit"], "limit", 1, MAX_LIMIT) if args.get("limit") is not None else 200
    offset = _int_in_range(args["offset"], "offset", 0, 10**9) if args.get("offset") is not None else 0

    clauses, bind = [], []
    if category:
        clauses.append("category = ?")
        bind.append(category)
    if query:
        pat = _like(query)
        clauses.append("(summary LIKE ? ESCAPE '\\' OR action LIKE ? ESCAPE '\\' OR actor_name LIKE ? ESCAPE '\\' OR COALESCE(entity_id,'') LIKE ? ESCAPE '\\')")
        bind.extend([pat, pat, pat, pat])
    sql = "SELECT * FROM audit_logs"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC"
    rows = conn.execute(sql, bind).fetchall()
    filtered = []
    for r in rows:
        day = _local_date(r["created_at"])
        if date_from and day < date_from:
            continue
        if date_to and day > date_to:
            continue
        filtered.append(r)
    total = len(filtered)
    page = filtered[offset:offset + limit]
    items = []
    for r in page:
        detail = r["detail_json"]
        if detail:
            try:
                detail = json.loads(detail)
            except (TypeError, ValueError):
                pass
        items.append({
            "id": r["id"], "created_at": r["created_at"], "date": _local_date(r["created_at"]),
            "actor_id": r["actor_id"], "actor_name": r["actor_name"], "actor_role": r["actor_role"],
            "category": r["category"], "category_label": CATEGORIES.get(r["category"], "其他"),
            "action": r["action"], "entity_type": r["entity_type"], "entity_id": r["entity_id"],
            "summary": r["summary"], "detail": detail, "source": r["source"],
        })
    return {"items": items, "total": total, "categories": CATEGORIES, "limit": limit, "offset": offset}

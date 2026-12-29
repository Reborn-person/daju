"""安卓 App 专用接口（/api/m/*）与角色化数据裁剪。

- server.py 在完成登录鉴权与角色路由拦截后调用这里的 handle_get / handle_post；
- 业务规则全部复用 InventoryService 的现有动作（list_products / save_doc_draft /
  post_doc_draft / resolve_price / get_trade_options ...），不在这里重写库存或单据规则；
- 顾客返回的商品不带任何价格字段；经理/普通成员/管理员只拿到标准售价，永远不下发进价。
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from http import HTTPStatus
from typing import Any

# 角色能力表：与 server.py 的路由拦截共同构成权限边界
ROLE_CAPS: dict[str, dict[str, bool]] = {
    "admin": {"view_prices": True, "manage_drafts": True, "approve": True, "scan_price": True},
    "member": {"view_prices": True, "manage_drafts": True, "approve": False, "scan_price": True},
    "manager": {"view_prices": True, "manage_drafts": True, "approve": False, "scan_price": True},
    "customer": {"view_prices": False, "manage_drafts": False, "approve": False, "scan_price": True},
}
# 手机端允许新建/编辑的单据类型（其余类型在电脑端处理）
MOBILE_EDIT_KINDS = frozenset({"sale", "purchase"})
MAX_SEARCH_LEN = 80
MAX_CODE_LEN = 128


class MobileError(Exception):
    def __init__(self, code: str, message: str, status: int = HTTPStatus.BAD_REQUEST, details: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details


def _success(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _failure(code: str, message: str, details: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        err["details"] = details
    return {"ok": False, "error": err}


def _role(user: dict[str, Any]) -> str:
    return str((user or {}).get("role") or "")


def _caps(user: dict[str, Any]) -> dict[str, bool]:
    return dict(ROLE_CAPS.get(_role(user), ROLE_CAPS["customer"]))


def _require_cap(user: dict[str, Any], cap: str) -> None:
    if not _caps(user).get(cap):
        raise MobileError("FORBIDDEN", "当前账号角色无权使用该功能。", HTTPStatus.FORBIDDEN)


def _execute(service: Any, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """调用现有业务动作；失败时把业务错误转成 MobileError。"""
    res = service.execute(name, args or {}, source="web")
    if not isinstance(res, dict):
        raise MobileError("INTERNAL_ERROR", "服务返回格式异常。", HTTPStatus.INTERNAL_SERVER_ERROR)
    if not res.get("ok"):
        err = res.get("error") if isinstance(res.get("error"), dict) else {}
        code = str(err.get("code") or "MOBILE_ERROR")
        message = str(err.get("message") or "操作失败。")
        details = err.get("details")
        status = HTTPStatus.NOT_FOUND if code.endswith("_NOT_FOUND") else HTTPStatus.BAD_REQUEST
        raise MobileError(code, message, status, details)
    data = res.get("data")
    return data if isinstance(data, dict) else {}


def _q1(query: dict[str, Any], key: str, default: str = "") -> str:
    raw = (query or {}).get(key)
    if isinstance(raw, list):
        raw = raw[0] if raw else default
    if raw is None:
        return default
    return str(raw).strip()


def _parse_int(raw: Any, default: int, lo: int, hi: int) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        value = default
    return max(lo, min(hi, value))


# ---------------- 商品字段裁剪 ----------------
def _public_product(row: dict[str, Any], *, include_price: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "sku": str(row.get("sku") or ""),
        "name": str(row.get("name") or ""),
        "spec": str(row.get("spec") or ""),
        "barcode": str(row.get("barcode") or ""),
        "unit": str(row.get("unit") or ""),
        "brand": str(row.get("brand") or ""),
        "category": str(row.get("category") or ""),
        "stock": int(row.get("stock") or 0),
        "low_stock": bool(row.get("low_stock")),
    }
    if include_price:
        price = row.get("sale_price_cents")
        out["sale_price_cents"] = int(price) if isinstance(price, (int, float)) and not isinstance(price, bool) else None
    return out


def _find_unit_by_barcode(service: Any, code: str) -> dict[str, Any] | None:
    """按包装单位条码（trade_units.barcode）反查包装信息；表未接入或查询失败时返回 None。"""
    try:
        with service.store.read() as conn:
            row = conn.execute(
                "SELECT sku, unit, unit_factor, barcode, active FROM trade_units "
                "WHERE barcode = ? AND barcode IS NOT NULL AND barcode != '' "
                "ORDER BY active DESC, unit_factor DESC, sku ASC LIMIT 1",
                (code,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT sku, unit, unit_factor, barcode, active FROM trade_units "
                    "WHERE lower(barcode) = lower(?) AND barcode IS NOT NULL AND barcode != '' "
                    "ORDER BY active DESC, unit_factor DESC, sku ASC LIMIT 1",
                    (code,),
                ).fetchone()
            if row is None or not row["sku"]:
                return None
            return {
                "sku": str(row["sku"]), "unit": str(row["unit"] or ""),
                "unit_factor": int(row["unit_factor"] or 1), "barcode": str(row["barcode"] or ""),
                "active": bool(row["active"]),
            }
    except (sqlite3.Error, AttributeError, KeyError, ValueError):
        return None


def _get_product_row(service: Any, sku: str) -> dict[str, Any] | None:
    try:
        data = _execute(service, "list_products", {"sku": sku, "limit": 1})
    except MobileError:
        return None
    items = data.get("items") or []
    return items[0] if items else None


def _find_sku_alias(service: Any, code: str) -> dict[str, Any] | None:
    """合并重复商品后，旧 SKU 在 product_sku_aliases 中指向主商品；扫码旧标签仍能定位。"""
    try:
        with service.store.read() as conn:
            row = conn.execute("SELECT * FROM product_sku_aliases WHERE old_sku = ?", (code,)).fetchone()
            if row is None:
                row = conn.execute("SELECT * FROM product_sku_aliases WHERE lower(old_sku) = lower(?)", (code,)).fetchone()
            if row is None:
                return None
            return {
                "new_sku": str(row["new_sku"] or ""), "unit": str(row["unit"] or ""),
                "unit_factor": int(row["unit_factor"] or 1), "barcode": row["barcode"],
            }
    except (sqlite3.Error, AttributeError, KeyError, ValueError):
        return None


def _scan_resolve(service: Any, code: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """按包装条码 → 商品条码 → SKU 的顺序解析扫码内容，返回 (商品行, 扫码元信息)。

    优先级：包装单位条码最具体（能区分箱/瓶/提）；其次商品条码；最后内部商品码（SKU）。
    """
    meta: dict[str, Any] = {
        "code": code, "matched_by": "", "matched_barcode": None,
        "matched_unit": "", "unit_factor": 1, "base_unit": "",
    }

    def finish(row: dict[str, Any] | None, matched_by: str, barcode: str | None = None,
               unit: str | None = None, factor: int | None = None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        meta["matched_by"] = matched_by
        meta["matched_barcode"] = barcode
        if row is not None:
            base_unit = str(row.get("unit") or "")
            meta["base_unit"] = base_unit
            meta["matched_unit"] = str(unit or base_unit)
            meta["unit_factor"] = int(factor or 1)
        return row, meta

    # 1) 包装单位条码（可以区分不同包装）
    unit_info = _find_unit_by_barcode(service, code)
    if unit_info:
        row = _get_product_row(service, unit_info["sku"])
        if row is not None:
            return finish(row, "unit_barcode", unit_info["barcode"] or code,
                          unit_info["unit"], unit_info["unit_factor"])

    # 2) 商品级条码
    try:
        data = _execute(service, "list_products", {"barcode": code, "limit": 5})
    except MobileError:
        data = {}
    items = data.get("items") or []
    if items:
        row = items[0]
        return finish(row, "product_barcode", str(row.get("barcode") or code))

    # 3) 商品编码（SKU）
    try:
        data = _execute(service, "list_products", {"sku": code, "limit": 1})
    except MobileError:
        data = {}
    items = data.get("items") or []
    if items:
        return finish(items[0], "sku", None)

    # 4) 有限模糊查询兜底（最终仍要求 SKU 或条码精确相等）
    try:
        data = _execute(service, "list_products", {"query": code, "limit": 20})
    except MobileError:
        return None, meta
    low = code.lower()
    for row in data.get("items") or []:
        if str(row.get("sku") or "").lower() == low:
            return finish(row, "sku", None)
        if str(row.get("barcode") or "").lower() == low:
            return finish(row, "product_barcode", str(row.get("barcode") or code))
    alias = _find_sku_alias(service, code)
    if alias and alias.get("new_sku"):
        row = _get_product_row(service, alias["new_sku"])
        if row is not None:
            return finish(row, "legacy_sku", alias.get("barcode"), alias.get("unit"), alias.get("unit_factor"))
    return None, meta


def _resolve_unit_price(service: Any, row: dict[str, Any], unit: str, factor: int) -> tuple[int | None, bool]:
    """取匹配包装单位的参考售价；优先标准报价，缺价表时按基础单位标准售价×倍率估算。"""
    sku = str(row.get("sku") or "")
    try:
        quoted = _execute(service, "resolve_price", {"sku": sku, "unit": unit, "quantity": 1})
        price = quoted.get("unit_price_cents")
        if isinstance(price, int) and price > 0:
            return price, False
    except MobileError:
        pass
    base = row.get("sale_price_cents")
    if isinstance(base, (int, float)) and not isinstance(base, bool) and base > 0:
        return int(base) * max(1, int(factor or 1)), True
    return None, False


# ---------------- GET handlers ----------------
def _bootstrap(service: Any, user: dict[str, Any], query: dict[str, Any] | None = None) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    try:
        settings = _execute(service, "get_app_settings", {"keys": ["shop_title", "shop_tel"]}).get("settings") or {}
    except MobileError:
        pass
    warehouses: list[dict[str, str]] = []
    try:
        items = _execute(service, "list_warehouses", {"active": True}).get("items") or []
        for w in items:
            wid = str(w.get("id") or "")
            if wid:
                warehouses.append({"id": wid, "name": str(w.get("name") or wid)})
    except MobileError:
        pass
    default_wh = next((w["id"] for w in warehouses if w["id"] == "WH-DEFAULT"), warehouses[0]["id"] if warehouses else "")
    return {
        "user": {
            "id": user.get("id"), "username": user.get("username"),
            "display_name": user.get("display_name"), "role": user.get("role"),
            "role_label": user.get("role_label"),
        },
        "caps": _caps(user),
        "shop": {
            "title": str(settings.get("shop_title") or "大橘进销存"),
            "tel": str(settings.get("shop_tel") or ""),
        },
        "warehouses": warehouses,
        "default_warehouse_id": default_wh,
    }


def _products(service: Any, user: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]:
    q = _q1(query, "q")[:MAX_SEARCH_LEN]
    page = _parse_int(_q1(query, "page", "1"), 1, 1, 100000)
    limit = _parse_int(_q1(query, "limit", "30"), 30, 1, 100)
    args: dict[str, Any] = {"limit": limit, "offset": (page - 1) * limit}
    if q:
        args["query"] = q
    data = _execute(service, "list_products", args)
    include_price = bool(_caps(user).get("view_prices"))
    items = [_public_product(r, include_price=include_price) for r in (data.get("items") or [])]
    return {
        "items": items,
        "total": int(data.get("total") or 0),
        "page": page,
        "limit": limit,
        "price_visible": include_price,
    }


def _product(service: Any, user: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]:
    sku = _q1(query, "sku")[:64]
    if not sku:
        raise MobileError("INVALID_ARGUMENT", "缺少 sku 参数。")
    data = _execute(service, "list_products", {"sku": sku, "limit": 1})
    items = data.get("items") or []
    if not items:
        raise MobileError("PRODUCT_NOT_FOUND", f"未找到商品：{sku}", HTTPStatus.NOT_FOUND)
    return {"product": _public_product(items[0], include_price=bool(_caps(user).get("view_prices")))}


def _scan(service: Any, user: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]:
    _require_cap(user, "scan_price")
    code = _q1(query, "code")[:MAX_CODE_LEN]
    if not code:
        raise MobileError("INVALID_ARGUMENT", "缺少 code 参数。")
    # 扫码看价：任何登录角色（含顾客）都可以通过扫码看到该商品售价
    row, meta = _scan_resolve(service, code)
    if not row:
        raise MobileError("PRODUCT_NOT_FOUND", f"未找到条码/编码对应的商品：{code}", HTTPStatus.NOT_FOUND)
    scan = dict(meta)
    unit_price, estimated = _resolve_unit_price(service, row, scan.get("matched_unit") or str(row.get("unit") or ""),
                                                int(scan.get("unit_factor") or 1))
    scan["unit_price_cents"] = unit_price
    scan["unit_price_estimated"] = bool(estimated)
    return {"product": _public_product(row, include_price=True), "price_revealed_by_scan": True, "scan": scan}


def _options(service: Any, user: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]:
    _require_cap(user, "manage_drafts")
    kind = _q1(query, "kind", "sale")
    if kind not in ("sale", "purchase"):
        raise MobileError("INVALID_ARGUMENT", "kind 只能是 sale 或 purchase。")
    sku = _q1(query, "sku")[:64]
    warehouse_id = _q1(query, "warehouse_id")[:64]
    out: dict[str, Any] = {"units": [], "base_unit": "", "default_unit": "", "locations": []}
    if sku:
        opts = _execute(service, "get_trade_options", {"kind": kind, "sku": sku})
        out["units"] = opts.get("units") or []
        out["base_unit"] = opts.get("base_unit") or ""
        out["default_unit"] = opts.get("default_unit") or ""
    if warehouse_id:
        try:
            loc_data = _execute(service, "list_locations", {"warehouse_id": warehouse_id})
            locs = []
            for loc in loc_data.get("items") or []:
                if loc.get("active") is False or loc.get("active") == 0:
                    continue
                if loc.get("object_type") not in (None, "bin", "staging"):
                    continue
                lid = str(loc.get("id") or "")
                if not lid:
                    continue
                locs.append({
                    "id": lid,
                    "code": str(loc.get("code") or lid),
                    "name": str(loc.get("name") or loc.get("code") or lid),
                    "object_type": str(loc.get("object_type") or "bin"),
                })
            out["locations"] = locs
        except MobileError:
            out["locations"] = []
    return out


def _partners(service: Any, user: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]:
    _require_cap(user, "manage_drafts")
    raw_kind = _q1(query, "kind", "customer")
    pkind = {"sale": "customer", "purchase": "supplier"}.get(raw_kind, raw_kind)
    if pkind not in ("customer", "supplier"):
        raise MobileError("INVALID_ARGUMENT", "kind 只能是 customer 或 supplier。")
    q = _q1(query, "q")[:MAX_SEARCH_LEN]
    args: dict[str, Any] = {"kind": pkind, "active": True}
    if q:
        args["query"] = q
    data = _execute(service, "list_partners", args)
    items = []
    for p in data.get("items") or []:
        items.append({
            "id": str(p.get("id") or ""),
            "code": str(p.get("code") or ""),
            "name": str(p.get("name") or ""),
            "phone": str(p.get("phone") or ""),
        })
    return {"items": items, "kind": pkind}


KIND_LABELS = {
    "sale": "销售出库单", "purchase": "采购入库单", "transfer": "库存调拨单",
    "stocktake": "库存盘点单", "sale_return": "销售退货单", "purchase_return": "采购退货单",
}


def _local_day(iso: Any) -> str:
    text = str(iso or "").strip()
    if not text:
        return ""
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return text[:10]


def _clean_day(raw: Any) -> str:
    text = str(raw or "").strip()[:10]
    if len(text) == 10 and text[4] == "-" and text[7] == "-" and text[:4].isdigit() and text[5:7].isdigit() and text[8:10].isdigit():
        return text
    return ""


def _mobile_status(raw: str) -> str:
    if raw in ("draft", "posting"):
        return "pending"
    return raw


def _drafts(service: Any, user: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]:
    _require_cap(user, "manage_drafts")
    status_raw = _q1(query, "status", "")
    mapped = {"": "", "all": "all", "pending": "draft", "draft": "draft", "posted": "posted", "void": "void"}.get(status_raw)
    if mapped is None:
        raise MobileError("INVALID_ARGUMENT", "status 只能是 pending/posted/void/all。")
    q = _q1(query, "q")[:MAX_SEARCH_LEN].lower()
    date_from = _clean_day(_q1(query, "date_from", ""))
    date_to = _clean_day(_q1(query, "date_to", ""))
    limit = _parse_int(_q1(query, "limit", "100"), 100, 1, 500)
    args: dict[str, Any] = {"limit": limit}
    if mapped:
        args["status"] = mapped
    data = _execute(service, "list_doc_drafts", args)
    raw_items = data.get("items") or []
    if q or date_from or date_to:
        matched_skus: set[str] = set()
        if q:
            try:
                pres = _execute(service, "list_products", {"query": q[:MAX_SEARCH_LEN], "limit": 50})
                matched_skus = {str(p.get("sku") or "") for p in (pres.get("items") or []) if p.get("sku")}
            except MobileError:
                matched_skus = set()
        filtered = []
        for d in raw_items:
            day = _local_day(d.get("created_at"))
            if date_from and (not day or day < date_from):
                continue
            if date_to and (not day or day > date_to):
                continue
            if q:
                parts = [
                    KIND_LABELS.get(str(d.get("kind") or ""), ""), str(d.get("partner") or ""),
                    str(d.get("maker") or ""), str(d.get("note") or ""), str(d.get("doc_no") or ""),
                ]
                sku_hit = False
                for ln in d.get("lines") or []:
                    if isinstance(ln, dict):
                        parts.append(f"{ln.get('sku') or ''} {ln.get('name') or ''} {ln.get('unit') or ''}")
                        if str(ln.get("sku") or "") in matched_skus:
                            sku_hit = True
                if not sku_hit and q not in " ".join(parts).lower():
                    continue
            filtered.append(d)
        raw_items = filtered
    items = []
    for d in raw_items:
        raw_st = str(d.get("status") or "")
        kind = str(d.get("kind") or "")
        items.append({
            "id": str(d.get("id") or ""),
            "doc_no": str(d.get("doc_no") or ""),
            "kind": kind,
            "status": _mobile_status(raw_st),
            "raw_status": raw_st,
            "partner_id": d.get("partner_id"),
            "partner": str(d.get("partner") or ""),
            "warehouse_id": str(d.get("warehouse_id") or ""),
            "maker": str(d.get("maker") or ""),
            "reviewer": d.get("reviewer"),
            "total_cents": d.get("total_cents"),
            "note": str(d.get("note") or ""),
            "created_at": d.get("created_at"),
            "updated_at": d.get("updated_at"),
            "posted_document_id": d.get("posted_document_id"),
            "posted_at": d.get("posted_at"),
            "revision": d.get("revision"),
            "line_count": len(d.get("lines") or []),
            "editable": kind in MOBILE_EDIT_KINDS and raw_st == "draft",
        })
    raw_counts = data.get("counts") or {}
    counts = {
        "pending": int(raw_counts.get("draft") or 0) + int(raw_counts.get("posting") or 0),
        "posted": int(raw_counts.get("posted") or 0),
        "void": int(raw_counts.get("void") or 0),
    }
    return {"items": items, "counts": counts}


def _draft_detail(service: Any, user: dict[str, Any], query: dict[str, Any]) -> dict[str, Any]:
    _require_cap(user, "manage_drafts")
    draft_id = _q1(query, "id")[:100]
    if not draft_id:
        raise MobileError("INVALID_ARGUMENT", "缺少 id 参数。")
    draft = _execute(service, "get_doc_draft", {"id": draft_id})
    raw_st = str(draft.get("status") or "")
    kind = str(draft.get("kind") or "")
    out = dict(draft)
    out["status"] = _mobile_status(raw_st)
    out["raw_status"] = raw_st
    out["editable"] = kind in MOBILE_EDIT_KINDS and raw_st == "draft"
    out["mobile_editable"] = kind in MOBILE_EDIT_KINDS
    return {"draft": out}


# ---------------- POST handlers ----------------
def _quote(service: Any, user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    _require_cap(user, "manage_drafts")
    args: dict[str, Any] = {
        "sku": str(body.get("sku") or "").strip(),
        "unit": str(body.get("unit") or "").strip(),
    }
    qty = body.get("quantity")
    if isinstance(qty, bool) or not isinstance(qty, int):
        raise MobileError("INVALID_ARGUMENT", "quantity 必须是正整数。")
    args["quantity"] = qty
    if body.get("partner_id") not in (None, ""):
        args["partner_id"] = str(body.get("partner_id")).strip()
    elif body.get("partner") not in (None, ""):
        args["partner"] = str(body.get("partner")).strip()
    data = _execute(service, "resolve_price", args)
    keys = ("unit_price_cents", "total_cents", "price_source", "quote_ref", "as_of", "price_rule_id")
    return {k: data.get(k) for k in keys if k in data}


def _clean_lines(kind: str, raw_lines: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_lines, list) or not raw_lines:
        raise MobileError("INVALID_ARGUMENT", "明细不能为空，请至少添加一行商品。")
    if len(raw_lines) > 200:
        raise MobileError("INVALID_ARGUMENT", "明细行数过多。")
    out: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_lines):
        if not isinstance(raw, dict):
            raise MobileError("INVALID_ARGUMENT", f"第 {idx + 1} 行格式不正确。")
        row: dict[str, Any] = {}
        for key in ("sku", "name", "unit", "quote_ref", "warehouse_id", "location_id"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                row[key] = val.strip()[:200]
        if not row.get("sku"):
            raise MobileError("INVALID_ARGUMENT", f"第 {idx + 1} 行缺少商品编码。")
        qty = raw.get("quantity")
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
            raise MobileError("INVALID_ARGUMENT", f"第 {idx + 1} 行数量必须是正整数。")
        row["quantity"] = qty
        price = raw.get("unit_price_cents")
        mode = str(raw.get("price_mode") or "").strip().lower()
        if mode == "auto":
            if not row.get("quote_ref"):
                raise MobileError("INVALID_ARGUMENT", f"第 {idx + 1} 行自动报价缺少 quote_ref，请重新取价。")
            row["price_mode"] = "auto"
            if isinstance(price, int) and not isinstance(price, bool) and price >= 0:
                row["unit_price_cents"] = price
        else:
            if isinstance(price, bool) or not isinstance(price, int) or price < 1:
                raise MobileError("INVALID_ARGUMENT", f"第 {idx + 1} 行单价必须是大于 0 的金额（分）。")
            row["price_mode"] = "manual"
            row["unit_price_cents"] = price
            row.pop("quote_ref", None)
        if kind == "purchase" and row["price_mode"] == "auto":
            raise MobileError("INVALID_ARGUMENT", "采购单只支持手输单价。")
        out.append(row)
    return out


def _draft_save(service: Any, user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    _require_cap(user, "manage_drafts")
    request_id = str(body.get("request_id") or "").strip()[:100]
    if not request_id:
        raise MobileError("INVALID_ARGUMENT", "缺少 request_id。")
    draft_id = str(body.get("id") or "").strip()[:100]
    existing: dict[str, Any] | None = None
    if draft_id:
        existing = _execute(service, "get_doc_draft", {"id": draft_id})
        if existing.get("status") != "draft":
            raise MobileError("DRAFT_NOT_EDITABLE", "该单据已过账或已作废，不能再修改。")
        kind = str(existing.get("kind") or "")
        if kind not in MOBILE_EDIT_KINDS:
            raise MobileError("MOBILE_KIND_UNSUPPORTED", "手机端只支持编辑销售出库和采购入库单据，请到电脑端编辑。")
    else:
        kind = str(body.get("kind") or "").strip()
        if kind not in MOBILE_EDIT_KINDS:
            raise MobileError("MOBILE_KIND_UNSUPPORTED", "手机端只支持新建销售出库和采购入库单据。")

    args: dict[str, Any] = {
        "request_id": request_id,
        "kind": kind,
        "maker": str(user.get("display_name") or user.get("username") or ""),
        "lines": _clean_lines(kind, body.get("lines")),
    }
    if draft_id:
        args["id"] = draft_id
        rev = body.get("expected_revision")
        if isinstance(rev, int) and not isinstance(rev, bool):
            args["expected_revision"] = rev
    for key in ("partner_id", "partner", "warehouse_id", "location_id", "note"):
        val = body.get(key)
        if isinstance(val, str) and val.strip():
            args[key] = val.strip()[:200]
    # 销售/采购都不允许同时带 partner_id 与 partner 文本
    if args.get("partner_id") and args.get("partner"):
        args.pop("partner", None)
    draft = _execute(service, "save_doc_draft", args)
    out = dict(draft)
    raw_st = str(draft.get("status") or "")
    out["status"] = _mobile_status(raw_st)
    out["raw_status"] = raw_st
    out["editable"] = kind in MOBILE_EDIT_KINDS and raw_st == "draft"
    return {"draft": out}


def _draft_approve(service: Any, user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    _require_cap(user, "approve")
    draft_id = str(body.get("id") or "").strip()[:100]
    if not draft_id:
        raise MobileError("INVALID_ARGUMENT", "缺少 id 参数。")
    request_id = str(body.get("request_id") or "").strip()[:100] or ("m-appr-" + uuid.uuid4().hex)
    args: dict[str, Any] = {
        "id": draft_id,
        "request_id": request_id,
        "reviewer": str(user.get("display_name") or user.get("username") or ""),
    }
    rev = body.get("expected_revision")
    if isinstance(rev, int) and not isinstance(rev, bool):
        args["expected_revision"] = rev
    doc = _execute(service, "post_doc_draft", args)
    return {"document": doc, "document_id": doc.get("id") or doc.get("doc_no") or ""}


# ---------------- 路由入口 ----------------
GET_ROUTES = {
    "/api/m/bootstrap": _bootstrap,
    "/api/m/products": _products,
    "/api/m/product": _product,
    "/api/m/scan": _scan,
    "/api/m/options": _options,
    "/api/m/partners": _partners,
    "/api/m/drafts": _drafts,
    "/api/m/draft": _draft_detail,
}

POST_ROUTES = {
    "/api/m/quote": _quote,
    "/api/m/drafts/save": _draft_save,
    "/api/m/drafts/approve": _draft_approve,
}


def handle_get(service: Any, user: dict[str, Any], path: str, query: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    try:
        fn = GET_ROUTES.get(path)
        if fn is None:
            raise MobileError("NOT_FOUND", "接口不存在。", HTTPStatus.NOT_FOUND)
        return HTTPStatus.OK, _success(fn(service, user, query or {}))
    except MobileError as err:
        return err.status, _failure(err.code, err.message, err.details)
    except sqlite3.Error:
        return HTTPStatus.INTERNAL_SERVER_ERROR, _failure("DATABASE_ERROR", "数据库操作失败，请稍后重试。")
    except Exception:
        return HTTPStatus.INTERNAL_SERVER_ERROR, _failure("INTERNAL_ERROR", "服务内部错误，请稍后重试。")


def handle_post(service: Any, user: dict[str, Any], path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    try:
        fn = POST_ROUTES.get(path)
        if fn is None:
            raise MobileError("NOT_FOUND", "接口不存在。", HTTPStatus.NOT_FOUND)
        return HTTPStatus.OK, _success(fn(service, user, body or {}))
    except MobileError as err:
        return err.status, _failure(err.code, err.message, err.details)
    except sqlite3.Error:
        return HTTPStatus.INTERNAL_SERVER_ERROR, _failure("DATABASE_ERROR", "数据库操作失败，请稍后重试。")
    except Exception:
        return HTTPStatus.INTERNAL_SERVER_ERROR, _failure("INTERNAL_ERROR", "服务内部错误，请稍后重试。")

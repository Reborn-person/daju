"""Business service for the inventory core (multi-warehouse + warehouse layout).

All public calls go through InventoryService.execute(name, args, *, source='web',
dry_run=False) and return a JSON-serializable dict:
  success: {"ok": True, "data": ...} (plus "dry_run": True / "replayed": True when applicable)
  failure: {"ok": False, "error": {"code": "...", "message": "...", "details": ...}}
"""

from __future__ import annotations

import importlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from .store import Store, utc_now_iso
from inventory.warehouse.common import (
    ALLOWED_SOURCES,
    MAX_LIMIT,
    MAX_NAME_LEN,
    MAX_NOTE_LEN,
    MAX_PARTNER_LEN,
    MAX_PRICE_CENTS,
    MAX_QUANTITY,
    MAX_REQUEST_ID_LEN,
    MAX_SKU_LEN,
    MAX_UNIT_LEN,
    BizError,
    _check_keys,
    _clean_text,
    _int_in_range,
    _lookup_product,
    _opt_text,
    _product_selector,
    _require_dict,
    _row_to_product,
    _validate_limit,
    _validate_offset,
)
from inventory.warehouse import posting as wh_posting
from inventory.warehouse import warehouses as wh_warehouses

_DRY_RUN_COMPLETE = "_DryRunComplete"


class _DryRunComplete(Exception):
    """Raised inside a write transaction to force rollback on dry-run."""

    def __init__(self, payload: dict[str, Any]):
        super().__init__("dry run rollback")
        self.payload = payload


class InventoryService:
    """Entry point shared by Web, MCP and chat integrations."""

    def __init__(self, db_path: str | Path):
        self.store = Store(db_path)
        self._installed_actions: dict[str, Any] | None = None

    def execute(self, name: str, args: dict, *, source: str = "web", dry_run: bool = False) -> dict[str, Any]:
        try:
            if not isinstance(name, str):
                raise BizError("UNKNOWN_TOOL", "工具名称必须是字符串")
            if not isinstance(source, str) or source not in ALLOWED_SOURCES:
                raise BizError("INVALID_SOURCE", f"非法的来源：{source!r}（支持 web/mcp/chat/demo）")
            if not isinstance(dry_run, bool):
                raise BizError("INVALID_ARGUMENT", "dry_run 必须是布尔值")
            _require_dict(args)
            handler = self._handlers().get(name)
            if handler is None:
                raise BizError("UNKNOWN_TOOL", f"未知的工具名称：{name}", {"tool": name})
            result = handler(args, source, dry_run)
            json.dumps(result, ensure_ascii=False)
            if isinstance(result, dict) and result.get("ok") is True:
                try:
                    from inventory.oplog import service as oplog_service
                    oplog_service.maybe_log_action(self, name, args, result, source)
                except Exception:
                    pass
            return result
        except BizError as exc:
            return {"ok": False, "error": exc.to_dict()}
        except sqlite3.Error as exc:
            return {"ok": False, "error": {"code": "DATABASE_ERROR", "message": f"数据库操作失败：{exc}"}}
        except Exception as exc:  # never leak exceptions to callers
            return {"ok": False, "error": {"code": "INTERNAL_ERROR", "message": f"内部错误：{exc}"}}

    def _handlers(self):
        handlers = {
            "preview_catalog_import": self._preview_catalog_import,
            "import_catalog": self._import_catalog,
            "catalog_health": self._catalog_health,
            "list_catalog_categories": self._list_catalog_categories,
            "create_product": self._create_product,
            "list_products": self._list_products,
            "get_stock": self._get_stock,
            "purchase": self._purchase,
            "sale": self._sale,
            "list_documents": self._list_documents,
            "get_document": self._get_document,
            "list_movements": self._list_movements,
        }
        wh_posting.register_posting_actions(handlers, self)
        wh_warehouses.register_warehouse_actions(handlers, self)
        from inventory.drafts import register_draft_actions
        register_draft_actions(handlers, self)
        from inventory.warehouse.schema import INTEGRATION_MODULES
        for mod_name in INTEGRATION_MODULES:
            try:
                mod = importlib.import_module(mod_name)
            except ModuleNotFoundError as exc:
                pkg = mod_name.rpartition(".")[0]
                if exc.name in (mod_name, pkg):
                    continue
                raise RuntimeError(f"模块 {mod_name} 内部依赖导入失败：{exc}") from exc
            actions_fn = getattr(mod, "actions", None)
            if callable(actions_fn):
                extra = actions_fn(self) or {}
                for act_name, act_handler in extra.items():
                    if act_name in handlers:
                        raise RuntimeError(f"模块 {mod_name} 动作重名：{act_name}")
                    handlers[act_name] = act_handler
        return handlers

    # ------------------------------------------------------------------
    # Idempotent write wrapper
    # ------------------------------------------------------------------

    def _write_op(
        self,
        tool: str,
        request_id: str,
        canonical_params: dict[str, Any],
        source: str,
        dry_run: bool,
        fn,
    ) -> dict[str, Any]:
        req_hash = json.dumps(canonical_params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        try:
            with self.store.write(immediate=True) as conn:
                row = conn.execute(
                    "SELECT tool, request_hash, response_json FROM idempotency WHERE source = ? AND request_id = ?",
                    (source, request_id),
                ).fetchone()
                if row is not None:
                    if row["tool"] != tool or row["request_hash"] != req_hash:
                        raise BizError(
                            "IDEMPOTENCY_CONFLICT",
                            "该请求编号（request_id）已用于不同的操作或参数，请更换新的 request_id",
                            {"request_id": request_id, "source": source},
                        )
                    payload = json.loads(row["response_json"])
                    payload["replayed"] = True
                    if dry_run:
                        payload["dry_run"] = True
                        raise _DryRunComplete(payload)
                    return payload

                data = fn(conn)
                payload = {"ok": True, "data": data}
                if dry_run:
                    payload["dry_run"] = True
                    raise _DryRunComplete(payload)
                conn.execute(
                    "INSERT INTO idempotency (source, request_id, tool, request_hash, response_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (source, request_id, tool, req_hash, json.dumps(payload, ensure_ascii=False), utc_now_iso()),
                )
                return payload
        except _DryRunComplete as done:
            return done.payload

    # ------------------------------------------------------------------
    # Products
    # ------------------------------------------------------------------


    def _preview_catalog_import(self, args, source, dry_run):
        from inventory.catalog import import_action
        return import_action(self, args, source, preview=True)

    def _import_catalog(self, args, source, dry_run):
        from inventory.catalog import import_action
        return import_action(self, args, source, preview=dry_run)

    def _catalog_health(self, args, source, dry_run):
        from inventory.catalog_health import catalog_health
        with self.store.read() as conn:
            return {"ok": True, "data": catalog_health(conn, args)}

    def _list_catalog_categories(self, args, source, dry_run):
        from collections import Counter
        _check_keys(args, set(), {"brand", "category"})
        filters = {k: _opt_text(args, k, 80) for k in args if args[k]}
        where = ' AND '.join(f'{k} = ?' for k in filters) or '1'
        with self.store.read() as conn:
            rows = conn.execute('SELECT brand,category,subcategory FROM products WHERE ' + where,
                                tuple(filters.values())).fetchall()
        def counts(field, fallback):
            totals = Counter(row[field] or fallback for row in rows)
            return [{"name": k, "count": v} for k, v in totals.most_common()]
        return {"ok": True, "data": {"total": len(rows), "brands": counts("brand", "未识别"),
                                      "categories": counts("category", "未分类"),
                                      "subcategories": counts("subcategory", "未分类")}}

    def _create_product(self, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, {"sku", "name", "unit", "request_id"}, {
            "low_stock", "brand", "brand_id", "category", "subcategory", "spec", "barcode",
            "purchase_price_cents", "sale_price_cents", "classification_source",
            "min_sale_price_cents", "sale_price2_cents",
        })
        sku = _clean_text(args["sku"], "sku", MAX_SKU_LEN)
        name = _clean_text(args["name"], "name", MAX_NAME_LEN)
        unit = _clean_text(args["unit"], "unit", MAX_UNIT_LEN)
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        low_stock = 0
        if "low_stock" in args and args["low_stock"] is not None:
            low_stock = _int_in_range(args["low_stock"], "low_stock", 0, MAX_QUANTITY)
        brand = _opt_text(args, "brand", 80)
        category = _opt_text(args, "category", 80)
        subcategory = _opt_text(args, "subcategory", 80)
        spec = _opt_text(args, "spec", 80)
        barcode = _opt_text(args, "barcode", 64)
        purchase_price_cents = _int_in_range(args["purchase_price_cents"], "purchase_price_cents", 0, MAX_PRICE_CENTS) if args.get("purchase_price_cents") is not None else None
        sale_price_cents = _int_in_range(args["sale_price_cents"], "sale_price_cents", 0, MAX_PRICE_CENTS) if args.get("sale_price_cents") is not None else None
        classification_source = _opt_text(args, "classification_source", 32)
        params = {
            "sku": sku, "name": name, "unit": unit, "low_stock": low_stock,
            "brand": brand, "category": category, "subcategory": subcategory,
            "spec": spec, "barcode": barcode, "purchase_price_cents": purchase_price_cents,
            "sale_price_cents": sale_price_cents, "classification_source": classification_source,
        }

        # 仅把新增参数在实际提供时计入幂等签名，兼容旧建档回执。
        brand_id = _opt_text(args, "brand_id", 64)
        if brand_id is not None:
            if brand is not None:
                raise BizError("INVALID_ARGUMENT", "品牌名称和品牌 ID 请只传一个")
            params["brand_id"] = _clean_text(brand_id, "brand_id", 64)
        for field in ("min_sale_price_cents", "sale_price2_cents"):
            if args.get(field) is not None:
                params[field] = _int_in_range(args[field], field, 0, MAX_PRICE_CENTS)

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            exists = conn.execute("SELECT 1 FROM products WHERE sku = ?", (sku,)).fetchone()
            if exists:
                raise BizError("SKU_ALREADY_EXISTS", f"SKU 已存在：{sku}", {"sku": sku})
            linked = None
            if brand_id or brand:
                from inventory.brands.integration import brand_index, ensure_brand
                if brand_id:
                    linked = next((b for b in brand_index(conn).values() if b['id'] == brand_id), None)
                else:
                    linked = ensure_brand(conn, _clean_text(brand, 'brand', 80))
                if not linked or not linked['active']:
                    raise BizError("BRAND_INACTIVE" if linked else "BRAND_NOT_FOUND", "该品牌已停用或不存在")
            now = utc_now_iso()
            conn.execute(
                "INSERT INTO products (sku,name,unit,low_stock,created_at,updated_at,brand_id,brand,brand_source,"
                "category,subcategory,spec,barcode,purchase_price_cents,sale_price_cents,min_sale_price_cents,"
                "sale_price2_cents,classification_source,manual_fields) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sku, name, unit, low_stock, now, now, linked['id'] if linked else None,
                 linked['name'] if linked else None, 'manual' if linked else 'unknown',
                 category, subcategory, spec, barcode, purchase_price_cents, sale_price_cents,
                 params.get('min_sale_price_cents'), params.get('sale_price2_cents'), classification_source,
                 json.dumps(['brand'] if linked else [])),
            )
            row = conn.execute("SELECT * FROM products WHERE sku = ?", (sku,)).fetchone()
            return _row_to_product(row)

        return self._write_op("create_product", request_id, params, source, dry_run, run)

    def _list_products(self, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        fields = {"sku": 64, "brand": 80, "brand_id": 64, "category": 80, "subcategory": 80, "barcode": 64}
        _check_keys(args, set(), set(fields) | {"query", "unassigned_brand", "limit", "offset"})
        clauses, bind = [], []
        query = _opt_text(args, "query", MAX_NAME_LEN)
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            searchable = ("sku", "name", "brand", "category", "subcategory", "barcode", "spec")
            clauses.append("(" + " OR ".join(f"{col} LIKE ? ESCAPE '\\'" for col in searchable) + ")")
            bind.extend([f"%{escaped}%"] * len(searchable))
        for field, length in fields.items():
            value = _opt_text(args, field, length)
            if value:
                clauses.append(f"{field} = ?")
                bind.append(value)
        if not isinstance(args.get("unassigned_brand", False), bool):
            raise BizError("INVALID_ARGUMENT", "unassigned_brand 必须是布尔值")
        if args.get("unassigned_brand"):
            clauses.append("brand_id IS NULL")
        limit, offset = _validate_limit(args), _validate_offset(args)
        sql = " FROM products" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        with self.store.read() as conn:
            total = conn.execute("SELECT COUNT(*)" + sql, bind).fetchone()[0]
            rows = conn.execute("SELECT *" + sql + " ORDER BY sku LIMIT ? OFFSET ?",
                                (*bind, limit or -1, offset))
            return {"ok": True, "data": {"items": [_row_to_product(r) for r in rows], "total": total}}

    def _get_stock(self, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        _check_keys(args, set(), {"sku", "name", "warehouse_id", "location_id"})
        key, value = _product_selector(args)
        wh_id = _opt_text(args, "warehouse_id", 64)
        loc_id = _opt_text(args, "location_id", 64)
        with self.store.read() as conn:
            row = _lookup_product(conn, key, value)
            out = _row_to_product(row)
            out["global_stock"] = row["stock"]
            out["base_unit"] = row["unit"]
            if wh_id or loc_id:
                from inventory.warehouse.warehouses import _get_warehouse, get_balance
                if wh_id:
                    wh = _get_warehouse(conn, wh_id)
                    wh_id = wh["id"]
                if loc_id:
                    loc = conn.execute("SELECT * FROM wh_locations WHERE id = ?", (loc_id,)).fetchone()
                    if loc is None and wh_id:
                        loc = conn.execute("SELECT * FROM wh_locations WHERE warehouse_id = ? AND code = ?", (wh_id, loc_id)).fetchone()
                    if loc is None:
                        raise BizError("LOCATION_NOT_FOUND", f"未找到库位：{loc_id}")
                    if wh_id and loc["warehouse_id"] != wh_id:
                        raise BizError("LOCATION_WAREHOUSE_MISMATCH", "库位不属于指定仓库")
                    wh_id = loc["warehouse_id"]
                    loc_id = loc["id"]
                    qty, rev = get_balance(conn, wh_id, loc_id, row["sku"])
                    out.update({"warehouse_id": wh_id, "location_id": loc_id, "qty_base": qty, "location_stock": qty, "revision": rev})
                else:
                    total = conn.execute(
                        "SELECT COALESCE(SUM(qty_base), 0) AS s FROM wh_balances WHERE warehouse_id = ? AND sku = ?",
                        (wh_id, row["sku"]),
                    ).fetchone()["s"]
                    out.update({"warehouse_id": wh_id, "warehouse_stock": total, "qty_base": total})
                out["stock"] = out["qty_base"]
                out["scope"] = {k: v for k, v in (("warehouse_id", wh_id), ("location_id", loc_id)) if v}
            return {"ok": True, "data": out}

    # ------------------------------------------------------------------
    # Orders & queries delegate to unified warehouse posting service
    # ------------------------------------------------------------------

    def _purchase(self, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        params, request_id, note, raw_lines, _ = wh_posting._normalize_order_input("purchase", args)
        return wh_posting._execute_posting(self, "purchase", params, request_id, note, raw_lines, source, dry_run)

    def _sale(self, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        params, request_id, note, raw_lines, _ = wh_posting._normalize_order_input("sale", args)
        return wh_posting._execute_posting(self, "sale", params, request_id, note, raw_lines, source, dry_run)

    def _list_documents(self, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        return wh_posting.list_documents(self, args, source, dry_run)

    def _get_document(self, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        return wh_posting.get_document(self, args, source, dry_run)

    def _list_movements(self, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        return wh_posting.list_movements(self, args)

"""Shared BizError and strict validation helpers (kept compatible with legacy service)."""

from __future__ import annotations

import importlib
import sqlite3
from datetime import datetime
from typing import Any

ALLOWED_SOURCES = frozenset({"web", "mcp", "chat", "demo"})
MAX_SKU_LEN = 64
MAX_NAME_LEN = 200
MAX_UNIT_LEN = 32
MAX_REQUEST_ID_LEN = 128
MAX_PARTNER_LEN = 200
MAX_NOTE_LEN = 500
MAX_QUANTITY = 1_000_000_000
MAX_PRICE_CENTS = 1_000_000_000
MAX_LIMIT = 500

DEFAULT_WAREHOUSE_ID = "WH-DEFAULT"


class BizError(Exception):
    def __init__(self, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            err["details"] = self.details
        return err


def _require_dict(args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise BizError("INVALID_ARGUMENT", "参数必须是对象（字典）")
    return args


def _check_keys(args: dict[str, Any], required: set[str], optional: set[str] = frozenset()) -> None:
    allowed = required | optional
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise BizError("INVALID_ARGUMENT", f"存在未知字段：{', '.join(unknown)}", {"unknown_fields": unknown})
    missing = sorted(required - set(args))
    if missing:
        raise BizError("INVALID_ARGUMENT", f"缺少必填字段：{', '.join(missing)}", {"missing_fields": missing})


def _clean_text(value: Any, field: str, max_len: int, *, strip_required: bool = True) -> str:
    if not isinstance(value, str):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是字符串")
    if not value.strip():
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 不能为空或纯空格")
    if strip_required and value != value.strip():
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 首尾不能包含空格")
    if len(value) > max_len:
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 长度不能超过 {max_len} 个字符")
    if any(ord(ch) < 32 for ch in value):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 不能包含控制字符")
    return value


def _opt_text(args: dict[str, Any], field: str, max_len: int) -> str | None:
    if field not in args or args[field] is None:
        return None
    value = args[field]
    if not isinstance(value, str):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是字符串")
    if len(value) > max_len:
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 长度不能超过 {max_len} 个字符")
    if any(ord(ch) < 32 for ch in value):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 不能包含控制字符")
    return value


def _int_in_range(value: Any, field: str, min_val: int, max_val: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须是整数（不支持浮点数或布尔值）")
    if value < min_val or value > max_val:
        raise BizError("INVALID_ARGUMENT", f"字段 {field} 必须在 {min_val} 到 {max_val} 之间")
    return value


def _validate_limit(args: dict[str, Any]) -> int | None:
    if "limit" not in args or args["limit"] is None:
        return None
    return _int_in_range(args["limit"], "limit", 1, MAX_LIMIT)


def _validate_offset(args: dict[str, Any]) -> int:
    if "offset" not in args or args["offset"] is None:
        return 0
    return _int_in_range(args["offset"], "offset", 0, MAX_QUANTITY)


def _product_selector(args: dict[str, Any]) -> tuple[str, str]:
    has_sku = "sku" in args and args["sku"] is not None
    has_name = "name" in args and args["name"] is not None
    if has_sku == has_name:
        raise BizError("INVALID_ARGUMENT", "sku 与 name 必须且只能提供一个")
    if has_sku:
        return "sku", _clean_text(args["sku"], "sku", MAX_SKU_LEN)
    return "name", _clean_text(args["name"], "name", MAX_NAME_LEN)


def _row_to_product(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())

    def optional(name: str, default: Any = None) -> Any:
        return row[name] if name in keys else default

    out = {
        "sku": row["sku"],
        "name": row["name"],
        "unit": row["unit"],
        "stock": row["stock"],
        "low_stock": row["low_stock"],
        "brand": optional("brand"),
        "brand_id": optional("brand_id"),
        "brand_source": optional("brand_source"),
        "catalog_revision": optional("catalog_revision", 1),
        "min_sale_price_cents": optional("min_sale_price_cents"),
        "sale_price2_cents": optional("sale_price2_cents"),
        "source_brand": optional("source_brand"),
        "source_function": optional("source_function"),
        "source_row": optional("source_row"),
        "category": optional("category"),
        "subcategory": optional("subcategory"),
        "spec": optional("spec"),
        "barcode": optional("barcode"),
        "purchase_price_cents": optional("purchase_price_cents"),
        "sale_price_cents": optional("sale_price_cents"),
        "classification_source": optional("classification_source"),
        "image_file": optional("image_file"),
        "image_updated_at": optional("image_updated_at"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    return out


def _lookup_product(conn: sqlite3.Connection, key: str, value: str) -> sqlite3.Row:
    if key == "sku":
        row = conn.execute("SELECT * FROM products WHERE sku = ?", (value,)).fetchone()
        if row is None:
            raise BizError("PRODUCT_NOT_FOUND", f"未找到商品（SKU：{value}）", {"sku": value})
        return row
    rows = conn.execute("SELECT * FROM products WHERE name = ? ORDER BY sku", (value,)).fetchall()
    if not rows:
        raise BizError("PRODUCT_NOT_FOUND", f"未找到名称为“{value}”的商品", {"name": value})
    if len(rows) > 1:
        skus = [r["sku"] for r in rows]
        raise BizError(
            "AMBIGUOUS_PRODUCT",
            f"名称“{value}”对应多个商品，请改用 sku 指定（候选：{', '.join(skus)}）",
            {"skus": skus, "candidates": [{"sku": r["sku"], "name": r["name"], "unit": r["unit"]} for r in rows]},
        )
    return rows[0]


def get_trade_module():
    """Return inventory.trade.integration if installed, else None.

    Only ModuleNotFoundError for the module/package itself means 'not installed';
    internal import failures propagate as RuntimeError so misconfiguration is visible.
    """
    try:
        return importlib.import_module("inventory.trade.integration")
    except ModuleNotFoundError as exc:
        if exc.name in ("inventory.trade", "inventory.trade.integration"):
            return None
        raise RuntimeError(f"trade 模块内部依赖导入失败：{exc}") from exc


def local_biz_date() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")

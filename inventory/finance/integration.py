"""收付款与往来账款模块接入点。"""

from __future__ import annotations

import sqlite3
from typing import Any

from inventory.warehouse.common import (
    MAX_LIMIT,
    MAX_NOTE_LEN,
    MAX_PRICE_CENTS,
    MAX_REQUEST_ID_LEN,
    BizError,
    _check_keys,
    _clean_text,
    _int_in_range,
    _opt_text,
    local_biz_date,
)

from . import service as fin
from .schema import install as _install_schema

VERSION = "1.0.0"

__all__ = ["VERSION", "install", "actions", "tool_specs"]


def install(conn: sqlite3.Connection) -> None:
    _install_schema(conn)


def tool_specs() -> list[Any]:
    return []


def _wrap(svc: Any, tool: str, fn):
    def handler(args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
        try:
            if "source" in args:
                raise BizError("INVALID_ARGUMENT", "source 只能由宿主传入，不能放在 args 内", {"field": "source"})
            if not isinstance(args, dict):
                raise BizError("INVALID_ARGUMENT", "参数必须是对象（字典）")
            return fn(svc, args, source, dry_run)
        except BizError as exc:
            return {"ok": False, "error": exc.to_dict()}
        except sqlite3.Error as exc:
            return {"ok": False, "error": {"code": "DATABASE_ERROR", "message": f"数据库操作失败：{exc}"}}

    return handler


def _validate_save_payment(args: dict[str, Any]) -> dict[str, Any]:
    allowed = {"kind", "partner_id", "amount_cents", "method", "paid_at", "note", "allocations", "document_id"}
    _check_keys(args, {"kind", "partner_id", "amount_cents", "request_id"}, allowed)
    kind = args["kind"]
    if kind not in fin.PAY_KINDS:
        raise BizError("INVALID_ARGUMENT", "kind 只能是 receipt（收款）或 payment（付款）")
    partner_id = _clean_text(args["partner_id"], "partner_id", 64)
    amount = _int_in_range(args["amount_cents"], "amount_cents", 1, MAX_PRICE_CENTS)
    method = args.get("method") or "cash"
    if method not in fin.PAY_METHODS:
        raise BizError("INVALID_ARGUMENT", f"method 只能是 {'/'.join(fin.PAY_METHODS)} 之一")
    paid_at = fin._validate_date(args.get("paid_at") or local_biz_date(), "paid_at", required=True)
    note = _opt_text(args, "note", MAX_NOTE_LEN)
    for field in ("allocations", "document_id"):
        if args.get(field) is not None and args.get("allocations") is not None and args.get("document_id") is not None:
            raise BizError("INVALID_ARGUMENT", "document_id 与 allocations 只能提供一个")
    document_id = _opt_text(args, "document_id", 100)
    allocations = None
    if args.get("allocations") is not None:
        raw = args["allocations"]
        if not isinstance(raw, list) or len(raw) > 200:
            raise BizError("INVALID_ARGUMENT", "allocations 必须是不超过 200 项的数组")
        allocations = []
        for item in raw:
            if not isinstance(item, dict):
                raise BizError("INVALID_ARGUMENT", "allocations 的每一项必须是对象")
            _check_keys(item, {"document_id", "amount_cents"})
            allocations.append({
                "document_id": _clean_text(item["document_id"], "document_id", 100),
                "amount_cents": _int_in_range(item["amount_cents"], "amount_cents", 1, MAX_PRICE_CENTS),
            })
        allocations.sort(key=lambda x: x["document_id"])
    return {
        "kind": kind, "partner_id": partner_id, "amount_cents": amount, "method": method,
        "paid_at": paid_at, "note": note, "allocations": allocations, "document_id": document_id,
    }


def _read_kind(args: dict[str, Any], *, required: bool = True) -> str | None:
    kind = args.get("kind")
    if kind is None:
        if required:
            raise BizError("INVALID_ARGUMENT", "缺少必填字段：kind")
        return None
    if kind not in fin.PAY_KINDS:
        raise BizError("INVALID_ARGUMENT", "kind 只能是 receipt（收款）或 payment（付款）")
    return kind


def actions(service: Any) -> dict[str, Any]:
    def _list_payments(svc, args, source, dry_run):
        _check_keys(args, set(), {"kind", "partner_id", "date_from", "date_to", "status", "query", "limit", "offset"})
        clean = {
            "kind": _read_kind(args, required=False),
            "partner_id": _opt_text(args, "partner_id", 64),
            "date_from": fin._validate_date(args.get("date_from"), "date_from"),
            "date_to": fin._validate_date(args.get("date_to"), "date_to"),
            "status": args.get("status") or "all",
            "query": _opt_text(args, "query", 200),
        }
        if clean["status"] not in ("all", "active", "void"):
            raise BizError("INVALID_ARGUMENT", "status 只能是 all/active/void")
        if args.get("limit") is not None:
            clean["limit"] = _int_in_range(args["limit"], "limit", 1, MAX_LIMIT)
        if args.get("offset") is not None:
            clean["offset"] = _int_in_range(args["offset"], "offset", 0, 10**9)
        with svc.store.read() as conn:
            return {"ok": True, "data": fin.list_payments_data(conn, clean)}

    def _get_payment(svc, args, source, dry_run):
        _check_keys(args, {"id"})
        with svc.store.read() as conn:
            return {"ok": True, "data": fin.get_payment_data(conn, {"id": _clean_text(args["id"], "id", 100)})}

    def _save_payment(svc, args, source, dry_run):
        params = _validate_save_payment(args)
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        clean = dict(params)
        clean["request_id"] = request_id
        return svc._write_op(
            "save_payment", request_id, params, source, dry_run,
            lambda conn: fin.save_payment_data(conn, clean, source),
        )

    def _void_payment(svc, args, source, dry_run):
        _check_keys(args, {"id", "request_id"}, {"reason"})
        payment_id = _clean_text(args["id"], "id", 100)
        reason = _opt_text(args, "reason", 200) or ""
        request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
        params = {"id": payment_id, "reason": reason}
        return svc._write_op(
            "void_payment", request_id, params, source, dry_run,
            lambda conn: fin.void_payment_data(conn, {"payment_id": payment_id, "reason": reason}),
        )

    def _get_partner_account(svc, args, source, dry_run):
        _check_keys(args, {"kind", "partner_id"}, {"date_from", "date_to"})
        clean = {
            "kind": _read_kind(args),
            "partner_id": _clean_text(args["partner_id"], "partner_id", 64),
            "date_from": fin._validate_date(args.get("date_from"), "date_from"),
            "date_to": fin._validate_date(args.get("date_to"), "date_to"),
        }
        with svc.store.read() as conn:
            return {"ok": True, "data": fin.get_partner_account_data(conn, clean)}

    def _list_partner_accounts(svc, args, source, dry_run):
        _check_keys(args, {"kind"}, {"date_from", "date_to", "include_zero"})
        if "include_zero" in args and not isinstance(args["include_zero"], bool):
            raise BizError("INVALID_ARGUMENT", "include_zero 必须是布尔值")
        clean = {
            "kind": _read_kind(args),
            "date_from": fin._validate_date(args.get("date_from"), "date_from"),
            "date_to": fin._validate_date(args.get("date_to"), "date_to"),
            "include_zero": bool(args.get("include_zero", False)),
        }
        with svc.store.read() as conn:
            return {"ok": True, "data": fin.list_partner_accounts_data(conn, clean)}

    return {
        "list_payments": _wrap(service, "list_payments", _list_payments),
        "get_payment": _wrap(service, "get_payment", _get_payment),
        "save_payment": _wrap(service, "save_payment", _save_payment),
        "void_payment": _wrap(service, "void_payment", _void_payment),
        "get_partner_account": _wrap(service, "get_partner_account", _get_partner_account),
        "list_partner_accounts": _wrap(service, "list_partner_accounts", _list_partner_accounts),
    }

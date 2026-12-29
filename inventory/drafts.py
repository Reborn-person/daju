"""Document drafts: save without touching stock, review/post in one stock transaction, void safely.

Drafts live in ``doc_drafts`` only — never in ``wh_documents`` — so sales totals,
returnable quantities, movements and printing payloads only ever see posted documents.
"""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from typing import Any

from inventory.warehouse.common import (
    MAX_NAME_LEN,
    MAX_NOTE_LEN,
    MAX_PARTNER_LEN,
    MAX_REQUEST_ID_LEN,
    BizError,
    _check_keys,
    _clean_text,
    _opt_text,
)
from inventory.warehouse import posting as wh_posting

DRAFT_KINDS = ("purchase", "sale", "transfer", "stocktake", "sale_return", "purchase_return")

PREFIX = {
    "purchase": "CG", "sale": "XS", "transfer": "DB",
    "stocktake": "PD", "sale_return": "XT", "purchase_return": "CT",
}

LINE_ALLOWED = {
    kind: set(fields) | {"sku", "name", "unit"}
    for kind, fields in wh_posting.LINE_FIELDS.items()
}

SAVE_KEYS = {
    "id", "doc_no", "kind", "partner_id", "partner", "warehouse_id", "location_id",
    "ref_document_id", "note", "reason", "maker", "lines", "expected_revision",
    "sku", "name", "unit", "quantity", "unit_price_cents", "price_mode", "quote_ref",
}


def _sanitize_lines(kind: str, raw_lines: Any) -> list[dict[str, Any]]:
    if raw_lines is None:
        return []
    if not isinstance(raw_lines, list):
        raise BizError("INVALID_ARGUMENT", "lines 必须是数组")
    if len(raw_lines) > 500:
        raise BizError("INVALID_ARGUMENT", "草稿明细不能超过 500 行")
    allowed = LINE_ALLOWED[kind]
    clean_lines: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_lines):
        if not isinstance(raw, dict):
            raise BizError("INVALID_ARGUMENT", f"第 {idx + 1} 行不是对象")
        row: dict[str, Any] = {}
        for k, v in raw.items():
            if k not in allowed or v is None:
                continue
            if isinstance(v, bool):
                raise BizError("INVALID_ARGUMENT", f"第 {idx + 1} 行字段 {k} 不能是布尔值")
            if isinstance(v, int):
                row[k] = v
            elif isinstance(v, str):
                row[k] = v.strip()[:200]
            else:
                raise BizError("INVALID_ARGUMENT", f"第 {idx + 1} 行字段 {k} 类型非法")
        clean_lines.append(row)
    return clean_lines


def _clean_optional_text(args: dict[str, Any], key: str, max_len: int) -> str | None:
    if args.get(key) is None or args.get(key) == "":
        return None
    return _clean_text(args[key], key, max_len)


def _estimate_total(kind: str, lines: list[dict[str, Any]]) -> int:
    if kind not in ("purchase", "sale"):
        return 0
    total = 0
    for ln in lines:
        q, p = ln.get("quantity"), ln.get("unit_price_cents")
        if isinstance(q, int) and isinstance(p, int) and q > 0 and p > 0 and total < 10**15:
            total += q * p
    return total


def _row_to_draft(row: sqlite3.Row, include_payload: bool = True) -> dict[str, Any]:
    d = {
        "id": row["id"], "doc_no": row["doc_no"], "kind": row["kind"], "status": row["status"],
        "partner_id": row["partner_id"], "partner": row["partner"], "warehouse_id": row["warehouse_id"],
        "ref_document_id": row["ref_document_id"], "note": row["note"], "maker": row["maker"],
        "reviewer": row["reviewer"] if "reviewer" in row.keys() else None,
        "total_cents": row["total_cents"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        "posted_document_id": row["posted_document_id"], "posted_at": row["posted_at"],
        "void_reason": row["void_reason"], "revision": row["revision"],
    }
    if include_payload:
        import json
        payload = json.loads(row["payload_json"])
        d["lines"] = payload.get("lines", [])
        if payload.get("location_id") is not None:
            d["location_id"] = payload.get("location_id")
        if payload.get("reason") is not None:
            d["reason"] = payload.get("reason")
    return d


def _load_row(conn: sqlite3.Connection, draft_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM doc_drafts WHERE id = ?", (draft_id,)).fetchone()
    if row is None:
        raise BizError("DRAFT_NOT_FOUND", f"未找到草稿单据：{draft_id}", {"id": draft_id})
    return row


def _assert_doc_no_free(conn: sqlite3.Connection, doc_no: str, self_id: str | None) -> None:
    other = conn.execute(
        "SELECT id, status FROM doc_drafts WHERE doc_no = ? AND status != 'void' AND id != ?",
        (doc_no, self_id or ""),
    ).fetchone()
    if other is not None:
        raise BizError("DOC_NO_CONFLICT", f"单据编号已被另一张草稿使用：{doc_no}", {"doc_no": doc_no})
    if conn.execute("SELECT 1 FROM wh_documents WHERE id = ?", (doc_no,)).fetchone() is not None:
        raise BizError("DOC_NO_CONFLICT", f"单据编号已被已过账单据使用：{doc_no}", {"doc_no": doc_no})


def _next_doc_no(conn: sqlite3.Connection, kind: str) -> str:
    from datetime import datetime
    day = datetime.now().strftime("%Y%m%d")
    prefix = f"{PREFIX[kind]}{day}-"
    seq = 1
    for tbl, col in (("doc_drafts", "doc_no"), ("wh_documents", "id")):
        row = conn.execute(
            f"SELECT MAX(CAST(SUBSTR({col}, ?) AS INTEGER)) FROM {tbl} WHERE {col} LIKE ?",
            (len(prefix) + 1, prefix + "%"),
        ).fetchone()
        if row and row[0] is not None:
            seq = max(seq, int(row[0]) + 1)
    while seq < 100000:
        candidate = f"{prefix}{seq:03d}"
        try:
            _assert_doc_no_free(conn, candidate, None)
            return candidate
        except BizError:
            seq += 1
    return f"{prefix}{uuid.uuid4().hex[:4].upper()}"

def save_doc_draft(service: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
    _check_keys(args, {"request_id", "kind"}, SAVE_KEYS)
    request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
    kind = args["kind"]
    if kind not in DRAFT_KINDS:
        raise BizError("INVALID_ARGUMENT", f"单据类型 kind 非法：{kind}")
    draft_id = _clean_optional_text(args, "id", 100)
    doc_no_in = _clean_optional_text(args, "doc_no", 80)
    note = _clean_optional_text(args, "note", MAX_NOTE_LEN)
    maker = _clean_optional_text(args, "maker", MAX_NAME_LEN)
    partner_id = _clean_optional_text(args, "partner_id", 64)
    partner = _clean_optional_text(args, "partner", MAX_PARTNER_LEN)
    warehouse_id = _clean_optional_text(args, "warehouse_id", 64)
    location_id = _clean_optional_text(args, "location_id", 64)
    ref_document_id = _clean_optional_text(args, "ref_document_id", 100)
    reason = _clean_optional_text(args, "reason", MAX_NOTE_LEN)
    expected_revision = args.get("expected_revision")
    if expected_revision is not None and (not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 1):
        raise BizError("INVALID_ARGUMENT", "expected_revision 必须是正整数")

    if kind in ("transfer", "stocktake") and (partner_id or partner):
        raise BizError("INVALID_ARGUMENT", "调拨与盘点草稿不支持往来方字段")

    raw_lines = args.get("lines")
    if raw_lines is None and args.get("sku") or args.get("name"):
        raw_lines = [{k: args[k] for k in ("sku", "name", "unit", "quantity", "unit_price_cents", "price_mode", "quote_ref", "warehouse_id", "location_id", "ref_line_no") if k in args}]
    lines = _sanitize_lines(kind, raw_lines)

    import json
    payload = {
        "kind": kind, "lines": lines, "partner_id": partner_id, "partner": partner,
        "warehouse_id": warehouse_id, "location_id": location_id,
        "ref_document_id": ref_document_id, "note": note, "reason": reason,
    }
    params = {
        "id": draft_id, "doc_no": doc_no_in, "kind": kind, "payload": payload,
        "maker": maker, "expected_revision": expected_revision,
    }

    def run(conn: sqlite3.Connection) -> dict[str, Any]:
        from inventory.store import utc_now_iso
        now = utc_now_iso()
        if draft_id:
            row = _load_row(conn, draft_id)
            if row["status"] != "draft":
                label = {"posted": "已过账", "void": "已作废", "posting": "正在过账"}.get(row["status"], row["status"])
                raise BizError("DRAFT_NOT_EDITABLE", f"该单据{label}，不能再修改草稿内容", {"status": row["status"]})
            if expected_revision is not None and expected_revision != row["revision"]:
                raise BizError("DRAFT_REVISION_CONFLICT", "这张草稿已被其他人修改，请重新打开后再编辑", {
                    "expected_revision": expected_revision, "current_revision": row["revision"],
                })
            dno = doc_no_in or row["doc_no"]
            _assert_doc_no_free(conn, dno, draft_id)
            total_cents = _estimate_total(kind, lines)
            conn.execute(
                "UPDATE doc_drafts SET doc_no=?, partner_id=?, partner=?, warehouse_id=?, ref_document_id=?, note=?, "
                "maker=?, total_cents=?, payload_json=?, updated_at=?, request_id=?, revision=revision+1 WHERE id=?",
                (dno, partner_id, partner, warehouse_id, ref_document_id, note, maker if maker is not None else row["maker"],
                 total_cents, json.dumps(payload, ensure_ascii=False, sort_keys=True), now, request_id, draft_id),
            )
            try:
                from inventory.printing.share import ensure_tokens_in_conn
                ensure_tokens_in_conn(conn, [dno])
            except Exception:
                pass
            return _row_to_draft(_load_row(conn, draft_id))

        new_id = f"DR-{uuid.uuid4().hex[:12].upper()}"
        dno = doc_no_in or _next_doc_no(conn, kind)
        _assert_doc_no_free(conn, dno, new_id)
        total_cents = _estimate_total(kind, lines)
        conn.execute(
            "INSERT INTO doc_drafts (id, doc_no, kind, status, partner_id, partner, warehouse_id, ref_document_id, note, "
            "maker, total_cents, payload_json, created_at, updated_at, request_id, revision) "
            "VALUES (?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (new_id, dno, kind, partner_id, partner, warehouse_id, ref_document_id, note, maker,
             total_cents, json.dumps(payload, ensure_ascii=False, sort_keys=True), now, now, request_id),
        )
        try:
            from inventory.printing.share import ensure_tokens_in_conn
            ensure_tokens_in_conn(conn, [dno])
        except Exception:
            pass
        return _row_to_draft(_load_row(conn, new_id))

    return service._write_op("save_doc_draft", request_id, params, source, dry_run, run)


def get_doc_draft(service: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
    _check_keys(args, {"id"})
    draft_id = _clean_text(args["id"], "id", 100)
    with service.store.read() as conn:
        return {"ok": True, "data": _row_to_draft(_load_row(conn, draft_id))}


def list_doc_drafts(service: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
    _check_keys(args, set(), {"status", "kind", "limit", "include_void"})
    clauses, bind = [], []
    status = args.get("status")
    if status and status != "all":
        if status not in ("draft", "posted", "void"):
            raise BizError("INVALID_ARGUMENT", "status 只能是 draft/posted/void/all")
        if status == "draft":
            clauses.append("status IN ('draft', 'posting')")
        else:
            clauses.append("status = ?")
            bind.append(status)
    elif not args.get("include_void") and status != "all":
        clauses.append("status != 'void'")
    if args.get("kind"):
        k = args["kind"]
        if k not in DRAFT_KINDS:
            raise BizError("INVALID_ARGUMENT", f"非法单据类型：{k}")
        clauses.append("kind = ?")
        bind.append(k)
    limit = args.get("limit", 200)
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 1000):
        raise BizError("INVALID_ARGUMENT", "limit 必须是 1~1000 的整数")
    sql = "SELECT * FROM doc_drafts"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    bind.append(limit)
    with service.store.read() as conn:
        items = [_row_to_draft(r) for r in conn.execute(sql, bind).fetchall()]
        counts = {r["status"]: r["c"] for r in conn.execute("SELECT status, COUNT(*) AS c FROM doc_drafts GROUP BY status").fetchall()}
        return {"ok": True, "data": {"items": items, "counts": counts}}


def _post_request_id(draft_id: str, request_id: str) -> str:
    raw = f"{draft_id}:{request_id}"
    return "DP-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def post_doc_draft(service: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
    _check_keys(args, {"id", "request_id"}, {"expected_revision", "reviewer"})
    draft_id = _clean_text(args["id"], "id", 100)
    request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
    expected_revision = args.get("expected_revision")
    if expected_revision is not None and (not isinstance(expected_revision, int) or isinstance(expected_revision, bool)):
        raise BizError("INVALID_ARGUMENT", "expected_revision 必须是整数")
    reviewer = _clean_optional_text(args, "reviewer", MAX_NAME_LEN)

    import json
    with service.store.read() as conn:
        draft = _row_to_draft(_load_row(conn, draft_id))
        existing_formal = conn.execute("SELECT id FROM wh_documents WHERE id = ?", (draft["doc_no"],)).fetchone()

    # Already posted (or retry after crash between stock commit and draft update): never post twice.
    if draft["status"] == "posted":
        with service.store.read() as conn:
            doc = wh_posting._load_document(conn, draft["posted_document_id"]) if draft["posted_document_id"] else None
        return {"ok": True, "data": doc or {"id": draft["posted_document_id"]}, "already_posted": True}
    if draft["status"] == "void":
        raise BizError("DRAFT_VOIDED", "该草稿已作废，不能审核过账")
    if draft["status"] == "posting":
        raise BizError("DRAFT_POSTING_IN_PROGRESS", "该单据正在过账中，请稍候刷新查看结果")

    if existing_formal is not None:
        # Recover if stock was committed with doc_no == draft.doc_no previously.
        with service.store.write() as conn:
            conn.execute(
                "UPDATE doc_drafts SET status='posted', posted_document_id=?, posted_at=updated_at WHERE id=? AND status IN ('draft','posting')",
                (draft["doc_no"], draft_id),
            )
            doc = wh_posting._load_document(conn, draft["doc_no"])
        return {"ok": True, "data": doc, "already_posted": True, "recovered": True}

    if expected_revision is not None and draft["revision"] != expected_revision:
        raise BizError("DRAFT_REVISION_CONFLICT", "草稿内容已变更，请刷新核对后再审核过账")

    payload = {
        "kind": draft["kind"], "lines": draft["lines"], "partner_id": draft["partner_id"], "partner": draft["partner"],
        "warehouse_id": draft["warehouse_id"], "location_id": draft.get("location_id"),
        "ref_document_id": draft["ref_document_id"], "note": draft["note"], "reason": draft.get("reason"),
    }

    clean_payload = {k: v for k, v in payload.items() if k != "kind" and v is not None}

    if dry_run:
        norm = dict(clean_payload)
        norm["request_id"] = _post_request_id(draft_id, request_id)
        params, _rid, note, norm_lines, _legacy = wh_posting._normalize_order_input(draft["kind"], norm)
        return wh_posting._execute_posting(
            service, draft["kind"], params, _rid, note, norm_lines, source, True,
            preferred_doc_id=draft["doc_no"],
        )

    # Atomic claim so two concurrent approve clicks can never both pass stock.
    with service.store.write() as conn:
        claimed = conn.execute(
            "UPDATE doc_drafts SET status='posting', updated_at=? WHERE id=? AND status='draft'",
            (wh_posting._now_iso(), draft_id),
        ).rowcount
    if not claimed:
        raise BizError("DRAFT_POSTING_IN_PROGRESS", "该单据刚被其他窗口过账或修改，请刷新查看最新状态")

    post_args = dict(clean_payload)
    post_req_id = _post_request_id(draft_id, request_id)
    post_args["request_id"] = post_req_id
    try:
        params, _rid, note, norm_lines, _legacy = wh_posting._normalize_order_input(draft["kind"], post_args)
        res = wh_posting._execute_posting(
            service, draft["kind"], params, _rid, note, norm_lines, source, False,
            preferred_doc_id=draft["doc_no"],
        )
    except Exception:
        with service.store.write() as conn:
            conn.execute("UPDATE doc_drafts SET status='draft' WHERE id=? AND status='posting'", (draft_id,))
        raise

    if not res.get("ok"):
        with service.store.write() as conn:
            conn.execute("UPDATE doc_drafts SET status='draft' WHERE id=? AND status='posting'", (draft_id,))
        return res

    doc = res["data"]
    from inventory.store import utc_now_iso
    now = utc_now_iso()
    with service.store.write() as conn:
        conn.execute(
            "UPDATE doc_drafts SET status='posted', posted_document_id=?, posted_at=?, reviewer=? WHERE id=? AND status='posting'",
            (doc["id"], now, reviewer, draft_id),
        )
    # Attach draft linkage metadata to the returned document for convenience.
    out_doc = dict(doc)
    out_doc["draft_id"] = draft_id
    if reviewer:
        out_doc["reviewer"] = reviewer
    return {"ok": True, "data": out_doc, "replayed": res.get("replayed", False)}


def void_doc_draft(service: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
    _check_keys(args, {"id", "request_id"}, {"reason", "expected_revision"})
    draft_id = _clean_text(args["id"], "id", 100)
    request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
    reason = _clean_optional_text(args, "reason", MAX_NOTE_LEN)

    params = {"id": draft_id, "reason": reason}

    def run(conn: sqlite3.Connection) -> dict[str, Any]:
        from inventory.store import utc_now_iso
        row = _load_row(conn, draft_id)
        if row["status"] == "void":
            return _row_to_draft(row)
        if row["status"] == "posted":
            raise BizError("DRAFT_ALREADY_POSTED", "已过账单据不能作废；如需冲销请使用原单退货。", {"posted_document_id": row["posted_document_id"]})
        if row["status"] == "posting":
            raise BizError("DRAFT_POSTING_IN_PROGRESS", "单据正在过账中，暂不能作废")
        if args.get("expected_revision") is not None and args["expected_revision"] != row["revision"]:
            raise BizError("DRAFT_REVISION_CONFLICT", "草稿版本已变化，请刷新后再作废")
        conn.execute(
            "UPDATE doc_drafts SET status='void', void_reason=?, updated_at=?, revision=revision+1 WHERE id=?",
            (reason, utc_now_iso(), draft_id),
        )
        return _row_to_draft(_load_row(conn, draft_id))

    return service._write_op("void_doc_draft", request_id, params, source, dry_run, run)


def get_app_settings(service: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
    import json
    _check_keys(args, set(), {"keys"})
    keys = args.get("keys")
    with service.store.read() as conn:
        rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    out: dict[str, Any] = {}
    for r in rows:
        if keys and isinstance(keys, list) and r["key"] not in keys:
            continue
        try:
            out[r["key"]] = json.loads(r["value"])
        except Exception:
            out[r["key"]] = r["value"]
    return {"ok": True, "data": {"settings": out}}


ALLOWED_PREF_KEYS = {"preferred_paper", "default_doc_kind", "operator_name", "shop_title", "shop_tel", "shop_foot_note", "shop_return_note", "shop_simple_title", "shop_simple_tel", "preferred_slip_template", "qr_base_url", "shop_normal_title", "shop_normal_tel"}


def save_app_settings(service: Any, args: dict[str, Any], source: str, dry_run: bool) -> dict[str, Any]:
    import json
    from inventory.store import utc_now_iso
    _check_keys(args, {"request_id", "settings"})
    request_id = _clean_text(args["request_id"], "request_id", MAX_REQUEST_ID_LEN)
    settings = args["settings"]
    if not isinstance(settings, dict) or not settings:
        raise BizError("INVALID_ARGUMENT", "settings 必须是非空对象")
    clean_settings: dict[str, Any] = {}
    for k, v in settings.items():
        if k not in ALLOWED_PREF_KEYS:
            raise BizError("INVALID_ARGUMENT", f"不支持的偏好设置项：{k}")
        if not isinstance(v, str) or len(v) > 200:
            raise BizError("INVALID_ARGUMENT", f"偏好设置 {k} 必须是长度不超过 200 的字符串")
        clean_settings[k] = v.strip()

    def run(conn: sqlite3.Connection) -> dict[str, Any]:
        now = utc_now_iso()
        for k, v in clean_settings.items():
            conn.execute(
                "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (k, json.dumps(v, ensure_ascii=False), now),
            )
        return {"settings": clean_settings}

    return service._write_op("save_app_settings", request_id, {"settings": clean_settings}, source, dry_run, run)


def register_draft_actions(handlers: dict[str, Any], service: Any) -> None:
    handlers["save_doc_draft"] = lambda args, source, dry_run: save_doc_draft(service, args, source, dry_run)
    handlers["get_doc_draft"] = lambda args, source, dry_run: get_doc_draft(service, args, source, dry_run)
    handlers["list_doc_drafts"] = lambda args, source, dry_run: list_doc_drafts(service, args, source, dry_run)
    handlers["post_doc_draft"] = lambda args, source, dry_run: post_doc_draft(service, args, source, dry_run)
    handlers["void_doc_draft"] = lambda args, source, dry_run: void_doc_draft(service, args, source, dry_run)
    handlers["get_app_settings"] = lambda args, source, dry_run: get_app_settings(service, args, source, dry_run)
    handlers["save_app_settings"] = lambda args, source, dry_run: save_app_settings(service, args, source, dry_run)

"""扫码查看单据：凭不可猜测随机 token 打开的单据只读网页（免登录，但不暴露其他单据或账本数据）。"""

from __future__ import annotations

import html
import json
import re
import secrets
import socket
import sqlite3
from typing import Any

from inventory.warehouse.common import BizError
from .payload import rmb_upper

TOKEN_RE = re.compile(r"^[0-9a-f]{16,32}$")
SHARE_TTL_SECONDS = 60 * 60 * 24 * 30  # 30 天有效

SHARE_DDL = """
CREATE TABLE IF NOT EXISTS doc_share_tokens (
    token TEXT PRIMARY KEY,
    ref_id TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_doc_share_tokens_ref ON doc_share_tokens(ref_id);
"""


def ensure_share_table(conn: sqlite3.Connection) -> None:
    for stmt in SHARE_DDL.strip().split(";\n"):
        s = stmt.strip()
        if s:
            conn.execute(s)


def lan_ipv4() -> str:
    """Best-effort local LAN IPv4 address so a phone on the same Wi-Fi can reach this server."""
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("192.168.255.255", 9))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        if s is not None:
            s.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass
    return ""


def ensure_tokens_in_conn(conn: sqlite3.Connection, ref_ids: list[str]) -> None:
    """Called inside the document/draft write transaction: every bill gets its own permanent page code at creation."""
    clean = []
    seen = set()
    for r in ref_ids:
        s = str(r or "").strip()[:100]
        if s and s not in seen:
            seen.add(s)
            clean.append(s)
    if not clean:
        return
    ensure_share_table(conn)
    for ref_id in clean:
        row = conn.execute("SELECT token FROM doc_share_tokens WHERE ref_id = ?", (ref_id,)).fetchone()
        if not row:
            conn.execute("INSERT INTO doc_share_tokens (token, ref_id) VALUES (?, ?)", (secrets.token_hex(8), ref_id))


def get_or_create_tokens(service: Any, ref_ids: list[str], origin: str = "") -> dict[str, str]:
    ids: list[str] = []
    seen: set[str] = set()
    for r in ref_ids:
        s = str(r or "").strip()[:100]
        if s and s not in seen:
            seen.add(s)
            ids.append(s)
    if not ids:
        return {}

    base = ""
    try:
        with service.store.read() as conn:
            tbs = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "app_settings" in tbs:
                row = conn.execute("SELECT value FROM app_settings WHERE key = 'qr_base_url'").fetchone()
                if row and row[0]:
                    try:
                        v = json.loads(row[0])
                    except Exception:
                        v = row[0]
                    if isinstance(v, str) and (v.strip().startswith("http://") or v.strip().startswith("https://")):
                        base = v.strip().rstrip("/")
    except sqlite3.Error:
        pass

    if not base:
        clean_origin = (origin or "").strip().rstrip("/")
        if clean_origin.startswith("http://") or clean_origin.startswith("https://"):
            from urllib.parse import urlparse
            u = urlparse(clean_origin)
            hostname = (u.hostname or "").lower()
            if hostname not in ("127.0.0.1", "localhost", ""):
                base = clean_origin

    if not base:
        port = 8765
        host = ""
        clean_origin = (origin or "").strip().rstrip("/")
        if clean_origin.startswith("http://") or clean_origin.startswith("https://"):
            from urllib.parse import urlparse
            u = urlparse(clean_origin)
            if u.port:
                port = u.port
        host = lan_ipv4() or "127.0.0.1"
        base = f"http://{host}:{port}"

    out: dict[str, str] = {}
    with service.store.write(immediate=True) as conn:
        ensure_share_table(conn)
        for ref_id in ids:
            # Ensure ref exists (formal document or draft) — never mint tokens for non-existent docs
            formal = conn.execute("SELECT id FROM wh_documents WHERE id = ?", (ref_id,)).fetchone()
            draft = None
            if not formal:
                draft = conn.execute(
                    "SELECT doc_no FROM doc_drafts WHERE (id = ? OR doc_no = ?) AND status != 'void' LIMIT 1",
                    (ref_id, ref_id),
                ).fetchone()
            canonical_ref = formal[0] if formal else (draft["doc_no"] if draft else "")
            if not canonical_ref:
                continue
            row = conn.execute("SELECT token FROM doc_share_tokens WHERE ref_id = ? LIMIT 1", (canonical_ref,)).fetchone()
            token = row["token"] if row else ""
            if not token:
                token = secrets.token_hex(8)  # 16 hex chars = 64 bits entropy, keeps QR version small
                conn.execute(
                    "INSERT INTO doc_share_tokens (token, ref_id) VALUES (?, ?)",
                    (token, canonical_ref),
                )
            out[ref_id] = f"{base}/d/{token}"
    return out


def lookup_shared(service: Any, token: str) -> dict[str, Any] | None:
    token = str(token or "").strip().lower()
    if not TOKEN_RE.match(token):
        return None
    with service.store.read() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "doc_share_tokens" not in tables:
            return None
        row = conn.execute("SELECT token, ref_id FROM doc_share_tokens WHERE token = ?", (token,)).fetchone()
        if not row:
            return None
        ref_id = row["ref_id"]
        drow = conn.execute("SELECT id FROM wh_documents WHERE id = ?", (ref_id,)).fetchone()
        if drow:
            from inventory.warehouse.posting import _load_document
            from .payload import normalize_document
            raw = _load_document(conn, drow[0])
            return {"is_draft": False, "doc": normalize_document(raw), "maker": "", "status_text": "已过账正式单据"}
        drow = conn.execute("SELECT * FROM doc_drafts WHERE (doc_no = ? OR id = ?) AND status != 'void' LIMIT 1", (ref_id, ref_id)).fetchone()
        if drow:
            payload = json.loads(drow["payload_json"] or "{}")
            lines = []
            for i, ln in enumerate(payload.get("lines") or [], start=1):
                qty = ln.get("quantity") or 0
                up = ln.get("unit_price_cents") or 0
                lines.append({
                    "line_no": i, "name": ln.get("name") or ln.get("sku") or "",
                    "unit": ln.get("unit") or "", "quantity": qty,
                    "unit_price_cents": up, "total_cents": ln.get("total_cents") or (qty * up),
                })
            doc = {
                "id": drow["doc_no"], "kind": drow["kind"], "created_at": drow["updated_at"] or drow["created_at"],
                "partner": drow["partner"] or "", "partner_snapshot": {}, "warehouse_name": drow["warehouse_id"] or "",
                "note": drow["note"] or "", "total_cents": drow["total_cents"],
                "total_upper": rmb_upper(int(drow["total_cents"])) if drow["total_cents"] is not None else "",
                "lines": lines,
            }
            return {"is_draft": True, "doc": doc, "maker": drow["maker"] or "", "status_text": "草稿预览（未过账，非正式结算凭证）"}
    return None


def _fmt_yuan(cents: Any) -> str:
    if not isinstance(cents, (int, float)):
        return "—"
    return f"{int(cents) / 100:.2f}"


def render_public_doc_html(info: dict[str, Any]) -> str:
    doc = info["doc"]
    is_draft = info["is_draft"]
    kind_names = {
        "sale": "销售单", "purchase": "采购入库单", "sale_return": "销售退货单",
        "purchase_return": "采购退货单", "transfer": "调拨单", "stocktake": "盘点单",
    }
    title = kind_names.get(doc.get("kind"), "单据详情")
    partner_label = "供应商" if doc.get("kind") in ("purchase", "purchase_return") else "客户"
    ps = doc.get("partner_snapshot") or {}
    phone = ps.get("phone") or ""
    created = (doc.get("created_at") or "")[:16]
    total = doc.get("total_cents")
    upper = rmb_upper(int(total)) if isinstance(total, (int, float)) else ""

    rows_html = []
    for ln in doc.get("lines") or []:
        q = ln.get("quantity") or 0
        rows_html.append(
            "<tr>"
            f"<td class='c'>{ln.get('line_no', '')}</td>"
            f"<td class='name'>{html.escape(str(ln.get('name') or ln.get('sku') or ''))}<div class='sub'>{html.escape(str(ln.get('spec') or ''))}</div></td>"
            f"<td class='c'>{html.escape(str(ln.get('unit') or ''))}</td>"
            f"<td class='c num'>{q}</td>"
            f"<td class='r num'>{_fmt_yuan(ln.get('unit_price_cents'))}</td>"
            f"<td class='r num'>{_fmt_yuan(ln.get('total_cents'))}</td>"
            "</tr>"
        )
    badge_cls = "draft" if is_draft else "posted"
    maker_html = f"<div class='kv'><span>制单人</span><strong>{html.escape(str(info.get('maker') or '—'))}</strong></div>" if info.get("maker") else ""

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{html.escape(title)} · {html.escape(str(doc.get('id') or ''))}</title>
<style>
  * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
  body {{ margin: 0; background: #f3f2ef; color: #23211e; font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; font-size: 14px; line-height: 1.5; padding: 12px; }}
  .card {{ max-width: 640px; margin: 0 auto; background: #fff; border-radius: 12px; border: 1px solid #e6e2da; overflow: hidden; box-shadow: 0 2px 10px rgba(0,0,0,.05); }}
  .head {{ padding: 18px 16px 14px; border-bottom: 1px solid #efece6; }}
  h1 {{ margin: 0 0 8px; font-size: 21px; text-align: center; letter-spacing: 1px; }}
  .badge {{ display: block; width: fit-content; margin: 0 auto 12px; padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }}
  .badge.posted {{ background: #ecfdf5; color: #047857; border: 1px solid #a7f3d0; }}
  .badge.draft {{ background: #fff7ed; color: #c2410c; border: 1px solid #fed7aa; }}
  .kv {{ display: flex; justify-content: space-between; gap: 12px; padding: 3px 0; font-size: 13px; }}
  .kv span {{ color: #7a756c; flex: none; }}
  .kv strong {{ font-weight: 500; text-align: right; word-break: break-all; }}
  .table-wrap {{ overflow-x: auto; padding: 10px 12px 0; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border-bottom: 1px solid #efece6; padding: 9px 6px; vertical-align: middle; }}
  th {{ background: #faf9f7; color: #6b665e; font-weight: 600; font-size: 12px; }}
  .c {{ text-align: center; }} .r {{ text-align: right; }}
  .name {{ min-width: 110px; }} .sub {{ color: #8c867c; font-size: 11px; }}
  .num {{ font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .total {{ margin: 12px; padding: 12px; background: #faf9f7; border-radius: 8px; }}
  .total-top {{ display: flex; justify-content: space-between; align-items: baseline; }}
  .total-top strong {{ font-size: 22px; color: #c2410c; }}
  .upper {{ font-size: 12px; color: #6b665e; margin-top: 4px; }}
  .foot {{ padding: 0 16px 16px; color: #8c867c; font-size: 12px; text-align: center; }}
</style></head>
<body><div class="card">
  <div class="head">
    <h1>{html.escape(title)}</h1>
    <div class="badge {badge_cls}">{html.escape(info['status_text'])}</div>
    <div class="kv"><span>单据编号</span><strong>{html.escape(str(doc.get('id') or ''))}</strong></div>
    <div class="kv"><span>{html.escape(partner_label)}</span><strong>{html.escape(str(doc.get('partner') or '散客'))}</strong></div>
    {f'<div class="kv"><span>联系电话</span><strong>{html.escape(str(phone))}</strong></div>' if phone else ''}
    <div class="kv"><span>开单日期</span><strong>{html.escape(created)}</strong></div>
    <div class="kv"><span>仓库</span><strong>{html.escape(str(doc.get('warehouse_name') or '—'))}</strong></div>
    {maker_html}
    {f'<div class="kv"><span>备注</span><strong>{html.escape(str(doc.get("note")))}</strong></div>' if doc.get('note') else ''}
  </div>
  <div class="table-wrap"><table>
    <thead><tr><th class="c">序号</th><th>商品名称</th><th class="c">单位</th><th class="c">数量</th><th class="r">单价</th><th class="r">金额</th></tr></thead>
    <tbody>{''.join(rows_html)}</tbody>
  </table></div>
  <div class="total">
    <div class="total-top"><span>合计金额</span><strong>¥{_fmt_yuan(total)}</strong></div>
    <div class="upper">人民币大写：{html.escape(upper)}</div>
  </div>
  <div class="foot">大橘进销存 · 扫码单据查看（只读页面）</div>
</div></body></html>"""

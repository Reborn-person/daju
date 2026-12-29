"""操作日志页、通知提醒、账户权限编辑与受限菜单的浏览器 E2E（临时账本）。

运行：py -3 -X utf8 tests/e2e_admin_notify_run.py
"""
import asyncio
import base64
import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import websockets  # noqa: E402

from inventory import accounts  # noqa: E402
from inventory.service import InventoryService  # noqa: E402
from server import create_server  # noqa: E402
from tests.test_print_browser import CDPClient, EDGE_CANDIDATES  # noqa: E402
try:
    from http_auth import browser_login, setup_admin
except ImportError:
    from tests.http_auth import browser_login, setup_admin

OUT = ROOT / "review" / "admin-notify-e2e"
OUT.mkdir(parents=True, exist_ok=True)


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png", "fromSurface": True}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


def launch_edge(width, height):
    edge = next(p for p in EDGE_CANDIDATES if p.exists())
    user_dir = tempfile.mkdtemp(prefix="edge-adm-e2e-")
    proc = subprocess.Popen([
        str(edge), "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
        "--remote-debugging-port=0", f"--user-data-dir={user_dir}",
        f"--window-size={width},{height}", "about:blank",
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    ws_url = None
    deadline = time.time() + 20
    while time.time() < deadline:
        line = proc.stderr.readline().decode("utf-8", errors="ignore")
        if "DevTools listening on ws://" in line:
            ws_url = line.split("DevTools listening on ")[1].strip()
            break
    if not ws_url:
        proc.terminate()
        raise RuntimeError("Edge did not expose a DevTools endpoint")
    ws_host = ws_url.split("ws://")[1].split("/")[0]
    tabs = json.loads(urllib.request.urlopen(f"http://{ws_host}/json/list").read().decode())
    page_ws = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")
    return proc, page_ws


def http_json(url, body=None, headers=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    h = dict(headers or {})
    if body is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), resp.headers
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8")), exc.headers


def login_cookie(base, username, password):
    status, body, headers = http_json(base + "/api/auth/login", {"username": username, "password": password})
    assert status == 200, body
    return headers.get("Set-Cookie", "").split(";", 1)[0]


def seed(db):
    svc = InventoryService(db)
    def run(name, args):
        res = svc.execute(name, args, source="web")
        assert res.get("ok"), (name, res)
        return res["data"]
    run("create_product", {"sku": "LOW-001", "name": "临期橙汁", "unit": "瓶", "low_stock": 5, "purchase_price_cents": 10, "sale_price_cents": 30, "request_id": "s-p"})
    cust = run("save_partner", {"kind": "customer", "name": "青禾便利店", "request_id": "s-c"})
    supp = run("save_partner", {"kind": "supplier", "name": "橙园批发", "request_id": "s-s"})
    run("purchase", {"sku": "LOW-001", "unit": "瓶", "quantity": 20, "unit_price_cents": 10, "partner_id": supp["id"], "request_id": "s-pu"})
    run("sale", {"sku": "LOW-001", "unit": "瓶", "quantity": 18, "unit_price_cents": 30, "partner_id": cust["id"], "request_id": "s-sa"})
    run("save_partner", {"id": cust["id"], "kind": "customer", "name": "青禾便利店", "expected_revision": 1,
                         "credit_limit_cents": 100, "payment_term_days": 30, "request_id": "s-cr"})
    run("save_doc_draft", {"kind": "sale", "partner_id": cust["id"],
                           "lines": [{"sku": "LOW-001", "unit": "瓶", "quantity": 1, "unit_price_cents": 30}],
                           "maker": "张三", "request_id": "s-draft"})
    return svc


async def main():
    tmp = tempfile.TemporaryDirectory()
    db = str(Path(tmp.name) / "e2e.sqlite3")
    svc = seed(db)
    httpd = create_server(db, host="127.0.0.1", port=0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/"
    cookie = setup_admin(base)
    # 受限普通成员（关闭收付款与报表，限定仓库为空）
    accounts.create_user(svc, "lisi", "李四", "Passw0rd!", "member",
                         {"modules": {"finance": False, "reports": False}, "warehouse_ids": ["WH-NONE"], "desktop_access": False})
    # 已开通电脑端的经理
    accounts.create_user(svc, "jingli", "王经理", "Passw0rd!", "manager", {"desktop_access": True})
    proc, page_ws = launch_edge(1440, 900)
    try:
        async with websockets.connect(page_ws, max_size=50 * 1024 * 1024) as ws:
            cdp = CDPClient(ws)
            await cdp.start()
            await cdp.call("Page.enable")
            await cdp.call("Runtime.enable")
            await browser_login(cdp, base, cookie)
            await cdp.call("Page.navigate", {"url": base + "#/oplog"})
            await cdp.wait_for("!!window.dajuHost && !!document.querySelector('#view-oplog.ol-page')", timeout=25)
            await cdp.wait_for("document.querySelectorAll('#view-oplog .ol-table tbody tr.ol-row').length > 0", timeout=15)
            rows = await cdp.eval("document.querySelectorAll('#view-oplog .ol-table tbody tr.ol-row').length")
            print("oplog rows:", rows)
            assert rows >= 5, rows
            await cdp.eval("document.querySelector('#view-oplog .ol-table tbody tr.ol-row').click(); true")
            await cdp.wait_for("!!document.querySelector('#view-oplog .ol-detail-pre')", timeout=10)
            await shot(cdp, "01-oplog.png")

            # 通知提醒
            await cdp.wait_for("!!document.getElementById('notifyBtn')", timeout=10)
            await cdp.wait_for("!document.querySelector('#notifyBtn .ntf-badge').hidden", timeout=10)
            badge = await cdp.eval("document.querySelector('#notifyBtn .ntf-badge').textContent")
            print("notify badge:", badge)
            await cdp.eval("document.getElementById('notifyBtn').click(); true")
            await cdp.wait_for("!!document.querySelector('#notifyPanel:not([hidden]) .ntf-brief')", timeout=10)
            await cdp.wait_for("document.querySelector('#notifyPanel').textContent.includes('待审核单据')", timeout=10)
            text = await cdp.eval("document.querySelector('#notifyPanel').textContent")
            assert '补货建议' in text and '应收提醒' in text and '今日简报' in text, text
            await shot(cdp, "02-notify-panel.png")
            await cdp.eval("document.getElementById('notifyBtn').click(); true")

            # 账户管理：新建账号弹窗里出现模块与仓库权限
            await cdp.eval("location.hash = '#/admin'; true")
            await cdp.wait_for("!!document.querySelector('#view-admin .admin-table tbody tr')", timeout=20)
            await cdp.eval("Array.from(document.querySelectorAll('#view-admin .page-actions button')).find(b => b.textContent.includes('新建账号')).click(); true")
            await cdp.wait_for("!!document.querySelector('#adminUserModal #adminUserForm .field input[type=checkbox]')", timeout=10)
            checks = await cdp.eval("document.querySelectorAll('#adminUserModal #adminUserForm input[type=checkbox]').length")
            labels = await cdp.eval("Array.from(document.querySelectorAll('#adminUserModal #adminUserForm label')).map(l => l.textContent).join('|')")
            print("admin modal checkboxes:", checks)
            assert checks >= 8 and '收付款与往来账款' in labels and '可访问仓库' in labels, (checks, labels)
            await shot(cdp, "03-admin-permissions.png")
            await cdp.eval("document.querySelector('#adminUserModal .modal-foot .btn-secondary').click(); true")

            # 切换受限成员：菜单隐藏收付款/报表/操作日志
            lisi_cookie = login_cookie(base, "lisi", "Passw0rd!")
            await browser_login(cdp, base, lisi_cookie)
            await cdp.call("Page.navigate", {"url": base + "?user=lisi#/overview"})
            await cdp.wait_for("!!document.querySelector('#view-overview .metric-card:not(.skeleton-box)')", timeout=25)
            hidden = await cdp.eval("({fin: document.querySelector('#subnavGroups [data-nav-key=\"finance\"]').hidden, rep: document.querySelector('#subnavGroups [data-nav-key=\"reports\"]').hidden, oplog: document.querySelector('#subnavGroups [data-nav-key=\"oplog\"]').hidden, docs: document.querySelector('#subnavGroups [data-nav-key=\"documents\"]').hidden})")
            print("lisi nav hidden:", hidden)
            assert hidden == {"fin": True, "rep": True, "oplog": True, "docs": False}, hidden
            # 直接打开被关闭的模块地址，应回退到经营概览
            await cdp.eval("location.hash = '#/finance'; true")
            await asyncio.sleep(0.5)
            vis = await cdp.eval("Array.from(document.querySelectorAll('#mainContent > .view')).filter(v => !v.hidden).map(v => v.id)")
            print("lisi after #/finance:", vis)
            assert vis == ["view-overview"], vis
            await shot(cdp, "04-restricted-member.png")

            # 已开通电脑端的经理可以进入桌面端
            mgr_cookie = login_cookie(base, "jingli", "Passw0rd!")
            await browser_login(cdp, base, mgr_cookie)
            await cdp.call("Page.navigate", {"url": base + "?user=jingli#/overview"})
            await cdp.wait_for("!!document.querySelector('#view-overview .metric-card:not(.skeleton-box)')", timeout=25)
            gate_hidden = await cdp.eval("document.getElementById('authGate').hidden")
            name = await cdp.eval("document.getElementById('userChipName').textContent")
            print("manager desktop:", gate_hidden, name)
            assert gate_hidden is True and name == '王经理'
            await shot(cdp, "05-manager-desktop.png")

            console_errors = [e for e in cdp.console_errors if 'favicon' not in str(e)]
            if console_errors:
                print("CONSOLE ERRORS:", console_errors)
            assert not console_errors, console_errors
            print("E2E admin/notify: OK")
    finally:
        proc.terminate()
        httpd.shutdown()
        httpd.server_close()
        tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

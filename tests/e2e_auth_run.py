"""登录 / 首次创建管理员 / 账户管理 端到端（无头 Edge + 临时账本）。

走真实界面：首次打开创建管理员 → 管理员进「管理 › 账户管理」新建成员、停用/启用 → 退出登录 →
错误密码提示 → 成员登录（看不到管理、经办人自动取成员姓名、强制访问 #/admin 回落到经营概览）→
修改密码 → 旧密码失效 / 新密码可登录 → 管理员回来改姓名、删除成员 → 390px 无横向溢出。

只用临时账本，不触碰 data/*.sqlite3。运行：py -3 -X utf8 tests/e2e_auth_run.py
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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import websockets  # noqa: F401
from server import create_server  # noqa: E402
from tests.test_print_browser import CDPClient, EDGE_CANDIDATES  # noqa: E402

OUT = ROOT / "tests" / "auth-evidence"
OUT.mkdir(parents=True, exist_ok=True)

ADMIN = {"username": "admin", "display_name": "管理员", "password": "Admin#12345"}
MEMBER = {"username": "lisi", "display_name": "李四", "password": "Lisi#12345", "new_password": "Lisi#67890"}

HELPERS_JS = """(() => {
    window.__setVal = (id, v) => { const n = document.getElementById(id); if (!n) throw new Error('缺少输入框 #' + id); n.value = v; n.dispatchEvent(new Event('input', { bubbles: true })); return true; };
    window.__clickText = (sel, text) => { const b = Array.from(document.querySelectorAll(sel)).find(x => x.textContent.trim() === text); if (!b) throw new Error('未找到按钮: ' + text); b.click(); return true; };
    window.__rowTexts = () => Array.from(document.querySelectorAll('.admin-table tbody tr')).map(tr => tr.innerText.replace(/\\s+/g, ' ').trim());
    window.__rowButtons = (needle) => { const tr = Array.from(document.querySelectorAll('.admin-table tbody tr')).find(r => r.innerText.includes(needle)); return tr ? Array.from(tr.querySelectorAll('button')).map(b => b.textContent.trim()) : null; };
    return true;
})()"""


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png"}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


def launch_edge(width, height):
    edge = next(p for p in EDGE_CANDIDATES if p.exists())
    user_dir = tempfile.mkdtemp(prefix="edge-auth-e2e-")
    proc = subprocess.Popen([
        str(edge), "--headless=new", "--disable-gpu", "--no-sandbox",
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
    assert ws_url, "Edge 未暴露 DevTools 端口"
    ws_host = ws_url.split("ws://")[1].split("/")[0]
    tabs = json.loads(urllib.request.urlopen(f"http://{ws_host}/json/list").read().decode("utf-8"))
    page_ws = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")
    return proc, page_ws


async def main():
    tmp = tempfile.TemporaryDirectory()
    httpd = create_server(str(Path(tmp.name) / "auth-e2e.sqlite3"), host="127.0.0.1", port=0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/"
    proc, page_ws = launch_edge(1440, 960)

    try:
        async with websockets.connect(page_ws, max_size=50 * 1024 * 1024) as ws:
            cdp = CDPClient(ws)
            await cdp.start()
            await cdp.call("Page.enable")
            await cdp.call("Runtime.enable")
            await cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": "window.confirm = () => true;"})
            await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 960, "deviceScaleFactor": 1, "mobile": False})

            # ---------- 1. 首次打开：只能看到「创建管理员账号」 ----------
            await cdp.call("Page.navigate", {"url": base})
            await cdp.wait_for("document.readyState === 'complete' && !!document.getElementById('authUsername') && !document.getElementById('authGate').hidden")
            await cdp.eval(HELPERS_JS)
            first = await cdp.eval("""({
                heading: document.querySelector('#authGate h2').textContent,
                shellHidden: document.getElementById('appShell').hidden,
                hasDisplay: !!document.getElementById('authDisplay'),
                hasPw2: !!document.getElementById('authPassword2'),
                submitText: document.querySelector('#authGate .auth-form button[type="submit"]').textContent,
                appStarted: !!(window.dajuHost && window.dajuHost.getState().loaded),
                defaultUser: document.getElementById('authUsername').value,
            })""")
            assert first["heading"] == "创建管理员账号", first
            assert first["shellHidden"] is True and first["hasDisplay"] and first["hasPw2"], first
            assert first["submitText"] == "创建管理员并进入" and first["appStarted"] is False, first
            assert first["defaultUser"] == "admin", first
            status = await cdp.eval("(async () => { const r = await fetch('/api/state'); return r.status; })()")
            assert status == 401, f"未登录访问 /api/state 应返回 401，实际 {status}"
            await shot(cdp, "01-setup-1440.png")
            print("1. 首次打开只显示创建管理员页，未登录 /api/state → 401")

            # ---------- 2. 表单校验：两次密码不一致 ----------
            await cdp.eval(f"__setVal('authUsername', {json.dumps(ADMIN['username'])}); __setVal('authDisplay', {json.dumps(ADMIN['display_name'])}); __setVal('authPassword', {json.dumps(ADMIN['password'])}); __setVal('authPassword2', 'Admin#54321'); true")
            await cdp.eval("document.querySelector('#authGate .auth-form button[type=\"submit\"]').click(); true")
            await cdp.wait_for("(() => { const e = document.querySelector('#authGate .form-error'); return !!e && !e.hidden; })()")
            err = await cdp.eval("document.querySelector('#authGate .form-error').textContent")
            assert err == "两次输入的密码不一致。", err
            print("2. 两次密码不一致 → 表单提示：", err)

            # ---------- 3. 提交创建 → 自动进入应用，顶部出现「管理」 ----------
            await cdp.eval("__setVal('authPassword2', 'Admin#12345'); true")
            await cdp.eval("document.querySelector('#authGate .auth-form button[type=\"submit\"]').click(); true")
            await cdp.wait_for("!!(window.dajuHost && window.dajuHost.getState().loaded && window.dajuHost.getState().user)")
            await asyncio.sleep(0.4)
            await cdp.eval(HELPERS_JS)
            me = await cdp.eval("window.dajuHost.getState().user")
            assert me["username"] == "admin" and me["role"] == "admin" and me["role_label"] == "管理员" and me["display_name"] == "管理员", me
            chrome = await cdp.eval("""({
                gateHidden: document.getElementById('authGate').hidden,
                shellHidden: document.getElementById('appShell').hidden,
                chip: document.getElementById('userChipName').textContent,
                adminCat: !!document.querySelector('#catNav [data-cat="admin"]'),
                adminCatHidden: (document.querySelector('#catNav [data-cat="admin"]') || {}).hidden,
                navAdminHidden: (document.querySelector('[data-nav="admin"]') || {}).hidden,
                view: window.dajuHost.getState().view,
            })""")
            assert chrome["gateHidden"] is True and chrome["shellHidden"] is False, chrome
            assert chrome["chip"] == "管理员", chrome
            assert chrome["adminCat"] is True and chrome["adminCatHidden"] is False, chrome
            assert chrome["navAdminHidden"] is False and chrome["view"] == "overview", chrome
            # 已初始化后不能再调用 setup
            again = await cdp.eval("(async () => { const r = await fetch('/api/auth/setup', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: 'hacker', display_name: 'X', password: '123456' }) }); return r.status; })()")
            assert again == 409, f"重复 setup 应返回 409，实际 {again}"
            await shot(cdp, "02-admin-app-1440.png")
            print("3. 创建管理员后直接进入应用，顶栏「管理」可见；重复 setup → 409")

            # ---------- 4. 管理 › 账户管理：列表只有自己，操作只有 编辑 / 重置密码 ----------
            await cdp.eval("document.querySelector('[data-nav=\"admin\"]').click(); true")
            await cdp.wait_for("window.dajuHost.getState().view === 'admin' && document.querySelectorAll('.admin-table tbody tr').length === 1")
            await asyncio.sleep(0.2)
            rows = await cdp.eval("__rowTexts()")
            assert "admin" in rows[0] and "当前登录" in rows[0] and "启用" in rows[0], rows
            btns = await cdp.eval("__rowButtons('admin')")
            assert btns == ["编辑", "重置密码"], btns
            summary = await cdp.eval("document.querySelector('.admin-summary').innerText.replace(/\\s+/g, ' ').trim()")
            assert summary == "共 1 个账号 启用 1 个 管理员 1 个", summary
            print("4. 账户管理列表：", rows[0])

            # ---------- 5. 新建普通成员账号 李四 ----------
            await cdp.eval("__clickText('.admin-root .page-actions button', '新建账号'); true")
            await cdp.wait_for("!!document.getElementById('adminUserModal')")
            modal_title = await cdp.eval("document.querySelector('#adminUserModalTitle').textContent")
            assert modal_title == "新建账号", modal_title
            await shot(cdp, "03-admin-new-user-1440.png")
            await cdp.eval(f"__setVal('auUsername', {json.dumps(MEMBER['username'])}); __setVal('auDisplay', {json.dumps(MEMBER['display_name'])}); __setVal('auPw', {json.dumps(MEMBER['password'])}); __setVal('auPw2', {json.dumps(MEMBER['password'])}); true")
            role_val = await cdp.eval("document.getElementById('auRole').value")
            assert role_val == "member", role_val
            await cdp.eval("document.querySelector('#adminUserModal .modal-foot .btn-primary').click(); true")
            await cdp.wait_for("!document.getElementById('adminUserModal') && document.querySelectorAll('.admin-table tbody tr').length === 2")
            await asyncio.sleep(0.2)
            rows = await cdp.eval("__rowTexts()")
            lisi_row = next(r for r in rows if "lisi" in r)
            assert "李四" in lisi_row and "普通成员" in lisi_row and "启用" in lisi_row and "当前登录" not in lisi_row, lisi_row
            btns = await cdp.eval("__rowButtons('lisi')")
            assert btns == ["编辑", "重置密码", "停用", "删除"], btns
            summary = await cdp.eval("document.querySelector('.admin-summary').innerText.replace(/\\s+/g, ' ').trim()")
            assert summary == "共 2 个账号 启用 2 个 管理员 1 个", summary
            print("5. 新建成员成功：", lisi_row)

            # ---------- 6. 停用 → 已停用 → 启用 ----------
            await cdp.eval("(() => { const tr = Array.from(document.querySelectorAll('.admin-table tbody tr')).find(r => r.innerText.includes('lisi')); Array.from(tr.querySelectorAll('button')).find(b => b.textContent.trim() === '停用').click(); return true; })()")
            await cdp.wait_for("(__rowTexts().find(r => r.includes('lisi')) || '').includes('已停用')")
            status_cell = "(() => { const tr = Array.from(document.querySelectorAll('.admin-table tbody tr')).find(r => r.innerText.includes('lisi')); return tr.children[3].innerText.trim(); })()"
            assert await cdp.eval(status_cell) == "已停用", await cdp.eval("__rowTexts()")
            assert (await cdp.eval("__rowButtons('lisi')"))[2] == "启用"
            await cdp.eval("(() => { const tr = Array.from(document.querySelectorAll('.admin-table tbody tr')).find(r => r.innerText.includes('lisi')); Array.from(tr.querySelectorAll('button')).find(b => b.textContent.trim() === '启用').click(); return true; })()")
            await cdp.wait_for(status_cell + " === '启用'")
            assert (await cdp.eval("__rowButtons('lisi')"))[2] == "停用"
            await shot(cdp, "04-admin-users-1440.png")
            print("6. 停用 / 启用切换正常")

            # ---------- 7. 退出登录 → 回到登录页 ----------
            await cdp.eval("document.querySelector('[data-action=\"toggle-user-menu\"]').click(); true")
            await cdp.wait_for("!document.getElementById('userMenuList').hidden")
            menu_role = await cdp.eval("document.getElementById('userMenuRole').textContent")
            assert menu_role == "管理员 · 管理员（admin）", menu_role
            await cdp.eval("document.querySelector('#userMenuList [data-action=\"logout\"]').click(); true")
            await cdp.wait_for("document.readyState === 'complete' && !!document.getElementById('authUsername') && !document.getElementById('authGate').hidden && document.getElementById('appShell').hidden")
            await cdp.eval(HELPERS_JS)
            login_head = await cdp.eval("document.querySelector('#authGate h2').textContent")
            assert login_head == "登录", login_head
            assert await cdp.eval("!document.getElementById('authDisplay')") is True
            await shot(cdp, "05-login-1440.png")
            print("7. 退出登录后回到登录页")

            # ---------- 8. 错误密码提示 ----------
            await cdp.eval(f"__setVal('authUsername', {json.dumps(MEMBER['username'])}); __setVal('authPassword', 'wrong-pass'); true")
            await cdp.eval("document.querySelector('#authGate .auth-form button[type=\"submit\"]').click(); true")
            await cdp.wait_for("(() => { const e = document.querySelector('#authGate .form-error'); return !!e && !e.hidden; })()")
            bad = await cdp.eval("({ err: document.querySelector('#authGate .form-error').textContent, pw: document.getElementById('authPassword').value, stillGate: !document.getElementById('authGate').hidden })")
            assert bad["err"] == "用户名或密码不正确。", bad
            assert bad["pw"] == "" and bad["stillGate"] is True, bad
            print("8. 错误密码提示：", bad["err"])

            # ---------- 9. 成员登录：看不到「管理」，强制 #/admin 回落到经营概览 ----------
            await cdp.eval(f"__setVal('authPassword', {json.dumps(MEMBER['password'])}); true")
            await cdp.eval("document.querySelector('#authGate .auth-form button[type=\"submit\"]').click(); true")
            await cdp.wait_for("!!(window.dajuHost && window.dajuHost.getState().loaded && window.dajuHost.getState().user && window.dajuHost.getState().user.username === 'lisi')")
            await asyncio.sleep(0.4)
            await cdp.eval(HELPERS_JS)
            member = await cdp.eval("({ chip: document.getElementById('userChipName').textContent, adminCatHidden: document.querySelector('#catNav [data-cat=\"admin\"]').hidden, navAdminHidden: document.querySelector('[data-nav=\"admin\"]').hidden, adminCatExists: !!document.querySelector('#catNav [data-cat=\"admin\"]'), user: window.dajuHost.getState().user })")
            assert member["chip"] == "李四", member
            assert member["user"]["role"] == "member" and member["user"]["role_label"] == "普通成员", member
            assert member["adminCatExists"] is True and member["adminCatHidden"] is True and member["navAdminHidden"] is True, member
            await cdp.eval("location.hash = '#/admin'; true")
            await asyncio.sleep(0.6)
            after_hash = await cdp.eval("({ view: window.dajuHost.getState().view, hash: location.hash })")
            assert after_hash["view"] == "overview", after_hash
            await shot(cdp, "06-member-app-1440.png")
            print("9. 成员登录：管理入口隐藏；强制 #/admin →", after_hash["view"])

            # ---------- 10. 开单页单号/经办人不手填：经办人自动取当前登录账号姓名 ----------
            await cdp.eval("document.querySelector('[data-nav=\"doc-workspace\"]').click(); true")
            await cdp.wait_for("window.dajuHost.getState().view === 'doc-workspace' && !!document.querySelector('#view-doc-workspace .dw-order-card')")
            await asyncio.sleep(0.3)
            await cdp.eval("""(async () => {
                await window.dajuHost.action('create_product', { sku: 'AUTH-E2E-1', name: '经办人测试商品', unit: '瓶', low_stock: 0, request_id: crypto.randomUUID() });
                await window.dajuHost.refresh();
                const root = document.getElementById('view-doc-workspace');
                const inp = root.querySelector('tbody tr:not(.is-compact) input[role="combobox"]') || root.querySelector('tbody input[role="combobox"]');
                inp.focus(); inp.value = 'AUTH-E2E-1';
                inp.dispatchEvent(new Event('input', { bubbles: true }));
                inp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
                await new Promise(r => setTimeout(r, 700));
                const price = root.querySelector('tbody tr:not(.is-compact) input[aria-label="单价"]') || root.querySelector('tbody input[aria-label="单价"]');
                if (price) { price.value = '2'; price.dispatchEvent(new Event('input', { bubbles: true })); }
                return true;
            })()""")
            meta = await cdp.eval("""({
                hasOldHint: !!document.querySelector('#view-doc-workspace .dw-meta-auto'),
                docNoInputs: document.querySelectorAll('#view-doc-workspace input[id*="docNo"], #view-doc-workspace input[name="doc_no"]').length,
                operatorInputs: document.querySelectorAll('#view-doc-workspace input[id*="maker"], #view-doc-workspace input[id*="operator"], #view-doc-workspace input[name="maker"]').length,
            })""")
            assert meta["docNoInputs"] == 0 and meta["operatorInputs"] == 0 and not meta["hasOldHint"], meta
            await cdp.eval("""Array.from(document.querySelectorAll('#view-doc-workspace .dw-foot-left button')).find(b => b.textContent.includes('保存待审核')).click(); true""")
            await cdp.wait_for("!!document.querySelector('#view-doc-workspace .dw-banner')")
            drafts = await cdp.eval("""(async () => {
                const r = await window.dajuHost.action('list_doc_drafts', { status: 'all', limit: 10 });
                return (r.data.items || []).map(d => ({ id: d.id, maker: d.maker, status: d.status }));
            })()""")
            assert any(d["maker"] == "李四" for d in drafts), drafts
            await shot(cdp, "07-member-doc-1440.png")
            print("10. 开单页草稿经办人自动取成员姓名：", [d["maker"] for d in drafts])

            # ---------- 11. 修改密码 → 退出 → 旧密码失效 / 新密码可登录 ----------
            await cdp.eval("document.querySelector('[data-action=\"toggle-user-menu\"]').click(); true")
            await cdp.wait_for("!document.getElementById('userMenuList').hidden")
            await cdp.eval("document.querySelector('#userMenuList [data-action=\"open-change-password\"]').click(); true")
            await cdp.wait_for("!!document.getElementById('changePwModal')")
            await shot(cdp, "08-change-password-1440.png")
            await cdp.eval(f"__setVal('cpwCur', {json.dumps(MEMBER['password'])}); __setVal('cpwNew', {json.dumps(MEMBER['new_password'])}); __setVal('cpwNew2', {json.dumps(MEMBER['new_password'])}); true")
            await cdp.eval("document.querySelector('#changePwModal .modal-foot .btn-primary').click(); true")
            await cdp.wait_for("!document.getElementById('changePwModal')")
            await asyncio.sleep(0.3)
            await cdp.eval("document.querySelector('[data-action=\"toggle-user-menu\"]').click(); true")
            await cdp.wait_for("!document.getElementById('userMenuList').hidden")
            await cdp.eval("document.querySelector('#userMenuList [data-action=\"logout\"]').click(); true")
            await cdp.wait_for("document.readyState === 'complete' && !!document.getElementById('authUsername') && !document.getElementById('authGate').hidden")
            await cdp.eval(HELPERS_JS)
            await cdp.eval(f"__setVal('authUsername', {json.dumps(MEMBER['username'])}); __setVal('authPassword', {json.dumps(MEMBER['password'])}); true")
            await cdp.eval("document.querySelector('#authGate .auth-form button[type=\"submit\"]').click(); true")
            await cdp.wait_for("(() => { const e = document.querySelector('#authGate .form-error'); return !!e && !e.hidden; })()")
            old_err = await cdp.eval("document.querySelector('#authGate .form-error').textContent")
            assert old_err == "用户名或密码不正确。", old_err
            await cdp.eval(f"__setVal('authPassword', {json.dumps(MEMBER['new_password'])}); true")
            await cdp.eval("document.querySelector('#authGate .auth-form button[type=\"submit\"]').click(); true")
            await cdp.wait_for("!!(window.dajuHost && window.dajuHost.getState().loaded && window.dajuHost.getState().user && window.dajuHost.getState().user.username === 'lisi')")
            print("11. 修改密码后旧密码失效、新密码登录成功")

            # ---------- 12. 管理员登录：改成员姓名、删除成员 ----------
            await asyncio.sleep(0.3)
            await cdp.eval("document.querySelector('[data-action=\"toggle-user-menu\"]').click(); true")
            await cdp.wait_for("!document.getElementById('userMenuList').hidden")
            await cdp.eval("document.querySelector('#userMenuList [data-action=\"logout\"]').click(); true")
            await cdp.wait_for("document.readyState === 'complete' && !!document.getElementById('authUsername') && !document.getElementById('authGate').hidden")
            await cdp.eval(HELPERS_JS)
            await cdp.eval(f"__setVal('authUsername', {json.dumps(ADMIN['username'])}); __setVal('authPassword', {json.dumps(ADMIN['password'])}); true")
            await cdp.eval("document.querySelector('#authGate .auth-form button[type=\"submit\"]').click(); true")
            await cdp.wait_for("!!(window.dajuHost && window.dajuHost.getState().loaded && window.dajuHost.getState().user && window.dajuHost.getState().user.username === 'admin')")
            await asyncio.sleep(0.3)
            await cdp.eval(HELPERS_JS)
            await cdp.eval("document.querySelector('[data-nav=\"admin\"]').click(); true")
            await cdp.wait_for("window.dajuHost.getState().view === 'admin' && document.querySelectorAll('.admin-table tbody tr').length === 2")
            await cdp.eval("(() => { const tr = Array.from(document.querySelectorAll('.admin-table tbody tr')).find(r => r.innerText.includes('lisi')); Array.from(tr.querySelectorAll('button')).find(b => b.textContent.trim() === '编辑').click(); return true; })()")
            await cdp.wait_for("!!document.getElementById('adminUserModal')")
            edit_title = await cdp.eval("({ title: document.querySelector('#adminUserModalTitle').textContent, unameReadonly: document.getElementById('auUsername').readOnly, hasPw: !!document.getElementById('auPw') })")
            assert edit_title["title"] == "编辑账号" and edit_title["unameReadonly"] is True and edit_title["hasPw"] is False, edit_title
            await cdp.eval("__setVal('auDisplay', '李四四'); true")
            await cdp.eval("document.querySelector('#adminUserModal .modal-foot .btn-primary').click(); true")
            await cdp.wait_for("!document.getElementById('adminUserModal') && (__rowTexts().find(r => r.includes('lisi')) || '').includes('李四四')")
            edited_row = await cdp.eval("__rowTexts().find(r => r.includes('lisi'))")
            assert "李四四" in edited_row and "普通成员" in edited_row, edited_row
            await shot(cdp, "09-admin-after-edit-1440.png")
            # 删除成员
            await cdp.eval("(() => { const tr = Array.from(document.querySelectorAll('.admin-table tbody tr')).find(r => r.innerText.includes('lisi')); Array.from(tr.querySelectorAll('button')).find(b => b.textContent.trim() === '删除').click(); return true; })()")
            await cdp.wait_for("document.querySelectorAll('.admin-table tbody tr').length === 1 && !__rowTexts().some(r => r.includes('lisi'))")
            summary = await cdp.eval("document.querySelector('.admin-summary').innerText.replace(/\\s+/g, ' ').trim()")
            assert summary == "共 1 个账号 启用 1 个 管理员 1 个", summary
            print("12. 管理员改成员姓名并删除成员成功")

            # ---------- 13. 390px 移动端：账户管理不横向溢出 ----------
            await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
            await cdp.call("Page.navigate", {"url": base})
            await cdp.wait_for("document.readyState === 'complete' && window.dajuHost && window.dajuHost.getState().loaded && window.dajuHost.getState().user && document.getElementById('authGate').hidden")
            await cdp.eval("location.hash = '#/admin'; true")
            await cdp.wait_for("window.dajuHost.getState().view === 'admin' && !!document.querySelector('.admin-table tbody tr')")
            await asyncio.sleep(0.4)
            mobile = await cdp.eval("({ sw: document.documentElement.scrollWidth, iw: window.innerWidth, rows: document.querySelectorAll('.admin-table tbody tr').length })")
            assert mobile["sw"] <= mobile["iw"] and mobile["rows"] == 1, mobile
            await shot(cdp, "10-admin-mobile-390.png")
            print("13. 390px 账户管理无横向溢出：", mobile)

            assert not cdp.exceptions, f"JS 异常：{cdp.exceptions}"
            await cdp.close()
        print("ALL AUTH E2E CHECKS PASSED")
    finally:
        proc.terminate()
        httpd.shutdown()
        tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

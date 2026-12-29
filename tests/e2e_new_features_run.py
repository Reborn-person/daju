"""Headless Edge CDP E2E for new doc-workspace, print defaults and AI settings.

Runs against a temporary COPY of demo.sqlite3 — never touches real ledgers.
"""
import asyncio
import base64
import json
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

import websockets  # noqa: F401

import sys
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from server import create_server  # noqa: E402
from tests.test_print_browser import CDPClient, EDGE_CANDIDATES  # noqa: E402
try:
    from http_auth import browser_login, request_with_cookie, setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import browser_login, request_with_cookie, setup_admin

OUT = ROOT / "tests" / "e2e-new-features"
OUT.mkdir(parents=True, exist_ok=True)


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png"}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


async def main():
    tmp = tempfile.TemporaryDirectory()
    db_copy = Path(tmp.name) / "demo-copy.sqlite3"
    shutil.copy2(ROOT / "data" / "demo.sqlite3", db_copy)
    httpd = create_server(str(db_copy), port=0)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    cookie = setup_admin(f"http://127.0.0.1:{port}/")

    edge = next(p for p in EDGE_CANDIDATES if p.exists())
    user_dir = tempfile.mkdtemp(prefix="edge-e2e-")
    proc = subprocess.Popen([
        str(edge), "--headless=new", "--disable-gpu", "--no-sandbox",
        "--remote-debugging-port=0", f"--user-data-dir={user_dir}",
        "--window-size=1440,960", "about:blank",
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    # Find DevTools listening line
    ws_browser_url = None
    import time
    deadline = time.time() + 20
    lines = []
    while time.time() < deadline:
        line = proc.stderr.readline().decode("utf-8", errors="ignore")
        if not line:
            time.sleep(0.1)
            continue
        lines.append(line)
        if "DevTools listening on ws://" in line:
            ws_browser_url = line.split("DevTools listening on ")[1].strip()
            break
    assert ws_browser_url, f"No DevTools URL: {''.join(lines)}"
    ws_host = ws_browser_url.split("ws://")[1].split("/")[0]
    import urllib.request
    tabs = json.loads(urllib.request.urlopen(f"http://{ws_host}/json/list").read().decode("utf-8"))
    page_ws = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")

    async with websockets.connect(page_ws, max_size=50 * 1024 * 1024) as ws:
        cdp = CDPClient(ws)
        await cdp.start()
        await cdp.call("Page.enable")
        await cdp.call("Runtime.enable")
        await cdp.call("Page.bringToFront")
        await cdp.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 960, "deviceScaleFactor": 1, "mobile": False})
        await browser_login(cdp, f"http://127.0.0.1:{port}/", cookie)
        await cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/"})
        await cdp.wait_for("!!(window.dajuHost && window.dajuHost.getState().loaded && document.querySelector('[data-nav=\"doc-workspace\"]'))")
        await asyncio.sleep(0.8)

        # 1. Click top "新建单据" -> should open full-screen doc workspace, NOT modal
        await cdp.eval("document.querySelector('[data-action=\"open-doc-modal\"][data-kind=\"sale\"]').click(); true")
        await cdp.wait_for("!!document.querySelector('#view-doc-workspace .dw-table')")
        await asyncio.sleep(1.0)
        state = await cdp.eval("""({
            view: window.dajuHost.getState().view,
            modalHidden: document.getElementById('docModal').hidden,
            title: document.querySelector('#view-doc-workspace h1.page-title')?.textContent,
            kindBtns: Array.from(document.querySelectorAll('#view-doc-workspace .dw-kind-btn')).map(b => b.textContent.trim())
        })""")
        print("1. Workspace opened:", json.dumps(state, ensure_ascii=False))
        assert state["view"] == "doc-workspace" and state["modalHidden"], state

        # Pick ORANGE-001 via the input dropdown & set qty 2 and price 70
        picked = await cdp.eval("""(async () => {
            const root = document.getElementById('view-doc-workspace');
            const inp = root.querySelector('tbody input[aria-label="第1行商品"]') || root.querySelector('tbody input[placeholder*="搜索商品"]');
            inp.click();
            await new Promise(r => setTimeout(r, 300));
            // 候选下拉挂在 body 上（固定定位，避免被表格滚动容器裁切），不在视图容器内
            const item = document.querySelector('.dw-prod-item');
            if (item) item.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true}));
            await new Promise(r => setTimeout(r, 800));
            const qty = root.querySelector('input[aria-label="数量"]');
            qty.value = '2'; qty.dispatchEvent(new Event('input', {bubbles: true}));
            const price = root.querySelector('input[aria-label="单价"]');
            price.value = '70'; price.dispatchEvent(new Event('input', {bubbles: true}));
            return { inputVal: root.querySelector('tbody input').value };
        })()""")
        print("Picked product:", picked)
        assert "ORANGE-001" in picked["inputVal"], picked
        await asyncio.sleep(0.3)
        await shot(cdp, "01-fullscreen-order-entry.png")

        stock_before = await cdp.eval("window.dajuHost.getState().products.find(p => p.sku === 'ORANGE-001').stock")
        # Click 暂存草稿
        await cdp.eval("""Array.from(document.querySelectorAll('#view-doc-workspace .dw-foot-left button')).find(b => b.textContent.includes('暂存草稿')).click(); true""")
        await cdp.wait_for("!!document.querySelector('#view-doc-workspace .dw-banner')")
        stock_after_draft = await cdp.eval("window.dajuHost.getState().products.find(p => p.sku === 'ORANGE-001').stock")
        assert stock_before == stock_after_draft, (stock_before, stock_after_draft)
        await shot(cdp, "02-draft-saved-no-stock-change.png")

        # Click 审核过账 (not print yet)
        await cdp.eval("""Array.from(document.querySelectorAll('#view-doc-workspace .dw-foot-right button')).find(b => b.textContent.trim() === '审核过账').click(); true""")
        await cdp.wait_for("document.querySelector('#view-doc-workspace .dw-status-posted') !== null", timeout=25)
        stock_after_post = await cdp.eval("window.dajuHost.getState().products.find(p => p.sku === 'ORANGE-001').stock")
        assert stock_after_post == stock_before - 2, (stock_before, stock_after_post)
        await shot(cdp, "03-posted-in-workspace.png")
        print(f"2. Stock: {stock_before} -> draft {stock_after_draft} -> posted {stock_after_post}")

        # Click 打印预览 from workspace -> inline print modal opens without navigation, auto-match by default paper
        await cdp.eval("""Array.from(document.querySelectorAll('#view-doc-workspace .dw-foot-right button')).find(b => b.textContent.trim() === '打印预览').click(); true""")
        await cdp.wait_for("!!document.querySelector('.dpr-print-modal .dpr-preview-stage .dpr-page') && !!document.querySelector('.dpr-print-modal [aria-label=\"打印模板\"]')", timeout=30)
        await asyncio.sleep(1.0)
        print_state = await cdp.eval("""(() => {
            const btn = document.querySelector('.dpr-print-modal [aria-label="打印模板"]');
            return { view: window.dajuHost.getState().view, selectedText: btn?.innerText || '', paperText: Array.from(document.querySelectorAll('.dpr-print-modal select')).map(s => s.value) };
        })()""")
        print("3. Inline print preview default template:", json.dumps(print_state, ensure_ascii=False))
        assert print_state["view"] == "doc-workspace", print_state
        assert "默认匹配" in print_state["selectedText"], print_state
        await shot(cdp, "04-print-center-auto-default.png")
        await cdp.eval("document.querySelector('.dpr-print-close').click(); true")
        await asyncio.sleep(0.3)

        # 默认模板只在「模板库管理」里设置：打开打印中心 → 模板库管理
        await cdp.eval("window.dajuHost.openView('print-center'); true")
        await cdp.wait_for("document.querySelectorAll('#view-print-center .dpr-tab').length === 4", timeout=20)
        await cdp.eval("""Array.from(document.querySelectorAll('#view-print-center .dpr-tab')).find(b => b.textContent.includes('模板库管理')).click(); true""")
        await cdp.wait_for("document.querySelectorAll('#view-print-center .dpr-tpl-card').length > 0", timeout=20)
        await cdp.eval("""(() => {
            const cards = Array.from(document.querySelectorAll('#view-print-center .dpr-tpl-card'));
            const card = cards.find(c => c.textContent.includes('bt-sale-cont-220') || c.textContent.includes('二等分'));
            if (!card) throw new Error('找不到二等分连续纸销售模板卡片');
            card.querySelector('.dpr-menu-btn').click();
            return true;
        })()""")
        await asyncio.sleep(0.3)
        await cdp.eval("""Array.from(document.querySelectorAll('#view-print-center .dpr-card-menu:not([hidden]) .dpr-menu-item')).find(b => b.textContent === '设为默认模板').click(); true""")
        await cdp.wait_for("!!document.querySelector('.dpr-modal-backdrop')", timeout=10)
        await asyncio.sleep(0.3)
        await cdp.eval("""Array.from(document.querySelectorAll('.dpr-modal-foot button')).find(b => b.textContent.trim() === '确认设为默认').click(); true""")
        await cdp.wait_for("!document.querySelector('.dpr-modal-backdrop')", timeout=15)
        await asyncio.sleep(1.2)
        res_def = await cdp.eval("""(async () => {
            const r = await window.dajuHost.action('resolve_print_template', { kind: 'sale', paper_type: 'CONT-220x140' });
            return r.data.template_id;
        })()""")
        assert res_def == "bt-sale-cont-220", res_def
        print("4. Set-as-default persisted via UI:", res_def)

        # AI settings are now a full page under 设置 › AI 模型 (reached from the AI panel; the old modal is gone)
        await cdp.eval("document.querySelector('[data-action=\"toggle-ai\"]').click(); true")
        await asyncio.sleep(0.5)
        await cdp.eval("document.querySelector('#aiPanel [data-action=\"open-ai-settings\"]').click(); true")
        await cdp.wait_for(
            "window.dajuHost.getState().view === 'settings' && location.hash === '#/settings/ai'"
            " && !!document.querySelector('#settingsBody .mc-layout') && !!document.getElementById('mcDetailScroll')")
        await asyncio.sleep(0.3)
        page = await cdp.eval("""({
            title: document.getElementById('settingsTitle').textContent,
            modalGone: !document.getElementById('aiSettingsModal'),
            activeNav: document.querySelector('#subnavGroups .subnav-item.is-active')?.textContent.trim(),
            provider: document.getElementById('mcDetailScroll').dataset.provider
        })""")
        print("5a. AI settings page:", json.dumps(page, ensure_ascii=False))
        assert page["title"] == "AI 模型" and page["modalGone"] and "AI 模型" in page["activeNav"] and page["provider"] == "deepseek", page

        # Configure DeepSeek on the page: save API Key -> add a model by hand -> use it for conversations
        await cdp.eval("""(() => {
            const k = document.querySelector('#mcDetailScroll input[aria-label="API Key"]');
            k.value = 'sk-demo-key-1234567890abcd'; k.dispatchEvent(new Event('input', {bubbles: true}));
            document.querySelector('#mcDetailScroll .mc-key-wrap').parentElement.querySelector('.btn-primary').click();
            return true;
        })()""")
        await asyncio.sleep(0.8)
        await cdp.eval("Array.from(document.querySelectorAll('#mcDetailScroll .btn')).find(b => b.textContent.includes('添加模型')).click(); true")
        await cdp.wait_for("!!document.querySelector('input[aria-label=\"新模型 ID\"]')")
        await cdp.eval("""(() => {
            const set = (a, v) => { const el = document.querySelector(`input[aria-label="${a}"]`); el.value = v; el.dispatchEvent(new Event('input', {bubbles: true})); };
            set('新模型 ID', 'deepseek-chat');
            Array.from(document.querySelectorAll('button')).find(b => b.textContent === '确认添加').click();
            return true;
        })()""")
        await cdp.wait_for("document.querySelectorAll('#mcDetailScroll .mc-model-row').length === 1")
        await shot(cdp, "05-ai-settings-page-deepseek.png")
        # The first configured provider + model becomes the conversation model automatically; only pick it by hand if not
        if not await cdp.eval("!!document.querySelector('#mcDetailScroll .mc-model-row.is-current-model')"):
            await cdp.eval("document.querySelector('#mcDetailScroll .mc-model-select-btn').click(); true")
        await cdp.wait_for("!!document.querySelector('#mcDetailScroll .mc-model-row.is-current-model')", timeout=15)
        # Permission mode lives in its own section
        await cdp.eval("window.dajuHost.openView('settings', { section: 'perm' }); true")
        await cdp.wait_for("location.hash === '#/settings/perm' && !!document.querySelector('#settingsBody input[name=\"mcAiMode\"][value=\"write\"]')")
        await cdp.eval("document.querySelector('#settingsBody input[name=\"mcAiMode\"][value=\"write\"]').click(); true")
        await asyncio.sleep(1.2)
        st = await cdp.eval("(async()=>(await (await fetch('/api/state')).json()).data.chat)()")
        print("5b. Saved AI chat status:", json.dumps(st, ensure_ascii=False))
        assert st["configured"] is True and st["model"] == "deepseek-chat" and st["mode"] == "write", st

        # Ensure raw key is never in state payload
        raw_state_text = await cdp.eval("(async () => JSON.stringify(await (await fetch('/api/state')).json()))()")
        assert "sk-demo-key" not in raw_state_text, "API key leaked in /api/state!"

        # Mobile 390px check on doc-workspace
        await cdp.eval("window.dajuHost.openView('doc-workspace', { kind: 'purchase' }); true")
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
        await asyncio.sleep(1.0)
        overflow = await cdp.eval("document.documentElement.scrollWidth <= window.innerWidth")
        print("6. Mobile 390px no horizontal overflow:", overflow)
        await shot(cdp, "06-mobile-doc-workspace.png")
        assert overflow

        # Console errors check (ignore non-critical resource warnings)
        errs = [e for e in cdp.exceptions if 'ResizeObserver' not in e]
        print("7. Uncaught JS exceptions:", errs)
        assert not errs, errs

    proc.kill()
    try:
        proc.wait(timeout=8)
    except Exception:
        pass
    httpd.shutdown()
    httpd.server_close()
    import shutil as _shutil
    _shutil.rmtree(user_dir, ignore_errors=True)
    tmp.cleanup()
    print("ALL BROWSER E2E CHECKS PASSED. Evidence in", OUT)


if __name__ == "__main__":
    asyncio.run(main())

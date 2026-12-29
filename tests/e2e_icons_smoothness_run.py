"""E2E for brand icons, model naming and UI smoothness."""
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
import websockets  # noqa: E402

from server import create_server  # noqa: E402
from tests.test_print_browser import CDPClient, EDGE_CANDIDATES  # noqa: E402
try:
    from http_auth import browser_login, request_with_cookie, setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import browser_login, request_with_cookie, setup_admin

OUT = ROOT / "tests" / "icons-smoothness-evidence"
OUT.mkdir(parents=True, exist_ok=True)


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png"}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


async def main():
    tmp = tempfile.TemporaryDirectory()
    httpd = create_server(str(Path(tmp.name) / "s.sqlite3"), port=0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{port}/"
    cookie = setup_admin(base_url)

    def post_cfg(b):
        r = urllib.request.Request(f"http://127.0.0.1:{port}/api/ai/config", data=json.dumps(b).encode(), headers={"Content-Type": "application/json", "Cookie": cookie}, method="POST")
        return json.loads(urllib.request.urlopen(r).read().decode())

    # Configure DeepSeek (two models, so the smoothness step can toggle the 2nd one) + Qwen with keys;
    # leave Moonshot without key so picker only lists usable offerings
    post_cfg({"provider_save": {"id": "deepseek", "api_key": "sk-ds-1234567890abcd", "model": "deepseek-chat", "activate": True}})
    post_cfg({"provider_save": {"id": "deepseek", "add_models": ["deepseek-reasoner"]}})
    post_cfg({"provider_add": {"catalog_id": "dashscope", "select": False}})
    post_cfg({"provider_save": {"id": "dashscope", "api_key": "sk-qwen-1234567890abcd", "model": "qwen-plus"}})

    edge = next(p for p in EDGE_CANDIDATES if p.exists())
    user_dir = tempfile.mkdtemp(prefix="edge-icons-e2e-")
    proc = subprocess.Popen([
        str(edge), "--headless=new", "--disable-gpu", "--no-sandbox",
        "--remote-debugging-port=0", f"--user-data-dir={user_dir}",
        "--window-size=1360,960", "about:blank",
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    ws_url = None
    deadline = time.time() + 20
    while time.time() < deadline:
        line = proc.stderr.readline().decode("utf-8", errors="ignore")
        if "DevTools listening on ws://" in line:
            ws_url = line.split("DevTools listening on ")[1].strip()
            break
    ws_host = ws_url.split("ws://")[1].split("/")[0]
    tabs = json.loads(urllib.request.urlopen(f"http://{ws_host}/json/list").read().decode())
    page_ws = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")

    async with websockets.connect(page_ws, max_size=50 * 1024 * 1024) as ws:
        cdp = CDPClient(ws)
        await cdp.start()
        await cdp.call("Page.enable")
        await cdp.call("Runtime.enable")
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1360, "height": 960, "deviceScaleFactor": 1, "mobile": False})
        await browser_login(cdp, base_url, cookie)
        await cdp.call("Page.navigate", {"url": base_url})
        await cdp.wait_for("!!window.dajuAiModels && !!window.dajuBrandIcon")
        await asyncio.sleep(0.8)

        await cdp.eval("window.dajuAiModels.open(); true")
        await cdp.wait_for("window.dajuHost.getState().view === 'settings' && !!document.querySelector('.mc-provider-list')")
        await asyncio.sleep(0.3)
        icon_info = await cdp.eval("""({
            sidebarBrandIcons: document.querySelectorAll('.mc-provider-item .mc-brand-mark svg').length,
            headBrandIcon: !!document.querySelector('.mc-detail-head .mc-brand-mark svg'),
            hasTrashSvg: !!document.querySelector('.mc-detail-head .mc-icon-btn svg'),
            firstModelName: document.querySelector('.mc-model-disp-name')?.textContent,
            firstModelId: document.querySelector('.mc-model-id')?.textContent,
            modelBrandSvg: !!document.querySelector('.mc-model-brand-ico svg'),
        })""")
        print("1. Brand icons & model names:", json.dumps(icon_info, ensure_ascii=False))
        assert icon_info["sidebarBrandIcons"] >= 3 and icon_info["headBrandIcon"] and icon_info["hasTrashSvg"], icon_info
        await cdp.eval("Array.from(document.querySelectorAll('.mc-provider-item')).find(b=>b.textContent.includes('DeepSeek')).click(); true")
        await asyncio.sleep(0.3)
        icon_info = await cdp.eval("""({
            firstModelName: document.querySelector('.mc-model-disp-name')?.textContent,
            modelBrandSvg: !!document.querySelector('.mc-model-brand-ico svg'),
        })""")
        assert icon_info["firstModelName"] == "DeepSeek Chat" and icon_info["modelBrandSvg"], icon_info
        await shot(cdp, "01-brand-icons-and-model-names.png")

        # 2. Smoothness: eye toggle must keep the exact same input DOM node (no full re-render)
        eye_dom_stable = await cdp.eval("""(() => {
            const inp = document.querySelector('.mc-key-wrap input');
            window.__testInp = inp;
            document.querySelector('.mc-key-eye').click();
            return window.__testInp === document.querySelector('.mc-key-wrap input') && document.querySelector('.mc-key-wrap input').type === 'text';
        })()""")
        assert eye_dom_stable, "Eye toggle replaced input DOM node!"
        print("2a. Eye toggle keeps same DOM node & shows password: OK")

        # Toggle scroll retention: scroll detail down then toggle second model
        scroll_ok = await cdp.eval("""(async () => {
            const detail = document.getElementById('mcDetailScroll');
            detail.scrollTop = 40;
            const before = detail.scrollTop;
            const btn = document.querySelectorAll('.mc-model-row .mc-toggle')[1] || document.querySelector('.mc-model-row .mc-toggle');
            btn.click();
            await new Promise(r => setTimeout(r, 600));
            const after = document.getElementById('mcDetailScroll').scrollTop;
            return { before, after };
        })()""")
        print("2b. Scroll retention on toggle:", scroll_ok)
        assert scroll_ok["before"] == scroll_ok["after"], scroll_ok

        # 3. Composer picker shows pretty model names and only keyed provider offerings
        await cdp.eval("document.querySelector('[data-action=\"toggle-ai\"]').click(); true")
        await cdp.wait_for("!document.getElementById('aiPanel').hidden")
        await cdp.eval("document.querySelector('.cmp-trigger').click(); true")
        await cdp.wait_for("document.querySelectorAll('.cmp-model-group').length >= 2")
        await asyncio.sleep(0.3)
        picker_state = await cdp.eval("""({
            triggerText: document.querySelector('.cmp-trigger .cmp-current-label').textContent,
            triggerHasBrandSvg: !!document.querySelector('.cmp-trigger-ico svg'),
            groupNames: Array.from(document.querySelectorAll('.cmp-model-name')).map(e => e.textContent),
            groupBrandIcons: document.querySelectorAll('.cmp-model-brand svg').length,
            offerProviderNames: Array.from(document.querySelectorAll('.cmp-offer-prov')).map(e => e.textContent),
            offerBrandSvgs: document.querySelectorAll('.cmp-offer-brand svg').length,
        })""")
        print("3. Composer picker:", json.dumps(picker_state, ensure_ascii=False))
        assert picker_state["triggerHasBrandSvg"] and picker_state["groupBrandIcons"] >= 2 and picker_state["offerBrandSvgs"] >= 2
        assert "DeepSeek Chat" in picker_state["groupNames"] and "Qwen Plus" in picker_state["groupNames"], picker_state
        # Moonshot (月之暗面) has no key -> must NOT be in offerings
        assert not any("月之暗面" in n for n in picker_state["offerProviderNames"]), picker_state["offerProviderNames"]
        await shot(cdp, "02-composer-picker-brand-icons-and-names.png")

        # AI panel status line should be single-line friendly label
        status_line = await cdp.eval("document.getElementById('aiStatusLine').textContent")
        print("4. AI status line:", status_line)
        assert "DeepSeek Chat" in status_line and "已配" not in status_line
        await shot(cdp, "03-ai-panel-clean-header.png")

        assert not cdp.exceptions, f"JS exceptions: {cdp.exceptions}"
        print("ALL ICONS / NAMES / SMOOTHNESS CHECKS PASSED")

    proc.terminate()
    httpd.shutdown()
    tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

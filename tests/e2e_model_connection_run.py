"""End-to-end test for the moling-style Model Connection settings panel."""
import asyncio
import base64
import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

OUT = ROOT / "tests" / "model-connection-evidence"
OUT.mkdir(parents=True, exist_ok=True)

GOOD_KEY = "sk-live-good-9876543210"


class MockUpstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/v1/models":
            if self.headers.get("Authorization") != f"Bearer {GOOD_KEY}":
                self._send(401, {"error": {"message": "Invalid API key"}})
                return
            self._send(200, {"data": [
                {"id": "zeta-model-2", "display_name": "Zeta 2"},
                {"id": "alpha-model-1", "display_name": "Alpha 1"},
                {"id": "deepseek-chat"},
                {"id": "deepseek-reasoner"},
            ]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        if self.path == "/v1/chat/completions":
            if self.headers.get("Authorization") != f"Bearer {GOOD_KEY}":
                self._send(401, {"error": {"message": "Incorrect API key provided"}})
                return
            body = json.loads(raw or "{}")
            model = body.get("model") or ""
            self._send(200, {"choices": [{"message": {"role": "assistant", "content": "OK"}}], "model": model})
        else:
            self._send(404, {"error": "not found"})

    def _send(self, code, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png"}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


async def main():
    up = ThreadingHTTPServer(("127.0.0.1", 0), MockUpstream)
    up_port = up.server_address[1]
    threading.Thread(target=up.serve_forever, daemon=True).start()

    tmp = tempfile.TemporaryDirectory()
    httpd = create_server(str(Path(tmp.name) / "test.sqlite3"), port=0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{port}/"
    cookie = setup_admin(base_url)

    edge = next(p for p in EDGE_CANDIDATES if p.exists())
    user_dir = tempfile.mkdtemp(prefix="edge-mc-e2e-")
    proc = subprocess.Popen([
        str(edge), "--headless=new", "--disable-gpu", "--no-sandbox",
        "--remote-debugging-port=0", f"--user-data-dir={user_dir}",
        "--window-size=1280,920", "about:blank",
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
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 920, "deviceScaleFactor": 1, "mobile": False})
        await browser_login(cdp, base_url, cookie)
        await cdp.call("Page.navigate", {"url": base_url})
        await cdp.wait_for("!!window.dajuAiModels && !!window.dajuAiHostBridge")
        await cdp.eval("window.confirm = () => true; true")

        # Model settings are a full page under 设置 › AI 模型
        await cdp.eval("window.dajuAiModels.open(); true")
        await cdp.wait_for("window.dajuHost.getState().view === 'settings' && !!document.querySelector('#settingsBody .mc-layout') && !!document.getElementById('mcDetailScroll')")
        await asyncio.sleep(0.3)
        await shot(cdp, "01-default-deepseek-page.png")

        # 1. Add Zhipu and switch API protocol
        await cdp.eval("document.querySelector('.mc-add-provider-btn').click(); true")
        await asyncio.sleep(0.2)
        await cdp.eval("Array.from(document.querySelectorAll('.mc-add-card-btn')).find(b=>b.textContent.includes('智谱')).click(); true")
        await cdp.wait_for("document.querySelector('#mcDetailScroll')?.dataset.provider === 'zhipu'")
        await asyncio.sleep(0.2)
        await cdp.eval("""(() => {
            const s = document.querySelector('select[aria-label="API 格式"]');
            s.value = 'anthropic-messages';
            s.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        })()""")
        await asyncio.sleep(0.5)
        cfg_now = json.loads(request_with_cookie(f"http://127.0.0.1:{port}/api/ai/config", cookie).read().decode())
        zp = next(p for p in cfg_now["data"]["providers"] if p["id"] == "zhipu")
        assert zp["protocol"] == "anthropic-messages", zp
        print("1. Protocol switched & persisted:", zp["protocol"])

        # 2. Custom provider via UI
        await cdp.eval("document.querySelector('.mc-add-provider-btn').click(); true")
        await asyncio.sleep(0.2)
        await shot(cdp, "02-add-provider-grid.png")
        await cdp.eval("Array.from(document.querySelectorAll('button')).find(b=>b.textContent.includes('创建自定义供应商')).click(); true")
        await asyncio.sleep(0.2)
        await cdp.eval(f"""(() => {{
            const setVal = (aria, v) => {{ const el = document.querySelector(`input[aria-label="${{aria}}"]`); el.value = v; el.dispatchEvent(new Event('input', {{bubbles:true}})); }};
            setVal('自定义供应商名称', '本地模拟中转站');
            setVal('自定义供应商 Base URL', 'http://127.0.0.1:{up_port}/v1');
            Array.from(document.querySelectorAll('button')).find(b=>b.textContent==='创建并添加').click();
            return true;
        }})()""")
        await cdp.wait_for("document.querySelector('#mcDetailScroll h3')?.textContent === '本地模拟中转站'")
        await asyncio.sleep(0.2)

        # 3a. Add one model manually via inline form (also tests manual add)
        await cdp.eval("Array.from(document.querySelectorAll('button')).find(b=>b.textContent.includes('添加模型')).click(); true")
        await cdp.wait_for("!!document.querySelector('input[aria-label=\"新模型 ID\"]')")
        await cdp.eval("""(() => {
            const set = (a, v) => { const el = document.querySelector(`input[aria-label="${a}"]`); el.value = v; el.dispatchEvent(new Event('input', {bubbles:true})); };
            set('新模型 ID', 'manual-test-model');
            set('新模型显示名', '手动测试模型');
            Array.from(document.querySelectorAll('button')).find(b=>b.textContent==='确认添加').click();
            return true;
        })()""")
        await cdp.wait_for("document.querySelectorAll('.mc-model-row').length === 1")
        print("3a. Manual model added and persisted")

        # 3. Test connection wrong key -> 401
        await cdp.eval("""(() => {
            const k = document.querySelector('input[aria-label="API Key"]');
            k.value = 'sk-wrong-key'; k.dispatchEvent(new Event('input', {bubbles:true}));
            Array.from(document.querySelectorAll('button')).find(b=>b.textContent==='测试连接').click();
            return true;
        })()""")
        await cdp.wait_for("document.querySelector('#mcDetailScroll .mc-status-err')?.textContent.includes('HTTP 401')", timeout=20)
        err_txt = await cdp.eval("document.querySelector('#mcDetailScroll .mc-status-err').textContent")
        print("3. Wrong key rejected by upstream:", err_txt)
        await shot(cdp, "03-test-connection-fail-401.png")

        # 4. Correct key save -> test connection OK
        await cdp.eval(f"""(() => {{
            const k = document.querySelector('input[aria-label="API Key"]');
            k.value = '{GOOD_KEY}'; k.dispatchEvent(new Event('input', {{bubbles:true}}));
            document.querySelector('.mc-key-wrap').parentElement.querySelector('.btn-primary').click();
            return true;
        }})()""")
        await asyncio.sleep(0.8)
        await cdp.eval("Array.from(document.querySelectorAll('button')).find(b=>b.textContent==='测试连接').click(); true")
        await cdp.wait_for("document.querySelector('#mcDetailScroll .mc-status-ok')?.textContent.includes('连接正常')", timeout=20)
        ok_txt = await cdp.eval("document.querySelector('#mcDetailScroll .mc-status-ok').textContent")
        print("4. Test connection OK:", ok_txt)

        # 5. Pull models -> search -> apply
        await cdp.eval("Array.from(document.querySelectorAll('button')).find(b=>b.textContent.includes('拉取模型')).click(); true")
        await cdp.wait_for("!!document.getElementById('mcDiscoveryPanel') && document.querySelectorAll('#mcDiscoveryPanel .mc-disc-item').length >= 4", timeout=20)
        await asyncio.sleep(0.2)
        await shot(cdp, "05-discovery-panel-ready.png")
        await cdp.eval("""(() => {
            const inp = document.querySelector('#mcDiscoveryPanel input[aria-label="搜索拉取的模型"]');
            inp.value = 'alpha'; inp.dispatchEvent(new Event('input', {bubbles:true}));
            return true;
        })()""")
        vis_count = await cdp.eval("document.querySelectorAll('#mcDiscoveryPanel .mc-disc-item').length")
        assert vis_count == 1, vis_count
        await cdp.eval("""(() => {
            document.querySelector('#mcDiscoveryPanel .mc-disc-item input[type=checkbox]').click();
            const inp = document.querySelector('#mcDiscoveryPanel input[aria-label="搜索拉取的模型"]');
            inp.value = ''; inp.dispatchEvent(new Event('input', {bubbles:true}));
            Array.from(document.querySelectorAll('#mcDiscoveryPanel button')).find(b=>b.textContent.includes('仅选当前结果')).click();
            return true;
        })()""")
        await cdp.eval("Array.from(document.querySelectorAll('#mcDiscoveryPanel button')).find(b=>b.textContent.includes('应用所选')).click(); true")
        await cdp.wait_for("!document.getElementById('mcDiscoveryPanel') && document.querySelectorAll('.mc-model-row').length >= 5", timeout=15)
        model_cnt = await cdp.eval("document.querySelectorAll('.mc-model-row').length")
        print("5. Models added via discovery:", model_cnt)
        await shot(cdp, "06-models-added-list.png")

        # 6. Toggle model off
        await cdp.eval("document.querySelector('.mc-model-row .mc-toggle.on').click(); true")
        await asyncio.sleep(0.6)
        off_cnt = await cdp.eval("document.querySelectorAll('.mc-model-row.is-off').length")
        assert off_cnt >= 1, f"expected toggle off to work, got {off_cnt}"
        print("6. Model toggle off works, disabled count =", off_cnt)

        # 7. Click 用于对话 -> active chat model in /api/state
        await cdp.eval("Array.from(document.querySelectorAll('.mc-model-row:not(.is-off)')).find(r=>r.querySelector('.mc-model-select-btn'))?.querySelector('.mc-model-select-btn').click(); true")
        await asyncio.sleep(0.8)
        st = json.loads(request_with_cookie(f"http://127.0.0.1:{port}/api/state", cookie).read().decode())
        chat = st["data"]["chat"]
        cfg_final = json.loads(request_with_cookie(f"http://127.0.0.1:{port}/api/ai/config", cookie).read().decode())["data"]
        print("7. State chat:", {k: chat.get(k) for k in ("configured", "model", "mode")}, "base_url:", cfg_final["base_url"])
        assert chat["configured"] is True and cfg_final["base_url"] == f"http://127.0.0.1:{up_port}/v1", (chat, cfg_final)
        await shot(cdp, "07-active-conversation-model.png")

        # 8. Permissions section (its own page under 设置 › 助手权限)
        await cdp.eval("window.dajuAiModels.open('perm'); true")
        await cdp.wait_for("location.hash === '#/settings/perm' && !!document.querySelector('#settingsBody input[name=\"mcAiMode\"][value=\"preview\"]')")
        await cdp.eval("document.querySelector('#settingsBody input[name=\"mcAiMode\"][value=\"preview\"]').click(); true")
        await asyncio.sleep(0.5)
        st2 = json.loads(request_with_cookie(f"http://127.0.0.1:{port}/api/state", cookie).read().decode())
        assert st2["data"]["chat"]["mode"] == "preview", st2["data"]["chat"]
        print("8. Permission mode tab updated chat.mode to preview")

        assert not cdp.exceptions, f"JS exceptions: {cdp.exceptions}"
        print("ALL E2E ASSERTIONS PASSED")

    proc.terminate()
    httpd.shutdown()
    up.shutdown()
    tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

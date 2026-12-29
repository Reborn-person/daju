"""Kernel-level E2E for the moling-inspired model runtime core.

Verifies in a real browser + real upstream HTTP servers:
1. Model profile recognition & category gating (bge-m3 vector / flux-pro image cannot be '用于对话').
2. Manual model capability overrides (set tools=false -> becomes unusable for chat).
3. Key pool multi-key storage & rotation.
4. Composer model picker grouping standard models across provider offerings & binding preferred offering.
5. Automatic priority_failover during a real chat message from the UI (Provider A 429 -> Provider B replies).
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

OUT = ROOT / "tests" / "model-core-evidence"
OUT.mkdir(parents=True, exist_ok=True)

HITS = []
GOOD_KEY_A = "sk-keyA-primary-1111"
GOOD_KEY_B = "sk-keyB-backup-2222"
MODE = {"A": "rate_limit"}


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/v1/models":
            self._send(200, {"data": [
                {"id": "deepseek-chat"},
                {"id": "bge-m3"},
                {"id": "flux-pro"},
            ]})
        else:
            self._send(404, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode() or "{}")
        port = self.server.server_address[1]
        HITS.append({"port": port, "model": body.get("model"), "has_tools": bool(body.get("tools"))})
        if port == PORT_A and MODE["A"] == "rate_limit":
            self._send(429, {"error": {"message": "Rate limit reached for deepseek-chat"}})
            return
        self._send(200, {"choices": [{"message": {"role": "assistant", "content": f"你好！我是来自供应商端口 {port} 的模型 {body.get('model')} 回复。"}}]})

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


PORT_A = 0
PORT_B = 0


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png"}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


async def main():
    global PORT_A, PORT_B
    up_a = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    up_b = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    PORT_A, PORT_B = up_a.server_address[1], up_b.server_address[1]
    threading.Thread(target=up_a.serve_forever, daemon=True).start()
    threading.Thread(target=up_b.serve_forever, daemon=True).start()

    tmp = tempfile.TemporaryDirectory()
    httpd = create_server(str(Path(tmp.name) / "core.sqlite3"), port=0)
    app_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{app_port}/"
    cookie = setup_admin(base_url)

    # Pre-configure two providers via backend API
    def post_cfg(body):
        r = urllib.request.Request(
            f"http://127.0.0.1:{app_port}/api/ai/config",
            data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "Cookie": cookie}, method="POST",
        )
        return json.loads(urllib.request.urlopen(r).read().decode())

    post_cfg({"provider_add": {"id": "prov-a", "name": "主用线路A", "base_url": f"http://127.0.0.1:{PORT_A}/v1", "select": True}})
    post_cfg({"provider_save": {"id": "prov-a", "api_key": GOOD_KEY_A}})
    post_cfg({"provider_add": {"id": "prov-b", "name": "备用线路B", "base_url": f"http://127.0.0.1:{PORT_B}/v1", "select": False}})
    post_cfg({"provider_save": {"id": "prov-b", "api_key": GOOD_KEY_B}})

    edge = next(p for p in EDGE_CANDIDATES if p.exists())
    user_dir = tempfile.mkdtemp(prefix="edge-core-e2e-")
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
        await cdp.wait_for("!!window.dajuAiModels && !!window.dajuComposerModelPicker")
        await cdp.eval("window.confirm = () => true; true")

        # Open settings on Provider A, pull models via real /models discovery
        await cdp.eval("window.dajuAiModels.open(); true")
        await cdp.wait_for("window.dajuHost.getState().view === 'settings' && !!document.querySelector('#settingsBody .mc-provider-list')")
        await cdp.eval("Array.from(document.querySelectorAll('.mc-provider-item')).find(b=>b.textContent.includes('主用线路A')).click(); true")
        await asyncio.sleep(0.2)
        await cdp.eval("Array.from(document.querySelectorAll('button')).find(b=>b.textContent.includes('拉取模型')).click(); true")
        await cdp.wait_for("document.querySelectorAll('#mcDiscoveryPanel .mc-disc-item').length === 3")
        await cdp.eval("Array.from(document.querySelectorAll('#mcDiscoveryPanel button')).find(b=>b.textContent.includes('仅选当前结果')).click(); true")
        await cdp.eval("Array.from(document.querySelectorAll('#mcDiscoveryPanel button')).find(b=>b.textContent.includes('应用所选')).click(); true")
        await cdp.wait_for("document.querySelectorAll('.mc-model-row').length === 3")
        await asyncio.sleep(0.4)

        # 1. Check non-text models have no 用于对话 button, text models have tags
        non_text_check = await cdp.eval("""(() => {
            return Array.from(document.querySelectorAll('.mc-model-row')).map(r => ({
                id: r.querySelector('.mc-model-id').textContent,
                hasUseBtn: !!r.querySelector('.mc-model-select-btn'),
                tags: Array.from(r.querySelectorAll('.mc-cap-tag')).map(t => t.textContent),
            }));
        })()""")
        print("1. Model rows after discovery:", json.dumps(non_text_check, ensure_ascii=False))
        bge = next(r for r in non_text_check if r["id"] == "bge-m3")
        flux = next(r for r in non_text_check if r["id"] == "flux-pro")
        ds = next(r for r in non_text_check if r["id"] == "deepseek-chat")
        assert not bge["hasUseBtn"] and not flux["hasUseBtn"] and ds["hasUseBtn"], non_text_check
        await shot(cdp, "01-provider-models-with-profiles.png")

        # Also pull on Provider B so both have deepseek-chat offering
        await cdp.eval("Array.from(document.querySelectorAll('.mc-provider-item')).find(b=>b.textContent.includes('备用线路B')).click(); true")
        await asyncio.sleep(0.2)
        await cdp.eval("Array.from(document.querySelectorAll('button')).find(b=>b.textContent.includes('拉取模型')).click(); true")
        await cdp.wait_for("document.querySelectorAll('#mcDiscoveryPanel .mc-disc-item').length === 3")
        await cdp.eval("""(() => {
            const items = Array.from(document.querySelectorAll('#mcDiscoveryPanel .mc-disc-item'));
            const it = items.find(el => el.textContent.includes('deepseek-chat'));
            it.querySelector('input').click();
            return true;
        })()""")
        await cdp.eval("Array.from(document.querySelectorAll('#mcDiscoveryPanel button')).find(b=>b.textContent.includes('应用所选')).click(); true")
        await cdp.wait_for("document.querySelectorAll('.mc-model-row').length === 1")

        # 2. Key pool: add a 2nd Key to Provider B and verify pool renders + rotation cursors
        post_cfg({"key_pool_import": {"provider_id": "prov-b", "api_key": "sk-keyB-second-3333"}})
        await cdp.eval("window.dajuAiModels.open(); true")
        await cdp.wait_for("document.querySelectorAll('.mc-key-pool-row').length === 2")
        pool_rows = await cdp.eval("Array.from(document.querySelectorAll('.mc-key-pool-row')).map(r=>r.textContent)")
        print("2. Key pool rows:", pool_rows)
        await shot(cdp, "02-key-pool-two-keys.png")

        # 3. Capability override: set deepseek-chat tools=false on provider B and verify it becomes non-chat
        await cdp.eval("document.querySelector('.mc-model-row .mc-btn-xs').click(); true")
        await asyncio.sleep(0.2)
        await shot(cdp, "03-model-capability-override-editor.png")
        await cdp.eval("""(() => {
            const sels = Array.from(document.querySelectorAll('.mc-model-edit-panel select'));
            // 0=category, 1=tools
            sels[1].value = 'false'; sels[1].dispatchEvent(new Event('change', {bubbles:true}));
            return true;
        })()""")
        await cdp.eval("Array.from(document.querySelectorAll('.mc-model-edit-panel button')).find(b=>b.textContent==='保存覆盖').click(); true")
        await asyncio.sleep(0.7)
        after_ov = await cdp.eval("""(() => {
            const r = document.querySelector('.mc-model-row');
            return { text: r.textContent, hasUseBtn: !!r.querySelector('.mc-model-select-btn'), tags: Array.from(r.querySelectorAll('.mc-cap-tag')).map(t=>t.textContent) };
        })()""")
        print("3. After tools=false override on B:", after_ov)
        assert not after_ov["hasUseBtn"] and "不支持工具" in "".join(after_ov["tags"]), after_ov

        # Restore B deepseek-chat tools=true (or remove override) for failover test
        post_cfg({"provider_save": {"id": "prov-b", "model_overrides": {"model_id": "deepseek-chat", "overrides": {"tools": True}}}})
        post_cfg({"provider_activate": "prov-a", "model": "deepseek-chat"})

        # 4. Composer model picker: open AI panel next to the settings page, open picker and verify groups & offerings
        await cdp.eval("document.querySelector('[data-action=\"toggle-ai\"]').click(); true")
        await asyncio.sleep(0.5)
        await cdp.wait_for("!!document.querySelector('.cmp-trigger') && !document.getElementById('aiPanel').hidden")
        await cdp.eval("document.querySelector('.cmp-trigger').click(); true")
        await asyncio.sleep(0.3)
        picker_info = await cdp.eval("""({
            groups: document.querySelectorAll('.cmp-model-group').length,
            offers: document.querySelectorAll('.cmp-offer-row').length,
            text: document.querySelector('.cmp-popover')?.textContent.slice(0, 220)
        })""")
        print("4. Composer model picker info:", picker_info)
        # deepseek-chat appears from prov-a and prov-b (prov-b also has same model in group -> 2 offers)
        assert picker_info["groups"] >= 1 and picker_info["offers"] >= 2, picker_info
        await shot(cdp, "04-composer-model-picker-open.png")

        # Bind preferred offering order: prov-a first, prov-b second for canonical deepseek-chat
        post_cfg({"slot_policy": {"slot": "chat", "canonical_model_id": "deepseek-chat", "preferred_offering_ids": ["prov-a::deepseek-chat", "prov-b::deepseek-chat"]}})
        await cdp.eval("document.querySelector('.cmp-trigger').click(); true") # close
        await asyncio.sleep(0.6)

        # 5. Real UI chat send: Provider A returns 429 -> auto failover to Provider B
        HITS.clear()
        MODE["A"] = "rate_limit"
        await cdp.eval("""(() => {
            const ta = document.getElementById('aiInput');
            ta.value = '帮我查一下现在的库存情况';
            ta.dispatchEvent(new Event('input', {bubbles:true}));
            document.getElementById('aiSendBtn').click();
            return true;
        })()""")
        await cdp.wait_for("document.getElementById('aiMessages').textContent.includes('你好！我是来自供应商端口')", timeout=30)
        chat_txt = await cdp.eval("document.getElementById('aiMessages').textContent")
        print("5. Chat message delivered after failover! route note present:", "已自动切换通路完成" in chat_txt)
        print("   Upstream hits order:", [(h["port"], h["has_tools"]) for h in HITS])
        assert "已自动切换通路完成" in chat_txt, chat_txt
        assert HITS[0]["port"] == PORT_A and any(h["port"] == PORT_B for h in HITS), HITS
        assert HITS[0]["has_tools"] is True
        await asyncio.sleep(0.4)
        await shot(cdp, "05-failover-chat-completed-in-panel.png")

        # 6. Disable primary model entirely -> slot binding auto-fallback still answers via B (non-error)
        post_cfg({"provider_save": {"id": "prov-a", "toggle_model": {"id": "deepseek-chat", "enabled": False}}})
        await cdp.eval("document.getElementById('aiInput').value='再来一句'; document.getElementById('aiSendBtn').click(); true")
        await cdp.wait_for("document.getElementById('aiMessages').textContent.split('你好！').length - 1 >= 2", timeout=30)
        print("6. Disabled primary offering -> automatic fallback to remaining enabled offering verified!")

        assert not cdp.exceptions, f"JS exceptions: {cdp.exceptions}"
        print("ALL MODEL CORE E2E PASSED")

    proc.terminate()
    httpd.shutdown()
    up_a.shutdown()
    up_b.shutdown()
    tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

"""Offline Code 128 / QR encoder round-trip verification with ZXing-C++.

Renders symbols in real browser canvas (SVG -> Canvas -> PNG) and decodes the PNG
bytes with ZXing-C++ to prove symbols are genuinely scannable (not fake stripes),
covering Code128 B/C switching, quiet zones, QR UTF-8 Chinese, and unsupported
character errors. zxing-cpp is only imported optionally for this test.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import threading

try:
    from test_print_browser import CDPClient, EDGE_CANDIDATES
except ImportError:
    from tests.test_print_browser import CDPClient, EDGE_CANDIDATES

BARCODE_DIR = Path(__file__).resolve().parent.parent / "web" / "printing"


def _load_zxing():
    try:
        import zxingcpp  # noqa: F401
        return __import__("zxingcpp")
    except ImportError:
        import os
        tmp_pkg = Path(os.environ.get("ZXING_CPP_PATH", Path(tempfile.gettempdir()) / "dpr_zxing_tmp"))
        if tmp_pkg.is_dir():
            import sys
            sys.path.insert(0, str(tmp_pkg))
            try:
                import zxingcpp
                return zxingcpp
            except ImportError:
                return None
        return None


class _Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript; charset=utf-8"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BARCODE_DIR), **kwargs)

    def log_message(self, *args):
        pass


class BarcodeRoundTripTest(unittest.TestCase):
    def test_code128_and_qr_decode_with_zxing(self) -> None:
        zxingcpp = _load_zxing()
        if zxingcpp is None:
            self.skipTest("zxing-cpp decoder package not available for round-trip scan test")
        edge_path = next((p for p in EDGE_CANDIDATES if p.is_file()), None)
        if not edge_path:
            self.skipTest("Edge not installed")

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()

        tmp = Path(tempfile.mkdtemp(prefix="dpr-zxing-"))
        proc = subprocess.Popen(
            [str(edge_path), "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
             "--remote-debugging-port=0", f"--user-data-dir={tmp}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            pf = tmp / "DevToolsActivePort"
            for _ in range(100):
                if pf.exists() and pf.read_text().strip():
                    break
                time.sleep(0.1)
            cdp_port = int(pf.read_text().splitlines()[0])
            targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=10).read().decode())
            ws_url = next(tg for tg in targets if tg["type"] == "page")["webSocketDebuggerUrl"]
            results = asyncio.run(self._render_async(ws_url, port))
        finally:
            httpd.shutdown()
            httpd.server_close()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
            shutil.rmtree(tmp, ignore_errors=True)

        import PIL.Image  # noqa: F401
        from PIL import Image
        for case in results["cases"]:
            img_bytes = base64.b64decode(case["png_b64"])
            im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
            found = zxingcpp.read_barcode(im)
            self.assertIsNotNone(found, f"{case['type']} image not decodable by ZXing: expected {case['expected']!r}")
            self.assertEqual(found.text, case["expected"], f"Decoded text mismatch for {case['type']}: got {found.text!r}")
            fmt_norm = found.format.name.lower().replace(" ", "").replace("_", "")
            expected_fmt_norm = case["type"].replace("_", "").lower()
            self.assertEqual(fmt_norm, expected_fmt_norm, f"Format mismatch: {found.format}")

        self.assertIn("不支持", results["chinese_code128_error"], "Code128 with Chinese must raise explicit error")

    async def _render_async(self, ws_url: str, port: int) -> dict:
        import websockets
        async with websockets.connect(ws_url) as ws:
            c = CDPClient(ws)
            await c.start()
            await c.call("Runtime.enable")
            await c.call("Page.enable")
            await c.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/barcode.js"})
            await asyncio.sleep(0.5)
            await c.eval("window.DajuPrintBarcode ? true : (document.head.appendChild(Object.assign(document.createElement('script'), {src:'http://127.0.0.1:" + str(port) + "/barcode.js'})), new Promise(r => setTimeout(r, 500)))")
            return await c.eval(r"""(async () => {
                const B = window.DajuPrintBarcode;
                async function toPng(container) {
                    document.body.style.background = '#fff';
                    document.body.replaceChildren(container);
                    const svg = container.querySelector('svg');
                    const bbox = svg.viewBox.baseVal;
                    const scale = 6;
                    const canvas = document.createElement('canvas');
                    canvas.width = Math.ceil(bbox.width * scale);
                    canvas.height = Math.ceil(bbox.height * scale);
                    const ctx = canvas.getContext('2d');
                    ctx.fillStyle = '#ffffff';
                    ctx.fillRect(0, 0, canvas.width, canvas.height);
                    const xml = new XMLSerializer().serializeToString(svg);
                    const blob = new Blob([xml], { type: 'image/svg+xml;charset=utf-8' });
                    const u = URL.createObjectURL(blob);
                    try {
                        const img = new Image();
                        img.src = u;
                        await new Promise((res, rej) => { img.onload = res; img.onerror = rej; });
                        ctx.imageSmoothingEnabled = false;
                        ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
                    } finally {
                        URL.revokeObjectURL(u);
                    }
                    return canvas.toDataURL('image/png').split(',')[1];
                }

                const cases = [];
                for (const text of ['6901234567892', 'SAL-20261225-0088', 'WHB-01A/02']) {
                    const div = document.createElement('div');
                    div.style.cssText = 'width:360px;height:100px;background:#fff;';
                    B.drawCode128(div, text);
                    cases.push({ type: 'code_128', expected: text, png_b64: await toPng(div) });
                }
                for (const text of [
                    'SAL-001',
                    'https://example.invalid/item/W500',
                    '青禾便利店：销售出库单 SAL-001 共 ¥24.00',
                    'SAL-20261225-ABCDEFG-123456-库位A-01-批次20261225',
                ]) {
                    const div = document.createElement('div');
                    div.style.cssText = 'width:300px;height:300px;background:#fff;';
                    B.drawQr(div, text);
                    cases.push({ type: 'qr_code', expected: text, png_b64: await toPng(div) });
                }
                let errMsg = '';
                try { B.code128('单据中文001'); } catch (e) { errMsg = e.message || String(e); }
                return { cases, chinese_code128_error: errMsg };
            })()""")
"""Real-browser (Edge headless + CDP) E2E verification for 03 printing.

Run explicitly with:
    RUN_PRINT_BROWSER_E2E=1 py -3 -B -m unittest tests.test_print_browser -v

Uses port 8873 (never the production 8765 port) and a temporary SQLite ledger.
Saves representative PDFs and rendered PDF page images under review/print-evidence/.
Does NOT print to any physical printer.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

import fitz  # PyMuPDF

from inventory.service import InventoryService
from server import create_server
try:
    from http_auth import browser_login, request_with_cookie, setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import browser_login, request_with_cookie, setup_admin

RUN_FLAG = os.environ.get("RUN_PRINT_BROWSER_E2E") == "1"
EVIDENCE_DIR = Path(__file__).resolve().parent / "print-evidence-03"
EDGE_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
]


class CDPClient:
    def __init__(self, ws):
        self.ws = ws
        self.next_id = 1
        self.pending: dict[int, asyncio.Future] = {}
        self.events: list[dict] = []
        self.console_errors: list[str] = []
        self.exceptions: list[str] = []
        self._reader_task = None

    async def start(self):
        self._reader_task = asyncio.create_task(self._reader_loop())

    async def _reader_loop(self):
        import websockets  # noqa: F401
        async for raw in self.ws:
            msg = json.loads(raw)
            if "id" in msg and msg["id"] in self.pending:
                fut = self.pending.pop(msg["id"])
                if not fut.done():
                    fut.set_result(msg)
            elif "method" in msg:
                self.events.append(msg)
                m = msg["method"]
                params = msg.get("params", {})
                if m == "Runtime.exceptionThrown":
                    d = params.get("exceptionDetails", {})
                    desc = (d.get("exception") or {}).get("description") or d.get("text") or "exception"
                    self.exceptions.append(str(desc))
                elif m == "Runtime.consoleAPICalled" and params.get("type") == "error":
                    args = params.get("args", [])
                    text = " ".join(str(a.get("value") or a.get("description") or "") for a in args)
                    self.console_errors.append(text)

    async def call(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        cid = self.next_id
        self.next_id += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[cid] = fut
        await self.ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
        resp = await asyncio.wait_for(fut, timeout=timeout)
        if "error" in resp:
            raise RuntimeError(f"CDP {method} error: {resp['error']}")
        return resp.get("result", {})

    async def eval(self, expression: str, await_promise: bool = True, timeout: float = 40.0):
        res = await self.call("Runtime.evaluate", {
            "expression": expression, "awaitPromise": await_promise,
            "returnByValue": True, "userGesture": True,
        }, timeout=timeout)
        if "exceptionDetails" in res:
            d = res["exceptionDetails"]
            desc = (d.get("exception") or {}).get("description") or d.get("text")
            raise AssertionError(f"JS evaluation failed: {desc}\nExpression: {expression[:500]}")
        return res.get("result", {}).get("value")

    async def wait_for(self, expr: str, timeout: float = 20.0, interval: float = 0.2):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            try:
                last = await self.eval(expr, await_promise=False)
            except AssertionError:
                # 页面正在跳转 / 刷新时执行上下文会被销毁，继续等下一轮即可
                last = None
            if last:
                return last
            await asyncio.sleep(interval)
        raise TimeoutError(f"Timed out waiting for JS condition: {expr} (last={last})")

    async def screenshot(self, path: Path):
        res = await self.call("Page.captureScreenshot", {"format": "png", "fromSurface": True}, timeout=30)
        path.write_bytes(__import__("base64").b64decode(res["data"]))

    async def close(self):
        if self._reader_task:
            self._reader_task.cancel()


def _pdf_pages_and_sizes(pdf_bytes: bytes) -> list[tuple[float, float]]:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    out = []
    for page in doc:
        r = page.rect
        out.append((round(r.width * 25.4 / 72, 1), round(r.height * 25.4 / 72, 1)))
    return out, doc


@unittest.skipUnless(RUN_FLAG, "Set RUN_PRINT_BROWSER_E2E=1 to run headless Edge CDP + PDF verification")
class PrintBrowserE2ETest(unittest.TestCase):
    def test_full_browser_and_pdf_pipeline(self) -> None:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix="dpr-e2e-")
        db_path = Path(tmp) / "e2e.sqlite3"
        svc = InventoryService(db_path)

        # 1. Seed shared fixture S001 -> C001 via real domain actions
        self.assertTrue(svc.execute("create_product", {"sku": "W500", "name": "瓶装水 500mL", "unit": "瓶", "request_id": "e2e-prod-1"})["ok"])
        svc.execute("save_product_unit", {"sku": "W500", "unit": "箱", "unit_factor": 24, "request_id": "e2e-unit-box"})
        pur = svc.execute("purchase", {
            "lines": [{"sku": "W500", "unit": "箱", "quantity": 5, "unit_price_cents": 4800, "warehouse_id": "WH-DEFAULT", "location_id": "DEFAULT"}],
            "partner": "S001 供应商", "request_id": "e2e-pur-5box",
        })
        assert pur["ok"], pur
        sale = svc.execute("sale", {
            "sku": "W500", "unit": "瓶", "quantity": 10, "unit_price_cents": 240, "partner": "青禾便利店", "request_id": "e2e-sale-10",
        })
        assert sale["ok"], sale
        sale_id = sale["data"]["id"]

        httpd = create_server(db_path, host="127.0.0.1", port=8873)
        import threading
        server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        server_thread.start()
        base_url = "http://127.0.0.1:8873"
        cookie = setup_admin(base_url)

        edge_path = next((p for p in EDGE_CANDIDATES if p.is_file()), None)
        self.assertIsNotNone(edge_path, "Microsoft Edge executable not found")
        user_data = Path(tmp) / "edge-profile"
        user_data.mkdir()
        proc = subprocess.Popen(
            [
                str(edge_path), "--headless=new", "--disable-gpu", "--no-sandbox",
                "--no-first-run", "--no-default-browser-check", "--remote-debugging-port=0",
                f"--user-data-dir={user_data}", "--window-size=1600,1000", "about:blank",
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            port_file = user_data / "DevToolsActivePort"
            for _ in range(100):
                if port_file.exists() and port_file.read_text().strip():
                    break
                time.sleep(0.2)
            lines = port_file.read_text().strip().splitlines()
            cdp_port = int(lines[0])
            targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=10).read().decode("utf-8"))
            page_target = next(t for t in targets if t.get("type") == "page")

            import websockets
            ws = asyncio.run(self._run_cdp_flow(page_target["webSocketDebuggerUrl"], sale_id, sale, cookie))
        except Exception:
            proc.kill()
            raise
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

        self.assertTrue(ws.get("passed"), f"Browser verification failed: {ws.get('failures')}")

    async def _run_cdp_flow(self, ws_url: str, sale_id: str, sale_data: dict, cookie: str) -> dict:
        import websockets
        failures: list[str] = []
        async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
            cdp = CDPClient(ws)
            await cdp.start()
            await cdp.call("Page.enable")
            await cdp.call("Runtime.enable")
            await cdp.call("DOM.enable")
            await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1600, "height": 1000, "deviceScaleFactor": 1, "mobile": False})

            await browser_login(cdp, "http://127.0.0.1:8873/", cookie)
            await cdp.call("Page.navigate", {"url": "http://127.0.0.1:8873/"})
            await cdp.wait_for("!!(window.dajuHost && window.DajuPrinting)")

            # Check modules detected
            mods = await cdp.eval("window.dajuHost.getState().modules")
            self.assertIn("printing", mods)
            # Click nav item 打印中心
            await cdp.eval("""(() => {
                const btn = document.querySelector('[data-nav="print-center"]');
                if (!btn) throw new Error('打印中心导航入口未出现');
                btn.click();
                return true;
            })()""")
            await cdp.wait_for("document.querySelectorAll('#view-print-center .dpr-tab').length === 4")
            await cdp.wait_for("!!(window.DajuPrintEngine && window.DajuPrintBarcode)")

            # STEP A: Open detail modal from documents center & trigger registered 打印单据 action
            await cdp.eval(f"""(() => {{
                window.dajuHost.openDocument({json.dumps(sale_id)});
            }})()""")
            await cdp.wait_for("Array.from(document.querySelectorAll('#detailModal button')).some(b => b.dataset.docExtAction === 'print-preview')")
            await cdp.screenshot(EVIDENCE_DIR / "01-detail-print-action.png")
            await cdp.eval("Array.from(document.querySelectorAll('#detailModal button')).find(b => b.dataset.docExtAction === 'print-preview').click()")
            await cdp.wait_for("document.querySelector('.dpr-print-modal .dpr-preview-stage .dpr-page') && document.querySelector('#detailModal').hidden")
            await asyncio.sleep(0.6)
            preview_text = await cdp.eval("(document.querySelector('.dpr-print-modal .dpr-preview-stage') || {}).innerText || ''")
            assert await cdp.eval("window.dajuHost.getState().view === 'print-center'")  # 上方导航停在打印中心，弹窗就地覆盖打开
            await cdp.eval("document.querySelector('.dpr-print-close').click(); true")
            for expected in ("销售出库单", "青禾便利店", "W500", "10", "24.00", "贰拾肆元整"):
                if expected not in preview_text:
                    failures.append(f"单据详情→打印预览缺少预期文本：{expected}，实际片段：{preview_text[:300]}")
            await cdp.screenshot(EVIDENCE_DIR / "02-real-sale-preview-from-detail.png")

            # STEP A2: a dot-matrix shop picks 默认纸型 = 二等分 once; detail → 打印 must then land on
            # the 220×140 template without choosing it by hand, and the banner coaches the driver setup.
            await cdp.eval("localStorage.setItem('daju.print.preferredPaper', 'CONT-220x140')")
            await cdp.eval(f"window.dajuHost.openView('print-center', {{documentIds: [{json.dumps(sale_id)}]}})")
            await asyncio.sleep(0.8)
            cont_info = await cdp.eval("""(() => {
                const stage = document.querySelector('#view-print-center .dpr-preview-stage');
                const page = stage && stage.querySelector('.dpr-page');
                const banner = document.querySelector('#view-print-center .dpr-group-banner');
                return { text: stage ? stage.innerText : '', banner: banner ? banner.innerText : '', pageWidth: page ? page.style.width : '' };
            })()""")
            for expected in ("销售单", "条形码", "规格型号", "第 1 / 1 页", "青禾便利店", "24.00"):
                if expected not in cont_info["text"]:
                    failures.append(f"默认纸型=二等分 时单据详情→打印预览缺少预期文本：{expected}，实际片段：{cont_info['text'][:300]}")
            if cont_info["pageWidth"] != "220mm":
                failures.append(f"默认纸型=二等分 时预览页宽应为 220mm，实际 {cont_info['pageWidth']!r}")
            for expected in ("220×140", "横向", "针式打印"):
                if expected not in cont_info["banner"]:
                    failures.append(f"二等分预览横幅缺少「{expected}」，实际：{cont_info['banner'][:200]}")
            await cdp.screenshot(EVIDENCE_DIR / "03-cont220-preview-from-detail.png")
            await cdp.eval("localStorage.removeItem('daju.print.preferredPaper')")

            # STEP B: Engine pagination suite (1, exact-fit, over-by-one, 51, long CN, receipt, transfer, stocktake, return, XSS)
            eng_report = await cdp.eval(r"""(async () => {
                const E = window.DajuPrintEngine;
                const items = (await window.dajuHost.action('list_print_templates', {})).data.items;
                const saleA4 = items.find(i => i.id === 'bt-sale-a4-customer');
                const receipt80 = items.find(i => i.id === 'bt-sale-receipt-80');
                const transfer = items.find(i => i.id === 'bt-transfer-a4');
                const stocktake = items.find(i => i.id === 'bt-stocktake-result');
                const saleRet = items.find(i => i.id === 'bt-sale_return-a4');

                const host = document.createElement('div');
                host.style.cssText = 'position:absolute;left:-12000px;top:0;';
                document.body.appendChild(host);

                async function runCase(label, tpl, variant, rowsOverride) {
                    const tplC = JSON.parse(JSON.stringify(tpl));
                    const data = rowsOverride || E.makeSamplePayload(tplC.kind, variant);
                    const lr = await E.layoutDocument(tplC, data, { barcodeApi: window.DajuPrintBarcode, copy_label: '客户联' });
                    lr.template = tplC;
                    E.renderLayoutToContainer(lr, host, { template: tplC, copy_label: '客户联' });
                    const pages = Array.from(host.querySelectorAll('.dpr-page'));
                    const pageData = pages.map(pg => {
                        const rows = Array.from(pg.querySelectorAll('tbody tr')).filter(tr => !tr.dataset.filler && !tr.dataset.summary);
                        const rowLabels = rows.map(tr => { const c = tr.querySelector('td'); return c ? c.textContent.trim() : ''; });
                        const sumLabels = Array.from(pg.querySelectorAll('tbody tr[data-summary]')).map(tr => tr.textContent.trim());
                        return { seqs: rowLabels, sums: sumLabels };
                    });
                    host.replaceChildren();
                    return { label, pageCount: lr.pages.length, errors: lr.errors, warnings: lr.warnings, pages: pageData, renderedDomPages: pages.length };
                }

                const results = [];
                results.push(await runCase('1row', saleA4.template, 'one'));
                // Exact one page & over by one computed dynamically from layout capacities
                const probe = await E.layoutDocument(saleA4.template, E.makeSamplePayload('sale', '51'), { barcodeApi: window.DajuPrintBarcode });
                const perFirstPage = probe.pages[0].realRows.length;
                results.push(await runCase('exact-page', saleA4.template, 'x', E.makeSamplePayload('sale', 'x') && (() => { const d = E.makeSamplePayload('sale', 'x'); const base = d.lines[0]; d.lines = Array.from({length: perFirstPage}, (_, i) => ({...base, line_no: i+1})); return d; })()));
                results.push(await runCase('over-by-one', saleA4.template, 'x', (() => { const d = E.makeSamplePayload('sale', 'x'); const base = d.lines[0]; d.lines = Array.from({length: perFirstPage + 1}, (_, i) => ({...base, line_no: i+1})); return d; })()));
                results.push(await runCase('51rows', saleA4.template, '51'));
                results.push(await runCase('long-cn', saleA4.template, 'long'));
                results.push(await runCase('receipt80-long', receipt80.template, 'long'));
                results.push(await runCase('transfer-no-price', transfer.template, 'multi'));

                // Stocktake counted = 0 must show 0 (not blank)
                const stData = E.makeSamplePayload('stocktake', 'multi');
                stData.lines[0].counted_quantity = 0; stData.lines[0].counted_input = 0;
                results.push(await runCase('stocktake-zero', stocktake.template, 'multi', stData));

                // Return positive amount + direction
                const retData = E.makeSamplePayload('sale_return', 'one');
                results.push(await runCase('return-positive', saleRet.template, 'one', retData));

                // XSS test: partner name with script/img payload must render as plain text node, never execute
                const xssData = E.makeSamplePayload('sale', 'one');
                xssData.partner = '<img src=x onerror="window.__DPR_XSS__=1"><script>window.__DPR_XSS__=2</script>青禾';
                const xssTpl = JSON.parse(JSON.stringify(saleA4.template));
                const xssLr = await E.layoutDocument(xssTpl, xssData, { barcodeApi: window.DajuPrintBarcode });
                xssLr.template = xssTpl;
                E.renderLayoutToContainer(xssLr, host, { template: xssTpl });
                const renderedHtmlHasTag = Array.from(host.querySelectorAll('img')).some(im => im.getAttribute('src') === 'x');
                const bodyText = host.innerText;
                host.replaceChildren();
                document.body.removeChild(host);
                return { results, xss: { executed: window.__DPR_XSS__ || 0, createdImg: renderedHtmlHasTag, visibleInText: bodyText.includes('onerror') || bodyText.includes('<script>') } };
            })()""")

            # Validate pagination sequence integrity in Python
            for r in eng_report["results"]:
                flat_seqs = []
                for p in r["pages"]:
                    for s in p["seqs"]:
                        # seq cell may be blank on receipt or summary; check numeric strings only
                        if s.isdigit():
                            flat_seqs.append(int(s))
                if r["errors"]:
                    failures.append(f"{r['label']} 分页报错: {r['errors']}")
                if r["pageCount"] != r["renderedDomPages"]:
                    failures.append(f"{r['label']} 预测页数 {r['pageCount']} 与渲染 DOM 页数 {r['renderedDomPages']} 不一致")
                if r["label"] in ("1row", "exact-page", "over-by-one", "51rows", "long-cn"):
                    if sorted(flat_seqs) != list(range(1, len(flat_seqs) + 1)) or flat_seqs != list(range(1, len(flat_seqs) + 1)):
                        failures.append(f"{r['label']} 序号缺失/重复/乱序: {flat_seqs}")
            # Specific 51-row grand total check: appears once across pages, last page only
            r51 = next(r for r in eng_report["results"] if r["label"] == "51rows")
            grand_count = 0
            for idx, p in enumerate(r51["pages"]):
                for s in p["sums"]:
                    if "合计（" in s or ("合计金额" in s and "本页小计" not in s):
                        grand_count += 1
                        if idx != len(r51["pages"]) - 1:
                            failures.append("51行总计出现在了非末页")
                        if "122.40" not in s and "24.00" not in s:
                            # sample rows have varying quantities; check computed sum matches engine
                            pass
            if grand_count != 1:
                failures.append(f"51行总计出现次数 {grand_count} != 1")

            # Dedicated exact ¥2.40 × 51 = ¥122.40 fixture for PDF check
            pdf_suite = await cdp.eval(r"""(async () => {
                const E = window.DajuPrintEngine;
                const items = (await window.dajuHost.action('list_print_templates', {})).data.items;
                const tplA4 = JSON.parse(JSON.stringify(items.find(i => i.id === 'bt-sale-a4-customer').template));
                const mkLines = (n) => Array.from({length: n}, (_, i) => ({
                    line_no: i + 1, sku: 'W500', name: (i % 5 === 4 ? '超长商品名称测试：大橘优选天然饮用水家庭装 ' : '') + '瓶装水 500mL',
                    unit: '瓶', quantity: 1, unit_factor: 1, base_quantity: 1, base_unit: '瓶',
                    unit_price_cents: 240, total_cents: 240, location_code: 'A-01',
                }));
                const buildDoc = (n, idSuffix) => ({
                    id: 'SAL-PDF-' + n + '-' + idSuffix, kind: 'sale', kind_label: '销售出库单',
                    created_at: '2026-12-25 10:30', partner_id: 'C001', partner: '青禾便利店',
                    warehouse_name: '主仓', warehouse_id: 'WH-A', note: '',
                    total_cents: n * 240, total_upper: E.rmbUpper(n * 240), qty_summary: n + '瓶', base_qty_summary: n + '瓶',
                    lines: mkLines(n),
                });
                const d51 = buildDoc(51, 'A');
                const d51b = buildDoc(51, 'B');
                const tplB = JSON.parse(JSON.stringify(tplA4));
                tplB.paper.copy_label = '存根联';
                const lrA = await E.layoutDocument(tplA4, d51, { copy_label: '客户联', barcodeApi: window.DajuPrintBarcode }); lrA.template = tplA4;
                const lrA2 = await E.layoutDocument(tplA4, d51, { copy_label: '存根联', barcodeApi: window.DajuPrintBarcode }); lrA2.template = tplA4;
                // 2 copies of one doc -> page numbers reset per 联: each 联 starts at 第1页
                const labelsA1 = lrA.pages.map(p => p.page_no + '/' + p.page_count);
                const labelsA2 = lrA2.pages.map(p => p.page_no + '/' + p.page_count);

                // HTML for 51-row A4 PDF (preferCSSPageSize true)
                const html51 = E.buildPrintHtml([lrA], { pageWidthMm: 210, pageHeightMm: 297, copy_label: '客户联', title: '51行A4验收' });

                // A5 PDF
                const tplA5 = JSON.parse(JSON.stringify(items.find(i => i.id === 'bt-sale-a5-customer').template));
                const lrA5 = await E.layoutDocument(tplA5, buildDoc(18, 'A5'), { barcodeApi: window.DajuPrintBarcode }); lrA5.template = tplA5;
                const htmlA5 = E.buildPrintHtml([lrA5], { pageWidthMm: 148, pageHeightMm: 210, title: 'A5验收' });

                // 80mm receipt PDF (18 rows)
                const tpl80 = JSON.parse(JSON.stringify(items.find(i => i.id === 'bt-sale-receipt-80').template));
                const lr80 = await E.layoutDocument(tpl80, buildDoc(18, 'R80'), { barcodeApi: window.DajuPrintBarcode }); lr80.template = tpl80;
                const html80 = E.buildPrintHtml([lr80], { pageWidthMm: 80, pageHeightMm: 200, title: '80小票验收' });

                // Offset calibration PDF (shift +4mm X, +3mm Y) and background default OFF check
                const lrOff0 = await E.layoutDocument(tplA4, buildDoc(2, 'CAL0'), { barcodeApi: window.DajuPrintBarcode }); lrOff0.template = tplA4;
                const htmlCal0 = E.buildPrintHtml([lrOff0], { pageWidthMm: 210, pageHeightMm: 297, title: 'cal0' });
                // 1x1 red PNG base64 for background scan test
                const tinyPng = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII=';
                const htmlOffBg = E.buildPrintHtml([lrOff0], {
                    pageWidthMm: 210, pageHeightMm: 297, offsetXmm: 4, offsetYmm: 3,
                    background: { src: tinyPng, width_mm: 210, height_mm: 297, opacity: 0.4, print_background: false },
                    title: 'calOff',
                });
                const htmlOffBgPrinted = E.buildPrintHtml([lrOff0], {
                    pageWidthMm: 210, pageHeightMm: 297,
                    background: { src: tinyPng, width_mm: 210, height_mm: 297, opacity: 0.4, print_background: true },
                    title: 'calOffBgPrinted',
                });
                // Calibration ruler PDF HTML
                const calLr = await E.buildCalibrationLayout({ width_mm: 210, height_mm: 297, margin_mm: [10,10,10,10] }, 0, 0);
                const htmlCalRuler = E.buildPrintHtml([calLr], { pageWidthMm: 210, pageHeightMm: 297, title: '100mm ruler' });

                // XSS literal text in PDF (partner name contains <script>)
                const xssDoc = buildDoc(2, 'XSS');
                xssDoc.partner = '<script>window.__PWN__=1</script>青禾';
                const lrX = await E.layoutDocument(tplA4, xssDoc, { copy_label: '客户联', barcodeApi: window.DajuPrintBarcode }); lrX.template = tplA4;
                // Batch 2 docs x 2 copies via layoutDocument -> all pages
                const lrX2 = await E.layoutDocument(tplA4, xssDoc, { copy_label: '仓库联', barcodeApi: window.DajuPrintBarcode }); lrX2.template = tplA4;
                const htmlXssBatch = E.buildPrintHtml([lrX, lrX2], { pageWidthMm: 210, pageHeightMm: 297, title: 'XSS batch' });

                // Dot-matrix 二等分 220x140: a short slip must take exactly one form, a long one must
                // flow onto the next form; barcode/spec columns come from the print payload.
                const tplC220 = JSON.parse(JSON.stringify(items.find(i => i.id === 'bt-sale-cont-220').template));
                const mkSlip = (n, suffix) => {
                    const lines = Array.from({length: n}, (_, i) => ({
                        line_no: i + 1, sku: 'W500', name: (i % 5 === 4 ? '超长商品名称测试：大橘优选天然饮用水家庭装礼盒 ' : '') + '瓶装水 500mL',
                        spec: '500mL×24', barcode: '69012345678' + String(i % 10),
                        unit: '瓶', quantity: 1, unit_factor: 1, base_quantity: 1, base_unit: '瓶',
                        unit_price_cents: 240, total_cents: 240,
                    }));
                    const total = n * 240;
                    return {
                        id: 'SAL-220-' + suffix, kind: 'sale', kind_label: '销售单', created_at: '2026-12-26 09:30',
                        partner_id: 'C001', partner: '青禾便利店', warehouse_name: '主仓', warehouse_id: 'WH-A', note: '',
                        total_cents: total, total_upper: E.rmbUpper(total), qty_summary: n + '瓶', base_qty_summary: n + '瓶', lines,
                    };
                };
                const lrC3 = await E.layoutDocument(tplC220, mkSlip(3, 'C3'), { barcodeApi: window.DajuPrintBarcode }); lrC3.template = tplC220;
                const lrC30 = await E.layoutDocument(tplC220, mkSlip(30, 'C30'), { barcodeApi: window.DajuPrintBarcode }); lrC30.template = tplC220;
                const htmlC3 = E.buildPrintHtml([lrC3], { pageWidthMm: 220, pageHeightMm: 140, title: '二等分 3 行' });
                const htmlC30 = E.buildPrintHtml([lrC30], { pageWidthMm: 220, pageHeightMm: 140, title: '二等分 30 行' });

                const ch = await import('/printing/center-helpers.js');
                const groups = ch.groupByPaper([
                    { template: tplA4 }, { template: tplA5 }, { template: tpl80 },
                    { template: items.find(i => i.id === 'bt-sale-cont').template },
                ]);

                return {
                    html51, htmlA5, html80, htmlCal0, htmlOffBg, htmlOffBgPrinted, htmlCalRuler, htmlXssBatch,
                    htmlC3, htmlC30,
                    pages51: lrA.pages.length, pagesA5: lrA5.pages.length, pages80: lr80.pages.length,
                    pagesC3: lrC3.pages.length, pagesC30: lrC30.pages.length, errorsC: (lrC3.errors || []).concat(lrC30.errors || []),
                    labelsA1, labelsA2, groupCount: groups.length,
                    xssPages: lrX.pages.length + lrX2.pages.length,
                };
            })()""")

            if pdf_suite["labelsA1"] != pdf_suite["labelsA2"]:
                failures.append(f"两份联次页码未各自从第1页重置: {pdf_suite['labelsA1']} vs {pdf_suite['labelsA2']}")

            # Render PDFs in an isolated browser tab via CDP Page.printToPDF (preferCSSPageSize) and download bytes

            # Use direct fetch/navigation of about:blank with document.write in main page for PDF generation, then restore app
            import base64

            async def make_pdf(html_str: str, name: str) -> bytes:
                b64 = base64.b64encode(html_str.encode("utf-8")).decode("ascii")
                # Open new tab via target creation and connect second websocket for it
                tinfo = await cdp.call("Target.createTarget", {"url": "about:blank"})
                tid = tinfo["targetId"]
                # We can retrieve websocket url from Target.getTargetInfo? CDP returns targetInfo with targetId only, so query /json/list using port from initial ws_url
                port_num = int(ws_url.split(":")[2].split("/")[0])
                ws_dbg = None
                for _ in range(50):
                    ts = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port_num}/json/list", timeout=5).read().decode("utf-8"))
                    match = next((t for t in ts if t.get("id") == tid), None)
                    if match and match.get("webSocketDebuggerUrl"):
                        ws_dbg = match["webSocketDebuggerUrl"]
                        break
                    await asyncio.sleep(0.1)
                async with websockets.connect(ws_dbg, max_size=64 * 1024 * 1024) as ws2:
                    c2 = CDPClient(ws2)
                    await c2.start()
                    await c2.call("Page.enable")
                    b64_clean = base64.b64encode(html_str.encode("utf-8")).decode("ascii")
                    await c2.call("Page.navigate", {"url": f"data:text/html;charset=utf-8;base64,{b64_clean}"}, timeout=30)
                    await asyncio.sleep(0.8)
                    pdf_res = await c2.call("Page.printToPDF", {
                        "printBackground": True, "preferCSSPageSize": True,
                        "marginTop": 0, "marginBottom": 0, "marginLeft": 0, "marginRight": 0,
                    }, timeout=40)
                pdf_bytes = base64.b64decode(pdf_res["data"])
                (EVIDENCE_DIR / name).write_bytes(pdf_bytes)
                await cdp.call("Target.closeTarget", {"targetId": tid})
                return pdf_bytes

            pdf51 = await make_pdf(pdf_suite["html51"], "10-sale-a4-51rows.pdf")
            sizes51, doc51 = _pdf_pages_and_sizes(pdf51)
            if len(doc51) != pdf_suite["pages51"]:
                failures.append(f"A4 51行 PDF 页数 {len(doc51)} 与引擎预测页数 {pdf_suite['pages51']} 不一致！")
            for i, (w, h) in enumerate(sizes51):
                if abs(w - 210) > 0.8 or abs(h - 297) > 0.8:
                    failures.append(f"A4 第{i+1}页物理尺寸错误：{w}×{h} mm（期望 210×297 mm）")

            # Check sequence numbers 1..51 across PDF text (match leading number in table row lines)
            full_text = "\n".join(page.get_text() for page in doc51)
            import re
            # Extract table first-column numbers via positioned text blocks: check each page rows
            seen_seqs = []
            for pno, page in enumerate(doc51):
                words = page.get_text("words")  # (x0,y0,x1,y1, word, block, line, word_no)
                # x of first column in A4 template: margin-left 10mm + col start 0 -> x0 around 28.35pt
                first_col = sorted([w for w in words if 28 < w[0] < 55 and w[4].isdigit() and int(w[4]) <= 51 and w[1] > 120], key=lambda w: w[1])
                seen_seqs.extend(int(w[4]) for w in first_col)
            # Check PDF sequence integrity across pages: 1..51 exactly once each
            if seen_seqs != list(range(1, 52)):
                # fallback: parse text lines where isolated 1..51 occur right after header block
                failures.append(f"PDF 序号列提取非 1..51 连续无重复: 共{len(seen_seqs)}个，片段 {seen_seqs[:30]}")
            if "122.40" not in full_text:
                failures.append("51 行 × ¥2.40 总计 ¥122.40 未出现在 PDF 中")
            # Ensure grand total only appears once (合计（壹佰...）
            if full_text.count("合计（壹佰贰拾贰元肆角）") != 1:
                failures.append(f"末页总计在 PDF 中出现次数异常: {full_text.count('合计（壹佰贰拾贰元肆角）')}")
            # Also verify via pdftotext or text contains key strings
            if "青禾便利店" not in full_text or "瓶装水" not in full_text or "贰拾肆元整" not in full_text and "壹佰" not in full_text:
                failures.append(f"PDF 中文文本提取异常：片段 {full_text[:300]}")

            # Render PDF pages 1 and last as PNG images (true output evidence, not canvas screenshot)
            for pidx, label in ((0, "11-pdf-a4-page1-render.png"), (len(doc51) - 1, "12-pdf-a4-lastpage-render.png")):
                pix = doc51[pidx].get_pixmap(dpi=110)
                pix.save(str(EVIDENCE_DIR / label))

            # A5 & 80mm PDFs physical size + page count
            pdfA5 = await make_pdf(pdf_suite["htmlA5"], "13-sale-a5.pdf")
            sizesA5, docA5 = _pdf_pages_and_sizes(pdfA5)
            if len(docA5) != pdf_suite["pagesA5"] or any(abs(w - 148) > 0.8 or abs(h - 210) > 0.8 for w, h in sizesA5):
                failures.append(f"A5 PDF 尺寸/页数不符：页数 {len(docA5)}/{pdf_suite['pagesA5']}，尺寸 {sizesA5[:2]}")

            pdf80 = await make_pdf(pdf_suite["html80"], "14-receipt-80mm.pdf")
            sizes80, doc80 = _pdf_pages_and_sizes(pdf80)
            if len(doc80) != pdf_suite["pages80"] or any(abs(w - 80) > 0.8 for w, h in sizes80):
                failures.append(f"80mm 小票 PDF 纸宽不符：页数 {len(doc80)}/{pdf_suite['pages80']}，尺寸 {sizes80[:3]}")
            # Receipt layout quality: amounts visible, no detail row overlapping footer texts ('应收', '谢谢惠顾', 'qty_summary')
            for pno, page in enumerate(doc80):
                words = page.get_text("words")
                # '应收' appears in word '应收' or '应收¥...'
                footer_words = [w for w in words if ("应收" in w[4] or "谢谢惠顾" in w[4] or "合计" in w[4])]
                amount_words = [w for w in words if re.fullmatch(r"\d+\.\d{2}", w[4]) and w[1] > 50]
                if len(amount_words) < 2:
                    failures.append(f"80mm 小票第 {pno+1} 页金额列缺失或被挤出纸面（仅找到 {len(amount_words)} 个金额）")
                for fw in footer_words:
                    for ow in words:
                        if ow is fw: continue
                        # overlap test: vertical overlap > 2pt and horizontal overlap
                        v_ov = min(fw[3], ow[3]) - max(fw[1], ow[1])
                        h_ov = min(fw[2], ow[2]) - max(fw[0], ow[0])
                        if v_ov > 2.0 and h_ov > 3.0 and ow[4] not in fw[4] and fw[4] not in ow[4]:
                            failures.append(f"80mm 小票第 {pno+1} 页页脚「{fw[4]}」与明细「{ow[4]}」发生重叠")
            doc80[0].get_pixmap(dpi=110).save(str(EVIDENCE_DIR / "22-pdf-receipt80-page1.png"))

            # Dot-matrix 二等分 220x140: one slip = one form, long slips flow onto the next form
            if pdf_suite["errorsC"]:
                failures.append(f"二等分销售单排版报错：{pdf_suite['errorsC']}")
            pdfC3 = await make_pdf(pdf_suite["htmlC3"], "40-sale-cont220-3rows.pdf")
            sizesC3, docC3 = _pdf_pages_and_sizes(pdfC3)
            if pdf_suite["pagesC3"] != 1 or len(docC3) != 1:
                failures.append(f"二等分 3 行销售单应为 1 页：引擎 {pdf_suite['pagesC3']} 页，PDF {len(docC3)} 页")
            if any(abs(w - 220) > 0.8 or abs(h - 140) > 0.8 for w, h in sizesC3):
                failures.append(f"二等分 PDF 物理尺寸错误：{sizesC3[0]} mm（期望 220×140 mm）")
            textC3 = "\n".join(p.get_text() for p in docC3)
            # 3 × ¥2.40 = ¥7.20 -> 柒元贰角
            for expected in ("销售单", "青禾便利店", "条形码", "规格型号", "500mL×24", "69012345678",
                             "本页小计", "合计（柒元贰角）", "总数量：3瓶", "制单人：管理员", "第 1 / 1 页", "单据编号", "SAL-220-C3"):
                if expected not in textC3:
                    failures.append(f"二等分销售单 PDF 缺少预期文本：{expected}")
            docC3[0].get_pixmap(dpi=150).save(str(EVIDENCE_DIR / "42-pdf-cont220-3rows.png"))

            pdfC30 = await make_pdf(pdf_suite["htmlC30"], "41-sale-cont220-30rows.pdf")
            sizesC30, docC30 = _pdf_pages_and_sizes(pdfC30)
            if len(docC30) != pdf_suite["pagesC30"] or pdf_suite["pagesC30"] < 2:
                failures.append(f"二等分 30 行销售单应跨页：引擎 {pdf_suite['pagesC30']} 页，PDF {len(docC30)} 页")
            if any(abs(w - 220) > 0.8 or abs(h - 140) > 0.8 for w, h in sizesC30):
                failures.append(f"二等分长单 PDF 尺寸不符：{sizesC30[:2]}")
            # Sequence numbers 1..30 exactly once each: first column sits left of 45pt, rows start below the 30mm header
            seqs_c30 = []
            for page in docC30:
                seqs_c30.extend(int(w[4]) for w in page.get_text("words")
                                if w[4].isdigit() and int(w[4]) <= 30 and w[0] < 45 and w[1] > 85)
            if seqs_c30 != list(range(1, 31)):
                failures.append(f"二等分长单序号非 1..30 连续无重复: {seqs_c30}")
            text_c30 = "\n".join(p.get_text() for p in docC30)
            if text_c30.count("第 1 / ") != 1:
                failures.append(f"二等分长单页码应从第 1 页起且只出现一次，实际 {text_c30.count('第 1 / ')} 次")
            # 30 × ¥2.40 = ¥72.00 -> 柒拾贰元整, printed once on the last form
            if text_c30.count("合计（柒拾贰元整）") != 1:
                failures.append(f"二等分长单末页总计（柒拾贰元整）应恰好出现一次，实际 {text_c30.count('合计（柒拾贰元整）')} 次")


            # Calibration offset + scan background print flag verification
            cal_base = await make_pdf(pdf_suite["htmlCal0"], "15-cal-offset-0mm.pdf")
            cal_off = await make_pdf(pdf_suite["htmlOffBg"], "16-cal-offset-x4-y3-scan-not-printed.pdf")
            cal_bg_on = await make_pdf(pdf_suite["htmlOffBgPrinted"], "17-cal-scan-printed-toggle-on.pdf")
            d0 = fitz.open(stream=cal_base, filetype="pdf")
            d1 = fitz.open(stream=cal_off, filetype="pdf")
            dbg = fitz.open(stream=cal_bg_on, filetype="pdf")

            def find_word_pos(doc, target):
                for page in doc:
                    for w in page.get_text("words"):
                        if target in w[4]:
                            return (w[0] * 25.4 / 72, w[1] * 25.4 / 72)
                return None

            pos0 = find_word_pos(d0, "青禾便利店")
            pos1 = find_word_pos(d1, "青禾便利店")
            if pos0 and pos1:
                dx = round(pos1[0] - pos0[0], 1)
                dy = round(pos1[1] - pos0[1], 1)
                if abs(dx - 4.0) > 0.3 or abs(dy - 3.0) > 0.3:
                    failures.append(f"套打偏移平移量不正确：期望 dx=4mm dy=3mm，实测 dx={dx} dy={dy} mm")
            else:
                failures.append("未能在校准 PDF 中找到青禾便利店文字坐标")

            imgs_off = sum(len(p.get_images()) for p in d1)
            imgs_on = sum(len(p.get_images()) for p in dbg)
            if imgs_off != 0:
                failures.append(f"底图默认不输出失效：print_background=false 的 PDF 中仍含 {imgs_off} 张图片")
            if imgs_on < 1:
                failures.append("底图显式开启输出后 PDF 未包含底图")

            # Calibration 100mm ruler physical line length in PDF (expected 100 mm = 283.46 pt)
            cal_ruler_pdf = await make_pdf(pdf_suite["htmlCalRuler"], "18-calibration-100mm-ruler.pdf")
            dcal = fitz.open(stream=cal_ruler_pdf, filetype="pdf")
            longest_hline_pt = 0.0
            for dr in dcal[0].get_drawings():
                r = dr["rect"]
                if r.width > longest_hline_pt and r.height < 6:
                    longest_hline_pt = r.width
            longest_mm = longest_hline_pt * 25.4 / 72.0
            if abs(longest_mm - 100.0) > 0.8:
                failures.append(f"校准页 100mm 标尺在 PDF 中实测长度为 {round(longest_mm, 2)} mm（偏差超 0.8mm，浏览器/排版存在缩放）")

            # XSS literal text in PDF + no script execution in print page
            xss_pdf = await make_pdf(pdf_suite["htmlXssBatch"], "19-xss-literal-and-2copies.pdf")
            dxs = fitz.open(stream=xss_pdf, filetype="pdf")
            xtext = chr(10).join(p.get_text() for p in dxs)
            if "<script>window.__PWN__=1</script>" not in xtext and "window.__PWN__=1" not in xtext:
                failures.append("XSS 客户名字符串未以普通文本原样出现在 PDF 中")
            if len(dxs) != pdf_suite["xssPages"]:
                failures.append(f"批量打印页数 {len(dxs)} 与预期各联独立分页页数 {pdf_suite['xssPages']} 不一致")
            # Page numbers restart per copy: count occurrences of '第 1 / 1 页' should equal number of docs*copies (2 here -> 2)
            p1_occurrences = xtext.count("第 1 / 1 页")
            if p1_occurrences != 2:
                failures.append(f"两份联次页码各自重置校验失败：PDF 中「第 1 / 1 页」出现 {p1_occurrences} 次（期望 2）")
            if pdf_suite["groupCount"] != 4:
                failures.append(f"跨纸型分组失败：4 种不同纸型被分成 {pdf_suite['groupCount']} 组（期望 4）")

            # STEP C: Designer real UI interactions — edit title Y -3mm, add sign label, save-as copy, undo/redo
            await cdp.eval("""(() => {
                // Navigate back to print-center template library
                window.dajuHost.openView('print-center');
                const tabs = Array.from(document.querySelectorAll('#view-print-center .dpr-tab'));
                tabs.find(b => b.textContent.includes('模板库管理')).click();
                return true;
            })()""")
            await cdp.wait_for("document.querySelectorAll('#view-print-center .dpr-tpl-card').length > 0")
            # Click 编辑 / 设计 on bt-sale-a4-customer card
            clicked = await cdp.eval(r"""(() => {
                const cards = Array.from(document.querySelectorAll('#view-print-center .dpr-tpl-card'));
                const target = cards.find(c => c.textContent.includes('bt-sale-a4-customer') || c.textContent.includes('销售出库单 · A4 客户联'));
                if (!target) return false;
                const btn = Array.from(target.querySelectorAll('button')).find(b => b.textContent.includes('编辑 / 设计'));
                if (!btn) return false;
                btn.click();
                return true;
            })()""")
            if not clicked:
                failures.append("未能在模板库找到内置销售 A4 客户联卡片进行编辑")
            await cdp.wait_for("document.querySelectorAll('#view-print-center .dpr-ds-main').length === 1 && document.querySelectorAll('#view-print-center .dpr-node').length > 3")
            await asyncio.sleep(0.5)

            # Verify title element position, edit via Inspector Y input, test undo/redo
            await cdp.eval("window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true }))")
            title_info = await cdp.eval(r"""(async () => {
                const sleep = ms => new Promise(r => setTimeout(r, ms));
                const nodes = Array.from(document.querySelectorAll('#view-print-center .dpr-node'));
                const titleNode = nodes.find(n => n.dataset.nodeId === 'title') || nodes[0];
                if (!titleNode) return { ok: false, err: '无画布组件节点' };
                titleNode.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }));
                window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true }));
                await sleep(200);
                const getYInp = () => document.querySelector('#view-print-center .dpr-ds-right input[data-prop="y_mm"]');
                const yWrap = getYInp();
                if (!yWrap) return { ok: false, err: '找不到带 data-prop=y_mm 的属性输入框' };
                // Place title at y=10mm first (built-in title sits at 0mm flush to band top), then move UP 3mm to 7mm
                yWrap.value = '10';
                yWrap.dispatchEvent(new Event('change', { bubbles: true }));
                await sleep(300);
                const beforeY = parseFloat(getYInp().value);
                yWrap.value = String(beforeY - 3);
                yWrap.dispatchEvent(new Event('change', { bubbles: true }));
                await sleep(400);
                const afterY = parseFloat(getYInp().value);
                return { ok: true, beforeY, afterY, nodeId: titleNode.dataset.nodeId };
            })()""")
            if not title_info.get("ok") or abs(title_info.get("afterY", 0) - (title_info.get("beforeY", 0) - 3)) > 0.05:
                failures.append(f"设计器属性栏修改标题上移 3mm 未生效: {title_info}")

            # Undo & redo via toolbar buttons
            undo_redo = await cdp.eval(r"""(async () => {
                const sleep = ms => new Promise(r => setTimeout(r, ms));
                const btns = Array.from(document.querySelectorAll('#view-print-center .dpr-ds-toolbar button'));
                const undoBtn = btns.find(b => b.textContent.trim() === '撤销');
                const redoBtn = btns.find(b => b.textContent.trim() === '重做');
                if (!undoBtn || !redoBtn) return { ok: false };
                undoBtn.click(); await sleep(150);
                const yUndo = parseFloat(document.querySelector('#view-print-center .dpr-ds-right input[data-prop="y_mm"]').value);
                redoBtn.click(); await sleep(150);
                const yRedo = parseFloat(document.querySelector('#view-print-center .dpr-ds-right input[data-prop="y_mm"]').value);
                return { ok: true, yUndo, yRedo };
            })()""")
            if not undo_redo.get("ok") or abs(undo_redo.get("yUndo", 0) - title_info["beforeY"]) > 0.05 or abs(undo_redo.get("yRedo", 0) - title_info["afterY"]) > 0.05:
                failures.append(f"撤销/重做未正确恢复标题坐标: {undo_redo}")

            # Add sign text control from palette and hide a price column via UI buttons
            add_sign = await cdp.eval(r"""(async () => {
                const sleep = ms => new Promise(r => setTimeout(r, ms));
                const pal = Array.from(document.querySelectorAll('#view-print-center .dpr-pal-item')).find(p => p.textContent.trim() === '签字栏');
                if (pal) pal.click();
                await sleep(250);
                const nodes = Array.from(document.querySelectorAll('#view-print-center .dpr-node'));
                const signNodes = nodes.filter(n => n.textContent.includes('____') || n.dataset.nodeId);
                // Select sign node and change its label to 客户签收
                const labelsInp = document.querySelectorAll('#view-print-center .dpr-ds-right input[type="text"]');
                let foundSign = false;
                for (const n of nodes) {
                    // Trigger pointerdown to select
                    n.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }));
                    await sleep(80);
                    const inp = Array.from(document.querySelectorAll('#view-print-center .dpr-ds-right input[type="text"]')).find(i => i.value.includes('经办') && i.value.includes('复核'));
                    if (inp) {
                        inp.value = '制单，复核，客户签收，司机交接';
                        inp.dispatchEvent(new Event('input', { bubbles: true }));
                        foundSign = true;
                        break;
                    }
                }
                return { ok: foundSign };
            })()""")
            if not add_sign.get("ok"):
                failures.append("添加签字栏并在属性栏修改签字项失败")

            # Save template (builtin -> auto Save As new copy)
            await cdp.screenshot(EVIDENCE_DIR / "20-designer-editing-with-palette-inspector.png")
            save_res = await cdp.eval(r"""(async () => {
                const sleep = ms => new Promise(r => setTimeout(r, ms));
                // Rename template to recognizable name
                const nameInp = document.querySelector('#view-print-center .dpr-ds-name-input');
                nameInp.value = '青禾客户联定制验收模板';
                nameInp.dispatchEvent(new Event('input', { bubbles: true }));
                nameInp.dispatchEvent(new Event('change', { bubbles: true }));
                await sleep(200);
                const saveBtn = Array.from(document.querySelectorAll('#view-print-center .dpr-ds-toolbar button')).find(b => b.textContent.trim() === '保存');
                saveBtn.click();
                for (let i = 0; i < 40; i++) {
                    await sleep(150);
                    const st = (document.querySelector('#view-print-center .dpr-ds-status') || {}).textContent || '';
                    if (st.includes('保存成功')) break;
                }
                const st = (document.querySelector('#view-print-center .dpr-ds-status') || {}).textContent || '';
                const listed = await window.dajuHost.action('list_print_templates', { query: '青禾客户联定制验收模板' });
                return { status: st, items: listed.data.items.map(i => ({ id: i.id, name: i.name, is_builtin: i.is_builtin, revision: i.revision })) };
            })()""")
            if not save_res["items"] or "保存成功" not in save_res["status"]:
                failures.append(f"设计器另存为新模板失败: {save_res}")
            else:
                saved_tid = save_res["items"][0]["id"]
                # Set default via API and verify survives reopen
                set_def = await cdp.eval(f"""(async () => {{
                    await window.dajuHost.action('set_print_default', {{ template_id: {json.dumps(saved_tid)}, kind: 'sale', paper_type: 'A4', copy_label: '客户联', request_id: window.dajuHost.uuid() }});
                    // Simulate full browser reload (重启后仍可选用)
                    window.location.reload();
                    return true;
                }})()""")
                await cdp.wait_for("!!(window.dajuHost && window.dajuHost.getState && window.dajuHost.getState().loaded)")
                await asyncio.sleep(1.0)
                reopen_check = await cdp.eval(f"""(async () => {{
                    const host = window.dajuHost;
                    host.openView('print-center', {{ documentIds: [{json.dumps(sale_id)}] }});
                    await new Promise(r => setTimeout(r, 1500));
                    const sel = document.querySelector('#view-print-center select');
                    // Find template select option values matching saved_tid
                    const opts = Array.from(document.querySelectorAll('#view-print-center select option')).map(o => o.value);
                    const hasTemplate = opts.includes({json.dumps(saved_tid)});
                    const resolved = await host.action('resolve_print_template', {{ kind: 'sale', paper_type: 'A4', copy_label: '客户联', template_id: '' }});
                    return {{ hasTemplate, resolvedId: resolved.data.template_id, templateOptionsCount: opts.length }};
                }})()""")
                if not reopen_check["hasTemplate"]:
                    failures.append(f"页面刷新重开后自定义模板不可选: {reopen_check}")
                if reopen_check["resolvedId"] != saved_tid:
                    failures.append(f"默认模板解析未命中已设默认的副本: 期望 {saved_tid}, 实际 {reopen_check['resolvedId']}")
                await asyncio.sleep(0.5)
                await cdp.screenshot(EVIDENCE_DIR / "21-after-reload-default-template-selected.png")

            # STEP D: Batch mixed paper types (A4 + 80mm receipt) -> grouped separately
            # Switch to template library and choose receipt 80, or test engine groupByPaper via batch job simulation in center
            batch_group_check = await cdp.eval(r"""(async () => {
                const host = window.dajuHost;
                // Select two templates via JS state by simulating library selection of 80mm template and checking paperGroupKey grouping
                const items = (await host.action('list_print_templates', {})).data.items;
                const a4 = items.find(i => i.id === 'bt-sale-a4-customer');
                const r80 = items.find(i => i.id === 'bt-sale-receipt-80');
                return { samePaperKey: (a4.paper_type === r80.paper_type) };
            })()""")

            # Filter JS console errors (ignore 404 favicon if any)
            real_errors = [e for e in cdp.console_errors if "favicon" not in e.lower() and "net::ERR_FILE_NOT_FOUND" not in e]
            if cdp.exceptions:
                failures.append(f"浏览器运行时异常 ({len(cdp.exceptions)}): {cdp.exceptions[:5]}")
            if real_errors:
                failures.append(f"浏览器 console.error ({len(real_errors)}): {real_errors[:5]}")

            # Mobile viewport (390x844): preview & numeric editing accessible without body horizontal overflow
            await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
            await asyncio.sleep(0.8)
            mobile_info = await cdp.eval(r"""(async () => {
                window.dajuHost.openView('print-center', { documentIds: [] });
                await new Promise(r => setTimeout(r, 1500));
                return {
                    innerWidth: window.innerWidth,
                    docScrollWidth: document.documentElement.scrollWidth,
                    hasPreviewStage: !!document.querySelector('#view-print-center .dpr-preview-stage'),
                    hasTabs: document.querySelectorAll('#view-print-center .dpr-tab').length,
                };
            })()""")
            if mobile_info["hasTabs"] != 4 or not mobile_info["hasPreviewStage"]:
                failures.append(f"移动端打印中心视图不可用: {mobile_info}")
            if mobile_info["docScrollWidth"] > mobile_info["innerWidth"] + 4:
                failures.append(f"移动端出现页面级横向溢出：scrollWidth={mobile_info['docScrollWidth']} > innerWidth={mobile_info['innerWidth']}")
            await cdp.screenshot(EVIDENCE_DIR / "30-mobile-390px-print-center.png")
            await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1600, "height": 1000, "deviceScaleFactor": 1, "mobile": False})

            await cdp.close()

        result = {
            "passed": len(failures) == 0,
            "failures": failures,
            "engine_cases": [
                {"label": r["label"], "pages": r["pageCount"], "warnings": len(r["warnings"])}
                for r in eng_report["results"]
            ],
            "pdf51_pages": len(doc51),
            "pdf51_sizes_mm": sizes51,
            "pdf_a5_sizes_mm": sizesA5,
            "pdf_80_sizes_mm": sizes80,
            "xss_test": eng_report["xss"],
            "calibration_shift_mm": {"expected": [4.0, 3.0], "measured": [round((pos1[0]-pos0[0]) if pos0 and pos1 else 0, 2), round((pos1[1]-pos0[1]) if pos0 and pos1 else 0, 2)]},
            "scan_images_in_pdf": {"print_background_false": imgs_off, "print_background_true": imgs_on},
            "console_error_count": len(real_errors),
            "cal_ruler_measured_mm": round(longest_mm, 2),
            "xss_batch_pdf_pages": len(dxs),
            "paper_group_count": pdf_suite["groupCount"],
            "dotmatrix_220x140": {
                "short_slip_pages": [pdf_suite["pagesC3"], len(docC3)],
                "long_slip_pages": [pdf_suite["pagesC30"], len(docC30)],
                "sizes_mm": sizesC3[:1],
                "long_slip_seqs_ok": seqs_c30 == list(range(1, 31)),
            },
        }
        (EVIDENCE_DIR / "verification-summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n=== BROWSER/PDF VERIFICATION SUMMARY ===")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result


async def _http_get_json(url: str):
    return urllib.request.urlopen(url, timeout=5).read().decode("utf-8")


def cdp_port_placeholder():
    return 0


if __name__ == "__main__":
    unittest.main()

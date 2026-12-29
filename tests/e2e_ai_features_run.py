"""AI 语音输入、图片识别开单、AI 经营分析的浏览器 E2E（临时账本 + fetch 模拟，不联络真实模型）。

运行：py -3 -X utf8 tests/e2e_ai_features_run.py
"""
import asyncio
import base64
import json
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import websockets  # noqa: E402

from inventory.service import InventoryService  # noqa: E402
from server import create_server  # noqa: E402
from tests.test_print_browser import CDPClient  # noqa: E402
from tests.e2e_finance_reports_run import launch_edge  # noqa: E402
try:
    from http_auth import browser_login, setup_admin
except ImportError:
    from tests.http_auth import browser_login, setup_admin

OUT = ROOT / "review" / "ai-features-e2e"
OUT.mkdir(parents=True, exist_ok=True)


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png", "fromSurface": True}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


def seed(db):
    svc = InventoryService(db)
    def run(name, args):
        res = svc.execute(name, args, source="web")
        assert res.get("ok"), (name, res)
        return res["data"]
    run("create_product", {"sku": "ORANGE-001", "name": "脐橙", "unit": "箱", "low_stock": 5, "purchase_price_cents": 5000, "sale_price_cents": 6500, "request_id": "p"})
    cust = run("save_partner", {"kind": "customer", "name": "青禾便利店", "request_id": "c"})
    run("purchase", {"sku": "ORANGE-001", "unit": "箱", "quantity": 20, "unit_price_cents": 5000, "request_id": "pu"})
    return cust


async def main():
    tmp = tempfile.TemporaryDirectory()
    base_dir = Path(tmp.name)
    db = str(base_dir / "e2e.sqlite3")
    seed(db)
    # 配置一个模拟模型，使 AI 面板处于可用状态（真实请求被页面 fetch 模拟拦截）
    (base_dir / "ai_config.json").write_text(json.dumps({
        "base_url": "https://api.example.com/v1", "api_key": "sk-test", "model": "gpt-4o", "mode": "read",
    }), encoding="utf-8")
    httpd = create_server(db, host="127.0.0.1", port=0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/"
    cookie = setup_admin(base)
    proc, page_ws = launch_edge(1440, 900)
    try:
        async with websockets.connect(page_ws, max_size=50 * 1024 * 1024) as ws:
            cdp = CDPClient(ws)
            await cdp.start()
            await cdp.call("Page.enable")
            await cdp.call("Runtime.enable")
            await cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": r"""
                (function(){
                  window.confirm = () => true; window.prompt = () => "";
                  class FakeSR {
                    start(){ window.__sr = this; setTimeout(() => {
                      const r = [{ transcript: '帮我查一下库存' }]; r.isFinal = true;
                      if (this.onresult) this.onresult({ resultIndex: 0, results: [r] });
                      setTimeout(() => { if (this.onend) this.onend(); }, 30);
                    }, 60); }
                    stop(){ if (this.onend) this.onend(); }
                  }
                  window.SpeechRecognition = FakeSR; window.webkitSpeechRecognition = FakeSR;
                })();
            """})
            await browser_login(cdp, base, cookie)
            await cdp.call("Page.navigate", {"url": base + "#/overview"})
            await cdp.wait_for("!!window.dajuHost && !!document.querySelector('#view-overview .metric-card:not(.skeleton-box)')", timeout=25)

            # 1) 语音输入
            await cdp.eval("document.getElementById('topAiBtn').click(); true")
            await cdp.wait_for("!document.getElementById('aiInput').disabled", timeout=10)
            await cdp.wait_for("!document.getElementById('aiVoiceBtn').disabled", timeout=10)
            assert await cdp.eval("!!document.getElementById('aiVoiceBtn')")
            await cdp.eval("document.getElementById('aiVoiceBtn').click(); true")
            await cdp.wait_for("document.getElementById('aiInput').value.includes('帮我查一下库存')", timeout=10)
            await cdp.wait_for("document.getElementById('aiVoiceLabel').textContent === '语音'", timeout=10)
            voice_val = await cdp.eval("document.getElementById('aiInput').value")
            print("voice input:", voice_val)
            assert voice_val == '帮我查一下库存', voice_val
            chip = await cdp.eval("Array.from(document.querySelectorAll('#aiSuggestions .suggestion-chip')).some(b => b.textContent.trim() === '经营分析')")
            assert chip, '经营分析 suggestion chip missing'
            await shot(cdp, "01-voice-input.png")

            # 2) 图片识别开单（页面 fetch 模拟识别结果，不调用真实模型）
            await cdp.eval("""(() => {
                const of = window.fetch;
                window.fetch = function(url, opts) {
                    if (String(url).includes('/api/ai/ocr_order')) {
                        const data = { ok: true, data: {
                            kind: 'sale', partner: '青禾便利店', note: '送货单 001', model: 'mock-vision',
                            warnings: ['部分商品未匹配到档案，请在预览中手动选择商品'],
                            items: [
                                { raw_name: '脐橙', raw_sku: '', raw_unit: '箱', quantity: 2, unit_price_yuan: 65, matched_sku: 'ORANGE-001', matched_name: '脐橙', matched_unit: '箱', match_type: 'exact_name',
                                  candidates: [{ sku: 'ORANGE-001', name: '脐橙', unit: '箱', sale_price_cents: 6500, purchase_price_cents: 5000 }] },
                                { raw_name: '未知商品', raw_sku: '', raw_unit: '件', quantity: 1, unit_price_yuan: null, matched_sku: null, match_type: '', candidates: [] }
                            ]
                        }};
                        return Promise.resolve(new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } }));
                    }
                    return of.apply(this, arguments);
                };
                return true;
            })()""")
            await cdp.eval("document.querySelector('[data-action=\"toggle-new-menu\"]').click(); document.getElementById('ocrOrderEntry').click(); true")
            await cdp.wait_for("!!document.getElementById('ocrModal')", timeout=10)
            await cdp.wait_for("!!document.getElementById('ocrFileInput')", timeout=10)
            # 通过 canvas 生成一张测试图片并触发 file input change
            await cdp.eval("""(async () => {
                const c = document.createElement('canvas'); c.width = 80; c.height = 60;
                const ctx = c.getContext('2d'); ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, 80, 60);
                ctx.fillStyle = '#333'; ctx.fillRect(10, 10, 60, 8);
                const blob = await new Promise((res) => c.toBlob(res, 'image/png'));
                const file = new File([blob], 'order.png', { type: 'image/png' });
                const dt = new DataTransfer(); dt.items.add(file);
                const inp = document.getElementById('ocrFileInput');
                inp.files = dt.files; inp.dispatchEvent(new Event('change', { bubbles: true }));
                return true;
            })()""")
            await cdp.wait_for("!!document.querySelector('#ocrModal .ocr-preview')", timeout=10)
            await cdp.wait_for("Array.from(document.querySelectorAll('#ocrModal .ocr-foot button')).some(b => b.textContent.trim() === '开始识别' && !b.disabled)", timeout=10)
            await cdp.eval("Array.from(document.querySelectorAll('#ocrModal .ocr-foot button')).find(b => b.textContent.trim() === '开始识别').click(); true")
            await cdp.wait_for("document.querySelectorAll('#ocrModal .ocr-table tbody tr').length === 2", timeout=15)
            await cdp.wait_for("document.getElementById('ocrModal').textContent.includes('ORANGE-001')", timeout=10)
            rows = await cdp.eval("Array.from(document.querySelectorAll('#ocrModal .ocr-table tbody tr')).map(tr => tr.querySelector('select').value)")
            print("ocr rows selects:", rows)
            assert rows == ['ORANGE-001', ''], rows
            await shot(cdp, "02-ocr-preview.png")
            await cdp.eval("Array.from(document.querySelectorAll('#ocrModal .ocr-foot button')).find(b => b.textContent.trim() === '带入开单').click(); true")
            await cdp.wait_for("!document.getElementById('ocrModal')", timeout=10)
            await cdp.wait_for("!!document.querySelector('#view-doc-workspace.dw-page') && !document.getElementById('view-doc-workspace').hidden", timeout=20)
            await cdp.wait_for("document.querySelector('#view-doc-workspace').textContent.includes('脐橙')", timeout=15)
            await shot(cdp, "03-ocr-workspace.png")
            print("OCR prefill workspace: OK")

            # 3) 报表中心 AI 经营分析（fetch 模拟报告）
            await cdp.eval("""(() => {
                const of = window.fetch;
                window.fetch = function(url, opts) {
                    if (String(url).includes('/api/ai/analyze')) {
                        const data = { ok: true, data: { report: '【经营概览】\\n本期间销售净额 ¥195.00，毛利 ¥45.00。\\n【销售分析】\\n脐橙销量稳定。\\n【风险与建议】\\n关注低库存商品，及时补货。', date_from: '2026-12-01', date_to: '2026-12-29', model: 'mock-analyst', generated_at: '2026-12-29T10:00:00+08:00' } };
                        return Promise.resolve(new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } }));
                    }
                    return of.apply(this, arguments);
                };
                return true;
            })()""")
            await cdp.eval("location.hash = '#/reports'; true")
            await cdp.wait_for("!!document.querySelector('#view-reports .rep-metrics')", timeout=25)
            await cdp.wait_for("Array.from(document.querySelectorAll('#view-reports button')).some(b => b.textContent.trim() === 'AI 经营分析')", timeout=10)
            await cdp.eval("Array.from(document.querySelectorAll('#view-reports button')).find(b => b.textContent.trim() === 'AI 经营分析').click(); true")
            await cdp.wait_for("!!document.querySelector('.rep-ai-modal')", timeout=10)
            await cdp.wait_for("!!document.querySelector('.rep-ai-report') && document.querySelector('.rep-ai-report').textContent.includes('测试') === false && document.querySelector('.rep-ai-report').textContent.includes('经营概览')", timeout=15)
            report = await cdp.eval("document.querySelector('.rep-ai-report').textContent")
            print("analysis modal:", report[:40].replace('\n', ' '))
            assert '毛利' in report and '风险与建议' in report
            await shot(cdp, "04-ai-analysis.png")
            await cdp.eval("document.querySelector('.rep-ai-close').click(); true")
            await cdp.wait_for("!document.querySelector('.rep-ai-modal')", timeout=10)

            console_errors = [e for e in cdp.console_errors if 'favicon' not in str(e)]
            if console_errors:
                print("CONSOLE ERRORS:", console_errors)
            assert not console_errors, console_errors
            print("E2E AI features: OK")
    finally:
        proc.terminate()
        httpd.shutdown()
        httpd.server_close()
        tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

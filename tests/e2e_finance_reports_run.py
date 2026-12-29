"""收付款与报表中心页面端到端冒烟（无头 Edge + 临时账本）。

运行：py -3 -X utf8 tests/e2e_finance_reports_run.py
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
import websockets  # noqa: E402

from inventory.service import InventoryService  # noqa: E402
from server import create_server  # noqa: E402
from tests.test_print_browser import CDPClient, EDGE_CANDIDATES  # noqa: E402
try:
    from http_auth import browser_login, setup_admin
except ImportError:
    from tests.http_auth import browser_login, setup_admin

OUT = ROOT / "review" / "finance-reports-e2e"
OUT.mkdir(parents=True, exist_ok=True)


def seed(db_path):
    svc = InventoryService(db_path)
    def run(name, args):
        res = svc.execute(name, args, source="web")
        assert res.get("ok"), (name, res)
        return res["data"]
    run("create_product", {"sku": "ORANGE-001", "name": "脐橙", "unit": "箱", "purchase_price_cents": 5000, "sale_price_cents": 6500, "request_id": "e-p"})
    run("save_product_unit", {"sku": "ORANGE-001", "unit": "提", "unit_factor": 2, "request_id": "e-u"})
    cust = run("save_partner", {"kind": "customer", "name": "青禾便利店", "request_id": "e-c"})
    supp = run("save_partner", {"kind": "supplier", "name": "橙园批发", "request_id": "e-s"})
    run("purchase", {"sku": "ORANGE-001", "unit": "箱", "quantity": 20, "unit_price_cents": 5000, "partner_id": supp["id"], "request_id": "e-pu1"})
    sale = run("sale", {"sku": "ORANGE-001", "unit": "箱", "quantity": 3, "unit_price_cents": 6500, "partner_id": cust["id"], "request_id": "e-sa1"})
    return {"cust": cust, "supp": supp, "sale": sale}


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png", "fromSurface": True}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


def launch_edge(width, height):
    edge = next(p for p in EDGE_CANDIDATES if p.exists())
    user_dir = tempfile.mkdtemp(prefix="edge-fin-rep-e2e-")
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


async def main():
    tmp = tempfile.TemporaryDirectory()
    db = str(Path(tmp.name) / "e2e.sqlite3")
    seed(db)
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
            await cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": "window.confirm = () => true; window.prompt = () => 'e2e';"})
            await browser_login(cdp, base, cookie)
            await cdp.call("Page.navigate", {"url": base + "#/finance"})
            await cdp.wait_for("!!window.dajuHost && !!document.querySelector('#view-finance .fin-metrics')", timeout=25)
            await cdp.wait_for("document.querySelectorAll('#view-finance .fin-metric').length === 4", timeout=10)
            await cdp.wait_for("document.querySelectorAll('#view-finance .fin-metric .v')[0].textContent === '¥195.00'", timeout=15)
            await cdp.wait_for("document.querySelector('#view-finance .fin-empty') !== null || document.querySelector('#view-finance .fin-table tbody') !== null", timeout=15)
            title = await cdp.eval("document.querySelector('#view-finance .page-title').textContent")
            assert title == '收付款', title
            metrics = await cdp.eval("Array.from(document.querySelectorAll('#view-finance .fin-metric .v')).map(e => e.textContent)")
            print("finance metrics:", metrics)
            assert metrics[0] == '¥195.00', metrics
            await shot(cdp, "01-finance-list.png")

            # 登记收款：打开弹窗
            await cdp.eval("Array.from(document.querySelectorAll('#view-finance button')).find(b => b.textContent.trim() === '登记收款').click(); true")
            await cdp.wait_for("!!document.querySelector('.fin-modal')", timeout=10)
            await cdp.wait_for("document.querySelector('.fin-modal select') && document.querySelector('.fin-modal select').value !== ''", timeout=10)
            await cdp.wait_for("document.querySelector('.fin-alloc-table') !== null", timeout=10)
            # 填金额 100，勾选单据自动核销
            await cdp.eval("""(() => {
                const inp = document.querySelector('.fin-modal input[inputmode="decimal"]');
                inp.value = '100';
                inp.dispatchEvent(new Event('input', { bubbles: true }));
                const cb = document.querySelector('.fin-alloc-table input[type="checkbox"]');
                if (cb && !cb.checked) cb.click();
                const allocInp = document.querySelector('.fin-alloc-table input[type="text"]');
                if (allocInp && !allocInp.disabled) {
                    allocInp.value = '100';
                    allocInp.dispatchEvent(new Event('input', { bubbles: true }));
                }
                return true;
            })()""")
            await asyncio.sleep(0.3)
            await shot(cdp, "02-finance-modal.png")
            # 保存
            await cdp.eval("Array.from(document.querySelectorAll('.fin-modal-foot button')).find(b => b.textContent.includes('保存')).click(); true")
            await cdp.wait_for("!document.querySelector('.fin-modal')", timeout=15)
            await cdp.wait_for("Array.from(document.querySelectorAll('#view-finance .fin-table tbody tr')).some(tr => tr.textContent.includes('SK'))", timeout=15)
            metrics2 = await cdp.eval("Array.from(document.querySelectorAll('#view-finance .fin-metric .v')).map(e => e.textContent)")
            print("finance metrics after receipt:", metrics2)
            assert metrics2[0] == '¥95.00', metrics2

            # 客户应收页签 → 打开对账抽屉
            await cdp.eval("Array.from(document.querySelectorAll('#view-finance .segmented button')).find(b => b.textContent.includes('客户应收')).click(); true")
            await cdp.wait_for("document.querySelector('#view-finance .fin-table tbody tr.clickable') !== null", timeout=10)
            await cdp.eval("document.querySelector('#view-finance .fin-table tbody tr.clickable').click(); true")
            await cdp.wait_for("!!document.querySelector('.fin-drawer')", timeout=10)
            await cdp.wait_for("document.querySelectorAll('.fin-drawer .fin-alloc-table tbody tr').length > 0", timeout=10)
            await shot(cdp, "03-finance-statement.png")
            await cdp.eval("document.querySelector('.fin-drawer .fin-close').click(); true")
            await cdp.wait_for("!document.querySelector('.fin-drawer')", timeout=10)

            # 报表中心
            await cdp.eval("location.hash = '#/reports'; true")
            await cdp.wait_for("document.querySelector('#view-reports .rep-metrics') !== null", timeout=25)
            await cdp.wait_for("document.querySelector('#view-reports .rep-table tbody') !== null", timeout=15)
            mt = await cdp.eval("Array.from(document.querySelectorAll('#view-reports .rep-metric .v')).map(e => e.textContent)")
            print("report sales metrics:", mt)
            assert mt[0] == '¥195.00', mt
            await shot(cdp, "04-reports-sales.png")

            # 切毛利报表
            await cdp.eval("Array.from(document.querySelectorAll('#view-reports .segmented button')).find(b => b.textContent.trim() === '毛利报表').click(); true")
            await cdp.wait_for("Array.from(document.querySelectorAll('#view-reports .rep-table tbody tr')).some(tr => tr.textContent.includes('ORANGE-001'))", timeout=15)
            profit = await cdp.eval("Array.from(document.querySelectorAll('#view-reports .rep-table tbody tr')[0].querySelectorAll('td')).map(td => td.textContent)")
            print("profit row:", profit)
            assert '¥45.00' in profit, profit
            await shot(cdp, "05-reports-profit.png")

            # 切库存货值
            await cdp.eval("Array.from(document.querySelectorAll('#view-reports .segmented button')).find(b => b.textContent.trim() === '库存货值').click(); true")
            await cdp.wait_for("Array.from(document.querySelectorAll('#view-reports .rep-table tbody tr')).some(tr => tr.textContent.includes('ORANGE-001'))", timeout=15)
            inv = await cdp.eval("Array.from(document.querySelectorAll('#view-reports .rep-table tbody tr')[0].querySelectorAll('td')).map(td => td.textContent)")
            print("inventory row:", inv)
            assert '¥850.00' in inv, inv
            await shot(cdp, "06-reports-inventory.png")

            # 切进销存汇总
            await cdp.eval("Array.from(document.querySelectorAll('#view-reports .segmented button')).find(b => b.textContent.trim() === '进销存汇总').click(); true")
            await cdp.wait_for("Array.from(document.querySelectorAll('#view-reports .rep-table tbody tr')).some(tr => tr.textContent.includes('ORANGE-001'))", timeout=15)
            stock = await cdp.eval("Array.from(document.querySelectorAll('#view-reports .rep-table tbody tr')[0].querySelectorAll('td')).map(td => td.textContent)")
            print("stock row:", stock)
            assert stock[3:7] == ['0', '20', '3', '17'], stock

            console_errors = [e for e in cdp.console_errors if 'favicon' not in str(e)]
            if console_errors:
                print("CONSOLE ERRORS:", console_errors)
            assert not console_errors, console_errors
            print("E2E finance/reports: OK")
    finally:
        proc.terminate()
        httpd.shutdown()
        httpd.server_close()
        tmp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

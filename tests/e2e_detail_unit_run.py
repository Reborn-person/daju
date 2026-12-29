"""商品详情单位联动 E2E：列表切到包装单位后，详情库存/参考价/分位数量与开单单位同步。"""

import asyncio
import base64
import json
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import websockets

import sys
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from inventory.service import InventoryService  # noqa: E402
from server import create_server  # noqa: E402
from tests.test_print_browser import CDPClient, EDGE_CANDIDATES  # noqa: E402
try:
    from http_auth import browser_login, request_with_cookie, setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import browser_login, request_with_cookie, setup_admin

OUT = ROOT / "tests" / "e2e-detail-unit"
OUT.mkdir(parents=True, exist_ok=True)


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png"}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


def seed(db_path):
    svc = InventoryService(str(db_path))
    res = svc.execute("create_product", {
        "sku": "UNIT-DETAIL-1", "name": "详情单位联动测试商品", "unit": "支", "spec": "1支",
        "barcode": "6900000000777", "low_stock": 15,
        "sale_price_cents": 400, "sale_price2_cents": 400,
        "min_sale_price_cents": 400, "purchase_price_cents": 350,
        "request_id": "seed-p1",
    }, source="web")
    assert res.get("ok"), res
    res = svc.execute("save_product_unit", {
        "sku": "UNIT-DETAIL-1", "unit": "件", "unit_factor": 10,
        "barcode": "6900000000778", "sale_default": True, "request_id": "seed-u1",
    }, source="web")
    assert res.get("ok"), res
    res = svc.execute("purchase", {
        "sku": "UNIT-DETAIL-1", "unit": "支", "quantity": 25,
        "unit_price_cents": 400, "request_id": "seed-pu1",
    }, source="web")
    assert res.get("ok"), res


async def main():
    tmp = tempfile.TemporaryDirectory()
    db_copy = Path(tmp.name) / "detail-unit.sqlite3"
    seed(db_copy)
    httpd = create_server(str(db_copy), port=0)
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    cookie = setup_admin(base + "/")

    # 通过真实接口再建一个商品，让列表里有两行，便于验证滑轨切换
    req = urllib.request.Request(
        base + "/api/action",
        data=json.dumps({"name": "create_product", "args": {
            "sku": "OTHER-1", "name": "单位测试对照商品", "unit": "瓶",
            "sale_price_cents": 100, "request_id": "other-p1",
        }}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Cookie": cookie}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        assert body.get("ok"), body

    edge = next(p for p in EDGE_CANDIDATES if p.exists())
    user_dir = tempfile.mkdtemp(prefix="edge-e2e-")
    proc = subprocess.Popen([
        str(edge), "--headless=new", "--disable-gpu", "--no-sandbox",
        "--remote-debugging-port=0", f"--user-data-dir={user_dir}",
        "--window-size=1440,960", "about:blank",
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    ws_browser_url = None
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
        await browser_login(cdp, base + "/", cookie)
        await cdp.call("Page.navigate", {"url": base + "/"})
        await cdp.wait_for("!!(window.dajuHost && window.dajuHost.getState().loaded && document.querySelector('[data-nav=\"products\"]'))")
        await asyncio.sleep(0.5)

        # 进入商品库存并搜索目标商品
        await cdp.eval("document.querySelector('[data-nav=\"products\"]').click(); true")
        await cdp.wait_for("location.hash.startsWith('#/products')")
        await cdp.eval("""(() => {
            const inp = document.getElementById('productSearch');
            inp.value = 'UNIT-DETAIL-1';
            inp.dispatchEvent(new Event('input', {bubbles: true}));
            return true;
        })()""")
        await cdp.wait_for("!!document.querySelector('#productsTableWrap .product-title button')")
        await asyncio.sleep(0.6)
        # 列表里切到「件」
        clicked = await cdp.eval("""(() => {
            const btn = Array.from(document.querySelectorAll('#productsTableWrap .unit-slider-opt'))
                .find(b => b.textContent.trim() === '件');
            if (!btn) return false;
            btn.click();
            return true;
        })()""")
        assert clicked, "列表未出现「件」单位滑轨"
        await cdp.wait_for("""Array.from(document.querySelectorAll('#productsTableWrap .unit-slider-opt.is-active')).some(b => b.textContent.trim() === '件')""")
        list_text = await cdp.eval("document.querySelector('#productsTableWrap tbody').textContent")
        print("1. List switched to 件:", list_text[:180].replace("\n", " "))
        assert "2.5" in list_text and "件" in list_text, list_text

        # 打开详情：应与列表所选单位一致
        await cdp.eval("document.querySelector('#productsTableWrap .product-title button').click(); true")
        await cdp.wait_for("!!document.getElementById('productDetail') && !document.getElementById('productDetail').hidden && !!document.querySelector('#productDetail .stat-price-input')")
        await asyncio.sleep(0.5)
        detail = await cdp.eval("""(() => {
            const d = document.getElementById('productDetail');
            return {
                strong: d.querySelector('.detail-amount-main strong')?.textContent.trim(),
                sub: d.querySelector('.detail-amount-sub')?.textContent.trim(),
                sliderActive: Array.from(d.querySelectorAll('.unit-slider-detail .unit-slider-opt.is-active')).map(b => b.textContent.trim()),
                inputValues: Array.from(d.querySelectorAll('.stat-price-input')).map(i => i.value),
                statSubs: Array.from(d.querySelectorAll('.stat-strip .stat-sub')).map(x => x.textContent.trim()),
                hint: d.querySelector('.detail-unit-hint')?.textContent.trim(),
                body: d.querySelector('.modal-body')?.textContent || '',
            };
        })()""")
        print("2. Detail follows list unit:", json.dumps({k: v for k, v in detail.items() if k != "body"}, ensure_ascii=False))
        assert detail["strong"] == "2.5 件", detail
        assert "预警线 1.5 件" in detail["sub"], detail
        assert detail["sliderActive"] == ["件"], detail
        assert detail["inputValues"] == ["40.00", "40.00", "40.00", "35.00"], detail
        assert detail["statSubs"] == ["每 件", "每 件", "每 件", "每 件"], detail
        assert detail["hint"] == "基础库存 25 支", detail
        assert "1 件 = 10 支" in detail["body"], detail
        assert "2.5 件" in detail["body"], "分仓分位库存数量也应按件换算"
        await shot(cdp, "detail-panel-unit-sync.png")

        # 在详情内把单位切回「支」，并检查列表同步
        switched = await cdp.eval("""(() => {
            const btn = Array.from(document.querySelectorAll('#productDetail .unit-slider-detail .unit-slider-opt'))
                .find(b => b.textContent.trim() === '支');
            if (!btn) return false;
            btn.click();
            return true;
        })()""")
        assert switched, "详情未出现「支」切换按钮"
        await cdp.wait_for("""document.querySelector('#productDetail .detail-amount-main strong')?.textContent.trim() === '25 支'""")
        detail_base = await cdp.eval("""(() => {
            const d = document.getElementById('productDetail');
            return {
                strong: d.querySelector('.detail-amount-main strong')?.textContent.trim(),
                inputValues: Array.from(d.querySelectorAll('.stat-price-input')).map(i => i.value),
                statSubs: Array.from(d.querySelectorAll('.stat-strip .stat-sub')).map(x => x.textContent.trim()),
                listActive: Array.from(document.querySelectorAll('#productsTableWrap .unit-slider-opt.is-active')).map(b => b.textContent.trim()),
            };
        })()""")
        print("3. Switch back to base unit:", json.dumps(detail_base, ensure_ascii=False))
        assert detail_base["strong"] == "25 支", detail_base
        assert detail_base["inputValues"] == ["4.00", "4.00", "4.00", "3.50"], detail_base
        assert detail_base["statSubs"] == ["每 支", "每 支", "每 支", "每 支"], detail_base
        assert detail_base["listActive"] == ["支"], detail_base

        # 在详情内切到「件」，修改包装参考价 40.00 -> 42.50，应折算保存为基础单位 425 分
        await cdp.eval("""(() => {
            const btn = Array.from(document.querySelectorAll('#productDetail .unit-slider-detail .unit-slider-opt'))
                .find(b => b.textContent.trim() === '件');
            btn.click();
            return true;
        })()""")
        await cdp.wait_for("""document.querySelector('#productDetail .detail-amount-main strong')?.textContent.trim() === '2.5 件'""")
        await cdp.eval("""(() => {
            const inp = document.querySelector('#productDetail .stat-price-input');
            inp.value = '42.50';
            inp.dispatchEvent(new Event('input', {bubbles: true}));
            return true;
        })()""")
        await cdp.wait_for("!!document.querySelector('#productDetail .prod-price-savebar:not([hidden])')")
        await cdp.eval("""(() => {
            const btn = Array.from(document.querySelectorAll('#productDetail .prod-price-savebar button'))
                .find(b => b.textContent.trim() === '保存价格');
            btn.click();
            return true;
        })()""")
        await cdp.wait_for("window.dajuHost.getState().products.find(p => p.sku === 'UNIT-DETAIL-1')?.sale_price_cents === 425", timeout=15)
        await cdp.wait_for("""document.querySelector('#productDetail .stat-price-input')?.value === '42.50'""", timeout=15)
        saved = await cdp.eval("""(() => {
            const p = window.dajuHost.getState().products.find(p => p.sku === 'UNIT-DETAIL-1');
            const d = document.getElementById('productDetail');
            return {
                baseSale: p.sale_price_cents,
                unit: d.querySelector('.detail-amount-main strong')?.textContent.trim(),
                inputs: Array.from(d.querySelectorAll('.stat-price-input')).map(i => i.value),
            };
        })()""")
        print("4. Packaging price saved back to base cents:", json.dumps(saved, ensure_ascii=False))
        assert saved["baseSale"] == 425 and saved["unit"] == "2.5 件", saved
        assert saved["inputs"] == ["42.50", "40.00", "40.00", "35.00"], saved

        # 详情底部「销售出库」应带入当前显示单位「件」
        await cdp.eval("""(() => {
            const btn = Array.from(document.querySelectorAll('#productDetailFoot button'))
                .find(b => b.textContent.trim() === '销售出库');
            btn.click();
            return true;
        })()""")
        await cdp.wait_for("window.dajuHost.getState().view === 'doc-workspace'", timeout=15)
        await asyncio.sleep(1.0)
        doc_state = await cdp.eval("""(() => {
            const root = document.getElementById('view-doc-workspace');
            if (!root) return null;
            const unitActive = Array.from(root.querySelectorAll('.dw-unit-seg.is-active')).map(b => b.textContent.trim());
            return { view: window.dajuHost.getState().view, text: root.textContent.includes('件'), active: unitActive };
        })()""")
        print("5. Detail -> sale workspace prefill:", json.dumps(doc_state, ensure_ascii=False))
        assert doc_state and doc_state["view"] == "doc-workspace", doc_state
        assert "件" in doc_state["active"], doc_state

        await shot(cdp, "detail-unit-sync.png")
        errs = [e for e in cdp.exceptions if "ResizeObserver" not in e]
        print("6. Uncaught JS exceptions:", errs)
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
    print("ALL DETAIL UNIT E2E CHECKS PASSED. Screenshot in", OUT)


if __name__ == "__main__":
    asyncio.run(main())

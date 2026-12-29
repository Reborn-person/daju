"""新外壳端到端冒烟：顶栏大类 + 左侧子菜单、hash 路由、设置页四个分区、AI 面板、移动端。

只用演示账本的临时副本，不触碰正式账本。运行：py -3 -X utf8 tests/e2e_shell_run.py
"""
import asyncio
import base64
import json
import shutil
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

OUT = ROOT / "tests" / "ui-rework-evidence"
OUT.mkdir(parents=True, exist_ok=True)

# 与 web/app.js 的 NAV 配置保持一致
CATEGORIES = [
    ("home", "工作台", ["overview"]),
    ("business", "业务", ["doc-workspace", "documents", "movements"]),
    ("stock", "库存", ["products", "warehouse"]),
    ("data", "资料", ["brands", "units", "partners", "prices"]),
    ("settings", "设置", ["print-center", "settings/ai", "settings/perm", "settings/mcp", "settings/about"]),
    ("admin", "管理", ["admin"]),  # 仅管理员可见；脚本以管理员会话打开
]


async def shot(cdp, name):
    data = await cdp.call("Page.captureScreenshot", {"format": "png", "fromSurface": True}, timeout=30)
    (OUT / name).write_bytes(base64.b64decode(data["data"]))


def launch_edge(width, height):
    edge = next(p for p in EDGE_CANDIDATES if p.exists())
    user_dir = tempfile.mkdtemp(prefix="edge-shell-e2e-")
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


def visible_view():
    """当前可见视图的 id（同时只应有一个）"""
    return """(() => {
        const views = Array.from(document.querySelectorAll('#mainContent > .view')).filter(v => !v.hidden);
        return views.length === 1 ? views[0].id.replace(/^view-/, '') : 'COUNT=' + views.length;
    })()"""


async def run_desktop(port, cookie):
    proc, page_ws = launch_edge(1440, 900)
    async with websockets.connect(page_ws, max_size=50 * 1024 * 1024) as ws:
        cdp = CDPClient(ws)
        await cdp.start()
        await cdp.call("Page.enable")
        await cdp.call("Runtime.enable")
        # 模块离开确认、删除确认等统一自动接受，避免无头浏览器卡在对话框
        await cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": "window.confirm = () => true; window.prompt = () => 'e2e';"})
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})

        # 1. 首屏：模块加载完成后，导航结构齐备
        await browser_login(cdp, f"http://127.0.0.1:{port}/", cookie)
        await cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/"})
        await cdp.wait_for("!!window.dajuHost && !!document.querySelector('[data-nav=\"doc-workspace\"]')", timeout=25)
        await cdp.wait_for("document.querySelectorAll('#view-overview .metric-card:not(.skeleton-box)').length === 4", timeout=15)
        await asyncio.sleep(0.4)
        cats = await cdp.eval("Array.from(document.querySelectorAll('#catNav .cat-btn')).map(b => [b.dataset.cat, b.textContent])")
        assert [c[0] for c in cats] == [c[0] for c in CATEGORIES], cats
        assert [c[1] for c in cats] == [c[1] for c in CATEGORIES], cats
        assert await cdp.eval("location.hash") == "#/overview", await cdp.eval("location.hash")
        assert await cdp.eval(visible_view()) == "overview"
        assert await cdp.eval("document.querySelectorAll('#subnavGroups [data-group]:not([hidden])').length") == 1
        assert await cdp.eval("document.querySelector('#subnavGroups [data-group]:not([hidden])').dataset.group") == "home"
        assert await cdp.eval("document.querySelectorAll('#view-overview h1.page-title').length") == 1
        assert await cdp.eval("!document.getElementById('pageTitle') && !document.getElementById('quickActions')")
        await cdp.wait_for("document.querySelectorAll('#recentMoves .move-item, #recentMoves .recent-empty').length > 0", timeout=10)
        await shot(cdp, "01-overview-1440.png")
        print("1. 首屏与导航结构: OK")

        # 2. 逐个大类、逐个子项切换：视图可见、hash 同步、子菜单只显示当前大类
        for cat_id, _label, items in CATEGORIES:
            await cdp.eval(f"document.querySelector('#catNav [data-cat=\"{cat_id}\"]').click(); true")
            await asyncio.sleep(0.25)
            first = items[0].split("/")[0]
            assert await cdp.eval(visible_view()) == first, (cat_id, await cdp.eval(visible_view()))
            for key in items:
                view = key.split("/")[0]
                await cdp.eval(f"document.querySelector('#subnavGroups [data-nav-key=\"{key}\"]').click(); true")
                try:
                    await cdp.wait_for(f"{visible_view()} === '{view}'", timeout=20)
                except TimeoutError:
                    print("DIAG exceptions:", cdp.exceptions)
                    print("DIAG console:", cdp.console_errors)
                    print("DIAG hash/view:", await cdp.eval("location.hash + ' ' + " + visible_view()))
                    raise
                await asyncio.sleep(0.35)
                group = await cdp.eval("document.querySelector('#subnavGroups [data-group]:not([hidden])').dataset.group")
                assert group == cat_id, (key, group)
                active = await cdp.eval("document.querySelector('#subnavGroups .subnav-item.is-active')?.dataset.navKey")
                assert active == key, (key, active)
                assert await cdp.eval("location.hash") == "#/" + key, (key, await cdp.eval("location.hash"))
                title = await cdp.eval("document.querySelector('#subnavGroups .subnav-item.is-active').textContent.trim()")
                assert await cdp.eval("document.title.includes(" + json.dumps(title) + ")"), (key, await cdp.eval("document.title"))
            print(f"2. 大类「{cat_id}」{len(items)} 个子项逐一切换: OK")

        # 设置页四个分区各自渲染
        for section, probe in [
            ("ai", "!!document.querySelector('#view-settings .mc-summary') && !!document.querySelector('#view-settings .mc-provider-list')"),
            ("perm", "document.querySelectorAll('#view-settings input[name=\"mcAiMode\"]').length === 3"),
            ("mcp", "!!document.getElementById('mcpConfigCode') && document.querySelectorAll('#view-settings .data-table tbody tr').length === 3"),
            ("about", "document.querySelectorAll('#view-settings .about-list div').length >= 5"),
        ]:
            await cdp.eval(f"document.querySelector('#subnavGroups [data-nav-key=\"settings/{section}\"]').click(); true")
            try:
                await cdp.wait_for(probe, timeout=15)
            except TimeoutError:
                print("DIAG exceptions:", cdp.exceptions)
                print("DIAG console:", cdp.console_errors[-10:])
                print("DIAG state:", await cdp.eval("({ view: window.dajuHost.getState().view, section: window.dajuHost.getState().settingsSection, hash: location.hash, body: (document.getElementById('settingsBody')||{}).innerText?.slice(0, 300), len: (document.getElementById('settingsBody')||{}).innerHTML?.length })"))
                raise
            await asyncio.sleep(0.25)
            heading = await cdp.eval("document.querySelector('#view-settings .page-title').textContent")
            assert heading == await cdp.eval(f"document.querySelector('#subnavGroups [data-nav-key=\"settings/{section}\"]').textContent.trim()")
            await shot(cdp, f"02-settings-{section}-1440.png")
        print("3. 设置页四个分区: OK")

        # 3. hash 路由：刷新后保持位置；前进后退
        await cdp.eval("document.querySelector('#subnavGroups [data-nav-key=\"products\"]').click(); true")
        await cdp.wait_for(f"{visible_view()} === 'products'")
        await cdp.call("Page.reload")
        await cdp.wait_for(f"{visible_view()} === 'products' && !!document.querySelector('[data-nav=\"doc-workspace\"]')", timeout=25)
        assert await cdp.eval("location.hash") == "#/products"
        await cdp.eval("history.back(); true")
        await cdp.wait_for("location.hash === '#/settings/about'", timeout=10)
        await cdp.wait_for(f"{visible_view()} === 'settings'", timeout=10)
        print("4. hash 路由（刷新保持、后退）: OK")

        # 4. 顶栏「新建」菜单
        await cdp.eval("document.querySelector('[data-action=\"toggle-new-menu\"]').click(); true")
        await asyncio.sleep(0.2)
        menu = await cdp.eval("""({
            visible: !document.getElementById('newDocMenu').hidden,
            groups: Array.from(document.querySelectorAll('#newDocMenu .dropdown-group-label')).map(e => e.textContent),
            items: Array.from(document.querySelectorAll('#newDocMenu button')).filter(b => !b.hidden).map(b => b.textContent),
            hiddenByModule: Array.from(document.querySelectorAll('#newDocMenu button[hidden]')).length,
        })""")
        assert menu["visible"] and menu["groups"] == ["单据", "档案"], menu
        assert "新建商品" in menu["items"] and "销售出库单" in menu["items"], menu
        await shot(cdp, "03-new-menu-1440.png")
        await cdp.eval("document.querySelector('[data-action=\"toggle-new-menu\"]').click(); true")
        print("5. 顶栏新建菜单:", json.dumps(menu, ensure_ascii=False))

        # 5. AI 面板：一个开关；「模型设置」跳到 设置 › AI 模型
        await cdp.eval("document.querySelector('#topAiBtn').click(); true")
        await cdp.wait_for("!document.getElementById('aiPanel').hidden")
        assert await cdp.eval("document.querySelector('.app-shell').classList.contains('ai-open')")
        assert await cdp.eval("document.querySelectorAll('.topbar [data-action=\"toggle-ai\"]').length") == 1
        await shot(cdp, "04-ai-panel-1440.png")
        await cdp.eval("document.querySelector('#aiPanel [data-action=\"open-ai-settings\"]').click(); true")
        await cdp.wait_for(f"{visible_view()} === 'settings'", timeout=10)
        await cdp.wait_for("!!document.querySelector('#view-settings .mc-provider-list')", timeout=15)
        assert await cdp.eval("location.hash") == "#/settings/ai"
        await cdp.eval("document.querySelector('#topAiBtn').click(); true")
        print("6. AI 面板与模型设置跳转: OK")

        # 6. 深链兼容：隐藏分组里的入口也能被程序化点击（现有浏览器测试依赖这一点）
        for view in ["print-center", "partners", "doc-workspace"]:
            await cdp.eval(f"document.querySelector('[data-nav=\"{view}\"]').click(); true")
            await cdp.wait_for(f"{visible_view()} === '{view}'", timeout=20)
        await cdp.eval("document.querySelector('[data-nav=\"print-center\"]').click(); true")
        await cdp.wait_for(f"{visible_view()} === 'print-center'", timeout=20)
        await asyncio.sleep(0.5)
        await shot(cdp, "05-print-center-before-rework-1440.png")
        assert await cdp.eval("document.querySelectorAll('#view-print-center .dpr-tab').length") == 4
        print("7. 深链入口 data-nav 兼容: OK")

        assert not cdp.exceptions, f"JS exceptions: {cdp.exceptions}"
        assert not [e for e in cdp.console_errors if "favicon" not in e], f"console errors: {cdp.console_errors}"
        await cdp.close()
    proc.terminate()


async def run_mobile(port, cookie):
    proc, page_ws = launch_edge(390, 844)
    async with websockets.connect(page_ws, max_size=50 * 1024 * 1024) as ws:
        cdp = CDPClient(ws)
        await cdp.start()
        await cdp.call("Page.enable")
        await cdp.call("Runtime.enable")
        await cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": "window.confirm = () => true; window.prompt = () => 'e2e';"})
        await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
        await browser_login(cdp, f"http://127.0.0.1:{port}/", cookie)
        await cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/"})
        await cdp.wait_for("!!window.dajuHost && !!document.querySelector('[data-nav=\"doc-workspace\"]')", timeout=25)
        await cdp.wait_for("document.querySelectorAll('#view-overview .metric-card:not(.skeleton-box)').length === 4", timeout=15)
        await asyncio.sleep(0.4)
        assert await cdp.eval("document.documentElement.scrollWidth <= window.innerWidth"), await cdp.eval("document.documentElement.scrollWidth")
        assert await cdp.eval("getComputedStyle(document.querySelector('#catNav')).display") == "none"
        await shot(cdp, "10-mobile-overview-390.png")

        # 抽屉：大类切换 + 子菜单
        await cdp.eval("document.querySelector('[data-action=\"open-mobile-nav\"]').click(); true")
        await cdp.wait_for("document.querySelector('#subnav').classList.contains('is-open')")
        await asyncio.sleep(0.4)  # 等抽屉滑入动画结束再截图
        chips = await cdp.eval("Array.from(document.querySelectorAll('#subnavCats .cat-chip')).map(b => b.textContent)")
        assert chips == [c[1] for c in CATEGORIES], chips
        await shot(cdp, "11-mobile-drawer-390.png")
        await cdp.eval("document.querySelector('#subnavCats [data-cat=\"settings\"]').click(); true")
        await cdp.wait_for("document.querySelector('#subnavGroups [data-group]:not([hidden])').dataset.group === 'settings'")
        await cdp.eval("document.querySelector('#subnavGroups [data-nav-key=\"settings/mcp\"]').click(); true")
        await cdp.wait_for("!!document.getElementById('mcpConfigCode')", timeout=15)
        await asyncio.sleep(0.3)
        assert not await cdp.eval("document.querySelector('#subnav').classList.contains('is-open')")
        assert await cdp.eval("document.documentElement.scrollWidth <= window.innerWidth"), "settings/mcp overflow"
        await shot(cdp, "12-mobile-settings-mcp-390.png")

        for key, probe in [("doc-workspace", "!!document.querySelector('#view-doc-workspace .dw-table')"),
                           ("settings/ai", "!!document.querySelector('#view-settings .mc-provider-list')")]:
            await cdp.eval(f"window.dajuHost.openView('{key.split('/')[0]}', {json.dumps({'section': key.split('/')[1]} if '/' in key else None)} || undefined); true")
            await cdp.wait_for(probe, timeout=20)
            await asyncio.sleep(0.4)
            width = await cdp.eval("document.documentElement.scrollWidth")
            assert width <= 390, (key, width)
        await shot(cdp, "13-mobile-settings-ai-390.png")
        assert not cdp.exceptions, f"JS exceptions: {cdp.exceptions}"
        await cdp.close()
    proc.terminate()


def main():
    tmp = tempfile.TemporaryDirectory()
    demo_src = ROOT / "data" / "demo.sqlite3"
    db_copy = Path(tmp.name) / "shell-e2e.sqlite3"
    if demo_src.exists():
        shutil.copy2(demo_src, db_copy)
    httpd = create_server(str(db_copy), host="127.0.0.1", port=0, demo=True)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        cookie = setup_admin(f"http://127.0.0.1:{port}/")
        asyncio.run(run_desktop(port, cookie))
        print("--- desktop passed; running mobile ---")
        asyncio.run(run_mobile(port, cookie))
        print("ALL SHELL CHECKS PASSED")
    finally:
        httpd.shutdown()
        tmp.cleanup()


if __name__ == "__main__":
    main()

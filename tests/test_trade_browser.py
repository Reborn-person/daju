"""Real-browser (Edge headless + CDP) check for the 01 往来单位 page.

Run explicitly with:
    RUN_TRADE_BROWSER_E2E=1 py -3 -B -m unittest tests.test_trade_browser -v

Uses port 8871 (never the production 8765 port) and a temporary SQLite ledger.
Saves screenshots and a summary under tests/trade-evidence-01/. Does NOT touch data/*.sqlite3.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from inventory.service import InventoryService
from server import create_server
try:
    from http_auth import browser_login, request_with_cookie, setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import browser_login, request_with_cookie, setup_admin

try:  # py -3 -m unittest tests.test_trade_browser
    from .test_print_browser import CDPClient, EDGE_CANDIDATES
except ImportError:  # py -3 -m unittest discover -s tests
    from test_print_browser import CDPClient, EDGE_CANDIDATES

RUN_FLAG = os.environ.get("RUN_TRADE_BROWSER_E2E") == "1"
EVIDENCE_DIR = Path(os.environ.get("TRADE_EVIDENCE_DIR") or (Path(__file__).resolve().parent / "trade-evidence-01"))

# Page-side helpers for driving the 往来单位 UI the way a user does (clicks, typing, reading rows).
HELPERS_JS = r"""
window.__e2e = {
  sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
  async waitFor(fn, label, timeout = 10000) {
    const end = Date.now() + timeout;
    let lastErr = null;
    while (Date.now() < end) {
      try { if (fn()) return true; lastErr = null; } catch (e) { lastErr = e; }
      await this.sleep(60);
    }
    throw new Error('等待超时：' + label + (lastErr ? '（' + lastErr.message + '）' : ''));
  },
  modal() { return document.querySelector('.trd-modal'); },
  async openEditor(kindLabel) {
    const btn = Array.from(document.querySelectorAll('#view-partners button'))
      .find((b) => b.textContent.replace(/\s+/g, '') === '新增' + kindLabel);
    if (!btn) throw new Error('找不到「新增' + kindLabel + '」按钮');
    btn.click();
    await this.waitFor(() => this.modal(), '编辑弹窗打开');
    await this.sleep(120);
    return this.modal();
  },
  async fill(modal, fields) {
    for (const [label, value] of Object.entries(fields)) {
      const lab = Array.from(modal.querySelectorAll('label.trd-label'))
        .find((l) => l.textContent.replace('*', '').trim() === label);
      if (!lab) throw new Error('弹窗里找不到字段：' + label);
      const inp = lab.parentElement.querySelector('input,textarea');
      inp.value = value;
      inp.dispatchEvent(new Event('input', { bubbles: true }));
    }
  },
  clickText(scope, text) {
    const b = Array.from(scope.querySelectorAll('button')).find((x) => x.textContent.trim() === text);
    if (!b) throw new Error('找不到按钮：' + text);
    b.click();
  },
  rowEls() { return Array.from(document.querySelectorAll('#view-partners table.trd-table tbody tr')); },
  rows() {
    return this.rowEls().map((tr) => Array.from(tr.children).slice(0, 6).map((td) => td.innerText.replace(/\s+/g, ' ').trim()));
  },
  rowEl(code) { return this.rowEls().find((tr) => tr.children[0].textContent.trim() === code) || null; },
  detailText() {
    const d = document.querySelector('#view-partners .trd-detail-side');
    return d ? d.innerText.replace(/\s+/g, ' ') : '';
  },
  visibleErrors(modal) {
    return Array.from(modal.querySelectorAll('.trd-err')).filter((e) => !e.hidden).map((e) => e.textContent.trim());
  },
  notices() {
    return Array.from(document.querySelectorAll('[class*="notify"], [class*="toast"]'))
      .map((n) => n.innerText.replace(/\s+/g, ' ').trim()).filter(Boolean).join(' | ');
  },
};
true
"""


async def _wait_native_dialog(cdp: "CDPClient", since: int, timeout: float = 15.0) -> str:
    """Wait for a window.confirm() opened by the page; returns its message."""
    end = time.time() + timeout
    while time.time() < end:
        for ev in cdp.events[since:]:
            if ev.get("method") == "Page.javascriptDialogOpening":
                return str((ev.get("params") or {}).get("message") or "")
        await asyncio.sleep(0.1)
    raise TimeoutError("页面没有弹出「未保存修改」原生确认框")


@unittest.skipUnless(RUN_FLAG, "Set RUN_TRADE_BROWSER_E2E=1 to run the headless Edge check of the 往来单位 page")
class TradePartnersBrowserE2ETest(unittest.TestCase):
    def test_partners_page_end_to_end(self) -> None:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix="trade-e2e-")
        db_path = Path(tmp) / "e2e.sqlite3"
        svc = InventoryService(db_path)
        # Stock so that the "disabled customer cannot open a sale" rule can be exercised for real.
        for name, args in (
            ("create_product", {"sku": "W500", "name": "瓶装水 500mL", "unit": "瓶", "request_id": "e2e-prod-1"}),
            ("purchase", {
                "lines": [{"sku": "W500", "unit": "瓶", "quantity": 120, "unit_price_cents": 200, "warehouse_id": "WH-DEFAULT", "location_id": "DEFAULT"}],
                "partner": "临时供应商", "request_id": "e2e-pur-120",
            }),
        ):
            res = svc.execute(name, args)
            self.assertTrue(res["ok"], res)

        httpd = create_server(db_path, host="127.0.0.1", port=8871)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base_url = "http://127.0.0.1:8871/"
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
            cdp_port = int(port_file.read_text().strip().splitlines()[0])
            targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=10).read().decode("utf-8"))
            page_target = next(t for t in targets if t.get("type") == "page")
            result = asyncio.run(self._run_cdp_flow(page_target["webSocketDebuggerUrl"], cookie))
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

        (EVIDENCE_DIR / "verification-summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n=== 往来单位 BROWSER VERIFICATION SUMMARY ===")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        self.assertTrue(result["passed"], f"Browser verification failed: {result['failures']}")

    async def _run_cdp_flow(self, ws_url: str, cookie: str) -> dict:
        import websockets

        failures: list[str] = []
        checks: dict = {}
        async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
            cdp = CDPClient(ws)
            await cdp.start()
            await cdp.call("Page.enable")
            await cdp.call("Runtime.enable")
            await cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1600, "height": 1000, "deviceScaleFactor": 1, "mobile": False})

            async def step(name: str, expr: str) -> dict:
                """Run one UI step; a broken step is recorded, later steps still report."""
                try:
                    return await cdp.eval(expr)
                except (AssertionError, TimeoutError) as exc:
                    failures.append(f"{name}：{str(exc).splitlines()[0][:200]}")
                    return {}

            await browser_login(cdp, "http://127.0.0.1:8871/", cookie)
            await cdp.call("Page.navigate", {"url": "http://127.0.0.1:8871/"})
            await cdp.wait_for("!!(window.dajuHost && window.dajuHost.hasView('partners') && document.querySelector('[data-nav=\"partners\"]'))")
            await cdp.eval("document.querySelector('[data-nav=\"partners\"]').click(); true")
            await cdp.wait_for("!!document.querySelector('#view-partners .trd-tab')")
            await cdp.wait_for("/还没有客户档案|trd-table/.test((document.querySelector('#view-partners') || {}).innerText || '')")
            await cdp.eval(HELPERS_JS)

            # 0. New customer dialog auto-prefills the next code; user typing overrides it (not overwritten later).
            auto_c = await step("新增客户自动编码预填", r"""(async () => {
                const H = window.__e2e;
                const m = await H.openEditor('客户');
                const inp = Array.from(m.querySelectorAll('label.trd-label'))
                    .find((l) => l.textContent.replace('*', '').trim() === '编码').parentElement.querySelector('input');
                await H.waitFor(() => inp.value.trim() !== '', '编码自动填入');
                const prefilled = inp.value;
                await H.fill(m, { '编码': '0099' });
                await H.sleep(500);
                const afterUserEdit = inp.value;
                // Cancel without disturbing the native confirm() used by a later step.
                const origConfirm = window.confirm;
                window.confirm = () => true;
                try { H.clickText(m, '取消'); } finally { window.confirm = origConfirm; }
                await H.waitFor(() => !H.modal(), '取消关闭');
                return { prefilled, afterUserEdit };
            })()""")
            if auto_c:
                checks["auto_code_prefill_empty_book"] = auto_c
                if auto_c["prefilled"] != "C001":
                    failures.append(f"空账本打开新增客户，应自动填入 C001，实际 {auto_c['prefilled']!r}")
                if auto_c["afterUserEdit"] != "0099":
                    failures.append(f"用户手工改过编码后不应被自动值覆盖：{auto_c}")

            # 1. Create two customers with the SAME name through the real form; one code keeps leading zeros.
            created = await step("建两个同名客户", r"""(async () => {
                const H = window.__e2e; const out = {};
                let m = await H.openEditor('客户');
                out.title = m.querySelector('.trd-modal-title').textContent;
                out.labels = Array.from(m.querySelectorAll('label.trd-label')).map((l) => l.textContent.replace('*', '').trim());
                await H.waitFor(() => Array.from(m.querySelectorAll('label.trd-label')).find((l) => l.textContent.replace('*', '').trim() === '编码').parentElement.querySelector('input').value !== '', '编码预填');
                out.prefilled = Array.from(m.querySelectorAll('label.trd-label')).find((l) => l.textContent.replace('*', '').trim() === '编码').parentElement.querySelector('input').value;
                await H.fill(m, { '编码': '0012', '名称': '青禾便利店', '联系人': '张三', '电话': '13800000012', '客户价格组': '连锁便利', '地址': '青禾路 12 号', '备注': '界面测试档案 A' });
                H.clickText(m, '创建档案');
                await H.waitFor(() => !H.modal(), 'A 创建后弹窗关闭');
                await H.waitFor(() => H.rowEl('0012'), '列表出现 0012');
                m = await H.openEditor('客户');
                await H.fill(m, { '编码': 'C001', '名称': '青禾便利店', '联系人': '李四', '电话': '13800000013' });
                H.clickText(m, '创建档案');
                await H.waitFor(() => !H.modal(), 'B 创建后弹窗关闭');
                await H.waitFor(() => H.rows().length === 2, '列表出现两条');
                out.rows = H.rows();
                return out;
            })()""")
            if created:
                checks["editor"] = {"title": created["title"], "labels": created["labels"], "prefilledBeforeTyping": created.get("prefilled")}
                if created.get("prefilled") != "C001":
                    failures.append(f"新增弹窗应预填下一个编码 C001（0099 未保存），实际预填 {created.get('prefilled')!r}")
                if created["title"] != "新增客户":
                    failures.append(f"新增弹窗标题异常：{created['title']}")
                for label in ("编码", "名称", "联系人", "电话", "客户价格组", "地址", "备注"):
                    if label not in created["labels"]:
                        failures.append(f"新增客户表单缺少字段：{label}")
                checks["rows_after_create"] = created["rows"]
                by_code = {r[0]: r for r in created["rows"]}
                if set(by_code) != {"0012", "C001"}:
                    failures.append(f"同名客户应按两个编码并存，实际行：{created['rows']}")
                a, b = by_code.get("0012"), by_code.get("C001")
                if a and (not a[1].startswith("青禾便利店") or "ID " not in a[1]):
                    failures.append(f"同名客户行没有展示区分信息（编码/ID）：{a}")
                if a and (a[2] != "连锁便利" or a[4] != "启用"):
                    failures.append(f"客户行的价格组/状态不符：{a}")
                if b and (not b[1].startswith("青禾便利店") or b[4] != "启用"):
                    failures.append(f"第二个同名客户行异常：{b}")
                await cdp.screenshot(EVIDENCE_DIR / "01-two-same-name-customers.png")

            # 2. Search by phone and by contact; a name query returns both same-name rows.
            await step("搜索", r"""(async () => {
                const H = window.__e2e;
                const box = document.querySelector('#view-partners input[type="search"]');
                const run = async (q, expectCodes) => {
                    box.value = q;
                    box.dispatchEvent(new Event('input', { bubbles: true }));
                    await H.waitFor(() => {
                        const r = H.rows();
                        return r.length === expectCodes.length && expectCodes.every((c) => r.some((x) => x[0] === c));
                    }, '搜索「' + q + '」');
                    document.querySelector('#view-partners .trd-search-clear').click();
                    await H.waitFor(() => H.rows().length === 2, '清空搜索「' + q + '」');
                };
                await run('13800000013', ['C001']);
                await run('张三', ['0012']);
                await run('青禾便利店', ['0012', 'C001']);
                return { ok: true };
            })()""") and checks.update({"search": "按电话 / 联系人 / 同名各命中预期行"})

            # 2b. Create a customer WITHOUT typing a code at all — using the auto-prefilled suggestion.
            auto_create = await step("不填编码直接创建", r"""(async () => {
                const H = window.__e2e;
                const m = await H.openEditor('客户');
                const inp = Array.from(m.querySelectorAll('label.trd-label'))
                    .find((l) => l.textContent.replace('*', '').trim() === '编码').parentElement.querySelector('input');
                await H.waitFor(() => inp.value.trim() !== '', '编码自动填入');
                const suggested = inp.value;
                await H.fill(m, { '名称': '隔壁副食店' });
                H.clickText(m, '创建档案');
                await H.waitFor(() => !H.modal(), '不填编码直接保存成功');
                await H.waitFor(() => H.rowEl(suggested), '自动编码出现在列表');
                const createdRow = H.rows().find((r) => r[0] === suggested);
                return { suggested, rowCode: createdRow ? createdRow[0] : '' };
            })()""")
            if auto_create:
                checks["create_without_typing_code"] = auto_create
                if auto_create["rowCode"] != auto_create["suggested"] or not auto_create["suggested"].startswith("C"):
                    failures.append(f"不填编码直接创建应按建议编码建档：{auto_create}")

            # 3. Duplicate code in the same kind is rejected; the doc requires the error to land on the field.
            dup = await step("重复编码被拒", r"""(async () => {
                const H = window.__e2e;
                const m = await H.openEditor('客户');
                await H.fill(m, { '编码': '0012', '名称': '另一家门店' });
                H.clickText(m, '创建档案');
                const banner = () => { const g = m.querySelector('.trd-span-all'); return g && !g.hidden ? g.innerText.replace(/\s+/g, ' ').trim() : ''; };
                await H.waitFor(() => !H.modal() || H.visibleErrors(m).length > 0 || banner(), '重复编码的报错提示');
                return { errors: H.visibleErrors(m), banner: banner(), stillOpen: !!H.modal(), invalidMarked: !!m.querySelector('input.is-invalid'), rows: H.rows().length };
            })()""")
            if dup:
                checks["duplicate_code"] = dup
                if not dup["stillOpen"] or dup["rows"] != 3:
                    failures.append(f"重复编码不应建档：弹窗仍打开={dup['stillOpen']}，行数={dup['rows']}（应为 3）")
                if not any("已存在" in e for e in dup["errors"]) or not dup["invalidMarked"]:
                    failures.append(f"重复编码的错误未定位到编码字段：字段报错={dup['errors']}，总提示={dup['banner']}")
                await cdp.screenshot(EVIDENCE_DIR / "02-duplicate-code-field-error.png")

            # 4. Cancelling with unsaved edits asks first (native confirm): keep edits, then discard.
            if dup.get("stillOpen"):
                try:
                    since = len(cdp.events)
                    task = asyncio.create_task(cdp.eval("window.__e2e.clickText(window.__e2e.modal(), '取消'); true"))
                    dialog_message = await _wait_native_dialog(cdp, since)
                    await cdp.call("Page.handleJavaScriptDialog", {"accept": False})
                    await task
                    kept_open = await cdp.eval("!!window.__e2e.modal()")
                    since = len(cdp.events)
                    task = asyncio.create_task(cdp.eval("window.__e2e.clickText(window.__e2e.modal(), '取消'); true"))
                    await _wait_native_dialog(cdp, since)
                    await cdp.call("Page.handleJavaScriptDialog", {"accept": True})
                    await task
                    await cdp.wait_for("!document.querySelector('.trd-modal')")
                    checks["unsaved_guard"] = dialog_message
                    if "未保存" not in dialog_message or not kept_open:
                        failures.append(f"未保存修改的离开确认异常：提示「{dialog_message}」，选择不放弃后弹窗仍打开={kept_open}")
                except (TimeoutError, RuntimeError, AssertionError) as exc:
                    failures.append(f"未保存修改的离开确认：{str(exc).splitlines()[0][:200]}")
                    await cdp.eval("window.confirm = () => true; window.__e2e.modal() && window.__e2e.clickText(window.__e2e.modal(), '取消'); true")

            # 5. Open the detail pane, disable 0012 through the confirm dialog.
            dis = await step("停用客户", r"""(async () => {
                const H = window.__e2e; const out = {};
                H.rowEl('0012').click();
                await H.waitFor(() => H.detailText().includes('0012') && H.detailText().includes('青禾便利店'), '详情面板显示 0012');
                out.detail = H.detailText().slice(0, 300);
                H.clickText(H.rowEl('0012'), '停用');
                await H.waitFor(() => H.modal() && H.modal().innerText.includes('停用后不可开新单'), '停用确认框');
                out.confirm = H.modal().innerText.replace(/\s+/g, ' ').slice(0, 160);
                H.clickText(H.modal(), '确认停用');
                await H.waitFor(() => !H.modal(), '停用确认框关闭');
                try {
                    await H.waitFor(() => H.rows().some((r) => r[0] === '0012' && r[4] === '已停用'), '行状态变为已停用', 8000);
                    out.changed = true;
                } catch (e) { out.changed = false; out.waitError = e.message; }
                out.rowAfter = H.rows().find((r) => r[0] === '0012') || null;
                out.server = (await window.dajuHost.action('list_partners', { kind: 'customer' })).data.items
                    .map((p) => p.code + ':' + (p.active ? 'active' : 'inactive') + ':v' + p.revision);
                out.notice = H.notices();
                return out;
            })()""")
            if dis:
                checks["disable"] = dis
                if not dis.get("changed"):
                    failures.append(f"停用后行状态未更新：{dis.get('waitError')}；行={dis.get('rowAfter')}；服务端={dis.get('server')}；提示={dis.get('notice')}")
                await cdp.screenshot(EVIDENCE_DIR / "03-disabled-customer.png")

            # 6. Server rules through the page's own action channel.
            rules = await step("服务端规则", r"""(async () => {
                const out = {};
                const items = (await window.dajuHost.action('list_partners', { kind: 'customer' })).data.items;
                out.codes = items.map((p) => p.code).sort();
                out.sameNameCount = items.filter((p) => p.name === '青禾便利店').length;
                out.totalCount = items.length;
                const idA = items.find((p) => p.code === '0012').id;
                const idB = items.find((p) => p.code === 'C001').id;
                out.distinctIds = idA !== idB;
                out.codeType = typeof items.find((p) => p.code === '0012').code;
                const trySale = async (partnerId, rid) => {
                    try {
                        const r = await window.dajuHost.action('sale', { partner_id: partnerId, request_id: rid, lines: [{ sku: 'W500', unit: '瓶', quantity: 1, price_mode: 'manual', unit_price_cents: 240 }] });
                        return { ok: true, id: r.data.id };
                    } catch (e) { return { ok: false, code: (e && e.code) || '', message: String((e && e.message) || e) }; }
                };
                out.saleToDisabled = await trySale(idA, 'e2e-sale-to-disabled');
                out.saleToActive = await trySale(idB, 'e2e-sale-to-active');
                return out;
            })()""")
            sale_id = ""
            if rules:
                checks["rules"] = rules
                sale_id = rules["saleToActive"].get("id", "")
                if not ("0012" in rules["codes"] and "C001" in rules["codes"]) or rules.get("codeType") != "string":
                    failures.append(f"编码应作为文本保留前导零：{rules['codes']}")
                if rules.get("sameNameCount") != 2 or not rules["distinctIds"] or rules.get("totalCount") != 3:
                    failures.append(f"同名客户数量或 ID 区分异常：{rules.get('sameNameCount')} / {rules.get('totalCount')}")
                if rules["saleToDisabled"]["ok"] or rules["saleToDisabled"]["code"] != "PARTNER_INACTIVE":
                    failures.append(f"停用客户不应能开新销售单：{rules['saleToDisabled']}")
                if not rules["saleToActive"]["ok"]:
                    failures.append(f"启用的同名客户应能正常开单：{rules['saleToActive']}")

            # 7. The active customer's detail pane lists that sale under 往来历史.
            if sale_id:
                hist = await step("往来历史", r"""(async () => {
                    const H = window.__e2e;
                    H.rowEl('C001').click();
                    await H.waitFor(() => H.detailText().includes(%s) && H.detailText().includes('2.40'), '往来历史出现刚开的销售单', 15000);
                    return { text: H.detailText().slice(0, 600) };
                })()""" % json.dumps(sale_id))
                if hist:
                    checks["history"] = hist
                    if "青禾便利店" not in hist["text"]:
                        failures.append("详情面板没有显示客户名称")
                    await cdp.screenshot(EVIDENCE_DIR / "04-customer-history.png")

            # 8. Suppliers live on their own tab, with no customer price-group field or column.
            sup = await step("供应商页签", r"""(async () => {
                const H = window.__e2e; const out = {};
                Array.from(document.querySelectorAll('#view-partners .trd-tab')).find((t) => t.textContent.trim() === '供应商').click();
                await H.waitFor(() => (document.querySelector('#view-partners') || {}).innerText.includes('还没有供应商档案'), '供应商空状态');
                const m = await H.openEditor('供应商');
                out.title = m.querySelector('.trd-modal-title').textContent;
                out.labels = Array.from(m.querySelectorAll('label.trd-label')).map((l) => l.textContent.replace('*', '').trim());
                await H.fill(m, { '编码': 'S001', '名称': '华源食品批发', '联系人': '王五', '电话': '13900000001' });
                H.clickText(m, '创建档案');
                await H.waitFor(() => !H.modal(), '供应商创建后弹窗关闭');
                await H.waitFor(() => H.rowEl('S001'), '列表出现 S001');
                out.headers = Array.from(document.querySelectorAll('#view-partners table.trd-table thead th')).map((th) => th.textContent.trim());
                out.row = H.rows().find((r) => r[0] === 'S001') || null;
                return out;
            })()""")
            if sup:
                checks["supplier"] = sup
                if sup["title"] != "新增供应商" or "客户价格组" in sup["labels"] or "价格组" in sup["headers"]:
                    failures.append(f"供应商页签不应带客户价格组：{sup['title']} / {sup['labels']} / {sup['headers']}")
                if not sup["row"] or not sup["row"][1].startswith("华源食品批发"):
                    failures.append(f"供应商建档后未出现在列表：{sup['row']}")

            # 9. Back on the customer tab, the status filter narrows to the disabled one.
            filt = await step("启停筛选", r"""(async () => {
                const H = window.__e2e;
                Array.from(document.querySelectorAll('#view-partners .trd-tab')).find((t) => t.textContent.trim() === '客户').click();
                await H.waitFor(() => H.rows().length === 3, '回到客户页签');
                const sel = document.querySelector('#view-partners select[aria-label="启停状态筛选"]');
                sel.value = 'false';
                sel.dispatchEvent(new Event('change', { bubbles: true }));
                await H.waitFor(() => H.rows().length === 1 && H.rows()[0][0] === '0012', '仅停用筛选');
                return { codes: H.rows().map((r) => r[0]) };
            })()""")
            if filt:
                checks["status_filter_disabled_only"] = filt["codes"]
                if filt["codes"] != ["0012"]:
                    failures.append(f"「仅停用」筛选结果异常：{filt['codes']}")

            real_errors = [e for e in cdp.console_errors if "favicon" not in e.lower()]
            checks["console_errors"] = real_errors
            checks["runtime_exceptions"] = list(cdp.exceptions)
            if real_errors or cdp.exceptions:
                failures.append(f"浏览器控制台报错：{real_errors} {list(cdp.exceptions)}")
            await cdp.close()

        return {"passed": len(failures) == 0, "failures": failures, "checks": checks}

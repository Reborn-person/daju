"""成本核算、报表查询与收付款/往来账款的业务测试（临时账本）。"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

from inventory.service import InventoryService

try:
    from http_auth import setup_admin
except ImportError:  # tests.xxx 方式运行
    from tests.http_auth import setup_admin

import server as server_mod


class BaseCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self._tmp.name) / "ledger.sqlite3")
        self.svc = InventoryService(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def act(self, name, args, *, ok=True):
        res = self.svc.execute(name, args, source="web")
        if ok:
            self.assertTrue(res.get("ok"), f"{name} failed: {res}")
            return res.get("data")
        self.assertFalse(res.get("ok"), f"{name} should fail but got {res}")
        return res["error"]

    def setup_basic(self):
        self.act("create_product", {"sku": "A", "name": "橙汁", "unit": "瓶", "purchase_price_cents": 200, "sale_price_cents": 500, "request_id": "p-a"})
        self.act("save_product_unit", {"sku": "A", "unit": "箱", "unit_factor": 12, "request_id": "u-a"})
        cust = self.act("save_partner", {"kind": "customer", "name": "青禾便利店", "request_id": "c-1"})
        supp = self.act("save_partner", {"kind": "supplier", "name": "橙园批发", "request_id": "s-1"})
        return cust["id"], supp["id"]


class CostAndReportTests(BaseCase):
    def test_moving_average_cost_and_profit(self):
        cust_id, supp_id = self.setup_basic()
        # 采购 10 箱@120 元（每瓶 10 元）与 10 瓶@3 元 → 总数量 130，总成本 123000 分
        p1 = self.act("purchase", {"sku": "A", "unit": "箱", "quantity": 10, "unit_price_cents": 12000, "partner_id": supp_id, "request_id": "pu-1"})
        self.assertEqual(p1["lines"][0]["cost_unit_micros"], 1000 * 10000)
        self.assertEqual(p1["lines"][0]["cost_total_micros"], 10 * 12000 * 10000)
        p2 = self.act("purchase", {"sku": "A", "unit": "瓶", "quantity": 10, "unit_price_cents": 300, "partner_id": supp_id, "request_id": "pu-2"})
        self.assertEqual(p2["lines"][0]["cost_total_micros"], 300 * 10 * 10000)
        inv = self.act("report_inventory", {})
        self.assertEqual(inv["items"][0]["stock"], 130)
        self.assertEqual(inv["totals"]["total_cost_value_cents"], 120000 + 3000)
        self.assertEqual(inv["items"][0]["avg_cost_cents"], 946)  # 123000 / 130 四舍五入

        # 销售 20 瓶@15 元 → 收入 30000 分，成本 = 130 瓶总成本 123000 × 20/130 四舍五入
        sale = self.act("sale", {"sku": "A", "unit": "瓶", "quantity": 20, "unit_price_cents": 1500, "partner_id": cust_id, "request_id": "sa-1"})
        line = sale["lines"][0]
        self.assertEqual(line["total_cents"], 30000)
        expected_cost_micros = (123000 * 10000 * 20 + 130 // 2) // 130
        self.assertEqual(-line["cost_total_micros"], expected_cost_micros)
        self.assertLess(line["cost_total_micros"], 0)

        # 销售退货 2 瓶，按原销售成本冲回
        ret = self.act("return_goods", {"kind": "sale_return", "ref_document_id": sale["id"], "lines": [{"ref_line_no": 1, "quantity": 2}], "request_id": "ret-1"})
        self.assertEqual(ret["lines"][0]["total_cents"], 3000)
        self.assertGreater(ret["lines"][0]["cost_total_micros"], 0)

        profit = self.act("report_profit", {"group_by": "product"})
        self.assertFalse(profit["totals"]["has_estimated"])
        self.assertEqual(profit["totals"]["revenue_cents"], 30000 - 3000)
        # 成本 = 销售成本 - 退货冲回成本
        cost_cents = profit["totals"]["cost_cents"]
        self.assertGreater(cost_cents, 0)
        self.assertLess(cost_cents, profit["totals"]["revenue_cents"])
        self.assertEqual(profit["totals"]["profit_cents"], profit["totals"]["revenue_cents"] - cost_cents)
        self.assertEqual(profit["totals"]["margin_bps"], profit["totals"]["profit_cents"] * 10000 // profit["totals"]["revenue_cents"])
        # 库存数量与货值仍一致
        inv2 = self.act("report_inventory", {})
        self.assertEqual(inv2["items"][0]["stock"], 112)
        self.assertGreater(inv2["totals"]["total_cost_value_cents"], 0)

    def test_purchase_return_uses_original_purchase_cost(self):
        _, supp_id = self.setup_basic()
        p = self.act("purchase", {"sku": "A", "unit": "瓶", "quantity": 10, "unit_price_cents": 200, "partner_id": supp_id, "request_id": "pu-1"})
        # 再高价采购，移动均价变化
        self.act("purchase", {"sku": "A", "unit": "瓶", "quantity": 10, "unit_price_cents": 400, "partner_id": supp_id, "request_id": "pu-2"})
        inv_mid = self.act("report_inventory", {})
        self.assertEqual(inv_mid["totals"]["total_cost_value_cents"], 6000)
        # 按原单第 1 行退 5 瓶，应按原采购成本 200 分/瓶冲减，而不是均价 300
        ret = self.act("return_goods", {"kind": "purchase_return", "ref_document_id": p["id"], "lines": [{"ref_line_no": 1, "quantity": 5}], "request_id": "pr-1"})
        self.assertEqual(ret["lines"][0]["cost_total_micros"], -(5 * 200 * 10000))
        inv_after = self.act("report_inventory", {})
        self.assertEqual(inv_after["items"][0]["stock"], 15)
        self.assertEqual(inv_after["totals"]["total_cost_value_cents"], 5000)  # 6000 - 1000

    def test_stocktake_adjusts_cost_value(self):
        _, supp_id = self.setup_basic()
        self.act("purchase", {"sku": "A", "unit": "瓶", "quantity": 10, "unit_price_cents": 200, "request_id": "pu-1"})
        loc = self.act("list_locations", {"warehouse_id": "WH-DEFAULT"})
        loc_id = loc["items"][0]["id"]
        bal = self.act("get_location_stock", {"sku": "A", "warehouse_id": "WH-DEFAULT", "location_id": loc_id})
        self.assertEqual(bal["qty_base"], 10)
        st = self.act("stocktake", {"warehouse_id": "WH-DEFAULT", "lines": [{"sku": "A", "location_id": loc_id, "counted_quantity": 8, "expected_revision": bal["revision"]}], "request_id": "st-1"})
        self.assertEqual(st["lines"][0]["delta"], -2)
        self.assertEqual(st["lines"][0]["cost_total_micros"], -(2 * 200 * 10000))
        inv = self.act("report_inventory", {})
        self.assertEqual(inv["totals"]["total_cost_value_cents"], 1600)

    def test_sales_purchase_stock_summaries(self):
        cust_id, supp_id = self.setup_basic()
        self.act("purchase", {"sku": "A", "unit": "箱", "quantity": 10, "unit_price_cents": 12000, "partner_id": supp_id, "request_id": "pu-1"})
        sale = self.act("sale", {"sku": "A", "unit": "瓶", "quantity": 24, "unit_price_cents": 500, "partner_id": cust_id, "request_id": "sa-1"})
        self.act("return_goods", {"kind": "sale_return", "ref_document_id": sale["id"], "lines": [{"ref_line_no": 1, "quantity": 4}], "request_id": "ret-1"})

        sales = self.act("report_sales_summary", {"group_by": "partner"})
        self.assertEqual(sales["totals"]["sale_cents"], 24 * 500)
        self.assertEqual(sales["totals"]["return_cents"], 4 * 500)
        self.assertEqual(sales["totals"]["net_cents"], 20 * 500)
        self.assertEqual(sales["totals"]["doc_count"], 2)
        self.assertEqual(sales["items"][0]["partner_id"], cust_id)
        self.assertEqual(sales["items"][0]["net_qty"], 20)

        by_product = self.act("report_sales_summary", {"group_by": "product"})
        self.assertEqual(by_product["items"][0]["sku"], "A")
        self.assertEqual(by_product["items"][0]["sale_qty"], 24)
        self.assertEqual(by_product["items"][0]["return_qty"], 4)

        purch = self.act("report_purchase_summary", {"group_by": "day"})
        self.assertEqual(purch["totals"]["sale_cents"], 120000)
        self.assertEqual(purch["items"][0]["net_qty"], 120)

        stock = self.act("report_stock_summary", {})
        row = stock["items"][0]
        self.assertEqual(row["sku"], "A")
        self.assertEqual((row["opening_qty"], row["in_qty"], row["out_qty"], row["closing_qty"]), (0, 124, 24, 100))
        self.assertEqual(row["purchase_net_cents"], 120000)
        self.assertEqual(row["sale_net_cents"], 24 * 500 - 4 * 500)
        self.assertEqual(stock["totals"]["closing_qty"], 100)

    def test_reports_validate_args(self):
        err = self.act("report_sales_summary", {"date_from": "2026-12-31", "date_to": "2026-01-01"}, ok=False)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        err = self.act("report_profit", {"group_by": "week"}, ok=False)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        err = self.act("report_inventory", {"warehouse_id": "NO-SUCH"}, ok=False)
        self.assertEqual(err["code"], "WAREHOUSE_NOT_FOUND")


class FinanceTests(BaseCase):
    def test_receipt_allocation_and_partner_account(self):
        cust_id, supp_id = self.setup_basic()
        self.act("purchase", {"sku": "A", "unit": "瓶", "quantity": 100, "unit_price_cents": 200, "partner_id": supp_id, "request_id": "pu-1"})
        s1 = self.act("sale", {"sku": "A", "unit": "瓶", "quantity": 10, "unit_price_cents": 500, "partner_id": cust_id, "request_id": "sa-1"})
        s2 = self.act("sale", {"sku": "A", "unit": "瓶", "quantity": 6, "unit_price_cents": 500, "partner_id": cust_id, "request_id": "sa-2"})
        acct = self.act("get_partner_account", {"kind": "receipt", "partner_id": cust_id})
        self.assertEqual(acct["balance_cents"], 16 * 500)
        self.assertEqual(len(acct["outstanding"]), 2)

        # 部分收款并核销第一张单
        pay = self.act("save_payment", {
            "kind": "receipt", "partner_id": cust_id, "amount_cents": 3000, "method": "wechat",
            "paid_at": "2026-12-29", "allocations": [{"document_id": s1["id"], "amount_cents": 3000}], "request_id": "pay-1",
        })
        self.assertTrue(pay["id"].startswith("SK"))
        self.assertEqual(pay["allocated_cents"], 3000)
        self.assertEqual(pay["unallocated_cents"], 0)
        acct2 = self.act("get_partner_account", {"kind": "receipt", "partner_id": cust_id})
        self.assertEqual(acct2["balance_cents"], 8000 - 3000)
        o1 = next(o for o in acct2["outstanding"] if o["document_id"] == s1["id"])
        self.assertEqual(o1["outstanding_cents"], 2000)

        # 超未结金额核销被拒绝
        err = self.act("save_payment", {
            "kind": "receipt", "partner_id": cust_id, "amount_cents": 3000,
            "allocations": [{"document_id": s1["id"], "amount_cents": 3000}], "request_id": "pay-bad",
        }, ok=False)
        self.assertEqual(err["code"], "ALLOCATION_EXCEEDS_OUTSTANDING")

        # 核销合计超过付款金额被拒绝
        err = self.act("save_payment", {
            "kind": "receipt", "partner_id": cust_id, "amount_cents": 1000,
            "allocations": [{"document_id": s2["id"], "amount_cents": 1200}], "request_id": "pay-bad2",
        }, ok=False)
        self.assertEqual(err["code"], "ALLOCATION_EXCEEDS_AMOUNT")

        # 单据往来单位不匹配被拒绝
        err = self.act("save_payment", {
            "kind": "receipt", "partner_id": supp_id, "amount_cents": 1000, "request_id": "pay-bad3",
        }, ok=False)
        self.assertEqual(err["code"], "PARTNER_KIND_MISMATCH")
        self.assertEqual(self.act("list_payments", {})["total"], 1)

        # 不核销的收款作为预收，减少余额
        pay2 = self.act("save_payment", {"kind": "receipt", "partner_id": cust_id, "amount_cents": 1000, "request_id": "pay-2"})
        self.assertEqual(pay2["allocated_cents"], 0)
        self.assertEqual(pay2["unallocated_cents"], 1000)
        acct3 = self.act("get_partner_account", {"kind": "receipt", "partner_id": cust_id})
        self.assertEqual(acct3["balance_cents"], 8000 - 3000 - 1000)

        # 幂等重放
        again = self.svc.execute("save_payment", {"kind": "receipt", "partner_id": cust_id, "amount_cents": 1000, "request_id": "pay-2"}, source="web")
        self.assertTrue(again.get("replayed"))
        self.assertEqual(again["data"]["id"], pay2["id"])

        # 作废恢复余额
        voided = self.act("void_payment", {"id": pay["id"], "reason": "录错", "request_id": "void-1"})
        self.assertEqual(voided["status"], "void")
        acct4 = self.act("get_partner_account", {"kind": "receipt", "partner_id": cust_id})
        self.assertEqual(acct4["balance_cents"], 8000 - 1000)
        o1b = next(o for o in acct4["outstanding"] if o["document_id"] == s1["id"])
        self.assertEqual(o1b["outstanding_cents"], 5000)

        totals = self.act("list_partner_accounts", {"kind": "receipt"})
        self.assertEqual(totals["items"][0]["partner_id"], cust_id)
        self.assertEqual(totals["totals"]["balance_cents"], 7000)
        self.assertEqual(totals["totals"]["paid_cents"], 1000)

    def test_supplier_payment_and_document_link(self):
        _, supp_id = self.setup_basic()
        p = self.act("purchase", {"sku": "A", "unit": "瓶", "quantity": 10, "unit_price_cents": 200, "partner_id": supp_id, "request_id": "pu-1"})
        acct = self.act("get_partner_account", {"kind": "payment", "partner_id": supp_id})
        self.assertEqual(acct["balance_cents"], 2000)
        pay = self.act("save_payment", {"kind": "payment", "partner_id": supp_id, "amount_cents": 1500, "document_id": p["id"], "request_id": "pay-1"})
        self.assertEqual(pay["kind"], "payment")
        self.assertTrue(pay["id"].startswith("FK"))
        self.assertEqual(pay["allocations"][0]["document_id"], p["id"])
        acct2 = self.act("get_partner_account", {"kind": "payment", "partner_id": supp_id})
        self.assertEqual(acct2["balance_cents"], 500)
        self.assertEqual(acct2["outstanding"][0]["outstanding_cents"], 500)

    def test_finance_validation(self):
        cust_id, supp_id = self.setup_basic()
        err = self.act("save_payment", {"kind": "receipt", "partner_id": cust_id, "amount_cents": 0, "request_id": "x1"}, ok=False)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        err = self.act("save_payment", {"kind": "receipt", "partner_id": cust_id, "amount_cents": 100, "paid_at": "2026-13-40", "request_id": "x2"}, ok=False)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        err = self.act("save_payment", {"kind": "receipt", "partner_id": "C-NOPE", "amount_cents": 100, "request_id": "x3"}, ok=False)
        self.assertEqual(err["code"], "PARTNER_NOT_FOUND")
        err = self.act("save_payment", {"kind": "receipt", "partner_id": cust_id, "amount_cents": 100, "allocations": [{"document_id": "XS-NOPE", "amount_cents": 50}], "request_id": "x4"}, ok=False)
        self.assertEqual(err["code"], "DOCUMENT_NOT_FOUND")
        err = self.act("void_payment", {"id": "SK-NOPE", "request_id": "x5"}, ok=False)
        self.assertEqual(err["code"], "PAYMENT_NOT_FOUND")


class FinanceReportsHttpTests(BaseCase):
    def test_state_and_actions_over_http(self):
        httpd = server_mod.create_server(self.db, host="127.0.0.1", port=0)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            cookie = setup_admin(base)
            req = Request(base + "/api/state", headers={"Cookie": cookie})
            with urlopen(req, timeout=8) as resp:
                state = json.loads(resp.read().decode("utf-8"))
            self.assertIn("finance", state["data"]["modules"])
            self.assertIn("reports", state["data"]["modules"])
            self.assertIn("save_payment", state["data"]["module_actions"])
            self.assertIn("report_profit", state["data"]["module_actions"])

            def post(name, args):
                req = Request(base + "/api/action", data=json.dumps({"name": name, "args": args}).encode("utf-8"),
                              headers={"Content-Type": "application/json", "Cookie": cookie}, method="POST")
                with urlopen(req, timeout=8) as r:
                    return json.loads(r.read().decode("utf-8"))

            r = post("report_inventory", {})
            self.assertTrue(r["ok"], r)
            r = post("report_sales_summary", {"group_by": "day"})
            self.assertTrue(r["ok"], r)
            r = post("list_payments", {})
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["data"]["items"], [])
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()

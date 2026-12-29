"""权限细化、操作日志与通知提醒测试（临时账本）。"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from inventory.service import InventoryService

try:
    from http_auth import setup_admin
except ImportError:
    from tests.http_auth import setup_admin

import server as server_mod


class BaseCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self._tmp.name) / "ledger.sqlite3")
        self.svc = InventoryService(self.db)
        self.httpd = None

    def tearDown(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        self._tmp.cleanup()

    def act(self, name, args, *, ok=True, dry_run=False):
        res = self.svc.execute(name, args, source="web", dry_run=dry_run)
        if ok:
            self.assertTrue(res.get("ok"), f"{name} failed: {res}")
            return res.get("data")
        self.assertFalse(res.get("ok"), f"{name} should fail: {res}")
        return res["error"]

    def seed(self):
        self.act("create_product", {"sku": "A", "name": "橙汁", "unit": "瓶", "low_stock": 5, "purchase_price_cents": 10, "sale_price_cents": 20, "request_id": "p-a"})
        c = self.act("save_partner", {"kind": "customer", "name": "青禾便利店", "request_id": "c-1"})
        s = self.act("save_partner", {"kind": "supplier", "name": "橙园批发", "request_id": "s-1"})
        return c["id"], s["id"]

    # ---- HTTP helpers ----
    def start_http(self):
        self.httpd = server_mod.create_server(self.db, host="127.0.0.1", port=0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.admin_cookie = setup_admin(self.base)
        self.addCleanup(self.httpd.shutdown)

    def call(self, path, *, method="GET", body=None, cookie=None):
        headers = {}
        if cookie:
            headers["Cookie"] = cookie
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=8) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8")), resp.headers
        except HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"raw": raw}
            return exc.code, payload, exc.headers

    def login(self, username, password):
        status, body, headers = self.call("/api/auth/login", method="POST", body={"username": username, "password": password})
        self.assertEqual(status, 200, body)
        return headers.get("Set-Cookie", "").split(";", 1)[0]

    def action(self, name, args, cookie):
        return self.call("/api/action", method="POST", body={"name": name, "args": args}, cookie=cookie)

    def admin_user_op(self, payload):
        return self.call("/api/admin/users", method="POST", body=payload, cookie=self.admin_cookie)


class PermissionTests(BaseCase):
    def test_module_warehouse_and_manager_desktop_permissions(self):
        self.start_http()
        cust_id, supp_id = self.seed()
        # 新建普通成员：关闭收付款与报表模块，仓库限定为不存在的 WH-NONE
        status, body, _ = self.admin_user_op({
            "action": "create", "username": "lisi", "display_name": "李四", "password": "Passw0rd!", "role": "member",
            "permissions": {"modules": {"finance": False, "reports": False}, "warehouse_ids": ["WH-NONE"], "desktop_access": False},
        })
        self.assertEqual(status, 200, body)
        self.assertFalse(body["data"]["user"]["permissions"]["modules"]["finance"])
        self.assertTrue(body["data"]["user"]["permissions"]["modules"]["business"])
        cookie = self.login("lisi", "Passw0rd!")

        status, state, _ = self.call("/api/state", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertFalse(state["data"]["user"]["permissions"]["modules"]["reports"])

        # 被关闭的模块动作返回 403
        status, body, _ = self.action("list_partner_accounts", {"kind": "receipt"}, cookie)
        self.assertEqual(status, 403, body)
        self.assertEqual(body["error"]["code"], "FORBIDDEN")
        status, body, _ = self.action("report_sales_summary", {}, cookie)
        self.assertEqual(status, 403, body)
        # 未关闭的业务动作正常
        status, body, _ = self.action("list_documents", {}, cookie)
        self.assertEqual(status, 200, body)
        # 仓库范围：不在授权范围的仓库操作被拒绝，仓库列表被过滤
        status, body, _ = self.action("list_locations", {"warehouse_id": "WH-DEFAULT"}, cookie)
        self.assertEqual(status, 403, body)
        status, body, _ = self.action("list_warehouses", {}, cookie)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["data"]["items"], [])
        # 操作日志仅管理员可看
        status, body, _ = self.action("list_audit_logs", {}, cookie)
        self.assertEqual(status, 403, body)
        status, body, _ = self.action("list_audit_logs", {}, self.admin_cookie)
        self.assertEqual(status, 200, body)

        # 管理员调整权限后立即生效
        user_id = body and None
        status, users, _ = self.call("/api/admin/users", cookie=self.admin_cookie)
        lisi = next(u for u in users["data"]["items"] if u["username"] == "lisi")
        status, body, _ = self.admin_user_op({
            "action": "update", "id": lisi["id"], "display_name": "李四", "role": "member",
            "permissions": {"modules": {"finance": True, "reports": True}, "warehouse_ids": [], "desktop_access": False},
        })
        self.assertEqual(status, 200, body)
        status, body, _ = self.action("list_partner_accounts", {"kind": "receipt"}, cookie)
        self.assertEqual(status, 200, body)

        # 经理默认不能用电脑端
        status, body, _ = self.admin_user_op({
            "action": "create", "username": "jingli", "display_name": "王经理", "password": "Passw0rd!", "role": "manager",
            "permissions": {"desktop_access": False},
        })
        self.assertEqual(status, 200, body)
        mgr_id = body["data"]["user"]["id"]
        mgr_cookie = self.login("jingli", "Passw0rd!")
        status, body, _ = self.call("/api/state", cookie=mgr_cookie)
        self.assertEqual(status, 403, body)
        # 开通电脑端后：可读报表/单据，但不能直接过账或采购
        status, body, _ = self.admin_user_op({
            "action": "update", "id": mgr_id, "display_name": "王经理", "role": "manager",
            "permissions": {"desktop_access": True},
        })
        self.assertEqual(status, 200, body)
        status, body, _ = self.call("/api/state", cookie=mgr_cookie)
        self.assertEqual(status, 200, body)
        status, body, _ = self.action("report_sales_summary", {}, mgr_cookie)
        self.assertEqual(status, 200, body)
        status, body, _ = self.action("purchase", {"sku": "A", "unit": "瓶", "quantity": 1, "unit_price_cents": 10, "request_id": "mgr-buy"}, mgr_cookie)
        self.assertEqual(status, 403, body)
        status, body, _ = self.action("post_doc_draft", {"id": "any"}, mgr_cookie)
        self.assertEqual(status, 403, body)

    def test_default_permissions_are_full_for_member(self):
        self.start_http()
        status, body, _ = self.admin_user_op({
            "action": "create", "username": "zhangsan", "display_name": "张三", "password": "Passw0rd!", "role": "member",
        })
        self.assertEqual(status, 200, body)
        perms = body["data"]["user"]["permissions"]
        self.assertTrue(all(perms["modules"].values()))
        self.assertEqual(perms["warehouse_ids"], [])
        self.assertFalse(perms["desktop_access"])


class OplogTests(BaseCase):
    def test_actions_and_auth_are_logged_without_secrets(self):
        self.start_http()
        cust_id, supp_id = self.seed()
        # 登录成功 / 失败
        self.login("admin", "Admin#12345")
        status, body, _ = self.call("/api/auth/login", method="POST", body={"username": "admin", "password": "wrong-pass"})
        self.assertEqual(status, 401)
        # 业务动作：通过 HTTP 记录真实操作人
        status, body, _ = self.action("save_partner", {"kind": "customer", "name": "新客户", "request_id": "op-1"}, self.admin_cookie)
        self.assertEqual(status, 200, body)
        # 幂等重放不重复记录
        status, body, _ = self.action("save_partner", {"kind": "customer", "name": "新客户", "request_id": "op-1"}, self.admin_cookie)
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("replayed"))
        # dry-run 不记录
        self.act("save_partner", {"kind": "customer", "name": "预演客户", "request_id": "op-dry"}, dry_run=True)

        status, body, _ = self.action("list_audit_logs", {"limit": 200}, self.admin_cookie)
        self.assertEqual(status, 200, body)
        items = body["data"]["items"]
        cats = {i["category"] for i in items}
        self.assertIn("auth", cats)
        self.assertIn("partner", cats)
        summaries = [i["summary"] for i in items]
        self.assertTrue(any("登录成功" in s for s in summaries), summaries)
        self.assertTrue(any("登录失败" in s for s in summaries), summaries)
        self.assertTrue(any("保存客户「新客户」" in s for s in summaries), summaries)
        self.assertFalse(any("预演客户" in s for s in summaries), summaries)
        partner_logs = [i for i in items if i["category"] == "partner" and "新客户" in i["summary"]]
        self.assertEqual(len(partner_logs), 1)
        self.assertEqual(partner_logs[0]["actor_name"], "管理员")
        # 过滤与搜索
        status, body, _ = self.action("list_audit_logs", {"category": "auth"}, self.admin_cookie)
        self.assertTrue(all(i["category"] == "auth" for i in body["data"]["items"]))
        status, body, _ = self.action("list_audit_logs", {"query": "新客户"}, self.admin_cookie)
        self.assertEqual(body["data"]["total"], 1)
        # 日志中不保存明文密码
        raw = json.dumps(items, ensure_ascii=False)
        self.assertNotIn("wrong-pass", raw)
        self.assertNotIn("Admin#12345", raw)

    def test_account_actions_logged(self):
        self.start_http()
        status, body, _ = self.admin_user_op({
            "action": "create", "username": "wangwu", "display_name": "王五", "password": "Secret#123", "role": "member",
        })
        self.assertEqual(status, 200, body)
        uid = body["data"]["user"]["id"]
        self.admin_user_op({"action": "set_password", "id": uid, "password": "Another#456"})
        self.admin_user_op({"action": "set_active", "id": uid, "active": False})
        self.admin_user_op({"action": "delete", "id": uid})
        status, body, _ = self.action("list_audit_logs", {"category": "account", "limit": 100}, self.admin_cookie)
        actions = [i["action"] for i in body["data"]["items"]]
        for expected in ("新建账号", "重置密码", "停用账号", "删除账号"):
            self.assertIn(expected, actions)
        raw = json.dumps(body["data"]["items"], ensure_ascii=False)
        self.assertNotIn("Secret#123", raw)
        self.assertNotIn("Another#456", raw)


class CreditAndNotifyTests(BaseCase):
    def test_credit_limit_blocks_sale_and_rolls_back(self):
        cust_id, supp_id = self.seed()
        self.act("save_partner", {"id": cust_id, "kind": "customer", "name": "青禾便利店", "expected_revision": 1,
                                  "credit_limit_cents": 1000, "payment_term_days": 30, "request_id": "c-credit"})
        self.act("purchase", {"sku": "A", "unit": "瓶", "quantity": 200, "unit_price_cents": 10, "partner_id": supp_id, "request_id": "pu-1"})
        s1 = self.act("sale", {"sku": "A", "unit": "瓶", "quantity": 80, "unit_price_cents": 10, "partner_id": cust_id, "request_id": "sa-1"})
        self.assertEqual(s1["total_cents"], 800)
        err = self.act("sale", {"sku": "A", "unit": "瓶", "quantity": 30, "unit_price_cents": 10, "partner_id": cust_id, "request_id": "sa-2"}, ok=False)
        self.assertEqual(err["code"], "CREDIT_LIMIT_EXCEEDED")
        self.assertEqual(err["details"]["credit_limit_cents"], 1000)
        # 失败回滚：库存未变
        st = self.act("get_stock", {"sku": "A"})
        self.assertEqual(st["stock"], 120)
        # 收款 500 后余额 300，再销售 700 达到 1000 额度可以过账
        self.act("save_payment", {"kind": "receipt", "partner_id": cust_id, "amount_cents": 500, "request_id": "pay-1"})
        s2 = self.act("sale", {"sku": "A", "unit": "瓶", "quantity": 70, "unit_price_cents": 10, "partner_id": cust_id, "request_id": "sa-3"})
        self.assertEqual(s2["total_cents"], 700)
        err2 = self.act("sale", {"sku": "A", "unit": "瓶", "quantity": 1, "unit_price_cents": 10, "partner_id": cust_id, "request_id": "sa-4"}, ok=False)
        self.assertEqual(err2["code"], "CREDIT_LIMIT_EXCEEDED")

    def test_notifications_pending_low_stock_credit_overdue_and_brief(self):
        cust_id, supp_id = self.seed()
        self.act("save_partner", {"id": cust_id, "kind": "customer", "name": "青禾便利店", "expected_revision": 1,
                                  "credit_limit_cents": 0, "payment_term_days": 30, "request_id": "c-credit"})
        self.act("purchase", {"sku": "A", "unit": "瓶", "quantity": 20, "unit_price_cents": 10, "partner_id": supp_id, "request_id": "pu-1"})
        # 低于预警线：库存 20，再销 18 → 剩 2 ≤ 5
        sale = self.act("sale", {"sku": "A", "unit": "瓶", "quantity": 18, "unit_price_cents": 30, "partner_id": cust_id, "request_id": "sa-1"})
        # 事后把信用额度调低到 100，模拟额度变更后的超限提醒
        self.act("save_partner", {"id": cust_id, "kind": "customer", "name": "青禾便利店", "expected_revision": 2,
                                  "credit_limit_cents": 100, "payment_term_days": 30, "request_id": "c-credit2"})
        # 待审核草稿
        self.act("save_doc_draft", {"kind": "sale", "partner_id": cust_id,
                                    "lines": [{"sku": "A", "unit": "瓶", "quantity": 1, "unit_price_cents": 30}],
                                    "maker": "张三", "request_id": "d-1"})
        data = self.act("get_notifications", {})
        self.assertGreaterEqual(data["counts"]["pending_drafts"], 1)
        self.assertGreaterEqual(data["counts"]["low_stock"], 1)
        low = data["low_stock"]["items"][0]
        self.assertEqual(low["sku"], "A")
        self.assertEqual(low["suggest_qty"], 8)  # 5*2 - 2
        self.assertEqual(data["pending_drafts"]["items"][0]["kind"], "sale")
        # 信用超限提醒（欠款 540 > 额度 100）
        credit_items = [i for i in data["receivables"]["items"] if i["type"] == "credit_limit"]
        self.assertTrue(credit_items, data["receivables"])
        self.assertEqual(credit_items[0]["partner_id"], cust_id)
        # 今日简报：销售净额 540，采购净额 200
        self.assertEqual(data["brief"]["today"]["sales_net_cents"], 540)
        self.assertEqual(data["brief"]["today"]["purchase_net_cents"], 200)
        self.assertEqual(data["brief"]["today"]["profit_cents"], 540 - 180)  # 成本 18×10

        # 把销售单日期改到 40 天前 → 账期 30 天逾期
        old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(timespec="microseconds")
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE wh_documents SET created_at = ? WHERE id = ?", (old, sale["id"]))
        conn.commit()
        conn.close()
        data2 = self.act("get_notifications", {})
        overdue = [i for i in data2["receivables"]["items"] if i["type"] == "overdue"]
        self.assertTrue(overdue, data2["receivables"])
        self.assertEqual(overdue[0]["document_id"], sale["id"])
        self.assertGreater(overdue[0]["overdue_days"], 0)
        self.assertEqual(overdue[0]["outstanding_cents"], 540)


if __name__ == "__main__":
    unittest.main()

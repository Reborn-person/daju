"""安卓 App 接口与角色权限测试（临时账本）。

覆盖：新角色创建与校验；Bearer token 登录/失效；HTTPS 反代 Cookie Secure；
顾客看不到任何价格、扫码可看价；顾客/经理禁止访问桌面全量接口；
经理可开单/编辑/提交待审核但不能审核；管理员通过手机接口审核过账并正确扣库存。
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.parse
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server as server_mod
from server import create_server

ADMIN = {"username": "admin", "display_name": "张三", "password": "secret123"}
PRODUCT_ARGS = {
    "sku": "P100", "name": "测试商品", "unit": "箱", "spec": "1×10",
    "barcode": "6901234567890", "purchase_price_cents": 1200, "sale_price_cents": 1880,
    "request_id": "mk-product-1",
}


class MobileApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "mobile.sqlite3"
        self.httpd = create_server(self.db_path, host="127.0.0.1", port=0)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.httpd.server_address
        self.base = f"http://{host}:{port}"
        server_mod._login_fails.clear()
        self.admin_token = self._setup_admin()
        self._seed_product()
        self._create_user("jingli", "王经理", "manager")
        self._create_user("guke", "李顾客", "customer")

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        server_mod._login_fails.clear()

    # ---------- helpers ----------
    def req(self, method: str, path: str, payload=None, *, token: str | None = None,
            cookie: str | None = None, extra_headers: dict | None = None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if token:
            headers["Authorization"] = "Bearer " + token
        if cookie:
            headers["Cookie"] = cookie
        if extra_headers:
            headers.update(extra_headers)
        request = Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=8) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8")), resp.headers
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read().decode("utf-8")), e.headers

    def _setup_admin(self) -> str:
        status, res, headers = self.req("POST", "/api/auth/setup", ADMIN)
        self.assertEqual(status, 200, res)
        token = res["data"].get("token")
        self.assertTrue(token)
        self.assertIn("daju_session=", headers.get("Set-Cookie", ""))
        return token

    def _seed_product(self) -> None:
        status, res, _ = self.req("POST", "/api/action", {"name": "create_product", "args": PRODUCT_ARGS}, token=self.admin_token)
        self.assertEqual(status, 200, res)
        status, res, _ = self.req("POST", "/api/action", {
            "name": "purchase",
            "args": {"sku": "P100", "unit": "箱", "quantity": 10, "unit_price_cents": 1200, "request_id": "mk-purchase-1"},
        }, token=self.admin_token)
        self.assertEqual(status, 200, res)

    def _create_user(self, username: str, display: str, role: str) -> None:
        status, res, headers = self.req("POST", "/api/admin/users", {
            "action": "create", "username": username, "display_name": display, "password": "secret123", "role": role,
        }, token=self.admin_token)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["user"]["role"], role)

    def _login_token(self, username: str, password: str = "secret123") -> str:
        status, res, _ = self.req("POST", "/api/auth/login", {"username": username, "password": password})
        self.assertEqual(status, 200, res)
        token = res["data"].get("token")
        self.assertTrue(token)
        return token

    # ---------- tests ----------
    def test_roles_and_bearer_login_and_secure_cookie(self) -> None:
        status, res, _ = self.req("POST", "/api/admin/users", {
            "action": "create", "username": "badrole", "display_name": "错角色", "password": "secret123", "role": "boss",
        }, token=self.admin_token)
        self.assertEqual(status, 400, res)
        self.assertEqual(res["error"]["code"], "INVALID_ROLE")

        manager_token = self._login_token("jingli")
        status, res, _ = self.req("GET", "/api/m/bootstrap", token=manager_token)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["user"]["role"], "manager")
        self.assertEqual(res["data"]["user"]["role_label"], "经理")
        self.assertTrue(res["data"]["caps"]["view_prices"])
        self.assertFalse(res["data"]["caps"]["approve"])
        self.assertEqual(res["data"]["default_warehouse_id"], "WH-DEFAULT")
        self.assertTrue(any(w["id"] == "WH-DEFAULT" for w in res["data"]["warehouses"]))

        # Bearer 登出后 token 立即失效
        status, res, _ = self.req("POST", "/api/auth/logout", {}, token=manager_token)
        self.assertEqual(status, 200, res)
        status, res, _ = self.req("GET", "/api/m/bootstrap", token=manager_token)
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED, res)

        # 反向代理 HTTPS 时会话 Cookie 自动加 Secure
        status, res, headers = self.req("POST", "/api/auth/login", {"username": "admin", "password": "secret123"},
                                        extra_headers={"X-Forwarded-Proto": "https"})
        self.assertEqual(status, 200, res)
        self.assertIn("Secure", headers.get("Set-Cookie", ""))

    def test_scan_resolves_packaging_unit_barcode(self) -> None:
        svc = self.httpd.app.service
        save = svc.execute("save_product_unit", {
            "sku": "P100", "unit": "提", "unit_factor": 5, "barcode": "Box-AbC-001", "request_id": "unit-bc-1",
        }, source="web")
        self.assertTrue(save.get("ok"), save)
        token = self._login_token("guke")
        # 扫包装单位条码（大小写不敏感）也能查到商品，并返回匹配的包装单位
        status, res, _ = self.req("GET", "/api/m/scan?code=box-abc-001", token=token)
        self.assertEqual(status, 200, res)
        prod = res["data"]["product"]
        self.assertEqual(prod["sku"], "P100")
        self.assertEqual(prod["sale_price_cents"], 1880)
        self.assertEqual(prod["stock"], 10)
        scan = res["data"]["scan"]
        self.assertEqual(scan["matched_by"], "unit_barcode")
        self.assertEqual(scan["matched_unit"], "提")
        self.assertEqual(scan["unit_factor"], 5)
        self.assertEqual(scan["base_unit"], "箱")
        self.assertEqual(scan["matched_barcode"], "Box-AbC-001")
        self.assertGreater(scan["unit_price_cents"], 0)
        # 商品条码 → 同一商品，单位为基础单位
        status, res, _ = self.req("GET", "/api/m/scan?code=6901234567890", token=token)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["product"]["sku"], "P100")
        self.assertEqual(res["data"]["scan"]["matched_by"], "product_barcode")
        self.assertEqual(res["data"]["scan"]["matched_unit"], "箱")
        self.assertEqual(res["data"]["scan"]["unit_factor"], 1)
        # 商品编码（内部二维码）→ 同一商品，单位为基础单位
        status, res, _ = self.req("GET", "/api/m/scan?code=P100", token=token)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["product"]["sku"], "P100")
        self.assertEqual(res["data"]["scan"]["matched_by"], "sku")
        self.assertEqual(res["data"]["scan"]["matched_unit"], "箱")

    def test_customer_sees_stock_only_and_scan_reveals_price(self) -> None:
        token = self._login_token("guke")
        status, res, _ = self.req("GET", "/api/m/bootstrap", token=token)
        self.assertEqual(status, 200, res)
        self.assertFalse(res["data"]["caps"]["view_prices"])
        self.assertFalse(res["data"]["caps"]["manage_drafts"])

        status, res, _ = self.req("GET", "/api/m/products", token=token)
        self.assertEqual(status, 200, res)
        data = res["data"]
        self.assertFalse(data["price_visible"])
        items = data["items"]
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual((item["sku"], item["stock"]), ("P100", 10))
        for key in item:
            self.assertFalse(key.endswith("_cents"), key)
            self.assertNotIn("price", key)
        self.assertNotIn("purchase_price", json.dumps(res, ensure_ascii=False))

        status, res, _ = self.req("GET", "/api/m/product?sku=P100", token=token)
        self.assertEqual(status, 200, res)
        self.assertNotIn("sale_price_cents", res["data"]["product"])

        # 扫码看价：扫条码或 SKU 都能看到售价
        for code in ("6901234567890", "P100"):
            status, res, _ = self.req("GET", "/api/m/scan?code=" + code, token=token)
            self.assertEqual(status, 200, res)
            prod = res["data"]["product"]
            self.assertEqual(prod["sale_price_cents"], 1880)
            self.assertEqual(prod["stock"], 10)
            self.assertNotIn("purchase_price_cents", json.dumps(res, ensure_ascii=False))

        # 扫码不存在的商品
        status, res, _ = self.req("GET", "/api/m/scan?code=NOPE", token=token)
        self.assertEqual(status, HTTPStatus.NOT_FOUND, res)
        self.assertEqual(res["error"]["code"], "PRODUCT_NOT_FOUND")

        # 顾客被挡在桌面全量接口和经理接口之外
        for method, path, payload in [
            ("GET", "/api/state", None),
            ("GET", "/api/warehouse/state", None),
            ("GET", "/api/admin/users", None),
            ("POST", "/api/action", {"name": "list_products", "args": {}}),
            ("POST", "/api/chat", {"message": "查库存", "request_id": "cust-chat"}),
            ("GET", "/api/m/drafts", None),
            ("POST", "/api/m/quote", {"sku": "P100", "unit": "箱", "quantity": 1}),
            ("POST", "/api/m/drafts/save", {"request_id": "x", "kind": "sale", "lines": []}),
        ]:
            status, body, _ = self.req(method, path, payload, token=token)
            self.assertEqual(status, HTTPStatus.FORBIDDEN, (method, path, body))
            self.assertEqual(body["error"]["code"], "FORBIDDEN", (method, path))

    def test_manager_can_quote_save_and_edit_but_not_approve(self) -> None:
        token = self._login_token("jingli")
        status, res, _ = self.req("GET", "/api/m/products", token=token)
        self.assertEqual(status, 200, res)
        self.assertTrue(res["data"]["price_visible"])
        prod = res["data"]["items"][0]
        self.assertEqual(prod["sale_price_cents"], 1880)
        self.assertNotIn("purchase_price", json.dumps(res, ensure_ascii=False))

        status, res, _ = self.req("GET", "/api/m/options?kind=sale&sku=P100&warehouse_id=WH-DEFAULT", token=token)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["default_unit"], "箱")
        self.assertTrue(any(u["unit"] == "箱" for u in res["data"]["units"]))
        self.assertTrue(any(loc["id"] == "DEFAULT" for loc in res["data"]["locations"]))

        status, res, _ = self.req("GET", "/api/m/partners?kind=customer", token=token)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["kind"], "customer")

        # 经理被挡在桌面接口和过账之外
        for method, path, payload in [
            ("GET", "/api/state", None),
            ("POST", "/api/action", {"name": "post_doc_draft", "args": {"id": "DR-x", "request_id": "r"}}),
            ("POST", "/api/chat", {"message": "你好", "request_id": "mgr-chat"}),
            ("GET", "/api/admin/users", None),
        ]:
            status, body, _ = self.req(method, path, payload, token=token)
            self.assertEqual(status, HTTPStatus.FORBIDDEN, (method, path, body))

        # 新建销售草稿（手输价）→ 待审核
        status, res, _ = self.req("POST", "/api/m/drafts/save", {
            "request_id": "mgr-save-1", "kind": "sale", "warehouse_id": "WH-DEFAULT",
            "maker": "伪造姓名", "note": "手机开单",
            "lines": [{"sku": "P100", "unit": "箱", "quantity": 2, "unit_price_cents": 1880, "price_mode": "manual"}],
        }, token=token)
        self.assertEqual(status, 200, res)
        draft = res["data"]["draft"]
        self.assertEqual(draft["status"], "pending")
        self.assertEqual(draft["maker"], "王经理")
        self.assertEqual(draft["total_cents"], 3760)
        draft_id = draft["id"]
        rev = draft["revision"]

        # 不支持的手机端单据类型
        status, res, _ = self.req("POST", "/api/m/drafts/save", {
            "request_id": "mgr-save-transfer", "kind": "transfer",
            "lines": [{"sku": "P100", "quantity": 1}],
        }, token=token)
        self.assertEqual(status, 400, res)
        self.assertEqual(res["error"]["code"], "MOBILE_KIND_UNSUPPORTED")

        status, res, _ = self.req("GET", "/api/m/drafts?status=pending", token=token)
        self.assertEqual(status, 200, res)
        self.assertTrue(any(d["id"] == draft_id and d["editable"] for d in res["data"]["items"]))
        self.assertGreaterEqual(res["data"]["counts"]["pending"], 1)

        # 单据查询：按单名/商品关键词与日期筛选
        status, res, _ = self.req("GET", "/api/m/drafts?status=pending&q=" + urllib.parse.quote("销售出库"), token=token)
        self.assertEqual(status, 200, res)
        self.assertTrue(any(d["id"] == draft_id for d in res["data"]["items"]))
        status, res, _ = self.req("GET", "/api/m/drafts?status=pending&q=" + urllib.parse.quote("测试商品"), token=token)
        self.assertTrue(any(d["id"] == draft_id for d in res["data"]["items"]))
        status, res, _ = self.req("GET", "/api/m/drafts?status=pending&q=" + urllib.parse.quote("不存在的商品"), token=token)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["items"], [])
        today = datetime.fromisoformat(draft["created_at"].replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
        status, res, _ = self.req("GET", f"/api/m/drafts?status=pending&date_from={today}&date_to={today}", token=token)
        self.assertTrue(any(d["id"] == draft_id for d in res["data"]["items"]))
        status, res, _ = self.req("GET", "/api/m/drafts?status=pending&date_to=2000-01-01", token=token)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["items"], [])

        status, res, _ = self.req("GET", "/api/m/draft?id=" + draft_id, token=token)
        self.assertEqual(status, 200, res)
        self.assertTrue(res["data"]["draft"]["editable"])

        # 经理编辑草稿
        status, res, _ = self.req("POST", "/api/m/drafts/save", {
            "request_id": "mgr-save-2", "id": draft_id, "kind": "sale", "expected_revision": rev,
            "warehouse_id": "WH-DEFAULT", "note": "改数量",
            "lines": [{"sku": "P100", "unit": "箱", "quantity": 3, "unit_price_cents": 1880, "price_mode": "manual"}],
        }, token=token)
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["draft"]["revision"], rev + 1)
        self.assertEqual(res["data"]["draft"]["total_cents"], 5640)

        # 经理不能审核
        status, res, _ = self.req("POST", "/api/m/drafts/approve", {"id": draft_id, "request_id": "mgr-appr"}, token=token)
        self.assertEqual(status, HTTPStatus.FORBIDDEN, res)
        self.assertEqual(res["error"]["code"], "FORBIDDEN")

        # 库存未动
        status, res, _ = self.req("GET", "/api/m/products", token=token)
        self.assertEqual(res["data"]["items"][0]["stock"], 10)

    def test_admin_approves_mobile_draft_and_stock_updates(self) -> None:
        mgr = self._login_token("jingli")
        status, res, _ = self.req("POST", "/api/m/drafts/save", {
            "request_id": "mgr-approve-save", "kind": "sale", "warehouse_id": "WH-DEFAULT",
            "lines": [{"sku": "P100", "unit": "箱", "quantity": 3, "unit_price_cents": 1880, "price_mode": "manual"}],
        }, token=mgr)
        self.assertEqual(status, 200, res)
        draft = res["data"]["draft"]

        status, res, _ = self.req("POST", "/api/m/drafts/approve", {
            "id": draft["id"], "expected_revision": draft["revision"], "request_id": "adm-appr-1",
        }, token=self.admin_token)
        self.assertEqual(status, 200, res)
        doc = res["data"]["document"]
        self.assertEqual(doc["id"], draft["doc_no"])
        self.assertEqual(doc.get("reviewer"), "张三")
        self.assertEqual(res["data"]["document_id"], draft["doc_no"])

        # 库存已被扣减 10 - 3 = 7，顾客端看到的数量同步变化且仍看不到价格
        cust = self._login_token("guke")
        status, res, _ = self.req("GET", "/api/m/products", token=cust)
        self.assertEqual(res["data"]["items"][0]["stock"], 7)
        self.assertNotIn("sale_price_cents", res["data"]["items"][0])

        # 草稿状态变为已过账，不能再编辑
        status, res, _ = self.req("GET", "/api/m/drafts?status=posted", token=mgr)
        self.assertTrue(any(d["id"] == draft["id"] and d["status"] == "posted" for d in res["data"]["items"]))
        status, res, _ = self.req("POST", "/api/m/drafts/save", {
            "request_id": "mgr-edit-posted", "id": draft["id"], "expected_revision": draft["revision"] + 1,
            "kind": "sale", "lines": [{"sku": "P100", "unit": "箱", "quantity": 1, "unit_price_cents": 1880}],
        }, token=mgr)
        self.assertEqual(status, 400, res)
        self.assertEqual(res["error"]["code"], "DRAFT_NOT_EDITABLE")


if __name__ == "__main__":
    unittest.main()

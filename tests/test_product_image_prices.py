"""商品详情：图片上传/读取/移除 与 4 个参考价快捷保存测试（临时账本）。"""

from __future__ import annotations

import base64
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from inventory.service import InventoryService

try:
    from http_auth import setup_admin
except ImportError:
    from tests.http_auth import setup_admin

import server as server_mod

PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2Z0sAAAAASUVORK5CYII="


class ProductImageAndPriceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self._tmp.name) / "shop.sqlite3")
        self.svc = InventoryService(self.db)
        res = self.svc.execute("create_product", {
            "sku": "PIMG-1", "name": "带图片商品", "unit": "瓶", "sale_price_cents": 500, "request_id": "p-1",
        }, source="web")
        self.assertTrue(res.get("ok"), res)
        self.httpd = server_mod.create_server(self.db, host="127.0.0.1", port=0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.cookie = setup_admin(self.base)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _post(self, path, body, cookie=None):
        headers = {"Content-Type": "application/json", "Cookie": cookie or self.cookie}
        req = Request(self.base + path, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def _get(self, path, cookie=None):
        req = Request(self.base + path, headers={"Cookie": cookie or self.cookie})
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, resp.read(), resp.headers.get("Content-Type", "")
        except HTTPError as exc:
            return exc.code, exc.read(), exc.headers.get("Content-Type", "")

    def _act(self, name, args, cookie=None):
        return self._post("/api/action", {"name": name, "args": args}, cookie)

    def test_upload_get_replace_remove_image(self):
        # 初始无图片
        status, data, _ = self._get("/api/product-image?sku=PIMG-1")
        self.assertEqual(status, 404)
        # 上传 PNG
        status, body = self._post("/api/product-image", {"sku": "PIMG-1", "image_base64": PNG_B64, "mime_type": "image/png"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["data"]["has_image"])
        img_file = body["data"]["image_file"]
        self.assertTrue(img_file.endswith(".png"))
        image_dir = Path(self._tmp.name) / "product_images" / "shop"
        self.assertTrue((image_dir / img_file).is_file())
        # 读取图片
        status, raw, ctype = self._get("/api/product-image?sku=PIMG-1")
        self.assertEqual(status, 200)
        self.assertEqual(raw, base64.b64decode(PNG_B64))
        self.assertIn("image/png", ctype)
        # 商品状态包含图片标记
        status, raw_state, _ = self._get("/api/state")
        self.assertEqual(status, 200)
        state = json.loads(raw_state.decode("utf-8"))
        prod = next(p for p in state["data"]["products"] if p["sku"] == "PIMG-1")
        self.assertEqual(prod["image_file"], img_file)
        self.assertTrue(prod["image_updated_at"])
        # 再次上传（data URL 形式）替换图片，旧文件被清理
        status, body2 = self._post("/api/product-image", {
            "sku": "PIMG-1", "image_base64": "data:image/png;base64," + PNG_B64,
        })
        self.assertEqual(status, 200, body2)
        self.assertEqual(len(list(image_dir.glob("*.png"))), 1)
        # 移除图片
        status, body3 = self._post("/api/product-image", {"sku": "PIMG-1", "remove": True})
        self.assertEqual(status, 200, body3)
        self.assertFalse(body3["data"]["has_image"])
        status, _, _ = self._get("/api/product-image?sku=PIMG-1")
        self.assertEqual(status, 404)
        self.assertEqual(list(image_dir.glob("*.png")), [])
        # 审计日志有记录
        res = self.svc.execute("list_audit_logs", {"query": "商品图片"}, source="web")
        self.assertTrue(res["ok"], res)
        actions = [i["action"] for i in res["data"]["items"]]
        self.assertIn("上传商品图片", actions)
        self.assertIn("移除商品图片", actions)

    def test_image_upload_validation(self):
        status, body = self._post("/api/product-image", {"sku": "NOPE", "image_base64": PNG_B64, "mime_type": "image/png"})
        self.assertEqual(status, 404, body)
        self.assertEqual(body["error"]["code"], "PRODUCT_NOT_FOUND")
        status, body = self._post("/api/product-image", {"sku": "PIMG-1", "image_base64": "abc", "mime_type": "application/pdf"})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "INVALID_ARGUMENT")
        status, body = self._post("/api/product-image", {"sku": "PIMG-1", "image_base64": "!!!notbase64!!!", "mime_type": "image/png"})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "INVALID_IMAGE")

    def test_four_prices_inline_save(self):
        # 模拟详情抽屉「保存价格」：一次提交四个参考价
        status, body = self._act("save_catalog_product", {
            "sku": "PIMG-1", "expected_revision": 1, "request_id": "price-1",
            "sale_price_cents": 650, "sale_price2_cents": 580,
            "min_sale_price_cents": 500, "purchase_price_cents": 420,
        })
        self.assertEqual(status, 200, body)
        data = body["data"]
        self.assertEqual(data["sale_price_cents"], 650)
        self.assertEqual(data["sale_price2_cents"], 580)
        self.assertEqual(data["min_sale_price_cents"], 500)
        self.assertEqual(data["purchase_price_cents"], 420)
        self.assertEqual(data["catalog_revision"], 2)
        # 清空部分价格（null）
        status, body = self._act("save_catalog_product", {
            "sku": "PIMG-1", "expected_revision": 2, "request_id": "price-2",
            "sale_price2_cents": None, "min_sale_price_cents": 0,
        })
        self.assertEqual(status, 200, body)
        data = body["data"]
        self.assertIsNone(data["sale_price2_cents"])
        self.assertEqual(data["min_sale_price_cents"], 0)
        self.assertEqual(data["sale_price_cents"], 650)
        # 过期版本被拒绝
        status, body = self._act("save_catalog_product", {
            "sku": "PIMG-1", "expected_revision": 1, "request_id": "price-3", "sale_price_cents": 700,
        })
        self.assertEqual(status, 400, body)
        self.assertRegex(body["error"]["code"], "REVISION")


if __name__ == "__main__":
    unittest.main()

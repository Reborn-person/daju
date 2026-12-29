"""AI 图片识别开单、经营分析与报表工具接入测试（不联络真实模型）。"""

from __future__ import annotations

import base64
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from inventory.service import InventoryService
from ai import vision

try:
    from http_auth import setup_admin
except ImportError:
    from tests.http_auth import setup_admin

import server as server_mod


class VisionUnitTests(unittest.TestCase):
    def test_extract_json_object_handles_fences_and_text(self):
        data = vision.extract_json_object('说明文字\n```json\n{"kind":"sale","items":[{"name":"橙汁"}]}\n```\n谢谢')
        self.assertEqual(data["kind"], "sale")
        self.assertEqual(data["items"][0]["name"], "橙汁")
        with self.assertRaises(vision.AIAssistError) as ctx:
            vision.extract_json_object("不是 JSON")
        self.assertEqual(ctx.exception.code, "OCR_PARSE_ERROR")

    def test_match_products_exact_and_candidates(self):
        products = [
            {"sku": "A1", "name": "脐橙", "unit": "箱", "spec": "5kg", "sale_price_cents": 6500, "purchase_price_cents": 5000},
            {"sku": "A2", "name": "脐橙礼盒", "unit": "盒", "sale_price_cents": 9900, "purchase_price_cents": 7000},
            {"sku": "B1", "name": "橙汁", "unit": "瓶", "sale_price_cents": 500, "purchase_price_cents": 300},
            {"sku": "C1", "name": "同名商品", "unit": "个"},
            {"sku": "C2", "name": "同名商品", "unit": "个"},
        ]
        items = vision.match_products(products, [
            {"name": "脐橙", "quantity": "3", "unit": "箱", "unit_price_yuan": "65"},
            {"sku": "b1", "name": "随便写的", "quantity": 2, "unit": "瓶"},
            {"name": "橙汁饮料", "quantity": 1, "unit": "瓶"},
            {"name": "同名商品", "quantity": 1},
            {"name": "不存在的商品", "quantity": 1},
        ])
        self.assertEqual(items[0]["matched_sku"], "A1")
        self.assertEqual(items[0]["match_type"], "exact_name")
        self.assertEqual(items[0]["quantity"], 3)
        self.assertEqual(items[0]["unit_price_yuan"], 65.0)
        self.assertEqual(items[1]["matched_sku"], "B1")
        self.assertEqual(items[1]["match_type"], "exact_sku")
        # 模糊匹配只给候选，不直接确定
        self.assertIsNone(items[2]["matched_sku"])
        self.assertIn("B1", [c["sku"] for c in items[2]["candidates"]])
        # 同名多 SKU 只给候选不猜
        self.assertIsNone(items[3]["matched_sku"])
        self.assertEqual(sorted(c["sku"] for c in items[3]["candidates"]), ["C1", "C2"])
        self.assertIsNone(items[4]["matched_sku"])

    def test_call_llm_text_protocols(self):
        cfg = {"base_url": "https://api.example.com/v1", "api_key": "sk-test-secret", "model": "gpt-4o", "protocol": "openai-compatible"}
        captured = {}

        def fake_post(url, *, headers, payload, timeout, transport=None):
            captured.clear()
            captured.update({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
            return {"status": 200, "json": {"choices": [{"message": {"content": "识别结果"}}]}, "text": ""}

        with patch.object(vision, "_http_post", side_effect=fake_post):
            text = vision.call_llm_text(cfg, "system", "user", image_b64=base64.b64encode(b"img").decode(), image_mime="image/png")
        self.assertEqual(text, "识别结果")
        self.assertTrue(captured["url"].endswith("/chat/completions"))
        content = captured["payload"]["messages"][1]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))

        # Anthropic Messages
        cfg_a = {"base_url": "https://api.example.com", "api_key": "sk-a", "model": "claude-sonnet-4", "protocol": "anthropic-messages"}
        def fake_anth(url, *, headers, payload, timeout, transport=None):
            captured.clear(); captured.update({"url": url, "headers": headers, "payload": payload})
            return {"status": 200, "json": {"content": [{"type": "text", "text": "分析文本"}]}, "text": ""}
        with patch.object(vision, "_http_post", side_effect=fake_anth):
            text = vision.call_llm_text(cfg_a, "sys", "user", image_b64="abc", image_mime="image/jpeg")
        self.assertEqual(text, "分析文本")
        self.assertTrue(captured["url"].endswith("/v1/messages"))
        self.assertEqual(captured["headers"]["x-api-key"], "sk-a")
        self.assertEqual(captured["payload"]["messages"][0]["content"][0]["type"], "image")

        # OpenAI Responses
        cfg_r = {"base_url": "https://api.example.com/v1", "api_key": "sk-r", "model": "gpt-5", "protocol": "openai-responses"}
        def fake_resp(url, *, headers, payload, timeout, transport=None):
            captured.clear(); captured.update({"url": url, "payload": payload})
            return {"status": 200, "json": {"output": [{"type": "message", "content": [{"type": "output_text", "text": "responses 文本"}]}]}, "text": ""}
        with patch.object(vision, "_http_post", side_effect=fake_resp):
            text = vision.call_llm_text(cfg_r, "sys", "user")
        self.assertEqual(text, "responses 文本")
        self.assertTrue(captured["url"].endswith("/responses"))

    def test_call_llm_text_error_redacts_key_and_requires_config(self):
        with self.assertRaises(vision.AIAssistError) as ctx:
            vision.call_llm_text(None, "s", "u")
        self.assertEqual(ctx.exception.code, "AI_NOT_CONFIGURED")
        cfg = {"base_url": "https://x.example/v1", "api_key": "sk-super-secret", "model": "gpt-4o", "protocol": "openai-compatible"}
        def fail(url, *, headers, payload, timeout, transport=None):
            return {"status": 401, "json": {"error": "bad key sk-super-secret"}, "text": ""}
        with patch.object(vision, "_http_post", side_effect=fail):
            with self.assertRaises(vision.AIAssistError) as ctx2:
                vision.call_llm_text(cfg, "s", "u")
        self.assertEqual(ctx2.exception.code, "MODEL_REQUEST_ERROR")
        self.assertNotIn("sk-super-secret", ctx2.exception.message)

    def test_vision_capability_check(self):
        # 目录标记为不支持视觉的型号应提前拒绝
        with self.assertRaises(vision.AIAssistError) as ctx:
            vision.check_vision_capability("deepseek-v4-pro")
        self.assertEqual(ctx.exception.code, "VISION_UNSUPPORTED")
        # 支持视觉的型号不报错
        vision.check_vision_capability("gpt-4o")

    def test_report_tools_registered_for_ai(self):
        from ai.tools import TOOL_SPECS
        for name in ("report_sales_summary", "report_purchase_summary", "report_profit", "report_inventory", "report_stock_summary"):
            self.assertIn(name, TOOL_SPECS)
            self.assertFalse(TOOL_SPECS[name].is_write)


class AIEndpointsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self._tmp.name) / "ai.sqlite3")
        self.svc = InventoryService(self.db)
        self._seed()
        self.httpd = server_mod.create_server(self.db, host="127.0.0.1", port=0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.cookie = setup_admin(self.base)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _seed(self):
        svc = self.svc
        def run(name, args):
            res = svc.execute(name, args, source="web")
            assert res.get("ok"), (name, res)
            return res["data"]
        run("create_product", {"sku": "ORANGE-001", "name": "脐橙", "unit": "箱", "low_stock": 5, "purchase_price_cents": 5000, "sale_price_cents": 6500, "request_id": "p"})
        cust = run("save_partner", {"kind": "customer", "name": "青禾便利店", "request_id": "c"})
        supp = run("save_partner", {"kind": "supplier", "name": "橙园批发", "request_id": "s"})
        run("purchase", {"sku": "ORANGE-001", "unit": "箱", "quantity": 20, "unit_price_cents": 5000, "partner_id": supp["id"], "request_id": "pu"})
        run("sale", {"sku": "ORANGE-001", "unit": "箱", "quantity": 3, "unit_price_cents": 6500, "partner_id": cust["id"], "request_id": "sa"})

    def _post(self, path, body, cookie=None):
        headers = {"Content-Type": "application/json"}
        if cookie or self.cookie:
            headers["Cookie"] = cookie or self.cookie
        req = Request(self.base + path, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_ocr_order_endpoint_with_mock_model(self):
        cfg = {"base_url": "https://api.example.com/v1", "api_key": "sk-test", "model": "gpt-4o", "protocol": "openai-compatible", "configured": True}
        model_reply = {
            "kind": "sale", "partner": "青禾便利店", "note": "送货单 001",
            "items": [
                {"name": "脐橙", "quantity": 2, "unit": "箱", "unit_price_yuan": 65},
                {"name": "未知商品", "quantity": 1, "unit": "件", "unit_price_yuan": None},
            ],
        }
        fake_resp = {"status": 200, "json": {"choices": [{"message": {"content": "```json\n" + json.dumps(model_reply, ensure_ascii=False) + "\n```"}}]}, "text": ""}
        with patch.object(server_mod, "effective_ai_config", return_value=cfg), \
             patch.object(vision, "_http_post", return_value=fake_resp) as mock_post:
            status, body = self._post("/api/ai/ocr_order", {"image_base64": base64.b64encode(b"fakeimg").decode(), "mime_type": "image/jpeg"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        data = body["data"]
        self.assertEqual(data["kind"], "sale")
        self.assertEqual(data["partner"], "青禾便利店")
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(data["items"][0]["matched_sku"], "ORANGE-001")
        self.assertEqual(data["items"][0]["quantity"], 2)
        self.assertIsNone(data["items"][1]["matched_sku"])
        self.assertTrue(mock_post.called)

    def test_ocr_order_errors(self):
        # 未配置模型
        with patch.object(server_mod, "effective_ai_config", return_value={"configured": False, "base_url": "", "api_key": "", "model": "", "protocol": "openai-compatible"}):
            status, body = self._post("/api/ai/ocr_order", {"image_base64": "aGVsbG8=", "mime_type": "image/jpeg"})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "AI_NOT_CONFIGURED")
        # 非法 mime
        status, body = self._post("/api/ai/ocr_order", {"image_base64": "aGVsbG8=", "mime_type": "application/pdf"})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "INVALID_ARGUMENT")
        # 缺少图片
        status, body = self._post("/api/ai/ocr_order", {})
        self.assertEqual(status, 400, body)

    def test_analyze_endpoint_with_mock_model(self):
        cfg = {"base_url": "https://api.example.com/v1", "api_key": "sk-test", "model": "gpt-4o", "protocol": "openai-compatible", "configured": True}
        fake_resp = {"status": 200, "json": {"choices": [{"message": {"content": "【经营概览】\n测试分析报告"}}]}, "text": ""}
        with patch.object(server_mod, "effective_ai_config", return_value=cfg), \
             patch.object(vision, "_http_post", return_value=fake_resp) as mock_post:
            status, body = self._post("/api/ai/analyze", {"date_from": "2026-01-01", "date_to": "2026-12-31"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertIn("测试分析报告", body["data"]["report"])
        self.assertEqual(body["data"]["date_from"], "2026-01-01")
        self.assertEqual(body["data"]["totals"]["sales_net_cents"], 19500)
        self.assertEqual(body["data"]["totals"]["profit_cents"], 4500)
        # 发给模型的数据包含报表关键字段，而不是让模型自己猜
        sent = mock_post.call_args.kwargs["payload"]["messages"][1]["content"]
        self.assertIn("19500", sent)
        self.assertIn("ORANGE-001", sent)
        self.assertIn("top_products", sent)

    def test_analyze_validates_dates_and_config(self):
        status, body = self._post("/api/ai/analyze", {"date_from": "2026-13-40"})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "INVALID_ARGUMENT")
        with patch.object(server_mod, "effective_ai_config", return_value={"configured": False, "base_url": "", "api_key": "", "model": "", "protocol": "openai-compatible"}):
            status, body = self._post("/api/ai/analyze", {})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "AI_NOT_CONFIGURED")


if __name__ == "__main__":
    unittest.main()

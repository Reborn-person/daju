"""server.py 本机宿主接入测试。

- 旧有用例使用临时目录下的 sqlite（demo=True）验证旧契约：state 字段、旧动作、体积/路径安全、本机绑定。
- 新仓库/模块契约用内存 Stub 注入 InventoryApp（隔离后端目录 inventory/warehouse 尚未合并的情况），
  不读写 data/*.sqlite3，也不把替身通过视为后端 02 已联测。
"""

from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

import server as server_mod
from server import ALLOWED_ACTIONS, InventoryRequestHandler, create_server
try:
    from http_auth import setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import setup_admin


class StubWarehouseService:
    """模拟已合并仓库后端的 InventoryService 接口（仅用于隔离验证 HTTP 接入层）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, str, bool]] = []
        self.warehouses = [
            {"id": "WH-A", "code": "WH-A", "name": "甲仓", "active": True, "layout_revision": 3},
            {"id": "WH-B", "code": "WH-B", "name": "乙仓", "active": True, "layout_revision": 1},
        ]

    def _handlers(self) -> dict:
        return {
            "list_warehouses": 1,
            "save_warehouse": 1,
            "get_warehouse_map": 1,
            "save_warehouse_layout": 1,
            "get_location_stock": 1,
            "list_warehouse_movements": 1,
            "purchase": 1,
            "sale": 1,
            "transfer_stock": 1,
            "stocktake": 1,
            "return_goods": 1,
            "list_documents": 1,
            "get_document": 1,
            "list_movements": 1,
        }

    def execute(self, name: str, args: dict, *, source: str = "web", dry_run: bool = False) -> dict:
        self.calls.append((name, copy.deepcopy(args), source, dry_run))
        if name == "list_products":
            return {"ok": True, "data": {"items": [{"sku": "W1", "name": "水", "unit": "瓶", "stock": 10}]}}
        if name == "list_documents":
            return {"ok": True, "data": {"items": []}}
        if name == "list_movements":
            return {"ok": True, "data": {"items": []}}
        if name == "list_warehouses":
            return {"ok": True, "data": {"items": copy.deepcopy(self.warehouses)}}
        if name == "get_warehouse_map":
            wid = args.get("warehouse_id")
            if wid not in ("WH-A", "WH-B"):
                return {"ok": False, "error": {"code": "WAREHOUSE_NOT_FOUND", "message": f"仓库不存在：{wid}"}}
            return {"ok": True, "data": {
                "warehouse": next(w for w in self.warehouses if w["id"] == wid),
                "layout_revision": 3 if wid == "WH-A" else 1,
                "locations": [{"id": f"{wid}-01", "warehouse_id": wid, "code": f"{wid}-01"}],
                "summary": {"occupied": 1},
            }}
        if name in ("transfer_stock", "stocktake", "return_goods", "save_warehouse", "save_warehouse_layout"):
            return {"ok": True, "data": {"id": "DOC-STUB-1", "kind": name, "total_cents": 0}, "source_echo": source}
        return {"ok": True, "data": {"items": []}}


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.httpd = create_server(self.root / "book.sqlite3", demo=True, host="127.0.0.1", port=0)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.httpd.server_address
        self.base = f"http://{host}:{port}"
        # 鉴权后的接口都要带会话 Cookie：先通过真实接口创建管理员
        self.cookie = setup_admin(self.base)

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def get(self, path: str, *, headers: dict | None = None) -> tuple[int, object]:
        merged = dict(headers or {})
        merged.setdefault("Cookie", self.cookie)
        req = Request(self.base + path, headers=merged, method="GET")
        try:
            with urlopen(req, timeout=5) as response:
                raw = response.read().decode("utf-8")
                try:
                    body = json.loads(raw)
                except json.JSONDecodeError:
                    body = raw
                return response.status, body
        except HTTPError as response:
            with response:
                raw = response.read().decode("utf-8")
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = raw
            return response.code, body

    def post_raw(self, path: str, data: bytes, content_type: str = "application/json", *, cookie: str | None = None) -> tuple[int, dict]:
        request = Request(
            self.base + path,
            data=data,
            headers={"Content-Type": content_type, "Cookie": cookie if cookie is not None else self.cookie},
            method="POST",
        )
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as response:
            with response:
                return response.code, json.loads(response.read().decode("utf-8"))

    def post(self, path: str, payload: dict) -> tuple[int, dict]:
        return self.post_raw(path, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def test_demo_state_and_static_page_are_served(self) -> None:
        status, state = self.get("/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(state["ok"])
        self.assertTrue(state["data"]["demo"])
        self.assertIsInstance(state["data"]["modules"], list)
        self.assertEqual(state["data"]["products"][0]["name"], "脐橙")
        self.assertEqual(state["data"]["products"][0]["stock"], 17)
        self.assertEqual(len(state["data"]["documents"]), 2)
        status, page = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("大橘进销存", page)

    def test_action_writes_and_is_visible_in_state(self) -> None:
        status, result = self.post("/api/action", {
            "name": "purchase",
            "args": {"sku": "ORANGE-001", "unit": "箱", "quantity": 2,
                     "unit_price_cents": 5300, "request_id": "server-test-purchase"},
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["data"]["total_cents"], 10600)
        self.assertEqual(result["data"]["source"], "web")
        _, state = self.get("/api/state")
        orange = next(p for p in state["data"]["products"] if p["sku"] == "ORANGE-001")
        self.assertEqual(orange["stock"], 19)

    def test_missing_ai_config_is_clear_and_does_not_error(self) -> None:
        status, result = self.post("/api/chat", {"message": "查一下库存", "request_id": "chat-test"})
        self.assertEqual(status, 503)
        self.assertEqual(result["error"]["code"], "MISSING_CONFIG")

    def test_unsafe_static_path_is_rejected(self) -> None:
        status, result = self.get("/%2e%2e/server.py")
        self.assertEqual(status, 404)
        self.assertFalse(result["ok"])

    def test_unknown_actions_and_invalid_bodies_are_rejected(self) -> None:
        status, result = self.post("/api/action", {"name": "run_sql", "args": {}})
        self.assertEqual(status, 400)
        self.assertEqual(result["error"]["code"], "UNKNOWN_TOOL")
        status, result = self.post("/api/action", {"name": "sale", "args": []})
        self.assertEqual(status, 400)
        self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")

    def test_explicit_action_whitelist_and_module_allowlist(self) -> None:
        # 显式核心与仓库白名单存在；危险/内部动作绝不在白名单中
        self.assertTrue({"create_product", "purchase", "sale"}.issubset(ALLOWED_ACTIONS))
        for n in ("list_warehouses", "save_warehouse", "get_warehouse_map", "save_warehouse_layout",
                  "get_location_stock", "list_warehouse_movements", "transfer_stock", "stocktake", "return_goods"):
            self.assertIn(n, ALLOWED_ACTIONS)
        for forbidden in ("run_sql", "_write_op", "execute", "install", "save_module", "approve_special", "print_job"):
            self.assertNotIn(forbidden, ALLOWED_ACTIONS)

    def test_http_body_size_and_error_envelope_limits(self) -> None:
        # 超过 1 MiB 请求体 -> 413 REQUEST_TOO_LARGE 标准错误 envelope
        big = json.dumps({"name": "purchase", "args": {"note": "x" * (server_mod.MAX_BODY_BYTES + 16)}}).encode("utf-8")
        status, res = self.post_raw("/api/action", big)
        self.assertEqual(status, 413)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "REQUEST_TOO_LARGE")

        # Content-Type 非 application/json -> 415
        status, res = self.post_raw("/api/action", b'{"name":"sale","args":{}}', "text/plain")
        self.assertEqual(status, 415)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "INVALID_CONTENT_TYPE")

        # 坏 JSON -> 400 且 envelope 规范
        status, res = self.post_raw("/api/action", b'{"name": bad json')
        self.assertEqual(status, 400)
        self.assertFalse(res["ok"])
        self.assertIn("code", res["error"])
        self.assertIn("message", res["error"])

        # 未登录/业务错误透传 error.code/message（如库存不足）
        status, res = self.post("/api/action", {
            "name": "sale", "args": {"sku": "ORANGE-001", "unit": "箱", "quantity": 999, "unit_price_cents": 100, "request_id": "oversell-http"},
        })
        self.assertEqual(status, 400)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "INSUFFICIENT_STOCK")

    def test_chat_success_returns_refresh_flag_for_post_write_sync(self) -> None:
        # 不联网：mock read_ai_config 和 ai.chat.ChatAssistant.run
        fake_out = {
            "ok": True,
            "data": {"reply": "已调拨", "steps": [{"tool": "transfer_stock", "result": {"ok": True, "data": {"id": "TRF-1"}}}], "mode": "write", "refresh_state": True},
            "steps": [{"tool": "transfer_stock", "result": {"ok": True, "data": {"id": "TRF-1"}}}],
            "refresh_state": True,
        }
        with patch.object(server_mod, "read_ai_config", return_value={
            "configured": True, "mode": "write", "model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "k",
        }), patch("ai.chat.ChatAssistant.run", return_value=fake_out):
            status, res = self.post("/api/chat", {"message": "把货从A调2箱到B", "request_id": "chat-http-1"})
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        self.assertTrue(res["refresh_state"])
        self.assertTrue(res["data"]["refresh_state"])

    def test_main_rejects_non_local_bind_host(self) -> None:
        with self.assertRaises(SystemExit) as ctx:
            server_mod.main(["--host", "0.0.0.0", "--port", "8872"])
        self.assertNotEqual(ctx.exception.code, 0)


class WarehouseHttpIntegrationTests(unittest.TestCase):
    """注入 StubWarehouseService 隔离验证新增 HTTP 接口（不代表后端仓库模块已联测）。"""

    def setUp(self) -> None:
        from inventory.store import Store

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.service = StubWarehouseService()
        self.service.store = Store(str(Path(self._tmp.name) / "stub-auth.sqlite3"))
        with patch.object(server_mod, "InventoryService", return_value=self.service):
            self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), InventoryRequestHandler)
            app = server_mod.InventoryApp(":memory:", demo=False)
            self.assertIs(app.service, self.service)
            app.allowed_actions = server_mod.module_allowed_actions(self.service)
            self.httpd.app = app
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.httpd.server_address
        self.base = f"http://{host}:{port}"
        self.cookie = setup_admin(self.base)

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    def get(self, path: str) -> tuple[int, dict]:
        try:
            with urlopen(Request(self.base + path, headers={"Cookie": self.cookie}, method="GET"), timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read().decode("utf-8"))

    def post(self, payload: dict) -> tuple[int, dict]:
        req = Request(self.base + "/api/action", data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json", "Cookie": self.cookie}, method="POST")
        try:
            with urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read().decode("utf-8"))

    def test_state_keeps_legacy_fields_and_adds_modules_without_map_payload(self) -> None:
        status, res = self.get("/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        data = res["data"]
        for key in ("products", "documents", "movements", "chat", "demo", "modules"):
            self.assertIn(key, data)
        self.assertIn("warehouse", data["modules"])
        # 平面图内容按需获取，不混入全量轮询
        self.assertNotIn("locations", data)
        self.assertNotIn("layout", data)
        self.assertNotIn("warehouse_map", data)

    def test_warehouse_state_on_demand_query(self) -> None:
        status, res = self.get("/api/warehouse/state?warehouse_id=WH-B")
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["warehouse"]["id"], "WH-B")
        self.assertIn("layout_revision", res["data"])
        self.assertIn("locations", res["data"])
        self.assertIn("summary", res["data"])
        self.assertIn("warehouses", res["data"])
        self.assertEqual(self.service.calls[-1][:2], ("get_warehouse_map", {"warehouse_id": "WH-B"}))

        # 不带 warehouse_id 时回落首个仓库并附带 warehouses 列表
        status, res = self.get("/api/warehouse/state")
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["warehouse"]["id"], "WH-A")
        self.assertEqual(len(res["data"]["warehouses"]), 2)

        # 不存在的仓库透传错误 envelope 与 404
        status, res = self.get("/api/warehouse/state?warehouse_id=NOPE")
        self.assertEqual(status, 404)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "WAREHOUSE_NOT_FOUND")

        # 参数格式校验
        status, res = self.get("/api/warehouse/state?warehouse_id=%20%20")
        self.assertEqual(status, 400)
        self.assertFalse(res["ok"])
        status, res = self.get("/api/warehouse/state?warehouse_id=" + "a" * 200)
        self.assertEqual(status, 400)
        self.assertFalse(res["ok"])

    def test_warehouse_actions_via_http_pass_source_web_and_reject_unlisted(self) -> None:
        for name, args in [
            ("list_warehouses", {}),
            ("get_warehouse_map", {"warehouse_id": "WH-A"}),
            ("save_warehouse_layout", {"warehouse_id": "WH-A", "expected_revision": 3, "upserts": [], "archive_ids": [], "request_id": "lay-1"}),
            ("transfer_stock", {"request_id": "t-1", "lines": [{"sku": "W1", "unit": "瓶", "quantity": 2}]}),
            ("stocktake", {"warehouse_id": "WH-A", "request_id": "c-1", "lines": [{"sku": "W1", "location_id": "WH-A-01", "counted_quantity": 9, "expected_revision": 1}]}),
            ("return_goods", {"kind": "sale_return", "ref_document_id": "S-1", "request_id": "r-1", "lines": [{"quantity": 1}]}),
        ]:
            status, res = self.post({"name": name, "args": args})
            self.assertEqual(status, 200, f"{name} 应通过 HTTP 白名单与后端调用：{res}")
            self.assertTrue(res["ok"])
            last = self.service.calls[-1]
            self.assertEqual(last[0], name)
            self.assertEqual(last[2], "web")

        # 即使后端 _handlers 内部存在的方法名，若不在 HTTP 显式白名单也拒绝
        self.service._handlers()["_internal_secret"] = 1
        status, res = self.post({"name": "_internal_secret", "args": {}})
        self.assertEqual(status, 400)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "UNKNOWN_TOOL")

    def test_unmerged_backend_warehouse_action_returns_structured_error(self) -> None:
        # 旧核心服务没有 list_warehouses 时，GET /api/warehouse/state 返回结构化错误而非崩溃或静默假数据
        from inventory.store import Store

        class LegacyOnly:
            def execute(self, name, args, *, source="web", dry_run=False):
                if name in ("list_warehouses", "get_warehouse_map"):
                    return {"ok": False, "error": {"code": "UNKNOWN_TOOL", "message": f"未知的工具名称：{name}"}}
                return {"ok": True, "data": {"items": []}}

        legacy = LegacyOnly()
        with tempfile.TemporaryDirectory() as auth_tmp:
            legacy.store = Store(str(Path(auth_tmp) / "legacy-auth.sqlite3"))
            with patch.object(server_mod, "InventoryService", return_value=legacy):
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), InventoryRequestHandler)
                httpd.app = server_mod.InventoryApp(":memory:", demo=False)
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{httpd.server_address[1]}"
                cookie = setup_admin(base)
                url = base + "/api/warehouse/state?warehouse_id=WH-A"
                try:
                    with urlopen(Request(url, headers={"Cookie": cookie}, method="GET"), timeout=5) as r:
                        status, body = r.status, json.loads(r.read().decode("utf-8"))
                except HTTPError as e:
                    with e:
                        status, body = e.code, json.loads(e.read().decode("utf-8"))
                self.assertEqual(status, HTTPStatus.SERVICE_UNAVAILABLE)
                self.assertFalse(body["ok"])
                self.assertEqual(body["error"]["code"], "UNKNOWN_TOOL")

                # 旧服务下 /api/state 仍正常且 modules 为空列表
                with urlopen(Request(base + "/api/state", headers={"Cookie": cookie}, method="GET"), timeout=5) as r:
                    state = json.loads(r.read().decode("utf-8"))
                self.assertTrue(state["ok"])
                self.assertEqual(state["data"]["modules"], [])
            finally:
                httpd.shutdown()
                httpd.server_close()
                t.join(timeout=2)

    def test_backend_warehouse_capability_status_is_reported_explicitly(self) -> None:
        """探测当前工作区后端是否已合并仓库处理器，并在测试输出/断言信息中明确联测边界。"""
        svc_cls = server_mod.InventoryService
        self.assertTrue(callable(svc_cls))
        with tempfile.TemporaryDirectory() as tmp_probe:
            probe_svc = svc_cls(str(Path(tmp_probe) / "probe.sqlite3"))
            handlers = probe_svc._handlers() if hasattr(probe_svc, "_handlers") else {}
        with_handlers = list(handlers.keys()) if isinstance(handlers, dict) else []
        if "get_warehouse_map" in with_handlers and "list_warehouses" in with_handlers:
            # 后端已合并：用临时账本实测 /api/warehouse/state（绝不碰 data/*.sqlite3）
            with tempfile.TemporaryDirectory() as tmp:
                httpd = create_server(str(Path(tmp) / "wh.sqlite3"), demo=False, host="127.0.0.1", port=0)
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                try:
                    base = f"http://127.0.0.1:{httpd.server_address[1]}"
                    cookie = setup_admin(base)
                    with urlopen(Request(base + "/api/warehouse/state", headers={"Cookie": cookie}, method="GET"), timeout=5) as r:
                        body = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(body["ok"], body)
                    self.assertTrue(body["data"] is not None)
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    t.join(timeout=2)
        else:
            # 后端尚未合并：HTTP 接口已通过 Stub 与 LegacyOnly 隔离测试；明确记录未与真实后端联测
            self.skipTest(
                "后端 inventory.service._handlers 尚未包含 get_warehouse_map/list_warehouses："
                "本次 HTTP 仓库接口仅通过隔离 Stub 与 LegacyOnly 测试，未与真实仓库后端联测（未读写任何账本）。"
            )


if __name__ == "__main__":
    unittest.main()

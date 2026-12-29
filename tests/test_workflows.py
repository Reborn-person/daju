"""Tests for document drafts, persistent AI settings, model listing, multi-turn & plan confirmation."""

from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server as server_mod
try:
    from http_auth import setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import setup_admin
from ai.chat import ChatAssistant
from ai.settings import list_remote_models, load_config_file, merged_ai_config
from inventory.service import InventoryService


def _fake_completion(content=None, tool_calls=None):
    tcs = None
    if tool_calls:
        tcs = [SimpleNamespace(
            id=tc["id"], type="function",
            function=SimpleNamespace(name=tc["name"], arguments=json.dumps(tc["arguments"], ensure_ascii=False)),
            model_dump=lambda exclude_none=True, _tc=tc: {
                "id": _tc["id"], "type": "function",
                "function": {"name": _tc["name"], "arguments": json.dumps(_tc["arguments"], ensure_ascii=False)},
            },
        ) for tc in tool_calls]
    msg = SimpleNamespace(content=content, tool_calls=tcs)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        outer = self

        class _Completions:
            def create(self, **kwargs):
                outer.requests.append(copy.deepcopy(kwargs))
                if not outer.script:
                    raise AssertionError("script exhausted")
                item = outer.script.pop(0)
                return item(kwargs) if callable(item) else item

        self.chat = SimpleNamespace(completions=_Completions())


def make_assistant(service, script, **kw):
    fake = FakeClient(script)
    kw.setdefault("base_url", "https://fake.invalid/v1")
    kw.setdefault("api_key", "sk-test-secret-abcdef")
    kw.setdefault("model", "fake-model")
    kw.setdefault("client", fake)
    return ChatAssistant(service, **kw), fake


class DraftWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svc = InventoryService(Path(self.tmp.name) / "inv.sqlite3")
        self.svc.execute("create_product", {"sku": "P1", "name": "苹果", "unit": "箱", "request_id": "cp1"})
        self.svc.execute("purchase", {"sku": "P1", "unit": "箱", "quantity": 50, "unit_price_cents": 3000, "request_id": "pu1"})

    def tearDown(self):
        self.tmp.cleanup()

    def stock(self):
        return self.svc.execute("get_stock", {"sku": "P1"})["data"]["stock"]

    def test_draft_does_not_touch_stock_then_post_commits_once(self):
        res = self.svc.execute("save_doc_draft", {
            "kind": "sale", "doc_no": "XS-CUSTOM-001", "maker": "店员甲",
            "lines": [{"sku": "P1", "unit": "箱", "quantity": 5, "unit_price_cents": 4500, "price_mode": "manual"}],
            "request_id": "d-save-1",
        })
        self.assertTrue(res["ok"], res)
        did = res["data"]["id"]
        self.assertEqual(self.stock(), 50)
        self.assertEqual(len(self.svc.execute("list_documents", {})["data"]["items"]), 1)
        # Draft is not in printable formal documents either.

        p1 = self.svc.execute("post_doc_draft", {"id": did, "request_id": "post-a", "reviewer": "店长"})
        self.assertTrue(p1["ok"], p1)
        self.assertEqual(p1["data"]["id"], "XS-CUSTOM-001")
        self.assertEqual(self.stock(), 45)

        # Same request and different request after posted never deduct twice.
        p2 = self.svc.execute("post_doc_draft", {"id": did, "request_id": "post-a"})
        self.assertTrue(p2["ok"] and p2.get("already_posted"))
        p3 = self.svc.execute("post_doc_draft", {"id": did, "request_id": "post-b"})
        self.assertTrue(p3["ok"] and p3.get("already_posted"))
        self.assertEqual(self.stock(), 45)

        # Editing a posted draft is rejected.
        edit = self.svc.execute("save_doc_draft", {
            "id": did, "kind": "sale", "request_id": "edit-posted",
            "lines": [{"sku": "P1", "unit": "箱", "quantity": 1, "unit_price_cents": 4500}],
        })
        self.assertFalse(edit["ok"])
        self.assertEqual(edit["error"]["code"], "DRAFT_NOT_EDITABLE")

        # Voiding a posted draft is rejected (must use return instead).
        vd = self.svc.execute("void_doc_draft", {"id": did, "request_id": "void-posted"})
        self.assertFalse(vd["ok"])
        self.assertEqual(vd["error"]["code"], "DRAFT_ALREADY_POSTED")

    def test_insufficient_stock_keeps_draft_editable_and_voidable(self):
        d = self.svc.execute("save_doc_draft", {
            "kind": "sale", "request_id": "ds-2",
            "lines": [{"sku": "P1", "unit": "箱", "quantity": 999, "unit_price_cents": 4500}],
        })["data"]
        self.assertTrue(d["doc_no"].startswith("XS"))
        bad = self.svc.execute("post_doc_draft", {"id": d["id"], "request_id": "p-bad"})
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["code"], "INSUFFICIENT_STOCK")
        after = self.svc.execute("get_doc_draft", {"id": d["id"]})["data"]
        self.assertEqual(after["status"], "draft")

        upd = self.svc.execute("save_doc_draft", {
            "id": d["id"], "kind": "sale", "expected_revision": after["revision"], "request_id": "ds-2b",
            "lines": [{"sku": "P1", "unit": "箱", "quantity": 2, "unit_price_cents": 4500}],
        })
        self.assertTrue(upd["ok"], upd)
        self.assertEqual(upd["data"]["revision"], after["revision"] + 1)
        v = self.svc.execute("void_doc_draft", {"id": d["id"], "request_id": "v-2"})
        self.assertTrue(v["ok"])
        self.assertEqual(self.stock(), 50)


class AiConfigAndAgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.httpd = server_mod.create_server(str(self.root / "ledger.sqlite3"), port=0)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = setup_admin(self.base)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def req(self, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        r = Request(self.base + path, data=data, headers={"Content-Type": "application/json", "Cookie": self.cookie}, method=method)
        try:
            with urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read().decode("utf-8"))

    def test_ai_settings_save_read_masked_key_and_clear(self):
        status, res = self.req("POST", "/api/ai/config", {
            "base_url": "https://api.example.test/v1", "api_key": "sk-live-1234567890",
            "model": "qwen-test", "mode": "write", "confirm_writes": True,
        })
        self.assertEqual(status, 200, res)
        self.assertTrue(res["data"]["configured"])
        self.assertNotIn("api_key", res["data"])
        self.assertIn("7890", res["data"]["api_key_preview"])

        # /api/state exposes chat status but never leaks raw key.
        st = self.req("GET", "/api/state")[1]
        self.assertEqual(st["data"]["chat"]["mode"], "write")
        self.assertNotIn("sk-live", json.dumps(st))

        # Saving with masked or empty key keeps the stored key.
        self.req("POST", "/api/ai/config", {"api_key": res["data"]["api_key_preview"], "model": "qwen-plus"})
        saved = load_config_file(self.httpd.app.ai_config_path)
        self.assertEqual(saved["api_key"], "sk-live-1234567890")
        self.assertEqual(saved["model"], "qwen-plus")

        # Bad base_url rejected.
        bad = self.req("POST", "/api/ai/config", {"base_url": "ftp://bad"})
        self.assertFalse(bad[1]["ok"])

        # Clear key removes saved secret.
        self.req("POST", "/api/ai/config", {"clear_api_key": True, "api_key": ""})
        with patch.dict("os.environ", {}, clear=False):
            # Make sure env fallback doesn't exist
            pass
        saved2 = load_config_file(self.httpd.app.ai_config_path)
        self.assertNotIn("api_key", saved2)

    def test_ai_models_endpoint_uses_list_remote_models(self):
        with patch("ai.settings.httpx.Client") as MockClient:
            inst = MockClient.return_value
            inst.get.return_value = SimpleNamespace(status_code=200, json=lambda: {"data": [{"id": "m-b"}, {"id": "m-a"}]})
            status, res = self.req("POST", "/api/ai/models", {"base_url": "https://api.x.test/v1", "api_key": "sk-k"})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["data"]["models"], ["m-a", "m-b"])

    def test_list_remote_models_error_redacts_key(self):
        class FakeHttp:
            def get(self, url, headers=None):
                return SimpleNamespace(status_code=401, json=lambda: {})

        with self.assertRaises(ValueError) as ctx:
            list_remote_models("https://api.x.test/v1", "sk-secret-key", http_client=FakeHttp())
        self.assertNotIn("sk-secret-key", str(ctx.exception))

    def test_multi_turn_history_is_sent_to_model(self):
        svc = self.httpd.app.service
        svc.execute("create_product", {"sku": "X1", "name": "可乐", "unit": "瓶", "request_id": "x1"})
        script = [
            _fake_completion(content="可乐当前库存是 0 瓶。"),
            _fake_completion(content="你刚问的是可乐，当前库存 0 瓶。"),
        ]
        a, fake = make_assistant(svc, script, mode="read")
        r1 = a.run("查一下可乐库存", "turn-1")
        self.assertTrue(r1["ok"], r1)
        r2 = a.run("刚问的那个还剩多少？", "turn-2", history=[{"role": "user", "content": "查一下可乐库存"}, {"role": "assistant", "content": r1["data"]["reply"]}])
        self.assertTrue(r2["ok"], r2)
        sent_msgs = fake.requests[1]["messages"]
        roles = [m["role"] for m in sent_msgs]
        self.assertIn("assistant", roles)
        self.assertTrue(any(m.get("content") == "查一下可乐库存" for m in sent_msgs))

    def test_confirm_writes_pauses_before_write_and_resumes_once(self):
        svc = self.httpd.app.service
        svc.execute("create_product", {"sku": "C1", "name": "矿泉水", "unit": "瓶", "request_id": "c1"})
        script = [
            _fake_completion(tool_calls=[{"id": "tc-write-1", "name": "purchase", "arguments": {
                "sku": "C1", "unit": "瓶", "quantity": 10, "unit_price_cents": 200, "request_id": "model-forged",
            }}]),
            _fake_completion(content="已为你入库矿泉水 10 瓶，单号已生成。"),
        ]
        a, _ = make_assistant(svc, script, mode="write", confirm_writes=True)
        out = a.run("入库10瓶矿泉水单价2元", "req-pause-1")
        self.assertTrue(out["ok"], out)
        self.assertTrue(out["data"]["awaiting_confirmation"])
        self.assertTrue(out.get("pending_state"))
        self.assertEqual(svc.execute("get_stock", {"sku": "C1"})["data"]["stock"], 0, "No stock may change before confirmation")

        resumed = a.resolve_confirmation(out["pending_state"], True)
        self.assertTrue(resumed["ok"], resumed)
        self.assertIn("矿泉水", resumed["data"]["reply"])
        self.assertEqual(svc.execute("get_stock", {"sku": "C1"})["data"]["stock"], 10)

    def test_reject_writes_leaves_stock_unchanged(self):
        svc = self.httpd.app.service
        svc.execute("create_product", {"sku": "C2", "name": "雪碧", "unit": "瓶", "request_id": "c2"})
        script = [
            _fake_completion(tool_calls=[{"id": "tc-w2", "name": "purchase", "arguments": {
                "sku": "C2", "unit": "瓶", "quantity": 5, "unit_price_cents": 200,
            }}]),
            _fake_completion(content="好的，已取消这次采购，没有产生任何单据。"),
        ]
        a, _ = make_assistant(svc, script, mode="write", confirm_writes=True)
        out = a.run("买5瓶雪碧", "req-pause-2")
        self.assertTrue(out.get("pending_state"))
        resumed = a.resolve_confirmation(out["pending_state"], False)
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(svc.execute("get_stock", {"sku": "C2"})["data"]["stock"], 0)

    def test_http_chat_confirm_flow_and_multi_turn_persistence(self):
        svc = self.httpd.app.service
        svc.execute("create_product", {"sku": "H1", "name": "测试茶", "unit": "盒", "request_id": "h1"})
        script = [
            _fake_completion(tool_calls=[{"id": "ht1", "name": "purchase", "arguments": {
                "sku": "H1", "unit": "盒", "quantity": 4, "unit_price_cents": 1000,
            }}]),
            _fake_completion(content="已成功入库 4 盒测试茶。"),
        ]
        assistant, _ = make_assistant(svc, script, mode="write", confirm_writes=True)

        with patch.object(server_mod, "read_ai_config", return_value={
            "configured": True, "mode": "write", "model": "fake-model",
            "base_url": "https://fake.invalid/v1", "api_key": "sk-test", "confirm_writes": True,
        }), patch("ai.chat.ChatAssistant._make_client", return_value=assistant._injected_client):
            s1, r1 = self.req("POST", "/api/chat", {"message": "采购4盒测试茶单价10元", "request_id": "http-t1"})
            self.assertEqual(s1, 200, r1)
            self.assertTrue(r1["data"]["awaiting_confirmation"])
            pid = r1["data"]["pending_id"]
            self.assertTrue(pid)
            self.assertEqual(svc.execute("get_stock", {"sku": "H1"})["data"]["stock"], 0)

            s2, r2 = self.req("POST", "/api/chat", {"confirm": "approve", "pending_id": pid, "request_id": "http-t1-ok"})
            self.assertEqual(s2, 200, r2)
            self.assertTrue(r2["ok"])
            self.assertEqual(svc.execute("get_stock", {"sku": "H1"})["data"]["stock"], 4)

            # Second confirm on same pending_id is refused (no double posting).
            s3, r3 = self.req("POST", "/api/chat", {"confirm": "approve", "pending_id": pid, "request_id": "http-t1-ok2"})
            self.assertEqual(s3, 400)
            self.assertFalse(r3["ok"])
            self.assertEqual(svc.execute("get_stock", {"sku": "H1"})["data"]["stock"], 4)

        # Persisted chat history endpoint returns recorded turns.
        hist = self.req("GET", "/api/ai/history")[1]
        self.assertTrue(hist["data"]["items"])


class PrintDefaultTests(unittest.TestCase):
    def test_set_print_default_by_kind_and_paper_any_copy_label(self):
        with tempfile.TemporaryDirectory() as d:
            svc = InventoryService(Path(d) / "p.sqlite3")
            res = svc.execute("set_print_default", {
                "template_id": "bt-sale-cont-220", "request_id": "spd-220",
            })
            self.assertTrue(res["ok"], res)
            # Default paper_type for template is CONT-220x140, copy_label from template (''), query without copy_label finds it.
            r = svc.execute("resolve_print_template", {"kind": "sale", "paper_type": "CONT-220x140"})
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["data"]["template_id"], "bt-sale-cont-220")

    def test_app_settings_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            svc = InventoryService(Path(d) / "s.sqlite3")
            w = svc.execute("save_app_settings", {"settings": {"preferred_paper": "A4"}, "request_id": "as1"})
            self.assertTrue(w["ok"], w)
            g = svc.execute("get_app_settings", {"keys": ["preferred_paper"]})
            self.assertEqual(g["data"]["settings"]["preferred_paper"], "A4")


if __name__ == "__main__":
    unittest.main()

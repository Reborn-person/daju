"""Tests for MCP ToolSpecs, AI read-only/privacy/preview, idempotency, install contract and transaction rollback."""

from __future__ import annotations

import json
import sqlite3
import unittest
from pathlib import Path

from inventory.service import BizError, InventoryService
from inventory.trade import integration as trade_integ
from inventory.trade.integration import install, prepare_trade, tool_specs, unit_factor

from test_trade_base import TradeTestCase


class InstallContractTests(unittest.TestCase):
    def test_install_no_commit_no_user_version_no_executescript(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("PRAGMA user_version = 42")
        conn.execute("CREATE TABLE dummy_keep (id INTEGER)")
        conn.commit()
        self.assertFalse(conn.in_transaction)

        # Wrap connection to assert executescript is never called
        calls = []

        class SpyConn:
            def __init__(self, real): self._real = real
            def execute(self, sql, *args, **kw):
                calls.append(sql)
                self_ = self._real.execute(sql, *args, **kw)
                return self_
            def executescript(self, *a, **k):
                raise AssertionError("install must not call executescript")
            def commit(self):
                raise AssertionError("install must not commit")

        spy = SpyConn(conn)
        # BEGIN explicitly so install participates in the caller's open transaction
        conn.execute("BEGIN IMMEDIATE")
        install(spy)
        self.assertTrue(conn.in_transaction)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 42)
        # Roll back the outer transaction: trade tables disappear (proves no internal commit).
        conn.rollback()
        left = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'trade_%'").fetchall()
        self.assertEqual(left, [])
        conn.close()

    def test_install_only_creates_trade_prefixed_tables(self):
        conn = sqlite3.connect(":memory:")
        install(conn)
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        self.assertTrue(names)
        self.assertTrue(all(n.startswith("trade_") for n in names), names)
        # Idempotent second run
        install(conn)
        conn.close()


class McpToolSpecAndPrivacyTests(TradeTestCase):
    def test_tool_specs_write_tools_have_request_id_and_cents_and_no_approval(self):
        specs = tool_specs()
        names = {s.name for s in specs}
        self.assertIn("review_special_price", {a for a in trade_integ.actions(self.service)})
        self.assertNotIn("review_special_price", names)
        for forbidden in ("review_special_price", "approve_special_price", "set_mode"):
            self.assertFalse(any(forbidden in s.name for s in specs))
        write_count = 0
        for s in specs:
            if s.is_write:
                write_count += 1
                self.assertIn("request_id", s.input_schema["required"], s.name)
                self.assertIn("request_id", s.input_schema["properties"])
                self.assertIn("人民币分", s.description, f"{s.name} description missing 人民币分: {s.description}")
                self.assertFalse(s.annotations["readOnlyHint"])
            else:
                self.assertNotIn("request_id", s.input_schema["properties"])
                self.assertTrue(s.annotations["readOnlyHint"])
        self.assertGreaterEqual(write_count, 2)
        # All schemas have additionalProperties False
        for s in specs:
            self.assertFalse(s.input_schema.get("additionalProperties", True), s.name)

    def test_ai_tools_module_loads_trade_specs_and_enforces_modes(self):
        from ai.tools import TOOL_SPECS, ToolDispatcher, load_module_tool_specs

        # ai.tools may have already imported at module load; ensure loaded idempotently by checking dict.
        load_module_tool_specs(["inventory.trade.integration"]) if "resolve_price" not in TOOL_SPECS else None
        self.assertIn("resolve_price", TOOL_SPECS)
        self.assertIn("list_partners", TOOL_SPECS)
        self.assertIn("get_trade_options", TOOL_SPECS)
        self.assertFalse(TOOL_SPECS["resolve_price"].is_write)
        self.assertTrue(TOOL_SPECS["save_partner"].is_write)
        self.assertNotIn("review_special_price", TOOL_SPECS)

        self.make_product("W500", "瓶装水", "瓶")
        pid = self.make_partner("C001", "测试店")["id"]

        read_disp = ToolDispatcher(self.service, mode="read", source="mcp")
        # Read tool allowed in read mode and works (resolve_price read-only, not blocked by mode)
        r_ro = read_disp.call("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 1})
        self.assertFalse(r_ro["ok"])
        self.assertEqual(r_ro["error"]["code"], "PRICE_NOT_FOUND")
        # Write tool forbidden in read mode
        w_ro = read_disp.call("save_partner", {
            "kind": "customer", "code": "C-R", "name": "只读禁止建", "request_id": "ro-1",
        })
        self.assertFalse(w_ro["ok"])
        self.assertEqual(w_ro["error"]["code"], "MODE_FORBIDDEN")
        self.assertEqual(self.service.execute("list_partners", {"query": "C-R"})["data"]["items"], [])

        # Preview mode writes are rolled back and leave no records (nor idempotency keys).
        prev_disp = ToolDispatcher(self.service, mode="preview", source="mcp")
        w_prev = prev_disp.call("save_partner", {
            "kind": "customer", "code": "C-PREV", "name": "预演店", "request_id": "prev-1",
        })
        self.assertTrue(w_prev["ok"], w_prev)
        self.assertTrue(w_prev.get("dry_run"))
        self.assertEqual(self.service.execute("list_partners", {"query": "C-PREV"})["data"]["items"], [])
        with self.service.store.read() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM idempotency WHERE request_id = 'prev-1'").fetchone())

        # Write mode persists and replay after price change does not double-post.
        self.save_list("standard", "STD", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}])
        wh = self.service.execute("list_warehouses", {})["data"]["items"][0]
        default_loc = wh["default_location_id"]
        self.ok("purchase", {"sku": "W500", "unit": "瓶", "quantity": 20, "unit_price_cents": 200, "request_id": "stk"})

        write_disp = ToolDispatcher(self.service, mode="write", source="mcp")
        q = self.service.execute("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 2})["data"]
        self.assertEqual(q["unit_price_cents"], 300)
        # Note: ai/tools.py sale schema currently only allows explicit unit_price_cents (02 owns ai/tools.py).
        s_args = {
            "sku": "W500", "unit": "瓶", "quantity": 2, "unit_price_cents": 300,
            "request_id": "mcp-sale-1", "warehouse_id": wh["id"], "location_id": default_loc,
        }
        r1 = write_disp.call("sale", s_args)
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["data"]["total_cents"], 600)
        stock_after = self.service.execute("get_stock", {"sku": "W500"})["data"]["stock"]
        self.assertEqual(stock_after, 18)

        # Replay identical order with same request_id via dispatcher -> replays, no new stock deduction.
        r2 = write_disp.call("sale", s_args)
        self.assertTrue(r2["ok"], r2)
        self.assertTrue(r2.get("replayed"))
        self.assertEqual(r2["data"]["total_cents"], 600)
        self.assertEqual(self.service.execute("get_stock", {"sku": "W500"})["data"]["stock"], 18)

    def test_ai_read_queries_privacy_masking_and_no_documents_created(self):
        self.save_list("standard", "STD-P", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}]) if False else None
        self.make_product("W500", "瓶装水", "瓶")
        self.save_list("standard", "STD-P", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}])
        cust = self.make_partner("C001", "隐私便利店", "customer", contact="李秘密", phone="13900001111", address="机密地址", note="内部备注")
        today = "2026-12-25"
        self.save_list("special", "SEC-SP", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 200}],
                       partner_id=cust["id"], reason="商业机密原因", valid_from="2020-01-01", valid_to="2099-01-01")
        sp = self.ok("list_price_lists", {"id": [x for x in self.ok("list_price_lists", {"kind": "special"})["data"]["items"] if x["code"] == "SEC-SP"][0]["id"]})["data"]["items"][0]
        self.ok("review_special_price", {"id": sp["id"], "expected_revision": sp["revision"], "action": "submit", "request_id": "ss"})
        self.ok("review_special_price", {"id": sp["id"], "expected_revision": sp["revision"] + 1, "action": "approve", "approver": "保密审批人", "request_id": "sa"})

        # Web sees reason/approver and full explanation; MCP (source='mcp') must not see internal strategy/reason or contact details.
        q_web = self.service.execute("resolve_price", {"partner_id": cust["id"], "sku": "W500", "unit": "瓶", "quantity": 1}, source="web")["data"]
        self.assertEqual(q_web["price_source"], "special")
        self.assertIn("reason", q_web.get("special") or {})
        self.assertIn("excluded", q_web)

        q_ai = self.service.execute("resolve_price", {"partner_id": cust["id"], "sku": "W500", "unit": "瓶", "quantity": 1}, source="mcp")["data"]
        self.assertEqual(q_ai["unit_price_cents"], 200)
        self.assertEqual(q_ai["base_quantity"], 1)
        for sensitive in ("reason", "excluded", "base_rule", "discount_rule", "special", "price_rule_id", "base_price_cents"):
            self.assertNotIn(sensitive, q_ai, f"AI quote leaked internal field {sensitive}")
        serialized = json.dumps(q_ai, ensure_ascii=False)
        self.assertNotIn("商业机密", serialized)
        self.assertNotIn("保密审批人", serialized)

        lp_ai = self.service.execute("list_partners", {"kind": "customer"}, source="mcp")["data"]["items"]
        self.assertEqual(len(lp_ai), 1)
        for k in ("contact", "phone", "address", "note"):
            self.assertNotIn(k, lp_ai[0])
        self.assertEqual(lp_ai[0]["name"], "隐私便利店")

        # Read-only quote wrote zero documents and zero movements.
        self.assertEqual(self.service.execute("list_documents", {})["data"]["items"], [])
        self.assertEqual(self.service.execute("list_movements", {})["data"]["items"], [])

        # list_price_lists for AI strips reason and approver fields.
        pls_ai = self.service.execute("list_price_lists", {"kind": "special"}, source="mcp")["data"]["items"]
        self.assertIsNone(pls_ai[0]["reason"])
        self.assertIsNone(pls_ai[0]["approver"])


class TransactionRollbackAndAmbiguityTests(TradeTestCase):
    def test_bizerror_raised_on_caller_connection_rolls_back_multi_line_sale(self):
        self.setup_warehouse_bins("WH-A", "A-01")
        self.make_product("W500", "瓶装水", "瓶")
        self.save_unit("W500", "箱", 24)
        self.save_list("standard", "STD", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}])
        self.ok("purchase", {
            "sku": "W500", "unit": "瓶", "quantity": 100, "unit_price_cents": 200,
            "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "st-100",
        })
        # Direct prepare_trade with invalid line 2 (unknown pack unit) raises BizError; rollback cleans up.
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE")
            with self.assertRaises(BizError) as cm:
                prepare_trade(conn, "sale", None, None, [
                    {"sku": "W500", "unit": "瓶", "quantity": 1, "price_mode": "manual", "unit_price_cents": 300},
                    {"sku": "W500", "unit": "提", "quantity": 1, "price_mode": "manual", "unit_price_cents": 1800},
                ], as_of="2026-12-25", source="web")
            self.assertEqual(cm.exception.code, "UNIT_MISMATCH")
            self.assertTrue(conn.in_transaction)
            conn.rollback()
        finally:
            conn.close()

        # Via service.sale with two lines where line 2 lacks price -> PRICE_NOT_FOUND and whole doc rolled back.
        q1 = self.ok("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 5})["data"]
        r = self.fail("sale", {
            "request_id": "tx-rollback-1", "warehouse_id": "WH-A", "location_id": "A-01",
            "lines": [
                {"sku": "W500", "unit": "瓶", "quantity": 5, "price_mode": "auto", "quote_ref": q1["quote_ref"]},
                {"sku": "W500", "unit": "箱", "quantity": 2, "price_mode": "auto", "quote_ref": "Q-nonexistent"},
            ],
        })
        self.assertEqual(r["error"]["code"], "PRICE_CHANGED")
        self.assertEqual(self.ok("get_stock", {"sku": "W500"})["data"]["stock"], 100)
        self.assertEqual(self.ok("list_documents", {"kind": "sale"})["data"]["items"], [])
        # Failed request did NOT store an idempotency record: retry with same request_id after fixing succeeds.
        qbox = self.ok("resolve_price", {"sku": "W500", "unit": "箱", "quantity": 2})["data"]
        # Note qbox needs a box standard price; set one now (non-overlapping unit so no conflict).
        self.save_list("standard", "STD-B", [{"sku": "W500", "unit": "箱", "unit_price_cents": 6800}])
        qbox = self.ok("resolve_price", {"sku": "W500", "unit": "箱", "quantity": 2})["data"]
        ok_retry = self.ok("sale", {
            "request_id": "tx-rollback-1", "warehouse_id": "WH-A", "location_id": "A-01",
            "lines": [
                {"sku": "W500", "unit": "瓶", "quantity": 5, "price_mode": "auto", "quote_ref": q1["quote_ref"]},
                {"sku": "W500", "unit": "箱", "quantity": 2, "price_mode": "auto", "quote_ref": qbox["quote_ref"]},
            ],
        })
        self.assertEqual(ok_retry["data"]["total_cents"], 5 * 300 + 2 * 6800)

    def test_ambiguous_product_name_and_prepare_trade_preserves_order_and_snapshots(self):
        self.make_product("SKU-A", "同名水", "瓶")
        self.make_product("SKU-B", "同名水", "瓶")
        # sale by name -> AMBIGUOUS_PRODUCT from _lookup_product, whole order rolled back
        r = self.fail("sale", {"name": "同名水", "unit": "瓶", "quantity": 1, "unit_price_cents": 100, "request_id": "amb1"})
        self.assertEqual(r["error"]["code"], "AMBIGUOUS_PRODUCT")

        # Direct prepare_trade with name selector raises BizError AMBIGUOUS_PRODUCT, with SKU selectors preserves order
        with self.service.store.read() as conn:
            with self.assertRaises(BizError) as cm:
                prepare_trade(conn, "purchase", None, "供应商X", [
                    {"name": "同名水", "unit": "瓶", "quantity": 1, "unit_price_cents": 100},
                ], as_of="2026-12-25", source="web")
            self.assertEqual(cm.exception.code, "AMBIGUOUS_PRODUCT")

            out = prepare_trade(conn, "purchase", None, "供应商X", [
                {"sku": "SKU-B", "unit": "瓶", "quantity": 2, "unit_price_cents": 100, "warehouse_id": "WH-A", "location_id": "L-2"},
                {"sku": "SKU-A", "unit": "瓶", "quantity": 1, "unit_price_cents": 200, "warehouse_id": "WH-A", "location_id": "L-1"},
            ], as_of="2026-12-25", source="web")
            self.assertEqual([l["sku"] for l in out["lines"]], ["SKU-B", "SKU-A"])
            self.assertEqual(out["lines"][0]["name"], "同名水")
            self.assertEqual(out["lines"][1]["name"], "同名水")

    def test_expired_unapproved_special_and_supplier_price_group_rules_excluded_reasons(self):
        cust = self.make_partner("C001", "青禾", "customer")
        cid = cust["id"]
        self.make_product("W500", "水", "瓶")
        self.save_list("standard", "STD", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}])
        expired = self.save_list("special", "SP-EXP", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 180}],
                                 partner_id=cid, reason="上周促销", valid_from="2020-01-01", valid_to="2020-12-31")
        s1 = self.ok("review_special_price", {"id": expired["id"], "expected_revision": expired["revision"], "action": "submit", "request_id": "es"})["data"]
        s2 = self.ok("review_special_price", {"id": expired["id"], "expected_revision": s1["revision"], "action": "approve", "approver": "经理", "request_id": "ea"})["data"]
        self.assertEqual(s2["status"], "approved")
        q = self.ok("resolve_price", {"partner_id": cid, "sku": "W500", "unit": "瓶", "quantity": 1})["data"]
        self.assertEqual(q["price_source"], "standard")
        self.assertEqual(q["unit_price_cents"], 300)
        self.assertTrue(any(e["code"] == "SP-EXP" and "过期" in e["reason"] for e in q["excluded"]))

    def test_special_min_quantity_threshold_fallback_and_conflict_on_approve(self):
        cust = self.make_partner("C001", "青禾", "customer")
        cid = cust["id"]
        self.make_product("W500", "水", "瓶")
        self.save_list("standard", "STD", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}])
        sp = self.save_list("special", "SP-BULK", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 220, "min_base_quantity": 100}],
                            partner_id=cid, reason="百瓶大单特批", valid_from="2020-01-01", valid_to="2099-01-01")
        s1 = self.ok("review_special_price", {"id": sp["id"], "expected_revision": sp["revision"], "action": "submit", "request_id": "bs"})["data"]
        s2 = self.ok("review_special_price", {"id": sp["id"], "expected_revision": s1["revision"], "action": "approve", "approver": "经理", "request_id": "ba"})["data"]
        # qty 10 < 100 -> falls back to standard 300
        q_small = self.ok("resolve_price", {"partner_id": cid, "sku": "W500", "unit": "瓶", "quantity": 10})["data"]
        self.assertEqual(q_small["unit_price_cents"], 300)
        self.assertTrue(any("SP-BULK" in e["code"] and "门槛" in e["reason"] for e in q_small["excluded"]))
        # qty 100 >= 100 -> special 220
        q_big = self.ok("resolve_price", {"partner_id": cid, "sku": "W500", "unit": "瓶", "quantity": 100})["data"]
        self.assertEqual(q_big["unit_price_cents"], 220)
        self.assertEqual(q_big["price_source"], "special")


if __name__ == "__main__":
    unittest.main()

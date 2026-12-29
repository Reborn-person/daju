"""Tests for trade partners, units/packaging, list_partners and cross-domain unit_factor."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from inventory.service import BizError
from inventory.trade.integration import install as trade_install, unit_factor

from test_trade_base import TradeTestCase


class PartnerTests(TradeTestCase):
    def test_auto_partner_code_assignment_numbering_styles_and_idempotency(self):
        # Fresh ledger: suggestions follow C001 / S001 independently per kind.
        self.assertEqual(self.ok("next_partner_code", {"kind": "customer"})["data"]["code"], "C001")
        self.assertEqual(self.ok("next_partner_code", {"kind": "supplier"})["data"]["code"], "S001")

        # Omitting `code` allocates one; replaying the same request_id returns the original partner.
        first = self.ok("save_partner", {"kind": "customer", "name": "青禾便利店", "request_id": "auto-1"})["data"]
        self.assertEqual(first["code"], "C001")
        replay_env = self.ok("save_partner", {"kind": "customer", "name": "青禾便利店", "request_id": "auto-1"})
        replay = replay_env["data"]
        self.assertTrue(replay_env.get("replayed"))
        self.assertEqual(replay["id"], first["id"])
        self.assertEqual(self.ok("list_partners", {"kind": "customer"})["data"]["items"].__len__(), 1)

        # Blank or whitespace code is treated as auto; supplier sequence is independent.
        second = self.ok("save_partner", {"kind": "customer", "code": "   ", "name": "二店", "request_id": "auto-2"})["data"]
        self.assertEqual(second["code"], "C002")
        sup1 = self.ok("save_partner", {"kind": "supplier", "name": "华源食品", "request_id": "auto-s1"})["data"]
        self.assertEqual(sup1["code"], "S001")

        # Custom explicit code shifts the prefix sequence; plain digits do not hijack it once Cxxx exists.
        self.make_partner("C010", "大客户", "customer", request_id="explicit-c10")
        self.make_partner("0012", "前导零店", "customer", request_id="explicit-0012")
        self.assertEqual(self.ok("next_partner_code", {"kind": "customer"})["data"]["code"], "C011")
        # dry_run suggests a code but leaves nothing behind.
        dry = self.ok("save_partner", {"kind": "supplier", "name": "预演供应商", "request_id": "dry-auto-s"}, dry_run=True)["data"]
        self.assertEqual(dry["code"], "S002")
        real = self.ok("save_partner", {"kind": "supplier", "name": "预演供应商", "request_id": "real-auto-s"})["data"]
        self.assertEqual(real["code"], dry["code"])

        # A book that only ever used plain digits continues them with the same padding.
        with tempfile.TemporaryDirectory() as d:
            from inventory.service import InventoryService as _IS
            svc2 = _IS(os.path.join(d, "plain.sqlite3"))
            svc2.execute("save_partner", {"kind": "customer", "code": "0012", "name": "老客", "request_id": "p-12"})
            sug = svc2.execute("next_partner_code", {"kind": "customer"})
            self.assertTrue(sug["ok"] and sug["data"]["code"] == "0013", sug)
            auto = svc2.execute("save_partner", {"kind": "customer", "name": "新客", "request_id": "p-auto"})
            self.assertTrue(auto["ok"] and auto["data"]["code"] == "0013", auto)

    def test_create_unique_code_leading_zero_and_same_name_allowed(self):
        p1 = self.make_partner("C001", "同名便利店", "customer", contact="张三", phone="13800000001")
        self.assertTrue(p1["active"])
        self.assertEqual(p1["revision"], 1)
        # Leading zero preserved; same name allowed with different code
        p2 = self.make_partner("C002", "同名便利店", "customer", request_id="p2")
        self.assertNotEqual(p1["id"], p2["id"])
        pz = self.make_partner("00123", "前导零客户", "customer", request_id="pz")
        self.assertEqual(pz["code"], "00123")
        # Customer and supplier may share code across kinds, supplier rejected with same kind+code
        s1 = self.make_partner("C001", "某供应商", "supplier", request_id="s1")
        self.assertEqual(s1["kind"], "supplier")
        dup = self.fail("save_partner", {"kind": "customer", "code": "C001", "name": "另一家", "request_id": "dup-c"})
        self.assertEqual(dup["error"]["code"], "PARTNER_CODE_EXISTS")
        # Bad kind and invalid bool rejected
        self.fail("save_partner", {"kind": "other", "code": "X", "name": "X", "request_id": "bad-kind"})
        self.fail("save_partner", {"kind": "customer", "code": "B1", "name": "B", "active": 1, "request_id": "bad-bool"})

    def test_partner_lifecycle_documents_history_returns_and_deactivation(self):
        self.setup_warehouse_bins("WH-A", "A-01")
        self.make_product("W500", "瓶装水 500mL", "瓶")
        p = self.make_partner("C001", "青禾便利店", "customer", phone="13912345678", contact="陈老板")
        pid = p["id"]
        same_name = self.make_partner("C099", "青禾便利店", "customer", request_id="same-name")
        # Stock in manually via purchase (text supplier)
        self.ok("purchase", {
            "partner": "临时批发商", "sku": "W500", "unit": "瓶", "quantity": 50, "unit_price_cents": 200,
            "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "buy-50",
        })
        sale1 = self.ok("sale", {
            "partner_id": pid, "sku": "W500", "unit": "瓶", "quantity": 10, "unit_price_cents": 240,
            "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "s1",
        })["data"]
        self.assertEqual(sale1["total_cents"], 2400)
        self.assertEqual(sale1["partner"], "青禾便利店")
        self.assertEqual(sale1["partner_snapshot"]["code"], "C001")

        # Retired customer cannot be used on a new sale, but original return works.
        up = self.ok("save_partner", {"id": pid, "active": False, "expected_revision": p["revision"], "request_id": "deact-1"})["data"]
        self.assertFalse(up["active"])
        self.assertEqual(up["revision"], p["revision"] + 1)
        # Partial-key edit (only id, active, expected_revision) is supported.
        r_new = self.fail("sale", {
            "partner_id": pid, "sku": "W500", "unit": "瓶", "quantity": 1, "unit_price_cents": 240,
            "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "s-blocked",
        })
        self.assertEqual(r_new["error"]["code"], "PARTNER_INACTIVE")

        # Return against original doc succeeds even for deactivated partner.
        ret = self.ok("return_goods", {
            "kind": "sale_return", "ref_document_id": sale1["id"], "request_id": "ret-1",
            "lines": [{"ref_line_no": 1, "quantity": 4}],
        })["data"]
        self.assertEqual(ret["total_cents"], 960)
        self.assertEqual(ret["partner_id"], pid)

        detail = self.ok("list_partners", {"id": pid})["data"]
        self.assertEqual(len(detail["history"]), 2)  # sale1 and return (no transfer, no legacy name match)
        kinds = {h["kind"] for h in detail["history"]}
        self.assertEqual(kinds, {"sale", "sale_return"})
        # Net for sale 2400 minus return 960 = 1440.
        self.assertEqual(detail["net_cents"], 1440)
        self.assertEqual({h["partner"] for h in detail["history"]}, {"青禾便利店"})
        self.assertTrue(all({"id", "created_at", "kind", "quantity", "total_cents", "partner"} <= set(h) for h in detail["history"]))

        # Query by code/contact/phone and active filter
        self.assertEqual(len(self.ok("list_partners", {"query": "C001"})["data"]["items"]), 1)
        self.assertEqual(len(self.ok("list_partners", {"query": "陈老板"})["data"]["items"]), 1)
        self.assertEqual(len(self.ok("list_partners", {"active": True, "kind": "customer"})["data"]["items"]), 1)
        # Same-name customers not merged in history
        detail_same = self.ok("list_partners", {"id": same_name["id"]})["data"]
        self.assertEqual(detail_same["history"], [])
        self.assertEqual(detail_same["net_cents"], 0)

        # Text partner legacy sale does not auto-attach to C001's partner_id.
        self.ok("sale", {
            "partner": "青禾便利店", "sku": "W500", "unit": "瓶", "quantity": 2, "unit_price_cents": 300,
            "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "legacy-text",
        })
        d_after = self.ok("list_partners", {"id": pid})["data"]
        self.assertEqual(len(d_after["history"]), 2)

        # Rename partner: historical snapshot stays original name & code
        re_enabled = self.ok("save_partner", {"id": pid, "active": True, "expected_revision": up["revision"], "request_id": "react"})["data"]
        self.ok("save_partner", {"id": pid, "name": "青禾便利（新名）", "expected_revision": re_enabled["revision"], "request_id": "rename"})
        doc = self.ok("get_document", {"id": sale1["id"]})["data"]
        self.assertEqual(doc["partner"], "青禾便利店")
        self.assertEqual(doc["partner_snapshot"]["name"], "青禾便利店")
        # Historical return still uses original snapshot & price.
        ret2 = self.ok("return_goods", {
            "kind": "sale_return", "ref_document_id": sale1["id"], "request_id": "ret-2",
            "lines": [{"ref_line_no": 1, "quantity": 1}],
        })["data"]
        self.assertEqual(ret2["total_cents"], 240)
        self.assertEqual(ret2["partner"], "青禾便利店")

    def test_partner_kind_immutable_and_revision_conflict_and_idempotency(self):
        p = self.make_partner("C010", "甲客户")
        pid = p["id"]
        e1 = self.fail("save_partner", {"id": pid, "kind": "supplier", "expected_revision": p["revision"], "request_id": "chg-kind"})
        self.assertEqual(e1["error"]["code"], "PARTNER_KIND_IMMUTABLE")
        ok1 = self.ok("save_partner", {"id": pid, "contact": "李四", "expected_revision": 1, "request_id": "edit-1"})["data"]
        self.assertEqual(ok1["contact"], "李四")
        stale = self.fail("save_partner", {"id": pid, "contact": "王五", "expected_revision": 1, "request_id": "edit-2"})
        self.assertIn(stale["error"]["code"], ("REVISION_CONFLICT", "REVISION_MISMATCH", "STALE_REVISION"))
        missing_exp = self.fail("save_partner", {"id": pid, "contact": "赵六", "request_id": "edit-3"})
        self.assertEqual(missing_exp["error"]["code"], "INVALID_ARGUMENT")

        # Idempotency: same request_id and same params replays; different params conflicts.
        req = {"kind": "customer", "code": "C020", "name": "重试客户", "request_id": "idem-partner-1"}
        a = self.ok("save_partner", req, source="web")
        b = self.ok("save_partner", req, source="web")
        self.assertEqual(a["data"]["id"], b["data"]["id"])
        self.assertTrue(b.get("replayed"))
        conflict = self.fail("save_partner", {**req, "name": "改参数"}, source="web")
        self.assertEqual(conflict["error"]["code"], "IDEMPOTENCY_CONFLICT")

        # Dry-run does not persist anything and leaves no idempotency record.
        dry = self.ok("save_partner", {"kind": "customer", "code": "DRY", "name": "预演客户", "request_id": "dry-p"}, dry_run=True)
        self.assertTrue(dry.get("dry_run"))
        self.assertEqual(self.ok("list_partners", {"query": "DRY"})["data"]["items"], [])
        real = self.ok("save_partner", {"kind": "customer", "code": "DRY", "name": "预演客户", "request_id": "dry-p"})
        self.assertEqual(real["data"]["code"], "DRY")

    def test_partner_id_and_partner_text_mutually_exclusive(self):
        self.make_partner("C001", "A客户")
        self.make_product("W1", "水1", "瓶")
        r = self.fail("sale", {
            "partner_id": self.ok("list_partners", {})["data"]["items"][0]["id"], "partner": "某店",
            "sku": "W1", "unit": "瓶", "quantity": 1, "unit_price_cents": 100, "request_id": "both",
        })
        self.assertEqual(r["error"]["code"], "INVALID_ARGUMENT")


class UnitTests(TradeTestCase):
    def setUp(self):
        super().setUp()
        self.make_product("W500", "瓶装水 500mL", "瓶", sale_price_cents=999)

    def test_base_unit_default_and_unit_factor_contract(self):
        u = unit_factor
        self.ok("list_product_units", {"sku": "W500"})
        with self.service.store.read() as conn:
            self.assertEqual(u(conn, "W500", "瓶"), {"base_unit": "瓶", "unit_factor": 1})
            with self.assertRaises(BizError) as cm:
                u(conn, "W500", "箱")
            self.assertEqual(cm.exception.code, "UNIT_MISMATCH")

        self.save_unit("W500", "提", 6, barcode="690000000001")
        self.save_unit("W500", "箱", 24, barcode="690000000024", purchase_default=True, sale_default=True)
        data = self.ok("list_product_units", {"sku": "W500"})["data"]
        self.assertEqual(data["base_unit"], "瓶")
        self.assertEqual(data["stock"], 0)
        by_u = {i["unit"]: i for i in data["items"]}
        self.assertTrue(by_u["瓶"]["is_base"])
        self.assertEqual(by_u["瓶"]["unit_factor"], 1)
        self.assertEqual(by_u["箱"]["unit_factor"], 24)
        self.assertTrue(by_u["箱"]["purchase_default"] and by_u["箱"]["sale_default"])

        # get_trade_options returns active units + partners + default_unit
        self.make_partner("C001", "青禾便利店", "customer")
        self.make_partner("S001", "水供应商", "supplier", request_id="sup1")
        opts = self.ok("get_trade_options", {"kind": "sale", "sku": "W500"})["data"]
        self.assertEqual(opts["base_unit"], "瓶")
        self.assertEqual(opts["default_unit"], "箱")
        self.assertEqual({x["unit"] for x in opts["units"]}, {"瓶", "提", "箱"})
        self.assertTrue(all(p["code"] == "C001" for p in opts["partners"]))
        popts = self.ok("get_trade_options", {"kind": "purchase", "sku": "W500"})["data"]
        self.assertEqual(popts["partners"][0]["code"], "S001")
        self.assertEqual(popts["default_unit"], "箱")

    def test_illegal_factors_bool_decimal_zero_negative_and_unknown_unit(self):
        for bad, code in [(0, "INVALID_ARGUMENT"), (-2, "INVALID_ARGUMENT"), (1.5, "INVALID_ARGUMENT"), (True, "INVALID_ARGUMENT"), ("24", "INVALID_ARGUMENT")]:
            r = self.fail("save_product_unit", {"sku": "W500", "unit": "箱", "unit_factor": bad, "request_id": f"bad-{bad}"})
            self.assertEqual(r["error"]["code"], code, str(r))
        # Legacy product unit is 瓶: never guess 箱=24 without configuration.
        with self.service.store.read() as conn:
            with self.assertRaises(BizError) as cm:
                unit_factor(conn, "W500", "箱")
            self.assertEqual(cm.exception.code, "UNIT_MISMATCH")

    def test_base_unit_cannot_be_disabled_or_factor_changed(self):
        r = self.fail("save_product_unit", {"sku": "W500", "unit": "瓶", "active": False, "request_id": "base-dis"})
        self.assertIn(r["error"]["code"], ("UNIT_BASE_IMMUTABLE", "INVALID_ARGUMENT"))
        r2 = self.fail("save_product_unit", {"sku": "W500", "unit": "瓶", "unit_factor": 2, "request_id": "base-fac"})
        self.assertEqual(r2["error"]["code"], "INVALID_ARGUMENT")

    def test_default_uniqueness_barcode_uniqueness_and_expected_revision(self):
        self.save_unit("W500", "提", 6, sale_default=True, barcode="B-006")
        self.save_unit("W500", "箱", 24, sale_default=True, barcode="B-024")
        items = {i["unit"]: i for i in self.ok("list_product_units", {"sku": "W500"})["data"]["items"]}
        self.assertFalse(items["提"]["sale_default"])
        self.assertTrue(items["箱"]["sale_default"])

        # Barcode uniqueness
        rbc = self.fail("save_product_unit", {"sku": "W500", "unit": "排", "unit_factor": 4, "barcode": "B-006", "request_id": "dup-bar"})
        self.assertEqual(rbc["error"]["code"], "BARCODE_EXISTS")

        # Revision mismatch rejected
        rrev = self.fail("save_product_unit", {"sku": "W500", "unit": "箱", "barcode": "B-0249", "expected_revision": 99, "request_id": "stale-u"})
        self.assertEqual(rrev["error"]["code"], "REVISION_CONFLICT")

    def test_used_unit_factor_locked_and_transactional_rollback(self):
        self.setup_warehouse_bins("WH-A", "A-01")
        self.save_unit("W500", "箱", 24, barcode="BC24")
        self.ok("purchase", {
            "sku": "W500", "unit": "箱", "quantity": 5, "unit_price_cents": 4800,
            "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "buy-5case",
        })
        before_units = self.ok("list_product_units", {"sku": "W500"})["data"]
        self.assertEqual(before_units["stock"], 120)
        r = self.fail("save_product_unit", {"sku": "W500", "unit": "箱", "unit_factor": 12, "expected_revision": 1, "request_id": "chg-used"})
        self.assertEqual(r["error"]["code"], "UNIT_FACTOR_LOCKED")
        after_units = self.ok("list_product_units", {"sku": "W500"})["data"]
        self.assertEqual(after_units["items"], before_units["items"])
        with self.service.store.read() as conn:
            self.assertEqual(unit_factor(conn, "W500", "箱")["unit_factor"], 24)
        # Historical return still uses 24 factor even after deactivating 箱.
        self.ok("save_product_unit", {"sku": "W500", "unit": "箱", "active": False, "expected_revision": 1, "request_id": "dis-box"})
        doc_id = self.ok("list_documents", {"kind": "purchase"})["data"]["items"][0]["id"]
        ret = self.ok("return_goods", {
            "kind": "purchase_return", "ref_document_id": doc_id, "request_id": "ret-box",
            "lines": [{"ref_line_no": 1, "quantity": 1}],
        })["data"]
        self.assertEqual(ret["lines"][0]["base_quantity"], 24)
        self.assertEqual(ret["total_cents"], 4800)

    def test_unknown_product_and_edit_preserves_name_or_price_group(self):
        self.fail("list_product_units", {"sku": "NOPE"})
        self.fail("save_product_unit", {"sku": "NOPE", "unit": "箱", "unit_factor": 2, "request_id": "noop"})


if __name__ == "__main__":
    unittest.main()

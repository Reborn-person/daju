"""Tests for price lists, special approvals, pricing rules, conflicts, quotes & snapshots."""

from __future__ import annotations

import unittest

from inventory.service import BizError
from inventory.trade.integration import prepare_trade, unit_factor

from test_trade_base import TradeTestCase


def local_today() -> str:
    from datetime import date
    return date.today().strftime("%Y-%m-%d")


class PricingEngineTests(TradeTestCase):
    def setUp(self):
        super().setUp()
        self.make_product("W500", "瓶装水 500mL", "瓶", sale_price_cents=888)  # archive ref price must never be used!
        self.save_unit("W500", "箱", 24)
        self.save_unit("W500", "提", 6)
        self.cust = self.make_partner("C001", "青禾便利店", "customer", price_group="GRP-A")
        self.cid = self.cust["id"]
        self.sup = self.make_partner("S001", "水厂", "supplier")

    def test_reference_sale_price_never_auto_used_and_price_not_found(self):
        r = self.fail("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 1})
        self.assertEqual(r["error"]["code"], "PRICE_NOT_FOUND")
        r2 = self.fail("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 1})
        self.assertEqual(r2["error"]["code"], "PRICE_NOT_FOUND")
        # No cost/historical price fallback either.
        self.fail("sale", {"sku": "W500", "unit": "瓶", "quantity": 1, "price_mode": "auto", "quote_ref": "bogus", "request_id": "nofb"})

    def test_standard_customer_group_discount_and_special_workflow_sample(self):
        today = local_today()
        # Standard 300/bottle, C001 customer price 280/bottle, group discount 9000 (9折).
        self.save_list("standard", "STD", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}], name="标准售价")
        # Customer group price (via kind=customer + price_group, no partner_id)
        self.save_list("customer", "G-A", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 285}], price_group="GRP-A", name="客户组A价")
        self.save_list("customer", "C-1", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 280}], partner_id=self.cid, name="青禾专价")
        self.save_list("discount", "G-D9", [{"sku": "W500", "unit": "瓶", "discount_bps": 9000}], price_group="GRP-A", name="组九折")

        # 1. Customer specific wins over group -> 280 * 0.9 = 252
        q = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 10})["data"]
        self.assertEqual(q["unit_price_cents"], 252)
        self.assertEqual(q["total_cents"], 2520)
        self.assertEqual(q["base_price_cents"], 280)
        self.assertEqual(q["discount_bps"], 9000)
        self.assertEqual(q["base_quantity"], 10)
        self.assertTrue(isinstance(q["explanation"], str) and len(q["explanation"]) > 0)
        self.assertIsInstance(q["excluded"], list)
        self.assertTrue(all("code" in e and "reason" in e for e in q["excluded"]))

        # 2. Special price draft -> pending -> approved; before approval quote still 252.
        sp = self.save_list("special", "R-240", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 240}],
                            partner_id=self.cid, reason="大促特批", valid_from=today, valid_to=today)
        self.assertEqual(sp["status"], "draft")
        q_draft = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 10})["data"]
        self.assertEqual(q_draft["unit_price_cents"], 252)

        sp = self.ok("review_special_price", {
            "id": sp["id"], "expected_revision": sp["revision"], "action": "submit", "request_id": "sp-sub",
        })["data"]
        self.assertEqual(sp["status"], "pending")
        self.assertEqual(self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 10})["data"]["unit_price_cents"], 252)

        # Cannot approve without approver; AI cannot approve.
        bad_ap = self.fail("review_special_price", {"id": sp["id"], "expected_revision": sp["revision"], "action": "approve", "request_id": "sp-no-ap"})
        self.assertEqual(bad_ap["error"]["code"], "INVALID_ARGUMENT")
        ai_rev = self.fail("review_special_price", {"id": sp["id"], "expected_revision": sp["revision"], "action": "approve", "approver": "bot", "request_id": "sp-ai"}, source="mcp")
        self.assertEqual(ai_rev["error"]["code"], "FORBIDDEN")

        sp = self.ok("review_special_price", {
            "id": sp["id"], "expected_revision": sp["revision"], "action": "approve", "approver": "店长王", "request_id": "sp-app",
        })["data"]
        self.assertEqual(sp["status"], "approved")
        self.assertTrue(sp["approver"] and sp["approved_at"])

        # Approved special overrides customer price & discount (no stacking -> 240 not 216).
        qs = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 10})["data"]
        self.assertEqual(qs["price_source"], "special")
        self.assertEqual(qs["unit_price_cents"], 240)
        self.assertEqual(qs["total_cents"], 2400)
        self.assertEqual(qs["discount_bps"], 10000)

        # Complete shared sample SAL-001 on WH-B/B-01
        self.setup_warehouse_bins("WH-A", "A-01")
        self.setup_warehouse_bins("WH-B", "B-01")
        self.ok("purchase", {
            "partner_id": self.sup["id"], "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "buy5",
            "lines": [{"sku": "W500", "unit": "箱", "quantity": 5, "unit_price_cents": 4800}],
        })
        t = self.ok("transfer_stock", {
            "request_id": "tr2",
            "lines": [{"sku": "W500", "unit": "箱", "quantity": 2, "from_warehouse_id": "WH-A", "from_location_id": "A-01", "to_warehouse_id": "WH-B", "to_location_id": "B-01"}],
        })["data"]
        self.assertEqual(t["lines"][0]["base_quantity"], 48)
        # Get fresh quote (same as qs since nothing changed) and place sale.
        qs_fresh = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 10})["data"]
        sal = self.ok("sale", {
            "partner_id": self.cid, "warehouse_id": "WH-B", "location_id": "B-01", "request_id": "sal-001",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 10, "price_mode": "auto", "quote_ref": qs_fresh["quote_ref"]}],
        })["data"]
        self.assertEqual(sal["total_cents"], 2400)
        ln = sal["lines"][0]
        self.assertEqual((ln["quantity"], ln["unit_price_cents"], ln["base_quantity"], ln["price_source"]), (10, 240, 10, "special"))
        self.assertEqual(self.ok("get_stock", {"sku": "W500", "location_id": "A-01"})["data"]["stock"], 72)
        self.assertEqual(self.ok("get_stock", {"sku": "W500", "location_id": "B-01"})["data"]["stock"], 38)
        self.assertEqual(self.ok("get_stock", {"sku": "W500"})["data"]["stock"], 110)

        # Revoke special: new quote goes back to 252; existing SAL-001 snapshot unchanged.
        rev_sp = self.ok("review_special_price", {
            "id": sp["id"], "expected_revision": sp["revision"], "action": "revoke", "note": "促销结束", "request_id": "sp-rev",
        })["data"]
        self.assertEqual(rev_sp["status"], "revoked")
        q_after = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 10})["data"]
        self.assertEqual(q_after["unit_price_cents"], 252)
        sal_doc = self.ok("get_document", {"id": sal["id"]})["data"]
        self.assertEqual(sal_doc["total_cents"], 2400)
        self.assertEqual(sal_doc["partner"], "青禾便利店")
        self.assertEqual(sal_doc["lines"][0]["unit_price_cents"], 240)

        # Modifying approved special requires re-approval: save_price_list resets to draft.
        # Change special price back to draft via submit from revoked? Rejected/revoked submit allowed:
        re_sub = self.ok("review_special_price", {
            "id": sp["id"], "expected_revision": rev_sp["revision"], "action": "submit", "request_id": "sp-resub",
        })["data"]
        self.assertEqual(re_sub["status"], "pending")
        rej = self.ok("review_special_price", {
            "id": sp["id"], "expected_revision": re_sub["revision"], "action": "reject", "note": "不批", "request_id": "sp-rej",
        })["data"]
        self.assertEqual(rej["status"], "rejected")
        # Edit rejected special content -> stays/returns to draft
        ed = self.save_list("special", "R-240", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 235}],
                            id=sp["id"], expected_revision=rej["revision"], partner_id=self.cid,
                            reason="新特批申请", valid_from=today, valid_to=today, request_id="sp-edit-235")
        self.assertEqual(ed["status"], "draft")
        self.assertIsNone(ed["approved_at"])

    def test_rounding_half_up_256_5_to_257_and_too_small_discount_rejected(self):
        self.save_list("standard", "STD2", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 285}])
        self.save_list("discount", "D9", [{"sku": "W500", "unit": "瓶", "discount_bps": 9000}])
        q = self.ok("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 4})["data"]
        self.assertEqual(q["unit_price_cents"], 257)
        self.assertEqual(q["total_cents"], 257 * 4)
        self.assertEqual(q["discount_bps"], 9000)
        self.assertEqual(q["base_price_cents"], 285)

        # 285 * 1 bps -> 0.0285 cents -> rounds to 0 -> reject, do not give away for free.
        # discount_bps=1 itself is in 1..10000 range (accepted on publish), quote must reject <1 cent result.
        self.make_product("W-TINY", "小值水", "瓶")
        self.save_list("standard", "STD-TINY", [{"sku": "W-TINY", "unit": "瓶", "unit_price_cents": 285}])
        self.save_list("discount", "D-TINY", [{"sku": "W-TINY", "unit": "瓶", "discount_bps": 1}])
        r_tiny = self.fail("resolve_price", {"sku": "W-TINY", "unit": "瓶", "quantity": 1})
        self.assertEqual(r_tiny["error"]["code"], "PRICE_NOT_FOUND")

    def test_low_rounded_price_rejected_explicitly(self):
        self.save_list("standard", "STD-LOW", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 1}])
        self.save_list("discount", "D-LOW", [{"sku": "W500", "unit": "瓶", "discount_bps": 100}])
        # Only evaluate this new rule (disable old standard & old discount from other tests? fresh setUp per test method!)
        q_err = self.fail("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 1})
        self.assertEqual(q_err["error"]["code"], "PRICE_NOT_FOUND")

    def test_date_boundaries_min_base_quantity_quantity_tiers_and_unit_rules(self):
        today = local_today()
        self.save_list("standard", "STD-D", [
            {"sku": "W500", "unit": "瓶", "unit_price_cents": 300, "min_base_quantity": 1},
            {"sku": "W500", "unit": "瓶", "unit_price_cents": 290, "min_base_quantity": 24},
            {"sku": "W500", "unit": "瓶", "unit_price_cents": 285, "min_base_quantity": 48},
        ])
        # Boundary dates: valid_from == today, valid_to == today inclusive
        q1 = self.ok("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 23})["data"]
        self.assertEqual(q1["unit_price_cents"], 300)
        q2 = self.ok("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 24})["data"]
        self.assertEqual(q2["unit_price_cents"], 290)
        # 1 箱 = 24 bottles -> 290 * 24 (per box unit price via base fallback)
        qbox = self.ok("resolve_price", {"sku": "W500", "unit": "箱", "quantity": 1})["data"]
        self.assertEqual(qbox["base_quantity"], 24)
        self.assertEqual(qbox["unit_price_cents"], 290 * 24)
        self.assertEqual(qbox["total_cents"], 290 * 24)

        # Tiered rule specific to box (6900 per box, no reverse derivation from other packs)
        self.save_list("customer", "C-BOX", [{"sku": "W500", "unit": "箱", "unit_price_cents": 6900}], partner_id=self.cid)
        qb = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "箱", "quantity": 1})["data"]
        self.assertEqual(qb["unit_price_cents"], 6900)  # exact box price used, NOT 300*24

        # Discount matches specified transaction unit only: discount on 瓶 does not apply to 箱
        self.save_list("discount", "D-BOTTLE", [{"sku": "W500", "unit": "瓶", "discount_bps": 8000}])
        q_disc_b = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 1})["data"]
        self.assertEqual(q_disc_b["unit_price_cents"], 240)  # 300 * 0.8 = 240
        q_box_after_d = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "箱", "quantity": 1})["data"]
        self.assertEqual(q_box_after_d["unit_price_cents"], 6900)

        # Inclusive date boundaries via compute_quote on non-overlapping SKU 'W-BOUND'
        self.make_product("W-BOUND", "边界商品", "瓶")
        self.save_list("standard", "STD-WIN", [{"sku": "W-BOUND", "unit": "瓶", "unit_price_cents": 123}],
                       valid_from="2026-06-10", valid_to="2026-06-20")
        from inventory.trade.pricing import compute_quote
        with self.service.store.read() as conn:
            self.assertEqual(compute_quote(conn, partner_id=None, partner=None, sku="W-BOUND", unit="瓶", quantity=1, as_of="2026-06-10")["unit_price_cents"], 123)
            self.assertEqual(compute_quote(conn, partner_id=None, partner=None, sku="W-BOUND", unit="瓶", quantity=1, as_of="2026-06-20")["unit_price_cents"], 123)
            with self.assertRaises(BizError) as cm1:
                compute_quote(conn, partner_id=None, partner=None, sku="W-BOUND", unit="瓶", quantity=1, as_of="2026-06-09")
            self.assertEqual(cm1.exception.code, "PRICE_NOT_FOUND")
            with self.assertRaises(BizError) as cm2:
                compute_quote(conn, partner_id=None, partner=None, sku="W-BOUND", unit="瓶", quantity=1, as_of="2026-06-21")
            self.assertEqual(cm2.exception.code, "PRICE_NOT_FOUND")

    def test_publish_rejects_overlapping_same_tier_conflict_and_inactive_excluded(self):
        self.save_list("standard", "STD-A", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}],
                       valid_from="2026-01-01", valid_to="2026-12-31")
        clash = self.fail("save_price_list", {
            "kind": "standard", "code": "STD-B", "name": "重叠标准价", "valid_from": "2026-06-01", "valid_to": None,
            "rules": [{"sku": "W500", "unit": "瓶", "unit_price_cents": 250}], "request_id": "std-clash",
        })
        self.assertEqual(clash["error"]["code"], "PRICE_CONFLICT")

        # Non-overlapping date range allowed, inclusive boundary respected via compute_quote
        from inventory.trade.pricing import compute_quote
        self.save_list("standard", "STD-FUTURE", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 320}],
                       valid_from="2027-01-01", valid_to="2027-12-31")
        with self.service.store.read() as conn:
            self.assertEqual(compute_quote(conn, partner_id=None, partner=None, sku="W500", unit="瓶", quantity=1, as_of="2026-12-31")["unit_price_cents"], 300)
            self.assertEqual(compute_quote(conn, partner_id=None, partner=None, sku="W500", unit="瓶", quantity=1, as_of="2027-01-01")["unit_price_cents"], 320)
            # If an old/injected conflicting rule exists in DB bypassing publish validation -> PRICE_CONFLICT at resolve time.
            now = "2026-12-25T00:00:00+00:00"
            conn.execute(
                "INSERT INTO trade_price_lists (id, kind, code, name, valid_from, valid_to, active, status, revision, created_at, updated_at) "
                "VALUES ('PL-BAD', 'standard', 'STD-BAD', '手工插入冲突', '2026-01-01', NULL, 1, 'published', 1, ?, ?)", (now, now),
            )
            conn.execute(
                "INSERT INTO trade_price_rules (id, list_id, sku, unit, min_base_quantity, unit_price_cents, created_at) "
                "VALUES ('R-BAD', 'PL-BAD', 'W500', '瓶', 1, 111, ?)", (now,),
            )
            with self.assertRaises(BizError) as cm:
                compute_quote(conn, partner_id=None, partner=None, sku="W500", unit="瓶", quantity=1, as_of="2026-12-25")
            self.assertEqual(cm.exception.code, "PRICE_CONFLICT")

    def test_same_min_qty_within_one_list_rejected(self):
        r = self.fail("save_price_list", {
            "kind": "standard", "code": "DUP-R", "name": "重门槛", "valid_from": "2026-01-01",
            "rules": [
                {"sku": "W500", "unit": "瓶", "unit_price_cents": 300, "min_base_quantity": 10},
                {"sku": "W500", "unit": "瓶", "unit_price_cents": 290, "min_base_quantity": 10},
            ], "request_id": "dup-tier",
        })
        self.assertEqual(r["error"]["code"], "PRICE_CONFLICT")

    def test_discount_priority_customer_over_group_over_general_and_bps_range(self):
        self.save_list("standard", "STD", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 200}])
        self.save_list("discount", "D-GEN", [{"sku": "W500", "unit": "瓶", "discount_bps": 9000}])  # 180
        q_gen = self.ok("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 1})["data"]
        self.assertEqual(q_gen["unit_price_cents"], 180)
        self.assertEqual(q_gen["price_source"], "discount")

        self.save_list("discount", "D-GRP", [{"sku": "W500", "unit": "瓶", "discount_bps": 8500}], price_group="GRP-A")
        q_grp = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 1})["data"]
        self.assertEqual(q_grp["unit_price_cents"], 170)

        self.save_list("discount", "D-CUST", [{"sku": "W500", "unit": "瓶", "discount_bps": 9500}], partner_id=self.cid)
        q_c = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 1})["data"]
        self.assertEqual(q_c["unit_price_cents"], 190)
        self.assertEqual(self.ok("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 1})["data"]["unit_price_cents"], 180)

        # Invalid bps rejected
        for bps in (0, 10001, -5, True, 9000.5):
            r = self.fail("save_price_list", {
                "kind": "discount", "code": f"BAD-{bps}", "name": "坏折扣", "valid_from": "2020-01-01",
                "rules": [{"sku": "W500", "unit": "瓶", "discount_bps": bps}], "request_id": f"bad-bps-{bps}",
            })
            self.assertEqual(r["error"]["code"], "INVALID_ARGUMENT")

    def test_supplier_cannot_use_customer_price_or_customer_price_list(self):
        self.save_list("standard", "STD", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}])
        self.save_list("customer", "C-P", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 100}], partner_id=self.cid)
        # Supplier partner_id rejected on resolve_price
        r = self.fail("resolve_price", {"partner_id": self.sup["id"], "sku": "W500", "unit": "瓶", "quantity": 1})
        self.assertEqual(r["error"]["code"], "PARTNER_KIND_MISMATCH")
        # Supplier id cannot be put on customer price list
        bad_l = self.fail("save_price_list", {
            "kind": "customer", "code": "BAD-SUP", "name": "给供应商的专价", "valid_from": "2020-01-01", "partner_id": self.sup["id"],
            "rules": [{"sku": "W500", "unit": "瓶", "unit_price_cents": 1}], "request_id": "sup-pl",
        })
        self.assertEqual(bad_l["error"]["code"], "PARTNER_KIND_MISMATCH")
        # Text partner on sale does not hit customer special price
        qt = self.ok("resolve_price", {"partner": "青禾便利店", "sku": "W500", "unit": "瓶", "quantity": 1})["data"]
        self.assertEqual(qt["unit_price_cents"], 300)
        self.assertEqual(qt["price_source"], "standard")

    def test_price_list_history_active_toggle_and_expected_revision(self):
        pl = self.save_list("standard", "STD-H", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}])
        det1 = self.ok("list_price_lists", {"id": pl["id"]})["data"]
        self.assertEqual(len(det1["history"]), 1)
        self.assertEqual(det1["history"][0]["rules"][0]["unit_price_cents"], 300)

        pl2 = self.ok("save_price_list", {
            "id": pl["id"], "kind": "standard", "code": "STD-H", "name": "标准价改版",
            "valid_from": pl["valid_from"], "active": True, "expected_revision": pl["revision"],
            "rules": [{"sku": "W500", "unit": "瓶", "unit_price_cents": 310}], "request_id": "pl-h-2",
        })["data"]
        self.assertEqual(pl2["revision"], 2)
        det2 = self.ok("list_price_lists", {"id": pl["id"]})["data"]
        self.assertEqual(len(det2["history"]), 2)
        self.assertEqual(det2["history"][0]["revision"], 2)
        self.assertEqual(det2["history"][1]["rules"][0]["unit_price_cents"], 300)
        # Toggle active via save_price_list without changing price
        pl3 = self.ok("save_price_list", {
            "id": pl["id"], "kind": "standard", "code": "STD-H", "name": "标准价改版",
            "valid_from": pl["valid_from"], "active": False, "expected_revision": pl2["revision"],
            "rules": [{"sku": "W500", "unit": "瓶", "unit_price_cents": 310}], "request_id": "pl-h-3",
        })["data"]
        self.assertFalse(pl3["active"])
        self.fail("resolve_price", {"sku": "W500", "unit": "瓶", "quantity": 1})
        active_items = self.ok("list_price_lists", {"kind": "standard", "active": True})["data"]["items"]
        self.assertEqual(active_items, [])

    def test_special_requires_reason_valid_to_for_submit_and_modification_resets_approval(self):
        today = local_today()
        sp = self.save_list("special", "R-X", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 240}],
                            partner_id=self.cid, valid_from=today, valid_to=today)
        # Draft without reason / valid_to rejected on submit
        no_reason = self.fail("review_special_price", {"id": sp["id"], "expected_revision": sp["revision"], "action": "submit", "request_id": "s-nr"})
        self.assertEqual(no_reason["error"]["code"], "INVALID_ARGUMENT")
        # Cannot approve directly from draft
        bad_state = self.fail("review_special_price", {
            "id": sp["id"], "expected_revision": sp["revision"], "action": "approve", "approver": "A", "request_id": "s-jump",
        })
        self.assertEqual(bad_state["error"]["code"], "INVALID_STATUS")

        # Fill reason
        sp2 = self.save_list("special", "R-X", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 240}],
                             id=sp["id"], expected_revision=sp["revision"], partner_id=self.cid,
                             reason="客户试销", valid_from=today, valid_to=today, request_id="sp-upd-reason")
        sub = self.ok("review_special_price", {"id": sp2["id"], "expected_revision": sp2["revision"], "action": "submit", "request_id": "s-sub2"})["data"]
        app = self.ok("review_special_price", {"id": sp["id"], "expected_revision": sub["revision"], "action": "approve", "approver": "主管", "request_id": "s-app2"})["data"]
        self.assertEqual(app["status"], "approved")
        self.assertTrue(app["approved_at"])

        # Changing approved content via save_price_list resets status to draft (re-approval needed)
        ed = self.save_list("special", "R-X", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 238}],
                            id=sp["id"], expected_revision=app["revision"], partner_id=self.cid,
                            reason="客户试销", valid_from=today, valid_to=today, request_id="sp-mod-approved")
        self.assertEqual(ed["status"], "draft")
        # Draft is no longer active for pricing -> no standard price exists -> PRICE_NOT_FOUND
        self.fail("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 1})


class PrepareTradeContractTests(TradeTestCase):
    def setUp(self):
        super().setUp()
        self.make_product("W500", "瓶装水 500mL", "瓶", sale_price_cents=555)
        self.save_unit("W500", "箱", 24)
        self.cust = self.make_partner("C001", "青禾便利店", "customer")
        self.cid = self.cust["id"]
        self.setup_warehouse_bins("WH-A", "A-01")
        self.setup_warehouse_bins("WH-B", "B-01")

    def test_direct_prepare_trade_and_unit_factor_contracts(self):
        with self.service.store.read() as conn:
            self.assertEqual(unit_factor(conn, "W500", "箱"), {"base_unit": "瓶", "unit_factor": 24})
            # Non-existent unit raises BizError
            with self.assertRaises(BizError) as cm:
                unit_factor(conn, "W500", "托")
            self.assertEqual(cm.exception.code, "UNIT_MISMATCH")

            out = prepare_trade(conn, "purchase", None, "散供应商", [
                {"sku": "W500", "unit": "箱", "quantity": 2, "unit_price_cents": 4800, "warehouse_id": "WH-A", "location_id": "A-01"},
            ], as_of="2026-06-01", source="web")
            self.assertEqual(out["partner_id"], None)
            self.assertEqual(out["partner"], "散供应商")
            self.assertEqual(len(out["lines"]), 1)
            ln = out["lines"][0]
            self.assertEqual((ln["unit_factor"], ln["base_quantity"], ln["unit_price_cents"], ln["total_cents"]), (24, 48, 4800, 9600))
            self.assertEqual((ln["warehouse_id"], ln["location_id"]), ("WH-A", "A-01"))

    def test_auto_price_quote_ref_change_and_rollback_of_multi_line_order(self):
        self.save_list("standard", "STD", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 300}])
        self.save_list("standard", "STD-B", [{"sku": "W500", "unit": "箱", "unit_price_cents": 6800}])
        # Prepare stock for sale into WH-A/A-01
        self.ok("purchase", {"sku": "W500", "unit": "瓶", "quantity": 200, "unit_price_cents": 200, "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "stk1"})

        q = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 10})["data"]
        # Submit valid multi-line order
        r1 = self.ok("sale", {
            "partner_id": self.cid, "request_id": "order-ok", "warehouse_id": "WH-A", "location_id": "A-01",
            "lines": [
                {"sku": "W500", "unit": "瓶", "quantity": 10, "price_mode": "auto", "quote_ref": q["quote_ref"]},
                {"sku": "W500", "unit": "箱", "quantity": 1, "price_mode": "auto", "quote_ref": self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "箱", "quantity": 1})["data"]["quote_ref"]},
            ],
        })["data"]
        self.assertEqual(len(r1["lines"]), 2)
        # Line order & snapshot preserved
        self.assertEqual(r1["lines"][0]["unit"], "瓶")
        self.assertEqual(r1["lines"][1]["unit"], "箱")
        self.assertEqual(r1["lines"][1]["unit_factor"], 24)
        stock_after_ok = self.ok("get_stock", {"sku": "W500"})["data"]["stock"]

        # Change standard price after quote -> old quote_ref must trigger PRICE_CHANGED and rollback whole multi-line order.
        old_pl = self.ok("list_price_lists", {"kind": "standard"})["data"]["items"]
        std_pl = next(x for x in old_pl if x["code"] == "STD")
        self.save_list("standard", "STD", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 305}],
                       id=std_pl["id"], expected_revision=std_pl["revision"], valid_from=std_pl["valid_from"],
                       request_id="std-price-up")

        r_fail = self.fail("sale", {
            "partner_id": self.cid, "request_id": "order-stale", "warehouse_id": "WH-A", "location_id": "A-01",
            "lines": [
                {"sku": "W500", "unit": "箱", "quantity": 1, "price_mode": "auto", "quote_ref": self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "箱", "quantity": 1})["data"]["quote_ref"]},
                {"sku": "W500", "unit": "瓶", "quantity": 10, "price_mode": "auto", "quote_ref": q["quote_ref"]},
            ],
        })
        self.assertEqual(r_fail["error"]["code"], "PRICE_CHANGED")
        # Stock and documents unchanged -> real write txn rolled back!
        self.assertEqual(self.ok("get_stock", {"sku": "W500"})["data"]["stock"], stock_after_ok)
        self.assertEqual(len(self.ok("list_documents", {"kind": "sale"})["data"]["items"]), 1)

    def test_legacy_single_line_explicit_price_and_text_partner_compat(self):
        self.ok("purchase", {"sku": "W500", "unit": "瓶", "quantity": 20, "unit_price_cents": 200, "request_id": "stk-leg"})
        # Legacy explicit price without partner_id stays manual and works.
        r = self.ok("sale", {
            "sku": "W500", "unit": "瓶", "quantity": 3, "unit_price_cents": 1234, "partner": "门口张阿姨", "request_id": "leg-1",
        })["data"]
        self.assertEqual(r["total_cents"], 3 * 1234)
        self.assertEqual(r["partner"], "门口张阿姨")
        self.assertIsNone(r["partner_id"])
        self.assertEqual(r["lines"][0]["unit_factor"], 1)

    def test_manual_price_cannot_bypass_approved_special_but_allowed_without(self):
        self.ok("purchase", {"sku": "W500", "unit": "瓶", "quantity": 20, "unit_price_cents": 200, "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "stk-man"})
        today = local_today()
        sp = self.save_list("special", "R-240", [{"sku": "W500", "unit": "瓶", "unit_price_cents": 240}],
                            partner_id=self.cid, reason="专供", valid_from=today, valid_to=today)
        # Draft special: manual price allowed
        r_ok = self.ok("sale", {
            "partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 2, "unit_price_cents": 250,
            "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "man-draft",
        })["data"]
        self.assertEqual(r_ok["lines"][0]["price_source"], "manual")

        self.ok("review_special_price", {"id": sp["id"], "expected_revision": sp["revision"], "action": "submit", "request_id": "sp-s"})
        self.ok("review_special_price", {"id": sp["id"], "expected_revision": sp["revision"] + 1, "action": "approve", "approver": "李主管", "request_id": "sp-a"})
        r_bypass = self.fail("sale", {
            "partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 2, "unit_price_cents": 250,
            "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "man-bypass",
        })
        self.assertEqual(r_bypass["error"]["code"], "SPECIAL_PRICE_POLICY")
        # Auto with valid quote works
        q = self.ok("resolve_price", {"partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 2})["data"]
        r_auto = self.ok("sale", {
            "partner_id": self.cid, "sku": "W500", "unit": "瓶", "quantity": 2, "price_mode": "auto", "quote_ref": q["quote_ref"],
            "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "auto-ok",
        })["data"]
        self.assertEqual(r_auto["total_cents"], 480)


if __name__ == "__main__":
    unittest.main()

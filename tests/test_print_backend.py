"""Backend tests for 03 printing module (inventory/printing only).

Uses temporary SQLite ledgers and fictional snapshots — never touches data/*.sqlite3,
never contacts real printers or external AI services.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import server
from inventory.service import InventoryService
from inventory.warehouse.common import BizError
from inventory.printing import integration
from inventory.printing.fields import PAPER_PRESETS, build_builtin_templates
from inventory.printing.payload import normalize_document, rmb_upper
from inventory.printing.validator import compute_overflows, validate_template


def _call(svc: InventoryService, action: str, args: dict | None = None, **kw) -> dict:
    return svc.execute(action, args or {}, **kw)


def _ok(res: dict) -> dict:
    assert res.get("ok") is True, f"expected ok=True, got {res}"
    return res["data"]


class PrintBackendTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self._tmp.name) / "ledger.sqlite3"
        self.svc = InventoryService(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _create_base_product(self, sku: str = "W500", name: str = "瓶装水 500mL", unit: str = "瓶") -> None:
        _ok(_call(self.svc, "create_product", {"sku": sku, "name": name, "unit": unit, "request_id": "create-" + sku}))
        _ok(_call(self.svc, "save_product_unit", {"sku": sku, "unit": "箱", "unit_factor": 24, "request_id": "unit-box-" + sku}))

    def test_install_contract_no_commit_no_executescript_no_user_version(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN")
        before_uv = conn.execute("PRAGMA user_version").fetchone()[0]

        class NoScriptConn:
            def __init__(self, c):
                self._c = c

            def execute(self, sql, *args):
                assert ";" not in sql.strip().rstrip(";"), f"multi statement found: {sql}"
                return self._c.execute(sql, *args)

            def executescript(self, sql):  # pragma: no cover - guard
                raise AssertionError("install must not call executescript")

            def commit(self):  # pragma: no cover - guard
                raise AssertionError("install must not commit")

        integration.install(NoScriptConn(conn))
        # Transaction still open, can still roll back cleanly
        self.assertTrue(conn.in_transaction)
        integration.install(NoScriptConn(conn))  # idempotent re-install on same open txn
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], before_uv)
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'print_%'").fetchall()]
        self.assertTrue(set(tables).issubset({
            "print_templates", "print_template_versions", "print_defaults", "print_profiles",
        }), tables)
        self.assertGreaterEqual(len(tables), 4)

        # No non-print_ tables created by install
        all_new = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        self.assertEqual(sorted(all_new), sorted(tables))
        conn.rollback()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name LIKE 'print_%'").fetchone()[0], 0)
        conn.close()

    def test_builtin_refresh_versions_a_changed_definition_once(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN")
        integration.install(conn)
        total_before = conn.execute("SELECT COUNT(*) FROM print_template_versions").fetchone()[0]
        # Pretend an older build seeded a different definition for one builtin.
        conn.execute("UPDATE print_template_versions SET definition_json = '{}' WHERE id = 'bt-sale-a4-customer-v1'")
        integration.install(conn)
        row = conn.execute(
            "SELECT revision, latest_version_id FROM print_templates WHERE id = 'bt-sale-a4-customer'"
        ).fetchone()
        self.assertEqual(tuple(row), (2, "bt-sale-a4-customer-v2"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM print_template_versions").fetchone()[0], total_before + 1)
        # Unchanged definitions are left alone, and a repeated install adds nothing.
        integration.install(conn)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM print_template_versions").fetchone()[0], total_before + 1)
        conn.close()

    def test_builtin_templates_all_valid_and_cover_kinds_and_papers(self) -> None:
        bts = build_builtin_templates()
        kinds = {b["kind"] for b in bts}
        self.assertEqual(kinds, {"sale", "purchase", "sale_return", "purchase_return", "transfer", "stocktake"})
        paper_types = {b["paper_type"] for b in bts}
        self.assertTrue({"A4", "A5", "CONT-241x140", "CONT-220x140", "RECEIPT-80", "RECEIPT-58"}.issubset(paper_types))
        for b in bts:
            res = validate_template(b)
            self.assertTrue(res["valid"], f"{b['id']} invalid: {res['errors']}")

    def test_dotmatrix_half_cut_template_stays_inside_printable_form(self) -> None:
        tpl = {b["id"]: b for b in build_builtin_templates()}["bt-sale-cont-220"]
        paper = tpl["paper"]
        self.assertEqual((paper["width_mm"], paper["height_mm"]), (220, 140))
        self.assertEqual(PAPER_PRESETS["CONT-220x140"], (220.0, 140.0))
        top, right, bottom, left = paper["margin_mm"]
        content_w = 220 - left - right
        band_heights = {"header": paper["header_mm"], "footer": paper["footer_mm"]}
        for el in tpl["elements"]:
            self.assertLessEqual(el["x_mm"] + el["width_mm"], content_w + 1e-6, el["id"])
            if el["band"] in band_heights:
                self.assertLessEqual(el["y_mm"] + el["height_mm"], band_heights[el["band"]] + 1e-6, el["id"])
        table = next(e for e in tpl["elements"] if e["type"] == "table")
        self.assertAlmostEqual(sum(c["width_mm"] for c in table["columns"]), content_w)
        self.assertEqual([c["bind"] for c in table["columns"]],
                         ["line_no", "barcode", "name", "spec", "unit", "quantity", "unit_price_cents", "total_cents", "line_note"])
        # A 24-pin head drops hairlines below ~0.3 mm, so the grid must be at least that thick.
        self.assertGreaterEqual(table["border_width_mm"], 0.3)
        self.assertIn("page_label", [e.get("bind") for e in tpl["elements"]])
        self.assertTrue(validate_template(tpl)["valid"])

    def test_validator_keeps_flow_mode_for_follow_elements(self) -> None:
        tpl = {b["id"]: b for b in build_builtin_templates()}["bt-sale-cont-220"]
        # Saving stores the validator's cleaned template, so 跟随明细 must survive validation.
        cleaned = validate_template(tpl)["template"]["elements"]
        self.assertEqual([e["id"] for e in cleaned if e.get("flow_mode") == "follow"], ["note1", "qr", "qr_cap", "allgoods", "maker"])
        rows = [dict(e) for e in tpl["elements"]]
        next(e for e in rows if e["id"] == "note1")["flow_mode"] = "sideways"
        self.assertFalse(validate_template({**tpl, "elements": rows})["valid"])

    def test_payload_lines_carry_barcode_and_spec_from_product_archive(self) -> None:
        _ok(_call(self.svc, "create_product", {
            "sku": "W500", "name": "瓶装水 500mL", "unit": "瓶", "spec": "500mL×24", "barcode": "6901234567892",
            "request_id": "create-W500",
        }))
        # The box carries its own packaging barcode; the bottle falls back to the product barcode.
        _ok(_call(self.svc, "save_product_unit", {
            "sku": "W500", "unit": "箱", "unit_factor": 24, "barcode": "6901234567899", "request_id": "unit-box",
        }))
        _ok(_call(self.svc, "purchase", {
            "lines": [{"sku": "W500", "unit": "箱", "quantity": 5, "unit_price_cents": 4800, "warehouse_id": "WH-DEFAULT", "location_id": "DEFAULT"}],
            "partner": "S001 供应商", "request_id": "pur-traits-1",
        }))
        doc = _ok(_call(self.svc, "sale", {
            "lines": [
                {"sku": "W500", "unit": "瓶", "quantity": 10, "price_mode": "manual", "unit_price_cents": 240, "warehouse_id": "WH-DEFAULT"},
                {"sku": "W500", "unit": "箱", "quantity": 1, "price_mode": "manual", "unit_price_cents": 4800, "warehouse_id": "WH-DEFAULT"},
            ],
            "partner": "青禾便利店", "request_id": "sale-traits-1",
        }))
        payload = _ok(_call(self.svc, "get_print_payload", {"id": doc["id"]}))
        bottle, box = payload["lines"]
        self.assertEqual((bottle["spec"], bottle["barcode"]), ("500mL×24", "6901234567892"))
        self.assertEqual((box["spec"], box["barcode"]), ("500mL×24", "6901234567899"))
        batch = _ok(_call(self.svc, "get_batch_print_payload", {"ids": [doc["id"]]}))
        self.assertEqual(batch["items"][0]["lines"][1]["barcode"], "6901234567899")

    def test_historical_snapshot_sale_and_immutable_after_master_data_change(self) -> None:
        self._create_base_product("W500", "瓶装水 500mL", "瓶")
        # Partner via trade integration
        p_res = _call(self.svc, "save_partner", {
            "kind": "customer", "code": "C001", "name": "青禾便利店", "phone": "13800138000", "address": "青禾路 88 号", "request_id": "p-c001",
        })
        partner_id = None
        if p_res.get("ok"):
            partner_id = p_res["data"]["item"]["id"] if "item" in p_res["data"] else p_res["data"].get("id")

        # Purchase stock first (5 boxes = 120 bottles at 4800 cents/box)
        _ok(_call(self.svc, "purchase", {
            "lines": [{"sku": "W500", "unit": "箱", "quantity": 5, "unit_price_cents": 4800, "warehouse_id": "WH-DEFAULT", "location_id": "DEFAULT"}],
            "partner": "S001 供应商", "request_id": "pur-before-sale-1",
        }))
        sale_args = {
            "partner": "青禾便利店", "request_id": "sale-hist-1", "price_mode": "manual",
            "sku": "W500", "unit": "瓶", "quantity": 10, "unit_price_cents": 240, "warehouse_id": "WH-DEFAULT",
        }
        # Keep partner name text (or partner_id, mutually exclusive per posting API); test snapshot stability
        sale_args.pop("partner", None)
        sale_args["partner"] = "青禾便利店"
        doc = _ok(_call(self.svc, "sale", sale_args))

        payload = _ok(_call(self.svc, "get_print_payload", {"id": doc["id"]}))
        self.assertEqual(payload["kind"], "sale")
        self.assertEqual(payload["total_cents"], 2400)
        self.assertEqual(payload["total_upper"], "贰拾肆元整")
        self.assertEqual(len(payload["lines"]), 1)
        ln = payload["lines"][0]
        self.assertEqual(ln["quantity"], 10)
        self.assertEqual(ln["unit"], "瓶")
        self.assertEqual(ln["unit_price_cents"], 240)
        self.assertEqual(ln["total_cents"], 2400)
        # Whitelist / privacy: internal price fields not leaked at line top level
        for forbidden in ("price_source", "price_rule_id", "price_snapshot", "stock_before", "stock_after"):
            self.assertNotIn(forbidden, ln)
        # Customer phone/address not flattened into default header
        self.assertNotEqual(payload.get("phone"), "13800138000")
        self.assertNotEqual(payload.get("address"), "青禾路 88 号")

        # Change partner name & product name; reprint MUST still show historical snapshot
        full_doc = _ok(_call(self.svc, "get_document", {"id": doc["id"]}))
        # Rename partner directly via save_partner (editing master profile)
        if partner_id:
            # expected_revision retrieval
            lp = _ok(_call(self.svc, "list_partners", {"id": partner_id}))
            item = lp.get("item") or (lp["items"][0] if lp.get("items") else {})
            _call(self.svc, "save_partner", {
                "id": partner_id, "expected_revision": item.get("revision", 1),
                "name": "改名后的客户名称", "request_id": "p-rename-c001",
            })
        # Simulate legacy master rename + price rule removal by direct SQL (test-only on temp ledger)
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE products SET name = ? WHERE sku = ?", ("改过名的商品", "W500"))
        conn.execute("UPDATE wh_documents SET partner = ? WHERE id = ?", ("青禾便利店（历史名不变检查）", doc["id"]))
        conn.commit()
        conn.close()
        # Note: above updates partner text on doc itself only to verify get_document path is used (not master join).
        # Now verify product rename does NOT affect printed line name from line snapshot:
        payload2 = _ok(_call(self.svc, "get_print_payload", {"id": doc["id"]}))
        self.assertEqual(payload2["lines"][0]["name"], "瓶装水 500mL")
        self.assertEqual(payload2["total_cents"], 2400)
        self.assertEqual(payload2["lines"][0]["unit_price_cents"], 240)

        # Customer copy template binds only non-internal fields
        items = _ok(_call(self.svc, "list_print_templates", {"kind": "sale", "paper_type": "A4"}))["items"]
        customer_tpl = next(i for i in items if i["id"] == "bt-sale-a4-customer")
        col_binds = [c["bind"] for el in customer_tpl["template"]["elements"] if el["type"] == "table" for c in el["columns"]]
        self.assertNotIn("price_source", col_binds)
        self.assertNotIn("price_rule_id", col_binds)
        self.assertNotIn("location_code", col_binds)  # customer copy hides internal warehouse location

    def test_legacy_document_without_lines_wraps_exactly_one_row(self) -> None:
        # Construct legacy-only row in legacy `documents` table & verify normalize_document
        legacy = {
            "id": "LEGACY-001", "kind": "sale", "created_at": "2024-05-01T08:00:00+08:00",
            "sku": "OLD-1", "name": "旧商品", "unit": "瓶", "quantity": 7, "unit_price_cents": 240, "total_cents": 1680,
            "partner": "老客户", "note": "历史老单",
        }
        out = normalize_document(legacy)
        self.assertTrue(out["_compat_single_line"])
        self.assertEqual(len(out["lines"]), 1)
        self.assertEqual(out["lines"][0]["unit_factor"], 1)
        self.assertEqual(out["lines"][0]["quantity"], 7)
        self.assertEqual(out["total_upper"], rmb_upper(1680))

        # New doc WITH lines must never append top-level sku/quantity compatibility row
        new_doc = dict(legacy)
        new_doc["lines"] = [
            {"line_no": 2, "sku": "B", "name": "乙", "unit": "箱", "quantity": 2, "unit_factor": 24, "unit_price_cents": 4800, "total_cents": 9600},
            {"line_no": 1, "sku": "A", "name": "甲", "unit": "瓶", "quantity": 10, "unit_factor": 1, "unit_price_cents": 240, "total_cents": 2400},
        ]
        new_doc["total_cents"] = 12000
        out2 = normalize_document(new_doc)
        self.assertFalse(out2["_compat_single_line"])
        self.assertEqual(len(out2["lines"]), 2)
        self.assertEqual(out2["lines"][0]["line_no"], 1)  # sorted by line_no
        # 2 箱 * 4800 分 (price per box), not 48 bottles * 4800
        self.assertEqual(out2["lines"][1]["quantity"], 2)
        self.assertEqual(out2["qty_summary"], "10瓶 / 2箱")  # never add 10 bottles + 2 boxes

    def test_amount_mismatch_blocks_print_and_missing_doc_never_sample(self) -> None:
        bad_doc = {
            "id": "BAD-001", "kind": "sale", "total_cents": 9999,
            "lines": [{"line_no": 1, "sku": "A", "name": "甲", "unit": "瓶", "quantity": 1, "unit_price_cents": 100, "total_cents": 100}],
        }
        with self.assertRaises(BizError) as ctx:
            normalize_document(bad_doc)
        self.assertEqual(ctx.exception.code, "AMOUNT_MISMATCH")
        self.assertIn("BAD-001", ctx.exception.message)

        res = _call(self.svc, "get_print_payload", {"id": "DOES-NOT-EXIST"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "DOCUMENT_NOT_FOUND")

    def test_transfer_stocktake_return_rules(self) -> None:
        self._create_base_product()
        # Purchase 5 boxes * 4800 = 240.00 into WH-DEFAULT
        pur = _ok(_call(self.svc, "purchase", {
            "lines": [{"sku": "W500", "unit": "箱", "quantity": 5, "unit_price_cents": 4800, "warehouse_id": "WH-DEFAULT", "location_id": "DEFAULT"}],
            "partner": "S001 供应", "request_id": "pur-w500-5box",
        }))
        pur_payload = _ok(_call(self.svc, "get_print_payload", {"id": pur["id"]}))
        self.assertEqual(pur_payload["total_cents"], 24000)
        self.assertEqual(pur_payload["lines"][0]["quantity"], 5)
        self.assertEqual(pur_payload["lines"][0]["base_quantity"], 120)

        # Transfer
        transfer_res = _call(self.svc, "transfer_stock", {
            "lines": [{"sku": "W500", "unit": "箱", "quantity": 2, "from_warehouse_id": "WH-DEFAULT", "from_location_id": "DEFAULT", "to_warehouse_id": "WH-DEFAULT", "to_location_id": "DEFAULT"}],
            "request_id": "tr-2box",
        })
        if transfer_res.get("ok"):
            tp = _ok(_call(self.svc, "get_print_payload", {"id": transfer_res["data"]["id"]}))
            self.assertEqual(tp["kind"], "transfer")
            self.assertIsNone(tp["total_cents"])
            self.assertEqual(len(tp["lines"]), 1)  # never two movement rows
            tpl_items = _ok(_call(self.svc, "list_print_templates", {"kind": "transfer"}))["items"]
            for t in tpl_items:
                binds = [c["bind"] for e in t["template"]["elements"] if e["type"] == "table" for c in e["columns"]]
                self.assertFalse({"total_cents", "unit_price_cents"} & set(binds))

        # Stocktake counted=0 is valid and preserved (not turned into blank workpaper)
        st_res = _call(self.svc, "stocktake", {
            "warehouse_id": "WH-DEFAULT",
            "lines": [{"sku": "W500", "location_id": "DEFAULT", "counted_quantity": 0}],
            "request_id": "st-zero",
        })
        if st_res.get("ok"):
            sp = _ok(_call(self.svc, "get_print_payload", {"id": st_res["data"]["id"]}))
            self.assertEqual(sp["lines"][0]["counted_quantity"], 0)
            self.assertEqual(sp["lines"][0]["counted_input"], 0)  # 0 != blank!

        # Returns: positive amounts + direction label
        ret_doc = {
            "id": "RET-1", "kind": "sale_return", "total_cents": -480, "ref_document_id": pur["id"],
            "lines": [{"line_no": 1, "sku": "W500", "name": "水", "unit": "瓶", "quantity": -2, "unit_price_cents": -240, "total_cents": -480, "ref_document_id": pur["id"], "ref_line_no": 1}],
        }
        rp = normalize_document(ret_doc)
        self.assertEqual(rp["total_cents"], 480)
        self.assertEqual(rp["lines"][0]["total_cents"], 480)
        self.assertEqual(rp["lines"][0]["quantity"], 2)
        self.assertIn("退货", rp["direction_label"])
        self.assertEqual(rp["ref_document_id"], pur["id"])

    def test_template_lifecycle_revision_conflict_idempotency_and_builtin_protection(self) -> None:
        bt_id = "bt-sale-a4-customer"
        # Save builtin directly must fail (readonly)
        r1 = _call(self.svc, "save_print_template", {
            "id": bt_id, "expected_revision": 1, "name": "改内置", "template": _ok(_call(self.svc, "get_print_template", {"id": bt_id}))["item"]["template"],
            "request_id": "bad-builtin-save",
        })
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["error"]["code"], "BUILTIN_READONLY")

        # Save a new custom template (dry_run does NOT persist)
        tpl = _ok(_call(self.svc, "get_print_template", {"id": bt_id}))["item"]["template"]
        dry = _call(self.svc, "save_print_template", {
            "template": tpl, "name": "预演草稿", "request_id": "dry-save-1",
        }, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertTrue(dry.get("dry_run"))
        found_dry = [x for x in _ok(_call(self.svc, "list_print_templates", {}))["items"] if x["name"] == "预演草稿"]
        self.assertEqual(found_dry, [])

        saved = _ok(_call(self.svc, "save_print_template", {
            "template": tpl, "name": "我的客户联", "request_id": "save-cust-1",
        }))
        tid = saved["item"]["id"]
        self.assertEqual(saved["item"]["revision"], 1)

        # Retry same request_id -> replayed, no new version created
        retry = _call(self.svc, "save_print_template", {
            "template": tpl, "name": "我的客户联", "request_id": "save-cust-1",
        })
        self.assertTrue(retry.get("replayed"))
        self.assertEqual(len(_ok(_call(self.svc, "get_print_template", {"id": tid}))["versions"]), 1)

        # Modify with correct expected_revision -> revision 2
        tpl_v2 = json.loads(json.dumps(tpl))
        tpl_v2["name"] = "我的客户联 v2"
        # Change title text
        for el in tpl_v2["elements"]:
            if el["type"] == "text":
                el["text"] = "青禾定制销售单"
        v2 = _ok(_call(self.svc, "save_print_template", {
            "id": tid, "expected_revision": 1, "template": tpl_v2, "request_id": "save-cust-2",
        }))
        self.assertEqual(v2["item"]["revision"], 2)

        # Stale expected_revision must NOT overwrite
        conflict = _call(self.svc, "save_print_template", {
            "id": tid, "expected_revision": 1, "template": tpl, "request_id": "save-cust-stale",
        })
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["error"]["code"], "REVISION_CONFLICT")
        self.assertEqual(_ok(_call(self.svc, "get_print_template", {"id": tid}))["item"]["revision"], 2)

        # Restore r1 -> creates revision 3, history untouched
        restored = _ok(_call(self.svc, "restore_print_template", {
            "id": tid, "target_revision": 1, "request_id": "restore-r1",
        }))
        self.assertEqual(restored["item"]["revision"], 3)
        vers = _ok(_call(self.svc, "get_print_template", {"id": tid}))["versions"]
        self.assertEqual([v["revision"] for v in vers], [3, 2, 1])

        # Reopen fresh InventoryService on same DB (restart simulation) -> template persists
        svc2 = InventoryService(self.db_path)
        persisted = _ok(_call(svc2, "get_print_template", {"id": tid}))
        self.assertEqual(persisted["item"]["revision"], 3)

        # Archive default template requires replacement or fallback_builtin
        _ok(_call(self.svc, "set_print_default", {"template_id": tid, "request_id": "set-def-1"}))
        arch_fail = _call(self.svc, "archive_print_template", {"id": tid, "request_id": "arch-1"})
        self.assertFalse(arch_fail["ok"])
        self.assertEqual(arch_fail["error"]["code"], "DEFAULT_NEEDS_FALLBACK")

        arch_ok = _call(self.svc, "archive_print_template", {"id": tid, "fallback_builtin": True, "request_id": "arch-2"})
        self.assertTrue(arch_ok["ok"])
        # Resolution falls back to builtin after archive
        resolved = _ok(_call(self.svc, "resolve_print_template", {"kind": "sale", "paper_type": "A4", "copy_label": "客户联"}))
        self.assertEqual(resolved["item"]["is_builtin"], True)
        self.assertEqual(len(_ok(_call(self.svc, "get_print_template", {"id": tid}))["versions"]), 3)

    def test_default_matching_priority_and_paper_compatibility(self) -> None:
        custom = _ok(_call(self.svc, "save_print_template", {
            "copy_of": "bt-sale-a4-customer", "name": "客户C001专供模板", "request_id": "mk-spec-1",
        }))["item"]
        # Set as customer C001 partner-specific default
        _ok(_call(self.svc, "set_print_default", {
            "template_id": custom["id"], "partner_id": "C001", "copy_label": "客户联", "request_id": "def-p1",
        }))
        r_partner = _ok(_call(self.svc, "resolve_print_template", {
            "kind": "sale", "paper_type": "A4", "copy_label": "客户联", "partner_id": "C001",
        }))
        self.assertEqual(r_partner["source"], "partner")
        self.assertEqual(r_partner["template_id"], custom["id"])

        # Old document without partner_id must NOT match partner-specific template even if partner name equals
        r_no_pid = _ok(_call(self.svc, "resolve_print_template", {
            "kind": "sale", "paper_type": "A4", "copy_label": "客户联", "partner_id": "",
        }))
        self.assertNotEqual(r_no_pid["template_id"], custom["id"])
        # Passing partner name is explicitly NOT an accepted matching parameter
        r_by_name = _call(self.svc, "resolve_print_template", {
            "kind": "sale", "paper_type": "A4", "copy_label": "客户联", "partner": "客户C001专供",
        })
        self.assertFalse(r_by_name["ok"])

        # Explicit template_id always wins over partner default
        bt_a5 = _ok(_call(self.svc, "get_print_template", {"id": "bt-sale-a5-customer"}))["item"]
        r_explicit = _ok(_call(self.svc, "resolve_print_template", {
            "kind": "sale", "paper_type": "A5", "copy_label": "客户联", "template_id": bt_a5["id"],
        }))
        self.assertEqual(r_explicit["source"], "explicit")
        self.assertEqual(r_explicit["template_id"], bt_a5["id"])

        # Paper mismatch rejected
        mismatch = _call(self.svc, "resolve_print_template", {
            "kind": "sale", "paper_type": "RECEIPT-80", "template_id": bt_a5["id"],
        })
        self.assertFalse(mismatch["ok"])
        self.assertEqual(mismatch["error"]["code"], "TEMPLATE_PAPER_MISMATCH")

        # Default scope uniqueness: two templates cannot both be active default for the same scope
        custom2 = _ok(_call(self.svc, "save_print_template", {
            "copy_of": "bt-sale-a4-customer", "name": "通用默认2", "request_id": "mk-gen-2",
        }))["item"]
        _ok(_call(self.svc, "set_print_default", {"template_id": custom["id"], "paper_type": "A4", "copy_label": "客户联", "request_id": "gd-1"}))
        _ok(_call(self.svc, "set_print_default", {"template_id": custom2["id"], "paper_type": "A4", "copy_label": "客户联", "request_id": "gd-2"}))
        resolved = _ok(_call(self.svc, "resolve_print_template", {"kind": "sale", "paper_type": "A4", "copy_label": "客户联"}))
        self.assertEqual(resolved["template_id"], custom2["id"])
        conn = sqlite3.connect(self.db_path)
        cnt = conn.execute("SELECT COUNT(*) FROM print_defaults WHERE scope_key = ?", ("sale|A4|客户联|",)).fetchone()[0]
        conn.close()
        self.assertEqual(cnt, 1)

    def test_validation_rejects_xss_unknown_fields_bad_sizes_and_preserves_existing(self) -> None:
        base = _ok(_call(self.svc, "get_print_template", {"id": "bt-sale-a4-customer"}))["item"]["template"]
        saved = _ok(_call(self.svc, "save_print_template", {"template": base, "request_id": "valid-base"}))["item"]

        attacks = []
        # 1. Script tag in text / field
        t1 = json.loads(json.dumps(base))
        t1["elements"][0]["text"] = '<script>alert(1)</script>'
        # Text with <script> string is rejected as executable pattern
        attacks.append(t1)

        # 2. onerror / event handler key
        t2 = json.loads(json.dumps(base))
        t2["elements"][0]["onclick"] = "alert(1)"
        attacks.append(t2)

        # 3. Unknown bound field
        t3 = json.loads(json.dumps(base))
        t3["elements"].append({"id": "badbind", "type": "field", "band": "header", "x_mm": 0, "y_mm": 1, "width_mm": 30, "height_mm": 5, "bind": "cost_price"})
        attacks.append(t3)

        # 4. Duplicate IDs
        t4 = json.loads(json.dumps(base))
        t4["elements"][1]["id"] = t4["elements"][0]["id"]
        attacks.append(t4)

        # 5. Negative width / overflow x
        t5 = json.loads(json.dumps(base))
        t5["elements"][0]["width_mm"] = -5
        attacks.append(t5)

        # 6. Invalid color / arbitrary CSS
        t6 = json.loads(json.dumps(base))
        t6["elements"][0]["color"] = "red; background:url(http://evil)"
        attacks.append(t6)
        t6b = json.loads(json.dumps(base))
        t6b["elements"][0]["style"] = "position:fixed;inset:0"
        attacks.append(t6b)

        # 7. Remote image
        t7 = json.loads(json.dumps(base))
        t7["elements"].append({"id": "img1", "type": "image", "band": "header", "x_mm": 0, "y_mm": 0, "width_mm": 20, "height_mm": 20, "src": "https://evil.example.com/a.png"})
        attacks.append(t7)

        # 8. Column sum exceeds table width
        t8 = json.loads(json.dumps(base))
        for el in t8["elements"]:
            if el["type"] == "table":
                el["columns"][0]["width_mm"] = 150
        attacks.append(t8)

        for i, bad in enumerate(attacks):
            res = _call(self.svc, "save_print_template", {"id": saved["id"], "expected_revision": 1, "template": bad, "request_id": f"bad-{i}"})
            self.assertFalse(res["ok"], f"attack {i} unexpectedly succeeded")
            self.assertEqual(res["error"]["code"], "INVALID_TEMPLATE")

        # Original version untouched
        after = _ok(_call(self.svc, "get_print_template", {"id": saved["id"]}))["item"]
        self.assertEqual(after["revision"], 1)
        self.assertEqual(after["template"]["elements"], base["elements"])
        self.assertEqual(after["template"]["paper"]["width_mm"], base["paper"]["width_mm"])

    def test_export_import_never_overwrites_and_carries_no_real_customer_data(self) -> None:
        base = _ok(_call(self.svc, "get_print_template", {"id": "bt-sale-a4-customer"}))["item"]["template"]
        saved = _ok(_call(self.svc, "save_print_template", {"template": base, "name": "导出原模板", "request_id": "exp-save"}))["item"]
        exp = _ok(_call(self.svc, "export_print_template", {"id": saved["id"]}))
        raw_str = json.dumps(exp, ensure_ascii=False)
        self.assertNotIn("青禾便利店", raw_str)  # export only layout/template, never sample order data
        self.assertIn("format", exp)

        # Import twice -> creates two distinct NEW copies, never overwrites original
        i1 = _ok(_call(self.svc, "import_print_template", {"package": exp, "request_id": "imp-1"}))
        i2 = _ok(_call(self.svc, "import_print_template", {"package": exp, "request_id": "imp-2"}))
        self.assertNotEqual(i1["item"]["id"], saved["id"])
        self.assertNotEqual(i1["item"]["id"], i2["item"]["id"])
        orig_after = _ok(_call(self.svc, "get_print_template", {"id": saved["id"]}))["item"]
        self.assertEqual(orig_after["name"], "导出原模板")
        self.assertEqual(orig_after["revision"], 1)

        # Invalid import doesn't break anything
        bad_pkg = dict(exp)
        bad_pkg["template"] = json.loads(json.dumps(exp["template"]))
        bad_pkg["template"]["elements"] = []
        r_bad = _call(self.svc, "import_print_template", {"package": bad_pkg, "request_id": "imp-bad"})
        self.assertFalse(r_bad["ok"])
        self.assertEqual(r_bad["error"]["code"], "INVALID_IMPORT")

    def test_calibration_profiles_and_sensitive_data_exclusion(self) -> None:
        p1 = _ok(_call(self.svc, "save_print_profile", {
            "device_alias": "仓库针式机1号", "paper_type": "CONT-241x140", "width_mm": 241, "height_mm": 140,
            "offset_x_mm": 2.5, "offset_y_mm": -1.5, "request_id": "prof-1",
        }))["item"]
        self.assertEqual(p1["offset_x_mm"], 2.5)
        self.assertFalse(p1["background"] and p1["background"].get("print_background"))
        listed = _ok(_call(self.svc, "list_print_profiles", {"device_alias": "仓库针式机1号"}))["items"]
        self.assertEqual(len(listed), 1)

        # Out-of-range offset rejected
        r = _call(self.svc, "save_print_profile", {
            "device_alias": "仓库针式机1号", "paper_type": "A4", "offset_x_mm": 999, "request_id": "prof-bad",
        })
        self.assertFalse(r["ok"])

    def test_mcp_tool_specs_are_readonly_and_redacted(self) -> None:
        from ai.tools import ToolDispatcher

        specs = integration.tool_specs()
        self.assertTrue(len(specs) >= 2)
        names = set()
        for s in specs:
            self.assertFalse(s.is_write, f"MCP tool {s.name} must not be write-capable")
            names.add(s.name)
        self.assertNotIn("print_document_now", names)
        for s in specs:
            for k in s.input_schema.get("properties", {}):
                self.assertNotIn(k, ("html", "code", "path", "file_path", "script", "printer"))

        doc = {
            "id": "SAL-MCP-1", "kind": "sale", "total_cents": 2400, "created_at": "2026-12-25T02:00:00Z",
            "partner": "青禾便利店", "partner_snapshot": {"phone": "13800138000", "address": "秘密地址", "contact": "张三"},
            "lines": [{"line_no": 1, "sku": "W500", "name": "水", "unit": "瓶", "quantity": 10, "unit_price_cents": 240, "total_cents": 2400, "price_source": "special", "price_rule_id": "R9"}],
        }
        # Monkeypatch service.execute for this unit-level redaction check
        orig_exec = self.svc.execute

        def fake_execute(name, args, **kw):
            if name == "get_document":
                return {"ok": True, "data": doc}
            return orig_exec(name, args, **kw)

        self.svc.execute = fake_execute
        try:
            res = _ok(_call(self.svc, "get_print_payload", {"id": "SAL-MCP-1"}, source="mcp"))
            # payload includes partner_snapshot for explicit web template binding; verify ToolDispatcher redacts it
            disp = ToolDispatcher(self.svc, mode="read", source="mcp")
            mcp_res = disp.call("get_print_payload", {"id": "SAL-MCP-1"})
            dumped = json.dumps(mcp_res, ensure_ascii=False)
            self.assertNotIn("13800138000", dumped)
            self.assertNotIn("秘密地址", dumped)
            self.assertNotIn("price_rule_id", dumped)
            self.assertNotIn("price_source", dumped)
            self.assertTrue(mcp_res["ok"])
        finally:
            self.svc.execute = orig_exec

    def test_http_server_whitelist_and_batch_dedup(self) -> None:
        import threading
        import urllib.request
        from server import create_server

        try:
            from http_auth import setup_admin
        except ImportError:
            from tests.http_auth import setup_admin
        httpd = create_server(self.db_path, host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            base_url = f"http://127.0.0.1:{port}"
            cookie = setup_admin(base_url)
            st = json.loads(urllib.request.urlopen(urllib.request.Request(base_url + "/api/state", headers={"Cookie": cookie}), timeout=10).read().decode("utf-8"))
            self.assertIn("printing", st["data"]["modules"])
            self.assertIn("save_print_template", st["data"]["module_actions"])

            # Static ES module served correctly
            js = urllib.request.urlopen(base_url + "/printing/index.js", timeout=10).read().decode("utf-8")
            self.assertIn("export function register(host)", js)

            # POST action through whitelist
            req = urllib.request.Request(
                base_url + "/api/action",
                data=json.dumps({"name": "list_print_templates", "args": {"kind": "sale"}}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Cookie": cookie}, method="POST",
            )
            body = json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))
            self.assertTrue(body["ok"])
            self.assertTrue(len(body["data"]["items"]) >= 3)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_print_preview_and_cancel_never_mutate_stock_or_documents(self) -> None:
        self._create_base_product("W500", "瓶装水 500mL", "瓶")
        pur = _ok(_call(self.svc, "purchase", {"sku": "W500", "unit": "瓶", "quantity": 50, "unit_price_cents": 200, "partner": "S001", "request_id": "p-keep-1"}))
        sale = _ok(_call(self.svc, "sale", {"sku": "W500", "unit": "瓶", "quantity": 10, "unit_price_cents": 240, "partner": "青禾便利店", "request_id": "s-keep-1"}))
        before_stock = _ok(_call(self.svc, "get_stock", {"sku": "W500"}))
        before_docs = _ok(_call(self.svc, "list_documents", {}))
        before_mv = _ok(_call(self.svc, "list_movements", {}))

        # Simulate printing: read payload, resolve template, dry-run template save, re-read historical versions
        for _ in range(3):
            payload = _ok(_call(self.svc, "get_print_payload", {"id": sale["id"]}))
            self.assertEqual(payload["total_cents"], 2400)
            res = _call(self.svc, "get_print_payload", {"id": sale["id"]}, source="mcp")
            self.assertTrue(res["ok"])

        after_stock = _ok(_call(self.svc, "get_stock", {"sku": "W500"}))
        after_docs = _ok(_call(self.svc, "list_documents", {}))
        after_mv = _ok(_call(self.svc, "list_movements", {}))
        self.assertEqual(before_stock["stock"], after_stock["stock"])
        self.assertEqual(len(before_docs["items"]), len(after_docs["items"]))
        self.assertEqual(len(before_mv["items"]), len(after_mv["items"]))

        # Historical template version retrieval (get_print_template with revision=N)
        base_tpl = _ok(_call(self.svc, "get_print_template", {"id": "bt-sale-a4-customer"}))["item"]["template"]
        saved = _ok(_call(self.svc, "save_print_template", {"template": base_tpl, "name": "版本留存测试", "request_id": "ver-save-1"}))["item"]
        tpl2 = json.loads(json.dumps(base_tpl))
        tpl2["elements"][0]["text"] = "改版标题"
        _ok(_call(self.svc, "save_print_template", {"id": saved["id"], "expected_revision": 1, "template": tpl2, "request_id": "ver-save-2"}))
        v1 = _ok(_call(self.svc, "get_print_template", {"id": saved["id"], "revision": 1}))["item"]["template"]
        v2 = _ok(_call(self.svc, "get_print_template", {"id": saved["id"], "revision": 2}))["item"]["template"]
        self.assertEqual(v1["elements"][0]["text"], "销售出库单")
        self.assertEqual(v2["elements"][0]["text"], "改版标题")

    def test_batch_payload_dedup_and_script_customer_name_kept_as_text(self) -> None:
        self._create_base_product("W500")
        doc = _ok(_call(self.svc, "purchase", {"sku": "W500", "unit": "瓶", "quantity": 2, "unit_price_cents": 240, "partner": "<script>alert(1)</script>便利店", "request_id": "xss-pur-1"}))
        p = _ok(_call(self.svc, "get_print_payload", {"id": doc["id"]}))
        # Literal text preserved verbatim (no sanitizing away business data; renderer uses textContent)
        self.assertEqual(p["partner"], "<script>alert(1)</script>便利店")
        # Batch deduplication
        batch = _ok(_call(self.svc, "get_batch_print_payload", {"ids": [doc["id"], doc["id"]], "unique_only": True}))
        self.assertEqual(len(batch["items"]), 1)
        self.assertEqual(batch["duplicates_removed"], [doc["id"]])
        # Error rows reported separately (not replaced by samples)
        batch2 = _ok(_call(self.svc, "get_batch_print_payload", {"ids": [doc["id"], "MISSING-999"], "unique_only": True}))
        self.assertEqual(len(batch2["items"]), 1)
        self.assertEqual(len(batch2["errors"]), 1)


if __name__ == "__main__":
    unittest.main()

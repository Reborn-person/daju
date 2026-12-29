"""Tests for inventory.brands.integration (temp SQLite databases only)."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from inventory.service import InventoryService
from inventory.store import utc_now_iso
from inventory.warehouse.common import BizError
from inventory.brands import integration as brands


class BrandModuleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "test.sqlite3"
        self.svc = self._make_service(self.db_path)

    def _make_service(self, path: Path) -> InventoryService:
        return InventoryService(path)

    def _insert_legacy(self, sku: str, brand: str | None, *, source: str = "source", stock: int = 0, unit: str = "件"):
        now = utc_now_iso()
        with self.svc.store.write() as conn:
            conn.execute(
                "INSERT INTO products (sku, name, unit, stock, low_stock, created_at, updated_at, brand, classification_source) "
                "VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)",
                (sku, f"商品{sku}", unit, stock, now, now, brand, source),
            )

    def test_brand_key_normalization(self):
        self.assertEqual(brands.brand_key(" 海 天 "), brands.brand_key("海天"))
        self.assertEqual(brands.brand_key("ＡＢＣ"), brands.brand_key("abc"))
        self.assertEqual(brands.brand_key("Ｔｅｓｔ\tCo."), brands.brand_key("testco."))
        self.assertEqual(brands.brand_key(None), "")

    def test_migration_columns_backfill_and_restart_stability(self):
        # Pre-existing legacy database (brand columns/tables not yet installed).
        p = Path(self._tmp.name) / "fresh.sqlite3"
        raw = sqlite3.connect(str(p))
        raw.execute(
            "CREATE TABLE products (sku TEXT PRIMARY KEY, name TEXT NOT NULL, unit TEXT NOT NULL, "
            "stock INTEGER NOT NULL DEFAULT 0, low_stock INTEGER NOT NULL DEFAULT 0, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, brand TEXT, classification_source TEXT)"
        )
        now = utc_now_iso()
        legacy_rows = [
            ("S1", "海天", "source"),
            ("S2", "陶华碧", "source"),  # alias of 老干妈
            ("S3", "老干妈", "source"),
            ("S4", "未识别", "unknown"),
            ("S5", "其它类", "source"),
            ("S6", "其他类", "source"),
            ("S7", "", "unknown"),
            ("S8", None, "unknown"),
            ("S9", "随便猜", "inferred_prefix"),
            ("S10", "  海天 ", "source"),
        ]
        for sku, brand, source in legacy_rows:
            raw.execute(
                "INSERT INTO products (sku, name, unit, stock, low_stock, created_at, updated_at, brand, classification_source) "
                "VALUES (?, ?, '件', 3, 0, ?, ?, ?, ?)",
                (sku, f"商品{sku}", now, now, brand, source),
            )
        raw.commit()
        raw.close()

        # Opening service runs warehouse_migrate -> install(conn) in one transaction.
        svc = InventoryService(p)
        with svc.store.read() as conn:
            rev_before = {
                r[0]: (r[1], r[2]) for r in conn.execute("SELECT sku, brand, brand_id FROM products").fetchall()
            }
        # Close and reopen to simulate restart.
        svc2 = InventoryService(p)
        with svc2.store.write() as conn:
            brands.install(conn)
            brands.install(conn)
            rev_after = {
                r[0]: (r[1], r[2]) for r in conn.execute("SELECT sku, brand, brand_id FROM products").fetchall()
            }
        self.assertEqual(rev_before, rev_after)
        with svc2.store.read() as conn:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
            for col in ("brand_id", "brand_source", "catalog_revision", "manual_fields",
                        "min_sale_price_cents", "source_brand", "source_function", "source_row"):
                self.assertIn(col, cols)
            rows = {r["sku"]: dict(r) for r in conn.execute("SELECT * FROM products").fetchall()}
            self.assertEqual(rows["S1"]["brand"], "海天")
            self.assertIsNotNone(rows["S1"]["brand_id"])
            self.assertEqual(rows["S10"]["brand_id"], rows["S1"]["brand_id"])
            self.assertEqual(rows["S2"]["brand"], "老干妈")
            self.assertEqual(rows["S3"]["brand_id"], rows["S2"]["brand_id"])
            for sku in ("S4", "S5", "S6", "S7", "S8", "S9"):
                self.assertIsNone(rows[sku]["brand_id"], sku)
            cnt = conn.execute("SELECT COUNT(*) AS c FROM brand_brands").fetchone()["c"]
            self.assertEqual(cnt, 2)  # only 海天 and 老干妈

    def _insert_rows_raw(self, svc, rows):
        now = utc_now_iso()
        with svc.store.write() as conn:
            for sku, brand, source in rows:
                conn.execute(
                    "INSERT INTO products (sku, name, unit, stock, low_stock, created_at, updated_at, brand, classification_source) "
                    "VALUES (?, ?, '件', 3, 0, ?, ?, ?, ?)",
                    (sku, f"商品{sku}", now, now, brand, source),
                )

    def test_save_list_rename_alias_and_code(self):
        r = self.svc.execute("save_brand", {"name": "海天", "note": "酱油", "aliases": ["海 天牌"], "request_id": "r1"})
        self.assertTrue(r["ok"], r)
        b = r["data"]["brand"]
        self.assertTrue(b["active"])
        self.assertEqual(b["note"], "酱油")
        self.assertIn("海 天牌", b["aliases"])
        self.assertEqual(b["revision"], 1)
        self.assertIsNotNone(b["code"])
        bid = b["id"]
        self.assertTrue(bid.startswith("brand_"))

        # Rename: old name kept as alias, linked product synced and revision bumped.
        self._insert_legacy("P1", "海天")
        with self.svc.store.write() as conn:
            brow = brands.ensure_brand(conn, "海天")
            conn.execute("UPDATE products SET brand_id = ?, brand = ? WHERE sku = 'P1'", (brow["id"], brow["name"]))
        # bump revision by renaming again with expected_revision=1
        r2 = self.svc.execute("save_brand", {"id": bid, "name": "海天味业", "expected_revision": 1, "request_id": "r2"})
        self.assertTrue(r2["ok"], r2)
        nb = r2["data"]["brand"]
        self.assertEqual(nb["name"], "海天味业")
        self.assertIn("海天", nb["aliases"])
        self.assertEqual(nb["revision"], 2)

        with self.svc.store.read() as conn:
            prow = conn.execute("SELECT brand, brand_id, catalog_revision FROM products WHERE sku='P1'").fetchone()
            self.assertEqual(prow["brand"], "海天味业")
            self.assertEqual(prow["brand_id"], bid)
            self.assertEqual(prow["catalog_revision"], 2)

        # Old name resolves via brand_index and ensure_brand returns same brand.
        with self.svc.store.read() as conn:
            idx = brands.brand_index(conn)
            self.assertEqual(idx[brands.brand_key("海天")]["id"], bid)
            self.assertEqual(idx[brands.brand_key("海天味业")]["id"], bid)
        with self.svc.store.write() as conn:
            e = brands.ensure_brand(conn, "海天")
            self.assertEqual(e["id"], bid)
            cnt = conn.execute("SELECT COUNT(*) AS c FROM brand_brands").fetchone()["c"]
            self.assertEqual(cnt, 1)

        # List filter and query.
        lst = self.svc.execute("list_brands", {"query": "海天", "active": True})
        self.assertTrue(lst["ok"])
        self.assertEqual(lst["data"]["total"], 1)
        self.assertEqual(lst["data"]["items"][0]["product_count"], 1)
        self.assertEqual(lst["data"]["unassigned_count"], 0)
        # Unknown key rejected
        bad = self.svc.execute("save_brand", {"id": bid, "expected_revision": 2, "request_id": "r3", "foo": 1})
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["code"], "INVALID_ARGUMENT")

    def test_revision_lock_and_strict_validation(self):
        b = self.svc.execute("save_brand", {"name": "厨邦", "request_id": "a1"})["data"]["brand"]
        # update without expected_revision -> rejected
        r = self.svc.execute("save_brand", {"id": b["id"], "note": "x", "request_id": "a2"})
        self.assertFalse(r["ok"])
        # create without name -> rejected
        r2 = self.svc.execute("save_brand", {"request_id": "a3"})
        self.assertFalse(r2["ok"])
        # placeholder name rejected
        r3 = self.svc.execute("save_brand", {"name": "其它类", "request_id": "a4"})
        self.assertFalse(r3["ok"])
        # bad types rejected
        for bad in ({"active": "yes"}, {"name": ""}, {"code": 123}):
            payload = {"name": "测试品牌", "request_id": "a5"}
            payload.update(bad)
            self.assertFalse(self.svc.execute("save_brand", payload)["ok"])
        # wrong expected_revision -> conflict
        r4 = self.svc.execute("save_brand", {"id": b["id"], "note": "x", "expected_revision": 99, "request_id": "a6"})
        self.assertFalse(r4["ok"])
        self.assertEqual(r4["error"]["code"], "REVISION_CONFLICT")

    def test_conflict_across_name_and_alias_normalized(self):
        self.svc.execute("save_brand", {"name": "海天", "aliases": ["味极鲜"], "request_id": "c1"})
        for payload in (
            {"name": "海 天"},
            {"name": "味极鲜"},
            {"name": "其它牌子", "aliases": ["味\u3000极 鲜"]},  # whitespace + NFKC fullwidth space
            {"name": "New", "aliases": [" 味 极 鲜 "]},
        ):
            p = dict(payload, request_id=f"c-{len(payload['name'])}-{hash(str(payload))}")
            r = self.svc.execute("save_brand", p)
            self.assertFalse(r["ok"], p)
            self.assertEqual(r["error"]["code"], "BRAND_CONFLICT")

        r_ascii1 = self.svc.execute("save_brand", {"name": "ABC", "request_id": "ca1"})
        self.assertTrue(r_ascii1["ok"])
        r_ascii2 = self.svc.execute("save_brand", {"name": "a b c", "request_id": "ca2"})
        self.assertFalse(r_ascii2["ok"])

        # Duplicate code rejected
        b1 = r_ascii1["data"]["brand"]
        dup = self.svc.execute("save_brand", {"name": "别的", "code": b1["code"], "request_id": "ca3"})
        self.assertFalse(dup["ok"])

    def test_disable_cannot_assign_and_ensure_does_not_auto_enable(self):
        b = self.svc.execute("save_brand", {"name": "停用牌", "request_id": "d1"})["data"]["brand"]
        self._insert_legacy("D1", "停用牌")
        off = self.svc.execute("save_brand", {"id": b["id"], "active": False, "expected_revision": 1, "request_id": "d2"})
        self.assertTrue(off["ok"])
        self.assertFalse(off["data"]["brand"]["active"])

        asg = self.svc.execute("assign_product_brand", {
            "brand_id": b["id"], "items": [{"sku": "D1", "expected_revision": 1}], "request_id": "d3"
        })
        self.assertFalse(asg["ok"])
        self.assertEqual(asg["error"]["code"], "BRAND_INACTIVE")

        with self.svc.store.write() as conn:
            e = brands.ensure_brand(conn, "停用牌")
            self.assertFalse(e["active"])
            idx = brands.brand_index(conn)
            self.assertFalse(idx[brands.brand_key("停用牌")]["active"])

        lst = self.svc.execute("list_brands", {"active": False})
        self.assertEqual(lst["data"]["total"], 1)
        self.assertEqual(lst["data"]["unassigned_count"], 1)

    def test_merge_moves_aliases_products_locks_source_and_replay(self):
        src = self.svc.execute("save_brand", {"name": "旧牌", "aliases": ["旧牌别名"], "request_id": "m1"})["data"]["brand"]
        tgt = self.svc.execute("save_brand", {"name": "新牌", "request_id": "m2"})["data"]["brand"]
        self._insert_legacy("M1", "旧牌", stock=7)
        self._insert_legacy("M2", "旧牌别名", stock=9)
        with self.svc.store.write() as conn:
            conn.execute("UPDATE products SET brand_id = ? WHERE sku = 'M1'", (src["id"],))
            conn.execute("UPDATE products SET brand_id = ? WHERE sku = 'M2'", (src["id"],))

        args = {
            "source_id": src["id"], "target_id": tgt["id"],
            "source_revision": 1, "target_revision": 1, "request_id": "merge-req-1",
        }
        # dry run does not persist
        dry = self.svc.execute("merge_brands", args, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["data"]["moved_products"], 2)
        lst = self.svc.execute("list_brands", {})["data"]
        src_item = next(x for x in lst["items"] if x["id"] == src["id"])
        self.assertIsNone(src_item["merged_into"])

        merged = self.svc.execute("merge_brands", args)
        self.assertTrue(merged["ok"], merged)
        self.assertEqual(merged["data"]["moved_products"], 2)
        self.assertIn("旧牌", merged["data"]["target"]["aliases"])
        self.assertIn("旧牌别名", merged["data"]["target"]["aliases"])

        # Replay returns identical payload with replayed=True
        replay = self.svc.execute("merge_brands", args)
        self.assertTrue(replay.get("replayed"))
        self.assertEqual(replay["data"], merged["data"])
        # Conflict on same request_id with different args
        conflict = self.svc.execute("merge_brands", dict(args, target_revision=2))
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["error"]["code"], "IDEMPOTENCY_CONFLICT")

        # Source cannot be re-enabled or edited or merged again.
        reenable = self.svc.execute("save_brand", {"id": src["id"], "active": True, "expected_revision": 2, "request_id": "m3"})
        self.assertFalse(reenable["ok"])
        with self.svc.store.read() as conn:
            p1 = conn.execute("SELECT brand_id, brand, catalog_revision, stock FROM products WHERE sku='M1'").fetchone()
            self.assertEqual(p1["brand_id"], tgt["id"])
            self.assertEqual(p1["brand"], "新牌")
            self.assertEqual(p1["catalog_revision"], 2)
            self.assertEqual(p1["stock"], 7)  # stock untouched
            src_after = conn.execute("SELECT active, merged_into FROM brand_brands WHERE id=?", (src["id"],)).fetchone()
            self.assertEqual(src_after["active"], 0)
            self.assertEqual(src_after["merged_into"], tgt["id"])
            # brand_index does not include merged tombstone (alias points to target)
            idx = brands.brand_index(conn)
            self.assertEqual(idx[brands.brand_key("旧牌")]["id"], tgt["id"])

        # Assigning merged brand to a new product fails.
        self._insert_legacy("M3", None)
        asg = self.svc.execute("assign_product_brand", {
            "brand_id": src["id"], "items": [{"sku": "M3", "expected_revision": 1}], "request_id": "m4"
        })
        self.assertFalse(asg["ok"])

    def test_assign_batch_atomicity_limit_and_manual_flag(self):
        b = self.svc.execute("save_brand", {"name": "批量牌", "request_id": "b1"})["data"]["brand"]
        for i in range(3):
            self._insert_legacy(f"B{i}", None)
        # Too many items rejected before touching anything
        many = [{"sku": f"B{i % 3}", "expected_revision": 1} for i in range(501)]
        r_big = self.svc.execute("assign_product_brand", {"brand_id": b["id"], "items": many, "request_id": "b2"})
        self.assertFalse(r_big["ok"])

        # Partial invalid revision rolls back the whole batch.
        r_partial = self.svc.execute("assign_product_brand", {
            "brand_id": b["id"],
            "items": [{"sku": "B0", "expected_revision": 1}, {"sku": "B1", "expected_revision": 99}],
            "request_id": "b3",
        })
        self.assertFalse(r_partial["ok"])
        self.assertEqual(r_partial["error"]["code"], "REVISION_CONFLICT")
        with self.svc.store.read() as conn:
            self.assertIsNone(conn.execute("SELECT brand_id FROM products WHERE sku='B0'").fetchone()["brand_id"])

        # Unknown SKU in batch rolls back whole batch.
        r_unknown = self.svc.execute("assign_product_brand", {
            "brand_id": b["id"],
            "items": [{"sku": "B0", "expected_revision": 1}, {"sku": "NOPE", "expected_revision": 1}],
            "request_id": "b4",
        })
        self.assertFalse(r_unknown["ok"])
        self.assertEqual(r_unknown["error"]["code"], "PRODUCT_NOT_FOUND")

        # Valid assignment + clear (null).
        ok = self.svc.execute("assign_product_brand", {
            "brand_id": b["id"],
            "items": [{"sku": "B0", "expected_revision": 1}, {"sku": "B1", "expected_revision": 1}],
            "request_id": "b5",
        })
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["data"]["updated"], 2)
        with self.svc.store.read() as conn:
            r0 = conn.execute("SELECT brand, brand_id, manual_fields, brand_source FROM products WHERE sku='B0'").fetchone()
            self.assertEqual(r0["brand"], "批量牌")
            self.assertEqual(r0["brand_id"], b["id"])
            self.assertIn("brand", json.loads(r0["manual_fields"]))
            self.assertEqual(r0["brand_source"], "manual")

        clr = self.svc.execute("assign_product_brand", {
            "brand_id": None, "items": [{"sku": "B0", "expected_revision": 2}], "request_id": "b6"
        })
        self.assertTrue(clr["ok"])
        with self.svc.store.read() as conn:
            r0 = conn.execute("SELECT brand, brand_id, catalog_revision FROM products WHERE sku='B0'").fetchone()
            self.assertIsNone(r0["brand_id"])
            self.assertIsNone(r0["brand"])
            self.assertEqual(r0["catalog_revision"], 3)

    def test_save_catalog_product_fields_and_protection(self):
        b = self.svc.execute("save_brand", {"name": "目录牌", "request_id": "s1"})["data"]["brand"]
        self._insert_legacy("C1", "目录牌", stock=11, unit="箱")
        # Save name, min price, price null, brand
        r = self.svc.execute("save_catalog_product", {
            "sku": "C1", "expected_revision": 1, "request_id": "s2",
            "name": "新商品名", "brand_id": b["id"], "min_sale_price_cents": 500,
            "sale_price_cents": None, "low_stock": 4, "spec": "500ml",
        })
        self.assertTrue(r["ok"], r)
        d = r["data"]
        self.assertEqual(d["catalog_revision"], 2)
        self.assertEqual(d["min_sale_price_cents"], 500)
        self.assertIsNone(d["sale_price_cents"])
        self.assertIn("name", d["manual_fields"])
        self.assertIn("brand", d["manual_fields"])

        # Brand rename does NOT overwrite manually changed fields except brand sync:
        # Brand sync updates products.brand on rename (per contract), while name is protected.
        rn = self.svc.execute("save_brand", {"id": b["id"], "name": "目录牌新名", "expected_revision": 1, "request_id": "s3"})
        self.assertTrue(rn["ok"])
        with self.svc.store.read() as conn:
            prow = conn.execute("SELECT name, brand, unit, stock, catalog_revision FROM products WHERE sku='C1'").fetchone()
            self.assertEqual(prow["name"], "新商品名")
            self.assertEqual(prow["brand"], "目录牌新名")
            self.assertEqual(prow["unit"], "箱")
            self.assertEqual(prow["stock"], 11)
            self.assertEqual(prow["catalog_revision"], 3)

        # Forbidden controlled fields / unit / stock / sku changes are rejected by key whitelist.
        for bad_extra in ({"unit": "个"}, {"stock": 99}, {"sale_price_cents": 10.5}, {"sale_price_cents": True}):
            p = {"sku": "C1", "expected_revision": 3, "request_id": "s4"}
            p.update(bad_extra)
            bad = self.svc.execute("save_catalog_product", p)
            self.assertFalse(bad["ok"], bad_extra)

        # Inactive brand cannot be assigned via save_catalog_product
        self.svc.execute("save_brand", {"id": b["id"], "active": False, "expected_revision": 2, "request_id": "s5"})
        bad_b = self.svc.execute("save_catalog_product", {
            "sku": "C1", "expected_revision": 3, "brand_id": b["id"], "request_id": "s6"
        })
        self.assertFalse(bad_b["ok"])

    def test_tool_specs_and_idempotency_dry_run_retry(self):
        specs = brands.tool_specs()
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0].name, "list_brands")
        self.assertFalse(specs[0].is_write)

        a1 = self.svc.execute("save_brand", {"name": "幂等牌", "request_id": "same"}, dry_run=True)
        self.assertTrue(a1["ok"])
        self.assertTrue(a1["dry_run"])
        self.assertEqual(self.svc.execute("list_brands", {})["data"]["total"], 0)

        a2 = self.svc.execute("save_brand", {"name": "幂等牌", "request_id": "same"})
        self.assertTrue(a2["ok"])
        a3 = self.svc.execute("save_brand", {"name": "幂等牌", "request_id": "same"})
        self.assertTrue(a3["replayed"])
        self.assertEqual(a3["data"], a2["data"])


if __name__ == "__main__":
    unittest.main()

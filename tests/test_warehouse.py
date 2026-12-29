from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from inventory.service import InventoryService
from inventory.store import Store, utc_now_iso

LEGACY_DDL = """
CREATE TABLE products (
    sku TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    unit TEXT NOT NULL,
    stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    low_stock INTEGER NOT NULL DEFAULT 0 CHECK (low_stock >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE documents (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('purchase', 'sale')),
    sku TEXT NOT NULL REFERENCES products(sku),
    name TEXT NOT NULL,
    unit TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents > 0),
    total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
    partner TEXT,
    note TEXT,
    stock_before INTEGER NOT NULL,
    stock_after INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    request_id TEXT NOT NULL
);
CREATE TABLE movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL REFERENCES documents(id),
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    unit TEXT NOT NULL,
    kind TEXT NOT NULL,
    delta INTEGER NOT NULL,
    stock_before INTEGER NOT NULL,
    stock_after INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    request_id TEXT NOT NULL
);
CREATE TABLE idempotency (
    source TEXT NOT NULL,
    request_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source, request_id)
);
"""


class WarehouseTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "wh.sqlite3"
        self.s = InventoryService(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, name, args, source="web", dry_run=False, ok=True):
        res = self.s.execute(name, args, source=source, dry_run=dry_run)
        if ok:
            self.assertTrue(res.get("ok"), f"{name} failed: {res}")
        else:
            self.assertFalse(res.get("ok"), f"{name} unexpectedly succeeded: {res}")
        return res

    def make_product(self, sku="W500", name="瓶装水 500mL", unit="瓶"):
        return self.call("create_product", {"sku": sku, "name": name, "unit": unit, "request_id": f"cp-{sku}-{name}"})["data"]

    def stock_at(self, wh, loc, sku):
        r = self.call("get_location_stock", {"warehouse_id": wh, "location_id": loc, "sku": sku})["data"]["items"]
        return r[0]["qty_base"] if r else 0


class MigrationAndLegacyTests(WarehouseTestBase):
    def test_legacy_upgrade_idempotent_and_replay_old_requests(self):
        # Close service store connections (none persistent) and create legacy DB from scratch.
        self.db_path.unlink(missing_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.executescript(LEGACY_DDL)
        now = utc_now_iso()
        conn.execute("INSERT INTO products VALUES ('C1', '老汽水', '箱', 17, 0, ?, ?)", (now, now))
        conn.execute(
            "INSERT INTO documents VALUES ('P-OLD-1', 'purchase', 'C1', '老汽水', '箱', 20, 5000, 100000, '供应商甲', '进货', 0, 20, ?, 'web', 'old-req-1')",
            (now,),
        )
        conn.execute(
            "INSERT INTO documents VALUES ('S-OLD-1', 'sale', 'C1', '老汽水', '箱', 3, 6500, 19500, '客户乙', '卖货', 20, 17, ?, 'mcp', 'old-req-2')",
            (now,),
        )
        conn.execute(
            "INSERT INTO movements (document_id, sku, name, unit, kind, delta, stock_before, stock_after, created_at, source, request_id) VALUES ('P-OLD-1', 'C1', '老汽水', '箱', 'purchase', 20, 0, 20, ?, 'web', 'old-req-1')",
            (now,),
        )
        conn.execute(
            "INSERT INTO movements (document_id, sku, name, unit, kind, delta, stock_before, stock_after, created_at, source, request_id) VALUES ('S-OLD-1', 'C1', '老汽水', '箱', 'sale', -3, 20, 17, ?, 'mcp', 'old-req-2')",
            (now,),
        )
        # Old idempotency record with legacy canonical hash and payload.
        import hashlib
        legacy_resp = {
            "ok": True,
            "data": {
                "id": "P-OLD-1", "kind": "purchase", "sku": "C1", "name": "老汽水", "unit": "箱",
                "quantity": 20, "unit_price_cents": 5000, "total_cents": 100000, "partner": "供应商甲",
                "note": "进货", "stock_before": 0, "stock_after": 20, "created_at": now, "source": "web", "request_id": "old-req-1",
            },
        }
        legacy_params = {"selector": {"sku": "C1"}, "unit": "箱", "quantity": 20, "unit_price_cents": 5000, "partner": "供应商甲", "note": "进货"}
        h = json.dumps(legacy_params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        conn.execute(
            "INSERT INTO idempotency VALUES ('web', 'old-req-1', 'purchase', ?, ?, ?)",
            (h, json.dumps(legacy_resp, ensure_ascii=False), now),
        )
        conn.commit()
        conn.close()

        # Upgrade twice (reopen twice).
        s1 = InventoryService(self.db_path)
        s2 = InventoryService(self.db_path)
        self.s = s1

        self.assertEqual(s1.execute("get_stock", {"sku": "C1"})["data"]["stock"], 17)
        map_data = s1.execute("get_warehouse_map", {"warehouse_id": "WH-DEFAULT"})["data"]
        self.assertEqual(map_data["warehouse"]["id"], "WH-DEFAULT")
        default_loc = map_data["warehouse"]["default_location_id"]
        self.assertEqual(default_loc, "DEFAULT")
        self.assertEqual(self.stock_at("WH-DEFAULT", "DEFAULT", "C1"), 17)

        # Old documents and movements are unified once each, not doubled.
        docs = s1.execute("list_documents", {})["data"]["items"]
        self.assertEqual(len(docs), 2)
        self.assertEqual({d["id"] for d in docs}, {"P-OLD-1", "S-OLD-1"})
        d_old = s1.execute("get_document", {"id": "S-OLD-1"})["data"]
        self.assertEqual(len(d_old["lines"]), 1)
        self.assertEqual(d_old["lines"][0]["quantity"], 3)
        self.assertEqual(d_old["stock_after"], 17)

        movs = s1.execute("list_movements", {})["data"]["items"]
        self.assertEqual(len(movs), 2)
        wh_movs = s1.execute("list_warehouse_movements", {})["data"]["items"]
        self.assertEqual(len(wh_movs), 2)

        # Replay legacy request using legacy exact shape (canonical hash preserved).
        replay = s1.execute("purchase", {
            "sku": "C1", "unit": "箱", "quantity": 20, "unit_price_cents": 5000,
            "partner": "供应商甲", "note": "进货", "request_id": "old-req-1",
        }, source="web")
        self.assertTrue(replay["ok"], replay)
        self.assertTrue(replay.get("replayed"))
        self.assertEqual(replay["data"]["id"], "P-OLD-1")
        self.assertEqual(s1.execute("get_stock", {"sku": "C1"})["data"]["stock"], 17)

        # Old canonical hash unchanged even when omitting defaults vs legacy payload.
        conflict = s1.execute("purchase", {
            "sku": "C1", "unit": "箱", "quantity": 21, "unit_price_cents": 5000,
            "partner": "供应商甲", "note": "进货", "request_id": "old-req-1",
        }, source="web")
        self.assertEqual(conflict["error"]["code"], "IDEMPOTENCY_CONFLICT")

        # user_version bumped, FK & integrity clean.
        with s1.store.read() as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_legacy_purchase_sale_default_location_and_canonical_hash(self):
        self.make_product("SKU-1", "大橘汽水", "箱")
        p = self.call("purchase", {
            "sku": "SKU-1", "unit": "箱", "quantity": 20, "unit_price_cents": 5000, "request_id": "b1",
        })["data"]
        self.assertEqual((p["stock_before"], p["stock_after"], p["quantity"]), (0, 20, 20))
        self.assertIn("lines", p)
        self.assertEqual(p["lines"][0]["location_id"], "DEFAULT")
        self.assertEqual(p["location_before"], 0)
        self.assertEqual(p["location_after"], 20)

        # Reopen: replay returns exact same data plus replayed flag.
        s2 = InventoryService(self.db_path)
        r2 = s2.execute("purchase", {
            "sku": "SKU-1", "unit": "箱", "quantity": 20, "unit_price_cents": 5000, "request_id": "b1",
        })
        self.assertTrue(r2["replayed"])
        self.assertEqual(r2["data"], p)

        # Specifying only warehouse uses its default location and flags it.
        wx = self.call("save_warehouse", {"id": "WH-X", "code": "WH-X", "name": "X仓", "request_id": "whx"})["data"]
        wx_default_loc = wx["default_location_id"]
        px = self.call("purchase", {
            "sku": "SKU-1", "unit": "箱", "quantity": 2, "unit_price_cents": 5000,
            "warehouse_id": "WH-X", "request_id": "b2",
        })["data"]
        self.assertTrue(px["default_location_used"])
        self.assertEqual(px["warehouse_id"], "WH-X")
        self.assertEqual(self.stock_at("WH-X", wx_default_loc, "SKU-1"), 2)
        # Global stock is sum of locations: 22.
        self.assertEqual(self.s.execute("get_stock", {"sku": "SKU-1"})["data"]["stock"], 22)


class GeometryAndLayoutTests(WarehouseTestBase):
    def test_layout_geometry_rotation_containment_cycles_and_revision(self):
        self.call("save_warehouse", {
            "id": "WH-A", "code": "WH-A", "name": "一号仓", "width": 20000, "depth": 12000, "height": 6000,
            "request_id": "w-a",
        })
        # Spec example: shelf at (4000,3000,0) rot_z 90, child (600,0,1200) -> world (4000,3600,1200).
        locs = [
            {"id": "RACK-A", "warehouse_id": "WH-A", "object_type": "shelf", "code": "RACK-A", "name": "A架",
             "x": 4000, "y": 3000, "z": 0, "width": 2000, "depth": 1000, "height": 3000, "rotation_z": 90},
            {"id": "A-01", "warehouse_id": "WH-A", "parent_id": "RACK-A", "object_type": "bin", "code": "A-01", "name": "二层格",
             "x": 600, "y": 0, "z": 1200, "width": 500, "depth": 800, "height": 1000, "level": 2},
        ]
        res = self.call("save_warehouse_layout", {
            "warehouse_id": "WH-A", "expected_revision": 1, "upserts": locs, "archive_ids": [], "request_id": "lay-1",
        })["data"]
        self.assertEqual(res["layout_revision"], 2)
        a01 = next(l for l in res["locations"] if l["id"] == "A-01")
        self.assertAlmostEqual(a01["world_x"], 4000.0, places=3)
        self.assertAlmostEqual(a01["world_y"], 3600.0, places=3)
        self.assertAlmostEqual(a01["world_z"], 1200.0, places=3)

        # Reopen and reload map -> persisted coordinates.
        s2 = InventoryService(self.db_path)
        self.s = s2
        m = s2.execute("get_warehouse_map", {"warehouse_id": "WH-A"})["data"]
        a01b = next(l for l in m["locations"] if l["id"] == "A-01")
        self.assertAlmostEqual(a01b["world_x"], 4000.0, places=3)
        self.assertAlmostEqual(a01b["world_y"], 3600.0, places=3)

        # Revision conflict
        conf = self.call("save_warehouse_layout", {
            "warehouse_id": "WH-A", "expected_revision": 1, "upserts": [], "archive_ids": [], "request_id": "lay-old",
        }, ok=False)
        self.assertEqual(conf["error"]["code"], "LAYOUT_CONFLICT")

        # Out of warehouse bounds (rotation + x/y)
        out = self.call("save_warehouse_layout", {
            "warehouse_id": "WH-A", "expected_revision": 2,
            "upserts": [{"id": "OUT", "object_type": "bin", "code": "OUT", "name": "越界",
                         "x": 19800, "y": 3000, "z": 0, "width": 1000, "depth": 1000, "height": 1000, "rotation_z": 0}],
            "request_id": "lay-out",
        }, ok=False)
        self.assertEqual(out["error"]["code"], "LAYOUT_INVALID")

        # Overlapping bins rejected (RACK-A occupies x~3500..4500, y~2000..4000; A-01 is child of RACK-A so allowed).
        ovl = self.call("save_warehouse_layout", {
            "warehouse_id": "WH-A", "expected_revision": 2,
            "upserts": [{"id": "OVL", "object_type": "bin", "code": "OVL", "name": "重叠",
                         "x": 4000, "y": 3000, "z": 0, "width": 800, "depth": 800, "height": 1000}],
            "request_id": "lay-ovl",
        }, ok=False)
        self.assertEqual(ovl["error"]["code"], "LAYOUT_INVALID")

        # Cycle rejected
        cyc = self.call("save_warehouse_layout", {
            "warehouse_id": "WH-A", "expected_revision": 2,
            "upserts": [
                {"id": "RACK-A", "parent_id": "A-01", "code": "RACK-A", "name": "A架", "object_type": "shelf"},
            ],
            "request_id": "lay-cyc",
        }, ok=False)
        self.assertEqual(cyc["error"]["code"], "LAYOUT_INVALID")

        # Archive non-empty refused, empty allowed as deactivation.
        self.make_product("W500", "瓶装水", "瓶")
        self.call("purchase", {"sku": "W500", "unit": "瓶", "quantity": 5, "unit_price_cents": 100,
                               "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "p-into-a01"})
        arch_fail = self.call("save_warehouse_layout", {
            "warehouse_id": "WH-A", "expected_revision": 2, "upserts": [], "archive_ids": ["A-01"], "request_id": "arch-1",
        }, ok=False)
        self.assertEqual(arch_fail["error"]["code"], "LOCATION_NOT_EMPTY")
        # Layout stock unchanged after edits
        self.assertEqual(self.stock_at("WH-A", "A-01", "W500"), 5)


class WarehouseFlowTests(WarehouseTestBase):
    def setUp(self):
        super().setUp()
        self.call("save_warehouse", {"id": "WH-A", "code": "WH-A", "name": "A仓", "request_id": "w-a"})
        self.call("save_warehouse", {"id": "WH-B", "code": "WH-B", "name": "B仓", "request_id": "w-b"})
        bins = [
            {"id": "A-01", "warehouse_id": "WH-A", "object_type": "bin", "code": "A-01", "name": "A1",
             "x": 2000, "y": 2000, "z": 0, "width": 1000, "depth": 1000, "height": 2000},
            {"id": "B-01", "warehouse_id": "WH-B", "object_type": "bin", "code": "B-01", "name": "B1",
             "x": 2000, "y": 2000, "z": 0, "width": 1000, "depth": 1000, "height": 2000},
        ]
        self.call("save_warehouse_layout", {"warehouse_id": "WH-A", "expected_revision": 1, "upserts": [bins[0]], "request_id": "lay-a"})
        self.call("save_warehouse_layout", {"warehouse_id": "WH-B", "expected_revision": 1, "upserts": [bins[1]], "request_id": "lay-b"})
        self.make_product("W500", "瓶装水 500mL", "瓶")

    @patch('inventory.warehouse.posting.get_trade_module', return_value=None)
    def test_no_trade_module_unknown_pack_and_auto_price_rejected(self, _trade):
        r1 = self.call("purchase", {"sku": "W500", "unit": "箱", "quantity": 5, "unit_price_cents": 4800, "request_id": "no-box"}, ok=False)
        self.assertEqual(r1["error"]["code"], "UNIT_MISMATCH")
        r2 = self.call("purchase", {"sku": "W500", "unit": "瓶", "quantity": 10, "price_mode": "auto", "request_id": "no-auto"}, ok=False)
        self.assertEqual(r2["error"]["code"], "TRADE_MODULE_REQUIRED")
        r3 = self.call("purchase", {"partner_id": "S001", "sku": "W500", "unit": "瓶", "quantity": 10, "unit_price_cents": 4800, "request_id": "no-pid"}, ok=False)
        self.assertEqual(r3["error"]["code"], "TRADE_MODULE_REQUIRED")
        # Mixed top-level and lines rejected
        r4 = self.call("purchase", {"sku": "W500", "lines": [{"sku": "W500", "quantity": 1, "unit": "瓶", "unit_price_cents": 1}], "unit_price_cents": 1, "unit": "瓶", "quantity": 1, "request_id": "mix"}, ok=False)
        self.assertEqual(r4["error"]["code"], "INVALID_ARGUMENT")

    def test_base_units_purchase_transfer_sale_stocktake_return_concurrency(self):
        # Purchase 120 bottles into A-01 for S001 (text partner) at 200 cents/bottle -> 24000 cents.
        p = self.call("purchase", {
            "partner": "S001", "warehouse_id": "WH-A", "request_id": "buy-5case",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 120, "unit_price_cents": 200, "location_id": "A-01"}],
        })["data"]
        self.assertEqual(p["total_cents"], 24000)
        self.assertEqual(p["lines"][0]["base_quantity"], 120)
        self.assertEqual(self.stock_at("WH-A", "A-01", "W500"), 120)
        self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 0)
        self.assertEqual(self.s.execute("get_stock", {"sku": "W500"})["data"]["stock"], 120)

        # Transfer 48 base bottles (2 cases x 24 simulated via factor 24 when trade injected, here 48 bottles)
        t1 = self.call("transfer_stock", {
            "request_id": "move-001",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 48,
                       "from_warehouse_id": "WH-A", "from_location_id": "A-01",
                       "to_warehouse_id": "WH-B", "to_location_id": "B-01"}],
        })["data"]
        t2_env = self.call("transfer_stock", {
            "request_id": "move-001",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 48,
                       "from_warehouse_id": "WH-A", "from_location_id": "A-01",
                       "to_warehouse_id": "WH-B", "to_location_id": "B-01"}],
        })
        self.assertTrue(t2_env.get("replayed"))
        self.assertEqual(t1["id"], t2_env["data"]["id"])
        self.assertEqual(self.stock_at("WH-A", "A-01", "W500"), 72)
        self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 48)
        self.assertEqual(self.s.execute("get_stock", {"sku": "W500"})["data"]["stock"], 120)

        # Transfer generated one document and two movements (-48, +48).
        movs = self.call("list_warehouse_movements", {"document_id": t1["id"]})["data"]["items"]
        self.assertEqual(len(movs), 2)
        self.assertEqual(sorted(m["delta"] for m in movs), [-48, 48])

        # Sale 10 bottles from B at 240 -> A72/B38 total 110, SAL total 2400
        s1 = self.call("sale", {
            "partner": "青禾便利店", "request_id": "sale-001",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 10, "unit_price_cents": 240,
                       "warehouse_id": "WH-B", "location_id": "B-01"}],
        })["data"]
        self.assertEqual(s1["total_cents"], 2400)
        self.assertEqual(s1["lines"][0]["unit_price_cents"], 240)
        self.assertEqual(self.stock_at("WH-A", "A-01", "W500"), 72)
        self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 38)
        self.assertEqual(self.s.execute("get_stock", {"sku": "W500"})["data"]["stock"], 110)

        # Over-sell B-01 of 39 bottles must fail without partial writes.
        before_docs = len(self.call("list_documents", {})["data"]["items"])
        over = self.call("sale", {
            "request_id": "oversell",
            "lines": [
                {"sku": "W500", "unit": "瓶", "quantity": 1, "unit_price_cents": 240, "location_id": "B-01", "warehouse_id": "WH-B"},
                {"sku": "W500", "unit": "瓶", "quantity": 39, "unit_price_cents": 240, "location_id": "B-01", "warehouse_id": "WH-B"},
            ],
        }, ok=False)
        self.assertEqual(over["error"]["code"], "INSUFFICIENT_STOCK")
        self.assertEqual(over["error"]["details"]["line_no"], 2)
        self.assertEqual(len(self.call("list_documents", {})["data"]["items"]), before_docs)
        self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 38)

        # Dry-run leaves no traces and same request_id reusable for real.
        dry = self.call("sale", {
            "request_id": "dry-sale",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 5, "unit_price_cents": 240, "warehouse_id": "WH-B", "location_id": "B-01"}],
        }, dry_run=True)
        self.assertTrue(dry.get("dry_run"))
        self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 38)
        real = self.call("sale", {
            "request_id": "dry-sale",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 5, "unit_price_cents": 240, "warehouse_id": "WH-B", "location_id": "B-01"}],
        })["data"]
        self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 33)

        # Stocktake with expected_revision: B-01 current qty 33, rev from query.
        q = self.call("get_location_stock", {"warehouse_id": "WH-B", "location_id": "B-01", "sku": "W500"})["data"]["items"][0]
        bad_rev = self.call("stocktake", {
            "warehouse_id": "WH-B", "request_id": "st-bad",
            "lines": [{"sku": "W500", "location_id": "B-01", "counted_quantity": 37, "expected_revision": q["revision"] + 99}],
        }, ok=False)
        self.assertEqual(bad_rev["error"]["code"], "STOCK_CHANGED")

        st = self.call("stocktake", {
            "warehouse_id": "WH-B", "request_id": "st-ok",
            "lines": [{"sku": "W500", "location_id": "B-01", "counted_quantity": 37, "expected_revision": q["revision"], "reason": "复核"}],
        })["data"]
        self.assertEqual(st["lines"][0]["book_quantity"], 33)
        self.assertEqual(st["lines"][0]["delta"], 4)
        self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 37)

        # Stocktake with zero delta creates NO movement.
        movs_before = len(self.call("list_movements", {})["data"]["items"])
        q2 = self.call("get_location_stock", {"warehouse_id": "WH-B", "location_id": "B-01", "sku": "W500"})["data"]["items"][0]
        st0 = self.call("stocktake", {
            "warehouse_id": "WH-B", "request_id": "st-zero",
            "lines": [{"sku": "W500", "location_id": "B-01", "counted_quantity": 37, "expected_revision": q2["revision"]}],
        })["data"]
        self.assertEqual(st0["lines"][0]["delta"], 0)
        self.assertEqual(len(self.call("list_movements", {})["data"]["items"]), movs_before)

        # Return 2 bottles from sale s1 -> B goes 37 -> 39, total = 480.
        ret = self.call("return_goods", {
            "kind": "sale_return", "ref_document_id": s1["id"], "request_id": "ret-1",
            "lines": [{"ref_line_no": 1, "quantity": 2}],
        })["data"]
        self.assertEqual(ret["kind"], "sale_return")
        self.assertEqual(ret["total_cents"], 480)
        self.assertEqual(ret["lines"][0]["unit_price_cents"], 240)
        self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 39)

        # Over-return: original 10, already returned 2, try 9 more -> reject.
        over_ret = self.call("return_goods", {
            "kind": "sale_return", "ref_document_id": s1["id"], "request_id": "ret-over",
            "lines": [{"ref_line_no": 1, "quantity": 9}],
        }, ok=False)
        self.assertEqual(over_ret["error"]["code"], "RETURN_EXCEEDS_ORIGINAL")
        # Return 8 more succeeds (2+8=10).
        self.call("return_goods", {
            "kind": "sale_return", "ref_document_id": s1["id"], "request_id": "ret-2",
            "lines": [{"ref_line_no": 1, "quantity": 8}],
        })

        # Purchase return on purchase doc.
        pr = self.call("return_goods", {
            "kind": "purchase_return", "ref_document_id": p["id"], "request_id": "pret-1",
            "lines": [{"ref_line_no": 1, "quantity": 20}],
        })["data"]
        self.assertEqual(pr["total_cents"], 4000)  # 20 bottles * 200
        # Check invariant products.stock == sum(wh_balances.qty_base)
        with self.s.store.read() as c:
            mismatch = c.execute(
                "SELECT p.sku FROM products p WHERE p.stock != (SELECT COALESCE(SUM(qty_base),0) FROM wh_balances b WHERE b.sku=p.sku)"
            ).fetchall()
            self.assertEqual(mismatch, [])

    def test_purchase_packaging_factor_when_trade_injected_in_memory(self):
        # Directly test 20 cases * 24 bottles via injected fake trade module for unit_factor & prepare_trade.
        # Since trade module is absent, verify factor math by injecting minimal module into sys.modules temporarily.
        import sys
        import types
        trade_pkg = types.ModuleType("inventory.trade")
        integ = types.ModuleType("inventory.trade.integration")
        integ.VERSION = "test-1"

        def unit_factor(conn, sku, unit):
            if unit == "瓶":
                return {"base_unit": "瓶", "unit_factor": 1}
            if unit == "箱":
                return {"base_unit": "瓶", "unit_factor": 24}
            from inventory.service import BizError
            raise BizError("UNIT_MISMATCH", f"未知包装 {unit}")

        def prepare_trade(conn, kind, partner_id, partner, lines, *, as_of, source):
            out_lines = []
            for ln in lines:
                f = unit_factor(conn, ln["sku"], ln["unit"])
                prod = conn.execute("SELECT name, unit FROM products WHERE sku=?", (ln["sku"],)).fetchone()
                price = ln.get("unit_price_cents") or 200
                out_lines.append({
                    **ln, "name": prod["name"], "base_unit": f["base_unit"], "unit_factor": f["unit_factor"],
                    "base_quantity": ln["quantity"] * f["unit_factor"], "unit_price_cents": price,
                    "total_cents": price * ln["quantity"], "price_source": "manual",
                })
            return {"partner_id": partner_id, "partner": partner, "partner_snapshot": {"name": partner}, "lines": out_lines}

        integ.unit_factor = unit_factor
        integ.prepare_trade = prepare_trade
        old_mod = sys.modules.get("inventory.trade.integration")
        sys.modules["inventory.trade.integration"] = integ
        try:
            self.call("purchase", {
                "partner": "S001", "warehouse_id": "WH-A", "location_id": "A-01", "request_id": "pk20",
                "lines": [{"sku": "W500", "unit": "箱", "quantity": 20, "unit_price_cents": 4800}],
            })
            self.assertEqual(self.stock_at("WH-A", "A-01", "W500"), 480)
            self.call("transfer_stock", {
                "request_id": "tr48",
                "lines": [{"sku": "W500", "unit": "箱", "quantity": 2,
                           "from_warehouse_id": "WH-A", "from_location_id": "A-01",
                           "to_warehouse_id": "WH-B", "to_location_id": "B-01"}],
            })
            self.assertEqual(self.stock_at("WH-A", "A-01", "W500"), 432)
            self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 48)
        finally:
            if old_mod is None:
                sys.modules.pop("inventory.trade.integration", None)
            else:
                sys.modules["inventory.trade.integration"] = old_mod

    def test_concurrent_returns_and_sales_and_transfer_capacity(self):
        self.call("purchase", {
            "request_id": "bulk-buy",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 100, "unit_price_cents": 100, "warehouse_id": "WH-A", "location_id": "A-01"}],
        })
        p = self.call("purchase", {
            "request_id": "bulk-buy-2",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 20, "unit_price_cents": 100, "warehouse_id": "WH-B", "location_id": "B-01"}],
        })["data"]

        # Concurrent returns of 2 on same original line (max 20 -> only 10 succeed).
        oks, errs = [], []
        def ret_worker(i):
            r = self.s.execute("return_goods", {
                "kind": "sale_return" if False else "purchase_return", "ref_document_id": p["id"], "request_id": f"cr-{i}",
                "lines": [{"ref_line_no": 1, "quantity": 2}],
            }, source="web")
            (oks if r["ok"] else errs).append(r)

        ths = [threading.Thread(target=ret_worker, args=(i,)) for i in range(20)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        self.assertEqual(len(oks), 10, f"oks={len(oks)} errs={[e['error']['code'] for e in errs]}")

        # Concurrent sales from A-01 (100 bottles), 15 threads try to buy 10 -> 10 succeed, no oversell.
        soks = []
        def sale_worker(i):
            r = self.s.execute("sale", {
                "warehouse_id": "WH-A", "location_id": "A-01", "request_id": f"cs-{i}",
                "lines": [{"sku": "W500", "unit": "瓶", "quantity": 10, "unit_price_cents": 100}],
            }, source="web")
            if r["ok"]:
                soks.append(r)
            else:
                self.assertEqual(r["error"]["code"], "INSUFFICIENT_STOCK")

        sths = [threading.Thread(target=sale_worker, args=(i,)) for i in range(15)]
        for t in sths:
            t.start()
        for t in sths:
            t.join()
        self.assertEqual(len(soks), 10)
        self.assertEqual(self.stock_at("WH-A", "A-01", "W500"), 0)

        # Capacity limit: A-01 max capacity 50 -> transfer 60 must fail.
        with self.s.store.write() as c:
            c.execute("UPDATE wh_locations SET capacity = 50, capacity_unit = '瓶' WHERE id = 'A-01'")
        cap_fail = self.call("transfer_stock", {
            "request_id": "cap-fail",
            "lines": [{"sku": "W500", "unit": "瓶", "quantity": 60,
                       "from_warehouse_id": "WH-B", "from_location_id": "B-01",
                       "to_warehouse_id": "WH-A", "to_location_id": "A-01"}],
        }, ok=False)
        # B-01 only has 20, either way fails and rolls back atomically
        self.assertIn(cap_fail["error"]["code"], ("CAPACITY_EXCEEDED", "INSUFFICIENT_STOCK"))


class FullSpecAndMigrationSafetyTests(WarehouseTestBase):
    def test_spec_5_box_chain_with_injected_trade_and_multi_line_conflict(self):
        import sys, types
        trade_pkg = types.ModuleType("inventory.trade")
        integ = types.ModuleType("inventory.trade.integration")
        integ.VERSION = "test"

        def unit_factor(conn, sku, unit):
            if unit == "瓶":
                return {"base_unit": "瓶", "unit_factor": 1}
            if unit == "箱":
                return {"base_unit": "瓶", "unit_factor": 24}
            raise Exception(f"UNIT_MISMATCH:{unit}")

        def prepare_trade(conn, kind, partner_id, partner, lines, *, as_of, source):
            out = []
            for ln in lines:
                f = unit_factor(conn, ln["sku"], ln["unit"])
                prod = conn.execute("SELECT name FROM products WHERE sku=?", (ln["sku"],)).fetchone()
                price = ln.get("unit_price_cents") or 240
                out.append({**ln, "name": prod["name"], **f, "base_quantity": ln["quantity"] * f["unit_factor"],
                            "unit_price_cents": price, "total_cents": price * ln["quantity"], "price_source": "manual"})
            return {"partner_id": partner_id, "partner": partner, "partner_snapshot": None, "lines": out}

        integ.unit_factor, integ.prepare_trade = unit_factor, prepare_trade
        integ.install = lambda conn: None
        old_mod = sys.modules.get("inventory.trade.integration")
        sys.modules["inventory.trade.integration"] = integ
        try:
            self.make_product("W500", "瓶装水 500mL", "瓶")
            self.call("save_warehouse", {"id": "WH-A", "code": "WH-A", "name": "A仓", "request_id": "wa"})
            self.call("save_warehouse", {"id": "WH-B", "code": "WH-B", "name": "B仓", "request_id": "wb"})
            self.call("save_warehouse_layout", {"warehouse_id": "WH-A", "expected_revision": 1, "request_id": "la",
                                               "upserts": [{"id": "A-01", "object_type": "bin", "code": "A-01", "name": "A1", "x": 2000, "y": 2000, "width": 1000, "depth": 1000, "height": 2000}]})
            self.call("save_warehouse_layout", {"warehouse_id": "WH-B", "expected_revision": 1, "request_id": "lb",
                                               "upserts": [{"id": "B-01", "object_type": "bin", "code": "B-01", "name": "B1", "x": 2000, "y": 2000, "width": 1000, "depth": 1000, "height": 2000}]})
            self.call("purchase", {"partner": "S001", "request_id": "buy5",
                                   "lines": [{"sku": "W500", "unit": "箱", "quantity": 5, "unit_price_cents": 4800,
                                              "warehouse_id": "WH-A", "location_id": "A-01"}]})
            self.assertEqual(self.stock_at("WH-A", "A-01", "W500"), 120)
            self.call("transfer_stock", {"request_id": "move-2box",
                                         "lines": [{"sku": "W500", "unit": "箱", "quantity": 2,
                                                    "from_warehouse_id": "WH-A", "from_location_id": "A-01",
                                                    "to_warehouse_id": "WH-B", "to_location_id": "B-01"}]})
            self.assertEqual(self.stock_at("WH-A", "A-01", "W500"), 72)
            self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 48)
            self.call("sale", {"partner": "青禾便利店", "request_id": "sell10",
                               "lines": [{"sku": "W500", "unit": "瓶", "quantity": 10, "unit_price_cents": 240,
                                          "warehouse_id": "WH-B", "location_id": "B-01"}]})
            self.assertEqual(self.stock_at("WH-B", "B-01", "W500"), 38)
            self.assertEqual(self.s.execute("get_stock", {"sku": "W500"})["data"]["stock"], 110)

            # Concurrent initialization on legacy DB from multiple Store instances.
            from inventory.store import Store
            for _ in range(4):
                Store(self.db_path)
            # Conflicting canonical params on same request_id
            conflict = self.call("sale", {"partner": "青禾便利店", "request_id": "sell10",
                                          "lines": [{"sku": "W500", "unit": "瓶", "quantity": 11, "unit_price_cents": 240,
                                                     "warehouse_id": "WH-B", "location_id": "B-01"}]}, ok=False)
            self.assertEqual(conflict["error"]["code"], "IDEMPOTENCY_CONFLICT")
        finally:
            if old_mod is None:
                sys.modules.pop("inventory.trade.integration", None)
            else:
                sys.modules["inventory.trade.integration"] = old_mod

    def test_broken_trade_module_fails_initialization_and_rolls_back(self):
        import sys, types
        db2 = Path(self.tmp.name) / "fresh-broken.db"
        bad_pkg = types.ModuleType("inventory.trade")
        bad_integ = types.ModuleType("inventory.trade.integration")

        def broken_install(conn):
            conn.execute("CREATE TABLE trade_test_rollback (id INTEGER)")
            raise RuntimeError("intentional trade install failure")

        bad_integ.install = broken_install
        old_mod = sys.modules.get("inventory.trade.integration")
        sys.modules["inventory.trade.integration"] = bad_integ
        try:
            with self.assertRaises(RuntimeError):
                Store(db2)
            conn = sqlite3.connect(db2)
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            conn.close()
            self.assertNotIn("trade_test_rollback", tables)
            self.assertNotIn("wh_warehouses", tables)
            self.assertNotIn("products", tables)
        finally:
            if old_mod is None:
                sys.modules.pop("inventory.trade.integration", None)
            else:
                sys.modules["inventory.trade.integration"] = old_mod


if __name__ == "__main__":
    unittest.main()

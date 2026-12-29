from __future__ import annotations

import json
import multiprocessing
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

from inventory.service import InventoryService


def _worker_orders(db_path: str, start_idx: int, count: int, out_q) -> None:
    s = InventoryService(db_path)
    results = []
    for i in range(count):
        n = start_idx + i
        r = s.execute(
            "sale",
            {
                "sku": "SKU-1",
                "unit": "箱",
                "quantity": 1,
                "unit_price_cents": 100,
                "request_id": f"proc-{n}",
            },
            source="mcp",
        )
        results.append(r["ok"])
    out_q.put(results)


class InventoryServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "nested" / "inv.sqlite3"
        self.s = InventoryService(self.db_path)
        self.s.execute("create_product", {"sku": "SKU-1", "name": "大橘汽水", "unit": "箱", "request_id": "init-1"})

    def tearDown(self):
        self.tmp.cleanup()

    def _stock(self, sku="SKU-1"):
        return self.s.execute("get_stock", {"sku": sku})["data"]["stock"]

    def test_create_and_purchase_sale_flow_and_restart(self):
        p = self.s.execute("create_product", {"sku": "SKU-2", "name": "大橘橙汁", "unit": "箱", "low_stock": 5, "request_id": "c2"})
        self.assertTrue(p["ok"])
        self.assertEqual(p["data"]["stock"], 0)
        self.assertEqual(p["data"]["low_stock"], 5)
        dt = datetime.fromisoformat(p["data"]["created_at"])
        self.assertIsNotNone(dt.tzinfo)

        buy = self.s.execute("purchase", {
            "sku": "SKU-1", "unit": "箱", "quantity": 20, "unit_price_cents": 5000,
            "partner": "供货商A", "note": "首次进货", "request_id": "buy-1",
        }, source="mcp")
        self.assertTrue(buy["ok"])
        d1 = buy["data"]
        self.assertEqual((d1["kind"], d1["total_cents"], d1["stock_before"], d1["stock_after"]), ("purchase", 100000, 0, 20))
        self.assertEqual(d1["source"], "mcp")

        sell = self.s.execute("sale", {
            "name": "大橘汽水", "unit": "箱", "quantity": 3, "unit_price_cents": 6500, "request_id": "sell-1",
        }, source="chat")
        self.assertTrue(sell["ok"])
        d2 = sell["data"]
        self.assertEqual((d2["kind"], d2["total_cents"], d2["stock_before"], d2["stock_after"]), ("sale", 19500, 20, 17))
        self.assertEqual(d2["source"], "chat")

        # Restart: new instance pointing to the same file.
        s2 = InventoryService(str(self.db_path))
        stock = s2.execute("get_stock", {"sku": "SKU-1"})
        self.assertEqual(stock["data"]["stock"], 17)

        docs = s2.execute("list_documents", {})["data"]["items"]
        self.assertEqual(len(docs), 2)
        self.assertEqual(docs[0]["id"], d2["id"])  # most recent first
        self.assertEqual(docs[1]["id"], d1["id"])
        self.assertEqual(s2.execute("list_documents", {"kind": "sale", "limit": 1})["data"]["items"][0]["id"], d2["id"])
        self.assertEqual(s2.execute("get_document", {"id": d1["id"]})["data"]["request_id"], "buy-1")

        movs = s2.execute("list_movements", {"sku": "SKU-1"})["data"]["items"]
        self.assertEqual([m["delta"] for m in movs], [-3, 20])
        self.assertEqual(movs[0]["request_id"], "sell-1")

        # Ambiguity on duplicate name; candidate skus returned.
        self.assertTrue(s2.execute("create_product", {"sku": "SKU-3", "name": "大橘汽水", "unit": "箱", "request_id": "c3"})["ok"])
        self.assertEqual(s2.execute("get_stock", {"name": "大橘汽水"})["error"]["code"], "AMBIGUOUS_PRODUCT")
        amb = s2.execute("get_stock", {"name": "大橘汽水"})
        self.assertFalse(amb["ok"])
        self.assertEqual(amb["error"]["code"], "AMBIGUOUS_PRODUCT")
        self.assertIn("SKU-1", amb["error"]["details"]["skus"])
        self.assertIn("SKU-3", amb["error"]["details"]["skus"])
        self.assertEqual(len(s2.execute("list_documents", {})["data"]["items"]), 2)  # create_product creates no doc

        # list_products query
        items = s2.execute("list_products", {"query": "SKU-1"})["data"]["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(len(s2.execute("list_products", {})["data"]["items"]), 3)

    def test_idempotency_replay_conflict_and_cross_process(self):
        args = {"sku": "SKU-1", "unit": "箱", "quantity": 5, "unit_price_cents": 5000, "request_id": "retry-1"}
        r1 = self.s.execute("purchase", args, source="mcp")
        self.assertTrue(r1["ok"])
        self.assertNotIn("replayed", r1)

        # New instance (different connection, simulated restart) same source + same args
        r2 = InventoryService(self.db_path).execute("purchase", args, source="mcp")
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["replayed"])
        self.assertEqual(r2["data"], r1["data"])
        self.assertEqual(self._stock(), 5)
        self.assertEqual(len(self.s.execute("list_documents", {})["data"]["items"]), 1)

        # Same source, same request_id, different params -> conflict
        c1 = self.s.execute("purchase", {**args, "quantity": 6}, source="mcp")
        self.assertEqual(c1["error"]["code"], "IDEMPOTENCY_CONFLICT")

        # Same source, same request_id, different tool -> conflict
        c2 = self.s.execute("sale", {"sku": "SKU-1", "unit": "箱", "quantity": 1, "unit_price_cents": 5000, "request_id": "retry-1"}, source="mcp")
        self.assertEqual(c2["error"]["code"], "IDEMPOTENCY_CONFLICT")

        # Different source + same request_id -> independent
        r3 = self.s.execute("purchase", args, source="web")
        self.assertTrue(r3["ok"])
        self.assertEqual(self._stock(), 10)

        # create_product idempotency replay
        cp = {"sku": "SKU-9", "name": "测试", "unit": "个", "request_id": "cp-req"}
        self.assertTrue(self.s.execute("create_product", cp)["ok"])
        self.assertTrue(self.s.execute("create_product", cp)["replayed"])
        self.assertEqual(self.s.execute("create_product", {**cp, "low_stock": 2})["error"]["code"], "IDEMPOTENCY_CONFLICT")

    def test_negative_stock_unit_mismatch_and_invalid_args(self):
        neg = self.s.execute("sale", {"sku": "SKU-1", "unit": "箱", "quantity": 1, "unit_price_cents": 100, "request_id": "n1"})
        self.assertFalse(neg["ok"])
        self.assertEqual(neg["error"]["code"], "INSUFFICIENT_STOCK")

        mismatch = self.s.execute("purchase", {"sku": "SKU-1", "unit": "个", "quantity": 1, "unit_price_cents": 100, "request_id": "u1"})
        self.assertEqual(mismatch["error"]["code"], "UNIT_MISMATCH")

        missing = self.s.execute("get_stock", {"sku": "NOPE"})
        self.assertEqual(missing["error"]["code"], "PRODUCT_NOT_FOUND")

        bad_cases = [
            ("create_product", {"sku": " X", "name": "a", "unit": "箱", "request_id": "b1"}),
            ("create_product", {"sku": "X", "name": "a", "unit": "箱", "request_id": "b2", "low_stock": -1}),
            ("create_product", {"sku": "X", "name": "a", "unit": "箱", "request_id": "b3", "extra": 1}),
            ("purchase", {"sku": "SKU-1", "name": "大橘汽水", "unit": "箱", "quantity": 1, "unit_price_cents": 100, "request_id": "b4"}),
            ("purchase", {"sku": "SKU-1", "unit": "箱", "quantity": 1.5, "unit_price_cents": 100, "request_id": "b5"}),
            ("purchase", {"sku": "SKU-1", "unit": "箱", "quantity": True, "unit_price_cents": 100, "request_id": "b6"}),
            ("purchase", {"sku": "SKU-1", "unit": "箱", "quantity": 0, "unit_price_cents": 100, "request_id": "b7"}),
            ("purchase", {"sku": "SKU-1", "unit": "箱", "quantity": 1, "unit_price_cents": 0, "request_id": "b8"}),
            ("purchase", {"sku": "SKU-1", "unit": "箱", "quantity": 1, "unit_price_cents": 100, "request_id": ""}),
            ("purchase", {"sku": "SKU-1", "unit": "箱", "quantity": 1, "unit_price_cents": 100, "request_id": "x" * 200}),
            ("list_products", {"query": 123}),
            ("list_documents", {"limit": 0}),
            ("list_documents", {"limit": 501}),
            ("list_movements", {"limit": -1}),
            ("unknown_tool", {}),
        ]
        for tool, payload in bad_cases:
            res = self.s.execute(tool, payload)
            self.assertFalse(res["ok"], f"{tool} {payload} should fail")
            json.dumps(res, ensure_ascii=False)

        # Invalid source
        bad_src = self.s.execute("get_stock", {"sku": "SKU-1"}, source="args-source")
        self.assertFalse(bad_src["ok"])
        self.assertEqual(self._stock(), 0)

    def test_dry_run_leaves_no_traces(self):
        dry_buy = self.s.execute("purchase", {
            "sku": "SKU-1", "unit": "箱", "quantity": 10, "unit_price_cents": 5000, "request_id": "dry-1",
        }, dry_run=True)
        self.assertTrue(dry_buy["ok"])
        self.assertTrue(dry_buy["dry_run"])
        self.assertEqual(dry_buy["data"]["stock_after"], 10)
        self.assertEqual(self._stock(), 0)

        # Reusing same request_id after dry-run should succeed for real (no idempotency trace)
        real_buy = self.s.execute("purchase", {
            "sku": "SKU-1", "unit": "箱", "quantity": 10, "unit_price_cents": 5000, "request_id": "dry-1",
        })
        self.assertTrue(real_buy["ok"])
        self.assertEqual(real_buy["data"]["stock_after"], 10)

        dry_sell = self.s.execute("sale", {
            "sku": "SKU-1", "unit": "箱", "quantity": 4, "unit_price_cents": 6000, "request_id": "dry-2",
        }, dry_run=True)
        self.assertTrue(dry_sell["ok"])
        self.assertTrue(dry_sell["dry_run"])
        self.assertEqual(self._stock(), 10)
        self.assertEqual(len(self.s.execute("list_documents", {})["data"]["items"]), 1)
        self.assertEqual(len(self.s.execute("list_movements", {})["data"]["items"]), 1)

        dry_cp = self.s.execute("create_product", {"sku": "DRY", "name": "预演品", "unit": "个", "request_id": "dry-cp"}, dry_run=True)
        self.assertTrue(dry_cp["ok"] and dry_cp["dry_run"])
        self.assertEqual(self.s.execute("get_stock", {"sku": "DRY"})["error"]["code"], "PRODUCT_NOT_FOUND")

    def test_concurrent_sales_never_oversell_threads_and_processes(self):
        self.s.execute("purchase", {"sku": "SKU-1", "unit": "箱", "quantity": 30, "unit_price_cents": 100, "request_id": "bulk"}, source="web")
        errors = []
        ok_count = []

        def worker(tid):
            s = InventoryService(self.db_path)
            local_ok = 0
            for i in range(10):
                r = s.execute("sale", {
                    "sku": "SKU-1", "unit": "箱", "quantity": 1, "unit_price_cents": 200,
                    "request_id": f"t{tid}-{i}",
                }, source="web")
                if r["ok"]:
                    local_ok += 1
                elif r["error"]["code"] != "INSUFFICIENT_STOCK":
                    errors.append(r)
            ok_count.append(local_ok)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(sum(ok_count), 30)
        self.assertEqual(self._stock(), 0)

        # Cross-process concurrency with oversubscription
        s = InventoryService(self.db_path)
        s.execute("purchase", {"sku": "SKU-1", "unit": "箱", "quantity": 5, "unit_price_cents": 100, "request_id": "bulk2"}, source="web")
        ctx = multiprocessing.get_context("spawn")
        out_q = ctx.Queue()
        procs = [ctx.Process(target=_worker_orders, args=(str(self.db_path), p * 10, 10, out_q)) for p in range(4)]
        for p in procs:
            p.start()
        total_proc_ok = 0
        for _ in procs:
            total_proc_ok += sum(1 for v in out_q.get(timeout=30) if v)
        for p in procs:
            p.join(timeout=30)
            self.assertEqual(p.exitcode, 0)
        self.assertEqual(total_proc_ok, 5)
        self.assertEqual(self._stock(), 0)


if __name__ == "__main__":
    unittest.main()

"""Shared helpers for trade tests: TemporaryDirectory SQLite only, never touch data/*.sqlite3."""

from __future__ import annotations

import os
import tempfile
import unittest

from inventory.service import InventoryService
from inventory.store import Store


class TradeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="trade-test-")
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "trade.sqlite3")
        self.service = InventoryService(self.db_path)

    def ok(self, name, args=None, *, source="web", dry_run=False):
        res = self.service.execute(name, args or {}, source=source, dry_run=dry_run)
        self.assertTrue(res.get("ok"), f"{name} failed unexpectedly: {res}")
        return res

    def fail(self, name, args=None, *, source="web", dry_run=False):
        res = self.service.execute(name, args or {}, source=source, dry_run=dry_run)
        self.assertFalse(res.get("ok"), f"{name} unexpectedly succeeded: {res}")
        self.assertIn("error", res)
        self.assertIn("code", res["error"])
        return res

    def make_product(self, sku="W500", name="瓶装水 500mL", unit="瓶", sale_price_cents=None):
        args = {"sku": sku, "name": name, "unit": unit, "request_id": f"prod-{sku}"}
        if sale_price_cents is not None:
            args["sale_price_cents"] = sale_price_cents
        return self.ok("create_product", args)["data"]

    def make_partner(self, code="C001", name="青禾便利店", kind="customer", price_group=None, **extra):
        args = {"kind": kind, "code": code, "name": name, "request_id": extra.pop("request_id", f"partner-{kind}-{code}")}
        if price_group is not None:
            args["price_group"] = price_group
        args.update(extra)
        return self.ok("save_partner", args)["data"]

    def save_unit(self, sku, unit, factor, **extra):
        args = {"sku": sku, "unit": unit, "unit_factor": factor, "request_id": extra.pop("request_id", f"unit-{sku}-{unit}-{factor}")}
        args.update(extra)
        return self.ok("save_product_unit", args)["data"]

    def save_list(self, kind, code, rules, **extra):
        args = {
            "kind": kind, "code": code, "name": extra.pop("name", code),
            "valid_from": extra.pop("valid_from", "2020-01-01"), "rules": rules,
            "request_id": extra.pop("request_id", f"pl-{kind}-{code}"),
        }
        args.update(extra)
        return self.ok("save_price_list", args)["data"]

    def setup_warehouse_bins(self, wh_id="WH-A", loc_id="A-01"):
        self.ok("save_warehouse", {"id": wh_id, "code": wh_id, "name": wh_id + " 仓", "request_id": f"wh-{wh_id}"})
        wh = self.ok("get_warehouse_map", {"warehouse_id": wh_id})["data"]
        node = {
            "id": loc_id, "warehouse_id": wh_id, "object_type": "bin", "code": loc_id, "name": loc_id + " 库位",
            "x": 2000, "y": 2000, "z": 0, "width": 1000, "depth": 1000, "height": 2000,
        }
        self.ok("save_warehouse_layout", {
            "warehouse_id": wh_id, "expected_revision": wh["layout_revision"], "upserts": [node],
            "request_id": f"layout-{wh_id}-{loc_id}",
        })

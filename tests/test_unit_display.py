"""商品库存列表单位切换：批量读取包装单位换算测试（临时账本）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from inventory.service import InventoryService


class UnitDisplayTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self._tmp.name) / "units.sqlite3")
        self.svc = InventoryService(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def act(self, name, args):
        res = self.svc.execute(name, args, source="web")
        self.assertTrue(res.get("ok"), f"{name}: {res}")
        return res.get("data")

    def test_bulk_units_returns_base_and_active_packaging_sorted(self):
        self.act("create_product", {"sku": "U1", "name": "瓶装水", "unit": "瓶", "barcode": "6900000000001", "request_id": "p1"})
        self.act("create_product", {"sku": "U2", "name": "无包装商品", "unit": "件", "request_id": "p2"})
        self.act("save_product_unit", {"sku": "U1", "unit": "箱", "unit_factor": 12, "barcode": "6900000000120", "sale_default": True, "request_id": "u1"})
        self.act("save_product_unit", {"sku": "U1", "unit": "提", "unit_factor": 2, "barcode": "6900000000020", "request_id": "u2"})
        self.act("save_product_unit", {"sku": "U1", "unit": "旧包装", "unit_factor": 6, "active": False, "request_id": "u3"})
        data = self.act("list_product_units_bulk", {"skus": ["U1", "U2", "NOPE"]})
        units = data["units"]
        self.assertEqual(set(units.keys()), {"U1", "U2"})
        u1 = units["U1"]
        self.assertEqual([u["unit"] for u in u1], ["瓶", "提", "箱"])
        self.assertEqual([u["unit_factor"] for u in u1], [1, 2, 12])
        self.assertTrue(u1[0]["is_base"])
        self.assertEqual(u1[0]["barcode"], "6900000000001")
        self.assertTrue(u1[2]["sale_default"])
        self.assertEqual(u1[1]["barcode"], "6900000000020")
        self.assertEqual(units["U2"], [{"unit": "件", "unit_factor": 1, "is_base": True, "barcode": None, "sale_default": False, "purchase_default": False, "active": True}])

    def test_bulk_units_validation(self):
        for bad in ([], None, "U1", ["A"] * 201):
            res = self.svc.execute("list_product_units_bulk", {"skus": bad}, source="web")
            self.assertFalse(res.get("ok"), bad)
            self.assertEqual(res["error"]["code"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()

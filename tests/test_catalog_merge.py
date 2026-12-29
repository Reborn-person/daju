"""重复商品合并测试：同条码多单位合并为单一基础单位 + 包装单位，保留别名与草稿引用。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from inventory.service import InventoryService
from inventory import mobile


class CatalogMergeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self._tmp.name) / "merge.sqlite3")
        self.svc = InventoryService(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def act(self, name, args, ok=True):
        res = self.svc.execute(name, args, source="web")
        if ok:
            self.assertTrue(res.get("ok"), f"{name}: {res}")
            return res.get("data")
        self.assertFalse(res.get("ok"), f"{name} should fail: {res}")
        return res["error"]

    def test_auto_merge_same_name_units_and_draft_alias(self):
        # 同条码、同名称：支/盒/件 三行
        self.act("create_product", {"sku": "S1-ZHI", "name": "43g诚欣隆芥辣", "unit": "支", "spec": "1支", "barcode": "6955060900200", "sale_price_cents": 400, "request_id": "p1"})
        self.act("create_product", {"sku": "S1-HE", "name": "43g诚欣隆芥辣", "unit": "盒", "spec": "10支/盒", "barcode": "6955060900200", "sale_price_cents": 3500, "request_id": "p2"})
        self.act("create_product", {"sku": "S1-JIAN", "name": "43g诚欣隆芥辣", "unit": "件", "spec": "10支/件", "barcode": "6955060900200", "sale_price_cents": 31000, "request_id": "p3"})
        # 元数据不同的同名商品：只有大小写/全半角标点差异，也应自动合并
        self.act("create_product", {"sku": "S2-A", "name": "700g海天上等蚝油（无售后）", "unit": "瓶", "spec": "1瓶", "barcode": "6902265360018", "request_id": "p4"})
        self.act("create_product", {"sku": "S2-B", "name": "700g海天上等蚝油(无售后)", "unit": "件", "spec": "12瓶/件", "barcode": "6902265360018", "request_id": "p5"})
        # 同条码不同名：不自动合并，留给人工确认
        self.act("create_product", {"sku": "S3-A", "name": "200ml百家鲜原汁鱼露", "unit": "瓶", "spec": "1瓶", "barcode": "6923392175429", "request_id": "p6"})
        self.act("create_product", {"sku": "S3-B", "name": "150ml百家鲜凉拌汁", "unit": "件", "spec": "24瓶/件", "barcode": "6923392175429", "request_id": "p7"})
        # 草稿引用 件 行（S1-JIAN）
        draft = self.act("save_doc_draft", {
            "kind": "sale", "lines": [{"sku": "S1-JIAN", "unit": "件", "quantity": 2, "unit_price_cents": 31000}],
            "maker": "张三", "request_id": "d1",
        })

        preview = self.act("preview_duplicate_products", {})
        summary = preview["summary"]
        self.assertEqual(summary["auto_mergeable_groups"], 2)
        self.assertEqual(summary["auto_products"], 5)
        self.assertEqual(summary["ambiguous_groups"], 1)
        self.assertEqual(summary["ambiguous_mergeable_groups"], 1)

        merged = self.act("merge_duplicate_products", {"request_id": "merge-1"})
        self.assertEqual(merged["merged_groups"], 2)
        self.assertEqual(merged["removed_products"], 3)
        # S1: 盒、件；S2: 件 → 共 3 个包装单位
        self.assertEqual(merged["packaging_units_added"], 3)
        self.assertEqual(merged["drafts_updated"], 1)
        self.assertEqual(merged["remaining"]["auto_mergeable_groups"], 0)

        products = {p["sku"]: p for p in self.act("list_products", {})["items"]}
        self.assertIn("S1-ZHI", products)
        self.assertNotIn("S1-HE", products)
        self.assertNotIn("S1-JIAN", products)
        self.assertIn("S2-A", products)
        self.assertNotIn("S2-B", products)
        # 包装单位倍率
        units = self.act("list_product_units", {"sku": "S1-ZHI"})["items"]
        factors = {u["unit"]: u["unit_factor"] for u in units}
        self.assertEqual(factors, {"支": 1, "盒": 10, "件": 10})
        # 草稿引用改为新 SKU，单位保留为 件（包装单位）
        got = self.act("get_doc_draft", {"id": draft["id"]})
        self.assertEqual(got["lines"][0]["sku"], "S1-ZHI")
        self.assertEqual(got["lines"][0]["unit"], "件")
        # 旧 SKU 扫码可解析到主商品与对应包装
        row, meta = mobile._scan_resolve(self.svc, "S1-JIAN")
        self.assertEqual(row["sku"], "S1-ZHI")
        self.assertEqual(meta["matched_by"], "legacy_sku")
        self.assertEqual(meta["matched_unit"], "件")
        self.assertEqual(meta["unit_factor"], 10)
        # 不同名组未自动合并，可人工按组确认合并
        self.assertIn("S3-A", {p["sku"] for p in self.act("list_products", {})["items"]})
        self.assertIn("S3-B", {p["sku"] for p in self.act("list_products", {})["items"]})
        after_preview = self.act("preview_duplicate_products", {})
        self.assertEqual(after_preview["summary"]["ambiguous_mergeable_groups"], 1)
        one = self.act("merge_duplicate_group", {"barcode": "6923392175429", "request_id": "merge-group-1"})
        self.assertEqual(one["barcode"], "6923392175429")
        self.assertEqual(one["removed"], 1)
        self.assertEqual(one["remaining"]["ambiguous_groups"], 0)

    def test_duplicate_with_stock_is_blocked(self):
        self.act("create_product", {"sku": "ST-BASE", "name": "有库存商品", "unit": "瓶", "spec": "1瓶", "barcode": "6900000000009", "request_id": "s1"})
        self.act("create_product", {"sku": "ST-BOX", "name": "有库存商品", "unit": "件", "spec": "12瓶/件", "barcode": "6900000000009", "request_id": "s2"})
        self.act("purchase", {"sku": "ST-BOX", "unit": "件", "quantity": 1, "unit_price_cents": 1000, "request_id": "pu1"})
        preview = self.act("preview_duplicate_products", {})
        group = preview["auto_groups"][0] if "auto_groups" in preview else None
        p2 = self.act("preview_duplicate_products", {"include_auto": True})
        g = next(x for x in p2["auto_groups"] if x["barcode"] == "6900000000009")
        self.assertFalse(g["mergeable"])
        self.assertIn("库存", g["block_reason"])
        merged = self.act("merge_duplicate_products", {"request_id": "merge-blocked"})
        self.assertEqual(merged["merged_groups"], 0)
        self.assertEqual(len(merged["skipped"]), 1)
        products = {p["sku"]: p for p in self.act("list_products", {})["items"]}
        self.assertIn("ST-BOX", products)
        self.assertIn("ST-BASE", products)

    def test_merge_validation(self):
        err = self.act("merge_duplicate_products", {"request_id": "x", "barcodes": []}, ok=False)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        err = self.act("merge_duplicate_group", {"barcode": "NO-SUCH", "request_id": "y"}, ok=False)
        self.assertEqual(err["code"], "DUPLICATE_GROUP_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()

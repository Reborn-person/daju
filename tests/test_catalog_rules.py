import unittest

from inventory.catalog_rules import BRAND_ALIASES, classify, infer_brand


class BrandRulesTests(unittest.TestCase):
    def test_brand_aliases_contains_proper_names_and_aliases(self):
        self.assertIsInstance(BRAND_ALIASES, dict)
        self.assertEqual(BRAND_ALIASES["老干妈"], "老干妈")
        self.assertEqual(BRAND_ALIASES["海天"], "海天")
        self.assertEqual(BRAND_ALIASES["陶华碧"], "老干妈")
        self.assertEqual(BRAND_ALIASES["厨阿婆"], "厨阿婆")
        self.assertEqual(BRAND_ALIASES["厨房阿婆"], "厨阿婆")

    def test_all_requested_new_brands_present(self):
        brands = (
            "恒星、香格里、雄鸡、南兴、利兴隆、利盛隆、龙石、清福园、军杰、炯乐、永汉、鹰金钱、"
            "杨家园、怡盛、雅仕、妙而优、吉师傅、泰馨、灿香、好厨师、好日子、好鱼家、开喜婆婆、"
            "泰香纯、金旺旺、金牛春、万冠、德俊、喜联门、皇牌、诚欣隆、信昌皇、鲜典道、福生、群鸿、"
            "裕丰、百家味、鲜多鲜、好小子、御厨香、肥子、皇上皇、追鱼、煌镕、胡姬花、宝岛、广微源、"
            "老街市、汤臣、广湖、味道仔、旭泰、陈周盛、河香、厨阿婆、永德福、食饱嘴、味盛道、鲜宝、"
            "全如、泰强、牛浩、诚旺、恒誉、津味、嘉菜、金年、妙多、潮湘、福瑞、福琳旺、福林旺、小凤、"
            "奇茂、SAB、明香、泰华、白贡、古灯、美宁、都香、那比郎、张氏记、小张氏、年年瑞、巴蜀幺妹、"
            "老才臣、四季宝、潮鸿、三媳妇、双桥、星湖、好迪、凤球、科展、元宝、粤润、泉旺福、多福厨、"
            "佳味螺、久号粮仓、九庄、满庭福、伟业、格龙、红桥、富厨、万宝王、汕亨、中邦、大可、典林、"
            "肖佬五、富丽士"
        ).split("、")
        for brand in brands:
            self.assertEqual(BRAND_ALIASES.get(brand), brand, brand)
            self.assertEqual(infer_brand({"商品名称": f"500g{brand}测试商品"}), (brand, "inferred_name"), brand)

    def test_source_brand_and_explicit_brand(self):
        self.assertEqual(
            infer_brand({"商品类别": "海天", "商品名称": "715g海天金标蚝油（无售后）"}),
            ("海天", "source"),
        )
        self.assertEqual(
            infer_brand({"显式商品品牌": "李锦记", "商品名称": "生抽"}),
            ("李锦记", "source"),
        )
        # When the canonical proper name itself is also in the title, report inferred_name.
        self.assertEqual(
            infer_brand({"商品类别": "其它类", "商品名称": "陶华碧老干妈风味豆豉"}),
            ("老干妈", "inferred_name"),
        )
        self.assertEqual(
            infer_brand({"商品类别": "其它类", "商品名称": "陶华碧风味豆豉"}),
            ("老干妈", "alias"),
        )

    def test_taohuabi_alias_and_kitchen_apo_alias(self):
        self.assertEqual(infer_brand({"商品名称": "陶华碧豆豉辣椒酱280g"}), ("老干妈", "alias"))
        self.assertEqual(infer_brand({"商品名称": "厨房阿婆菜脯"}), ("厨阿婆", "alias"))
        self.assertEqual(infer_brand({"商品名称": "厨阿婆菜脯"}), ("厨阿婆", "inferred_name"))

    def test_unknown_returns_empty_string(self):
        self.assertEqual(infer_brand({"商品名称": "东北优质大米10kg"}), ("", "unknown"))
        self.assertEqual(infer_brand({}), ("", "unknown"))
        self.assertEqual(infer_brand({"商品类别": "", "商品名称": "生抽酱油"}), ("", "unknown"))

    def test_non_brands_never_inferred_and_not_accepted_as_source(self):
        non_brands = ["洗洁精", "腰果", "散装桂皮", "小茴", "食粉", "冬菜", "生抽", "卤水袋"]
        for word in non_brands:
            brand, source = infer_brand({"商品类别": word, "商品名称": f"{word} 500g"})
            self.assertNotIn(brand, non_brands)
        # 冬菜 used to be in BRAND_ALIASES; now removed.
        self.assertNotIn("冬菜", BRAND_ALIASES)
        self.assertEqual(infer_brand({"商品名称": "散装桂皮 50g"}), ("", "unknown"))
        self.assertEqual(infer_brand({"商品名称": "农家小茴"}), ("", "unknown"))

    def test_rejects_prefix_truncation_regions_varieties_flavours(self):
        for name in (
            "正宗潮汕手打牛肉丸",
            "四川麻辣火锅底料",
            "东北五常大米",
            "原味夹心饼干",
            "精品特级生抽",
            "散装桂皮八角",
            "学生饮用奶",
        ):
            self.assertEqual(infer_brand({"商品名称": name}), ("", "unknown"), name)

    def test_conflict_returns_name_evidence_brand(self):
        brand, source = infer_brand({"商品类别": "海天", "商品名称": "广中皇腐乳"})
        self.assertEqual((brand, source), ("广中皇", "conflict"))
        # Explicit brand conflicting with name evidence is also a conflict.
        self.assertEqual(
            infer_brand({"显式商品品牌": "厨邦", "商品名称": "海天金标生抽"}),
            ("海天", "conflict"),
        )
        # Agreeing source + name stays source.
        self.assertEqual(
            infer_brand({"商品类别": "海天", "商品名称": "海天酱油"}),
            ("海天", "source"),
        )

    def test_runtime_aliases_override_and_rename(self):
        aliases = {"老干爹": "老干妈", "陶华碧": "老干妈特制"}
        self.assertEqual(infer_brand({"商品名称": "老干爹辣酱"}, aliases=aliases), ("老干妈", "alias"))
        # Runtime alias wins over static 陶华碧 -> 老干妈 mapping.
        brand, source = infer_brand({"商品名称": "陶华碧豆豉"}, aliases=aliases)
        self.assertEqual(brand, "老干妈特制")
        self.assertIn(source, ("alias", "conflict"))
        # Source category value renamed via runtime alias chain.
        self.assertEqual(
            infer_brand({"商品类别": "旧名", "商品名称": "酱油"}, aliases={"旧名": "新名"}),
            ("新名", "source"),
        )
        # Renamed canonical still resolves against name and avoids false conflict.
        self.assertEqual(
            infer_brand({"商品类别": "广中皇", "商品名称": "广中皇腐乳"}, aliases={"广中皇": "新广中皇"}),
            ("新广中皇", "source"),
        )

    def test_longest_match_and_no_cross_brand_confusion(self):
        # 美味鲜 is a 厨邦 product line, not a separate brand.
        self.assertEqual(
            infer_brand({"商品类别": "厨邦", "商品名称": "厨邦美味鲜酱油"}),
            ("厨邦", "source"),
        )
        self.assertEqual(
            infer_brand({"商品名称": "厨邦美味鲜酱油"}),
            ("厨邦", "inferred_name"),
        )
        # 大张氏 vs 小张氏 vs 张氏记: longest match must win, no substring hijack.
        self.assertEqual(infer_brand({"商品名称": "大张氏豆豉"}), ("大张氏", "inferred_name"))
        self.assertEqual(infer_brand({"商品名称": "小张氏豆瓣酱"}), ("小张氏", "inferred_name"))
        self.assertEqual(infer_brand({"商品名称": "张氏记榨菜"}), ("张氏记", "inferred_name"))
        # 广微源 vs 广微.
        self.assertEqual(infer_brand({"商品名称": "广微源酱油"}), ("广微源", "inferred_name"))
        # 百家鲜 vs 百家味.
        self.assertEqual(infer_brand({"商品名称": "百家味鸡精"}), ("百家味", "inferred_name"))
        # ASCII brand boundary.
        self.assertEqual(infer_brand({"商品名称": "SAB调味料"}), ("SAB", "inferred_name"))
        self.assertEqual(infer_brand({"商品名称": "ABS塑料盆"}), ("", "unknown"))


class CategoryRulesTests(unittest.TestCase):
    def test_legacy_haitian_oyster_sauce_case(self):
        row = {"商品类别": "海天", "功能类别": "", "商品名称": "715g海天金标蚝油（无售后）"}
        self.assertEqual(classify(row), ("调味品", "蚝油调味汁", "inferred_name"))

    def test_corrected_misclassifications(self):
        cases = [
            ({"商品名称": "无穷盐焗鸡蛋"}, "肉制品/冻品", "肉制品"),
            ({"商品名称": "盐焗鸡腿"}, "肉制品/冻品", "肉制品"),
            ({"商品名称": "盐焗鸡粉"}, "调味品", "鸡精味精调味粉"),
            ({"商品名称": "蒜蓉辣椒酱"}, "调味品", "辣酱"),
            ({"商品名称": "辣椒粉"}, "调味品", "香辛料"),
            ({"商品名称": "甘竹豆豉鲮鱼"}, "肉制品/冻品", "罐头"),
            ({"商品名称": "丁香鱼罐头"}, "肉制品/冻品", "罐头"),
            ({"商品名称": "酸菜鱼底料"}, "调味品", "复合调味料"),
            ({"商品名称": "鸡蛋挂面"}, "粮油", "米面淀粉"),
            ({"商品名称": "椒盐粉"}, "调味品", "香辛料"),
            ({"商品名称": "金锣泡面香肠"}, "肉制品/冻品", "肉制品"),
            ({"商品名称": "双汇王中王火腿肠"}, "肉制品/冻品", "肉制品"),
            ({"商品名称": "王中王"}, "肉制品/冻品", "肉制品"),
        ]
        for row, cat, sub in cases:
            got_cat, got_sub, source = classify(row)
            self.assertEqual((got_cat, got_sub), (cat, sub), row)
            self.assertEqual(source, "inferred_name")

    def test_requested_subcategories(self):
        cases = [
            ("泰国香米", "粮油", "米面淀粉"),
            ("红薯淀粉", "粮油", "米面淀粉"),
            ("生日长寿面", "粮油", "长寿面"),
            ("柳州螺蛳粉", "粮油", "螺蛳粉"),
            ("金龙鱼调和油", "粮油", "食用油"),
            ("胡姬花花生油5L", "粮油", "食用油"),
            ("牛栏山白酒", "饮料/酒水", "酒"),
            ("珠江啤酒", "饮料/酒水", "酒"),
            ("涪陵榨菜", "调味品", "腌菜"),
            ("广中皇腐乳", "调味品", "腌菜"),
            ("东北黑木耳", "干货/食品", "干货"),
            ("一次性卤水袋", "日用杂货", "包装物"),
            ("塑料包装袋", "日用杂货", "包装物"),
        ]
        for name, cat, sub in cases:
            self.assertEqual(classify({"商品名称": name})[:2], (cat, sub), name)

    def test_source_function_and_default(self):
        self.assertEqual(
            classify({"功能类别": "酱油", "商品名称": "某某生抽"}),
            ("调味品", "酱油", "source_function"),
        )
        self.assertEqual(
            classify({"功能类别": "辣椒酱", "商品名称": "香辣酱"}),
            ("调味品", "辣酱", "source_function"),
        )
        # Broad 功能类别 like 调味品 should not mask a clear product name.
        self.assertEqual(
            classify({"功能类别": "调味品", "商品名称": "金标蚝油"}),
            ("调味品", "蚝油调味汁", "inferred_name"),
        )
        self.assertEqual(
            classify({"商品名称": "完全无法归类的东西xyz"}),
            ("其他食品", "其他", "default"),
        )
        self.assertEqual(
            classify({"功能类别": "神秘功能", "商品名称": "神秘商品"}),
            ("其他食品", "其他", "default"),
        )


if __name__ == "__main__":
    unittest.main()

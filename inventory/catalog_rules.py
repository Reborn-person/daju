"""Pure, deterministic brand and category rules for catalog normalization.

This module is intentionally self-contained (no I/O, no database, no imports
from ``inventory.catalog``).  Only explicit dictionary evidence is used for
brand inference; arbitrary prefix truncation, regions, varieties and flavours
are never treated as brands.
"""

from __future__ import annotations

import re
from typing import Any


# Alias -> canonical brand name.  Canonical names are added as identity entries
# below so that BRAND_ALIASES always contains brand proper names as well.
_STATIC_ALIASES: dict[str, str] = {
    # Trusted aliases
    "陶华碧": "老干妈",
    "乌江榨菜": "乌江",
    # Data uses 厨阿婆; 厨房阿婆 is a known written variant.
    "厨房阿婆": "厨阿婆",
    # Legacy trusted canonical brands (non-brands such as 冬菜 removed)
    "老干妈": "老干妈",
    "李锦记": "李锦记",
    "海天": "海天",
    "厨邦": "厨邦",
    "金锣": "金锣",
    "金龙鱼": "金龙鱼",
    "鲁花": "鲁花",
    "王守义": "王守义",
    "家乐": "家乐",
    "太太乐": "太太乐",
    "川南": "川南",
    "好人家": "好人家",
    "想念": "想念",
    "双汇": "双汇",
    "味事达": "味事达",
    "美味佳": "美味佳",
    "粤师傅": "粤师傅",
    "佳隆": "佳隆",
    "东古": "东古",
    "蓬盛": "蓬盛",
    "甘竹": "甘竹",
    "庆香斋": "庆香斋",
    "中盐": "中盐",
    "粤盐": "粤盐",
    "益帆": "益帆",
    "简盛": "简盛",
    "广中皇": "广中皇",
    "月吃月有": "月吃月有",
    "龙眼井": "龙眼井",
    "七里香": "七里香",
    "百味佳": "百味佳",
    "百家鲜": "百家鲜",
    "宝馨": "宝馨",
    "闽香": "闽香",
    "涵兴记": "涵兴记",
    "国圣": "国圣",
    "富记": "富记",
    "秀才桥": "秀才桥",
    "锦裕": "锦裕",
    "八宝": "八宝",
    "林瑞兴": "林瑞兴",
    "立兴": "立兴",
    "味聚特": "味聚特",
    "双龙": "双龙",
    "中雄": "中雄",
    "财丁旺": "财丁旺",
    "恒谊": "恒谊",
    "谷恋": "谷恋",
    "闽星": "闽星",
    "榕祥": "榕祥",
    "潮盛": "潮盛",
    "雄兴": "雄兴",
    "陶味园": "陶味园",
    "家品": "家品",
    "大张氏": "大张氏",
    "仲景": "仲景",
    "广微": "广微",
    "敦益": "敦益",
    "乌江": "乌江",
    "味丹": "味丹",
    "华鹏": "华鹏",
    "鸳鸯": "鸳鸯",
    "顺记": "顺记",
    "香记": "香记",
    "熊记": "熊记",
    "奕辉": "奕辉",
    "晋洋": "晋洋",
    "名权": "名权",
    "伊品": "伊品",
    "金鸡": "金鸡",
    "旺江": "旺江",
    "万家欢": "万家欢",
    # Confirmed canonical brands from attachment product names
    "恒星": "恒星",
    "香格里": "香格里",
    "雄鸡": "雄鸡",
    "南兴": "南兴",
    "利兴隆": "利兴隆",
    "利盛隆": "利盛隆",
    "龙石": "龙石",
    "清福园": "清福园",
    "军杰": "军杰",
    "炯乐": "炯乐",
    "永汉": "永汉",
    "鹰金钱": "鹰金钱",
    "杨家园": "杨家园",
    "怡盛": "怡盛",
    "雅仕": "雅仕",
    "妙而优": "妙而优",
    "吉师傅": "吉师傅",
    "泰馨": "泰馨",
    "灿香": "灿香",
    "好厨师": "好厨师",
    "好日子": "好日子",
    "好鱼家": "好鱼家",
    "开喜婆婆": "开喜婆婆",
    "泰香纯": "泰香纯",
    "金旺旺": "金旺旺",
    "金牛春": "金牛春",
    "万冠": "万冠",
    "德俊": "德俊",
    "喜联门": "喜联门",
    "皇牌": "皇牌",
    "诚欣隆": "诚欣隆",
    "信昌皇": "信昌皇",
    "鲜典道": "鲜典道",
    "福生": "福生",
    "群鸿": "群鸿",
    "裕丰": "裕丰",
    "百家味": "百家味",
    "鲜多鲜": "鲜多鲜",
    "好小子": "好小子",
    "御厨香": "御厨香",
    "肥子": "肥子",
    "皇上皇": "皇上皇",
    "追鱼": "追鱼",
    "煌镕": "煌镕",
    "胡姬花": "胡姬花",
    "宝岛": "宝岛",
    "广微源": "广微源",
    "老街市": "老街市",
    "汤臣": "汤臣",
    "广湖": "广湖",
    "味道仔": "味道仔",
    "旭泰": "旭泰",
    "陈周盛": "陈周盛",
    "河香": "河香",
    "厨阿婆": "厨阿婆",
    "永德福": "永德福",
    "食饱嘴": "食饱嘴",
    "味盛道": "味盛道",
    "鲜宝": "鲜宝",
    "全如": "全如",
    "泰强": "泰强",
    "牛浩": "牛浩",
    "诚旺": "诚旺",
    "恒誉": "恒誉",
    "津味": "津味",
    "嘉菜": "嘉菜",
    "金年": "金年",
    "妙多": "妙多",
    "潮湘": "潮湘",
    "福瑞": "福瑞",
    "福琳旺": "福琳旺",
    "福林旺": "福林旺",
    "小凤": "小凤",
    "奇茂": "奇茂",
    "SAB": "SAB",
    "明香": "明香",
    "泰华": "泰华",
    "白贡": "白贡",
    "古灯": "古灯",
    "美宁": "美宁",
    "都香": "都香",
    "那比郎": "那比郎",
    "张氏记": "张氏记",
    "小张氏": "小张氏",
    "年年瑞": "年年瑞",
    "巴蜀幺妹": "巴蜀幺妹",
    "老才臣": "老才臣",
    "四季宝": "四季宝",
    "潮鸿": "潮鸿",
    "三媳妇": "三媳妇",
    "双桥": "双桥",
    "星湖": "星湖",
    "好迪": "好迪",
    "凤球": "凤球",
    "科展": "科展",
    "元宝": "元宝",
    "粤润": "粤润",
    "泉旺福": "泉旺福",
    "多福厨": "多福厨",
    "佳味螺": "佳味螺",
    "久号粮仓": "久号粮仓",
    "九庄": "九庄",
    "满庭福": "满庭福",
    "伟业": "伟业",
    "格龙": "格龙",
    "红桥": "红桥",
    "富厨": "富厨",
    "万宝王": "万宝王",
    "汕亨": "汕亨",
    "中邦": "中邦",
    "大可": "大可",
    "典林": "典林",
    "肖佬五": "肖佬五",
    "富丽士": "富丽士",
}
# Additional distinctive labels occurring on legacy product packaging. Avoid
# regional names like 天津/普宁 and commodity descriptions such as 特制鱼露.
_STATIC_ALIASES.update({n: n for n in (
    '常润 粤花 画马石 陇河牌 枫记 港厨 品道 葵安 天松 惠通 美富达 美味源 新老二 熊猫牌 安记 '
    '奇紫 蝠鹿 劳盛 好菇婆 鹏诚 新王醇 广味源 港峰 宝岛 状元小厨 客味佳 好品厨 新亨 康佳 '
    '葵江 新城 新地都 汕头利友 廷顺 斧头 黄裕 陶香 味生道 聚味特 佳味香 纤妙 金沙河 泰第 '
    '象牌 利鸿 花桥 白沙湘妹子'
).split()})

BRAND_ALIASES: dict[str, str] = dict(_STATIC_ALIASES)
for _canonical in list(_STATIC_ALIASES.values()):
    BRAND_ALIASES[_canonical] = _canonical

# Words that are never brands, even if present in 商品类别 / 显式商品品牌.
_NON_BRAND_VALUES = {
    "", "其它类", "其他类", "其他", "其它", "未分类", "未识别", "无", "无品牌", "不详", "未知", "散装", "-", "none", "null",
    "调味品", "粮油", "肉制品", "冻品", "干货", "食品", "饮料", "酒水", "日用杂货", "其他食品",
    "洗洁精", "腰果", "散装桂皮", "小茴", "食粉", "冬菜", "生抽", "卤水袋",
    "原味", "香辣", "麻辣", "五香", "酱香", "红烧", "东北", "潮汕", "广东", "四川", "重庆", "湖南",
    "酱油", "食醋", "醋", "酱菜", "酱菜类", "辣椒酱", "调味酱", "调味汁", "调味粉", "腐乳", "榨菜",
    "罐头", "鱼罐头", "橄榄菜", "食盐", "香辛料", "酱料", "辣酱",
}

# Top-level categories are the legacy seven buckets (some names contain "/").
CATEGORY_RULES: list[tuple[str, str, tuple[str, ...]]] = [
    # Specific compound names before ingredients (e.g. 无淀粉肠 is not starch).
    ('日用杂货', '包装物', ('空瓶', '空桶', '空坛', '空乌橄榄桶', '勺子', '川南碗', '牙签')),
    ('日用杂货', '日用清洁', ('卫生纸', '洗手液', '洗碗液', '空气香芬')),
    ('肉制品/冻品', '蛋制品', ('卤鸡蛋', '咸蛋', '皮蛋', '咸鸭蛋', '松花蛋')),
    ('肉制品/冻品', '肉制品', ('无淀粉加钙王', '香肠', '热狗肠', '火腿肠', '香辣肠', '玉米肠', '烤肠',
        '香甜王', '爆炒王', '双汇王', '金锣王', '双汇加钙', '金锣加钙', '爵脆', '佐餐盐方', '盐焗鸡块',
        '金锣得乐食', '金锣好口福', '金锣素肉派', '金锣肉粒多', '弹口脆', '伯爵红肠')),
    ('肉制品/冻品', '罐头', ('马鲛鱼', '赤嘴鳘', '多拼鱼', '吉祥鱼')),
    ('粮油', '米面淀粉', ('薯粉', '珍珠米', '油粘米', '面包糠', '肠粉', '麦心面', '原汁排骨面',
        '排骨面', '鸡汤面', '鲍鱼面', '大骨面', '淮山面', '早餐面', '营养面', '云吞面', '竹升滑面',
        '优面', '多谷小', '小金面', '超爽福面', '玉米面', '莲子面')),
    ('粮油', '食用油', ('胡麻油', '稻米油', '赠品油')),
    ('调味品', '调味油', ('辣椒油', '花椒油', '红葱油', '葱头油', '香辣红油')),
    ('调味品', '调味粉与辅料', ('食粉', '嫩肉粉', '肉宝王', '麦芽酚', '小苏打', '蘑菇精', '磨菇精', '鸡鲜精')),
    ('调味品', '食糖', ('白糖', '蔗糖', '麦芽糖', '冰糖', '红糖', '低聚糖')),
    ('调味品', '香辛料', ('肉桂', '白扣', '椒盐', '沙姜粉', '洋葱粉', '黑椒粉', '散装辣椒', '辣椒/散', '散辣椒')),
    ('调味品', '复合调味料', ('猪肉膏', '法式黑椒', '部队火锅', '调味酱')),
    ('调味品', '食盐', ('晶盐', '海藻碘盐')),
    ('调味品', '腌菜', ('泡椒', '好小子菜丝')),
    ('粮油', '米面淀粉', ('葱油拌面', '鸡蛋面', '茨粉', '煌镕面')),
    ('调味品', '酱料', ('红甜油', '美味香酱')),
    ('调味品', '食盐', ('雪晶盐', '盐粉', '粗盐', '自然盐', '腌制盐')),
    ('调味品', '蚝油调味汁', ('红烧酱汁', '花甲汁', '味蚝鲜', '烧烤汁', '瑶柱汁', '辣鲜露', '番茄司', '茄酱', '沙司', '梅汁')),
    ('调味品', '复合调味料', ('蒜酥', '大骨汤', '火锅蘸料', '小龙虾', '汤炖料', '老鸭汤', '盐焗粉', '黄焖炒鸡', '风味火锅')),
    ('调味品', '辣酱', ('辣椒皇', '特辣王', '香辣王', '鲜辣王', '蒜蓉辣椒', '剁辣椒', '小米辣', '甜辣', '油辣椒')),
    ('调味品', '酱料', ('磨豉酱', '甜酱', '烧烤酱', '火锅酱', '下饭酱', '芝麻调味酱', '虾酱', '梅羔酱')),
    ('调味品', '腌菜', ('酱香橄榄', '香橄榄', '乌橄榄', '木瓜丝', '鲜脆菜丝', '早餐菜丝', '麻辣萝卜',
        '爽脆萝卜', '红油豆角', '水晶荞头', '脆豇豆', '萝卜干', '开味菜', '潮州小菜', '金针菇', '菜口')),
    ('干货/食品', '果干与蜜饯', ('长梅', '小梅', '竹梅', '咸水梅', '杨梅', '酸梅', '柑饼')),
    ('干货/食品', '干货', ('党参', '洋参片', '当归', '白芝麻', '玉米粒', '黄金豆', '红腰豆', '豆干仔')),
    ('干货/食品', '乳品与烘焙原料', ('椰浆', '炼奶', '淡奶')),
    ('饮料/酒水', '酒', ('二锅头', '花雕酒', '醪糟', '酒糟')),
    ('饮料/酒水', '饮料酒水', ('橙汁', '小青柠汁')),
    # 日用杂货 first so cleaning / packaging items never fall into food buckets.
    ("日用杂货", "包装物", (
        "卤水袋", "包装袋", "塑料袋", "打包袋", "打包盒", "一次性", "保鲜膜", "保鲜袋",
        "锡纸", "铝箔", "纸杯", "吸管", "垃圾袋", "打包碗", "餐盒",
    )),
    ("日用杂货", "日用清洁", (
        "纸巾", "洗衣液", "洗衣粉", "洗衣", "洗洁精", "清洁", "洗洁", "日用", "不锈钢盆",
        "杯子", "盒子", "扫把", "拖把", "抹布", "牙刷", "牙膏", "肥皂", "香皂",
    )),
    # 食用油 before 干货(花生) and 调味品.
    ("粮油", "食用油", (
        "调和油", "花生油", "菜籽油", "大豆油", "玉米油", "食用油", "芝麻油", "香油",
        "香麻油", "白甜油", "葵花籽油", "橄榄油", "茶油", "米糠油", "玉米胚芽油",
    )),
    # Canned fish before 酱料(豆豉) and 香辛料(丁香) and 肉制品.
    ("肉制品/冻品", "罐头", (
        "罐头", "鱼罐头", "午餐肉", "豆豉鲮鱼", "丁香鱼", "咸鱼", "香口螺", "鲜炸鱼",
        "沙丁鱼", "鳘鱼", "带鱼", "马胶鱼", "炸鱼", "金枪鱼",
    )),
    ("调味品", "蚝油调味汁", (
        "蚝油", "鲍鱼汁", "鱼露", "鸡汁", "调味汁", "沙拉汁", "卤水汁", "凉拌汁", "番茄沙司",
        "海鲜酱", "叉烧酱", "柱候酱", "金桔油", "沙茶酱", "沙茶王", "沙茶", "黑椒汁", "甜辣酱",
        "白灼汁", "番茄酱", "茄汁",
    )),
    ("调味品", "食醋料酒", (
        "陈醋", "米醋", "白醋", "香醋", "蟹醋", "饺子醋", "醋", "料酒",
    )),
    ("调味品", "酱油", (
        "酱油", "生抽", "老抽", "味极鲜", "蒸鱼豉油", "红烧酱油", "头抽", "豉油",
        "美味鲜", "一品鲜", "原晒鲜",
    )),
    ("调味品", "鸡精味精调味粉", (
        "盐焗鸡粉", "鸡精", "味精", "鸡粉", "鸡晶", "吉士粉", "炸粉", "腌粉", "裹粉",
    )),
    ("调味品", "食盐", (
        "食用盐", "食盐", "井盐", "湖盐", "海盐", "低钠盐", "加碘盐", "精制盐", "日晒盐",
    )),
    # 辣酱 before 香辛料: 辣椒酱 must never become 香辛料.
    ("调味品", "辣酱", (
        "辣椒酱", "辣酱", "辣子", "剁椒", "野山椒", "小米椒", "xo酱", "香辣酱", "豆豉辣椒", "蒜蓉辣酱",
    )),
    # 香辛料 without bare 辣椒: 辣椒粉/椒盐粉 are spices, 辣椒酱 handled above.
    ("调味品", "香辛料", (
        "胡椒粉", "胡椒", "花椒", "孜然", "咖喱", "八角", "桂皮", "香叶", "小茴香", "小茴",
        "五香粉", "十三香", "香料", "草果", "陈皮", "丁香", "芥辣", "辣椒粉", "朝天椒",
        "干辣椒", "椒盐粉",
    )),
    # 复合调味料 before 酱腌菜 so 酸菜鱼底料 is not matched by 酸菜.
    ("调味品", "复合调味料", (
        "火锅底料", "底料", "汤料", "酸菜鱼", "水煮鱼", "麻辣鱼", "小龙虾调料", "调料",
        "调味料", "烧烤料", "卤料", "卤蛋料", "排骨味王", "肉味王", "浓缩汤", "奥尔良",
        "腌料", "烧烤粉", "藤椒", "佐料", "卤汁", "卤肉料", "蒜头酥", "蒜头油",
    )),
    ("调味品", "酱料", (
        "豆瓣酱", "豆瓣", "豆豉", "黄豆酱", "拌饭酱", "柱候", "面酱", "豆酱", "芝麻酱",
        "花生酱", "梅子酱", "三渗酱", "豆拌酱", "冰梅酱", "果酱", "沙拉酱", "芥末酱",
        "甜面酱", "排骨酱", "牛肉酱",
    )),
    ("调味品", "腌菜", (
        "橄榄菜", "腐乳", "南乳", "榨菜", "咸菜", "酱菜", "酸菜", "泡菜", "菜脯", "菜畔",
        "菜罐", "乌榄", "脆瓜", "瓜条", "梅菜", "冬菜", "下饭菜", "黄花什锦", "咸豆仁",
        "贡菜", "咸蒜", "酸豆角", "萝卜脯", "三宝菜", "四宝菜", "泡豇豆", "脆笋",
    )),
    # 米面淀粉 (with specific 长寿面 / 螺蛳粉 ahead of generic 米粉/面条).
    ("粮油", "长寿面", ("长寿面",)),
    ("粮油", "螺蛳粉", ("螺蛳粉", "螺丝粉")),
    ("粮油", "米面淀粉", (
        "大米", "香米", "面粉", "挂面", "面条", "粉丝", "粉条", "淀粉", "生粉", "面皮",
        "烩面", "刀削面", "热干面", "劲道面", "米粉", "米线", "河粉", "方便面", "馒头",
        "包子", "饺子皮",
    )),
    # 肉制品 without bare 蛋/面: 盐焗鸡蛋/鸡腿 land here, 鸡蛋挂面 already matched above.
    ("肉制品/冻品", "肉制品", (
        "泡面香肠", "火腿肠", "王中王", "香肠", "香场", "火腿", "热狗", "腊肉", "腊肠",
        "肉丸", "鱼丸", "牛肉丸", "鸡翅", "鸡腿", "凤爪", "鸡爪", "鸭脖", "鸭翅", "鸭掌",
        "肉制品", "肉肠", "小烤肠", "烤肉", "卤蛋", "茶叶蛋", "盐焗蛋", "盐焗鸡蛋",
        "烤肠", "肉花肠", "脆脆肠", "煎烤肠", "口口福", "口口脆", "肉花", "肉串",
        "鸡肉", "鸡胸", "鱼肠", "糯米肠", "酥肉", "肉松", "猪肉脯", "牛肉干",
    )),
    ("饮料/酒水", "酒", (
        "白酒", "啤酒", "葡萄酒", "红酒", "果酒", "米酒", "黄酒", "清酒", "露酒",
        "威士忌", "白兰地", "伏特加", "朗姆酒",
    )),
    ("饮料/酒水", "饮料酒水", (
        "饮料", "牛奶", "酸奶", "茶饮", "矿泉水", "果汁", "汽水", "可乐", "凉茶", "饮用水",
    )),
    ("干货/食品", "干货", (
        "紫菜", "海带", "木耳", "香菇", "红枣", "枸杞", "腰果", "核桃", "瓜子", "花生",
        "干货", "虾米", "干贝", "桂圆", "莲子", "百合", "银耳", "腐竹", "笋干", "菜干",
        "鱼干", "虾皮",
    )),
]

# Exact legacy 功能类别 mappings (broad labels like 调味品 intentionally omitted
# so a specific product name can still refine the subcategory).
_FUNCTION_MAP: dict[str, tuple[str, str]] = {
    "酱油": ("调味品", "酱油"),
    "生抽": ("调味品", "酱油"),
    "老抽": ("调味品", "酱油"),
    "醋": ("调味品", "食醋料酒"),
    "食醋": ("调味品", "食醋料酒"),
    "料酒": ("调味品", "食醋料酒"),
    "调味酱": ("调味品", "复合调味料"),
    "调味汁": ("调味品", "蚝油调味汁"),
    "蚝油": ("调味品", "蚝油调味汁"),
    "调味粉": ("调味品", "鸡精味精调味粉"),
    "鸡精": ("调味品", "鸡精味精调味粉"),
    "味精": ("调味品", "鸡精味精调味粉"),
    "食盐": ("调味品", "食盐"),
    "辣椒酱": ("调味品", "辣酱"),
    "香辛料": ("调味品", "香辛料"),
    "酱菜类": ("调味品", "腌菜"),
    "酱腌菜": ("调味品", "腌菜"),
    "腌菜": ("调味品", "腌菜"),
    "腐乳": ("调味品", "腌菜"),
    "橄榄菜": ("调味品", "腌菜"),
    "豆制品酱": ("调味品", "酱料"),
    "黄豆酱": ("调味品", "酱料"),
    "肉制品": ("肉制品/冻品", "肉制品"),
    "火腿肠": ("肉制品/冻品", "肉制品"),
    "鱼罐头": ("肉制品/冻品", "罐头"),
    "罐头": ("肉制品/冻品", "罐头"),
    "米面淀粉": ("粮油", "米面淀粉"),
    "食用油": ("粮油", "食用油"),
    "长寿面": ("粮油", "长寿面"),
    "螺蛳粉": ("粮油", "螺蛳粉"),
    "酒": ("饮料/酒水", "酒"),
    "白酒": ("饮料/酒水", "酒"),
    "啤酒": ("饮料/酒水", "酒"),
    "饮料": ("饮料/酒水", "饮料酒水"),
    "干货": ("干货/食品", "干货"),
    "包装物": ("日用杂货", "包装物"),
    "日用清洁": ("日用杂货", "日用清洁"),
}


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _clean_aliases(aliases: dict[str, str] | None) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    if aliases:
        for key, value in aliases.items():
            k, v = _text(key), _text(value)
            if k and v:
                cleaned[k] = v
    return cleaned


def _resolve_static(key: str) -> str:
    return BRAND_ALIASES.get(key, key)


def _apply_runtime_rename(name: str, runtime: dict[str, str]) -> str:
    """Follow runtime 原名/别名 -> 当前规范名 chain with a cycle guard."""
    current = name
    seen = {current}
    for _ in range(16):
        nxt = runtime.get(current)
        if not nxt or nxt == current or nxt in seen:
            break
        current = nxt
        seen.add(current)
    return current


def _canonical_for_key(key: str, runtime: dict[str, str]) -> str:
    # Runtime aliases override the static dictionary directly.
    if key in runtime:
        return _apply_runtime_rename(runtime[key], runtime)
    return _apply_runtime_rename(_resolve_static(key), runtime)


def _is_non_self_alias(key: str, canonical: str, runtime: dict[str, str]) -> bool:
    if key in runtime and runtime[key] != key:
        return True
    return BRAND_ALIASES.get(key, key) != key or canonical != key and key in runtime


def _find_key_in_name(key: str, name: str) -> int:
    if key.isascii():
        # Allow a leading spec number/unit such as 500gSAB while rejecting ABS.
        m = re.search(
            r"(?<![A-Za-z])(?:\d+(?:\.\d+)?(?:kg|g|ml|l|L))?"
            + re.escape(key)
            + r"(?![A-Za-z0-9])",
            name,
            re.IGNORECASE,
        )
        return -1 if m is None else m.start()
    return name.find(key)


def _match_name_brand(name: str, runtime: dict[str, str]) -> tuple[str, str] | None:
    """Return (canonical, source_kind) for the strongest dictionary match in name."""
    if not name:
        return None
    candidates = set(BRAND_ALIASES) | set(runtime) | set(runtime.values())
    matches: list[tuple[int, int, str, str, bool]] = []
    for key in candidates:
        if not key:
            continue
        pos = _find_key_in_name(key, name)
        if pos < 0:
            continue
        canonical = _canonical_for_key(key, runtime)
        is_alias = _is_non_self_alias(key, canonical, runtime)
        # Longest keyword first, then earliest position in the product name.
        matches.append((-len(key), pos, canonical, key, is_alias))
    if not matches:
        return None
    matches.sort()
    best_canonical = matches[0][2]
    same_brand = [m for m in matches if m[2] == best_canonical]
    # If the canonical name itself appears, prefer reporting inferred_name.
    has_direct = any(not m[4] for m in same_brand)
    return best_canonical, ("inferred_name" if has_direct else "alias")


def _canonical_source_value(raw: str, runtime: dict[str, str]) -> str:
    if not raw or raw.casefold() in _NON_BRAND_VALUES:
        return ""
    canonical = _canonical_for_key(raw, runtime)
    if canonical in _NON_BRAND_VALUES:
        return ""
    return canonical


def infer_brand(row: dict, aliases: dict[str, str] | None = None) -> tuple[str, str]:
    """Infer (canonical_brand, source) using only explicit dictionary evidence.

    source is one of:
      - ``source``: taken from 显式商品品牌 or 商品类别 (agrees with name or name silent)
      - ``inferred_name``: canonical brand name matched inside 商品名称
      - ``alias``: alias key (e.g. 陶华碧 or a runtime alias) matched inside 商品名称
      - ``conflict``: source brand disagrees with clear dictionary evidence in name;
        returns the name-suggested brand for manual review
      - ``unknown``: no reliable brand; canonical name is ""
    """
    runtime = _clean_aliases(aliases)
    row = row or {}

    explicit = _canonical_source_value(_text(row.get('商品品牌') or row.get('显式商品品牌')), runtime)
    cat_value = _canonical_source_value(_text(row.get("商品类别")), runtime)
    source_brand = explicit or cat_value

    name = _text(row.get("商品名称"))
    name_match = _match_name_brand(name, runtime)

    if source_brand and name_match:
        if name_match[0] != source_brand:
            return name_match[0], "conflict"
        return source_brand, "source"
    if source_brand:
        return source_brand, "source"
    if name_match:
        return name_match[0], name_match[1]
    return "", "unknown"


def _match_rules(text_value: str) -> tuple[str, str] | None:
    if not text_value:
        return None
    lowered = text_value.lower()
    for category, subcategory, keywords in CATEGORY_RULES:
        if any(k.lower() in lowered for k in keywords):
            return category, subcategory
    return None


def classify(row: dict) -> tuple[str, str, str]:
    """Return (category, subcategory, source).

    source is ``source_function`` (from 功能类别), ``inferred_name`` (from
    商品名称), or ``default`` (fallback 其他食品/其他).
    """
    row = row or {}
    old_func = _text(row.get("功能类别"))
    name = _text(row.get("商品名称"))

    if old_func:
        if old_func in _FUNCTION_MAP:
            cat, sub = _FUNCTION_MAP[old_func]
            return cat, sub, "source_function"
        matched = _match_rules(old_func)
        if matched is not None:
            return matched[0], matched[1], "source_function"

    matched = _match_rules(name)
    if matched is not None:
        return matched[0], matched[1], "inferred_name"
    return "其他食品", "其他", "default"

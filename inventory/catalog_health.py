"""Review the same signals before import and after corrections, without changing the ledger."""

from __future__ import annotations

from collections import Counter
import json
import re

from .warehouse.common import (
    BizError, _check_keys, _opt_text, _row_to_product, _validate_limit, _validate_offset,
)

LABELS = {
    'brand_conflict': '品牌待确认', 'price_conflict': '参考价冲突', 'invalid_barcode': '条码格式异常',
    'dirty_unit': '单位待确认', 'price_inversion': '一价低于进价', 'below_minimum': '一价低于最低售价',
    'missing_brand': '品牌未归属', 'missing_price': '未填参考价', 'other_category': '品类待确认',
    'missing_barcode': '未填条码', 'missing_spec': '未填规格',
}


def inspect_product(p):
    issues = []

    def add(code, detail):
        issues.append({'type': code, 'label': LABELS[code], 'detail': detail})

    locked = set(json.loads(p.get('manual_fields') or '[]'))
    warnings = json.loads(p.get('catalog_warnings') or '{}')
    for field, detail in warnings.items():
        if field not in locked:
            code = {'brand': 'brand_conflict', 'category': 'other_category', 'barcode': 'invalid_barcode'}
            add(code.get(field, 'price_conflict'), detail)
    if not p.get('brand') or p['brand'] in ('未识别', '其它类'):
        add('missing_brand', '请核实包装上的商标；散装、无品牌商品可留空。')
    if not p.get('category') or p.get('subcategory') in ('其他', '未分类'):
        add('other_category', '未匹配到具体品类，请核对。')
    if not p.get('barcode'):
        if 'barcode' not in warnings or 'barcode' in locked:
            add('missing_barcode', '原表未提供可用条码，可按 SKU 检索。')
    elif not re.fullmatch('[0-9]{8,14}', p['barcode']):
        add('invalid_barcode', '条码不是 8–14 位数字，请核对。')
    if not p.get('spec'):
        add('missing_spec', '未填写包装规格，不推算倍率。')
    if p.get('unit') in ('古', '斤w', '蝶'):
        add('dirty_unit', f'单位“{p["unit"]}”请对照原表核实，不自动换算。')
    buy = p.get('purchase_price_cents') or 0
    one = p.get('sale_price_cents') or 0
    if not (buy or one or p.get('sale_price2_cents')):
        add('missing_price', '进价和两档售价均未填写正数。')
    if 0 < one < buy:
        add('price_inversion', f'销售一价 {one/100:.2f} 元，低于进价 {buy/100:.2f} 元，请核对是否混用了包装单位。')
    if 0 < one < (p.get('min_sale_price_cents') or 0):
        add('below_minimum', '销售一价低于原表最低售价，请核对。')
    return issues


def catalog_health(conn, args):
    _check_keys(args, set(), {'type', 'query', 'limit', 'offset'})
    kind, query = _opt_text(args, 'type', 40), (_opt_text(args, 'query', 200) or '').casefold()
    if kind and kind not in LABELS:
        raise BizError('INVALID_ARGUMENT', '未知体检项目')
    limit, offset = _validate_limit(args) or 50, _validate_offset(args)
    items, counts = [], Counter()
    products = total = 0
    for row in conn.execute('SELECT * FROM products ORDER BY source_row, sku'):
        products += 1
        if query and not any(query in str(row[k] or '').casefold() for k in ('sku', 'name', 'barcode', 'spec', 'brand')):
            continue
        issues = inspect_product(dict(row))
        if not issues:
            continue
        keys = {i['type'] for i in issues}
        counts.update(keys)
        if kind and kind not in keys:
            continue
        if offset <= total < offset + limit:
            items.append(dict(_row_to_product(row), issues=issues))
        total += 1
    return {'products': products, 'items': items, 'total': total,
            'issue_types': [{'type': k, 'label': name, 'count': counts[k]} for k, name in LABELS.items()]}

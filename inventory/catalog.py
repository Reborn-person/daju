"""Legacy product files: a read-only preview and the same decisions inside the write transaction."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from .catalog_rules import BRAND_ALIASES, classify, infer_brand
from .store import utc_now_iso
from .warehouse.common import (
    BizError, MAX_NAME_LEN, MAX_PRICE_CENTS, MAX_REQUEST_ID_LEN, MAX_UNIT_LEN,
    _check_keys, _clean_text, _opt_text,
)

PRICES = {
    'purchase_price_cents': '基本进价', 'min_sale_price_cents': '最低售价',
    'sale_price_cents': '销售一价', 'sale_price2_cents': '销售二价',
}
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_ROWS = 30000


def text(value):
    return '' if value is None else str(value).strip()


def _barcode_token(value):
    return re.sub(r'\.0$', '', text(value))[:64]


def clean_barcode(value):
    token = _barcode_token(value)
    return token if re.fullmatch(r'[0-9]{8,14}', token) else ''


def _cents(value):
    try:
        amount = Decimal(text(value))
        if amount.is_finite() and 0 <= amount <= MAX_PRICE_CENTS // 100:
            return int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except InvalidOperation:
        pass
    return None


def normalize_row(raw, source_file='', *, aliases=None):
    name, spec = text(raw.get('商品名称')), text(raw.get('规格'))
    unit = text(raw.get('单位'))
    barcode = raw.get('助记符') or raw.get('条码') or raw.get('barcode')
    brand, origin = infer_brand(raw, aliases)
    category, subcategory, how = classify(raw)
    # Preserve the original SKU algorithm, even for quarantined barcodes. One code
    # may cover both multiple packages and distinct promotional variants.
    key = '|'.join((_barcode_token(barcode), name, spec, unit))
    return {
        'sku': 'P-' + hashlib.sha1(key.encode()).hexdigest()[:12].upper(),
        'name': name, 'spec': spec, 'unit': unit, 'barcode': clean_barcode(barcode),
        'brand': brand, 'brand_source': origin, 'category': category, 'subcategory': subcategory,
        'source_brand': text(raw.get('商品品牌') or raw.get('商品类别')),
        'source_function': text(raw.get('功能类别')), 'classification_source': f'{origin}|{how}',
        'source_file': source_file, 'source_row': raw.get('_row'),
        **{field: _cents(raw.get(label)) for field, label in PRICES.items()},
    }


def _read_local(path):
    path = Path(path)
    if path.suffix.lower() != '.xls' or str(path).startswith(('\\\\', '//')):
        raise BizError('INVALID_ARGUMENT', '请选择本机的 .xls 商品资料文件。')
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            raise BizError('INVALID_ARGUMENT', '文件不存在或超过 16 MiB，请检查本机路径。')
        with path.open('rb') as src:
            return src.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise BizError('INVALID_ARGUMENT', '无法读取商品资料，请检查本机路径和文件权限。') from exc


def read_xls_rows(path, *, sheet=0):
    """Read values, never macros. Keep original Excel row numbers through blank lines."""
    try:
        import xlrd
    except ImportError as exc:
        raise BizError('IMPORT_UNAVAILABLE', '缺少 xlrd，请先安装项目依赖。') from exc
    data = path if isinstance(path, bytes) else _read_local(path)
    if len(data) > MAX_FILE_BYTES or not data.startswith((b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1', b'\x09\x08')):
        raise BizError('INVALID_WORKBOOK', '请使用 Excel 97–2003（.xls）格式的商品资料。')
    rows, issues = [], []
    try:
        with xlrd.open_workbook(file_contents=data, on_demand=True) as book:
            sh = book.sheet_by_index(sheet)
            if not 1 < sh.nrows <= MAX_ROWS + 1:
                raise BizError('INVALID_WORKBOOK', f'首张工作表需包含 1 至 {MAX_ROWS} 行商品。')
            headers = [text(cell) for cell in sh.row_values(0)]
            if not {'商品名称', '单位'} <= set(headers) or len(set(filter(None, headers))) != sum(map(bool, headers)):
                raise BizError('INVALID_WORKBOOK', '首行须包含“商品名称”和“单位”，表头不能重名。')
            for i in range(1, sh.nrows):
                values = sh.row_values(i)
                if not any(text(v) for v in values):
                    continue
                raw = dict(zip(headers, values))
                raw['_row'] = i + 1
                try:
                    for field, size in (('商品名称', MAX_NAME_LEN), ('单位', MAX_UNIT_LEN)):
                        _clean_text(text(raw[field]), field, size)
                    for field in ('规格', '商品类别', '商品品牌', '功能类别'):
                        _opt_text({field: text(raw.get(field))}, field, 80)
                except BizError as exc:
                    issues.append({'type': '跳过无效行', 'row': i + 1, 'name': text(raw.get('商品名称')),
                                   'sku': '', 'detail': exc.message})
                    continue
                for c, field in enumerate(headers):
                    if field in PRICES.values() and sh.cell_type(i, c) in (xlrd.XL_CELL_ERROR, xlrd.XL_CELL_BOOLEAN, xlrd.XL_CELL_DATE):
                        raw[field] = '无效单元格'
                rows.append(raw)
    except BizError:
        raise
    except Exception as exc:
        raise BizError('INVALID_WORKBOOK', '无法解析工作表，请检查格式、损坏或密码保护。') from exc
    if not rows:
        raise BizError('INVALID_WORKBOOK', '没有可导入的商品，请检查商品名称和单位。', {'issues': issues[:20]})
    return rows, issues


def summarize(rows):
    items = [normalize_row(row) for row in rows]
    return {'rows': len(items), 'unique_sku': len({x['sku'] for x in items}),
            'missing_barcode': sum(not x['barcode'] for x in items),
            **{label: dict(Counter(x[field] or '未识别' for x in items))
               for label, field in [('categories', 'category'), ('subcategories', 'subcategory'), ('brands', 'brand')]}}


def _source(args):
    if ('path' in args) == ('content_base64' in args):
        raise BizError('INVALID_ARGUMENT', '请选择文件或提供本机路径，二者不能同时提供。')
    name = _opt_text(args, 'source_file', 200)
    if 'path' in args:
        path = _clean_text(args['path'], 'path', 1000)
        data = _read_local(path)
        name = name or Path(path).name
    else:
        try:
            encoded = _clean_text(args['content_base64'], 'content_base64', 1048576)
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise BizError('INVALID_ARGUMENT', '文件内容不完整，请重新选择。') from exc
    name = _clean_text(name or '商品资料.xls', 'source_file', 200)
    if '/' in name or '\\' in name or not name.lower().endswith('.xls'):
        raise BizError('INVALID_ARGUMENT', '来源文件名应是 .xls 文件名，不应包含路径。')
    return name, data


def _merge_group(group):
    """Only agree on identical values. Conflicting prices are not inferred from other packages."""
    item = group[0].copy()
    warnings = {}
    if len(group) > 1:
        item['duplicate_rows'] = [x['source_row'] for x in group]
        if len({x['brand'] for x in group if x['brand']}) > 1:
            item.update(brand='', brand_source='conflict')
            warnings['brand'] = '重复行品牌不一致：' + ' / '.join(dict.fromkeys(x['brand'] for x in group))
        if len({x['subcategory'] for x in group}) > 1:
            warnings['category'] = '重复行品类不一致：' + ' / '.join(dict.fromkeys(x['subcategory'] for x in group))
        for field, label in PRICES.items():
            if len({x[field] for x in group}) > 1:
                values = '；'.join(f"第{x['source_row']}行 {x[field] / 100:.2f} 元" if x[field] is not None
                                  else f"第{x['source_row']}行 空值" for x in group)
                warnings[field] = f'{label}冲突：{values}。未自动选价。'
                item[field] = None
    return item, warnings


def _plan(conn, rows, errors, filename, digest):
    from .brands.integration import brand_index, brand_key
    from .catalog_health import inspect_product
    index = brand_index(conn)
    # Use the same dictionary for a new file and a subsequent import. Some legacy
    # brands (e.g. 常润) occur in both explicit and unlabelled rows of the same sheet.
    aliases = {}
    for raw in rows:
        explicit = raw.get('商品品牌') or raw.get('商品类别')
        if explicit:
            name, origin = infer_brand(raw)
            if name and origin == 'source':
                aliases[name] = name
    aliases.update({key: b['name'] for key, b in index.items()})
    existing = {r['sku']: r for r in conn.execute('SELECT * FROM products')}
    groups, problems = defaultdict(list), defaultdict(dict)
    for raw in rows:
        p = normalize_row(raw, filename, aliases=aliases)
        sku = p['sku']
        groups[sku].append(p)
        token = _barcode_token(raw.get('助记符') or raw.get('条码') or raw.get('barcode'))
        if token and not p['barcode']:
            problems[sku]['barcode'] = f'第{p["source_row"]}行原条码“{token}”格式异常，条码留空。'
        for field, label in PRICES.items():
            if text(raw.get(label)) and p[field] is None:
                problems[sku][field] = f'第{p["source_row"]}行{label}“{text(raw[label])[:40]}”无效，未采用。'
    planned, issues = [], list(errors)
    conflicts = 0
    for sku, group in groups.items():
        item, warnings = _merge_group(group)
        old = existing.get(sku)
        if len(group) > 1:
            conflicts += int(bool(warnings))
            issues.append({'row': item['source_row'], 'sku': sku, 'name': item['name'],
                           'type': '重复冲突' if warnings else '相同商品键',
                           'detail': '原表行：' + '、'.join(map(str, item.pop('duplicate_rows'))) + '。' + ' '.join(warnings.values())})
        warnings.update(problems.get(sku, {}))
        if old and (not old['imported_at'] or old['unit'] != item['unit']):
            issues.append({'row': item['source_row'], 'sku': sku, 'name': item['name'], 'type': '保留已有档案',
                           'detail': '同编码已手工建档或基础单位不同，未覆盖。'})
            continue
        locked = set(json.loads(old['manual_fields'])) if old else set()
        if item['brand_source'] == 'conflict':
            warnings.setdefault('brand', f"原表“{item['source_brand']}”与品名提示“{item['brand']}”不一致，需确认。")
            item['brand'] = ''
        if item['brand']:
            brand = index.get(brand_key(item['brand']))
            if brand:
                if brand['active']:
                    item['brand'] = brand['name']
                else:
                    warnings['brand'] = f"品牌“{brand['name']}”已停用，不自动关联。"
                    item['brand'] = ''
        if old:
            for field in [*PRICES, 'brand', 'category', 'subcategory', 'spec', 'name', 'barcode']:
                if field in locked or field in warnings or item[field] in (None, ''):
                    item[field] = old[field]
                    if field == 'brand':
                        item['brand_source'] = old['brand_source']
                    if field in locked:
                        warnings.pop(field, None)
            if 'category' in locked:
                item['subcategory'] = old['subcategory']
        item['catalog_warnings'] = json.dumps(warnings, ensure_ascii=False)
        item['catalog_revision'] = old['catalog_revision'] if old else 0
        grouped = defaultdict(list)
        for issue in inspect_product(item):
            grouped[issue['label']].append(issue['detail'])
        for label, details in grouped.items():
            issues.append({'row': item['source_row'], 'sku': sku, 'name': item['name'],
                           'type': label, 'detail': ' '.join(details)})
        planned.append(item)
    ref = hashlib.sha256(json.dumps([digest, filename, planned, index], ensure_ascii=False,
                                    sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    brands = Counter(i['brand'] for i in planned if i['brand'])
    new = sum(not i['catalog_revision'] for i in planned)
    report = {
        'source_file': filename, 'rows': len(rows) + len(errors), 'would_import': len(planned),
        'would_insert': new, 'would_update': len(planned) - new, 'inserted': 0, 'updated': 0,
        'skipped': len(rows) + len(errors) - len(planned), 'duplicates': len(rows) - len(groups),
        'conflicts': conflicts, 'brand_count': len(brands), 'unassigned': len(planned) - sum(brands.values()),
        'categories': dict(Counter(p['category'] for p in planned)), 'brands': dict(brands.most_common()),
        'issue_counts': dict(Counter(i['type'] for i in issues)),
        'issues': sorted(issues, key=lambda i: i['type'] not in ('重复冲突', '相同商品键', '跳过无效行', '保留已有档案')),
        'preview': [{k: v for k, v in p.items() if k != 'catalog_warnings'} for p in planned[:20]],
        'preview_ref': ref,
    }
    return planned, report


def _apply(conn, planned):
    from .brands.integration import brand_key, ensure_brand
    now, cache = utc_now_iso(), {}
    extra = defaultdict(list)
    for alias, name in BRAND_ALIASES.items():
        if alias != name:
            extra[name].append(alias)
    for p in planned:
        brand_id = None
        if p['brand']:
            key = brand_key(p['brand'])
            if key not in cache:
                cache[key] = ensure_brand(conn, p['brand'], aliases=extra.get(p['brand'], ()))
            brand = cache[key]
            p['brand'], brand_id = brand['name'], brand['id']
        revision = p.pop('catalog_revision')
        p.update(brand_id=brand_id, updated_at=now, imported_at=now)
        # Only internally constructed metadata keys enter SQL. Never replace a product:
        # balances, historical documents, manual locks and low-stock settings survive.
        if revision:
            fields = [k for k in p if k not in ('sku', 'unit')]
            sets = ','.join(f'{k}=?' for k in fields)
            conn.execute(f'UPDATE products SET {sets},catalog_revision=catalog_revision+1 WHERE sku=?',
                         [p[k] for k in fields] + [p['sku']])
        else:
            p['created_at'] = now
            cols = ','.join(p)
            conn.execute(f'INSERT INTO products ({cols}) VALUES ({",".join("?" for _ in p)})', tuple(p.values()))


def import_action(service, args, source, *, preview):
    if source not in ('web', 'demo'):
        raise BizError('MODE_FORBIDDEN', '仅允许本机操作员导入商品资料。')
    _check_keys(args, set(), {'path', 'source_file', 'content_base64', 'preview_ref', 'request_id'})
    filename, data = _source(args)
    digest = hashlib.sha256(data).hexdigest()
    token = _opt_text(args, 'preview_ref', 64)
    if preview:
        rows, errors = read_xls_rows(data)
        with service.store.read() as conn:
            _, report = _plan(conn, rows, errors, filename, digest)
        return {'ok': True, 'dry_run': True, 'data': dict(report, dry_run=True)}

    def commit(conn):
        rows, errors = read_xls_rows(data)
        planned, report = _plan(conn, rows, errors, filename, digest)
        if token is not None and report['preview_ref'] != token:
            raise BizError('PREVIEW_CHANGED', '文件、品牌或商品档案已有变化，请重新预览后确认。')
        _apply(conn, planned)
        report.update(dry_run=False, inserted=report['would_insert'], updated=report['would_update'])
        return report

    if 'request_id' in args:
        request_id = _clean_text(args['request_id'], 'request_id', MAX_REQUEST_ID_LEN)
        params = {'content_sha256': digest, 'source_file': filename, 'preview_ref': token}
        return service._write_op('import_catalog', request_id, params, source, False, commit)
    # Keep the original local Python API. HTTP requires both preview_ref and request_id.
    with service.store.write() as conn:
        return {'ok': True, 'data': commit(conn)}


def import_catalog_file(service, path, *, source_file=None, dry_run=False):
    args = {'path': str(path), 'source_file': source_file}
    return import_action(service, args, 'web', preview=dry_run)['data']

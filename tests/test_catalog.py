import base64
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from inventory.catalog import normalize_row
from inventory.service import InventoryService
from server import create_server
try:
    from http_auth import setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import setup_admin


class CatalogImportTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = Path(root.name) / 'catalog.db'
        self.service = InventoryService(self.db)
        self.sample = {'助记符': '0012345678901', '商品类别': '海天', '功能类别': '',
                       '商品名称': '715g海天金标蚝油（无售后）', '规格': '1*12', '单位': '件',
                       '基本进价': 81.0, '最低售价': 66, '销售一价': 100.0, '销售二价': 92.0, '_row': 2}
        self.rows = [self.sample]
        self.path = Path(root.name) / 'test.XLS'
        self.path.write_bytes(b'v1')
        self.args = {'path': str(self.path)}

    def parse_fixture(self):
        # Only replace the BIFF reader; all preview, decisions and SQL are real.
        return patch('inventory.catalog.read_xls_rows', return_value=(self.rows, []))

    def call(self, action, **kwargs):
        res = self.service.execute(action, kwargs)
        self.assertTrue(res['ok'], res.get('error'))
        return res['data']

    def test_normalize_and_filters(self):
        item = normalize_row(self.sample, '资料2024.XLS')
        self.assertEqual(item['barcode'], '0012345678901')
        self.assertEqual((item['brand'], item['category'], item['subcategory']), ('海天', '调味品', '蚝油调味汁'))
        self.assertEqual(item['purchase_price_cents'], 8100)
        self.assertEqual(item['min_sale_price_cents'], 6600)
        self.assertEqual(normalize_row({'基本进价': '1.005'})['purchase_price_cents'], 101)

    def test_preview_changes_replay_and_preserve_inventory(self):
        self.rows.append(dict(self.sample, 单位='支', 销售一价=8.33, _row=3))
        with self.parse_fixture():
            dry = self.service.execute('import_catalog', self.args, dry_run=True)
            self.assertEqual(dry['data']['would_import'], 2)
            self.assertEqual(self.call('list_products')['total'], 0)
            self.assertEqual(self.call('list_brands')['total'], 0)
            params = dict(self.args, request_id='do', preview_ref=dry['data']['preview_ref'])
            self.path.write_bytes(b'v2')
            self.assertEqual(self.service.execute('import_catalog', params)['error']['code'], 'PREVIEW_CHANGED')
            self.assertEqual(self.call('list_products')['total'], 0)
            self.path.write_bytes(b'v1')
            first = self.call('import_catalog', **params)
            self.assertEqual(first['inserted'], 2)
            self.assertTrue(self.service.execute('import_catalog', params)['replayed'])
            found = self.call('list_products', category='调味品', barcode='0012345678901')
            self.assertEqual(found['total'], 2)
            self.assertEqual({r['unit'] for r in found['items']}, {'件', '支'})
            self.assertEqual(self.call('list_products', limit=1, offset=1)['items'][0], found['items'][1])
            line = found['items'][0]
            doc = self.call('purchase', sku=line['sku'], unit=line['unit'], quantity=2, unit_price_cents=7200, request_id='pur')
            old_quote = self.call('preview_catalog_import', **self.args)['preview_ref']
            self.call('save_catalog_product', sku=line['sku'], expected_revision=line['catalog_revision'],
                      brand_id=None, barcode='9876543212345', sale_price_cents=123, name='手工核对', request_id='fix')
            stale = self.service.execute('import_catalog', dict(self.args, request_id='stale', preview_ref=old_quote))
            self.assertEqual(stale['error']['code'], 'PREVIEW_CHANGED')
            self.assertEqual(self.call('import_catalog', **self.args)['updated'], 2)
            p = self.call('list_products', sku=line['sku'])['items'][0]
            self.assertEqual((p['stock'],p['sale_price_cents'],p['name'],p['barcode']), (2,123,'手工核对','9876543212345'))
            self.assertIsNone(p['brand_id'])
            self.assertEqual(self.call('get_document', id=doc['id'])['lines'][0]['name'], line['name'])
            self.assertEqual(len(self.call('list_movements')['items']), 1)

    def test_duplicate_review_and_manual_correction(self):
        self.rows.extend([dict(self.sample, _row=4, 基本进价=70, 销售一价=96),
                          dict(self.sample, 商品名称='250g广中皇腐乳', 助记符='】', 单位='古', _row=7)])
        with self.parse_fixture():
            result = self.call('import_catalog', **self.args)
            self.assertEqual((result['inserted'],result['duplicates'],result['conflicts']), (2,1,1))
            price = self.call('catalog_health', type='price_conflict')['items'][0]
            self.assertIsNone(price['sale_price_cents'])
            self.assertIsNone(price['purchase_price_cents'])
            self.assertIn('第4行', str(price['issues']))
            other = self.call('catalog_health', type='brand_conflict')['items'][0]
            self.assertFalse(other['brand_id'])
            self.assertFalse(other['barcode'])
            self.assertEqual(other['unit'], '古')
            self.assertEqual(self.call('list_products', unassigned_brand=True)['total'], 1)
            self.call('save_catalog_product', sku=price['sku'], expected_revision=price['catalog_revision'],
                      sale_price_cents=9800, purchase_price_cents=8100, request_id='pfix')
            self.call('import_catalog', **self.args)
            self.assertEqual(self.call('catalog_health', type='price_conflict')['total'], 0)
            self.assertEqual(self.call('get_stock',sku=price['sku'])['sale_price_cents'], 9800)

    def test_alias_rename_and_inactive(self):
        self.sample.update(商品类别='', 商品名称='500g品牌旧名酱油')
        brand = self.call('save_brand', name='品牌旧名', request_id='b')['brand']
        self.call('save_brand', id=brand['id'], name='新商标', request_id='b2', expected_revision=1)
        with self.parse_fixture():
            self.call('import_catalog', **self.args)
            self.assertEqual(self.call('list_products', brand_id=brand['id'])['items'][0]['brand'], '新商标')
            self.call('save_brand', id=brand['id'], active=False, expected_revision=2, request_id='stop')
            self.rows.append(dict(self.sample, 单位='瓶', _row=3))
            self.call('import_catalog', **self.args)
            self.assertEqual(self.call('list_products', unassigned_brand=True)['total'], 1)
            self.assertEqual(self.call('list_brands', active=True)['total'], 0)

    def test_invalid_upload_does_not_touch_ledger(self):
        for data in ({}, {'path': 'bad.txt'}, self.args, {'content_base64': '!!!'},
                     {'content_base64': 'AA==', 'path': self.args['path']}):
            res = self.service.execute('preview_catalog_import', data)
            self.assertIn(res['error']['code'], {'INVALID_ARGUMENT', 'INVALID_WORKBOOK'})
        self.assertEqual(self.call('list_products')['total'], 0)

    def test_web_requires_preview_and_retry_is_idempotent(self):
        server = create_server(self.db, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/api/action'
        cookie = setup_admin(f'http://127.0.0.1:{server.server_port}')
        def web(name, args):
            data = json.dumps({'name':name, 'args':args}).encode()
            try:
                response = urlopen(Request(url, data=data, headers={'Content-Type':'application/json', 'Cookie': cookie}), timeout=8)
            except HTTPError as e:
                response = e
            with response:
                return json.load(response)
        args = {'source_file':'本地.xls','content_base64':base64.b64encode(b'data').decode()}
        with self.parse_fixture():
            self.assertEqual(web('import_catalog',args)['error']['code'],'PREVIEW_REQUIRED')
            pre = web('preview_catalog_import',args)
            self.assertTrue(pre['dry_run'])
            args.update(request_id='import',preview_ref=pre['data']['preview_ref'])
            self.assertEqual(web('import_catalog',args)['data']['inserted'],1)
            self.assertTrue(web('import_catalog',args)['replayed'])
            self.assertEqual(web('list_brands',{})['data']['items'][0]['product_count'],1)


if __name__ == '__main__':
    unittest.main()

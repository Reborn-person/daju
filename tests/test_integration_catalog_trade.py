"""Real host extensions, without injected price rules or any non-temporary ledger."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ai.tools import TOOL_SPECS
from server import create_server
try:
    from http_auth import setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import setup_admin


class CatalogTradeIntegration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.http = create_server(Path(temp.name) / 'book.db', port=0)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.http.server_port}'
        self.cookie = setup_admin(self.base)
        self.service = self.http.app.service
        self.do('create_product', sku='W500', name='瓶装水', unit='瓶', brand='水源', request_id='water')
        self.customer = self.do('save_partner', code='0001', name='青禾便利店', kind='customer', request_id='c')['id']
        self.do('save_product_unit', sku='W500', unit='箱', unit_factor=24, request_id='unit')

    def do(self, action, /, error=None, **args):
        request = Request(self.base + '/api/action', data=json.dumps({'name':action, 'args':args}).encode(),
                          headers={'Content-Type':'application/json', 'Cookie': self.cookie})
        try:
            response = urlopen(request, timeout=8)
        except HTTPError as e:
            response = e
        with response:
            res = json.load(response)
        if error:
            self.assertEqual(res.get('error', {}).get('code'), error, res)
            return res['error']
        self.assertTrue(res['ok'],res)
        return res['data']

    def price(self, code, amount, threshold=1, unit='瓶', kind='standard'):
        args = {'kind':kind, 'code':code, 'name':code, 'request_id':code,
                'rules':[{'sku':'W500', 'unit':unit, 'unit_price_cents':amount, 'min_base_quantity':threshold}]}
        if kind != 'standard':
            args['partner_id'] = self.customer
        if kind == 'special':
            args.update({'reason':'活动', 'valid_to':'2099-01-01'})
        saved = self.do('save_price_list', **args)
        if kind == 'special':
            for action in ('submit','approve'):
                saved = self.do('review_special_price', id=saved['id'], expected_revision=saved['revision'],
                                action=action, approver='人工审核', request_id=code+action)
        return saved

    def quote(self, qty=1, unit='瓶'):
        return self.do('resolve_price', sku='W500', unit=unit, quantity=qty, partner_id=self.customer)

    def test_discovery_tier_priority_and_special_conflict(self):
        with urlopen(Request(self.base + '/api/state', headers={'Cookie': self.cookie})) as response:
            state = json.load(response)['data']
        self.assertTrue({'brands','trade','warehouse'} <= set(state['modules']))
        self.assertIn('save_price_batch',state['module_actions'])
        self.assertTrue({'list_brands','list_partners','resolve_price'} <= TOOL_SPECS.keys())
        self.assertFalse({'save_price_batch','import_catalog','save_brand','review_special_price'} & TOOL_SPECS.keys())
        self.price('bottle', 280, 24, kind='customer')
        self.price('case', 6500, 1, '箱', kind='customer')
        self.assertEqual(self.quote(1, '箱')['unit_price_cents'],6500)
        high = self.price('bulk', 210, 10, kind='special')
        low = self.price('retail', 230, 1, kind='special')
        self.assertEqual(self.quote(10)['unit_price_cents'],210)
        self.assertEqual(self.quote(9)['unit_price_cents'],230)
        with self.service.store.write() as conn:
            conn.execute('UPDATE trade_price_rules SET min_base_quantity=10 WHERE list_id=?',(low['id'],))
        self.do('resolve_price', sku='W500', unit='瓶', quantity=10, partner_id=self.customer, error='PRICE_CONFLICT')
        self.assertEqual(high['status'],'approved')

    def test_atomic_price_batch_stale_quote_and_legacy_snapshot(self):
        first = self.price('A', 300)
        second = self.price('B', 285, 20)
        quote = self.quote()
        self.do('purchase', sku='W500', unit='箱', quantity=2, unit_price_cents=4800, request_id='in')
        order = {'partner_id':self.customer, 'request_id':'sell', 'lines':[
            {'sku':'W500','quantity':1,'unit':'瓶','price_mode':'auto','quote_ref':quote['quote_ref']}]}
        old = self.do('sale', **order)
        items=[{'id':p['id'],'expected_revision':p['revision'],'rules':[dict(p['rules'][0],unit_price_cents=n)]}
               for p,n in ((first,299),(second,279))]
        items[1]['expected_revision']=999
        self.do('save_price_batch', request_id='batch',items=items,error='REVISION_CONFLICT')
        self.assertEqual(self.quote()['quote_ref'],quote['quote_ref'])
        items[1]['expected_revision']=second['revision']
        self.do('save_price_batch',request_id='batch',items=items)
        self.do('save_price_batch',request_id='batch',items=items)
        self.assertEqual([self.quote(n)['unit_price_cents'] for n in (1,20)],[299,279])
        self.assertEqual(self.do('sale',**order)['id'],old['id'])
        self.do('sale',**dict(order,request_id='fresh'),error='PRICE_CHANGED')
        fresh = self.quote()
        self.do('save_price_list',id=first['id'],active=False,expected_revision=2,request_id='stop')
        order['lines'][0]['quote_ref']=fresh['quote_ref']
        self.do('sale',**dict(order,request_id='withdrawn'),error='PRICE_CHANGED')
        self.do('save_partner', id=self.customer, name='新店名', expected_revision=1, request_id='rename')
        self.do('save_catalog_product',sku='W500',name='新水名',expected_revision=1,request_id='rename-product')
        history = self.do('get_document',id=old['id'])
        self.assertEqual((history['partner'],history['lines'][0]['name'],history['total_cents']),('青禾便利店','瓶装水',300))
        self.assertEqual(self.do('get_stock',sku='W500')['stock'],47)
        with self.service.store.read() as conn:
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertFalse(conn.execute('PRAGMA foreign_key_check').fetchall())

    def test_unit_fallback_below_exact_tier_and_text_quote_binding(self):
        self.do('save_price_list', kind='standard',code='S',name='标准',request_id='s',rules=[
            {'sku':'W500','unit':'瓶','unit_price_cents':300},
            {'sku':'W500','unit':'箱','unit_price_cents':6900,'min_base_quantity':48}])
        self.assertEqual(self.quote(1,'箱')['unit_price_cents'],7200)
        self.assertEqual(self.quote(2,'箱')['unit_price_cents'],6900)
        q = self.do('resolve_price',sku='W500',unit='瓶',quantity=1,partner='散客甲')
        self.do('sale',sku='W500',unit='瓶',quantity=1,price_mode='auto',quote_ref=q['quote_ref'],
                partner='散客乙',request_id='attempt',error='PRICE_CHANGED')

"""Cross-check the real warehouse service, HTTP and MCP against disposable SQLite files."""

import asyncio
import json
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from urllib.request import Request, urlopen

from inventory.service import InventoryService
from server import create_server
try:
    from http_auth import setup_admin
except ImportError:  # 以 tests.xxx 模块方式运行时
    from tests.http_auth import setup_admin

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def local_http(db):
    with create_server(db, port=0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join(5)


class WarehouseIntegration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / '隔离库存.sqlite3'
        self.service = InventoryService(self.db)
        self.ok('create_product', sku='W500', name='瓶装水 500mL', unit='瓶', request_id='w')
        for letter in 'AB':
            wh = 'WH-' + letter
            self.ok('save_warehouse', code=wh, name=letter + '仓', request_id=wh)
            self.ok('save_location', warehouse_id=wh, location={
                'id': letter + '-01', 'code': letter + '-01', 'object_type': 'bin',
                'x': 2000, 'y': 2000, 'capacity': 150, 'capacity_unit': '瓶',
            }, expected_revision=1, request_id='bin-' + letter)
        self.purchase = self.ok('purchase', warehouse_id='WH-A', location_id='A-01', sku='W500',
                                quantity=120, unit='瓶', unit_price_cents=200, request_id='buy')
        self.move = dict(request_id='move-001', lines=[dict(
            sku='W500', unit='瓶', quantity=48, from_warehouse_id='WH-A', from_location_id='A-01',
            to_warehouse_id='WH-B', to_location_id='B-01')])

    def ok(self, name, /, **args):
        response = self.service.execute(name, args)
        self.assertTrue(response['ok'], response)
        return response['data']

    def refuse(self, code, name, **args):
        response = self.service.execute(name, args)
        self.assertEqual(response.get('error', {}).get('code'), code, response)

    def test_same_return_cannot_refund_one_line_twice(self):
        self.ok('purchase', sku='W500', unit='瓶', quantity=20, unit_price_cents=200,
                warehouse_id='WH-A', location_id='A-01', request_id='extra')
        self.refuse('RETURN_EXCEEDS_ORIGINAL', 'return_goods', kind='purchase_return',
                    ref_document_id=self.purchase['id'], request_id='bad-refund',
                    lines=[{'ref_line_no': 1, 'quantity': 80}, {'ref_line_no': 1, 'quantity': 50}])
        self.assertEqual(self.ok('get_stock', sku='W500')['stock'], 140)
        self.assertEqual(len(self.ok('list_movements')['items']), 2)
        self.assertEqual(len(self.ok('list_documents', offset=1)['items']), 1)

    def test_unversioned_count_and_hidden_inventory_are_rejected(self):
        self.refuse('INVALID_ARGUMENT', 'stocktake', warehouse_id='WH-A', request_id='count',
                    lines=[dict(sku='W500', location_id='A-01', counted_quantity=0)])
        for code, change in [('LOCATION_NOT_EMPTY', {'active': False}),
                             ('LOCATION_NOT_EMPTY', {'object_type': 'aisle'}),
                             ('INVALID_ARGUMENT', {'qty_base': 0}), ('INVALID_ARGUMENT', {'width': 0})]:
            self.refuse(code, 'save_warehouse_layout', warehouse_id='WH-A', expected_revision=2,
                        request_id='layout', upserts=[{'id': 'A-01', **change}])
        data = self.ok('get_warehouse_map', warehouse_id='WH-A')
        self.assertEqual(data['layout_revision'], 2)
        self.assertEqual(data['stocks'][0]['qty_base'], 120)

    def test_multi_line_sale_rollback_and_original_line_selection(self):
        row = dict(sku='W500', unit='瓶', unit_price_cents=240, location_id='A-01')
        self.refuse('INSUFFICIENT_STOCK', 'sale', warehouse_id='WH-A', request_id='sell',
                    lines=[dict(row, quantity=10), dict(row, quantity=111)])
        self.assertEqual(self.ok('get_stock', sku='W500')['stock'], 120)
        doc = self.ok('sale', warehouse_id='WH-A', request_id='sell',
                      lines=[dict(row, quantity=4), dict(row, quantity=6)])
        self.assertEqual(doc['total_cents'], 2400)
        self.assertNotIn('sku', doc)
        self.refuse('INVALID_ARGUMENT', 'return_goods', kind='sale_return', ref_document_id=doc['id'],
                    request_id='refund', lines=[{'quantity': 1}])
        self.assertEqual(self.ok('return_goods', kind='sale_return', ref_document_id=doc['id'],
                                 request_id='refund', lines=[{'ref_line_no': 2, 'quantity': 2}])['total_cents'], 480)

    def test_official_stdio_client_and_web_share_ledger(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def exercise(mode):
            params = StdioServerParameters(command=sys.executable, cwd=str(self.db.parent), args=[
                '-B', '-X', 'utf8', str(ROOT / 'mcp_entry.py'), '--db', str(self.db), '--mode', mode])
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    names = {t.name for t in (await client.list_tools()).tools}
                    self.assertTrue({'get_warehouse_map', 'transfer_stock', 'stocktake', 'return_goods'} <= names)
                    self.assertNotIn('save_warehouse_layout', names)
                    result = await client.call_tool('transfer_stock', self.move)
                    body = result.structuredContent
                    self.assertEqual(json.loads(result.content[0].text), body)
                    if mode == 'read':
                        self.assertTrue(result.isError)
                        self.assertEqual(body['error']['code'], 'MODE_FORBIDDEN')
                    elif mode == 'preview':
                        self.assertTrue(body['dry_run'])
                    else:
                        self.assertFalse(result.isError, body)
                        replay = await client.call_tool('transfer_stock', self.move)
                        self.assertTrue(replay.structuredContent['replayed'])
                        self.assertEqual(replay.structuredContent['data']['id'], body['data']['id'])
                        return body['data']['id']

        with local_http(self.db) as base:
            cookie = setup_admin(base)

            def web(path, payload=None):
                req = Request(base + path, data=json.dumps(payload).encode() if payload else None,
                              headers={'Content-Type': 'application/json', 'Cookie': cookie})
                with urlopen(req, timeout=5) as response:
                    return json.load(response)['data']

            for mode in ['read', 'preview', 'write']:
                transfer_id = asyncio.run(asyncio.wait_for(exercise(mode), timeout=45))
                result = web('/api/warehouse/state?warehouse_id=WH-A')
                self.assertEqual(result['stocks'][0]['qty_base'], 72 if mode == 'write' else 120)
            self.assertEqual(self.ok('list_documents', warehouse_id='WH-B')['items'][0]['id'], transfer_id)
            movements = self.ok('list_warehouse_movements', document_id=transfer_id)['items']
            self.assertEqual(sorted(m['delta'] for m in movements), [-48, 48])
            self.assertEqual({m['location_code'] for m in movements}, {'A-01', 'B-01'})
            doc = web('/api/action', {'name': 'sale', 'args': {'warehouse_id': 'WH-B', 'request_id': 'sell',
                'lines': [{'sku': 'W500', 'unit': '瓶', 'location_id': 'B-01', 'quantity': 10, 'unit_price_cents': 240}]}})
            self.assertEqual(doc['total_cents'], 2400)
            self.assertEqual(doc['source'], 'web')
            self.assertIn('warehouse', web('/api/state')['modules'])
            self.assertEqual(web('/api/state')['products'][0]['stock'], 110)
            self.service = InventoryService(self.db)
            self.assertEqual(self.ok('get_stock', sku='W500', warehouse_id='WH-B')['stock'], 38)
            print(f'临时账本 {transfer_id}：A 120→72，B 0→48→38，总库存 110，销售 ¥24.00')

"""Offline import contract tests; all statements are synthetic and kept in memory."""
import csv
import io
import json
import secrets
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, FastAPI, Header, HTTPException

from helper import bill_import as bills
from helper.operations import Cashbook, CashbookError, Entry, EntryVoid
from helper.store import Store

SITE = 'https://east.example.test'
ZONE = ZoneInfo('Asia/Shanghai')
TIME = '2026-11-02 05:30:00'
PRIVATE = 'private-fake-contact'
A = ['交易分类', '交易时间', '交易订单号', '交易状态', '金额', '收/支', '交易对方', '备注']
W = ['交易时间', '交易类型', '交易对方', '商品', '收/支', '金额(元)', '支付方式', '当前状态', '交易单号', '商户单号', '备注']
O = ['订单编号', '订单状态', '订单类型', '商品名称', '商品规格', '商品属性', '商品数量', '加料', '商品金额（元）',
     '下单时间', '订单支付时间', '外送信息', '订单来源', '订单必填信息', '备注']


def alipay(trade='TRADE-A', amount='10.50', status='交易成功', direction='收入'):
    return ['餐饮美食', TIME, trade, status, amount, direction, PRIVATE, '中文,\n备注']


def wechat(trade='TRADE-W', status='支付成功', kind='商户消费', amount='¥12.14'):
    return [TIME, kind, PRIVATE, '品名', '支出', amount, '零钱', status, trade, 'm-a', '/']


def order(trade='ORD-PRIVATE', *, qty='1', amount='8.10', status='已完成', kind='自提'):
    return [trade, status, kind, PRIVATE, '', '', qty, '', amount, TIME, TIME, PRIVATE, '支付宝', PRIVATE, '']


def csvfile(rows, delimiter=',', encoding='utf-8-sig'):
    buf = io.StringIO(newline='')
    csv.writer(buf, delimiter=delimiter).writerows(rows)
    return buf.getvalue().encode(encoding)


def workbook(rows, *, numeric=False, date1904=False):
    out = io.BytesIO()
    ns = bills.SS[1:-1]
    shared = []
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('xl/workbook.xml', f'<workbook xmlns="{ns}" xmlns:r="{bills.REL}">'
                   f'<workbookPr date1904="{int(date1904)}"/><sheets><sheet name="明细" r:id="r1"/></sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="{bills.PKG[1:-1]}"><Relationship Id="r1" '
                   f'Type="{bills.REL}/worksheet" Target="/xl/worksheets/sheet1.xml"/></Relationships>')
        sheet = []
        for i, row in enumerate(rows, 1):
            cells = []
            for j, value in enumerate(row):
                if value == '':
                    continue
                ref = f'{chr(65 + j)}{i}'
                if numeric and isinstance(value, (int, float)):
                    cells.append(f'<c r="{ref}"><v>{value}</v></c>')
                elif i % 2:
                    shared.append(value)
                    cells.append(f'<c r="{ref}" t="s"><v>{len(shared)-1}</v></c>')
                else:
                    cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
            sheet.append(f'<row r="{i}">{"".join(cells)}</row>')
        z.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{ns}"><sheetData>{"".join(sheet)}</sheetData></worksheet>')
        strings = ''.join(f'<si><t>{escape(s)}</t></si>' for s in shared)
        z.writestr('xl/sharedStrings.xml', f'<sst xmlns="{ns}">{strings}</sst>')
    return out.getvalue()


def parsed(data, zone=ZONE):
    kind, records = bills.parse_bill(data, SITE, zone)
    return kind, [row.project('opaque') for row in records]


class Parsing(unittest.TestCase):
    def test_statement_dialects_preamble_totals_quotes_and_chinese_encodings(self):
        for encoding, delimiter in [('utf-8-sig', ','), ('gb18030', ','), ('utf-16', '\t'), ('gbk', '\t')]:
            with self.subTest(encoding=encoding, delimiter=delimiter):
                kind, rows = parsed(csvfile([['支付宝交易明细'], [], A, alipay(), alipay(), ['-----'], ['共1笔记录']], delimiter, encoding))
                self.assertEqual(kind, 'alipay')
                self.assertEqual(rows, [dict(key='opaque', date='2026-11-02', paid_time='05:30', direction='income', amount='10.50',
                                             category='other_income', state='ready', reason='')])
        row = parsed(csvfile([W, wechat('`1234567890123456789\t')]), ZoneInfo('UTC'))[1][0]
        self.assertEqual((row['date'], row['paid_time']), ('2026-11-01', '21:30'))

    def test_wechat_xlsx_and_csv_have_identical_scoped_transaction_keys(self):
        rows = [W, wechat()]
        f1, r1 = bills.parse_bill(csvfile(rows), SITE, ZONE)
        f2, r2 = bills.parse_bill(workbook(rows), SITE, ZONE)
        self.assertEqual((f1, r1), (f2, r2))
        self.assertEqual((f1, r1[0].direction, r1[0].amount), ('wechat', 'expense', 1214))
        self.assertNotEqual(r1[0].digest, bills.parse_bill(csvfile(rows), SITE + '/west', ZONE)[1][0].digest)

    def test_refunds_pending_and_non_cash_never_become_payments(self):
        rows = [W, wechat(), wechat('R1', kind='商户消费-退款'), wechat('R2', status='已全额退款'), wechat('P1', status='待收款')]
        self.assertEqual([r['state'] for r in parsed(csvfile(rows))[1]], ['ready', 'skipped', 'skipped', 'skipped'])
        rows = [A + ['币种'], alipay(direction='不计收支') + ['CNY'], alipay('AB', amount='1.005') + ['CNY'],
                alipay('AC') + ['USD'], alipay('AD') + ['人民币'], alipay('AE', amount='−12.01') + ['CNY']]
        self.assertEqual([r['state'] for r in parsed(csvfile(rows))[1]], ['skipped', 'skipped', 'skipped', 'ready', 'skipped'])

    def test_conflicting_rows_never_become_multiple_receipts(self):
        self.assertEqual([r['state'] for r in parsed(csvfile([A, alipay(), alipay(amount='15')]))[1]], ['skipped'])
        self.assertEqual([r['state'] for r in parsed(workbook([O, order(), order(status='已退款'), order()]))[1]], ['skipped'])
        self.assertEqual(parsed(workbook([O, order(kind='退款')]))[1][0]['state'], 'skipped')

    def test_ordering_assistant_groups_completed_lines_at_unit_price_times_quantity(self):
        kind, rows = parsed(workbook([O, order(status='待支付'), order(qty='3'), order(amount='2.10'), order(status='已取消'),
                                      order('Q2', qty='3'), order('Q3', qty=''), order('Q4', status='待支付')]))
        self.assertEqual(kind, 'ordering_assistant')
        self.assertEqual([(r['state'], r['amount']) for r in rows], [('ready', '26.40'), ('ready', '24.30'), ('skipped', None), ('skipped', None)])
        for text in ('ORD-PRIVATE', PRIVATE):
            self.assertNotIn(text, json.dumps(rows))

    def test_reused_merchant_numbers_and_changed_payment_time(self):
        a = order('001')
        b = order('001'); b[9] = b[10] = '2026-11-03 08:00:00'
        changed = a.copy(); changed[10] = '2026-11-02 07:45:00'
        refund = a.copy(); refund[1] = '已退款'; refund[10] = ''
        _, entries = bills.parse_bill(workbook([O, a, b]), SITE, ZONE)
        self.assertEqual(len({e.digest for e in entries}), 2)
        self.assertEqual(entries[0].digest, bills.parse_bill(workbook([O, changed]), SITE, ZONE)[1][0].digest)
        for row in (changed, refund):
            self.assertEqual([r['state'] for r in parsed(workbook([O, a, row, b]))[1]], ['skipped', 'ready'])

    def test_xlsx_date_systems_and_lossy_numeric_identifiers(self):
        for offset, mode in ((0, False), (1462, True)):
            row = wechat(); row[0] = 46328.25 - offset
            parsed_row = parsed(workbook([W, row], numeric=True, date1904=mode))[1][0]
            self.assertEqual((parsed_row['date'], parsed_row['paid_time']), ('2026-11-02', '06:00'))
            row[0] = 46328 - offset
            self.assertIsNone(parsed(workbook([W, row], numeric=True, date1904=mode))[1][0]['paid_time'])
        row = order(123456789012345678)
        with self.assertRaisesRegex(CashbookError, '截断'):
            parsed(workbook([O, row], numeric=True))
        with self.assertRaises(CashbookError):
            parsed(workbook([O, order(), order('')]))

    def test_malformed_unknown_and_oversized_data_fail_with_fixed_messages(self):
        for data in (b'PKbroken', b'not a statement', csvfile([A + [A[0]], alipay()]), csvfile([O, order()]),
                     csvfile([A, alipay(), A, alipay('B')]), csvfile([A, alipay() + ['unexpected secret']])):
            with self.subTest(size=len(data)), self.assertRaisesRegex(CashbookError, bills.INVALID):
                parsed(data)
        with patch.object(bills, 'MAX_ROWS', 1), self.assertRaises(CashbookError) as size:
            parsed(csvfile([A, alipay(), alipay('B')]))
        self.assertEqual(size.exception.status, 413)
        with patch.object(bills, 'MAX_UNPACKED', 200), self.assertRaises(CashbookError) as size:
            parsed(workbook([W, wechat()]))
        self.assertEqual(size.exception.status, 413)


class FullBatch(unittest.TestCase):
    def test_real_middleware_accepts_full_batch_of_explicit_choices(self):
        from fastapi.testclient import TestClient
        from helper.app import create_app
        from helper.config import Config

        with tempfile.TemporaryDirectory() as temp:
            cfg = Config(sub2api_url=SITE, sub2api_admin_key='', admin_token=secrets.token_urlsafe(32), db_path=temp + '/state.db')
            headers = {'authorization': 'Bearer ' + cfg.admin_token}
            app = create_app(cfg, background=False)
            with TestClient(app) as client:
                root = '/_helper/api/admin/operations/import/'
                data = workbook([O, *(order(f'ORD-{n}') for n in range(2000))])
                response = client.post(root + 'preview', content=data, headers={**headers, 'content-type': 'application/octet-stream'})
                self.assertEqual(response.status_code, 200, response.text[:300])
                preview = response.json()
                body = {'preview_id': preview['preview_id'], 'rows': [{'key': row['key'], 'amount': '8.10'} for row in preview['rows']]}
                self.assertGreater(len(json.dumps(body, separators=(',', ':'))), 65536)
                response = client.post(root + 'confirm', json=body, headers=headers)
                self.assertEqual(response.json(), {'imported': 2000})
                view = client.get('/_helper/api/admin/operations?period=2026', headers=headers).json()
                self.assertEqual((view['total'], view['summary']['income']), (2000, '16200.00'))


class ImportApi(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.site = SITE
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.book = Cashbook(self.store, lambda: self.site, lambda: 'Asia/Shanghai')
        app, api = FastAPI(), APIRouter()

        async def admin(authorization: str = Header(default='')):
            if authorization != 'test-admin':
                raise HTTPException(403, '请登录')

        async def bound():
            if not self.site:
                raise HTTPException(409, '请先连接')

        bills.install_bill_import(api, self.book, admin, bound, lambda *_: None)
        app.include_router(api, prefix='/_helper/api/admin/operations-test')
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test/_helper/api/admin/operations-test/operations/import/',
                                        headers={'authorization': 'test-admin'})
        self.addAsyncCleanup(self.client.aclose)

    async def preview(self, data):
        res = await self.client.post('preview', content=data, headers={'content-type': 'application/octet-stream'})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    async def confirm(self, preview, *selections):
        return await self.client.post('confirm', json={'preview_id': preview['preview_id'], 'rows': list(selections)})

    async def test_admin_only_raw_upload_with_bounded_size(self):
        data = csvfile([A, alipay()])
        self.assertEqual((await self.client.post('preview', content=data)).status_code, 415)
        self.assertEqual((await self.client.post('preview', content=data, headers={'authorization': ''})).status_code, 403)
        self.assertEqual((await self.client.post('confirm', json={'preview_id': 'x', 'rows': [{'key': 'x'}]}, headers={'authorization': ''})).status_code, 403)
        with patch.object(bills, 'MAX_UPLOAD', 16):
            res = await self.client.post('preview', content=data, headers={'content-type': 'application/octet-stream'})
            self.assertEqual(res.status_code, 413)
        self.site = ''
        self.assertEqual((await self.client.post('preview', content=data)).status_code, 409)

    async def test_select_confirm_once_overlapping_uploads_and_privacy(self):
        preview = await self.preview(csvfile([A, alipay(), alipay('B'), alipay('P', status='等待付款')]))
        self.assertEqual(set(preview), {'preview_id', 'format', 'rows'})
        self.assertEqual(set(preview['rows'][0]), {'key', 'date', 'paid_time', 'direction', 'amount', 'category', 'state', 'reason'})
        one, two, pending = [{'key': r['key']} for r in preview['rows']]
        for selection in ((one, pending), (one, one), (one, {'key': 'unknown'}), (one, dict(two, amount='9.99'))):
            self.assertEqual((await self.confirm(preview, *selection)).status_code, 422)
            self.assertEqual((await self.book.view('2026'))['total'], 0)
        self.assertEqual((await self.confirm(preview, one)).json(), {'imported': 1})
        self.assertEqual((await self.confirm(preview, one)).status_code, 409)
        second = await self.preview(csvfile([A, alipay('B'), alipay()]))
        self.assertEqual([r['state'] for r in second['rows']], ['ready', 'duplicate'])
        item = (await self.book.view('2026'))['items'][0]
        history = await self.book.history(item['id'])
        self.assertEqual((history[0]['new']['paid_time'], item['paid_time'], item['note']), ('05:30', '05:30', ''))
        self.assertEqual((history[0]['action'], item['source'], item['payment_icon']), ('import', 'import', 'alipay'))
        db = '\n'.join(self.store._db.iterdump())
        for private in (PRIVATE, 'TRADE-A', '中文,', '备注'):
            self.assertNotIn(private, db)
            self.assertNotIn(private, json.dumps(preview, ensure_ascii=False))
        await self.book.void(item['id'], EntryVoid(revision=1, reason='误入账'))
        self.assertEqual((await self.preview(csvfile([A, alipay()])))['rows'][0]['state'], 'duplicate')

    async def test_completed_order_books_calculated_amount_once_and_manual_race_is_atomic(self):
        data = workbook([O, order(), order('N', qty='2')])
        preview = await self.preview(data)
        one, two = [{'key': r['key']} for r in preview['rows']]
        self.assertEqual((await self.confirm(preview, dict(one, amount='8.01'))).status_code, 422)
        await self.book.create(Entry(direction='income', category='other_income', date='2026-11-02', amount='16.20'), 'manual')
        self.assertEqual((await self.confirm(preview, one, two)).status_code, 409)
        self.assertEqual((await self.book.view('2026'))['total'], 1)
        self.assertEqual((await self.confirm(preview, one)).json(), {'imported': 1})
        self.assertEqual((await self.book.view('2026'))['summary']['income'], '24.30')
        self.assertEqual([r['state'] for r in (await self.preview(data))['rows']], ['duplicate', 'skipped'])
        cross_file = await self.preview(csvfile([A, alipay(amount='8.10')]))
        self.assertEqual(cross_file['rows'][0]['state'], 'skipped')

    async def test_order_payment_not_placement_time_survives_site_day_change_and_replay(self):
        self.book._timezone = lambda: 'UTC'
        row = order()
        row[9], row[10] = '2026-11-02 00:30:00', '2026-11-02 05:49:58'
        preview = await self.preview(workbook([O, row]))
        shown, = preview['rows']
        self.assertEqual((shown['date'], shown['paid_time']), ('2026-11-01', '21:49'))
        self.assertEqual((await self.confirm(preview, {'key': shown['key']})).json(), {'imported': 1})
        stored, = (await self.book.view('2026-11', public=True))['items']
        self.assertEqual((stored['date'], stored['paid_time'], stored['note']), ('2026-11-01', '21:49', ''))
        row[10] = '2026-11-02 09:01:00'
        self.assertEqual((await self.preview(workbook([O, row])))['rows'][0]['state'], 'duplicate')
        self.assertEqual((await self.book.view('2026-11', public=True))['items'], [stored])

    async def test_expiry_scope_and_no_cross_site_deduplication(self):
        data = csvfile([W, wechat()])
        preview = await self.preview(data)
        choice = {'key': preview['rows'][0]['key']}
        self.site += '/west'
        self.assertEqual((await self.confirm(preview, choice)).status_code, 409)
        west = await self.preview(data)
        with patch('helper.bill_import.TTL', 0):
            expired = await self.preview(data)
        self.assertEqual((await self.confirm(expired, {'key': expired['rows'][0]['key']})).status_code, 409)
        self.assertEqual((await self.confirm(west, {'key': west['rows'][0]['key']})).json(), {'imported': 1})
        self.site = SITE
        self.assertEqual((await self.confirm(preview, choice)).json(), {'imported': 1})
        self.assertEqual((await self.book.view('2026'))['summary']['expense'], '12.14')

    async def test_sync_and_import_do_not_book_the_same_receipt_in_either_order(self):
        class Upstream:
            async def payment_enabled(self):
                return True

            async def payment_orders(self):
                return [{'id': 43, 'paid_at': '2026-11-01T21:30:00Z', 'pay_amount': '10.50', 'status': 'COMPLETED',
                         'order_type': 'balance', 'currency': 'CNY', 'provider_key': 'alipay', 'payment_type': 'alipay'}]

        data = csvfile([A, alipay()])
        await self.book.sync(Upstream())
        self.assertEqual((await self.preview(data))['rows'][0]['state'], 'skipped')
        self.site += '/west'
        preview = await self.preview(data)
        self.assertEqual((await self.confirm(preview, {'key': preview['rows'][0]['key']})).status_code, 200)
        self.assertEqual((await self.book.sync(Upstream()))['booked'], 0)
        view = await self.book.view('2026')
        self.assertEqual((view['summary']['income'], view['sync']['review_count']), ('10.50', 1))

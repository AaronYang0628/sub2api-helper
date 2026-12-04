"""Local-only monthly cost accounting. No gateway, payments or SMTP clients."""
from datetime import datetime
import json
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from helper.app import create_app
from helper.bill_import import BillImports, Candidate
from helper.config import Config
from helper.cost_items import CostEdit, CostSettings, SchedulePreview
from helper.operations import Cashbook, CashbookError, Entry, EntryVoid, PUBLIC_FIELDS
from helper.schemas import PricingSettings
from helper.store import Store


def instant(day):
    return datetime.fromisoformat(day + 'T00:00:00+00:00')


def template(**change):
    return {'name': 'private contract 1', 'period': 'month', 'category': 'servers', 'currency': 'USD',
            'original_amount': '10.00', 'recurring': True, 'billing_day': 31, **change}


class LocalCosts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.site, self.now = 'site-a', instant('2027-12-03')
        self.basis = {'credits_per_cny': '3', 'cny_per_usd': '7.2'}
        self.book = Cashbook(self.store, lambda: self.site, lambda: 'Asia/Shanghai')
        self.costs = CostSettings(self.store, self.book, lambda: self.site, lambda: self.basis, lambda: self.now)

    def save(self, *rows, etag=None):
        return self.costs.save(PricingSettings(cost_items=list(rows)), etag)['cost_items']

    def edit(self, ident, **patch):
        return self.costs.save(None, edit=(ident, CostEdit(**patch)))['cost_items'][0]

    def tick(self, day):
        self.now = instant(day)
        self.costs.tick(self.now)

    async def test_clamped_days_preview_and_server_owned_state(self):
        for day, expected in ((1, '2028-01-01'), (3, '2027-12-03'), (15, '2027-12-15'), (31, '2027-12-31')):
            self.assertEqual(self.costs.preview(SchedulePreview(billing_day=day)), expected)
        row, = self.save(template(next_due='2000-01-01', recurring_note='made up'))
        self.assertEqual((row['next_due'], row['recurring_note']), ('2027-12-31', None))
        for current, following in [('2027-12-31', '2028-01-31'), ('2028-01-31', '2028-02-29'), ('2028-02-29', '2028-03-31')]:
            for _ in range(2):
                self.tick(current)
            self.assertEqual(self.costs.preview(SchedulePreview(cost_id=row['cost_id'], billing_day=31)), following)
            result = await self.book.view(current[:7], public=True)
            self.assertEqual((result['total'], result['summary']['expense']), (1, '72.00'))
            self.assertEqual(set(result['items'][0]), set(PUBLIC_FIELDS))
            self.assertNotIn('private contract', json.dumps(result))

    async def test_older_editor_cannot_rewrite_or_remove_converted_rows(self):
        december, = self.save(template(recurring=False, billing_day=None, paid_at='2027-12-01'))
        original, = (await self.book.view('2027-12'))['items']
        self.basis['cny_per_usd'] = '8'
        change = {**december, 'recurring': True, 'billing_day': 15, 'category': 'electricity', 'original_amount': '15'}
        row, = self.save(change)
        self.assertEqual(row['next_due'], '2028-01-15')  # already paid in December
        old = {k: v for k, v in row.items() if k not in ('recurring', 'category', 'billing_day', 'next_due', 'recurring_note')}
        self.assertEqual(self.save(old), [row])
        with self.assertRaises(CashbookError):
            self.save({**old, 'original_amount': '18'})
        with self.assertRaises(CashbookError):
            self.save()
        self.tick('2028-01-16')  # current-month downtime, post on the scheduled day
        january, = (await self.book.view('2028-01'))['items']
        self.assertEqual((january['date'], january['category'], january['original_amount'], january['amount']),
                         ('2028-01-15', 'electricity', '15.00', '120.00'))
        self.assertEqual((await self.book.view('2027-12'))['items'], [original])
        self.assertEqual(len(await self.book.history(original['id'])), 1)
        await self.book.void(january['id'], EntryVoid(revision=1, reason='fixture'))
        self.edit(row['cost_id'], recurring=False)
        self.assertEqual(self.edit(row['cost_id'], recurring=True, billing_day=31)['next_due'], '2028-02-29')
        self.save(etag=self.costs.etag(self.costs.read()))
        self.tick('2028-03-31')
        self.assertEqual((await self.book.view('2028'))['summary']['expense'], '0.00')
        with self.assertRaises(CashbookError):
            self.save(change)

    async def test_missed_month_is_acknowledged_never_repriced(self):
        row, = self.save(template(billing_day=15))
        self.basis['cny_per_usd'] = '100'
        self.tick('2028-02-03')
        pending, = self.costs.read()['cost_items']
        self.assertEqual(pending['next_due'], '2027-12-15')
        self.assertIn('跨月漏期', pending['recurring_note'])
        with self.assertRaises(CashbookError):
            self.costs.skip(row['cost_id'], '2028-01-15')
        self.assertEqual(self.costs.skip(row['cost_id'], '2027-12-15')['next_due'], '2028-02-15')
        self.assertEqual((await self.book.view('2027'))['total'], 0)
        self.assertEqual((await self.book.view('2028-01'))['total'], 0)
        self.tick('2028-02-15')
        self.assertEqual((await self.book.view('2028-02'))['summary']['expense'], '1000.00')

    async def test_blocked_template_does_not_stop_another_and_rate_snapshot_is_frozen(self):
        usd, cny = self.save(template(billing_day=3), template(name='Yuan', currency='CNY', billing_day=3))
        self.basis['cny_per_usd'] = None
        self.tick('2027-12-03')
        pending, ok = self.costs.read()['cost_items']
        self.assertTrue(pending['recurring_note'])
        self.assertEqual(ok['next_due'], '2028-01-03')
        self.basis['cny_per_usd'] = '7.50'
        self.tick('2027-12-03')
        self.assertEqual((await self.book.view('2027-12'))['summary']['expense'], '85.00')
        snapshot = self.store._db.execute('SELECT snapshot FROM cost_periods WHERE cost_id=?', (usd['cost_id'],)).fetchone()[0]
        self.assertEqual(json.loads(snapshot)['cny_per_usd'], '7.50')
        self.basis['cny_per_usd'] = '9'
        self.tick('2027-12-31')
        self.assertEqual((await self.book.view('2027'))['summary']['expense'], '85.00')

    async def test_import_matching_in_both_directions_and_explicit_skip(self):
        row, = self.save(template(billing_day=3, currency='CNY'))
        await self.book.create(Entry(date='2027-12-03', direction='expense', category='fees', amount='10'), 'fixture')
        with self.store._db:
            self.store._db.execute("UPDATE cashbook_entries SET source='import' WHERE request_key='fixture'")
        self.tick('2027-12-03')
        self.assertIn('同日同额', self.costs.read()['cost_items'][0]['recurring_note'])
        self.assertEqual((await self.book.view('2027-12'))['total'], 1)
        self.costs.skip(row['cost_id'], '2027-12-03')
        self.tick('2028-01-03')
        check = BillImports(self.book)._check(self.site, 'wechat', Candidate('new', '2028-01-03', 'expense', 1000, 'ready'))
        self.assertEqual(check.state, 'skipped')

    async def test_period_claim_rolls_back_after_entry_insert(self):
        row, = self.save(template(billing_day=3))
        self.store._db.execute("CREATE TRIGGER reject_claim BEFORE INSERT ON cost_periods BEGIN SELECT RAISE(ABORT, 'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.tick('2027-12-03')
        for table in ('cashbook_entries', 'cashbook_revisions', 'cost_periods'):
            self.assertEqual(self.store._db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)
        self.assertEqual(self.costs.read()['cost_items'], [row])
        self.store._db.execute('DROP TRIGGER reject_claim')
        self.tick('2027-12-03')
        self.assertEqual((await self.book.view('2027'))['total'], 1)

    async def test_site_isolation_public_names_and_deactivation(self):
        first = self.book.add_category('线路托管')
        unused = self.book.add_category('未使用公开名')
        row, = self.save(template(category=first['id'], billing_day=3))
        self.site = 'site-b'
        self.assertNotIn(first, self.book.categories())
        with self.assertRaises(CashbookError):
            self.save(template(category=first['id']))
        with self.assertRaises(CashbookError):
            self.costs.preview(SchedulePreview(cost_id=row['cost_id'], billing_day=3))
        self.tick('2027-12-03')
        self.assertEqual((await self.book.view('2027'))['total'], 0)
        self.site = 'site-a'
        self.tick('2027-12-03')
        self.book.deactivate_category(first['id'])
        view = await self.book.view('2027', public=True)
        self.assertEqual(view['category_labels'], {first['id']: '线路托管'})
        self.assertEqual(view['categories']['expense'], [{'category': first['id'], 'amount': '72.00'}])
        self.assertNotIn(unused['id'], json.dumps(view))
        self.assertNotIn('private contract', json.dumps(view))
        self.assertNotIn('category_labels', await self.book.view('2026', public=True))
        self.assertFalse(next(c for c in self.book.categories() if c['id'] == first['id'])['active'])
        with self.assertRaises(CashbookError):
            self.save(self.costs.read()['cost_items'][0], template(category=first['id'], name='new cost'))


class CategoriesAndPreviewApi(unittest.TestCase):
    def test_admin_only_routes_and_inputs(self):
        with TemporaryDirectory() as tmp:
            config = Config(sub2api_url='https://example.invalid', sub2api_admin_key='', admin_token='offline-cost-test', db_path=tmp + '/local.db')
            with TestClient(create_app(config, background=False)) as client:
                prefix = '/_helper/api/admin/operations/'
                auth = {'Authorization': 'Bearer ' + config.admin_token}
                categories, preview = prefix + 'categories', prefix + 'cost-items/preview-schedule'
                self.assertEqual(client.post(preview, json={'billing_day': 1}).status_code, 401)
                self.assertEqual(client.post(categories, json={'name': '机柜'}).status_code, 401)
                self.assertEqual(client.get(categories).status_code, 401)
                self.assertEqual(client.delete(categories + '/servers').status_code, 401)
                for day in (True, 0, 32, '3'):
                    self.assertEqual(client.post(preview, headers=auth, json={'billing_day': day}).status_code, 422)
                with self.subTest('read-only preview'):
                    data = client.post(preview, headers=auth, json={'billing_day': 15}).json()
                    self.assertRegex(data['next_due'], r'^\d{4}-\d{2}-15$')
                    self.assertFalse(client.app.state.store.audits())
                label = client.post(categories, headers=auth, json={'name': '机柜'}).json()
                self.assertRegex(label['id'], '^custom_[a-f0-9]{32}$')
                for name in ('', '   ', 'x' * 41, 'x\ny', '服务器', ' 机柜 '):
                    self.assertIn(client.post(categories, headers=auth, json={'name': name}).status_code, (409, 422))
                self.assertEqual(client.get(prefix + 'cost-items', headers=auth).json()['categories'],
                                 client.get(categories, headers=auth).json()['items'])
                self.assertEqual(client.delete(categories + '/' + label['id'], headers=auth).json(), {**label, 'active': False})
                self.assertEqual(client.delete(categories + '/servers', headers=auth).status_code, 409)

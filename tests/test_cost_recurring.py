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
            self.assertEqual(set(result['items'][0]), set(PUBLIC_FIELDS) | {'planned'})
            self.assertIs(result['items'][0]['planned'], True)
            self.assertEqual((result['items'][0]['note'], result['items'][0]['paid_time']), (row['name'], None))

    async def test_annual_renewal_once_after_paid_year_and_legacy_echo(self):
        self.now = instant('2026-06-15')
        paid, = self.save(template(period='year', category='subscription', subscription_platform='openai', currency='CNY',
                                   original_amount='1200', recurring=False, billing_day=None, paid_at='2026-06-15'))
        original, = (await self.book.view('2026'))['items']
        annual = self.edit(paid['cost_id'], recurring=True, billing_month=6, billing_day=15, original_amount='1500')
        self.assertEqual(annual['next_due'], '2027-06-15')
        self.tick('2027-06-14')
        self.assertEqual((await self.book.view('2027'))['total'], 0)
        for _ in range(2):
            self.tick('2027-06-15')
        entry, = (await self.book.view('2027'))['items']
        self.assertEqual((entry['amount'], entry['date'], entry['subscription_platform']), ('1500.00', '2027-06-15', 'openai'))
        self.assertEqual((await self.book.view('2026'))['items'], [original])
        edited = self.edit(paid['cost_id'], billing_month=12, billing_day=26)
        self.assertEqual(edited['next_due'], '2028-12-26')
        old = {k:v for k,v in edited.items() if k != 'billing_month'}
        self.assertEqual(self.save(old), [edited])
        with self.assertRaises(CashbookError):
            self.save({**old, 'recurring':False})
        with self.assertRaises(CashbookError):
            self.edit(paid['cost_id'], recurring=False, period='month')
        await self.book.void(entry['id'], EntryVoid(revision=1, reason='fixture'))
        self.edit(paid['cost_id'], recurring=False, billing_month=12)
        self.assertEqual(self.edit(paid['cost_id'], recurring=True, billing_month=6, billing_day=15)['next_due'], '2028-06-15')
        self.tick('2027-12-31')
        self.assertEqual((await self.book.view('2027', include_voided=True))['total'], 1)
        self.assertEqual((await self.book.view('2027'))['total'], 0)

    async def test_month_plan_upgrade_keeps_its_due_date_and_claim(self):
        monthly, = self.save(template(billing_day=3))
        self.tick('2027-12-03')
        before, = self.costs.read()['cost_items']
        with self.store._db:
            self.store._db.execute('ALTER TABLE cost_plans DROP COLUMN billing_month')
        self.costs = CostSettings(self.store, self.book, lambda: self.site, lambda: self.basis, lambda: self.now)
        self.assertEqual(self.costs.read()['cost_items'], [before])
        self.assertEqual(self.costs.preview(SchedulePreview(cost_id=monthly['cost_id'], billing_day=3)), '2028-01-03')
        self.tick('2027-12-03')
        self.assertEqual((await self.book.view('2027-12'))['total'], 1)
        with self.assertRaises(CashbookError):
            self.edit(monthly['cost_id'], period='year', billing_month=12)

    async def test_annual_calendar_clamps_leap_day_and_skip_claims_years(self):
        self.assertEqual(self.costs.preview(SchedulePreview(billing_month=2, billing_day=29)), '2028-02-29')
        with self.assertRaises(CashbookError):
            self.costs.preview(SchedulePreview(billing_month=4, billing_day=31))
        annual, = self.save(template(period='year', billing_month=2, billing_day=29))
        self.tick('2028-02-29')
        self.assertEqual(self.costs.read()['cost_items'][0]['next_due'], '2029-02-28')
        self.tick('2030-04-15')
        self.assertIn('跨月漏期', self.costs.read()['cost_items'][0]['recurring_note'])
        skipped = self.costs.skip(annual['cost_id'], '2029-02-28')
        self.assertEqual(skipped['next_due'], '2031-02-28')
        self.assertEqual(self.edit(annual['cost_id'], billing_month=12)['next_due'], '2031-12-29')
        self.edit(annual['cost_id'], billing_month=2)
        self.tick('2031-02-28')
        self.assertEqual(self.costs.read()['cost_items'][0]['next_due'], '2032-02-29')

    async def test_older_editor_cannot_rewrite_or_remove_converted_rows(self):
        december, = self.save(template(recurring=False, billing_day=None, paid_at='2027-12-01', paid_time='23:07'))
        original, = (await self.book.view('2027-12'))['items']
        self.basis['cny_per_usd'] = '8'
        change = {**december, 'recurring': True, 'billing_day': 15, 'category': 'electricity', 'original_amount': '15'}
        row, = self.save(change)
        self.assertEqual(row['next_due'], '2028-01-15')  # already paid in December
        old = {k: v for k, v in row.items() if k not in ('recurring', 'category', 'billing_day', 'next_due', 'recurring_note')}
        old.pop('paid_time')
        self.assertEqual(self.save(old), [row])
        with self.assertRaises(CashbookError):
            self.edit(row['cost_id'], paid_time='09:23')
        with self.assertRaises(CashbookError):
            self.save({**old, 'original_amount': '18'})
        with self.assertRaises(CashbookError):
            self.save()
        self.tick('2028-01-16')  # current-month downtime, post on the scheduled day
        january, = (await self.book.view('2028-01'))['items']
        self.assertIsNone(january['paid_time'])
        self.assertEqual(original['paid_time'], '23:07')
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

    async def test_platform_is_frozen_per_occurrence_even_when_old_template_has_none(self):
        draft = template(category='subscription', subscription_platform='openai', billing_day=3)
        saved, = self.save(draft)
        # Simulate a pre-platform settings document while retaining the live plan and its due date.
        del saved['subscription_platform']
        self.store.set_setting('pricing_settings', {'cost_items': [saved]})
        self.assertIsNone(self.save(saved)[0]['subscription_platform'])
        self.tick('2027-12-03')
        ident = saved['cost_id']
        self.edit(ident, subscription_platform='openai')
        self.tick('2028-01-03')
        self.edit(ident, subscription_platform='zhipu')
        self.tick('2028-02-03')
        self.edit(ident, subscription_platform='openscale')
        self.tick('2028-03-03')
        booked = await self.book.view('2028', public=True)
        self.assertEqual([(r['subscription_platform'], r['subscription_platform_label']) for r in booked['items']],
                         [('openscale', 'OpenScale'), ('zhipu', '智谱 GLM'), ('openai', 'OpenAI')])
        self.assertEqual(booked['categories']['expense'], [{'category': 'subscription', 'amount': '216.00'}])
        self.assertEqual([r['note'] for r in booked['items']], [draft['name']] * 3)
        old, = (await self.book.view('2027', public=True))['items']
        self.assertIsNone(old.get('subscription_platform'))
        snapshots = self.store._db.execute('SELECT snapshot FROM cost_periods WHERE cost_id=? ORDER BY month', (ident,))
        self.assertEqual([json.loads(r[0])['subscription_platform'] for r in snapshots], [None, 'openai', 'zhipu', 'openscale'])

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
        self.assertEqual(view['items'][0]['note'], row['name'])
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

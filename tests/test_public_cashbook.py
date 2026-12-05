"""Site-scoped cash totals and the deliberately narrow public subscription disclosure."""
import json
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient
from pydantic import ValidationError

from helper.app import create_app
from helper.config import Config
from helper.operations import Cashbook, CashbookError, Entry, EntryChange, EntryVoid, PUBLIC_FIELDS
from helper.store import Store
from helper.subscription_platforms import SUBSCRIPTION_PLATFORMS


class SubscriptionPlatformApiTests(unittest.TestCase):
    def test_categories_offer_builtin_public_platforms_and_old_receipt_can_be_completed(self):
        with TemporaryDirectory() as directory:
            config = Config(sub2api_url='https://example.invalid', sub2api_admin_key='', admin_token='fixture-admin',
                            db_path=directory + '/helper.db')
            with TestClient(create_app(config, background=False)) as client:
                ops = '/_helper/api/admin/operations'
                auth = {'Authorization': 'Bearer ' + config.admin_token}
                result = client.get(ops + '/categories', headers=auth)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()['subscription_platforms'],
                                 [{'id': key, 'name': label} for key, label in SUBSCRIPTION_PLATFORMS.items()])
                fields = {'date': '2026-11-01', 'direction': 'expense', 'category': 'subscription', 'amount': '12.34',
                          'subscription_platform': 'openai'}
                receipt = client.post(ops + '/entries', json=fields, headers={**auth, 'Idempotency-Key': 'fixture'})
                self.assertEqual(receipt.status_code, 200, receipt.text)
                ident = receipt.json()['id']
                with client.app.state.store._db as db:
                    db.execute('UPDATE cashbook_entries SET subscription_platform=NULL WHERE id=?', (ident,))
                url = f'{ops}/entries/{ident}/cost-category'
                change = {'revision': 1, 'category': 'subscription', 'subscription_platform': 'opencode_go'}
                self.assertEqual(client.put(url, json=change).status_code, 401)
                wrong = client.put(url, json={**change, 'subscription_platform': 'private note'}, headers=auth)
                self.assertEqual(wrong.status_code, 422)
                self.assertNotIn('private note', wrong.text)
                fixed = client.put(url, json=change, headers=auth)
                self.assertEqual(fixed.status_code, 200, fixed.text)
                self.assertEqual((fixed.json()['id'], fixed.json()['revision'], fixed.json()['subscription_platform_label']),
                                 (ident, 2, 'OpenCode'))
                self.assertEqual(client.put(url, json=change, headers=auth).status_code, 409)


class PublicCashbookTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.site = 'https://site-a.invalid'
        self.book = Cashbook(self.store, lambda: self.site, lambda: 'Asia/Shanghai')

    async def add(self, key, date, direction, amount, category, **fields):
        return await self.book.create(Entry(date=date, direction=direction, amount=amount, category=category, **fields), key)

    async def test_selected_year_uses_valid_entries_independent_of_month_and_paging(self):
        rows = [('2026-12-26', 'expense', '46.43', 'subscription'), ('2026-12-05', 'expense', '0.60', 'fees'),
                ('2026-12-04', 'income', '49.90', 'recharge'), ('2026-12-04', 'expense', '30.00', 'electricity'),
                ('2026-12-03', 'expense', '33.43', 'subscription'), ('2026-12-03', 'income', '4.95', 'recharge'),
                ('2026-12-02', 'income', '49.90', 'recharge'), ('2026-12-01', 'income', '29.90', 'recharge')]
        for i, (date, direction, amount, category) in enumerate(rows):
            await self.add(f'row-{i}', date, direction, amount, category,
                           **({'subscription_platform': 'openai'} if category == 'subscription' else {}))
        await self.add('previous-year', '2025-12-31', 'expense', '2.00', 'servers')
        await self.add('opening', '2026-02-01', 'expense', '24.19', 'network')
        voided = await self.add('void', '2026-04-01', 'income', '15.00', 'recharge')
        await self.book.void(voided['id'], EntryVoid(revision=1, reason='fixture'))
        self.site = 'https://site-b.invalid'
        await self.add('other-site', '2026-12-01', 'expense', '10.00', 'servers')
        self.site = 'https://site-a.invalid'
        balanced = {'year': 2026, 'income': '134.65', 'expense': '134.65', 'net': '0.00', 'count': 9}
        for period, total, net, page in [('2026-12', 8, '24.19', 2), ('2026-04', 0, '0.00', 1),
                                         ('2026', 9, '0.00', 3)]:
            with self.subTest(period=period):
                public = await self.book.view(period, page=page, page_size=2, public=True)
                self.assertEqual(public['annual_summary'], balanced)
                self.assertEqual((public['total'], public['summary']['net']), (total, net))
                private = await self.book.view(period, page=page, page_size=2, include_voided=True)
                self.assertEqual(private['annual_summary'], balanced)
        self.assertEqual((await self.book.view('2025-01'))['annual_summary'],
                         {'year': 2025, 'income': '0.00', 'expense': '2.00', 'net': '-2.00', 'count': 1})
        self.assertEqual((await self.book.view('2027-01'))['annual_summary'],
                         {'year': 2027, 'income': '0.00', 'expense': '0.00', 'net': '0.00', 'count': 0})

    async def test_platform_is_required_on_new_subscriptions_and_conditional_on_edits(self):
        fields = dict(date='2026-12-05', direction='expense', amount='7.20', category='subscription')
        with self.assertRaises(CashbookError):
            await self.book.create(Entry(**fields), 'missing')
        with self.assertRaises(ValidationError):
            Entry(**fields, subscription_platform='private comment')
        self.assertEqual(set(SUBSCRIPTION_PLATFORMS), {'openai','gemini','anthropic','antigravity','grok','kimi',
                         'zhipu','deepseek','minimax','opencode_go','typesafe','command_code','cline'})
        item = Entry(**fields, subscription_platform='opencode_go')
        manual = await self.book.create(item, 'picked')
        self.assertEqual((manual['subscription_platform'], manual['subscription_platform_label']), ('opencode_go', 'OpenCode'))
        self.assertEqual(await self.book.create(item, 'picked'), manual)
        with self.assertRaises(CashbookError):
            await self.book.create(Entry(**fields, subscription_platform='zhipu'), 'picked')
        # Older editor echoes its old fields without the public classification.
        same = await self.book.update(manual['id'], EntryChange(**fields, revision=1, reason='fixture'))
        self.assertEqual(same['subscription_platform'], 'opencode_go')
        other = await self.book.update(manual['id'], EntryChange(**(fields | {'category': 'servers'}),
                                      subscription_platform='opencode_go', revision=2, reason='correct category'))
        self.assertNotIn('subscription_platform', other)
        self.assertIsNone(self.store._db.execute('SELECT subscription_platform FROM cashbook_entries').fetchone()[0])
        with self.assertRaises(CashbookError):
            await self.book.update(manual['id'], EntryChange(**fields, revision=3, reason='restore'))
        self.assertEqual((await self.book.history(manual['id']))[-1]['old']['subscription_platform'], 'opencode_go')

    async def test_public_planned_marker_and_historical_receipt_backfill_do_not_expose_private_fields(self):
        self.store.set_setting('price_basis', {'cny_per_usd': '7.20'})
        old = await self.add('old', '2026-12-01', 'expense', '1.00', 'subscription', subscription_platform='openai',
                             currency='USD', note='private account note', reference='private voucher')
        # Emulate upgrading an existing record that never recorded a public platform.
        with self.store._db as db:
            db.execute('UPDATE cashbook_entries SET subscription_platform=NULL WHERE id=?', (old['id'],))
        missing, = (await self.book.view('2026', public=True))['items']
        self.assertEqual(set(missing), set(PUBLIC_FIELDS))
        self.store.set_setting('price_basis', {'cny_per_usd': '8.00'})
        fixed = await self.book.classify_old_cost(old['id'], 1, 'subscription', 'zhipu')
        self.assertEqual((fixed['id'], fixed['revision'], fixed['amount'], fixed['original_amount'], fixed['cny_per_usd']),
                         (old['id'], 2, '7.20', '1.00', '7.20'))
        self.assertEqual((await self.book.history(old['id']))[-1]['new']['subscription_platform_label'], '智谱 GLM')
        with self.assertRaises(CashbookError):
            await self.book.classify_old_cost(old['id'], 1, 'subscription', 'minimax')
        with self.store._db as db:
            db.execute('BEGIN IMMEDIATE')
            self.book.post_recurring_cost(self.site, {'currency': 'CNY', 'category': 'subscription',
                'subscription_platform': 'openai', 'payment_icon': '', 'payment_method': '', 'name': 'private template'},
                '2026-12-02', {'original_amount': '15.00', 'cny_amount': '15.00', 'cny_per_usd': None})
        view = await self.book.view('2026-12', public=True)
        planned, manual = view['items']
        base = set(PUBLIC_FIELDS) | {'subscription_platform', 'subscription_platform_label'}
        self.assertEqual(set(planned), base | {'planned'})
        self.assertEqual(set(manual), base)
        self.assertIs(planned['planned'], True)
        self.assertEqual((planned['subscription_platform_label'], manual['subscription_platform_label']), ('OpenAI', '智谱 GLM'))
        self.assertEqual(view['categories']['expense'], [{'category': 'subscription', 'amount': '22.20'}])
        for forbidden in ('private account note', 'private voucher', 'private template', 'source', 'key_id', 'order_id'):
            self.assertNotIn(forbidden, json.dumps(view, ensure_ascii=False))

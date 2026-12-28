"""Site-scoped cash totals and the deliberately narrow public subscription disclosure."""
from datetime import datetime
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import get_args
import unittest

from fastapi.testclient import TestClient
from pydantic import ValidationError

from helper.app import create_app
from helper.config import Config
from helper.cost_items import CostEdit, CostSettings
from helper.operations import ADMIN_FIELDS, PAYMENT_METHODS, PUBLIC_FIELDS, Cashbook, CashbookError, Entry, EntryChange, EntryVoid
from helper.schemas import PricingSettings
from helper.store import Store
from helper.subscription_platforms import SUBSCRIPTION_PLATFORMS
from helper.upstream import UpstreamError

USD = 'original_usd_amount'
PLATFORM = {'subscription_platform', 'subscription_platform_label'}
MARK = {'payment_icon', 'payment_label'}
# Management keys and texts that never belong to the embedded page.
PRIVATE = ('private', 'cny_per_usd', 'original_amount', 'payment_method', 'reference', 'source', 'order_id', 'person',
           'discounted_original_amount', 'actual_amount', 'actual_expense', 'actual_net')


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
                change = {'revision': 1, 'category': 'subscription', 'subscription_platform': 'opendesign'}
                self.assertEqual(client.put(url, json=change).status_code, 401)
                wrong = client.put(url, json={**change, 'subscription_platform': 'private note'}, headers=auth)
                self.assertEqual(wrong.status_code, 422)
                self.assertNotIn('private note', wrong.text)
                fixed = client.put(url, json=change, headers=auth)
                self.assertEqual(fixed.status_code, 200, fixed.text)
                self.assertEqual((fixed.json()['id'], fixed.json()['revision'], fixed.json()['subscription_platform_label']),
                                 (ident, 2, 'OpenDesign'))
                self.assertEqual(client.put(url, json=change, headers=auth).status_code, 409)


class PortalUpstream:
    '''The two calls a portal session makes. Nothing here reaches a network.'''

    users = {7: {'id': 7, 'username': 'alice', 'role': 'user', 'status': 'active'},
             99: {'id': 99, 'username': 'Administrator', 'role': 'admin', 'status': 'active'}}

    async def settings(self):
        return {'session_binding_enabled': False}

    async def profile(self, token):
        if token not in ('member-jwt', 'manager-jwt'):
            raise UpstreamError('Invalid user token', 401)
        return dict(self.users[7 if token == 'member-jwt' else 99])

    async def close(self):
        pass


class PortalUsdAmountApiTests(unittest.TestCase):
    def test_every_role_sees_the_stored_dollars_of_an_official_subscription_and_nothing_private(self):
        with TemporaryDirectory() as directory:
            config = Config(sub2api_url='https://example.invalid', sub2api_admin_key='', admin_token='fixture-admin',
                            db_path=directory + '/helper.db')
            with TestClient(create_app(config, upstream=PortalUpstream(), background=False)) as client:
                admin, portal = '/_helper/api/admin', '/_helper/api/portal'
                auth = {'Authorization': 'Bearer ' + config.admin_token}
                basis = client.put(admin + '/price-comparison', headers=auth, json={'credits_per_cny': '10', 'cny_per_usd': '7.20'})
                self.assertEqual(basis.status_code, 200, basis.text)
                rows = [
                    ('usd', {'date': '2026-12-04', 'direction': 'expense', 'category': 'subscription', 'amount': '20.00', 'currency': 'USD',
                             'subscription_platform': 'openai', 'person': 'Alice', 'payment_icon': 'card', 'payment_method': 'private payment',
                             'note': '订阅续费', 'paid_time': '08:09', 'reference': 'private voucher'}),
                    ('yuan', {'date': '2026-12-03', 'direction': 'expense', 'category': 'subscription', 'amount': '9.90',
                              'subscription_platform': 'zhipu'}),
                    ('server', {'date': '2026-12-02', 'direction': 'expense', 'category': 'servers', 'amount': '3.00', 'currency': 'USD'}),
                ]
                ids = {}
                for key, fields in rows:
                    created = client.post(admin + '/operations/entries', headers={**auth, 'Idempotency-Key': key}, json=fields)
                    self.assertEqual(created.status_code, 200, created.text)
                    ids[key] = created.json()['id']

                def session(token):
                    response = client.post(portal + '/session', json={'token': token})
                    self.assertEqual(response.status_code, 200, response.text)
                    return {'X-Portal-Session': response.json()['session']}

                member, manager = session('member-jwt'), session('manager-jwt')
                path = portal + '/operations?period=2026-12'
                self.assertEqual(client.get(path, headers=member).status_code, 404)  # not published
                client.app.state.store.set_setting('modules', {'operations': True})
                self.assertEqual(client.get(path, headers=member).status_code, 403)  # administrator end only
                self.assertEqual(client.get(path, headers=manager).status_code, 200)
                client.app.state.store.set_setting('modules', {'operations': True, 'visibility': {'operations': 'user'}})
                responses = [client.get(path, headers=headers) for headers in (member, manager)]
                for response in responses:
                    self.assertEqual(response.status_code, 200, response.text)
                # An administrator opening the embedded page is an ordinary reader of it.
                self.assertEqual(responses[0].json(), responses[1].json())
                body = responses[0].json()
                shown = {item['amount']: item for item in body['items']}
                self.assertEqual({amount: item.get(USD) for amount, item in shown.items()},
                                 {'144.00': '20.00', '9.90': None, '21.60': None})
                self.assertEqual(shown['144.00']['subscription_platform'], 'openai')
                self.assertEqual((shown['144.00']['paid_time'], shown['144.00']['note']), ('08:09', '订阅续费'))
                self.assertRegex(shown['9.90']['paid_time'], r'^([01][0-9]|2[0-3]):[0-5][0-9]$')
                # The payment is named by its mark, never by the wording the administrator saved for it.
                self.assertEqual((shown['144.00'].get('payment_icon'), shown['144.00'].get('payment_label')), ('card', '银行卡/信用卡'))
                self.assertTrue(all(not MARK & set(item) for item in (shown['9.90'], shown['21.60'])))
                totals = {'income': '0.00', 'expense': '175.50', 'net': '-175.50'}
                self.assertEqual((body['currency'], body['summary'], body['annual_summary']),
                                 ('CNY', totals, {'year': 2026, **totals, 'count': 3}))
                for forbidden in (*PRIVATE, '7.20', 'Alice'):
                    self.assertNotIn(forbidden, json.dumps(body, ensure_ascii=False))
                # Management keeps its own original-currency fields, the rate, the name and its wording; nothing new is added there.
                managed = {item['id']: item for item in client.get(admin + '/operations?period=2026-12', headers=auth).json()['items']}
                dollar = managed[ids['usd']]
                self.assertEqual(shown['9.90']['paid_time'], managed[ids['yuan']]['paid_time'])
                self.assertEqual((dollar['currency'], dollar['original_amount'], dollar['cny_per_usd'], dollar['note']),
                                 ('USD', '20.00', '7.20', '订阅续费'))
                self.assertEqual((dollar['person'], dollar['public_person'], dollar['payment_icon'], dollar['payment_method']),
                                 ('Alice', 'Al***', 'card', 'private payment'))
                self.assertTrue(all(USD not in item and 'payment_label' not in item for item in managed.values()))
                self.assertTrue(all(set(item) - PLATFORM == set(ADMIN_FIELDS) for item in managed.values()))
                voided = client.post(f"{admin}/operations/entries/{ids['usd']}/void", headers=auth, json={'revision': 1, 'reason': 'duplicate'})
                self.assertEqual(voided.status_code, 200, voided.text)
                after = client.get(path + '&include_voided=true', headers=member).json()
                self.assertEqual((after['total'], after['summary']['expense']), (2, '31.50'))
                self.assertNotIn('订阅续费', json.dumps(after, ensure_ascii=False))


class PortalDiscountIsolationApiTests(unittest.TestCase):
    def test_a_discounted_expense_is_byte_identical_for_member_and_manager_and_carries_no_discount(self):
        with TemporaryDirectory() as directory:
            config = Config(sub2api_url='https://example.invalid', sub2api_admin_key='', admin_token='fixture-admin',
                            db_path=directory + '/helper.db')
            with TestClient(create_app(config, upstream=PortalUpstream(), background=False)) as client:
                admin, portal = '/_helper/api/admin', '/_helper/api/portal'
                auth = {'Authorization': 'Bearer ' + config.admin_token}
                basis = client.put(admin + '/price-comparison', headers=auth, json={'credits_per_cny': '10', 'cny_per_usd': '7.20'})
                self.assertEqual(basis.status_code, 200, basis.text)
                rows = [
                    ('usd', {'date': '2026-12-04', 'direction': 'expense', 'category': 'subscription', 'amount': '23.00', 'currency': 'USD',
                             'discounted_amount': '15.00', 'subscription_platform': 'openai', 'note': '新订阅'}),
                    ('free', {'date': '2026-12-03', 'direction': 'expense', 'category': 'servers', 'amount': '9.00', 'discounted_amount': '0.00'}),
                    ('plain', {'date': '2026-12-02', 'direction': 'expense', 'category': 'servers', 'amount': '2.00'}),
                ]
                ids = {}
                for key, fields in rows:
                    created = client.post(admin + '/operations/entries', headers={**auth, 'Idempotency-Key': key}, json=fields)
                    self.assertEqual(created.status_code, 200, created.text)
                    ids[key] = created.json()['id']

                def session(token):
                    response = client.post(portal + '/session', json={'token': token})
                    self.assertEqual(response.status_code, 200, response.text)
                    return {'X-Portal-Session': response.json()['session']}

                client.app.state.store.set_setting('modules', {'operations': True, 'visibility': {'operations': 'user'}})
                member, manager = session('member-jwt'), session('manager-jwt')
                path = portal + '/operations?period=2026-12'
                responses = [client.get(path, headers=headers) for headers in (member, manager)]
                for response in responses:
                    self.assertEqual(response.status_code, 200, response.text)
                # Whoever opens the embedded page reads the very same bytes, discounted expenses included.
                self.assertEqual(responses[0].content, responses[1].content)
                body = responses[0].json()
                self.assertEqual(body['summary'], {'income': '0.00', 'expense': '176.60', 'net': '-176.60'})
                self.assertEqual(body['annual_summary'], {'year': 2026, **body['summary'], 'count': 3})
                text = responses[0].text
                # Neither the discount fields nor any figure derived from them appears anywhere in it.
                for forbidden in (*PRIVATE, '15.00', '108.00', '7.20', 'actual'):
                    self.assertNotIn(forbidden, text)
                shown = {item['category'] + item['date']: item for item in body['items']}
                self.assertEqual(shown['subscription2026-12-04'][USD], '23.00')  # the stored full dollars are still shown
                for item in body['items']:
                    self.assertLessEqual(set(item), set(PUBLIC_FIELDS) | PLATFORM | MARK | {USD, 'planned'})
                # Management alone reads the discount and the actual figures, frozen at the booking's rate.
                admin_body = client.get(admin + '/operations?period=2026-12', headers=auth).json()
                managed = {item['id']: item for item in admin_body['items']}
                self.assertEqual((managed[ids['usd']]['discounted_original_amount'], managed[ids['usd']]['actual_amount']), ('15.00', '108.00'))
                self.assertEqual((managed[ids['free']]['discounted_original_amount'], managed[ids['free']]['actual_amount']), ('0.00', '0.00'))
                self.assertEqual((managed[ids['plain']]['discounted_original_amount'], managed[ids['plain']]['actual_amount']), (None, '2.00'))
                self.assertEqual((admin_body['summary']['actual_expense'], admin_body['summary']['actual_net'],
                                  admin_body['annual_summary']['actual_expense'], admin_body['annual_summary']['actual_net']),
                                 ('110.00', '-110.00', '110.00', '-110.00'))
                self.assertEqual({row['category']: row['actual_amount'] for row in admin_body['categories']['expense']},
                                 {'subscription': '108.00', 'servers': '2.00'})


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
                self.assertEqual(private['annual_summary'], {**balanced, 'actual_expense': '134.65', 'actual_net': '0.00'})
        self.assertEqual((await self.book.view('2025-01'))['annual_summary'],
                         {'year': 2025, 'income': '0.00', 'expense': '2.00', 'net': '-2.00', 'count': 1, 'actual_expense': '2.00', 'actual_net': '-2.00'})
        self.assertEqual((await self.book.view('2027-01'))['annual_summary'],
                         {'year': 2027, 'income': '0.00', 'expense': '0.00', 'net': '0.00', 'count': 0, 'actual_expense': '0.00', 'actual_net': '0.00'})

    async def test_platform_is_required_on_new_subscriptions_and_conditional_on_edits(self):
        fields = dict(date='2026-12-05', direction='expense', amount='7.20', category='subscription')
        with self.assertRaises(CashbookError):
            await self.book.create(Entry(**fields), 'missing')
        with self.assertRaises(ValidationError):
            Entry(**fields, subscription_platform='private comment')
        self.assertEqual(set(SUBSCRIPTION_PLATFORMS), {'openai','gemini','anthropic','antigravity','grok','kimi',
                         'zhipu','deepseek','minimax','opencode_go','typesafe','command_code','cline','ollama_cloud','ollama','devin',
                         'opendesign','openscale'})
        self.assertEqual(SUBSCRIPTION_PLATFORMS['ollama_cloud'], 'Ollama Cloud')
        # Helper additions stay appended at the end, upstream order untouched ahead of them.
        self.assertEqual(list(SUBSCRIPTION_PLATFORMS)[-4:], ['ollama', 'devin', 'opendesign', 'openscale'])
        self.assertEqual((SUBSCRIPTION_PLATFORMS['opendesign'], SUBSCRIPTION_PLATFORMS['openscale']), ('OpenDesign', 'OpenScale'))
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
        # Every whitelisted platform, the helper additions included, validates, stores and projects with its label.
        for platform in SUBSCRIPTION_PLATFORMS:
            with self.subTest(platform=platform):
                entry = await self.add('every-' + platform, '2026-12-20', 'expense', '1.00', 'subscription', subscription_platform=platform)
                self.assertEqual((entry['subscription_platform'], entry['subscription_platform_label']), (platform, SUBSCRIPTION_PLATFORMS[platform]))

    async def test_public_planned_marker_and_historical_receipt_backfill_do_not_expose_private_fields(self):
        self.store.set_setting('price_basis', {'cny_per_usd': '7.20'})
        old = await self.add('old', '2026-12-01', 'expense', '1.00', 'subscription', subscription_platform='openai',
                             currency='USD', note='订阅续费', reference='private voucher')
        # Emulate upgrading an existing record that never recorded a public platform.
        with self.store._db as db:
            db.execute('UPDATE cashbook_entries SET subscription_platform=NULL WHERE id=?', (old['id'],))
        missing, = (await self.book.view('2026', public=True))['items']
        # Dollars recorded before platforms existed are still the stored dollars.
        self.assertEqual((set(missing), missing[USD]), (set(PUBLIC_FIELDS) | {USD}, '1.00'))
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
        base = set(PUBLIC_FIELDS) | PLATFORM
        self.assertEqual(set(planned), base | {'planned'})
        self.assertEqual(set(manual), base | {USD})
        self.assertIs(planned['planned'], True)
        self.assertEqual((planned['subscription_platform_label'], manual['subscription_platform_label']), ('OpenAI', '智谱 GLM'))
        self.assertEqual(view['categories']['expense'], [{'category': 'subscription', 'amount': '22.20'}])
        self.assertEqual((manual['note'], planned['note'], planned['paid_time']), ('订阅续费', 'private template', None))
        for forbidden in ('private voucher', 'source', 'key_id', 'order_id',
                          'cny_per_usd', 'original_amount'):
            self.assertNotIn(forbidden, json.dumps(view, ensure_ascii=False))

    async def test_public_official_subscription_shows_only_the_dollars_the_book_stored(self):
        self.store.set_setting('price_basis', {'cny_per_usd': '7.25'})
        lookalike = self.book.add_category('官方订阅备用线路')
        paid = await self.add('paid', '2026-12-04', 'expense', '12.34', 'subscription', subscription_platform='openai', currency='USD',
                              person='Alice', payment_icon='card', payment_method='private payment', note='订阅续费',
                              reference='private voucher')
        platformless = await self.add('platformless', '2026-12-03', 'expense', '2.00', 'subscription', subscription_platform='openai',
                                      currency='USD')
        with self.store._db:
            self.store._db.execute('UPDATE cashbook_entries SET subscription_platform=NULL WHERE id=?', (platformless['id'],))
        await self.add('yuan', '2026-12-02', 'expense', '20.00', 'subscription', subscription_platform='zhipu')
        await self.add('server', '2026-12-01', 'expense', '3.00', 'servers', currency='USD', note='官方订阅')
        await self.add('lookalike', '2026-11-30', 'expense', '5.00', lookalike['id'], currency='USD')
        public = await self.book.view('2026', public=True)
        shown = {item['amount']: item for item in public['items']}
        # A missing platform withholds nothing; another category, and a category label or note that
        # merely sounds like an official subscription, is never one. Yuan is not reported as dollars.
        self.assertEqual({amount: item.get(USD) for amount, item in shown.items()},
                         {'89.47': '12.34', '14.50': '2.00', '20.00': None, '21.75': None, '36.25': None})
        self.assertEqual({amount: set(item) for amount, item in shown.items()}, {
            '89.47': set(PUBLIC_FIELDS) | PLATFORM | MARK | {USD}, '14.50': set(PUBLIC_FIELDS) | {USD}, '20.00': set(PUBLIC_FIELDS) | PLATFORM,
            '21.75': set(PUBLIC_FIELDS), '36.25': set(PUBLIC_FIELDS)})
        self.assertEqual((shown['89.47']['payment_icon'], shown['89.47']['payment_label']), ('card', '银行卡/信用卡'))
        self.assertEqual((shown['36.25']['category'], public['category_labels']),
                         (lookalike['id'], {lookalike['id']: '官方订阅备用线路'}))
        self.assertEqual(public['categories']['expense'], [{'category': 'subscription', 'amount': '123.97'},
                                                           {'category': 'servers', 'amount': '21.75'},
                                                           {'category': lookalike['id'], 'amount': '36.25'}])
        totals = {'income': '0.00', 'expense': '181.97', 'net': '-181.97'}
        self.assertEqual((public['summary'], public['annual_summary']), (totals, {'year': 2026, **totals, 'count': 5}))
        text = json.dumps(public, ensure_ascii=False)
        for forbidden in (*PRIVATE, '7.25', 'Alice'):
            self.assertNotIn(forbidden, text)
        # Management keeps its own fields, the stored rate included, and the revision record is unchanged.
        # Its view adds the management-only actual figures; every figure the public book carries is unchanged.
        admin = await self.book.view('2026')
        self.assertEqual({key: admin['summary'][key] for key in ('income', 'expense', 'net')}, public['summary'])
        self.assertEqual(admin['summary']['actual_expense'], '181.97')  # no discounts recorded: the full expense was actually paid
        self.assertEqual(admin['categories']['income'], public['categories']['income'])
        self.assertEqual([{key: row[key] for key in ('category', 'amount')} for row in admin['categories']['expense']], public['categories']['expense'])
        self.assertEqual([row['actual_amount'] for row in admin['categories']['expense']], [row['amount'] for row in public['categories']['expense']])
        stored = {item['amount']: item for item in admin['items']}
        self.assertEqual([tuple(stored[amount][key] for key in ('currency', 'original_amount', 'cny_per_usd')) for amount in ('89.47', '20.00')],
                         [('USD', '12.34', '7.25'), ('CNY', '20.00', None)])
        for item in [*admin['items'], (await self.book.history(paid['id']))[0]['new']]:
            self.assertFalse(set(item) - set(ADMIN_FIELDS) - PLATFORM)
            self.assertNotIn(USD, item)

    async def test_usd_amount_follows_reclassification_but_never_a_disguise_or_a_derived_value(self):
        self.store.set_setting('price_basis', {'cny_per_usd': '7.20'})
        entry = await self.add('entry', '2026-12-01', 'expense', '4.00', 'servers', currency='USD')
        self.assertNotIn(USD, (await self.book.view('2026-12', public=True))['items'][0])

        async def correct(current, reason, **fields):
            kept = {name: current[name] for name in ('date', 'direction', 'category', 'person', 'payment_icon', 'payment_method',
                                                     'note', 'reference', 'order_id', 'currency')}
            saved = await self.book.update(current['id'], EntryChange(**{**kept, 'amount': current['original_amount'],
                                                                         'revision': current['revision'], 'reason': reason, **fields}))
            return saved, (await self.book.view('2026-12', public=True))['items'][0]

        # A correction that changes the category keeps the dollars the book stored for the payment.
        entry, item = await correct(entry, 'was a subscription', category='subscription', subscription_platform='anthropic')
        self.assertEqual((item['amount'], item[USD], item['subscription_platform']), ('28.80', '4.00', 'anthropic'))
        entry, item = await correct(entry, 'is a server', category='servers')
        self.assertEqual((item['amount'], item.get(USD), 'subscription_platform' in item), ('28.80', None, False))
        entry, item = await correct(entry, 'paid in yuan', category='subscription', subscription_platform='anthropic',
                                    currency='CNY', amount='28.80')
        self.assertEqual((item['amount'], item.get(USD), entry['currency'], entry['original_amount']), ('28.80', None, 'CNY', '28.80'))
        self.store.set_setting('price_basis', {'cny_per_usd': '8'})
        entry, item = await correct(entry, 'paid in dollars', currency='USD', amount='5.00')
        self.assertEqual((item['amount'], item[USD]), ('40.00', '5.00'))

        # A historical cost receipt reads as unclassified until an administrator classifies it.
        def receipt(cost_id, day, **fields):
            with self.store._db:
                self.store._db.execute('BEGIN IMMEDIATE')
                return self.book.apply_cost_item(self.site, {
                    'cost_id': cost_id, 'paid_at': f'2026-12-{day}', 'cny_amount': '36.00', 'original_amount': '5.00', 'currency': 'USD',
                    'cny_per_usd': '7.20', 'name': 'private template', 'payment_icon': '', 'payment_method': '', **fields})['entry_id']

        plain, legacy, other = receipt('plain', '05'), receipt('legacy', '06', category='other_expense'), receipt('other', '07')
        before = await self.book.view('2026-12', public=True)
        pending = [item for item in before['items'] if item['date'] >= '2026-12-05']
        self.assertEqual([(item['category'], USD in item) for item in pending], [('unclassified', False)] * 3)
        self.assertEqual((before['category_labels'], before['categories']['expense'][:2]),
                         ({'unclassified': '待选分类'}, [{'category': 'subscription', 'amount': '40.00'},
                                                         {'category': 'unclassified', 'amount': '108.00'}]))
        await self.book.classify_old_cost(plain, 1, 'subscription', 'openai')
        await self.book.classify_old_cost(legacy, 1, 'subscription', 'anthropic')
        await self.book.classify_old_cost(other, 1, 'network')
        after = await self.book.view('2026-12', public=True)
        by_date = {item['date']: item for item in after['items']}
        self.assertEqual([(by_date[f'2026-12-{day}']['category'], by_date[f'2026-12-{day}'].get(USD)) for day in ('05', '06', '07')],
                         [('subscription', '5.00'), ('subscription', '5.00'), ('network', None)])
        self.assertEqual(by_date['2026-12-05']['subscription_platform_label'], 'OpenAI')
        self.assertEqual((after['summary'], after['categories']['expense']),
                         (before['summary'], [{'category': 'subscription', 'amount': '112.00'}, {'category': 'network', 'amount': '36.00'}]))
        self.assertEqual([r['note'] for r in after['items'] if r['date'] >= '2026-12-05'], ['private template'] * 3)

        # A stored value that is missing, not an integer, out of range or on another kind of row is
        # never read as dollars, and is never replaced by the CNY amount.
        for day, change, stored in [
            (1, 'original_amount=NULL', 'null'), (2, 'original_amount=100.5', 'real'), (3, "original_amount='nonsense'", 'text'),
            (4, "original_amount=x'00'", 'blob'), (5, 'original_amount=0', 'integer'), (6, 'original_amount=-100', 'integer'),
            (7, 'original_amount=100000000001', 'integer'), (8, "currency='CNY'", 'integer'), (9, "direction='income'", 'integer'),
            (10, "category='servers',subscription_platform='openai',note='官方订阅',person_raw='官方订阅'", 'integer'),
            (11, "currency='CNY',original_amount=NULL", 'null'),
        ]:
            entry = await self.add(f'stored-{day}', f'2026-11-{day:02d}', 'expense', '1.00', 'subscription',
                                   subscription_platform='openai', currency='USD')
            with self.store._db:
                self.store._db.execute(f'UPDATE cashbook_entries SET {change} WHERE id=?', (entry['id'],))
            self.assertEqual(self.store._db.execute('SELECT typeof(original_amount) FROM cashbook_entries WHERE id=?',
                                                    (entry['id'],)).fetchone()[0], stored, change)
        await self.add('control', '2026-11-28', 'expense', '1.00', 'subscription', subscription_platform='openai', currency='USD')
        view = await self.book.view('2026-11', public=True)
        by_date = {item['date']: item for item in view['items']}
        self.assertEqual(by_date['2026-11-28'][USD], '1.00')
        for day in range(1, 12):
            with self.subTest(day=day):
                self.assertNotIn(USD, by_date[f'2026-11-{day:02d}'])
        self.assertFalse(PLATFORM & set(by_date['2026-11-10']))
        self.assertEqual(by_date['2026-11-10']['note'], '官方订阅')
        self.assertNotIn('person', by_date['2026-11-10'])
        # Management still reads a row without an original amount, older or not, as before.
        older = []
        for day, currency in (('01', 'CNY'), ('02', 'USD')):
            entry = await self.add(f'older-{day}', f'2026-10-{day}', 'expense', '1.00', 'subscription',
                                   subscription_platform='openai', currency=currency)
            with self.store._db:
                self.store._db.execute('UPDATE cashbook_entries SET original_amount=NULL WHERE id=?', (entry['id'],))
            older.append(entry)
        managed = {item['date']: item for item in (await self.book.view('2026-10'))['items']}
        self.assertEqual([(managed[entry['date']]['currency'], managed[entry['date']]['original_amount'], managed[entry['date']]['amount'])
                          for entry in older], [('CNY', '1.00', '1.00'), ('USD', '8.00', '8.00')])
        self.assertTrue(all(USD not in item for item in (await self.book.view('2026-10', public=True))['items']))

    async def test_public_payment_is_the_canonical_mark_and_never_the_name_or_the_saved_wording(self):
        wording, name = 'Company WeChat acct-7', 'Alice Example'
        marked = await self.add('marked', '2026-12-06', 'expense', '5.00', 'servers', person=name, payment_icon='wechat',
                                payment_method=wording, note='公开备注', reference='private voucher')
        # Words alone are not a mark, whoever wrote them.
        worded = await self.add('worded', '2026-12-05', 'income', '3.00', 'recharge', person='李四', payment_method=wording)
        # A mark stands on its own when nothing was written beside it.
        cash = await self.add('notes', '2026-12-04', 'expense', '1.00', 'fees', payment_icon='cash')
        # A stored icon the marks do not know (an old or corrupt row) is not published either.
        odd = await self.add('odd', '2026-12-03', 'expense', '2.00', 'network', payment_icon='bank')
        with self.store._db:
            self.store._db.execute("UPDATE cashbook_entries SET payment_icon='WeChat' WHERE id=?", (odd['id'],))
        plain = await self.add('plain', '2026-12-02', 'expense', '4.00', 'electricity', person=name)
        # Every mark publishes exactly the label of its id.
        for ident in PAYMENT_METHODS:
            await self.add(ident, '2026-12-01', 'expense', '1.00', 'maintenance', payment_icon=ident, payment_method=wording, person=name)
        public = await self.book.view('2026-12', public=True)
        days = ['2026-12-06', '2026-12-05', '2026-12-04', '2026-12-03', '2026-12-02']
        rows = {item['date']: item for item in public['items']}
        self.assertEqual([(rows[day].get('payment_icon'), rows[day].get('payment_label')) for day in days],
                         [('wechat', '微信支付'), (None, None), ('cash', '现金'), (None, None), (None, None)])
        self.assertEqual({(item['payment_icon'], item['payment_label']) for item in public['items'] if item['date'] == '2026-12-01'},
                         set(PAYMENT_METHODS.items()))
        for item in public['items']:
            self.assertLessEqual(set(item), set(PUBLIC_FIELDS) | MARK)
        text = json.dumps(public, ensure_ascii=False)
        self.assertEqual(rows['2026-12-06']['note'], '公开备注')
        for secret in (wording, name, '李四', 'WeChat', 'private voucher', *PRIVATE):
            self.assertNotIn(secret, text)
        # Management reads everything it saved, the masked form included, and so does the revision record.
        managed = {item['date']: item for item in (await self.book.view('2026-12'))['items']}
        for item in managed.values():
            self.assertEqual(set(item), set(ADMIN_FIELDS))
        self.assertEqual([managed[day]['payment_icon'] for day in days], ['wechat', '', 'cash', 'WeChat', ''])
        self.assertEqual([managed[day]['payment_method'] for day in days], [wording, wording, '', '', ''])
        self.assertEqual([managed[day]['person'] for day in days], [name, '李四', None, None, name])
        self.assertEqual([managed[day]['public_person'] for day in days], ['Al***', '李***', None, None, 'Al***'])
        history = (await self.book.history(marked['id']))[0]['new']
        self.assertEqual((history['payment_icon'], history['payment_method'], history['person'], history['public_person']),
                         ('wechat', wording, name, None))


class SubscriptionPlatformMarkTests(unittest.TestCase):
    def test_every_whitelisted_platform_is_drawn_by_the_page_script(self):
        # The server publishes the whitelist ids; the badge script must draw a distinct mark for each.
        source = (Path(__file__).resolve().parents[1] / 'helper' / 'static' / 'subscription-platform.js').read_text(encoding='utf-8')
        marks = re.findall(r'^\s+\["([a-z][a-z0-9_]*)",\[', source, re.MULTILINE)
        self.assertEqual(len(marks), len(set(marks)))
        self.assertEqual(set(marks), set(SUBSCRIPTION_PLATFORMS))
        # The helper additions are drawn by single-path marks in the shared 24x24 box.
        for platform in ('opendesign', 'openscale'):
            entries = re.findall(r'\["' + platform + r'",\[\{"viewBox":"0 0 24 24"\},\["path",\{"d":"[^"]+"\}\]\]\]', source)
            self.assertEqual(len(entries), 1, platform)
        # An unlisted id never reuses a mark, and a missing label never echoes back raw text.
        self.assertIn("marks.get(id)", source)
        self.assertIn("'平台未记录'", source)


class PaymentMarkTests(unittest.TestCase):
    def test_the_public_marks_are_the_ones_the_page_draws(self):
        # The server publishes an id and its label; the page must draw that id and print that same label.
        source = (Path(__file__).resolve().parents[1] / 'helper' / 'static' / 'payment-icons.js').read_text(encoding='utf-8')
        marks = re.findall(r"""\{ id: '([a-z]+)', label: (['"])([^'"]+)\2""", source)
        self.assertEqual([(ident, label) for ident, _, label in marks], list(PAYMENT_METHODS.items()))
        # And a new entry can only save one of them.
        for model in (Entry, EntryChange):
            self.assertEqual(set(get_args(model.model_fields['payment_icon'].annotation)), {''} | set(PAYMENT_METHODS))
        self.assertEqual(set(get_args(PricingSettings.model_fields['cost_items'].annotation.__args__[0].model_fields['payment_icon'].annotation)),
                         {''} | set(PAYMENT_METHODS))


def instant(day):
    return datetime.fromisoformat(day + 'T00:00:00+00:00')


class PublicUsdPlanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.site, self.now = 'site-a', instant('2026-12-03')
        self.basis = {'credits_per_cny': '3', 'cny_per_usd': '7.2'}
        self.book = Cashbook(self.store, lambda: self.site, lambda: 'Asia/Shanghai')
        self.costs = CostSettings(self.store, self.book, lambda: self.site, lambda: self.basis, lambda: self.now)

    def edit(self, ident, **patch):
        return self.costs.save(None, edit=(ident, CostEdit(**patch)))['cost_items'][0]

    def tick(self, day):
        self.now = instant(day)
        self.costs.tick(self.now)

    async def test_one_time_payment_and_each_adjusted_period_show_their_own_stored_dollars(self):
        paid, = self.costs.save(PricingSettings(cost_items=[{
            'name': '订阅合同', 'period': 'month', 'category': 'subscription', 'subscription_platform': 'openai',
            'currency': 'USD', 'original_amount': '10.00', 'paid_at': '2026-12-01', 'paid_time': '17:09'}]))['cost_items']
        december, = (await self.book.view('2026-12', public=True))['items']
        self.assertEqual((december['amount'], december[USD]), ('72.00', '10.00'))
        self.assertEqual(set(december), set(PUBLIC_FIELDS) | PLATFORM | {USD})  # a payment, not a plan
        self.edit(paid['cost_id'], recurring=True, billing_day=15, original_amount='15.00', subscription_platform='zhipu')
        self.basis['cny_per_usd'] = '9'
        self.tick('2027-01-15')
        self.edit(paid['cost_id'], recurring=True, billing_day=15, original_amount='20.00')
        self.basis['cny_per_usd'] = '8'
        self.tick('2027-02-15')
        view = await self.book.view('2027', public=True)
        by_date = {item['date']: item for item in view['items']}
        self.assertEqual([(by_date[day]['amount'], by_date[day][USD], by_date[day].get('planned'), by_date[day]['subscription_platform'])
                          for day in ('2027-01-15', '2027-02-15')],
                         [('135.00', '15.00', True, 'zhipu'), ('160.00', '20.00', True, 'zhipu')])
        self.assertEqual(set(by_date['2027-02-15']), set(PUBLIC_FIELDS) | PLATFORM | {'planned', USD})
        self.assertEqual(view['summary'], {'income': '0.00', 'expense': '295.00', 'net': '-295.00'})
        self.assertEqual(view['categories']['expense'], [{'category': 'subscription', 'amount': '295.00'}])
        self.assertEqual((december['note'], december['paid_time']), ('订阅合同', '17:09'))
        self.assertEqual([(r['note'], r['paid_time']) for r in view['items']], [('订阅合同', None)] * 2)
        for forbidden in PRIVATE:
            self.assertNotIn(forbidden, json.dumps(view, ensure_ascii=False))
        # Neither a later template amount nor a later rate rewrites the payment that was made.
        self.assertEqual((await self.book.view('2026-12', public=True))['items'], [december])

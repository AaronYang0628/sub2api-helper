"""Offline acceptance: a changed monthly template can never reprice the original receipt."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from helper.app import create_app
from helper.config import Config
from helper.operations import Cashbook, Entry
from helper.store import Store


class HistoricalCategoryView(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_cost_and_explicit_other_expense_stay_distinct(self):
        store = Store(':memory:')
        self.addCleanup(store.close)
        book = Cashbook(store, lambda: 'fixture', lambda: 'UTC')
        for amount in ('1.00', '2.00'):
            await book.create(Entry(date='2026-12-01', direction='expense', category='other_expense', amount=amount),
                              'receipt-category-fixture-' + amount.replace('.', '-'))
        # Emulate the persisted source/category combination assigned by the old Helper.
        with store._db:
            store._db.execute("UPDATE cashbook_entries SET source='cost_item' WHERE amount=100")
        for public in (True, False):
            view = await book.view('2026-12', public=public)
            split = {'other_expense': '2.00', 'unclassified': '1.00'}
            for rows in (view['items'], view['categories']['expense']):
                self.assertEqual({r['category']: r['amount'] for r in rows}, split)
            self.assertEqual(view['category_labels']['unclassified'], '待选分类')
            self.assertEqual(view['summary']['expense'], '3.00')
        receipt = next(r for r in view['items'] if r['category'] == 'unclassified')
        updated = await book.classify_old_cost(receipt['id'], receipt['revision'], 'network')
        self.assertEqual(updated, {**receipt, 'revision': receipt['revision'] + 1, 'category': 'network'})
        self.assertEqual((await book.history(receipt['id']))[-1]['reason'], '补选历史成本分类')
        self.assertEqual((await book.view('2026-12', public=True))['summary']['expense'], '3.00')


class MonthlyCostLifecycle(unittest.TestCase):
    def test_old_receipt_survives_monthly_template_edits_restart_and_stop(self):
        admin = '/_helper/api/admin/'
        ops = admin + 'operations'
        with TemporaryDirectory() as directory:
            config = Config(sub2api_url='https://example.invalid', sub2api_admin_key='',
                            db_path=str(Path(directory) / 'helper.db'), admin_token='local-test', timezone='Asia/Shanghai')
            auth = {'Authorization': 'Bearer ' + config.admin_token}
            now = datetime(2026, 12, 3, 1, tzinfo=timezone.utc)

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return now.astimezone(tz)

            def api(method, path, body=None):
                response = client.request(method, path, headers=auth, json=body)
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()

            def entries(month):
                return api('GET', ops + '?include_voided=true&period=' + month)['items']

            # Drive the same whole-document PUT as both admin tabs, not just the cost-item PATCH.
            def edit(**changes):
                doc = api('GET', admin + 'pricing-settings')
                row, = doc['cost_items']
                row.update(changes)
                return api('PUT', admin + 'pricing-settings', doc)['cost_items'][0]

            with patch('helper.cost_items.datetime', Clock):
                with TestClient(create_app(config, background=False)) as client:
                    api('PUT', admin + 'price-comparison', {'credits_per_cny': '10', 'cny_per_usd': '7.20'})
                    row = {'name': 'private contract', 'period': 'month', 'category': 'subscription', 'subscription_platform': 'openai',
                           'currency': 'USD', 'original_amount': '10.00', 'paid_at': '2026-12-01'}
                    api('PUT', admin + 'pricing-settings', {'cost_items': [row]})
                    december, = entries('2026-12')
                    self.assertEqual(december['amount'], '72.00')
                    history_path = f"{ops}/entries/{december['id']}/history"
                    history = api('GET', history_path)
                    api('PUT', admin + 'price-comparison', {'credits_per_cny': '10', 'cny_per_usd': '7.50'})
                    self.assertEqual(december['subscription_platform'], 'openai')
                    future = edit(recurring=True, billing_day=1, original_amount='15.00', subscription_platform='zhipu')
                    self.assertEqual(future['next_due'], '2027-01-01')
                    self.assertEqual(entries('2026-12'), [december])
                    self.assertEqual(api('GET', history_path), history)
                    self.assertEqual(entries('2027-01'), [])

                # Midnight in Shanghai is still Dec 31 in UTC. Restart, then tick twice.
                now = datetime(2026, 12, 31, 16, tzinfo=timezone.utc)
                with TestClient(create_app(config, background=False)) as client:
                    # A save racing the due-day tick must not reprice or shift that occurrence.
                    for patch_value in ({'original_amount': '20'}, {'billing_day': 15}):
                        response = client.put(f"{ops}/cost-items/{future['cost_id']}", headers=auth, json=patch_value)
                        self.assertEqual(response.status_code, 409, response.text)
                    for _ in range(2):
                        client.portal.call(client.app.state.engine.tick, now)
                    january, = entries('2027-01')
                    self.assertEqual((january['date'], january['source'], january['amount'], january['category']),
                                     ('2027-01-01', 'recurring_cost', '112.50', 'subscription'))
                    self.assertEqual(january['subscription_platform'], 'zhipu')
                    self.assertNotEqual(january['id'], december['id'])
                    api('POST', f"{ops}/entries/{january['id']}/void", {'revision': january['revision'], 'reason': 'fixture'})
                    edit(recurring=False, billing_day=None)
                    edit(original_amount='18.00', category='electricity')
                    self.assertEqual(entries('2026-12'), [december])
                    self.assertEqual(api('GET', history_path), history)
                    self.assertEqual(edit(recurring=True, billing_day=1)['next_due'], '2027-02-01')

                with TestClient(create_app(config, background=False)) as client:
                    client.portal.call(client.app.state.engine.tick, now)
                    voided, = entries('2027-01')
                    self.assertEqual((voided['id'], voided['voided']), (january['id'], True))
                    self.assertEqual(api('GET', ops + '?period=2027')['summary']['expense'], '0.00')
                    self.assertEqual(entries('2026-12'), [december])

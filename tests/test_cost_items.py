from datetime import datetime, timezone
from decimal import Decimal
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from helper.app import create_app
from helper.config import Config
from helper.cost_items import CostSettings
from helper.operations import Cashbook, CashbookError
from helper.schemas import PricingSettings
from helper.store import Store


ADMIN = '/_helper/api/admin/'
SETTINGS, OPERATIONS = ADMIN + 'pricing-settings', ADMIN + 'operations'
COSTS = OPERATIONS + '/cost-items'
DAY = '2025-03-05'


def cost(**change):
    platform = {'subscription_platform': 'openai'} if change.get('category', 'subscription') == 'subscription' else {}
    return {'name': 'License', 'category': 'subscription', 'period': 'day', 'currency': 'USD', 'original_amount': '1.01', 'paid_at': DAY, **platform, **change}


class CostApiTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = Config(sub2api_url='https://upstream.example.test', sub2api_admin_key='', admin_token='local-cost-test', db_path=tmp.name + '/state.db')
        self.store = Store(config.db_path)
        self.client = self.enterContext(TestClient(create_app(config, store=self.store, background=False), raise_server_exceptions=False))
        self.auth = {'Authorization': 'Bearer ' + config.admin_token}
        self.now = datetime(2027, 1, 31, 16, 7, 59, tzinfo=timezone.utc)
        self.client.app.state.engine.costs.clock = lambda: self.now

    def get(self, path):
        resp = self.client.get(path, headers=self.auth)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def put(self, path, body, code=200, headers=None):
        resp = self.client.put(path, headers=self.auth | (headers or {}), json=body)
        self.assertEqual(resp.status_code, code, resp.text)
        return resp.json()

    def rates(self, credits='10', usd='7.25'):
        self.put(ADMIN + 'price-comparison', {'credits_per_cny': credits, 'cny_per_usd': usd})

    def save(self, rows, code=200, **options):
        return self.put(SETTINGS, {'cost_items': rows}, code, **options)

    def view(self):
        return self.get(OPERATIONS + '?period=2025-03&include_voided=true')

    def test_conversion_requires_relevant_rates_only_and_accepts_no_fake_money(self):
        self.save([cost()], 422)
        self.rates(usd=None)
        self.save([cost()], 422)
        self.save([cost(period='day', paid_at=None)], 422)
        self.save([cost(currency='CNY', paid_at='0001-12-31')], 422)
        self.save([cost(original_amount='1.001')], 422)
        self.assertEqual(self.view()['total'], 0)
        row, = self.save([cost(currency='CNY', amount='200', cny_amount='99.00', credits_per_cny='333',
                                entry_id=500, entry_state='voided')])['cost_items']
        self.assertEqual((row['currency'], row['cny_amount'], row['credits_per_cny'], row['cny_per_usd'], row['entry_state']),
                         ('CNY', '1.01', '10', None, 'valid'))
        self.assertEqual(Decimal(row['amount']), Decimal('10.10'))
        self.assertNotEqual(row['entry_id'], 500)
        self.assertEqual(self.view()['summary']['expense'], '1.01')

    def test_new_currency_cost_needs_concrete_category_even_from_an_old_client(self):
        self.rates()
        for missing in (None, 'other_expense'):
            self.save([cost(category=missing)], 422)
        row = cost()
        del row['category']
        self.save([row], 422)
        self.assertEqual(self.view()['total'], 0)

    def test_platform_is_required_only_for_new_subscriptions_and_is_never_free_text(self):
        self.rates()
        old_input = cost()
        del old_input['subscription_platform']
        self.save([old_input], 422)
        self.save([cost(subscription_platform='my private subscription')], 422)
        row, = self.save([cost()])['cost_items']
        self.assertEqual(self.save([old_input])['cost_items'], [row])
        path = COSTS + '/' + row['cost_id']
        self.put(path, {'subscription_platform': None}, 422)
        self.assertIsNone(self.put(path, {'category': 'network'})['subscription_platform'])
        self.assertIsNone(self.view()['items'][0].get('subscription_platform'))
        self.put(path, {'category': 'subscription'}, 422)
        self.put(path, {'category': 'subscription', 'subscription_platform': 'opencode_go'})
        entry, = self.view()['items']
        self.assertEqual((entry['id'], entry['subscription_platform']), (row['entry_id'], 'opencode_go'))

    def test_unidentified_costs_that_only_differ_by_platform_cannot_be_guessed(self):
        self.rates()
        rows = [cost(), cost(subscription_platform='zhipu')]
        saved = self.save(rows)
        self.assertEqual(self.save(rows[::-1])['cost_items'], saved['cost_items'][::-1])
        missing = cost()
        del missing['subscription_platform']
        self.save([missing], 409)
        self.assertEqual(len(self.view()['items']), 2)

    def test_assign_concrete_category_without_repricing_or_duplicating_an_existing_payment(self):
        self.rates()
        unclassified, = self.save([cost()])['cost_items']
        # Simulate upgrading a pre-category settings document and its linked receipt.
        unclassified.pop('category')
        self.store.set_setting('pricing_settings', {'cost_items': [unclassified]})
        with self.store._db:
            self.store._db.execute("UPDATE cashbook_entries SET category='other_expense' WHERE id=?", (unclassified['entry_id'],))
        self.assertEqual(self.view()['items'][0]['category'], 'unclassified')
        self.rates(usd='9')
        changed = self.put(COSTS + '/' + unclassified['cost_id'], {'category': 'electricity'})
        self.assertEqual(changed['entry_id'], unclassified['entry_id'])
        old_client, = self.get(SETTINGS)['cost_items']
        old_client.pop('category')
        self.save([old_client])
        self.assertEqual(self.get(COSTS)['items'][0]['category'], 'electricity')
        view = self.view()
        entry, = view['items']
        self.assertEqual((entry['id'], entry['revision'], entry['original_amount'], entry['amount'], entry['cny_per_usd']),
                         (changed['entry_id'], 2, '1.01', '7.32', '7.25'))
        self.assertEqual(view['categories']['expense'], [{'category': 'electricity', 'amount': '7.32', 'actual_amount': '7.32'}])
        self.assertEqual(view['summary']['expense'], entry['amount'])
        history = self.get(f"{OPERATIONS}/entries/{entry['id']}/history")
        self.assertEqual(history[-1]['old']['category'], 'other_expense')
        self.assertEqual(history[-1]['new']['category'], 'electricity')

    def test_receipt_only_classification_reflects_on_an_unconverted_cost(self):
        self.rates()
        before, = self.save([cost()])['cost_items']
        before.pop('category')
        self.store.set_setting('pricing_settings', {'cost_items': [before]})
        with self.store._db:
            self.store._db.execute("UPDATE cashbook_entries SET category='other_expense' WHERE id=?", (before['entry_id'],))
        self.put(f"{OPERATIONS}/entries/{before['entry_id']}/cost-category", {'revision': 1, 'category': 'network'})
        self.assertEqual(self.get(COSTS)['items'][0]['category'], 'network')
        self.assertEqual(self.get(SETTINGS)['cost_items'][0]['category'], 'network')
        old_client = cost()
        del old_client['category'], old_client['subscription_platform']
        self.save([old_client])  # older currency editor, no ID or category
        self.assertEqual(self.view()['items'][0]['revision'], 2)
        self.assertEqual(self.view()['categories']['expense'], [{'category': 'network', 'amount': '7.32', 'actual_amount': '7.32'}])

    def test_cost_time_preserves_old_replays_and_rate_with_explicit_clear(self):
        self.rates()
        self.save([cost(period='month', paid_at=None, paid_time='10:30')], 422)
        self.save([cost(paid_time='26:00')], 422)
        saved = self.save([cost(paid_time='10:30')])
        row, = saved['cost_items']
        self.rates(usd='9.99')
        # Whole-document editors with or without an ID may not know about minutes.
        self.assertEqual(self.save([cost()]), saved)
        self.assertEqual(self.save([cost(cost_id=row['cost_id'])]), saved)
        self.assertEqual(self.view()['items'][0]['revision'], 1)
        path = COSTS + '/' + row['cost_id']
        self.put(path, {'paid_time': '12:00:00'}, 422)
        self.put(path, {'paid_time': '00:00'})
        self.put(path, {'name': '机房续费'})
        single, = self.view()['items']
        self.assertEqual((single['id'], single['paid_time'], single['note'], single['amount'], single['cny_per_usd']),
                         (row['entry_id'], '00:00', '机房续费', '7.32', '7.25'))
        self.assertIsNone(self.put(path, {'paid_time': None})['paid_time'])
        self.assertIsNone(self.view()['items'][0]['paid_time'])
        history = self.get(f"{OPERATIONS}/entries/{row['entry_id']}/history")
        self.assertEqual([r['new']['paid_time'] for r in history], ['10:30', '00:00', '00:00', None])

    def test_no_id_replay_reserves_explicit_minutes_before_omitted_minutes(self):
        self.rates()
        rows = [cost(), cost(paid_time=None), cost(paid_time=''), cost(paid_time='10:30')]
        saved = self.save(rows)['cost_items']
        self.assertEqual([r['paid_time'] for r in saved], ['00:07'] * 3 + ['10:30'])
        self.now = self.now.replace(minute=15)
        self.assertEqual(self.save(rows)['cost_items'], saved)
        self.assertEqual(self.get(SETTINGS)['cost_items'], saved)
        self.assertEqual([(item['paid_time'], item['revision']) for item in self.view()['items']],
                         [('10:30', 1)] + [('00:07', 1)] * 3)
        for ambiguous in (cost(), cost(paid_time=None), cost(paid_time='')):
            self.save([ambiguous], 409)
        self.save([])
        self.save(rows, 409)
        self.assertEqual(self.view()['total'], 4)

    def test_no_id_replay_preserves_ids_when_default_equals_an_explicit_minute(self):
        self.rates()
        rows = [cost(paid_time=None), cost(paid_time='00:07')]
        saved = self.save(rows)
        self.now = self.now.replace(minute=15)
        self.assertEqual(self.save(rows), saved)

    def test_cost_blank_replays_and_explicit_correction(self):
        self.rates()
        rows = [cost(cost_id='receipt', paid_time=None), cost(paid_time='00:00'), cost(paid_time='')]
        saved = self.save(rows)
        self.now = self.now.replace(minute=15)
        self.assertEqual(self.save(rows), saved)
        self.assertEqual(self.save(rows[::-1])['cost_items'], saved['cost_items'][::-1])
        self.assertEqual([(r['date'], r['paid_time'], r['revision']) for r in self.view()['items']],
                         [(DAY, '00:07', 1), (DAY, '00:07', 1), (DAY, '00:00', 1)])
        current = self.client.get(SETTINGS, headers=self.auth)
        edited = current.json()['cost_items']
        edited[-1]['paid_time'] = None
        self.save(edited, headers={'If-Match': current.headers['etag']})
        self.assertIsNone(self.put(COSTS + '/receipt', {'name': '无时间凭证'})['paid_time'])
        entry = next(r for r in self.view()['items'] if r['id'] == edited[-1]['entry_id'])
        self.assertIsNone(entry['paid_time'])

    def test_save_and_rename_leave_unknown_historical_cost_time_unknown(self):
        self.rates()
        saved = self.save([cost()])
        row, = saved['cost_items']
        row.pop('paid_time')
        self.store.set_setting('pricing_settings', saved)
        with self.store._db as db:
            db.execute('UPDATE cashbook_entries SET paid_time=NULL WHERE id=?', (row['entry_id'],))
        self.now = self.now.replace(minute=24)
        self.assertIsNone(self.save([cost(paid_time=None)])['cost_items'][0]['paid_time'])
        self.assertEqual(self.view()['items'][0]['revision'], 1)
        self.assertIsNone(self.put(COSTS + '/' + row['cost_id'], {'name': '旧凭证'})['paid_time'])
        receipt, = self.view()['items']
        self.assertEqual((receipt['id'], receipt['paid_time'], receipt['revision']), (row['entry_id'], None, 2))

    def test_no_id_replay_does_not_guess_between_costs_with_different_minutes(self):
        self.rates()
        rows = [cost(paid_time='05:45'), cost(paid_time='11:00')]
        saved = self.save(rows)
        self.assertEqual(self.save(rows[::-1])['cost_items'], saved['cost_items'][::-1])
        self.save([cost()], 409)
        self.assertEqual([r['paid_time'] for r in self.view()['items']], ['11:00', '05:45'])

    def test_budget_then_payment_retries_and_authoritative_correction(self):
        self.rates()
        draft = cost(period='month', paid_at=None, payment_icon='wechat', payment_method='微信')
        row, = self.save([draft])['cost_items']
        self.assertEqual(self.view()['total'], 0)
        self.assertEqual(self.get(COSTS)['items'][0]['status'], 'budget')
        self.assertEqual((row['cny_amount'], Decimal(row['amount'])), ('7.32', Decimal('73.20')))
        self.rates(usd='8')
        path = COSTS + '/' + row['cost_id']
        self.assertIsNone(row['paid_time'])
        self.now = self.now.replace(minute=18)
        payment = {'paid_at': DAY, 'paid_time': None}
        linked = self.put(path, payment)
        self.now = self.now.replace(minute=23)
        self.assertEqual(self.put(path, payment), linked)
        self.assertEqual(self.get(SETTINGS)['cost_items'][0]['paid_time'], '00:18')
        entry = self.view()['items'][0]
        self.assertEqual((linked['paid_time'], entry['paid_time'], entry['date']), ('00:18', '00:18', DAY))
        self.assertEqual((entry['id'], entry['amount'], entry['currency'], entry['original_amount'], entry['cny_per_usd']),
                         (linked['entry_id'], '7.32', 'USD', '1.01', '7.25'))
        update = {'original_amount': '2.01', 'payment_method': '新凭证'}
        for _ in range(2):
            self.put(path, update)
        self.assertEqual(self.view()['summary']['expense'], '16.08')
        self.assertEqual(self.view()['total'], 1)
        history = self.get(f"{OPERATIONS}/entries/{entry['id']}/history")
        self.assertEqual([(rev['action'], rev['new']['amount']) for rev in history], [('create', '7.32'), ('update', '16.08')])
        self.put(path, {'paid_at': None}, 409)
        changed = self.view()['items'][0]
        self.put(f"{OPERATIONS}/entries/{entry['id']}", {'date': DAY, 'direction': 'expense', 'category': 'other_expense',
                 'amount': '100', 'revision': changed['revision'], 'reason': 'correction'}, 409)
        resp = self.client.post(f"{OPERATIONS}/entries/{entry['id']}/void", headers=self.auth,
                                json={'revision': changed['revision'], 'reason': 'duplicate actual receipt'})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(self.get(COSTS)['items'][0]['status'], 'voided')
        self.assertEqual(self.put(path, update)['entry_state'], 'voided')
        self.assertEqual(self.view()['summary']['expense'], '0.00')
        saved = self.get(SETTINGS)
        self.save([])
        self.put(SETTINGS, saved, 409)  # delayed write after the budget was deleted cannot resurrect its payment
        self.assertEqual(self.view()['total'], 1)

    def test_same_document_with_no_ids_including_duplicates_replayed_safely(self):
        self.rates()
        first, = self.save([cost()])['cost_items']
        two = [cost(), cost()]
        saved = self.save([first, cost()])
        self.assertEqual(self.save([first, cost()]), saved)
        self.assertEqual(self.save(two), saved)
        self.assertEqual(self.view()['total'], 2)
        self.assertEqual(len({r['cost_id'] for r in saved['cost_items']}), 2)
        # An old client that keeps only classic fields does not detach or duplicate payments.
        classic = ('name', 'period', 'amount', 'paid_at', 'payment_icon', 'payment_method')
        self.assertEqual(self.save([{k: r[k] for k in classic} for r in saved['cost_items']]), saved)
        self.save([])
        self.save(two, 409)
        self.assertEqual(self.view()['total'], 2)

    def test_old_editor_cannot_guess_between_two_costs_with_different_categories(self):
        self.rates()
        saved = self.save([cost(category='servers'), cost(category='network')])
        ambiguous = cost()
        del ambiguous['category'], ambiguous['subscription_platform']
        self.save([ambiguous], 409)
        classic = ('name', 'amount', 'period', 'payment_icon', 'payment_method', 'paid_at')
        self.save([{key: saved['cost_items'][0][key] for key in classic}], 409)
        self.assertEqual(self.get(SETTINGS), saved)
        self.assertEqual(len(self.view()['categories']['expense']), 2)

    def test_edit_without_payment_id_cannot_detach_an_existing_payment(self):
        self.rates()
        original = self.save([cost()])
        item, = original['cost_items']
        classic = ('name', 'amount', 'period', 'paid_at', 'payment_icon', 'payment_method')
        self.save([{k: item[k] for k in classic} | {'name': 'renamed'}], 409)
        self.save([cost(name='renamed')], 409)
        self.assertEqual(self.get(SETTINGS), original)
        self.assertEqual(self.view()['total'], 1)
        self.assertEqual(len(self.get(f"{OPERATIONS}/entries/{item['entry_id']}/history")), 1)

    def test_legacy_confirm_uses_existing_row_without_booking_dates_implicitly(self):
        self.rates()
        legacy = {'name': 'electricity', 'amount': '123', 'period': 'day', 'paid_at': DAY, 'payment_icon': 'alipay'}
        self.store.set_setting('pricing_settings', {'cost_items': [legacy]})
        projection = self.client.get(COSTS, headers=self.auth)
        item, = projection.json()['items']
        self.assertEqual(item['status'], 'legacy')
        self.assertEqual(self.view()['total'], 0)
        path = COSTS + '/' + item['cost_id']
        for endpoint in (SETTINGS, COSTS):
            self.assertEqual(self.client.get(endpoint).status_code, 401)
        self.assertEqual(self.client.put(path, json={'currency': 'CNY', 'original_amount': '12.30'}).status_code, 401)
        self.put(path, {'currency': 'CNY'}, 422)
        self.put(path, {'currency': 'CNY', 'original_amount': '12.30'}, 422)
        data = {'currency': 'CNY', 'original_amount': '12.30', 'category': 'electricity'}
        self.put(path, data, 412, headers={'If-Match': '"stale"'})
        item = self.put(path, data, headers={'If-Match': projection.headers['etag']})
        self.assertEqual((item['name'], item['paid_at'], item['payment_icon'], item['status']), ('electricity', DAY, 'alipay', 'booked'))
        self.assertEqual(self.get(SETTINGS)['cost_items'][0]['cost_id'], item['cost_id'])
        self.assertEqual(self.put(path, data)['entry_id'], item['entry_id'])
        self.assertEqual(self.view()['total'], 1)

    def test_two_identical_legacy_rows_each_keep_their_own_confirmation(self):
        self.rates()
        legacy = {'name': 'power', 'period': 'month', 'amount': '10', 'paid_at': DAY}
        self.save([legacy, legacy])
        first, second = self.get(COSTS)['items']
        for row in (first, second):
            self.put(COSTS + '/' + row['cost_id'], {'currency': 'CNY', 'original_amount': '1', 'category': 'electricity'})
        self.assertEqual(self.view()['summary']['expense'], '2.00')
        self.assertEqual(len({row['entry_id'] for row in self.get(COSTS)['items']}), 2)

    def test_rollback_when_late_settings_write_fails_after_multiple_entry_writes(self):
        self.rates()
        self.store._db.execute("CREATE TRIGGER fail_cost_settings BEFORE INSERT ON settings WHEN new.key='pricing_settings' BEGIN SELECT RAISE(ABORT,'test abort'); END;")
        resp = self.client.put(SETTINGS, headers=self.auth, json={'cost_items': [cost(), cost(name='old server')]})
        self.assertEqual(resp.status_code, 500)
        for table in ('cashbook_entries', 'cashbook_revisions', 'pricing_cost_ids'):
            self.assertEqual(self.store._db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 0)
        self.assertIsNone(self.store.get_setting('pricing_settings'))
        self.assertFalse([a for a in self.store.audits() if a['action'].startswith(('cashbook.', 'pricing.'))])
        self.store._db.execute('DROP TRIGGER fail_cost_settings')
        self.save([cost(), cost(name='old server')])
        self.assertEqual(self.view()['total'], 2)


class CostScopeTests(unittest.TestCase):
    def test_switch_instances_cannot_reuse_payments_or_old_editor(self):
        store = Store(':memory:')
        self.addCleanup(store.close)
        site = 'https://first.example.test'
        book = Cashbook(store, lambda: site, lambda: 'UTC')
        settings = CostSettings(store, book, lambda: site, lambda: {'cny_per_usd': '7.25', 'credits_per_cny': '10'})
        doc = settings.save(PricingSettings(cost_items=[cost()]))
        first_id = doc['cost_items'][0]['entry_id']
        old_tag = settings.etag(doc)
        site = 'https://second.example.test'
        self.assertEqual(settings.read()['cost_items'], [])
        for tag, status in ((None, 409), (old_tag, 412)):
            with self.assertRaises(CashbookError) as failure:
                settings.save(PricingSettings.model_validate(doc), tag)
            self.assertEqual(failure.exception.status, status)
        second = settings.save(PricingSettings(cost_items=[cost()]))
        self.assertNotEqual(second['cost_items'][0]['entry_id'], first_id)
        site = 'https://first.example.test'
        self.assertEqual(settings.read(), doc)

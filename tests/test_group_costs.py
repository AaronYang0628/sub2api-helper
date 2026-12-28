"""Offline tests for helper/group_costs.py.

A standalone FastAPI router with a fake upstream and in-memory store: these tests do not
depend on the create_app() wiring, which is integrated separately. No real network.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count
import unittest

from fastapi import APIRouter, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from helper.cost_items import CostSettings
from helper.group_costs import GroupCosts
from helper.operations import Cashbook, Entry, EntryChange, EntryVoid
from helper.schemas import PricingSettings
from helper.store import Store
from helper.subscription_platforms import SUBSCRIPTION_PLATFORMS

TOKEN = 'group-costs-test-token'
SITE = 'https://sub2api.example.test'
OTHER_SITE = 'https://other.example.test'
ADMIN = '/_helper/api/admin/group-costs'
# 2026-12-31 in Asia/Shanghai; the rolling payment window is 2026-12-02 through 2026-12-31.
NOW = datetime(2026, 12, 30, 16, tzinfo=timezone.utc)
START, END = '2026-12-02', '2026-12-31'
ENTRY_KEYS = count(1)

GROUPS = [
    {'id': 3, 'name': '按量分组', 'platform': 'openai', 'status': 'active', 'subscription_type': 'standard', 'is_exclusive': False},
    {'id': 4, 'name': '第二分组', 'platform': 'openai', 'status': 'active', 'subscription_type': 'standard', 'is_exclusive': False},
    {'id': 5, 'name': '订阅分组', 'platform': 'openai', 'status': 'active', 'subscription_type': 'subscription', 'is_exclusive': False},
    {'id': 6, 'name': '专属分组', 'platform': 'openai', 'status': 'active', 'subscription_type': 'standard', 'is_exclusive': True},
    {'id': 7, 'name': '停用分组', 'platform': 'openai', 'status': 'disabled', 'subscription_type': 'standard', 'is_exclusive': False},
]


def public_pricing_groups(rows):
    # Same projection helper/app.py applies before any pricing or cost view.
    return [{key: row.get(key) for key in ('id', 'name', 'platform', 'subscription_type')}
            for row in rows if isinstance(row, dict) and type(row.get('id')) is int and row['id'] > 0
            and row.get('status') == 'active' and row.get('subscription_type') == 'standard'
            and row.get('is_exclusive') is False]


class FakeUpstream:
    def __init__(self, groups=None):
        self.groups = list(GROUPS if groups is None else groups)

    async def list_groups(self):
        return [dict(row) for row in self.groups]


def monthly(name='订阅月费', amount='300', currency='CNY', **change):
    row = {'name': name, 'category': 'subscription', 'subscription_platform': 'opendesign',
           'period': 'month', 'currency': currency, 'original_amount': amount}
    row.update(change)
    return row


def payment(amount, date=START, platform='openai', **fields):
    # One real subscription expense of the cash book, defaulting inside the window.
    if platform:
        fields.setdefault('subscription_platform', platform)
    return Entry(date=date, direction='expense', category='subscription', amount=amount, **fields)


def correction(entry, reason, **fields):
    base = {key: entry[key] for key in ('date', 'direction', 'category', 'amount', 'person',
                                        'payment_icon', 'payment_method', 'note', 'reference', 'order_id')}
    return EntryChange(**{**base, **fields}, revision=entry['revision'], reason=reason)


class Harness:
    def __init__(self):
        self.store = Store(':memory:')
        self.site = [SITE]
        self.now = NOW
        self.book = Cashbook(self.store, lambda: self.site[0], lambda: 'Asia/Shanghai')
        self.basis = {'credits_per_cny': '10', 'cny_per_usd': '7.25'}
        self.costs = CostSettings(self.store, self.book, lambda: self.site[0], lambda: self.basis, clock=lambda: self.now)
        self.group_costs = GroupCosts(self.store, self.costs, lambda: self.site[0])
        self.upstream = FakeUpstream()
        self.generation = [0]

        def admin(authorization: str = Header(default='')):
            if authorization != 'Bearer ' + TOKEN:
                raise HTTPException(401, 'unauthorized')

        def limit(request, category, count=30, seconds=60):
            return None

        admin_api = APIRouter()
        self.group_costs.install(admin_api, admin, self.upstream, public_pricing_groups,
                                 asyncio.Lock(), limit, lambda: self.generation[0])
        app = FastAPI()
        app.include_router(admin_api, prefix='/_helper/api/admin')
        # All concurrent HTTP calls must share the application event loop and its asyncio.Lock.
        self.client = TestClient(app, raise_server_exceptions=False)
        self.client.__enter__()

    def close(self):
        self.client.__exit__(None, None, None)
        self.store.close()

    def save_costs(self, rows):
        # CostSettings.save calls GroupCosts.invalidate_removed inside its own transaction,
        # so these tests exercise the same invalidation lifecycle production has.
        return self.costs.save(PricingSettings.model_validate({'cost_items': rows}))

    def monthly_cost_id(self, name='订阅月费', amount='300', currency='CNY'):
        doc = self.save_costs([monthly(name, amount, currency)])
        return doc['cost_items'][0]['cost_id']

    def rewrite_item(self, cost_id, **changes):
        rows = []
        for row in self.costs.read()['cost_items']:
            rows.append({**row, **changes} if row['cost_id'] == cost_id else row)
        return self.save_costs(rows)


class GroupCostsTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.client = self.h.client
        self.auth = {'Authorization': 'Bearer ' + TOKEN}

    def tearDown(self):
        self.h.close()

    def get(self, code=200, headers=None):
        resp = self.client.get(ADMIN, headers={**self.auth, **(headers or {})})
        self.assertEqual(resp.status_code, code, resp.text)
        return resp

    def put(self, body, tag='use-get', code=200, auth=True):
        headers = dict(self.auth) if auth else {}
        if tag == 'use-get':
            tag = self.get().headers['etag']
        if tag is not None:
            headers['If-Match'] = tag
        resp = self.client.put(ADMIN, headers=headers, json=body)
        self.assertEqual(resp.status_code, code, resp.text)
        return resp

    def link(self, group_id, cost_id=None, percent='100', fixed=None, platforms=None):
        shares = [] if cost_id is None else [{'cost_id': cost_id, 'percent': percent}]
        body = {'group_id': group_id, 'fixed_cny': fixed, 'shares': shares}
        if platforms is not None:
            body['platforms'] = platforms
        return self.put(body)

    def allocation(self, group_id):
        body = self.get().json()
        return next((row for row in body['allocations'] if row['group_id'] == group_id), None)

    def summary(self, group_id, stats, basis=None):
        basis = {'credits_per_cny': '10', 'cny_per_usd': '7.25', 'effective_at': None} if basis is None else basis
        groups = public_pricing_groups(self.h.upstream.groups)
        return self.h.group_costs.summary(group_id, stats, basis, groups, eligible_ids={g['id'] for g in groups})

    # ---- cash book fixtures: real entries through the local Cashbook, never raw SQL ----

    def pay(self, amount, **fields):
        return asyncio.run(self.h.book.create(payment(amount, **fields), 'pay-' + str(next(ENTRY_KEYS))))

    def correct(self, entry, reason, **fields):
        return asyncio.run(self.h.book.update(entry['id'], correction(entry, reason, **fields)))

    def void(self, entry):
        return asyncio.run(self.h.book.void(entry['id'], EntryVoid(revision=entry['revision'], reason='测试作废')))

    def platform_row(self, platform):
        return next(row for row in self.get().json()['subscriptions'] if row['platform'] == platform)

    def test_break_even_example_from_the_plan(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        rows = [{'model': 'a', 'cost': 4000, 'actual_cost': 2400}, {'model': 'b', 'cost': 2000, 'actual_cost': 600}]
        result = self.summary(3, rows)
        # 300 yuan x 10 credits per yuan / 6000 standard credits = 0.5; actual is 3000 / 6000.
        self.assertEqual(result, {'break_even_multiplier': '0.5', 'suggested_multiplier': '0.5',
                                  'lower_multiplier': None, 'upper_multiplier': None, 'status': 'balanced',
                                  'source': 'template', 'monthly_cny': '300.00', 'credits_per_cny': '10',
                                  'standard_credits': '6000.00', 'actual_credits': '3000.00', 'effective_multiplier': '0.5',
                                  'actual_cny': '300.00', 'fee_comparison': '=', 'difference_cny': '0.00',
                                  'coverage_percent': '100.00', 'reason': ''})

    def overhead(self, amount, category='servers', **fields):
        entry = Entry(date=START, direction='expense', category=category, amount=amount, **fields)
        return asyncio.run(self.h.book.create(entry, 'expense-' + str(next(ENTRY_KEYS))))

    def test_overhead_uses_full_public_directory_and_invalidates_editor(self):
        self.h.upstream.groups.extend([GROUPS[1], {**GROUPS[0], 'platform': 'gemini', 'id': 8},
                                       {**GROUPS[1], 'id': 9}])
        service = self.h.group_costs
        span = (START, END)
        self.assertFalse(service.has_overhead(span))
        before = self.link(3, fixed='300')
        self.assertNotIn('overhead', before.json())
        self.overhead('80', discounted_amount='20', note='not-a-pricing-field')
        self.overhead('30')
        self.overhead('10', 'fees')
        self.assertTrue(service.has_overhead(span))
        self.put({'group_id': 3, 'fixed_cny': '400'}, tag=before.headers['etag'], code=412)
        expected = {'total_cny': '120.00', 'group_count': 4, 'share_cny': '30.00', 'categories': [
            {'category': 'servers', 'name': '服务器', 'entries': 2, 'amount_cny': '110.00'},
            {'category': 'fees', 'name': '手续费', 'entries': 1, 'amount_cny': '10.00'}]}
        self.assertEqual(self.get().json()['overhead'], expected)
        visible = public_pricing_groups(GROUPS[:1])
        payload = {'models': [{'cost': 6000, 'actual_cost': 3100}]}
        result = service.usage_summary(3, payload, span, visible, eligible_ids={3, 4, 8, 9})
        self.assertEqual(result, self.read_estimate(payload))
        self.assertEqual(result['overhead'], expected)
        self.assertEqual((result['base_monthly_cny'], result['monthly_cny']), ('300.00', '330.00'))
        self.assertEqual((result['break_even_multiplier'], result['suggested_multiplier'], result['status']),
                         ('0.55', '0.55', 'loss'))
        self.assertEqual((result['difference_cny'], result['coverage_percent']), ('-20.00', '93.94'))
        self.h.now += timedelta(days=1)
        self.assertFalse(service.has_overhead(service._span()))
        self.assertNotIn('overhead', self.get().json())
        result = self.summary(3, payload['models'])
        self.assertNotIn('base_monthly_cny', result)
        self.assertEqual(result['monthly_cny'], '300.00')

    def test_overhead_never_falls_back_to_viewers_directory(self):
        self.pay('500')
        self.link(3, platforms=[{'platform': 'openai', 'percent': '60'}])
        visible = public_pricing_groups(GROUPS[:1])
        payload = {'models': [{'cost': 6000, 'actual_cost': 3000}]}
        estimate = self.h.group_costs.usage_summary
        self.assertEqual(estimate(3, payload, (START, END), visible, eligible_ids=None)['monthly_cny'], '300.00')
        self.overhead('120')  # may arrive after a negative preflight
        for ids, count in ((None, None), (set(), 0), ({4}, 1)):
            with self.subTest(ids=ids):
                result = estimate(3, payload, (START, END), visible, eligible_ids=ids)
                self.assert_no_estimate(result)
                self.assertEqual(result['overhead']['group_count'], count)
                self.assertIsNone(result['overhead']['share_cny'])
                self.assertIsNone(result['monthly_cny'])
                self.assertEqual(result['base_monthly_cny'], '300.00')
                self.assertEqual(result['cost_breakdown'][0]['paid_cny'], '500.00')
                self.assertEqual(result['effective_multiplier'], '0.5')
                self.assertIn('全站公开按量分组', result['reason'])

    def test_overhead_cannot_replace_a_missing_or_cleared_base(self):
        self.overhead('120')
        self.link(3, self.h.monthly_cost_id(), percent='50')
        result = self.read_estimate()
        self.assertEqual((result['base_monthly_cny'], result['monthly_cny']), ('150.00', '210.00'))
        for platforms in ([{'platform': 'openai', 'percent': '50'}], []):
            response = self.link(3, platforms=platforms).json()
            result = self.read_estimate()
            self.assertEqual(result['overhead'], response['overhead'])
            self.assertEqual(result['overhead']['share_cny'], '60.00')
            self.assertIsNone(result['base_monthly_cny'])
            self.assertIsNone(result['monthly_cny'])
            self.assertTrue(result['reason'])
            self.assert_no_estimate(result)

    def test_annual_and_overhead_share_round_only_after_adding(self):
        self.h.upstream.groups.append({**GROUPS[0], 'id': 8})
        self.pay('200', date='2026-07-01')
        self.overhead('20')
        self.link(3, platforms=[{'platform': 'openai', 'percent': '100', 'annual': True}])
        # (200 / 12 + 20 / 3) × 9 = 210 exactly. Adding the displayed shares
        # would suggest 0.501 at 420 and report a loss at exactly 210.
        for usage, actual, suggestion, status in [(420, 210, '0.5', 'balanced'),
                                                   (419.999999999, 217, '0.501', 'balanced'),
                                                   (420, 217.000000001, '0.5', 'profit')]:
            with self.subTest(usage=usage, actual=actual):
                result = self.summary(3, [{'cost': usage, 'actual_cost': actual}], {'credits_per_cny': '9'})
                self.assertEqual((result['base_monthly_cny'], result['overhead']['share_cny'], result['monthly_cny']),
                                 ('16.66666667', '6.66666667', '23.33333333'))
                self.assertEqual((result['break_even_multiplier'], result['suggested_multiplier'], result['status']),
                                 ('0.5', suggestion, status))
                if actual == 210:
                    self.assertEqual((result['difference_cny'], result['coverage_percent']), ('0.00', '100.00'))

    def test_compare_actual_deduction_with_monthly_fee_before_rounding(self):
        # 1000 / 12 = 83.33333333…; even amounts identical at eight places can differ.
        self.pay('1000')
        self.put({'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '100', 'annual': True}],
                  'lower_multiplier': '0.8', 'upper_multiplier': '0.9'})
        for paid, sign, status in [(0, '<', 'loss'), (833.3333333, '<', 'loss'),
                                   (833.3333334, '>', 'balanced'), (1000, '>', 'profit')]:
            with self.subTest(paid=paid):
                result = self.summary(3, [{'cost': 1000, 'actual_cost': paid}])
                self.assertEqual((result['fee_comparison'], result['status']), (sign, status))
                self.assertEqual(Decimal(result['coverage_percent']).compare(100), -1 if sign == '<' else 1)
                self.assertEqual(Decimal(result['difference_cny']).compare(0), -1 if sign == '<' else 1)
        self.assertIsNone(self.summary(4, [{'cost': 1000, 'actual_cost': 800}])['fee_comparison'])
        self.assertIsNone(self.summary(3, [{'cost': 1000, 'actual_cost': 800}], basis={})['fee_comparison'])
        self.assertIsNone(self.summary(3, [{'cost': 1000}])['fee_comparison'])

    def test_multiple_shares_add_up_but_fixed_cannot_duplicate_linked_costs(self):
        items = self.h.save_costs([monthly(), monthly('另一份月费', '100')])['cost_items']
        shares = [{'cost_id': item['cost_id'], 'percent': pct} for item, pct in zip(items, ['50', '100'])]
        self.put({'group_id': 3, 'fixed_cny': '150', 'shares': shares}, code=422)
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': shares})
        result = self.summary(3, [{'model': 'a', 'cost': 5000, 'actual_cost': 5000}])
        self.assertEqual((result['source'], result['monthly_cny']), ('template', '250.00'))
        self.assertEqual(result['break_even_multiplier'], '0.5')
        self.assertEqual(result['effective_multiplier'], '1')

    def assert_no_estimate(self, result):
        for field in ('status', 'break_even_multiplier', 'suggested_multiplier', 'difference_cny', 'coverage_percent'):
            self.assertIsNone(result[field], field)

    def test_summary_without_any_configuration_still_explains_itself(self):
        rows = [{'model': 'a', 'cost': 100, 'actual_cost': 50}]
        for group_id in (3, 4):
            result = self.summary(group_id, rows)
            self.assertIsNone(result['source'])
            self.assertIsNone(result['monthly_cny'])
            self.assert_no_estimate(result)
            self.assertEqual(result['effective_multiplier'], '0.5')
            self.assertEqual((result['standard_credits'], result['actual_credits']), ('100.00', '50.00'))
            self.assertEqual(result['credits_per_cny'], '10')
            self.assertEqual(result['reason'], '未配置该分组的月费')

    def test_missing_basis_blocks_only_the_break_even_multiplier(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        rows = [{'model': 'a', 'cost': 100, 'actual_cost': 50}]
        result = self.summary(3, rows, basis={'credits_per_cny': None, 'cny_per_usd': None, 'effective_at': None})
        self.assertEqual(result['monthly_cny'], '300.00')
        self.assertEqual(result['effective_multiplier'], '0.5')
        self.assertIsNone(result['credits_per_cny'])
        self.assertIsNone(result['actual_cny'])
        self.assert_no_estimate(result)
        self.assertEqual(result['reason'], '未设置每元额度换算基准')

    def test_no_usage_and_zero_cost_never_divide_by_zero(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        for rows in ([], [{'model': 'a', 'cost': 0, 'actual_cost': 0}], [{'model': 'a', 'cost': 0, 'actual_cost': 5}]):
            with self.subTest(rows=rows):
                result = self.summary(3, rows)
                self.assertEqual(result['standard_credits'], '0.00')
                self.assertIsNone(result['effective_multiplier'])
                self.assert_no_estimate(result)
                self.assertEqual(result['reason'], '统计期间没有计费用量，无法计算倍率')

    def test_abnormal_or_incomplete_stats_null_everything_derived_from_them(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        bad_rows = [
            [{'model': 'a', 'cost': -1, 'actual_cost': 0}],
            [{'model': 'a', 'cost': 1}],
            [{'model': 'a', 'cost': 1, 'actual_cost': None}],
            [{'model': 'a', 'cost': float('nan'), 'actual_cost': 0}],
            [{'model': 'a', 'cost': 1, 'actual_cost': float('inf')}],
            [{'model': 'a', 'cost': True, 'actual_cost': 0}],
            [{'model': 'a', 'cost': '100', 'actual_cost': 0}],
            ['not-a-dict'],
        ]
        for rows in bad_rows:
            with self.subTest(rows=rows):
                result = self.summary(3, rows)
                self.assertIsNone(result['standard_credits'])
                self.assertIsNone(result['actual_credits'])
                self.assertIsNone(result['effective_multiplier'])
                self.assert_no_estimate(result)
                self.assertIn('用量统计数据异常或不完整', result['reason'])
                self.assertEqual(result['monthly_cny'], '300.00')  # the fee itself is still known

    def test_decimal_summation_does_not_inherit_float_error(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        rows = [{'model': 'a', 'cost': 0.1, 'actual_cost': 0.05}, {'model': 'b', 'cost': 0.2, 'actual_cost': 0.1}]
        result = self.summary(3, rows)
        self.assertEqual(result['standard_credits'], '0.30')
        self.assertEqual(result['actual_credits'], '0.15')
        self.assertEqual(result['effective_multiplier'], '0.5')
        # 300 x 10 / 0.3 = 10000 exactly; models without reference prices stay in the sum.
        self.assertEqual(result['break_even_multiplier'], '10000')

    def test_group_conversion_does_not_multiply_by_the_display_rate(self):
        # 1.2345674 rounds to 1.234567, but the missing fraction is 4 whole credits.
        self.link(3, fixed='1000')
        result = self.summary(3, [{'cost': 10_000_000, 'actual_cost': 12_345_674}])
        self.assertEqual(result['effective_multiplier'], '1.234567')
        self.assertEqual(result['actual_cny'], '1234567.40')
        self.assertEqual(result['break_even_multiplier'], '0.001')

    def test_reason_combines_independent_gaps_in_a_fixed_order(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        self.h.rewrite_item(cost_id, period='year')
        result = self.summary(3, [], basis={'credits_per_cny': None, 'cny_per_usd': None, 'effective_at': None})
        self.assertEqual(result['reason'], '存在已失效的成本关联，需重新关联后才能计算月费；统计期间没有计费用量，无法计算倍率')
        self.assertIsNone(result['monthly_cny'])

    def test_get_shape_lists_only_public_standard_groups_and_monthly_templates(self):
        self.h.save_costs([
            monthly(),
            monthly('年费模板', period='year'),
            monthly('日费模板', period='day', paid_at='2025-03-05'),
            monthly('美元月费', amount='100', currency='USD'),
            monthly('电费月费', category='electricity', subscription_platform=None),
        ])
        body = self.get().json()
        self.assertEqual(set(body), {'groups', 'items', 'allocations', 'start_date', 'end_date', 'subscriptions',
                                     'annual_start_date'})
        self.assertEqual((body['start_date'], body['end_date']), (START, END))
        # Earliest payment date still inside its annual coverage today: 2026-12-31 minus one
        # year plus one day, because the anniversary itself is already expired.
        self.assertEqual(body['annual_start_date'], '2026-01-01')
        self.assertEqual([group['id'] for group in body['groups']], [3, 4])
        for group in body['groups']:
            self.assertEqual(set(group), {'id', 'name'})
        names = {item['name'] for item in body['items']}
        self.assertEqual(names, {'订阅月费', '美元月费'})  # only monthly subscription templates
        for item in body['items']:
            self.assertEqual(set(item), {'cost_id', 'name', 'cny_amount'})
        usd = next(item for item in body['items'] if item['name'] == '美元月费')
        self.assertEqual(usd['cny_amount'], '725.00')
        self.assertEqual(body['allocations'], [])
        # Every official platform is listed in the catalog order; without receipts it has no estimate.
        self.assertEqual([row['platform'] for row in body['subscriptions']], list(SUBSCRIPTION_PLATFORMS))
        self.assertEqual({row['platform']: (row['name'], row['paid_cny'], row['entries']) for row in body['subscriptions']},
                         {key: (name, None, 0) for key, name in SUBSCRIPTION_PLATFORMS.items()})
        # The annual fields are always present even before anything is configured or paid.
        self.assertEqual({row['platform']: (row['annual'], row['annual_paid_cny'], row['annual_entries'])
                          for row in body['subscriptions']},
                         {key: (False, None, 0) for key in SUBSCRIPTION_PLATFORMS})
        self.assertIn('"', self.get().headers['etag'])

    def test_put_requires_if_match_and_rejects_stale_versions(self):
        cost_id = self.h.monthly_cost_id()
        body = {'group_id': 3, 'fixed_cny': None, 'shares': [{'cost_id': cost_id, 'percent': '100'}]}
        resp = self.client.put(ADMIN, headers=self.auth, json=body)
        self.assertEqual(resp.status_code, 428, resp.text)
        self.assertIsNotNone(self.put(body, tag='"obsolete"', code=412))
        stale = self.get().headers['etag']
        saved = self.put(body)
        self.assertIn('ETag', saved.headers)
        self.assertNotEqual(saved.headers['etag'], stale)
        fresh = self.get().headers['etag']
        self.assertEqual(saved.headers['etag'], fresh)
        # The response carries the complete configuration, exactly as GET projects it.
        self.assertEqual(saved.json(), self.get().json())
        self.put({'group_id': 3, 'fixed_cny': '50', 'shares': []}, tag=stale, code=412)
        self.assertIsNotNone(self.put({'group_id': 3, 'fixed_cny': '50', 'shares': []}, tag=fresh))

    def test_etag_covers_cost_item_versions(self):
        cost_id = self.h.monthly_cost_id()
        stale = self.get().headers['etag']
        self.h.rewrite_item(cost_id, original_amount='450')
        self.assertNotEqual(self.get().headers['etag'], stale)
        self.put({'group_id': 3, 'fixed_cny': '50', 'shares': []}, tag=stale, code=412)

    def test_estimate_never_loads_receipts_or_plans_for_each_monthly_item(self):
        from unittest.mock import patch
        items = self.h.save_costs([monthly(f'成本 {n}') for n in range(35)])['cost_items']
        self.link(3, items[0]['cost_id'])
        with patch.object(self.h.book, '_cost_receipt', side_effect=AssertionError('not a receipt query')), \
                patch.object(self.h.costs, '_plan', side_effect=AssertionError('not a schedule query')):
            self.assertEqual(self.summary(3, [{'cost': 6000, 'actual_cost': 3000}])['break_even_multiplier'], '0.5')
            self.assertEqual(len(self.get().json()['items']), 35)

    def test_template_amount_change_recomputes_without_relinking(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        self.h.rewrite_item(cost_id, original_amount='450')
        share = self.allocation(3)['shares'][0]
        self.assertNotIn('invalid', share)
        result = self.summary(3, [{'model': 'a', 'cost': 1000, 'actual_cost': 500}])
        self.assertEqual(result['monthly_cny'], '450.00')

    def test_invalidated_share_needs_relinking_and_never_revives_quietly(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        self.assertNotIn('invalid', self.allocation(3)['shares'][0])
        self.h.rewrite_item(cost_id, period='year')
        share = self.allocation(3)['shares'][0]
        self.assertEqual((share['cost_id'], share['percent'], share.get('invalid')), (cost_id, '100', True))
        result = self.summary(3, [{'model': 'a', 'cost': 1000, 'actual_cost': 500}])
        self.assertIsNone(result['monthly_cny'])
        self.assertIsNone(result['break_even_multiplier'])
        self.assertEqual(result['effective_multiplier'], '0.5')
        self.assertEqual(result['reason'], '存在已失效的成本关联，需重新关联后才能计算月费')
        # Back to a monthly template: the item itself is valid again, the association is not.
        self.h.rewrite_item(cost_id, period='month', billing_month=None)
        self.assertTrue(self.allocation(3)['shares'][0].get('invalid'))
        self.assertIsNone(self.summary(3, [{'model': 'a', 'cost': 1000, 'actual_cost': 500}])['monthly_cny'])
        # Only an explicit re-association restores it.
        self.link(3, cost_id)
        self.assertNotIn('invalid', self.allocation(3)['shares'][0])
        self.assertEqual(self.summary(3, [{'model': 'a', 'cost': 1000, 'actual_cost': 500}])['monthly_cny'], '300.00')

    def test_unobserved_flip_flop_still_requires_relinking(self):
        # No read of any kind happens between the two template edits: the invalidation is
        # written inside the save transaction itself, so the round trip cannot revive the share.
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        self.h.rewrite_item(cost_id, period='year')
        self.h.rewrite_item(cost_id, period='month')
        share = self.allocation(3)['shares'][0]
        self.assertTrue(share.get('invalid'))
        rows = [{'model': 'a', 'cost': 1000, 'actual_cost': 500}]
        self.assertIsNone(self.summary(3, rows)['monthly_cny'])
        self.assertIn('需重新关联', self.summary(3, rows)['reason'])
        self.link(3, cost_id)  # explicit re-association is the only way back
        self.assertNotIn('invalid', self.allocation(3)['shares'][0])
        self.assertEqual(self.summary(3, rows)['monthly_cny'], '300.00')

    def test_broken_shares_free_their_budget_but_block_relinking_sums(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id, percent='60')
        self.h.rewrite_item(cost_id, period='year')
        self.assertTrue(self.allocation(3)['shares'][0].get('invalid'))  # observed while invalid: sticky
        self.h.rewrite_item(cost_id, period='month', billing_month=None)  # broken but linkable again
        # A broken share contributes nothing, so group 4 may use the item's full budget.
        self.link(4, cost_id, percent='100')
        # Re-associating group 3 is now validated against group 4's effective share.
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': [{'cost_id': cost_id, 'percent': '60'}]}, code=409)
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': []}, code=200)  # unlinking stays allowed

    def test_deleted_item_cannot_be_kept_or_recreated_under_the_old_association(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        self.h.save_costs([])
        share = self.allocation(3)['shares'][0]
        self.assertTrue(share.get('invalid'))
        self.assertIsNone(self.summary(3, [{'model': 'a', 'cost': 1, 'actual_cost': 1}])['monthly_cny'])
        # Keeping the deleted id in a write is rejected; removing the dead link works.
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': [{'cost_id': cost_id, 'percent': '100'}]}, code=422)
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': []})
        self.assertIsNone(self.allocation(3))
        # An identical new template may not inherit the old cost id, so it can never revive either.
        with self.assertRaises(Exception) as failure:
            self.h.save_costs([monthly()])
        self.assertIn('成本项标识已使用', str(failure.exception))

    def test_shared_item_budget_across_groups_is_capped_at_100_percent(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id, percent='60')
        self.put({'group_id': 4, 'fixed_cny': None, 'shares': [{'cost_id': cost_id, 'percent': '50'}]}, code=409)
        self.assertIsNone(self.allocation(4))
        self.link(4, cost_id, percent='40')
        # Exactly 100 percent across the two groups is allowed.
        self.assertEqual(self.allocation(4)['shares'][0]['percent'], '40')
        # Updating one group re-checks the sum excluding its own previous shares.
        self.link(3, cost_id, percent='60')
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': [{'cost_id': cost_id, 'percent': '61'}]}, code=409)

    def test_only_public_standard_groups_are_writable(self):
        for group_id in (5, 6, 7, 999):
            with self.subTest(group_id=group_id):
                self.put({'group_id': group_id, 'fixed_cny': '100', 'shares': []}, code=403)
        self.assertIsNotNone(self.link(3, fixed='100'))

    def test_stale_group_allocation_can_only_be_unlinked(self):
        self.link(3, fixed='100')
        self.h.upstream.groups = [row for row in self.h.upstream.groups if row['id'] != 3]
        # The allocation survives in the projection so the administrator can clean it up.
        self.assertEqual(self.allocation(3)['fixed_cny'], '100.00')
        self.put({'group_id': 3, 'fixed_cny': '200', 'shares': []}, code=403)
        # A group without a stored allocation is not confirmed as ever belonging here.
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': []}, code=200)  # complete unlink of the stored row
        self.assertIsNone(self.allocation(3))
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': []}, code=403)  # nothing left to unlink

    def test_input_validation(self):
        cost_id = self.h.monthly_cost_id()
        share = {'cost_id': cost_id, 'percent': '100'}
        platform = {'platform': 'openai', 'percent': '60'}
        meter = {'lower_multiplier': '0.4', 'upper_multiplier': '0.6'}
        for body in (
            {'group_id': 3, 'fixed_cny': 0, 'shares': []},
            {'group_id': 3, 'fixed_cny': -1, 'shares': []},
            {'group_id': 3, 'fixed_cny': '10.001', 'shares': []},
            {'group_id': 3, 'fixed_cny': None, 'shares': [{**share, 'percent': 0}]},
            {'group_id': 3, 'fixed_cny': None, 'shares': [{**share, 'percent': -5}]},
            {'group_id': 3, 'fixed_cny': None, 'shares': [{**share, 'percent': 101}]},
            {'group_id': 3, 'fixed_cny': None, 'shares': [{**share, 'percent': '33.333'}]},
            {'group_id': 3, 'fixed_cny': None, 'shares': [share, share]},
            {'group_id': 3, 'fixed_cny': None, 'shares': [{'cost_id': 'bad id!', 'percent': '100'}]},
            {'group_id': 3.5, 'fixed_cny': None, 'shares': []},
            {'group_id': 3, 'fixed_cny': None, 'shares': [], 'unexpected': 1},
            # Platform shares: mutual exclusion, duplicates, unknown platforms and percent precision.
            {'group_id': 3, 'fixed_cny': '100', 'platforms': [platform]},
            {'group_id': 3, 'shares': [share], 'platforms': [platform]},
            {'group_id': 3, 'platforms': [platform, platform]},
            {'group_id': 3, 'platforms': [{'platform': 'not-a-platform', 'percent': '60'}]},
            {'group_id': 3, 'platforms': [{**platform, 'percent': 0}]},
            {'group_id': 3, 'platforms': [{**platform, 'percent': 101}]},
            {'group_id': 3, 'platforms': [{**platform, 'percent': '33.333'}]},
            # The meter band: paired, ordered, bounded, six decimal places, and only with a cost source.
            {'group_id': 3, 'fixed_cny': '100', 'lower_multiplier': '0.4'},
            {'group_id': 3, 'fixed_cny': '100', 'upper_multiplier': '0.6'},
            {'group_id': 3, 'fixed_cny': '100', 'lower_multiplier': '0.6', 'upper_multiplier': '0.4'},
            {'group_id': 3, 'fixed_cny': '100', 'lower_multiplier': '0.5', 'upper_multiplier': '0.5'},
            {'group_id': 3, 'fixed_cny': '100', 'lower_multiplier': '-0.1', 'upper_multiplier': '0.6'},
            {'group_id': 3, 'fixed_cny': '100', 'lower_multiplier': '0', 'upper_multiplier': '1000000001'},
            {'group_id': 3, 'fixed_cny': '100', 'lower_multiplier': '0.1234567', 'upper_multiplier': '1'},
            {'group_id': 3, **meter},  # unlink carries no band
            {'group_id': 3, 'platforms': [platform], 'lower_multiplier': '0.4', 'upper_multiplier': '0.6', 'public_meter': 1},
            {'group_id': 3, 'platforms': [platform], 'lower_multiplier': '0.4', 'upper_multiplier': '0.6', 'public_meter': 'true'},
            {'group_id': 3, 'public_meter': True},  # needs a source, but no legacy band
            {'group_id': 3, 'fixed_cny': '100', 'public_meter': False, 'public_details': True},
            {'group_id': 3, 'fixed_cny': '100', 'public_details': True},
            # The annual cycle flag is a strict boolean: coercion from numbers, text or null never passes.
            {'group_id': 3, 'platforms': [{**platform, 'annual': 1}]},
            {'group_id': 3, 'platforms': [{**platform, 'annual': 0}]},
            {'group_id': 3, 'platforms': [{**platform, 'annual': 'true'}]},
            {'group_id': 3, 'platforms': [{**platform, 'annual': None}]},
        ):
            with self.subTest(body=body):
                self.put(body, code=422)
        for field in ('public_meter', 'public_details'):
            for invalid in (0, 1, None, 'true', 'false'):
                with self.subTest(field=field, invalid=invalid):
                    body = {'group_id': 3, 'fixed_cny': '100', 'public_meter': True}
                    self.put({**body, field: invalid}, code=422)
        self.assertEqual(self.get().json()['allocations'], [])
        # Boundary values that must be accepted: zero lower bound, six places, 100 percent, trailing zeros.
        accepted = {'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '100.00'}],
                    'lower_multiplier': '0', 'upper_multiplier': '0.000001', 'public_meter': False}
        self.put(accepted)
        row = self.allocation(3)
        self.assertEqual((row['platforms'], row['lower_multiplier'], row['upper_multiplier'], row['public_meter']),
                         ([{'platform': 'openai', 'percent': '100'}], '0', '0.000001', False))
        top = {'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '100'}], 'lower_multiplier': '999999999.999999',
               'upper_multiplier': '1000000000', 'public_meter': True}
        self.put(top)
        row = self.allocation(3)
        self.assertEqual((row['lower_multiplier'], row['upper_multiplier'], row['public_meter']), ('999999999.999999', '1000000000', True))

    def test_switching_to_fixed_replaces_links(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        self.put({'group_id': 3, 'fixed_cny': '100', 'shares': []})
        allocation = self.allocation(3)
        self.assertEqual((allocation['fixed_cny'], allocation['shares']), ('100.00', []))
        self.assertEqual(self.summary(3, [{'model': 'a', 'cost': 100, 'actual_cost': 10}])['monthly_cny'], '100.00')

    def test_repeated_identical_writes_are_idempotent_and_audited_once(self):
        cost_id = self.h.monthly_cost_id()
        body = {'group_id': 3, 'fixed_cny': None, 'shares': [{'cost_id': cost_id, 'percent': '100'}]}
        first = self.put(body).headers['etag']
        self.assertEqual(self.put(body).headers['etag'], first)
        audits = [row for row in self.h.store.audits() if row['action'] == 'group_costs.update']
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]['target'], '3')

    def test_configuration_is_scoped_to_the_bound_site(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        self.h.site[0] = OTHER_SITE
        body = self.get().json()
        self.assertEqual(body['allocations'], [])
        self.assertEqual(body['items'], [])  # cost items of the other site are not adopted either
        self.assertTrue(all(row['paid_cny'] is None for row in body['subscriptions']))  # payments neither
        self.link(3, fixed='88')  # a fixed fee needs no cost items of this site
        self.h.site[0] = SITE
        self.assertEqual(self.allocation(3)['shares'][0]['cost_id'], cost_id)
        self.assertIsNone(self.allocation(3)['fixed_cny'])
        self.h.site[0] = OTHER_SITE
        self.assertEqual(self.allocation(3)['fixed_cny'], '88.00')
        self.h.site[0] = ''
        self.get(code=409)

    def test_management_requires_the_admin_dependency(self):
        self.assertEqual(self.client.get(ADMIN).status_code, 401)
        self.assertEqual(self.client.put(ADMIN, json={'group_id': 3, 'fixed_cny': '1', 'shares': []}).status_code, 401)

    def concurrent_writes(self, body):
        # Both groups write at once with the one ETag read beforehand: exactly one must win,
        # and the losing write must change nothing at all. Returns (winner, loser) of groups 3 and 4.
        import threading
        tag = self.get().headers['etag']
        results = {}

        def write(group_id):
            results[group_id] = self.client.put(ADMIN, headers={**self.auth, 'If-Match': tag}, json=body(group_id))

        threads = [threading.Thread(target=write, args=(group_id,)) for group_id in (3, 4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        statuses = sorted(results[group_id].status_code for group_id in (3, 4))
        self.assertEqual(statuses, [200, 412], {group_id: results[group_id].text for group_id in results})
        winner = 3 if results[3].status_code == 200 else 4
        return winner, 7 - winner

    def test_concurrent_writes_with_one_version_leave_the_budget_intact(self):
        cost_id = self.h.monthly_cost_id()
        body = lambda group_id: {'group_id': group_id, 'fixed_cny': None, 'shares': [{'cost_id': cost_id, 'percent': '60'}]}
        winner, loser = self.concurrent_writes(body)
        self.assertEqual(self.allocation(winner)['shares'], [{'cost_id': cost_id, 'percent': '60'}])
        self.assertIsNone(self.allocation(loser))

    def test_concurrent_platform_writes_with_one_version_leave_the_budget_intact(self):
        body = lambda group_id: {'group_id': group_id, 'platforms': [{'platform': 'openai', 'percent': '60'}]}
        winner, loser = self.concurrent_writes(body)
        self.assertEqual(self.allocation(winner)['platforms'], [{'platform': 'openai', 'percent': '60'}])
        self.assertIsNone(self.allocation(loser))
        # The winner's 60 percent is reserved even though no payment exists: 41 more never fits.
        self.put({'group_id': loser, 'platforms': [{'platform': 'openai', 'percent': '41'}]}, code=409)
        self.link(loser, platforms=[{'platform': 'openai', 'percent': '40'}])

    def test_binding_generation_change_rejects_in_flight_requests(self):
        self.h.monthly_cost_id()
        tag = self.get().headers['etag']
        original = self.h.upstream.list_groups

        async def rebinding_list_groups():
            self.h.generation[0] += 1  # the rebind lands while the group directory is read
            return await original()

        self.h.upstream.list_groups = rebinding_list_groups
        self.get(code=409)
        self.put({'group_id': 3, 'fixed_cny': '100', 'shares': []}, tag=tag, code=409)
        self.h.upstream.list_groups = original
        # A request begun entirely after the rebind is consistent and must go through.
        self.assertEqual(self.get().status_code, 200)

    def test_summary_of_an_unconfigured_group_does_not_read_other_groups(self):
        cost_id = self.h.monthly_cost_id()
        self.link(3, cost_id)
        result = self.summary(4, [{'model': 'a', 'cost': 100, 'actual_cost': 50}])
        self.assertEqual(result['reason'], '未配置该分组的月费')
        self.assertIsNone(result['monthly_cny'])

    # ---- subscription payments, platform allocations and the meter band ----

    def test_subscription_estimates_use_original_prices_in_the_rolling_window(self):
        before, after = '2026-12-01', '2027-01-01'  # one day outside the window on either side
        corrected = self.correct(self.pay('100', date=START), '金额记错', amount='90')
        discounted = self.pay('50', date=END, discounted_amount='30')
        free = self.pay('20', discounted_amount='0.00')
        self.pay('200', date=before)
        self.pay('300', date=after)
        self.void(self.pay('60'))  # voided entries never count
        row = self.platform_row('openai')
        # The group uses 90 + 50 + 20, even for a receipt discounted all the way to zero.
        self.assertEqual((row['paid_cny'], row['entries']), ('160.00', 3))
        self.link(3, platforms=[{'platform': 'openai', 'percent': '50'}])
        self.assertEqual(self.summary(3, [{'cost': 800, 'actual_cost': 950}])['monthly_cny'], '80.00')
        self.assertEqual(corrected['amount'], '90.00')
        self.assertEqual((free['actual_amount'], discounted['actual_amount']), ('0.00', '30.00'))
        for other in ('gemini', 'kimi'):
            self.assertEqual((self.platform_row(other)['paid_cny'], self.platform_row(other)['entries']), (None, 0))
        # A fully discounted receipt still carries the original price, unlike a missing receipt.
        self.pay('80', platform='kimi', discounted_amount='0.00')
        self.assertEqual((self.platform_row('kimi')['paid_cny'], self.platform_row('kimi')['entries']), ('80.00', 1))
        self.assertEqual(self.platform_row('gemini')['paid_cny'], None)

    def test_usd_payments_convert_once_at_the_frozen_rate_and_only_their_own_site(self):
        self.h.store.set_setting('price_basis', {'cny_per_usd': '7.00'})
        self.pay('10', currency='USD')  # 70.00 yuan at the frozen rate
        self.pay('10', currency='USD', discounted_amount='5')  # 70.00 booked, 35.00 actually paid at 7.00
        self.h.store.set_setting('price_basis', {'cny_per_usd': '9.99'})
        self.assertEqual(self.platform_row('openai')['paid_cny'], '140.00')  # a moved rate never reprices a booking
        self.link(3, platforms=[{'platform': 'openai', 'percent': '60', 'annual': True}])
        result = self.summary(3, [{'cost': 100, 'actual_cost': 90}])
        self.assertEqual((result['monthly_cny'], result['break_even_multiplier']), ('7.00', '0.7'))
        self.assertEqual(result['cost_breakdown'][0]['paid_cny'], '140.00')
        book = asyncio.run(self.h.book.view('2026-12'))
        for totals in (book['summary'], book['annual_summary']):
            self.assertEqual((totals['expense'], totals['actual_expense']), ('140.00', '105.00'))
        site = self.h.site[0]
        self.h.site[0] = OTHER_SITE
        asyncio.run(self.h.book.create(payment('999'), 'other-site-payment'))  # belongs to the other instance
        self.h.site[0] = site
        self.assertEqual((self.platform_row('openai')['paid_cny'], self.platform_row('openai')['entries']), ('140.00', 2))

    def test_cost_payments_count_but_plans_and_unpaid_budgets_never_do(self):
        rows = self.h.save_costs([
            monthly('已付订阅', '25', subscription_platform='openai', paid_at=START),  # real receipt: counts
            monthly('定期订阅', '50', subscription_platform='gemini', recurring=True, billing_day=31),
            monthly('未付预算', '80', subscription_platform='kimi'),  # a budget is not a payment
        ])['cost_items']
        self.h.costs.tick(self.h.now)
        planned = self.h.store._db.execute("SELECT COUNT(*) FROM cashbook_entries WHERE source='recurring_cost'").fetchone()[0]
        self.assertEqual(planned, 1)  # the plan did post, inside the window — and still is no payment evidence
        self.assertEqual((self.platform_row('openai')['paid_cny'], self.platform_row('openai')['entries']), ('25.00', 1))
        for platform in ('gemini', 'kimi'):
            self.assertEqual((self.platform_row(platform)['paid_cny'], self.platform_row(platform)['entries']), (None, 0))
        # All three stay linkable monthly subscription templates (the item order is a storage detail).
        self.assertEqual({item['name'] for item in self.get().json()['items']}, {row['name'] for row in rows})

    def test_platform_allocation_roundtrip_and_missing_payments_block_the_estimate(self):
        meter = {'lower_multiplier': '0.4', 'upper_multiplier': '0.6', 'public_meter': True}
        body = {'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '60'}, {'platform': 'gemini', 'percent': '100'}], **meter}
        self.put(body)
        row = self.allocation(3)
        self.assertEqual((row['platforms'], row['lower_multiplier'], row['upper_multiplier'], row['public_meter']),
                         (body['platforms'], '0.4', '0.6', True))
        self.assertEqual((row['fixed_cny'], row['shares']), (None, []))
        usage = [{'model': 'a', 'cost': 6000, 'actual_cost': 3000}]
        result = self.summary(3, usage)  # neither platform paid anything: no partial estimate
        self.assertEqual((result['source'], result['monthly_cny'], result['break_even_multiplier'], result['status']),
                         ('paid', None, None, None))
        self.assertTrue(result['reason'])
        self.pay('600', platform='openai')
        result = self.summary(3, usage)  # gemini still missing: partial sums are not estimates
        self.assertIsNone(result['monthly_cny'])
        self.assertIsNone(result['status'])
        self.pay('100', platform='gemini')
        result = self.summary(3, usage)  # 600 x 60% + 100 x 100% = 460 yuan; 4600 / 6000 = 0.766667
        self.assertEqual((result['source'], result['monthly_cny']), ('paid', '460.00'))
        self.assertEqual(result['break_even_multiplier'], '0.766667')
        self.assertEqual(result['status'], 'loss')  # actual deductions are 300 yuan, below the 460 yuan fee

    def test_platform_budget_across_groups_is_capped_at_100_percent(self):
        self.link(3, platforms=[{'platform': 'openai', 'percent': '60'}])
        self.put({'group_id': 4, 'platforms': [{'platform': 'openai', 'percent': '50'}]}, code=409)
        self.assertIsNone(self.allocation(4))
        self.link(4, platforms=[{'platform': 'openai', 'percent': '40'}])  # exactly 100 across both groups
        self.put({'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '61'}]}, code=409)
        self.link(3, platforms=[{'platform': 'openai', 'percent': '60'}])  # re-check excludes the group's own row
        self.assertEqual(self.allocation(3)['platforms'][0]['percent'], '60')

    def test_pay_platforms_survive_their_payments_aging_out_of_the_window(self):
        self.pay('600')
        self.link(3, platforms=[{'platform': 'openai', 'percent': '60'}])
        self.assertEqual(self.summary(3, [{'cost': 6000, 'actual_cost': 3000}])['monthly_cny'], '360.00')
        self.h.now = self.h.now + timedelta(days=40)  # the receipt leaves the rolling window
        row = self.allocation(3)
        self.assertEqual(row['platforms'], [{'platform': 'openai', 'percent': '60'}])  # allocation never invalidates
        self.assertNotIn('invalid', row['platforms'][0])
        result = self.summary(3, [{'cost': 6000, 'actual_cost': 3000}])
        self.assertEqual((result['source'], result['monthly_cny'], result['status']), ('paid', None, None))
        self.assertTrue(result['reason'])

    def test_etag_invalidates_when_the_payment_window_changes(self):
        stale = self.get().headers['etag']
        self.pay('100')
        self.assertNotEqual(self.get().headers['etag'], stale)
        self.put({'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '50'}]}, tag=stale, code=412)

    def test_old_consoles_cannot_overwrite_meter_configuration_in_blind_writes(self):
        meter = {'lower_multiplier': '0.4', 'upper_multiplier': '0.6', 'public_meter': True}
        self.put({'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '60'}], **meter})
        # A console that never heard of platforms or the band submits none of the new fields.
        self.put({'group_id': 3, 'fixed_cny': '80', 'shares': []}, code=409)
        self.assertEqual(self.allocation(3)['platforms'], [{'platform': 'openai', 'percent': '60'}])
        # Naming the new fields is a deliberate migration: fixed replaces the platform allocation.
        self.put({'group_id': 3, 'fixed_cny': '80', 'shares': [], 'platforms': []})
        row = self.allocation(3)
        self.assertEqual((row['fixed_cny'], row['platforms'], row['lower_multiplier'], row['public_meter']), ('80.00', [], None, True))
        # Sources replace each other in every direction.
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': [], 'platforms': [{'platform': 'openai', 'percent': '50'}]})
        row = self.allocation(3)
        self.assertEqual((row['fixed_cny'], row['platforms']), (None, [{'platform': 'openai', 'percent': '50'}]))
        # The same protection guards the band on any source: dropping it needs public_meter: false
        # (or one of the other new field names); a write naming none of them is refused as blind.
        self.put({'group_id': 4, 'fixed_cny': '100', 'shares': [], **meter})
        self.put({'group_id': 4, 'fixed_cny': '200', 'shares': []}, code=409)
        self.assertEqual(self.allocation(4)['lower_multiplier'], '0.4')  # unchanged by the refused write
        self.put({'group_id': 4, 'fixed_cny': '200', 'shares': [], 'public_meter': False})
        row = self.allocation(4)
        self.assertEqual((row['fixed_cny'], row['lower_multiplier'], row['upper_multiplier'], row['public_meter']),
                         ('200.00', None, None, False))
        # An explicit empty platform list with no other source is a complete, deliberate unlink.
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': [], 'platforms': []})
        self.assertIsNone(self.allocation(3))

    def read_estimate(self, payload=None):
        if payload is None:
            payload = {'models': [{'cost': 4000, 'actual_cost': 2000}, {'cost': 2000, 'actual_cost': 1100}]}
        groups = public_pricing_groups(self.h.upstream.groups)
        return self.h.group_costs.usage_summary(3, payload, (START, END), groups, eligible_ids={g['id'] for g in groups})

    def test_legacy_flags_round_trip_but_never_limit_the_estimate(self):
        self.pay('3600', date='2026-06-15', discounted_amount='1800')
        body = {'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '100', 'annual': True}]}
        self.put(body)
        expected = self.read_estimate()
        self.assertEqual(expected, {
            'break_even_multiplier': '0.5', 'suggested_multiplier': '0.5', 'status': 'balanced',
            'effective_multiplier': '0.516667', 'monthly_cny': '300.00', 'difference_cny': '10.00',
            'coverage_percent': '103.33', 'source': 'paid', 'fee_comparison': '>', 'reason': '',
            'credits_per_cny': '10', 'actual_cny': '310.00', 'lower_multiplier': None, 'upper_multiplier': None,
            'standard_credits': '6000.00', 'actual_credits': '3100.00',
            'cost_breakdown': [{'platform': 'openai', 'name': 'OpenAI', 'annual': True, 'entries': 1,
                                'paid_cny': '3600.00', 'monthly_cny': '300.00', 'allocations': [
                                    {'group_id': 3, 'group_name': '按量分组', 'percent': '100',
                                     'current': True, 'amount_cny': '300.00'}]}]})
        for meter, details in ((False, False), (True, False), (True, True)):
            tag = self.put({**body, 'public_meter': meter, 'public_details': details}).headers['etag']
            self.assertEqual(self.put(body, tag=tag).headers['etag'], tag, 'omission is not a reset')
            row = self.allocation(3)
            self.assertEqual((row['public_meter'], row['public_details']), (meter, details))
            self.assertEqual(self.read_estimate(), expected)
        # The current form changes the percentage without sending either retired field.
        self.put({'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '50'}]})
        self.assertEqual(self.read_estimate()['monthly_cny'], '150.00')
        self.assertTrue(self.allocation(3)['public_details'])
        self.put({**body, 'public_meter': False})
        self.assertIs(self.allocation(3)['public_details'], False)
        self.assertEqual(self.read_estimate(), expected)
        self.put({'group_id': 3, 'platforms': [], 'shares': [], 'fixed_cny': None})
        self.assertIsNone(self.allocation(3))
        self.assertIsNone(self.read_estimate()['monthly_cny'])

    def test_pre_details_configuration_roundtrips_and_blind_writes_cannot_drop_legacy_fields(self):
        # The persisted shape before public_details existed.
        old = {'fixed_cny': '300.00', 'shares': [], 'lower_multiplier': '0.6', 'upper_multiplier': '0.8',
               'public_meter': True}
        key = self.h.group_costs._key(SITE)
        self.h.store.set_setting(key, {'allocations': {'3': old}})
        legacy = {'group_id': 3, **old}
        old_tag = self.get().headers['etag']
        self.assertEqual(self.allocation(3), {**legacy, 'platforms': [], 'public_details': False})
        self.assertEqual(self.get().headers['etag'], old_tag)
        # The legacy band [.6, .8] would have said profit, but 310 yuan covers precisely 31/30 of the fee.
        estimate = self.read_estimate()
        self.assertEqual((estimate['break_even_multiplier'], estimate['suggested_multiplier'], estimate['status']),
                         ('0.5', '0.5', 'balanced'))
        self.put(legacy, tag=old_tag)
        before_details = self.get().headers['etag']
        published = self.put({**legacy, 'public_details': True}, tag=before_details).headers['etag']
        self.assertNotEqual(published, before_details)
        self.put({**legacy, 'public_details': False}, tag=before_details, code=412)
        self.put({**legacy, 'fixed_cny': '200'}, tag=published, code=409)  # current ETag, old client's field set
        self.assertEqual(self.get().headers['etag'], published)
        self.assertEqual(self.allocation(3), {**legacy, 'platforms': [], 'public_details': True})
        self.assertEqual(self.read_estimate(), estimate)
        # A modern form can replace the legacy band while retaining both old flags.
        self.put({'group_id': 3, 'fixed_cny': '200', 'shares': [], 'platforms': []}, tag=published)
        self.assertEqual(self.read_estimate()['monthly_cny'], '200.00')
        self.assertTrue(self.allocation(3)['public_details'])
        # A blind pre-meter write is still unsafe.
        self.put({'group_id': 3, 'fixed_cny': '300', 'public_meter': True, 'public_details': False})
        self.put({'group_id': 3, 'fixed_cny': '200', 'shares': []}, code=409)
        current = self.allocation(3)
        self.assertEqual((current['lower_multiplier'], current['upper_multiplier']), (None, None))
        self.assertEqual((current['fixed_cny'], current['public_meter'], current['public_details']),
                         ('300.00', True, False))

    def test_incomplete_group_data_never_reuses_a_previous_estimate(self):
        self.put({'group_id': 3, 'fixed_cny': '300', 'public_meter': True, 'public_details': True})
        rows = [{'cost': 6000, 'actual_cost': 3000}]
        for payload in ({'models': rows, 'truncated': True}, {'models': rows, 'start_date': END},
                        {'models': [{'cost': 6000}]}, {'models': []}, {'models': None}):
            with self.subTest(payload=payload):
                self.assertEqual(self.read_estimate()['monthly_cny'], '300.00')
                estimate = self.read_estimate(payload)
                self.assertTrue(estimate['reason'])
                for field in ('break_even_multiplier', 'status', 'suggested_multiplier', 'coverage_percent'):
                    self.assertIsNone(estimate.get(field))

    def test_status_uses_actual_deductions_and_includes_one_extra_day_at_cost(self):
        # The same 300-yuan fee and 6000 standard credits throughout. Only actual deductions vary.
        self.link(3, fixed='300')
        for actual, status, difference, sign in [(2999.9, 'loss', '-0.01', '<'), (3000, 'balanced', '0.00', '='),
                                                  (3100, 'balanced', '10.00', '>'), (3100.1, 'profit', '10.01', '>')]:
            with self.subTest(actual=actual):
                result = self.summary(3, [{'cost': 6000, 'actual_cost': actual}])
                self.assertEqual((result['source'], result['break_even_multiplier'], result['suggested_multiplier']),
                                 ('fixed', '0.5', '0.5'))
                self.assertEqual((result['status'], result['difference_cny'], result['fee_comparison']),
                                 (status, difference, sign))
                if status == 'loss':  # 99.99666…% must not be displayed as full coverage
                    self.assertEqual(result['coverage_percent'], '99.9967')
                else:
                    self.assertEqual(result['coverage_percent'], {3000: '100.00', 3100: '103.33', 3100.1: '103.34'}[actual])
        # On either side of 31/30 the same two-place coverage is displayed, but the verdict changes.
        for actual, status in [(3099.999999, 'balanced'), (3100.000001, 'profit')]:
            result = self.summary(3, [{'cost': 6000, 'actual_cost': actual}])
            self.assertEqual((result['coverage_percent'], result['status']), ('103.33', status))

    def test_suggestion_ceil_uses_exact_target_then_trims_and_checks_the_supported_range(self):
        for fixed, standard, theoretical, suggested in [
                ('10742.33', 100000, '1.074233', '1.075'),
                ('300', 6000, '0.5', '0.5'),
                ('300', 5999.9999, '0.5', '0.501'),  # just above a step, but displays the step at six places
                ('0.01', 1_000_000, None, '0.001'),  # a positive target below the smallest step
                ('99999999.90', 1000, '999999.999', '999999.999'),
                ('99999999.90', 999.9999999999, '999999.999', None),  # even though displayed at the maximum
                ('1000000000', 0.001, '10000000000000', None)]:
            with self.subTest(fixed=fixed, standard=standard):
                self.link(3, fixed=fixed)
                result = self.summary(3, [{'cost': standard, 'actual_cost': 0}])
                if theoretical is not None:
                    self.assertEqual(result['break_even_multiplier'], theoretical)
                self.assertEqual(result['suggested_multiplier'], suggested)
                self.assertEqual(result['status'], 'loss')  # an out-of-range suggestion does not alter the verdict

    # ---- annual subscriptions: one shared cycle per site and platform ----

    def annual_row(self, result, platform):
        return next(row for row in result['cost_breakdown'] if row['platform'] == platform)

    def test_september_glm_receipt_is_available_before_enabling_annual_in_december(self):
        self.h.now = datetime(2026, 12, 21, 4, tzinfo=timezone.utc)
        self.pay('1200', date='2026-09-15', platform='zhipu')
        row = self.platform_row('zhipu')
        self.assertEqual((row['name'], row['entries'], row['paid_cny']), ('智谱 GLM', 0, None))
        self.assertEqual((row['annual'], row['annual_entries'], row['annual_paid_cny']), (False, 1, '1200.00'))
        usage = [{'cost': 1200, 'actual_cost': 600}]
        share = {'platform': 'zhipu', 'percent': '60'}
        self.link(3, platforms=[{**share, 'annual': True}])
        result = self.summary(3, usage)
        self.assertEqual((result['monthly_cny'], result['break_even_multiplier']), ('60.00', '0.5'))
        self.link(3, platforms=[{**share, 'annual': False}])
        self.assertIsNone(self.summary(3, usage)['monthly_cny'], 'monthly still requires a payment in the last 30 days')

    def test_annual_coverage_crosses_the_year_and_ignores_the_30_day_window(self):
        # Coverage runs from the payment date to the same date next year, exclusive: paid on
        # 2026-01-01 it ends before 2027-01-01, and paid on 2025-12-31 it is already gone today.
        self.pay('200', date='2026-01-01')   # still covered today: first day of the annual window
        self.pay('100', date='2025-12-31')   # its anniversary is today: expired
        self.pay('300', date='2027-01-01')   # a future payment never counts
        self.pay('50', date=START)           # inside the rolling month as well as the annual window
        row = self.platform_row('openai')
        # The 30-day fields are unchanged: only the December payment is inside the rolling window.
        self.assertEqual((row['paid_cny'], row['entries']), ('50.00', 1))
        # The annual fields are the coverage-window total itself — never divided by twelve.
        self.assertEqual((row['annual_paid_cny'], row['annual_entries']), ('250.00', 2))
        self.assertIs(row['annual'], False)  # amounts do not depend on the cycle being enabled
        self.link(3, platforms=[{'platform': 'openai', 'percent': '100', 'annual': True}])
        self.assertIs(self.platform_row('openai')['annual'], True)
        self.assertEqual((self.platform_row('openai')['annual_paid_cny'], self.platform_row('openai')['annual_entries']),
                         ('250.00', 2))

    def test_leap_day_payment_expires_on_february_28_next_year(self):
        self.pay('120', date='2024-02-29')
        self.link(3, platforms=[{'platform': 'openai', 'percent': '100', 'annual': True}])
        usage = [{'model': 'a', 'cost': 100, 'actual_cost': 50}]
        # Still valid on 2025-02-27 local time, one day before the substituted anniversary:
        # 120 yuan over twelve months amortizes to exactly 10, so 10 x 10 / 100 = 1.
        self.h.now = datetime(2025, 2, 26, 16, tzinfo=timezone.utc)
        row = self.platform_row('openai')
        self.assertEqual((row['annual_paid_cny'], row['annual_entries']), ('120.00', 1))
        self.assertEqual(self.get().json()['annual_start_date'], '2024-02-28')
        result = self.summary(3, usage)
        self.assertEqual((result['monthly_cny'], result['break_even_multiplier']), ('10.00', '1'))
        # On 2025-02-28 local time the payment is already expired, like the annual reminder.
        self.h.now = datetime(2025, 2, 27, 16, tzinfo=timezone.utc)
        row = self.platform_row('openai')
        self.assertEqual((row['annual_paid_cny'], row['annual_entries']), (None, 0))
        self.assertEqual(self.get().json()['annual_start_date'], '2024-03-01')
        result = self.summary(3, usage)  # an expired receipt blocks the estimate like a missing one
        self.assertEqual((result['source'], result['monthly_cny'], result['break_even_multiplier']), ('paid', None, None))
        self.assertTrue(result['reason'])

    def test_annual_allocation_amortizes_across_groups_platforms_and_discounts(self):
        # The corrected 240 and original 60 count even though the second receipt cost only 30.
        # The voided 999 never counts: 300 covered yuan for openai, exactly 25 per month.
        self.correct(self.pay('300', date='2026-06-15'), '更正年付原价', amount='240')
        self.pay('60', date='2026-06-20', discounted_amount='30')
        self.void(self.pay('999', date='2026-06-21'))
        self.pay('600', date='2026-12-10', platform='gemini')  # monthly platform inside the window
        self.link(3, platforms=[{'platform': 'openai', 'percent': '60', 'annual': True},
                                {'platform': 'gemini', 'percent': '50'}])
        self.link(4, platforms=[{'platform': 'openai', 'percent': '40'}])  # inherits the shared annual cycle
        usage = [{'model': 'a', 'cost': 1000, 'actual_cost': 500}]
        result = self.summary(3, usage)
        # openai 25 x 60% + gemini 600 x 50% = 315 yuan monthly; 3150 / 1000 = 3.15.
        self.assertEqual((result['source'], result['monthly_cny'], result['break_even_multiplier']),
                         ('paid', '315.00', '3.15'))
        row = self.annual_row(result, 'openai')
        self.assertEqual((row['name'], row['annual']), ('OpenAI', True))
        self.assertEqual((row['paid_cny'], row['entries'], row['monthly_cny']), ('300.00', 2, '25.00'))
        by_group = {part['group_id']: part for part in row['allocations']}
        self.assertEqual((by_group[3]['group_name'], by_group[3]['percent'], by_group[3]['amount_cny'], by_group[3]['current']),
                         ('按量分组', '60', '15.00', True))
        self.assertEqual((by_group[4]['group_name'], by_group[4]['percent'], by_group[4]['amount_cny'], by_group[4]['current']),
                         ('第二分组', '40', '10.00', False))
        gemini = self.annual_row(result, 'gemini')
        self.assertEqual((gemini['annual'], gemini['paid_cny'], gemini['monthly_cny']), (False, '600.00', '600.00'))
        # Group 4 sees the same shared receipt with its own share flagged as current.
        other = self.annual_row(self.summary(4, usage), 'openai')
        mine = next(part for part in other['allocations'] if part['group_id'] == 4)
        self.assertEqual((mine['amount_cny'], mine['current']), ('10.00', True))
        result = self.summary(4, usage)  # 25 x 40% = 10 yuan monthly; 100 / 1000 = 0.1
        self.assertEqual((result['monthly_cny'], result['break_even_multiplier']), ('10.00', '0.1'))
        # An annual receipt never needs the rolling window: 40 days later nothing of openai is
        # inside the 30 days, yet the coverage window still carries the full 300 for the estimate.
        self.h.now = self.h.now + timedelta(days=40)
        self.assertEqual((self.platform_row('openai')['paid_cny'], self.platform_row('openai')['entries']), (None, 0))
        self.assertEqual((self.platform_row('openai')['annual_paid_cny'], self.platform_row('openai')['annual_entries']),
                         ('300.00', 2))
        result = self.summary(3, usage)  # gemini aged out of its own monthly window: no partial sum
        self.assertEqual((result['source'], result['monthly_cny']), ('paid', None))
        self.assertTrue(result['reason'])

    def test_annual_suggestion_exposes_operands_on_both_sides_of_a_step(self):
        # 200 / 12 × 3 is exactly 50. Using 16.66666667 or rounding the denominator
        # to eight decimal places would give the wrong step in one of these cases.
        self.pay('200')
        self.link(3, platforms=[{'platform': 'openai', 'percent': '100', 'annual': True}])
        for usage, operand, suggestion in [(100, '100.00', '0.5'), (99.999999999, '99.999999999', '0.501')]:
            with self.subTest(usage=usage):
                result = self.summary(3, [{'cost': usage, 'actual_cost': 50.000000001}], {'credits_per_cny': '3'})
                self.assertEqual(result['monthly_cny'], '16.66666667')
                self.assertEqual(result['cost_breakdown'][0]['paid_cny'], '200.00')
                self.assertEqual(result['standard_credits'], operand)
                self.assertEqual(result['actual_credits'], '50.000000001')
                self.assertEqual(result['suggested_multiplier'], suggestion)

    def test_annual_amount_precision_in_suggestions_and_operating_details(self):
        # 1000 yuan per year never divides evenly: retain the amortized display precision,
        # while the suggestion and the two operating figures use the actual monthly fraction.
        self.pay('1000', date='2026-06-15')
        self.put({'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '100', 'annual': True}],
                  'lower_multiplier': '0.8', 'upper_multiplier': '0.9'})
        result = self.summary(3, [{'model': 'a', 'cost': 1000, 'actual_cost': 500}])
        self.assertEqual(self.annual_row(result, 'openai')['monthly_cny'], '83.33333333')
        self.assertEqual(result['monthly_cny'], '83.33333333')
        self.assertEqual((result['break_even_multiplier'], result['suggested_multiplier'], result['status']),
                         ('0.833333', '0.834', 'loss'))
        self.assertEqual((result['difference_cny'], result['coverage_percent']), ('-33.33333333', '60.00'))
        self.assertIsNone(result['lower_multiplier'])
        self.assertIsNone(result['upper_multiplier'])
        # An exact terminating share at break-even needs no rounding: 720 x 100% / 12 = 60 yuan.
        self.pay('720', date='2026-12-10', platform='gemini')
        self.put({'group_id': 3, 'platforms': [{'platform': 'gemini', 'percent': '100', 'annual': True}],
                  'lower_multiplier': '0.6', 'upper_multiplier': '0.7'})
        result = self.summary(3, [{'model': 'a', 'cost': 1000, 'actual_cost': 600}])
        self.assertEqual((result['monthly_cny'], result['break_even_multiplier'], result['suggested_multiplier'],
                          result['status'], result['difference_cny'], result['coverage_percent']),
                         ('60.00', '0.6', '0.6', 'balanced', '0.00', '100.00'))
        result = self.summary(3, [{'model': 'a', 'cost': 857, 'actual_cost': 1}])
        self.assertEqual((result['status'], result['break_even_multiplier']), ('loss', '0.700117'))

    def test_shared_cycle_switching_inheritance_and_site_isolation(self):
        self.link(3, platforms=[{'platform': 'openai', 'percent': '60', 'annual': True}])
        # The cycle is shared per site and platform: group 4 never named annual and still follows it.
        self.link(4, platforms=[{'platform': 'openai', 'percent': '40'}])
        self.assertEqual(self.allocation(4)['platforms'], [{'platform': 'openai', 'percent': '40', 'annual': True}])
        self.assertIs(self.platform_row('openai')['annual'], True)
        self.assertEqual(self.allocation(3)['platforms'], [{'platform': 'openai', 'percent': '60', 'annual': True}])
        # Rewriting a share without the flag inherits again instead of resetting to monthly,
        # so a console that pre-dates annual billing cannot silently downgrade the cycle.
        self.link(3, platforms=[{'platform': 'openai', 'percent': '50'}])
        self.assertEqual(self.allocation(3)['platforms'], [{'platform': 'openai', 'percent': '50', 'annual': True}])
        # Only an explicit false turns the shared cycle back to monthly, for every group at once.
        self.link(4, platforms=[{'platform': 'openai', 'percent': '50', 'annual': False}])
        for group_id in (3, 4):
            self.assertNotIn('annual', self.allocation(group_id)['platforms'][0])  # old shape for monthly rows
        self.assertIs(self.platform_row('openai')['annual'], False)
        # Receipts inside the annual coverage window feed the version, even outside the 30 days.
        stale = self.get().headers['etag']
        self.pay('100', date='2026-06-15')
        self.assertNotEqual(self.get().headers['etag'], stale)
        self.put({'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '50', 'annual': True}]}, tag=stale, code=412)
        # The cycle and the coverage window are scoped to the bound site like everything else.
        self.link(3, platforms=[{'platform': 'openai', 'percent': '50', 'annual': True}])
        self.assertIs(self.platform_row('openai')['annual'], True)
        self.h.site[0] = OTHER_SITE
        self.assertIs(self.platform_row('openai')['annual'], False)
        self.assertEqual((self.platform_row('openai')['annual_paid_cny'], self.platform_row('openai')['annual_entries']),
                         (None, 0))
        self.h.site[0] = SITE
        self.assertEqual((self.platform_row('openai')['annual_paid_cny'], self.platform_row('openai')['annual_entries']),
                         ('100.00', 1))

    def test_receipt_only_backfill_cannot_resurrect_a_legacy_budget_link(self):
        item = self.h.save_costs([monthly(paid_at=END)])['cost_items'][0]
        cost_id = item['cost_id']
        self.link(3, cost_id)
        # Simulate an upgrade from the old version which let an unclassified
        # currency template be linked, then classify only its receipt.
        saved = self.h.costs.saved()
        saved['cost_items'][0].update(category=None, subscription_platform=None)
        self.h.store.set_setting('pricing_settings', saved)
        with self.h.store._db:
            self.h.store._db.execute("UPDATE cashbook_entries SET category='unclassified', subscription_platform=NULL WHERE id=?",
                                     (item['entry_id'],))
        self.assertTrue(self.allocation(3)['shares'][0]['invalid'])
        asyncio.run(self.h.book.classify_old_cost(item['entry_id'], 1, 'subscription', 'openai'))
        self.assertEqual(self.platform_row('openai')['paid_cny'], '300.00')
        projected = self.h.costs.read()
        self.assertEqual(projected['cost_items'][0]['category'], 'subscription')
        self.h.costs.save(PricingSettings.model_validate({**projected, 'model_prices': {'demo': {'input': '1'}}}))
        self.assertTrue(self.allocation(3)['shares'][0]['invalid'])
        self.link(3, cost_id)
        self.assertNotIn('invalid', self.allocation(3)['shares'][0])

    def test_non_subscription_templates_are_not_linkable(self):
        rows = self.h.save_costs([monthly(), monthly('电费月费', '200', category='electricity', subscription_platform=None)])['cost_items']
        power = next(row['cost_id'] for row in rows if row['name'] == '电费月费')
        self.put({'group_id': 3, 'fixed_cny': None, 'shares': [{'cost_id': power, 'percent': '100'}]}, code=422)
        subscription = next(row['cost_id'] for row in rows if row['name'] == '订阅月费')
        self.link(3, subscription)
        self.assertEqual(self.summary(3, [{'cost': 6000, 'actual_cost': 3000}])['monthly_cny'], '300.00')
        # An existing link whose template stops being a subscription leaves the monthly fee unknown,
        # and flipping the category back never revives it: only an explicit re-association does.
        self.h.rewrite_item(subscription, category='electricity', subscription_platform=None)
        self.assertTrue(self.allocation(3)['shares'][0].get('invalid'))
        self.assertIsNone(self.summary(3, [{'cost': 6000, 'actual_cost': 3000}])['monthly_cny'])
        self.h.rewrite_item(subscription, category='subscription', subscription_platform='opendesign')
        self.assertTrue(self.allocation(3)['shares'][0].get('invalid'))
        self.assertIsNone(self.summary(3, [{'cost': 6000, 'actual_cost': 3000}])['monthly_cny'])
        self.link(3, subscription)
        self.assertNotIn('invalid', self.allocation(3)['shares'][0])
        self.assertEqual(self.summary(3, [{'cost': 6000, 'actual_cost': 3000}])['monthly_cny'], '300.00')


if __name__ == '__main__':
    unittest.main()

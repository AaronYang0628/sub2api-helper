"""Offline monthly aggregation tests through the real adapter and rewards engine."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import json
import unittest
from unittest.mock import patch

import httpx

from helper.automation import AutomationEngine
from helper.store import Store
from helper.upstream import Upstream, UpstreamError


WINDOW = ('2026-10-01', '2026-10-31', 'Asia/Shanghai')
NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)
RULE = {'id': 1, 'type': 'monthly_rewards', 'enabled': True, 'enabled_at': '2026-10-01T00:00:00Z',
        'timezone': WINDOW[2], 'economical_enabled': True,
        'rewards': [{'rank': rank, 'amount': str(40 - 10 * rank)} for rank in (1, 2, 3)]}


def bucket(uid, amount, tokens=10, requests=1, month='2026-10'):
    return {'user_id': uid, 'date': month, 'actual_cost': amount, 'tokens': tokens, 'requests': requests}


def totals(rows):
    return {'total_requests': sum(r['requests'] for r in rows), 'total_tokens': sum(r['tokens'] for r in rows),
            'total_actual_cost': sum(r['actual_cost'] for r in rows)}


class MonthlyUsageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))
        self.addAsyncCleanup(client.aclose)
        self.api = Upstream({'base_url': 'https://upstream.test', 'admin_key': 'test'}, client)
        self.engine = AutomationEngine(self.store, self.api)
        self.users = [{'id': i, 'role': 'admin' if i == 1 else 'user', 'status': 'active'} for i in range(1, 4)]
        self.trend = [bucket(1, 10), bucket(2, 9), bucket(3, 8)]
        self.stats = totals(self.trend)
        self.groups = [{'group_id': 0, 'actual_cost': 3, 'requests': 1, 'total_tokens': 7},
                       {'group_id': 10, 'actual_cost': 7, 'requests': 1, 'total_tokens': 3}]
        self.calls = []
        self.hook = lambda path, query: None

    def respond(self, request):
        self.assertEqual((request.method, request.headers['x-api-key']), ('GET', 'test'))
        self.assertNotIn('authorization', request.headers)
        path = request.url.path.removeprefix('/api/v1/admin/')
        query = dict(request.url.params)
        self.calls.append((path, query))
        supplied = self.hook(path, query)
        if isinstance(supplied, httpx.Response):
            return supplied
        if supplied is not None:
            data = supplied
        elif path == 'users':
            offset = 100 * (int(query['page']) - 1)
            data = {'items': self.users[offset:offset + 100], 'total': len(self.users)}
        elif path.startswith('users/'):
            data = self.users[int(path.split('/')[1]) - 1]
        elif path == 'dashboard/users-trend':
            self.assertEqual(query['granularity'], 'month')
            data = {**query, 'trend': self.trend}
        elif path == 'usage/stats':
            self.assertNotIn('user_id', query)
            self.assertEqual(query['nocache'], 'true')
            data = self.stats
        elif path == 'dashboard/groups':
            self.assertEqual(query['user_id'], '1')
            data = {**query, 'groups': self.groups}
        else:
            self.fail(path)
        return httpx.Response(200, json={'code': 0, 'data': data})

    def queries(self, name):
        return [q for path, q in self.calls if path == name]

    async def test_preview_and_freeze_use_one_complete_scan_with_updated_eligibility_and_rules(self):
        self.users.extend({'id': i, 'role': 'user', 'status': 'active'} for i in range(4, 252))
        self.trend = [bucket(i, 500 - i) for i in range(1, 251)] + [bucket(251, 1, 10**9)]
        self.stats = totals(self.trend)
        first = await self.engine.preview(RULE, NOW)
        self.assertEqual([a['user_id'] for a in first['actions']], [1, 2, 3, 251])
        self.assertEqual(len(self.calls), 5)  # three directory pages, one trend, one site check
        self.assertGreater(int(self.queries('dashboard/users-trend')[0]['limit']), 251)
        self.users[1]['status'] = 'disabled'
        self.store.set_setting('modules', {'ranking_admins': False})
        changed = {**RULE, 'rewards': [{'rank': r, 'amount': str(r)} for r in (1, 2, 3)]}
        second = await self.engine.preview(changed, NOW)
        self.assertFalse(self.store.ledger_list('automation:'))
        self.assertFalse(any(path.startswith('users/') for path, _ in self.calls))
        settled = await self.engine.run(changed, NOW)
        self.assertEqual([a['user_id'] for a in settled['actions']], [3, 4, 5, 251])
        self.assertEqual([a['amount'] for a in second['actions']], ['1', '2', '3', '3'])
        self.assertEqual([path for path, _ in self.calls if path.startswith('users/')], ['users/3', 'users/4', 'users/5', 'users/251'])
        self.assertEqual(len(self.queries('dashboard/users-trend')), 1)
        self.assertEqual(len(self.queries('usage/stats')), 1)
        self.assertEqual(self.queries('dashboard/groups'), [])
        self.calls.clear()
        self.assertTrue((await self.engine.preview(RULE, NOW))['frozen'])
        self.assertFalse(self.calls)

    async def test_exact_adjacent_buckets_deleted_users_and_no_usage(self):
        self.trend = [bucket(1, 'first', month='2026-09'), bucket(1, 'second'), bucket(99, 2), bucket(3, 0)]
        self.stats = {'total_requests': 4, 'total_tokens': 40, 'total_actual_cost': 2.3}
        def exact(path, q):
            if path == 'dashboard/users-trend':
                raw = json.dumps({'code': 0, 'data': {**q, 'trend': self.trend}})
                return httpx.Response(200, text=raw.replace('"first"', '0.10000000000000001').replace('"second"', '0.2'))
        self.hook = exact
        row, = await self.api.monthly_spending(*WINDOW, include_admins=True)
        self.assertEqual((row['actual_cost'], row['tokens'], row['requests']), (Decimal('0.30000000000000001'), 20, 2))
        self.trend.clear()
        self.stats = totals([])
        self.api.binding_generation += 1
        self.assertEqual((await self.engine.run(RULE, NOW))['executed'], 0)
        self.assertFalse(self.store.ledger_list('automation:'))

    async def test_probes_only_affect_owner_and_each_owner_is_read_once(self):
        self.trend[0]['requests'] = 2
        self.stats = totals(self.trend)
        self.api.probe_groups = lambda: {1: set(range(10, 110))}
        settled = await self.engine.run(RULE, NOW)
        self.assertEqual([(a['user_id'], a['actual_cost'], a['tokens']) for a in settled['actions']],
                         [(2, '9', 10), (3, '8', 10), (1, '3', 7)])
        self.assertEqual(len(self.queries('dashboard/groups')), 1)
        live = await self.api.ranking_usage(*WINDOW, self.users)
        self.assertEqual(live[0], {'user_id': 1, 'actual_cost': Decimal(3), 'total_tokens': 7, 'requests': 1})
        self.assertEqual(len(self.queries('dashboard/groups')), 2)
        live[0]['requests'] = 100
        self.assertEqual((await self.api.ranking_usage(*WINDOW, self.users))[0]['requests'], 1)
        self.api.probe_groups = lambda: {1: {25}}
        self.assertEqual((await self.api.ranking_usage(*WINDOW, self.users))[0]['requests'], 2)
        self.groups = [{'group_id': 25, 'actual_cost': 10, 'requests': 2, 'total_tokens': 10}]
        self.api.binding_generation += 1
        self.assertEqual([r['user_id'] for r in await self.api.ranking_usage(*WINDOW, self.users)], [2, 3])

    async def test_mismatch_is_not_cached_or_frozen(self):
        self.api.probe_groups = lambda: {1: {10}}
        self.trend[0]['requests'] = 2
        self.stats = totals(self.trend)
        valid = self.groups[1]
        for key, value in (('actual_cost', 6), ('total_tokens', 4), ('requests', 0), ('group_id', 0), ('group_id', True)):
            self.groups[1] = {**valid, key: value}
            with self.subTest(key=key), self.assertRaises(UpstreamError):
                await self.engine.run(RULE, NOW)
            self.assertFalse(self.store.ledger_list('automation:'))
        self.groups[1] = valid
        self.assertEqual((await self.engine.run(RULE, NOW))['executed'], 3)

    async def test_bad_windows_duplicate_buckets_bad_counts_and_partial_totals(self):
        for bad in ({'granularity': 'day'}, {'start_date': '2026-09-30'}, {'end_date': '2026-11-01'},
                    {'trend': [self.trend[0]] * 2}, {'trend': [bucket(1, 27, month='2024-02')]},
                    {'trend': [bucket(True, 27)]}, {'trend': [bucket(1, 27, requests=True)]},
                    {'trend': [bucket(1, -1)]}, {'trend': [bucket(1, 27, tokens=-1)]}, {'trend': self.trend[:-1]}):
            self.hook = lambda path, q: {**q, **bad} if path == 'dashboard/users-trend' else None
            with self.subTest(bad=bad), self.assertRaises(UpstreamError):
                await self.engine.run(RULE, NOW)
        self.hook = lambda path, q: None
        for key in self.stats:
            self.stats = totals(self.trend)
            self.stats[key] += 1
            with self.subTest(key=key), self.assertRaises(UpstreamError):
                await self.engine.run(RULE, NOW)
        self.assertFalse(self.store.ledger_list('automation:'))

    async def test_limit_counts_users_not_buckets_wider_query_replaces_first(self):
        def capped(path, query):
            if path == 'dashboard/users-trend':
                limit = int(query['limit'])
                if len(self.queries(path)) == 1:
                    self.trend = [bucket(i, 1) for i in range(1, limit + 2)]
                    self.stats = totals(self.trend)
                return {**query, 'trend': self.trend[:limit]}
        self.hook = capped
        actual = await self.api.ranking_usage(*WINDOW, self.users)
        self.assertEqual(len(actual), len(self.trend))
        self.assertEqual(len(self.queries('dashboard/users-trend')), 2)

    async def test_live_writes_are_bracketed_and_never_reused_for_settlement(self):
        def writes(path, q):
            if path == 'usage/stats':
                self.trend.append(bucket(4 + len(self.queries(path)), 2))
                return totals(self.trend)
        self.hook = writes
        live = await self.api.ranking_usage(*WINDOW, self.users)
        self.assertEqual([r['user_id'] for r in live], [1, 2, 3, 5])
        with self.assertRaises(UpstreamError):
            await self.engine.run(RULE, NOW)
        self.api.binding_generation += 1
        self.stats = totals(self.trend)
        self.trend.pop()
        self.hook = lambda path, q: None
        with self.assertRaises(UpstreamError):  # widening a silently truncated live list did not fix it
            await self.api.ranking_usage(*WINDOW, self.users)

    async def test_cache_binding_timezone_expiry_and_single_flight(self):
        with patch('helper.monthly_usage.monotonic', return_value=1) as clock:
            await asyncio.gather(*(self.api.ranking_usage(*WINDOW, self.users) for _ in range(4)))
            self.assertEqual(len(self.queries('usage/stats')), 1)
            clock.return_value = 31
            await self.api.ranking_usage(*WINDOW, self.users)
            self.api.base_url = 'https://different.test'
            await self.api.ranking_usage(*WINDOW, self.users)
            await self.api.ranking_usage(*WINDOW[:2], 'UTC', self.users)
            self.assertEqual(len(self.queries('usage/stats')), 4)
        def rebind(path, q):
            if path == 'dashboard/users-trend':
                self.api.binding_generation += 1
        self.hook = rebind
        with self.assertRaisesRegex(UpstreamError, '变更'):
            await self.api.monthly_spending(*WINDOW)
        self.assertEqual(len(self.queries('usage/stats')), 4)

    async def test_rate_limit_from_directory_trend_or_winner_stops_tick_without_freezing(self):
        self.store.create('automations', RULE)
        with patch('helper.upstream.monotonic', return_value=100) as clock:
            for blocked in ('users', 'dashboard/users-trend', 'usage/stats', 'users/2'):
                self.api.binding_generation += 1
                clock.return_value = 100
                self.calls.clear()
                self.hook = lambda path, q: httpx.Response(429, headers={'Retry-After': '43'}) if path == blocked else None
                with self.subTest(blocked=blocked), self.assertRaises(UpstreamError) as err:
                    await self.engine.run(RULE, NOW)
                self.assertEqual((err.exception.status, err.exception.retry_after), (429, 43))
                self.assertEqual(self.calls[-1][0], blocked)
                count = len(self.calls)
                clock.return_value = 130
                failed, = await self.engine.tick(NOW)
                self.assertIn('13 秒', failed['errors'][0])
                self.assertEqual(len(self.calls), count)
                self.assertFalse(self.store.ledger_list('automation:'))
            self.hook = lambda path, q: None
            clock.return_value = 143
            self.assertEqual((await self.engine.tick(NOW))[0]['executed'], 3)

    async def test_missing_dashboard_contract_never_falls_back_to_per_user_stats(self):
        for status, reason in ((403, 'dashboard.read'), (404, '版本')):
            self.hook = lambda path, q: httpx.Response(status, text='secret') if path == 'dashboard/users-trend' else None
            with self.assertRaisesRegex(UpstreamError, reason) as err:
                await self.engine.run(RULE, NOW)
            self.assertNotIn('secret', str(err.exception))
        self.assertEqual(self.queries('usage/stats'), [])

    async def test_dst_final_day_never_freezes_truncated_duplicate_or_oversized_logs(self):
        rule = {**RULE, 'timezone': 'Europe/London'}
        now = datetime(2021, 11, 2, tzinfo=timezone.utc)
        log = {'user_id': 1, 'group_id': None, 'created_at': '2021-10-31T12:30:00Z', 'actual_cost': 1,
               'input_tokens': 1, 'output_tokens': 0, 'cache_creation_tokens': 0, 'cache_read_tokens': 0}
        page = {'page': 1, 'page_size': 1000, 'total': 1001, 'items': [dict(log, id=i) for i in range(1, 1001)]}
        for changes in ({'total': 10_001}, {'items': []}, {'total_is_lower_bound': True}, {}):
            def logs(path, q):
                self.assertEqual(path, 'usage')
                if q['page'] == '1':
                    return page | changes
                return page | {'page': 2, 'items': [dict(log, id=1000)]}
            self.hook = lambda path, q: logs(path, q) if path != 'users' else None
            with self.subTest(changes=changes), self.assertRaises(UpstreamError):
                await self.engine.run(rule, now, manual=True)
            self.assertFalse(self.store.ledger_list('automation:'))

    async def test_25_hour_final_day_is_read_once_and_tests_are_excluded_from_both_parts(self):
        # Europe/London changed offset on the final day of October 2021.
        self.trend = [bucket(1, 10, requests=2, month='2021-10')]
        self.api.probe_groups = lambda: {1: {10}}
        self.stats = {'total_requests': 4, 'total_tokens': 30, 'total_actual_cost': 14}
        day = {'id': 1, 'user_id': 1, 'group_id': 10, 'created_at': '2021-10-31T01:30:00+01:00',
               'input_tokens': 3, 'output_tokens': 2, 'cache_creation_tokens': 1, 'cache_read_tokens': 4, 'actual_cost': 2}
        def logs(path, q):
            if path == 'usage':
                self.assertEqual((q['start_date'], q['end_date'], q['exact_total']), ('2021-10-31', '2021-10-31', 'true'))
                return {'items': [day, {**day, 'id': 2, 'group_id': None, 'created_at': '2021-10-31T23:59:59Z'}],
                        'page': 1, 'page_size': 1000, 'total': 2}
        self.hook = logs
        row, = await self.api.monthly_spending('2021-10-01', '2021-10-31', 'Europe/London', True)
        self.assertEqual((row['actual_cost'], row['tokens'], row['requests']), (5, 17, 2))
        for path in ('dashboard/users-trend', 'dashboard/groups'):
            self.assertEqual(self.queries(path)[0]['end_date'], '2021-10-30')
        self.assertEqual(self.queries('usage/stats')[0]['end_date'], '2021-10-31')

"""Offline v0.2.33 adapter contracts for fingerprint provisioning and attribution."""

import asyncio
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from helper.app import create_app
from helper.config import Config
from helper.fingerprint_resources import ProbeResources
from helper.store import Store
from helper.upstream import Upstream, UpstreamError


ADMIN = '/api/v1/admin'
KEYS = '/api/v1/keys'
GROUPS = ADMIN + '/groups'
ACCOUNTS = ADMIN + '/accounts'
JWT = 'fixture-session'
MODEL = 'probe-model'


def account(aid, ids):
    return dict(id=aid, status='active', schedulable=True, platform='openai', group_ids=ids,
                account_groups=[dict(account_id=aid, group_id=gid, priority=i) for i, gid in enumerate(ids, 1)])


class FingerprintResourceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.site, self.generation = 'https://fixture.invalid', 1
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        self.addAsyncCleanup(client.aclose)
        self.upstream = Upstream({'upstream_url': self.site, 'admin_key': 'fixture-admin'}, client)
        self.resources = self.reopen()
        self.upstream.probe_owns = lambda *ids: self.resources.owns(*ids)
        self.upstream.probe_resources = lambda: ({r['group_id'] for r in self.resources.inventory()},
                                                  {r['key_id'] for r in self.resources.inventory()})
        self.accounts = {42: account(42, [9, 3]), 43: account(43, [9])}
        self.groups = {9: {'id': 9, 'name': 'shared'}, 3: {'id': 3, 'name': 'business'}}
        self.keys = {5: dict(id=5, name='business', group_id=9, user_id=1, key='ordinary', status='active')}
        self.writes, self.reads, self.usage = [], [], []
        self.owner, self.role, self.mode = 1, 'admin', 'standard'
        self.intercept = lambda method, path, data: None
        self.bind_error = False
        self.missing_reason = 'API_KEY_NOT_FOUND'
        self.created_keys = []
        self.allowed = [10]
        self.refusal = None

    def reopen(self):
        return ProbeResources(self.store, self.upstream, lambda: self.site, lambda: self.generation)

    async def handle(self, request):
        path, method, query = request.url.path, request.method, request.url.params
        if path.startswith(ADMIN + '/'):
            self.assertEqual(request.headers.get('x-api-key'), 'fixture-admin')
            self.assertNotIn('authorization', request.headers)
        else:
            self.assertTrue(path.startswith(KEYS) or path in ('/api/v1/auth/me', '/api/v1/groups/available'))
            self.assertNotIn('x-api-key', request.headers)
            self.assertEqual(request.headers.get('authorization'), 'Bearer ' + JWT)

        def page(rows):
            rows = list(rows)
            size = int(query['page_size'])
            return dict(page=1, page_size=size, total=len(rows), items=rows[:size])

        if path == ACCOUNTS + '/check-mixed-channel':
            self.assertEqual(json.loads(request.content)['group_ids'], [9, 3])
            return httpx.Response(200, json={'code': 0, 'data': {'has_risk': True}})
        if method != 'GET':
            body = json.loads(request.content)
            self.writes.append((method, path, body))
            self.assertFalse(self.resources.inventory()[0]['ready'])  # persisted intent before each mutation
            if self.refusal:
                return self.refusal
        else:
            self.reads.append(path)
        if path == '/api/v1/auth/me':
            data = dict(id=1, role=self.role, run_mode=self.mode)
        elif path == ADMIN + '/settings':
            data = {'session_binding_enabled': False}
        elif path == ACCOUNTS + '/42/models':
            data = [{'id': MODEL}]
        elif path == ADMIN + '/compliance':
            data = dict(required=False, acknowledgement=dict(admin_user_id=self.owner))
        elif path == ADMIN + '/users/1':
            data = dict(id=1, role=self.role, status='active')
        elif path == ACCOUNTS + '/42':
            if method == 'PUT':
                self.assertEqual(body, {'group_ids': [9, 3, 10]})
                self.accounts[42] = account(42, body['group_ids'])
            data = self.accounts[42]
        elif path == ACCOUNTS and query['group'] == 'ungrouped':
            data = page(r for r in self.accounts.values() if not r.get('group_ids'))
        elif path == ACCOUNTS:
            self.assertEqual((query['group'], query['lite']), ('10', 'true'))
            data = page(r for r in self.accounts.values() if 10 in r['group_ids'])
        elif path == GROUPS and method == 'POST':
            self.assertEqual(body, dict(name='指纹测试-A42', platform='openai', is_exclusive=True,
                                        subscription_type='standard', rate_multiplier=1))
            data = self.groups[10] = dict(body, id=10, status='active', fallback_group_id=None,
                                          fallback_group_id_on_invalid_request=None,
                                          model_routing_enabled=False, model_routing=None)
        elif path == GROUPS:
            data = page(self.groups.values())
        elif path == GROUPS + '/10':
            data = self.groups[10]
        elif path == GROUPS + '/10/api-keys':
            data = page(k for k in self.keys.values() if k['group_id'] == 10)
        elif path == '/api/v1/groups/available':
            data = [dict(id=gid, status='active') for gid in self.allowed]
        elif path == KEYS and method == 'POST':
            self.assertRegex(request.headers.get('Idempotency-Key', ''), '^helper-fpd-[0-9a-f]{64}$')
            self.created_keys.append(request.headers['Idempotency-Key'])
            kid = len(self.created_keys) + 5
            self.assertEqual(body, {'name': '指纹测试-A42'} | ({} if kid == 6 else {'group_id': 10}))
            data = self.keys[kid] = dict(id=kid, user_id=1, name=body['name'], key='fixture-probe',
                                         group_id=body.get('group_id'), status='active')
        elif path == KEYS or path == ADMIN + '/users/1/api-keys':
            data = page(self.keys.values())
        elif path.startswith(KEYS + '/'):
            kid = int(path.split('/')[-1])
            if kid not in self.keys:
                return httpx.Response(404, json={'code': 404, 'reason': self.missing_reason, 'message': 'private'})
            if method == 'PUT':
                if self.resources.inventory()[0]['stage'] != 'repair_pending':
                    self.assertEqual(body, {'status': 'inactive'})
                self.keys[kid].update(body)
            data = self.keys[kid]
        elif path == ADMIN + '/api-keys/6' and method == 'PUT':
            self.assertEqual(body, {'group_id': 10})
            if not self.bind_error:
                self.keys[6].update(body)
            data = dict(api_key=self.keys[6], auto_granted_group_access=True, granted_group_id=10)
        elif path == ADMIN + '/usage':
            self.assertEqual(dict(query), dict(page='1', page_size='4', sort_by='id', sort_order='desc',
                                               api_key_id='6', exact_total='true'))
            data = page(reversed(self.usage))
        else:
            self.fail(f'unexpected {method} {path}')
        data = deepcopy(data)
        error = self.intercept(method, path, data)
        if error or (self.bind_error and path == ADMIN + '/api-keys/6'):
            return httpx.Response(error or 503, text='fixture-probe')
        return httpx.Response(200, json={'code': 0, 'data': data})

    async def preview(self):
        return await self.resources.preview(42, 1, JWT)

    async def prepare(self, preview=None):
        info = preview or await self.preview()
        return await self.resources.prepare(42, 1, JWT, info['revision'])

    def add_usage(self, n=3):
        for i in range(n):
            uid = 107 + len(self.usage) * 7
            self.usage.append(dict(id=uid, request_id=f'local:{uid}', user_id=1, account_id=42,
                                   api_key_id=6, group_id=10, model=MODEL, upstream_model='provider-internal'))

    async def test_preview_preserves_business_bindings_and_reuses_registered_ids_only(self):
        original = deepcopy((self.accounts, self.groups, self.keys))
        plan = await self.preview()
        self.assertEqual(plan, await self.preview())
        self.assertEqual(plan['original_groups'], [9, 3])
        self.assertFalse(plan['ready'])
        self.assertFalse(self.writes or self.resources.inventory())
        row = await self.prepare(plan)
        self.assertEqual(row, dict(account_id=42, owner_id=1, group_id=10, key_id=6, group_name='指纹测试-A42',
                                   key_name='指纹测试-A42', ready=True, stage='ready'))
        self.assertEqual(self.accounts[42]['account_groups'][:2], original[0][42]['account_groups'])
        self.assertEqual(self.accounts[43], original[0][43])
        self.assertEqual(self.groups[9], original[1][9])
        self.assertEqual(self.keys[5], original[2][5])
        self.resources = self.reopen()
        self.assertEqual(self.resources.inventory(), [row])
        self.assertEqual(await self.prepare(), row)
        with self.assertRaises(UpstreamError):
            await self.prepare(plan)
        self.assertEqual(len(self.writes), 4)
        for secret in ('fixture-probe', 'fixture-admin', JWT, 'ordinary'):
            self.assertNotIn(secret, repr((plan, row, self.store.ledger_list(''))))
        self.site += '/other'
        self.assertEqual(self.resources.inventory(), [])
        with self.assertRaises(UpstreamError):
            await self.resources.begin(42, MODEL)

    async def test_actor_permissions_and_incomplete_or_reordered_bindings(self):
        for field, invalid in [('owner', 2), ('owner', True), ('mode', 'simple'), ('role', 'user')]:
            with self.subTest(field=field), patch.object(self, field, invalid), self.assertRaises(UpstreamError):
                await self.preview()
        for change in ({'priority': 0}, {'priority': True}, {'account_id': 43}, {'group_id': 3}):
            with patch.dict(self.accounts[42]['account_groups'][0], change), self.assertRaises(UpstreamError):
                await self.preview()
        for change in ({'account_groups': []}, {'group_ids': None}, {'group_ids': [9, 9]}, {'platform': 'composite'}):
            with patch.dict(self.accounts[42], change), self.assertRaises(UpstreamError):
                await self.preview()
        self.intercept = lambda m, p, d: 403 if p == ADMIN + '/compliance' else None
        with self.assertRaises(UpstreamError) as denied:
            await self.prepare()
        self.assertEqual(denied.exception.status, 403)
        self.assertFalse(self.writes)

    async def test_omitted_empty_membership_requires_independent_ungrouped_confirmation(self):
        del self.accounts[42]['group_ids'], self.accounts[42]['account_groups']
        self.assertEqual((await self.preview())['original_groups'], [])
        self.intercept = lambda m, p, d: d.update(items=[], total=0) if p == ACCOUNTS else None
        with self.assertRaises(UpstreamError):
            await self.preview()
        self.assertFalse(self.writes)

    async def test_mixed_channel_warning_precedes_any_write(self):
        self.accounts[42]['platform'] = 'anthropic'
        with self.assertRaisesRegex(UpstreamError, '混合渠道'):
            await self.preview()
        self.assertFalse(self.writes)

    async def test_dedicated_key_cannot_be_used_for_normal_models(self):
        await self.prepare()
        self.assertEqual([r['id'] for r in await self.upstream.admin_model_keys()], [5])
        self.assertEqual([r['id'] for r in await self.upstream.benchmark_keys()], [5])
        with self.assertRaises(UpstreamError):
            await self.upstream.benchmark_key(6, 10)
        with self.assertRaises(UpstreamError):
            await self.upstream.probe_key(5, 9, 1)
        with self.assertRaises(UpstreamError):
            await self.upstream.probe_key(6, 10, 2)
        self.assertEqual(await self.upstream.probe_key(6, 10, 1), self.keys[6]['key'])
        self.keys[6]['group_id'] = 9
        self.assertEqual([r['id'] for r in await self.upstream.benchmark_keys()], [5])

    async def test_no_adoption_of_same_name_or_existing_key(self):
        with patch.dict(self.groups[9], name='指纹测试-A42'), self.assertRaises(UpstreamError):
            await self.prepare()
        self.assertFalse(self.resources.inventory() or self.writes)
        def substitute(method, path, data):
            if path == KEYS and method == 'POST':
                data['id'] = 5
        self.intercept = substitute
        with self.assertRaises(UpstreamError):
            await self.prepare()
        self.assertIsNone(self.resources.inventory()[0]['key_id'])
        self.assertEqual(len(self.writes), 3)
        self.assertEqual(self.keys[5]['group_id'], 9)

    async def test_revision_and_immediate_prewrite_read_prevent_business_group_overwrite(self):
        info = await self.preview()
        self.accounts[42] = account(42, [3, 9])
        with self.assertRaises(UpstreamError):
            await self.prepare(info)
        self.assertFalse(self.writes)
        self.accounts[42] = account(42, [9, 3])
        def change(method, path, data):
            if path == GROUPS and method == 'POST':
                self.accounts[42] = account(42, [9, 3, 8])
        self.intercept = change
        with self.assertRaises(UpstreamError):
            await self.prepare(info)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.resources.inventory()[0]['group_id'], 10)
        with self.assertRaises(UpstreamError):
            await self.prepare()
        self.assertEqual(len(self.writes), 1)

    async def test_uncertain_group_never_adopted_or_recreated(self):
        self.intercept = lambda m, p, d: 503 if p == GROUPS and m == 'POST' else None
        with self.assertRaises(UpstreamError):
            await self.prepare()
        self.resources = self.reopen()
        self.assertIsNone(self.resources.inventory()[0]['group_id'])
        with self.assertRaisesRegex(UpstreamError, '重复创建'):
            await self.prepare()
        self.assertEqual(len(self.writes), 1)

    async def test_cancelled_key_readback_cleans_up_without_swallowing_cancellation(self):
        def cancel_once(method, path, data):
            if path == KEYS + '/6':
                self.intercept = lambda m, p, d: None
                raise asyncio.CancelledError()
        self.intercept = cancel_once
        with self.assertRaises(asyncio.CancelledError):
            await self.prepare()
        self.assertEqual(self.keys[6]['status'], 'inactive')
        self.assertEqual(self.resources.inventory()[0]['stage'], 'key_disabled')

    async def test_uncertain_create_never_replayed_after_restart(self):
        self.intercept = lambda m, p, d: 503 if p == KEYS and m == 'POST' else None
        with self.assertRaisesRegex(UpstreamError, '停用'):
            await self.prepare()
        self.resources = self.reopen()
        self.assertFalse(self.resources.inventory()[0]['ready'])
        with self.assertRaisesRegex(UpstreamError, '停用'):
            await self.prepare()
        self.assertEqual(len(self.writes), 3)

    async def test_interrupted_account_and_key_binds_resume_only_from_readback(self):
        for path in (ACCOUNTS + '/42', ADMIN + '/api-keys/6'):
            self.intercept = lambda m, p, d: 503 if p == path and m == 'PUT' else None
            with self.assertRaises(UpstreamError):
                await self.prepare()
            self.resources = self.reopen()
        self.assertTrue((await self.prepare())['ready'])
        self.assertEqual(len(self.writes), 4)

    async def test_failed_key_binding_disables_only_confirmed_unbound_key(self):
        self.bind_error = True
        with self.assertRaisesRegex(UpstreamError, '已停用'):
            await self.prepare()
        self.assertEqual(self.keys[6]['status'], 'inactive')
        self.assertEqual(self.keys[5]['status'], 'active')
        self.assertEqual(self.resources.inventory()[0]['stage'], 'key_disabled')
        with self.assertRaises(UpstreamError):
            await self.prepare()
        self.assertEqual(len(self.writes), 5)

    async def test_never_disable_or_rebind_if_key_moved(self):
        def moved(method, path, data):
            if path == KEYS + '/6':
                data['group_id'] = 9
        self.intercept = moved
        with self.assertRaisesRegex(UpstreamError, '原站核对'):
            await self.prepare()
        self.assertEqual(len(self.writes), 3)

    async def test_generation_change_during_remote_read_stops_all_further_calls(self):
        def rebind(method, path, data):
            if path == GROUPS + '/10':
                self.generation += 1
        self.intercept = rebind
        with self.assertRaises(UpstreamError):
            await self.prepare()
        self.assertEqual(self.reads[-1], GROUPS + '/10')
        self.assertEqual(len(self.writes), 1)

    async def test_routing_fallback_mixed_members_and_unschedulable_account_are_blocked(self):
        await self.prepare()
        for change in ({'fallback_group_id': 9}, {'fallback_group_id_on_invalid_request': 3}, {'is_exclusive': False},
                       {'platform': 'composite'}, {'model_routing_enabled': True}, {'account_count': 2},
                       {'rate_multiplier': True}, {'subscription_type': 'subscription'}):
            with patch.dict(self.groups[10], change), self.assertRaises(UpstreamError):
                await self.resources.begin(42, MODEL)
        with patch.dict(self.keys, {7: dict(self.keys[6], id=7)}), self.assertRaises(UpstreamError):
            await self.resources.begin(42, MODEL)
        with patch.dict(self.accounts[42], schedulable=False), self.assertRaises(UpstreamError):
            await self.resources.begin(42, MODEL)
        with patch.dict(self.keys[6], user_id=2), self.assertRaises(UpstreamError):
            await self.resources.begin(42, MODEL)
        with patch.dict(self.keys[6], quota=1, quota_used=1), self.assertRaises(UpstreamError):
            await self.prepare()
        key, evidence = await self.resources.begin(42, MODEL)
        self.assertEqual(key, 'fixture-probe')
        self.add_usage()
        self.accounts[43] = account(43, [9, 10])
        with self.assertRaises(UpstreamError):
            await self.resources.verify(evidence)
        self.assertEqual(len(self.writes), 4)

    async def test_resume_validates_existing_resources_without_opening_or_reprovisioning(self):
        with self.assertRaises(UpstreamError):
            await self.resources.validate_resume(42, 1)
        await self.prepare()
        self.accounts[42]['schedulable'] = False
        self.reads.clear()
        self.writes.clear()
        await self.resources.validate_resume(42, 1)
        self.assertFalse(self.accounts[42]['schedulable'])
        self.assertNotIn(ADMIN + '/usage', self.reads)
        with self.assertRaises(UpstreamError):
            await self.resources.validate_resume(42, 2)
        with patch.dict(self.accounts[42], account(42, [3, 10])), self.assertRaises(UpstreamError):
            await self.resources.validate_resume(42, 1)
        with patch.dict(self.groups[10], fallback_group_id=9), self.assertRaises(UpstreamError):
            await self.resources.validate_resume(42, 1)
        with patch.dict(self.keys[6], status='inactive'), self.assertRaises(UpstreamError):
            await self.resources.validate_resume(42, 1)
        with patch.object(self, 'owner', 2), self.assertRaises(UpstreamError):
            await self.resources.validate_resume(42, 1)
        self.assertFalse(self.writes)

    async def test_confirmed_repair_only_updates_the_original_ordinary_key(self):
        await self.prepare()
        self.writes.clear()
        baseline = deepcopy((self.accounts, self.groups, self.keys[5]))
        for action, status, gid, changes in (
            ('activate', 'inactive', 10, {'status': 'active'}),
            ('bind', 'active', None, {'group_id': 10}),
            ('bind_activate', 'inactive', None, {'group_id': 10, 'status': 'active'}),
        ):
            self.keys[6].update(status=status, group_id=gid, quota=5, quota_used=2)
            before = self.store.ledger_list('')
            check = await self.resources.check(42, 1, JWT)
            self.assertEqual(check.action, action)
            self.assertFalse(self.writes)
            self.assertEqual(before, self.store.ledger_list(''))
            await self.resources.repair(42, 1, JWT, action, check.revision)
            self.assertEqual(self.writes, [('PUT', KEYS + '/6', changes)])
            self.writes.clear()
            self.assertEqual((self.keys[6]['quota'], self.keys[6]['quota_used']), (5, 2))
            self.assertIsNone((await self.resources.check(42, 1, JWT)).action)
            self.assertTrue(self.resources.owns(1, 10, 6))
        self.assertEqual(baseline, (self.accounts, self.groups, self.keys[5]))
        self.assertNotIn(ADMIN + '/usage', self.reads)

    async def test_repair_rejects_foreign_extra_moved_expired_and_limited_keys(self):
        await self.prepare()
        self.writes.clear()
        for fields, message in [({'status': 'expired'}, '过期'), ({'expires_at': '2025-01-01T00:00:00Z'}, '过期'),
                                ({'status': 'quota_exhausted'}, '额度已用尽'), ({'quota': 2, 'quota_used': 2}, '额度已用尽'),
                                ({'group_id': 9}, '改绑'), ({'user_id': 2}, '不属于'), ({'name': 'foreign'}, '名称')]:
            with self.subTest(fields=fields), patch.dict(self.keys[6], fields), self.assertRaisesRegex(UpstreamError, message):
                await self.resources.check(42, 1, JWT)
        with patch.dict(self.keys, {8: dict(self.keys[6], id=8, user_id=2, status='inactive')}):
            with self.assertRaisesRegex(UpstreamError, '2 把'):
                await self.resources.check(42, 1, JWT)
            del self.keys[6]
            with self.assertRaisesRegex(UpstreamError, '不是登记'):
                await self.resources.check(42, 1, JWT)
        with patch.dict(self.groups[10], fallback_group_id=9), self.assertRaises(UpstreamError):
            await self.resources.check(42, 1, JWT)
        with self.assertRaises(UpstreamError):
            await self.resources.check(42, 2, JWT)
        self.assertFalse(self.writes)

    async def test_repair_never_creates_on_ambiguous_missing_or_incomplete_directory(self):
        await self.prepare()
        self.writes.clear()
        del self.keys[6]
        for reason in ('', 'NOT_FOUND', 'private'):
            with patch.object(self, 'missing_reason', reason), self.assertRaisesRegex(UpstreamError, '无权访问'):
                await self.resources.check(42, 1, JWT)
        with patch.dict(self.keys[5], name='指纹测试-A42'), self.assertRaisesRegex(UpstreamError, '同名'):
            await self.resources.check(42, 1, JWT)
        with patch.object(self, 'allowed', []), self.assertRaisesRegex(UpstreamError, '权限'):
            await self.resources.check(42, 1, JWT)
        for fields in ({'total_is_lower_bound': True}, {'total': 0}):
            self.intercept = lambda m, p, d: d.update(fields) if p == KEYS else None
            with self.assertRaises(UpstreamError):
                await self.resources.check(42, 1, JWT)
        self.assertFalse(self.writes)

    async def test_replace_deleted_key_same_group_only_after_confirmation_and_readback(self):
        await self.prepare()
        self.writes.clear()
        del self.keys[6]
        check = await self.resources.check(42, 1, JWT)
        self.assertEqual(check.action, 'replace')
        self.assertFalse(self.writes)
        await self.resources.repair(42, 1, JWT, 'replace', check.revision)
        self.assertEqual(self.writes, [('POST', KEYS, {'name': '指纹测试-A42', 'group_id': 10})])
        self.assertEqual(len(set(self.created_keys)), 2)
        self.assertTrue(self.resources.owns(1, 10, 7))
        self.assertFalse(self.resources.owns(1, 10, 6))
        self.assertEqual([k['id'] for k in await self.upstream.benchmark_keys()], [5])
        with self.assertRaises(UpstreamError):
            await self.resources.repair(42, 1, JWT, 'replace', check.revision)
        self.assertEqual(len(self.writes), 1)
        for secret in (JWT, self.keys[7]['key'], 'private'):
            self.assertNotIn(secret, repr((check, self.store.ledger_list(''))))

    async def test_repair_rechecks_changed_state_before_writing(self):
        await self.prepare()
        self.writes.clear()
        self.keys[6].update(group_id=None)
        check = await self.resources.check(42, 1, JWT)
        for fields in ({'status': 'inactive'}, {'group_id': 9}, {'quota': 8}):
            with patch.dict(self.keys[6], fields), self.assertRaises(UpstreamError):
                await self.resources.repair(42, 1, JWT, 'bind', check.revision)
        with patch.dict(self.keys, {8: dict(self.keys[6], group_id=10, id=8)}), self.assertRaises(UpstreamError):
            await self.resources.repair(42, 1, JWT, 'bind', check.revision)
        self.generation += 1
        with self.assertRaises(UpstreamError):
            await self.resources.repair(42, 1, JWT, 'bind', check.revision)
        self.assertFalse(self.writes)

    async def test_ambiguous_activation_after_restart_only_reconciles_readback(self):
        await self.prepare()
        self.writes.clear()
        self.keys[6].update(status='inactive')
        check = await self.resources.check(42, 1, JWT)
        self.intercept = lambda m, p, d: 503 if m == 'PUT' else None
        with self.assertRaisesRegex(UpstreamError, '修复结果'):
            await self.resources.repair(42, 1, JWT, 'activate', check.revision)
        self.resources = self.reopen()
        self.assertFalse(self.resources.owns(1, 10, 6))
        with self.assertRaisesRegex(UpstreamError, '修复结果'):
            await self.prepare()
        info = await self.resources.check(42, 1, JWT)
        self.assertEqual(info.action, 'reconcile')
        self.assertFalse(self.resources.owns(1, 10, 6))
        await self.resources.repair(42, 1, JWT, 'reconcile', info.revision)
        self.assertTrue(self.resources.owns(1, 10, 6))
        self.assertEqual(len(self.writes), 1)

    async def test_explicit_rate_or_permission_refusal_does_not_strand_a_repair(self):
        await self.prepare()
        self.writes.clear()
        del self.keys[6]
        for status, body in [(429, {'code': 'RATE_LIMITED'}), (403, {'code': 403, 'reason': 'GROUP_NOT_ALLOWED'}),
                             (403, {'code': 403, 'reason': 'API_KEY_COUNT_EXCEEDED'})]:
            self.refusal = httpx.Response(status, json=body)
            before = self.store.ledger_list('')
            check = await self.resources.check(42, 1, JWT)
            self.assertEqual(check.action, 'replace')
            with self.assertRaises(UpstreamError) as exc:
                await self.resources.repair(42, 1, JWT, 'replace', check.revision)
            self.assertEqual(exc.exception.status, status)
            self.assertEqual(self.store.ledger_list(''), before)
        self.assertEqual(len(self.writes), 3)
        self.assertEqual(len(self.created_keys), 1)

    async def test_429_after_replacement_preserves_the_pending_id_for_reconciliation(self):
        await self.prepare()
        self.writes.clear()
        del self.keys[6]
        check = await self.resources.check(42, 1, JWT)
        self.intercept = lambda m, p, d: 429 if p == KEYS + '/7' else None
        with self.assertRaisesRegex(UpstreamError, '待核对|尚未确认'):
            await self.resources.repair(42, 1, JWT, 'replace', check.revision)
        self.resources = self.reopen()
        row, = self.resources.inventory()
        self.assertEqual((row['key_id'], row['repair_key_id'], row['ready']), (6, 7, False))
        self.intercept = lambda *_: None
        check = await self.resources.check(42, 1, JWT)
        self.assertEqual(check.action, 'reconcile')
        await self.resources.repair(42, 1, JWT, 'reconcile', check.revision)
        self.assertTrue(self.resources.owns(1, 10, 7))
        self.assertEqual(len(self.writes), 1)

    async def test_unknown_replacement_id_never_adopts_or_creates_again(self):
        await self.prepare()
        self.writes.clear()
        del self.keys[6]
        check = await self.resources.check(42, 1, JWT)
        self.intercept = lambda m, p, d: 503 if m == 'POST' else None
        with self.assertRaisesRegex(UpstreamError, '修复结果'):
            await self.resources.repair(42, 1, JWT, 'replace', check.revision)
        self.resources = self.reopen()
        with self.assertRaisesRegex(UpstreamError, '不会按名称'):
            await self.resources.check(42, 1, JWT)
        with self.assertRaises(UpstreamError):
            await self.prepare()
        self.assertFalse(self.resources.owns(1, 10, 7))
        self.assertEqual(len(self.writes), 1)

    async def test_ready_trial_and_scheduled_request_budgets_with_real_adapter(self):
        await self.prepare()
        self.reads.clear()
        self.writes.clear()
        config = Config(self.site, 'fixture', 'a' * 32, db_path=':memory:', native_ui=True, price_catalog_url='')
        proxy = AsyncMock()
        proxy.profile.return_value = {'id': 1, 'role': 'admin', 'status': 'active'}
        app = create_app(config, upstream=self.upstream, store=self.store, native_proxy=proxy, background=False)
        probes = app.state.engine.fingerprints
        base = '/_helper/api/accounts/42/fingerprint'
        form = dict(action='test', model=MODEL, api='responses', method='text', interval_minutes=30)
        def probe(*args, **kwargs):
            self.add_usage()
            return MODEL, 1.0
        async with (app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://helper.test',
                                      headers={'Authorization': 'Bearer ' + JWT, 'X-Admin-UI-Request': '1'}) as client):
            with (patch('helper.fingerprint_cli.available', return_value=True),
                  patch('helper.fingerprint_cli.reference_ids', return_value={MODEL}),
                  patch('helper.fingerprint_cli.run_probe', side_effect=probe) as cli):
                pre = await client.post(base + '/preview', json=form)
                self.assertEqual(pre.status_code, 200)
                self.assertEqual(self.reads.count(ACCOUNTS + '/42'), 1)
                confirm = await client.post(base + '/confirm', json={'token': pre.json()['token']})
                self.assertEqual(confirm.status_code, 200)
                if probes.worker:
                    await probes.worker
                self.assertEqual(probes.describe(42)['last']['status'], 'passed')
                self.assertEqual(proxy.profile.await_count, 2)
                self.assertEqual(self.reads.count('/api/v1/auth/me'), 2)
                self.assertEqual(sum(p.startswith(ADMIN) for p in self.reads), 33)
                self.assertEqual(self.reads.count(GROUPS + '/10/api-keys'), 4)
                self.assertEqual(self.reads.count(ADMIN + '/compliance'), 4)
                self.assertEqual(self.reads.count(ADMIN + '/usage'), 3)
                self.assertEqual(cli.await_count, 1)
                self.reads.clear()
                settings = {k: v for k, v in form.items() if k != 'action'}
                probes._save(42, enabled=True, settings=settings, revision='plan')
                await probes._run(42, settings, 'plan', False, (probes.site(), probes.generation()))
                last = probes.describe(42)['last']
                self.assertEqual((last['manual'], last['status']), (False, 'passed'))
                self.assertEqual(len(self.reads), 18)
                self.assertEqual(self.reads.count(GROUPS + '/10/api-keys'), 2)
                self.assertEqual(self.reads.count(ADMIN + '/compliance'), 2)
                self.assertEqual(self.reads.count(ADMIN + '/usage'), 3)
                self.assertEqual(cli.await_count, 2)
                self.assertFalse(self.writes)

    async def test_trial_checks_member_and_owner_again_on_confirm_and_after_probe(self):
        await self.prepare()
        self.writes.clear()
        target = self.accounts[42]
        revision = (await self.resources.preview(42, 1, JWT, target=target))['revision']
        _, evidence = await self.resources.begin(42, MODEL)
        self.add_usage()
        for change in (patch.object(self, 'owner', 2), patch.object(self, 'role', 'user'),
                       patch.dict(self.keys[6], key='masked***'), patch.dict(self.keys[6], status='inactive'),
                       patch.dict(self.keys, {7: dict(self.keys[6], id=7)}),
                       patch.object(self.upstream, 'probe_owns', return_value=False)):
            with change:
                with self.assertRaises(UpstreamError):
                    await self.resources.prepare(42, 1, JWT, revision, target=target)
                with self.assertRaises(UpstreamError):
                    await self.resources.verify(evidence)
        self.assertFalse(self.writes)

    async def test_limit_on_provisioning_readback_is_not_a_preflight_rejection(self):
        preview = await self.preview()
        self.intercept = lambda m, p, d: 429 if p == GROUPS and m == 'GET' else None
        with self.assertRaises(UpstreamError) as preflight:
            await self.prepare(preview)
        self.assertEqual((preflight.exception.status, preflight.exception.retry_after), (429, 60))
        self.assertFalse(self.writes or self.resources.inventory())
        self.intercept = lambda m, p, d: 429 if p == GROUPS + '/10' else None
        with self.assertRaises(UpstreamError) as failure:
            await self.prepare(preview)
        self.assertEqual((failure.exception.status, failure.exception.retry_after), (502, None))
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.resources.inventory()[0]['stage'], 'group_created')

    async def test_round_exact_usage_handles_history_delayed_logging_and_repeat(self):
        await self.prepare()
        self.add_usage(15)
        _, evidence = await self.resources.begin(42, MODEL)
        self.add_usage(2)
        with patch('helper.fingerprint_resources.asyncio.sleep', side_effect=lambda _: self.add_usage(1)) as sleep:
            await self.resources.verify(evidence)
            self.assertEqual(sleep.await_count, 1)
        _, next_round = await self.resources.begin(42, MODEL)
        self.add_usage()
        await self.resources.verify(next_round)
        with self.assertRaises(UpstreamError):
            await self.resources.verify(evidence)
        self.assertNotIn(MODEL, repr(self.store.ledger_list('')))

    async def test_last_account_check_rejects_membership_or_schedulability_changes(self):
        await self.prepare()
        _, evidence = await self.resources.begin(42, MODEL)
        self.add_usage()
        await self.resources.verify(evidence)
        await self.resources.before_stop(evidence)
        for change in ({'schedulable': False}, account(42, [3, 10])):
            with patch.dict(self.accounts[42], change), self.assertRaises(UpstreamError):
                await self.resources.before_stop(evidence)

    async def test_round_rejects_wrong_or_ambiguous_usage_and_site_changes(self):
        await self.prepare()
        self.add_usage(1)
        _, evidence = await self.resources.begin(42, MODEL)
        self.add_usage()
        for change in ({'api_key_id': 7}, {'user_id': True}, {'model': 'unrelated'}, {'group_id': 9},
                       {'account_id': 43}, {'id': self.usage[1]['id']}, {'request_id': self.usage[1]['request_id']}):
            with self.subTest(change=change), patch.dict(self.usage[-1], change), self.assertRaises(UpstreamError):
                await self.resources.verify(evidence)
        with patch.dict(self.usage[0], id=100), self.assertRaises(UpstreamError):
            await self.resources.verify(evidence)
        self.usage.pop()
        with patch('helper.fingerprint_resources.asyncio.sleep') as sleep, self.assertRaises(UpstreamError):
            await self.resources.verify(evidence)
        self.assertLessEqual(sleep.await_count, 5)
        self.reads.clear()
        self.generation += 1
        with self.assertRaises(UpstreamError):
            await self.resources.verify(evidence)
        self.assertFalse(self.reads)

    async def test_invalid_page_or_fourth_delayed_log_prevents_attribution(self):
        await self.prepare()
        _, evidence = await self.resources.begin(42, MODEL)
        self.add_usage()
        for change in ({'total_is_lower_bound': True}, {'total': 4}, {'page': 2}):
            self.intercept = lambda m, p, d: d.update(change) if p == ADMIN + '/usage' else None
            with self.assertRaises(UpstreamError):
                await self.resources.verify(evidence)
        def replaced(method, path, data):
            if path == GROUPS + '/10':
                self.usage[-1]['id'] += 1
        self.intercept = replaced
        with self.assertRaises(UpstreamError):
            await self.resources.verify(evidence)

        def extra(method, path, data):
            if path == GROUPS + '/10':
                self.add_usage(1)
        self.intercept = extra
        with self.assertRaises(UpstreamError):
            await self.resources.verify(evidence)

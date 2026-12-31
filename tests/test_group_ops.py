"""End-to-end group operation contracts using a mutable in-memory sub2api."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from helper.app import _session_hash, create_app
from helper.config import Config
from helper.upstream import UpstreamError


ROOT = '/_helper/api/admin/group-ops'
BANNER = '/_helper/api/native/campaigns'
NOW = datetime(2026, 12, 23, 1, 0, tzinfo=timezone.utc)


def group(ident, *cards, platform='openai', rate=1.2):
    return {'id': ident, 'name': f'group-{ident}', 'platform': platform, 'rate_multiplier': rate,
            'subscription_type': 'standard' if ident == 1 else 'subscription', 'status': 'active',
            'is_exclusive': ident == 2, 'description': f'private-note-{ident}', 'i18n': {'en': {'name': 'private translation'}},
            'model_pricing': list(cards), 'long_context_pricing_enabled': ident == 1,
            'account_groups': [{'account_id': 456, 'secret': 'must-not-leak'}]}


class Gateway:
    def __init__(self):
        self.groups = {
            1: group(1, {'models': ['a', 'b'], 'input_price': 2e-6, 'cache_read_price': 0}),
            2: group(2, {'models': ['a', 'custom'], 'input_price': 1e-6}, rate=0.8),
            3: group(3, platform='deepseek'), 4: group(4), 5: group(5),
        }
        self.writes = []
        self.failures = {}
        self.settings = AsyncMock(return_value={'session_binding_enabled': False})
        self.close = AsyncMock()

    async def list_groups(self):
        return deepcopy(list(self.groups.values()))

    async def get_group(self, ident):
        if ident not in self.groups:
            raise UpstreamError('unavailable', 404)
        return deepcopy(self.groups[ident])

    async def set_group_rate(self, ident, value):
        self.writes.append((ident, value))
        if self.failures.get(ident) != 'ignore':
            self.groups[ident]['rate_multiplier'] = float(value)
        return await self.get_group(ident)

    async def set_group_pricing(self, ident, cards, description=None):
        self.writes.append((ident, cards, description))
        if self.failures.get(ident) == 'refuse':
            raise UpstreamError('must-not-leak', 403)
        if self.failures.get(ident) == 'ignore':
            return await self.get_group(ident)
        if cards is not None:
            self.groups[ident]['model_pricing'] = deepcopy(cards)
        if description is not None:
            self.groups[ident]['description'] = description
        if self.failures.get(ident) == 'timeout':
            raise TimeoutError('must-not-leak')
        return await self.get_group(ident)


class GroupOperationsTests(unittest.TestCase):
    def setUp(self):
        self.upstream = Gateway()
        self.config = Config('https://upstream.example.test', 'test-key', 'test-admin', db_path=':memory:',
                             price_catalog_url='', native_ui=True)
        self.proxy = AsyncMock()
        self.proxy.profile.return_value = {'id': 9, 'role': 'user', 'status': 'active'}
        self.app = create_app(self.config, upstream=self.upstream, native_proxy=self.proxy, background=False)
        self.client = self.enterContext(TestClient(self.app))
        self.auth = {'Authorization': 'Bearer ' + self.config.admin_token}
        self.member = {'Authorization': 'Bearer ' + 'user-session'}
        self.clock = self.enterContext(patch('helper.group_ops._now', return_value=NOW))
        self.sale = {'platform': 'openai', 'group_ids': [1, 2], 'name': '内部营销名称', 'reduction': '0.1',
                     'duration_minutes': 60, 'banner_text': '🎉 指定分组限时优惠 <b>纯文本</b>'}
        self.sync = {'platform': 'openai', 'group_ids': [2], 'source_id': 1}

    def post(self, path, body, expected=200):
        result = self.client.post(ROOT + path, json=body, headers=self.auth)
        self.assertEqual(result.status_code, expected, result.text)
        self.assertNotIn('must-not-leak', result.text)
        return result.json()

    def notices(self):
        response = self.client.get(BANNER, headers=self.member)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertEqual(set(response.json()), {'now', 'items'})
        return response.json()['items']

    def create_sale(self, **overrides):
        draft = self.post('/campaigns/preview', self.sale | overrides)
        return self.post('/campaigns/confirm', {'token': draft['token']})['campaign']

    def test_probe_group_not_selectable_for_pricing_or_marketing_by_id(self):
        self.app.state.engine.fingerprints.resources.inventory = lambda: [{'group_id': 2, 'key_id': 10}]
        self.upstream.groups[1]['name'] = self.upstream.groups[2]['name']
        visible = self.client.get(ROOT, headers=self.auth).json()['groups']
        self.assertEqual([r['id'] for r in visible], [1, 3, 4, 5])
        self.post('/campaigns/preview', self.sale, 409)
        self.post('/sync/preview', self.sync, 409)
        self.post('/sync/preview', self.sync | {'source_id': 2, 'group_ids': [1]}, 409)
        self.assertEqual(self.upstream.writes, [])

    def test_admin_only_sanitized_directory_and_validation(self):
        self.assertEqual(self.client.get(ROOT).status_code, 401)
        self.assertEqual(self.client.get(ROOT + '/campaigns', headers=self.member).status_code, 401)
        for route in ('sync/preview', 'campaigns/preview', 'sync/confirm', 'campaigns/confirm', 'campaigns/a/stop'):
            self.assertEqual(self.client.post(ROOT + '/' + route, json={}, headers=self.member).status_code, 401)
        data = self.client.get(ROOT, headers=self.auth)
        self.assertEqual(data.status_code, 200, data.text)
        for private in ('must-not-leak', 'private-note', 'translation', 'account_groups', 'model_pricing', 'input_price'):
            self.assertNotIn(private, data.text)
        self.assertEqual(data.json()['groups'][1]['subscription_type'], 'subscription')
        for bad in ({'reduction': '0.8'}, {'duration_minutes': 0}, {'reduction': '0.00001'}, {'reduction': -0.1},
                    {'group_ids': [1, 1]}, {'group_ids': [True]}, {'start_at': '2026-12-24T08:00:00'},
                    {'banner_text': 'x' * 101}, {'banner_text': 'not\none line'}, {'rate_multiplier': 1}):
            self.post('/campaigns/preview', self.sale | bad, 422)
        for bad in ({'source_id': 2}, {'include_description': 1}, {'mode': 'replace'}, {'model_pricing': []}):
            self.post('/sync/preview', self.sync | bad, 422)
        for path, body in (('/campaigns/preview', self.sale), ('/sync/preview', self.sync)):
            self.post(path, body | {'group_ids': [3]}, 409)
            self.post(path, body | {'group_ids': [404]}, 409)
            self.upstream.groups[5]['status'] = 'inactive'
            self.post(path, body | {'group_ids': [5]}, 409)
        self.upstream.groups[2].pop('model_pricing')
        self.post('/campaigns/preview', self.sale, 409)
        self.assertFalse(self.upstream.writes)

    def test_unusable_group_does_not_hide_the_remaining_directory(self):
        self.upstream.groups[5].update(rate_multiplier=0, status='inactive')
        data = self.client.get(ROOT, headers=self.auth).json()
        self.assertEqual([row['id'] for row in data['groups']], [1, 2, 3, 4])
        self.assertEqual(data['unavailable_count'], 1)
        self.post('/campaigns/preview', self.sale | {'group_ids': [5]}, 409)
        self.post('/sync/preview', self.sync | {'group_ids': [5]}, 409)
        self.assertFalse(self.upstream.writes)

    def test_campaign_banner_uses_only_confirmed_active_groups_and_real_login(self):
        self.assertEqual(self.client.get(BANNER).status_code, 401)
        draft = self.post('/campaigns/preview', self.sale)
        self.assertNotIn('_scope', draft['preview'])
        self.assertFalse(self.upstream.writes)
        self.assertEqual(self.notices(), [])
        self.upstream.settings.assert_not_awaited()
        confirm = {'token': draft['token']}
        self.post('/sync/confirm', confirm, 409)
        campaign = self.post('/campaigns/confirm', confirm)['campaign']
        self.post('/campaigns/confirm', confirm, 409)
        self.assertCountEqual(self.upstream.writes, [(1, '1.1'), (2, '0.7')])
        self.assertEqual(campaign['status'], 'running')
        self.assertEqual(campaign['banner_theme'], 'violet')
        self.assertEqual(self.notices(), [{'id': campaign['id'], 'text': self.sale['banner_text'],
                                          'end_at': campaign['end_at'], 'banner_theme': 'violet'}])
        self.proxy.profile.return_value['role'] = 'admin'
        self.assertEqual(len(self.notices()), 1)
        self.proxy.profile.return_value['status'] = 'disabled'
        self.assertEqual(self.client.get(BANNER, headers=self.member).status_code, 403)
        self.upstream.settings.return_value = {'session_binding_enabled': True}
        self.assertEqual(self.client.get(BANNER, headers=self.member).status_code, 409)
        self.assertEqual(self.proxy.profile.await_count, 3)
        self.upstream.settings.return_value = {'session_binding_enabled': False}
        self.proxy.profile.return_value['status'] = 'active'
        self.clock.return_value = NOW + timedelta(hours=1)
        self.assertEqual(self.notices(), [])  # expiration doesn't wait for the next engine tick
        self.client.portal.call(self.app.state.engine.tick, self.clock.return_value)
        self.assertCountEqual(self.upstream.writes[2:], [(1, '1.2'), (2, '0.8')])
        self.assertEqual(self.client.get(ROOT + '/campaigns', headers=self.auth).json()['campaigns'][0]['status'], 'ended')

    def test_theme_is_validated_and_frozen_alongside_the_advertised_copy(self):
        for invalid in ('#123456', 'url(https://invalid.example)', 'purple', 1, None, ['teal']):
            self.post('/campaigns/preview', self.sale | {'banner_theme': invalid}, 422)
        for theme in ('violet', 'blue', 'teal', 'amber', 'rose'):
            draft = self.post('/campaigns/preview', self.sale | {'banner_theme': theme})
            self.assertEqual(draft['preview']['banner_theme'], theme)
        self.assertFalse(self.upstream.writes)
        token = {'token': draft['token']}
        self.post('/campaigns/confirm', token | {'banner_theme': 'amber'}, 422)
        campaign = self.post('/campaigns/confirm', token)['campaign']
        self.assertEqual(campaign['banner_theme'], 'rose')
        self.assertEqual(self.client.get(ROOT + '/campaigns', headers=self.auth).json()['campaigns'], [campaign])
        self.assertEqual(self.notices(), [{'id': campaign['id'], 'text': self.sale['banner_text'],
                                          'end_at': campaign['end_at'], 'banner_theme': 'rose'}])

    def test_identical_banners_have_distinct_campaign_ids(self):
        first = self.create_sale(group_ids=[1])
        second = self.create_sale(group_ids=[4])
        ids = [item['id'] for item in self.notices()]
        self.assertCountEqual(ids, [first['id'], second['id']])
        self.assertNotEqual(ids[0], ids[1])

    def test_server_templates_freeze_exact_group_rates_without_accepting_browser_copy(self):
        self.upstream.groups[1].update(name='体验 <b>组</b>', rate_multiplier=0.3001)
        self.upstream.groups[4].update(name='常用组', subscription_type='standard', rate_multiplier=1.35)
        body = self.sale | {'group_ids': [1, 4], 'banner_template': 'compare', 'reduction': '0.1000', 'banner_theme': 'teal'}
        self.post('/campaigns/preview', body, 422)  # custom copy plus a template
        body.pop('banner_text')
        for invalid in ({'banner_template': 'unknown'}, {'banner_template': None}, {'groups': []},
                        {'banner_parts': ['fake']}, {'_banner_named': True}, {'reduction': '0.3001'}):
            self.post('/campaigns/preview', body | invalid, 422)
        brief = self.post('/campaigns/preview', body | {'banner_template': 'drop'})['preview']
        self.assertEqual(brief['banner_text'], '体验 <b>组</b>、常用组 · 倍率直降 0.1×')
        draft = self.post('/campaigns/preview', body)
        copy = '体验 <b>组</b> 0.3001× → 0.2001×，常用组 1.35× → 1.25× · 倍率直降 0.1×'
        self.assertEqual(draft['preview']['banner_text'], copy)
        self.assertEqual(draft['preview']['banner_template'], 'compare')
        self.assertNotIn('_banner_named', draft['preview'])
        self.assertFalse(self.upstream.writes)
        token = {'token': draft['token']}
        for alteration in ({'banner_template': 'drop'}, {'banner_text': 'fake'}, {'group_ids': [1]}):
            self.post('/campaigns/confirm', token | alteration, 422)
        sale = self.post('/campaigns/confirm', token)['campaign']
        self.assertEqual(sale['banner_text'], copy)
        self.assertEqual(self.notices(), [{'id': sale['id'], 'text': copy, 'end_at': sale['end_at'],
                                          'banner_theme': 'teal', 'banner_template': 'compare'}])
        self.assertCountEqual(self.upstream.writes, [(1, '0.2001'), (4, '1.25')])
        self.assertNotIn(copy, str(self.app.state.store.audits()))
        self.post('/campaigns/confirm', token, 409)

    def test_template_requires_explicit_public_standard_groups_and_never_truncates(self):
        body = self.sale | {'banner_template': 'compare', 'banner_text': ''}
        self.upstream.groups[2].update(name='内部专用', subscription_type='standard')
        for override in ({'is_exclusive': True}, {'is_exclusive': None}, {'is_exclusive': 0},
                         {'is_exclusive': False, 'subscription_type': 'subscription'},
                         {'name': '分组\n测试'}, {'name': 'x' * 90}, {'name': ' '}, {'name': 'x\u202ey'}):
            self.upstream.groups[2].update(is_exclusive=False, subscription_type='standard', name='内部专用')
            self.upstream.groups[2].update(override)
            with self.subTest(override=override):
                self.assertEqual(self.post('/campaigns/preview', body)['preview']['banner_text'], '2 个分组 · 倍率直降 0.1×')
        self.upstream.groups[2]['name'] = '内部专用'
        self.upstream.groups[2].pop('is_exclusive')
        directory = self.client.get(ROOT, headers=self.auth).json()['groups']
        self.assertIsNone(directory[1]['is_exclusive'])
        sale = self.create_sale(banner_template='drop', banner_text='')
        self.assertEqual(sale['banner_text'], '2 个分组 · 倍率直降 0.1×')
        self.assertEqual(self.notices(), [{'id': sale['id'], 'text': sale['banner_text'], 'end_at': sale['end_at'],
                                          'banner_theme': 'violet', 'banner_template': 'drop'}])

    def test_only_admin_can_delete_fully_restored_campaign_without_upstream_io(self):
        sale = self.create_sale()
        url = ROOT + '/campaigns/' + sale['id']
        engine = self.app.state.engine
        self.assertEqual(self.client.delete(url).status_code, 401)
        self.assertEqual(self.client.delete(url, headers=self.member).status_code, 401)
        self.assertEqual(self.client.delete(url, headers=self.auth).status_code, 409)
        self.clock.return_value = NOW + timedelta(hours=1)
        self.assertEqual(self.client.delete(url, headers=self.auth).status_code, 409)  # expired, not restored
        self.upstream.failures[1] = 'ignore'
        self.client.portal.call(engine.tick, self.clock.return_value)
        self.assertEqual(engine.campaigns.list()[0]['status'], 'restoring')
        self.assertEqual(self.client.delete(url, headers=self.auth).status_code, 409)
        self.upstream.failures.clear()
        self.client.portal.call(engine.tick, self.clock.return_value + timedelta(minutes=1))
        before = self.app.state.store.audits()
        writes = self.upstream.writes.copy()
        delete = engine.campaigns.delete

        def locked(ident):
            self.assertTrue(engine._tick_lock.locked())
            delete(ident)

        with patch.object(engine.campaigns, 'delete', locked), patch.object(self.upstream, 'list_groups') as listing, \
                patch.object(self.upstream, 'get_group') as read:
            response = self.client.delete(url, headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {'ok': True})
            self.assertEqual(self.client.delete(url, headers=self.auth).status_code, 404)
            listing.assert_not_awaited()
            read.assert_not_awaited()
        self.assertEqual(self.upstream.writes, writes)
        self.assertEqual(self.client.get(ROOT + '/campaigns', headers=self.auth).json()['campaigns'], [])
        event, *history = self.app.state.store.audits()
        self.assertEqual(history, before)
        self.assertEqual((event['action'], event['target']), ('group_campaign.delete', sale['id']))
        self.assertNotIn(self.sale['banner_text'], str(event))

    def test_banner_fails_closed_on_verification_failure_and_manual_price_change(self):
        sale = self.create_sale()
        engine = self.app.state.engine
        with patch.object(self.upstream, 'list_groups', side_effect=UpstreamError('offline')):
            self.client.portal.call(engine.tick, NOW)
            self.assertEqual(self.notices(), [])
        with patch.object(self.upstream, 'list_groups', wraps=self.upstream.list_groups) as listing:
            self.client.portal.call(engine.tick, NOW)
            self.assertEqual(len(self.notices()), 1)
            self.assertEqual(len(self.notices()), 1)
            listing.assert_awaited_once()
        self.upstream.groups[2]['rate_multiplier'] = 1.6
        self.client.portal.call(engine.tick, NOW)
        self.assertEqual(self.notices(), [])
        ended = self.post(f"/campaigns/{sale['id']}/stop", {})['campaign']
        self.assertEqual([g['status'] for g in ended['groups']], ['restored', 'conflict'])
        self.assertEqual(self.client.delete(ROOT + '/campaigns/' + sale['id'], headers=self.auth).status_code, 409)
        self.assertEqual(self.upstream.groups[2]['rate_multiplier'], 1.6)

    def test_appointment_checks_billing_type_before_writing(self):
        self.create_sale(start_at=(NOW + timedelta(minutes=10)).isoformat())
        self.upstream.groups[2]['subscription_type'] = 'standard'
        self.client.portal.call(self.app.state.engine.tick, NOW + timedelta(minutes=11))
        self.assertEqual(self.upstream.writes, [(1, '1.1')])
        self.clock.return_value = NOW + timedelta(minutes=11)
        self.assertEqual(self.notices(), [])

    def test_cancel_stop_partial_failure_and_no_announcement(self):
        scheduled = self.create_sale(start_at=(NOW + timedelta(hours=1)).isoformat())
        self.assertFalse(self.upstream.writes)
        self.assertEqual(self.notices(), [])
        url = ROOT + '/campaigns/' + scheduled['id']
        self.assertEqual(self.client.delete(url, headers=self.auth).status_code, 409)
        self.post(f"/campaigns/{scheduled['id']}/stop", {})
        self.assertEqual(self.client.delete(url, headers=self.auth).status_code, 409)
        silent = self.create_sale(banner_text='')
        self.assertEqual(self.notices(), [])
        self.post(f"/campaigns/{silent['id']}/stop", {})
        self.upstream.failures[2] = 'ignore'
        partial = self.create_sale()
        self.assertEqual(self.notices(), [])
        self.post(f"/campaigns/{partial['id']}/stop", {})
        self.assertEqual(self.upstream.groups[1]['rate_multiplier'], 1.2)
        self.upstream.failures.clear()
        live = self.create_sale(group_ids=[1])
        self.assertEqual(len(self.notices()), 1)
        self.post(f"/campaigns/{live['id']}/stop", {})
        self.assertEqual(self.notices(), [])
        self.assertNotIn(self.sale['banner_text'], str(self.app.state.store.audits()))

    def test_sync_from_standard_to_subscription_preserves_fields_and_rejects_replay(self):
        # Group-wide image pricing is not part of the per-model card being copied.
        self.upstream.groups[1]['image_price_8k'] = 0.5
        self.upstream.groups[2]['image_price_8k'] = 0.75
        plan = self.post('/sync/preview', self.sync)
        self.assertNotIn('private-note', str(plan))
        target, = plan['targets']
        self.assertEqual((target['added'], target['updated'], target['removed']), (['b'], ['a'], []))
        self.assertFalse(self.upstream.writes)
        before = deepcopy(self.upstream.groups[2])
        token = {'token': plan['token']}
        result = self.post('/sync/confirm', token)['results'][0]
        self.assertEqual(result['status'], 'updated')
        self.post('/sync/confirm', token, 409)
        after = deepcopy(self.upstream.groups[2])
        cards = after.pop('model_pricing')
        before.pop('model_pricing')
        self.assertEqual(after, before)
        self.assertEqual([card['models'] for card in cards], [['a', 'b'], ['custom']])
        self.assertEqual(cards[0]['cache_read_price'], 0)
        self.assertEqual(cards[1]['input_price'], 1e-6)
        self.assertEqual(self.upstream.writes[0][2], None)
        plan = self.post('/sync/preview', self.sync)
        self.assertEqual(plan['targets'][0]['status'], 'unchanged')
        self.post('/sync/confirm', {'token': plan['token']})
        self.assertEqual(len(self.upstream.writes), 1)

    def test_unchanged_prices_do_not_travel_with_a_description_only_update(self):
        self.upstream.groups[2]['model_pricing'] = deepcopy(self.upstream.groups[1]['model_pricing'])
        self.upstream.groups[1]['description'] = ''
        draft = self.post('/sync/preview', self.sync | {'include_description': True})
        self.assertEqual(draft['targets'][0]['changes'], [])
        result = self.post('/sync/confirm', {'token': draft['token']})
        self.assertEqual(result['results'][0]['status'], 'updated')
        self.assertEqual(self.upstream.writes, [(2, None, '')])

    def test_mirror_requires_explicit_deletions_and_description_opt_in(self):
        body = self.sync | {'mode': 'mirror', 'include_description': True}
        plan = self.post('/sync/preview', body)
        self.assertEqual(plan['targets'][0]['removed'], ['custom'])
        self.assertEqual(plan['targets'][0]['description_change'], {'before': 'private-note-2', 'after': 'private-note-1'})
        self.post('/sync/confirm', {'token': plan['token']}, 409)
        self.assertFalse(self.upstream.writes)
        plan = self.post('/sync/preview', body)
        result = self.post('/sync/confirm', {'token': plan['token'], 'confirm_removals': True})
        self.assertEqual(result['results'][0]['status'], 'updated')
        self.assertEqual(self.upstream.groups[2]['description'], 'private-note-1')
        self.assertEqual(len(self.upstream.groups[2]['model_pricing']), 1)
        self.assertNotIn('private-note', str(self.app.state.store.audits()))

    def test_stale_snapshots_one_time_token_and_mixed_results(self):
        for ident in (1, 2):
            preview = self.post('/sync/preview', self.sync)
            self.upstream.groups[ident]['rate_multiplier'] += 0.1
            result = self.post('/sync/confirm', {'token': preview['token']})
            self.assertEqual(result['results'][0]['status'], 'conflict')
        self.assertFalse(self.upstream.writes)
        self.upstream.groups[4]['model_pricing'] = None
        plan = self.post('/sync/preview', self.sync | {'group_ids': [2, 4, 5]})
        self.upstream.failures.update({2: 'refuse', 5: 'timeout'})
        results = self.post('/sync/confirm', {'token': plan['token']})['results']
        self.assertEqual([r['status'] for r in results], ['failed', 'blocked', 'updated'])
        self.assertEqual([w[0] for w in self.upstream.writes], [2, 5])
        self.upstream.failures[2] = 'ignore'
        plan = self.post('/sync/preview', self.sync)
        self.assertEqual(self.post('/sync/confirm', {'token': plan['token']})['results'][0]['status'], 'uncertain')
        self.upstream.groups[1]['model_pricing'] = []
        self.post('/sync/preview', self.sync, 409)

    def test_preview_tokens_are_bound_to_the_admin_and_expire(self):
        with patch('helper.group_ops.time') as clock:
            clock.monotonic.return_value = 1000
            preview = self.post('/sync/preview', self.sync)
            token = {'token': preview['token']}
            with patch('helper.app._wall_time', return_value=1):
                self.upstream.request = AsyncMock(return_value={'required': False})
                self.app.state.store.create_admin_session(_session_hash('different-session'), 100, 1)
                other = {'Authorization': 'Bearer ' + 'different-session'}
                self.assertEqual(self.client.get(ROOT, headers=other).status_code, 200)
                self.assertEqual(self.client.post(ROOT + '/sync/confirm', headers=other, json=token).status_code, 409)
            clock.monotonic.return_value = 1300
            self.post('/sync/confirm', token, 409)
        self.assertFalse(self.upstream.writes)

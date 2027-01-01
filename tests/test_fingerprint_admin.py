"""Console fingerprint management, with no real account, key, mail or model calls."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient
import httpx

from helper.app import _session_hash, create_app
from helper.config import Config
from helper.upstream import UpstreamError

if __package__:
    from .test_app import FakeMailer, FakeUpstream
else:
    from test_app import FakeMailer, FakeUpstream


ROOT = '/_helper/api/admin/fingerprints'
NOW = datetime(2027, 1, 1, 9, 30, tzinfo=timezone.utc)
SETTINGS = dict(model='reference', method='text', api='responses', interval_minutes=30)
RESOURCE = dict(account_id=2, owner_id=99, group_id=77, key_id=35, stage='ready', ready=True,
                group_name='private', key_name='private')
PLAN = dict(name='daytime', account_ids=[2], enabled=True, start='09:00', end='18:00', timezone='UTC')


class FingerprintAdminTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeUpstream()
        self.target = self.api.accounts[1]
        self.target.update(platform='openai', credentials={'secret': 'private'}, notes='private')
        self.api.list_accounts = AsyncMock(wraps=self.api.list_accounts)
        self.api.model_key_owner = AsyncMock(return_value=99)
        self.api.account_model_ids = AsyncMock(return_value=['reference'])
        self.api.request = AsyncMock(side_effect=lambda *args: dict(self.target))
        self.api.set_schedulable = AsyncMock(side_effect=lambda uid, value: self.target.update(schedulable=value))
        self.config = Config('http://gateway.internal:8000', 'fake', 'a' * 32, native_ui=True, db_path=':memory:',
                             sub2api_public_url='https://site.example.test/subpath', price_catalog_url='')
        self.auth = {'Authorization': 'Bearer ' + self.config.admin_token}
        self.app = create_app(self.config, upstream=self.api, mailer=FakeMailer(), background=False)
        self.client = self.enterContext(TestClient(self.app))
        self.service = self.app.state.engine.fingerprints
        self.service.resources.inventory = Mock(return_value=[RESOURCE])
        self.service.resources.validate_resume = AsyncMock(return_value=None)
        self.service.resources.prepare = AsyncMock()
        self.service.resources.begin = AsyncMock()
        self.service.alerts.summaries = Mock(return_value={})
        self.enterContext(patch('helper.fingerprints._now', return_value=NOW))
        self.available = self.enterContext(patch('helper.fingerprint_cli.available', return_value=True))
        self.bank = self.enterContext(patch('helper.fingerprint_cli.reference_ids', return_value={'reference'}))
        self.run_cli = self.enterContext(patch('helper.fingerprint_cli.run_probe'))
        self.service._save(2, enabled=True, revision='private', settings=SETTINGS,
                           next_at=(NOW + timedelta(minutes=30)).isoformat())

    def tearDown(self):
        self.run_cli.assert_not_called()
        self.service.resources.prepare.assert_not_called()
        self.service.resources.begin.assert_not_called()
        self.assertIsNone(self.service.worker)

    def read(self, expected=200):
        response = self.client.get(ROOT, headers=self.auth)
        self.assertEqual(response.status_code, expected, response.text)
        self.assertNotIn('private', response.text)
        self.assertNotIn('gateway.internal', response.text)
        return response.json()

    def row(self):
        return next(r for r in self.read()['items'] if r['account_id'] == 2)

    def post(self, method, body, expected=200, *, uid=2, headers=None):
        result = self.client.post(f'{ROOT}/{uid}/{method}', json=body, headers=self.auth if headers is None else headers)
        self.assertEqual(result.status_code, expected, result.text)
        self.assertNotIn('private', result.text)
        self.assertNotIn('gateway.internal', result.text)
        return result.json()

    def preview(self, action, expected=200, *, version=None):
        body = {'action': action, 'version': version or self.row()['version']}
        return self.post('preview', body, expected)

    def confirm(self, preview, expected=200, **kwargs):
        return self.post('confirm', {'token': preview['token']}, expected, **kwargs)

    def test_one_directory_and_local_snapshots_only_visible_whitelisted_fields(self):
        last = dict(at=NOW.isoformat(), status='error', manual=True, model='reference', api='responses',
                    method='double', round=2, elapsed_ms=19500, message='有效样本 2/3 · 第 3 条响应未完整结束',
                    diagnostic=dict(code='incomplete', valid_samples=2, failed_sample=3))
        skip = dict(at=(NOW + timedelta(minutes=30)).isoformat(), message='本次跳过：账号未开启调度')
        alert = dict(status='partial', sent=1, total=2, message='部分发送成功')
        self.service.alerts.summaries.return_value = {'private': alert | {'recipients': ['private']}}
        self.service._save(2, last=last | {'report': 'private', 'diagnostic': last['diagnostic'] | {'raw': 'private'}},
                           last_skip=skip | {'raw': 'private'}, alert_id='private')
        self.service._save(99, isolated=True, last=dict(message='private'))
        self.api.accounts[0]['schedulable'] = 'false'
        self.api.accounts.extend(dict(id=i, name=f'A{i}') for i in range(101, 501))
        result = self.read()
        self.assertEqual(result['site_origin'], 'https://site.example.test')
        self.assertTrue(result['native_ui'])
        self.assertEqual(len(result['items']), 402)
        first, row = result['items'][:2]
        self.assertIsNone(first['schedulable'])
        self.assertEqual(first['actions'], [])
        self.assertIsNone(first['resource'])
        self.assertEqual(row['actions'], ['disable'])
        self.assertEqual(row['last'], last)
        self.assertEqual(row['last_skip'], skip)
        self.assertEqual(row['alert'], alert)
        self.assertEqual(row['resource'], {'ready': True, 'stage': 'ready'})
        self.assertEqual(row['platform'], 'openai')
        self.assertEqual(row['account_name'], self.target['name'])
        self.assertFalse(row['isolated'])
        self.assertNotIn('revision', row)
        self.assertTrue(row['version'])
        self.api.list_accounts.assert_awaited_once_with()
        self.service.resources.inventory.assert_called_once_with()
        self.service.alerts.summaries.assert_called_once_with()
        self.api.model_key_owner.assert_not_called()
        self.service.resources.validate_resume.assert_not_called()
        self.api.account_model_ids.assert_not_called()
        self.api.request.assert_not_called()
        self.bank.assert_not_called()

    def test_dispatch_hint_is_independent_of_switch_plan_and_historical_error(self):
        until = (NOW + timedelta(hours=1)).isoformat()
        self.target.update(temp_unschedulable_until=until, error_message='private',
                           temp_unschedulable_reason='{"source":"account_scheduling_threshold","window":"7d",'
                                                     '"threshold_percent":95,"error_message":"private"}')
        self.api.accounts[0].update(status='private', schedulable=True)
        self.api.accounts.append(dict(id=48, status='active', schedulable=True,
                                      temp_unschedulable_until=until, temp_unschedulable_reason='private'))
        last = dict(at=NOW.isoformat(), status='error', manual=True, message='HTTP 429')
        self.service._save(2, last=last)
        first, row, unconfigured = self.read()['items']
        self.assertIn('无法确认', first['dispatch_block']['reason'])
        self.assertTrue(row['schedulable'])
        self.assertEqual(row['dispatch_block'], {'reason': '账号用量已达到原站 95% 自动停调阈值（7 天窗口）', 'until': until})
        self.assertEqual(row['last'], last)
        self.assertEqual(row['actions'], ['disable'])
        self.assertEqual(unconfigured['dispatch_block'], {'reason': '原站已临时停调该账号', 'until': until})
        self.assertFalse(unconfigured['enabled'])
        self.api.list_accounts.assert_awaited_once_with()
        self.target['temp_unschedulable_until'] = NOW.isoformat()
        current = self.row()
        self.assertNotIn('dispatch_block', current)
        self.assertEqual(current['last'], last)
        self.assertEqual(current['version'], row['version'])
        self.api.request.assert_not_awaited()
        self.api.account_model_ids.assert_not_awaited()
        self.api.set_schedulable.assert_not_awaited()

    def test_admin_authorization_cookie_write_guard_and_input_shape(self):
        preview = self.preview('disable')
        payload = {'action': 'disable', 'version': self.row()['version']}
        for headers in ({}, {'Authorization': 'Bearer ' + 'user-jwt'}, {'Authorization': 'Bearer ' + 'admin-jwt'}):
            self.assertEqual(self.client.get(ROOT, headers=headers).status_code, 401)
            self.post('preview', payload, 401, headers=headers)
            self.confirm(preview, 401, headers=headers)
        self.post('preview', payload | {'action': 'test'}, 422)
        self.post('preview', payload | {'model': 'private'}, 422)
        self.post('preview', payload, 422, uid=0)
        self.post('confirm', {'token': preview['token'], 'action': 'release'}, 422)
        with patch('helper.app._wall_time', return_value=1):
            self.api.request.side_effect = None
            self.api.request.return_value = {'required': False}
            self.service.store.create_admin_session(_session_hash('different-session'), 100, 1)
            self.client.cookies.set('helper_admin_session', 'different-session')
            self.assertEqual(self.client.get(ROOT).status_code, 200)
            self.post('preview', payload, 403, headers={})
            self.confirm(preview, 403, headers={})
            self.confirm(preview, 409, headers={'X-Helper-UI': '1'})
        self.assertTrue(self.row()['enabled'])

    def test_directory_and_snapshot_errors_never_report_zero_or_leak_details(self):
        self.api.list_accounts.side_effect = UpstreamError('private')
        self.read(502)
        self.api.list_accounts.side_effect = None
        self.service.alerts.summaries.side_effect = RuntimeError('private')
        self.read(502)

    def test_unavailable_native_ui_is_read_only(self):
        old = self.preview('disable')
        self.service.config = lambda: replace(self.config, native_ui=False)
        self.assertFalse(self.read()['native_ui'])
        self.assertEqual(self.row()['actions'], [])
        self.preview('disable', 409)
        self.confirm(old, 409)
        self.assertTrue(self.row()['enabled'])

    def test_identity_and_visibility_rechecked_for_preview_and_confirmation(self):
        row = self.row()
        self.api.model_key_owner.side_effect = UpstreamError('private', 403)
        self.preview('disable', 403, version=row['version'])
        self.api.model_key_owner.side_effect = None
        saved = self.preview('disable')
        self.api.model_key_owner.return_value = 88
        self.confirm(saved, 403)
        self.api.model_key_owner.return_value = 99
        self.confirm(saved, 409)
        saved = self.preview('disable')
        self.api.accounts.remove(self.target)
        self.preview('disable', 404, version=row['version'])
        self.confirm(saved, 404)
        self.assertTrue(self.service.jobs()['2']['enabled'])

    def test_admin_actions_have_no_per_ip_business_limit(self):
        for _ in range(16):
            for action in ('disable', 'resume'):
                self.confirm(self.preview(action))
        self.assertEqual(self.api.model_key_owner.await_count, 64)
        self.assertTrue(self.row()['enabled'])
        self.api.set_schedulable.assert_not_awaited()

    def test_single_use_expiry_wrong_account_and_rebind(self):
        with patch('helper.fingerprint_admin.time') as clock:
            clock.monotonic.return_value = 100
            saved = self.preview('disable')
            self.confirm(saved, 409, uid=1)
            clock.monotonic.return_value = 400
            self.confirm(saved, 409)
        old = self.row()
        saved = self.preview('disable')
        self.service.generation = lambda: 1
        self.confirm(saved, 409)
        self.preview('disable', 409, version=old['version'])
        self.assertTrue(self.row()['enabled'])
        saved = self.preview('disable')
        self.assertEqual(self.confirm(saved), {'ok': True})
        self.confirm(saved, 409)
        self.assertFalse(self.row()['enabled'])
        self.api.set_schedulable.assert_not_called()

    def test_site_switch_rejects_old_version_token_and_hides_original_job(self):
        old = self.row()
        saved = self.preview('disable')
        self.service.config = lambda: replace(self.config, sub2api_url='https://second.example.test')
        self.assertFalse(self.row()['enabled'])
        self.assertNotIn('model', self.row())
        self.service._save(2, enabled=True, revision='private', settings=SETTINGS, next_at=old['next_at'])
        self.preview('disable', 409, version=old['version'])
        self.confirm(saved, 409)
        self.assertTrue(self.row()['enabled'])

    def test_rebind_during_directory_read_discarded(self):
        async def rebind():
            self.service.generation = lambda: 42
            return self.api.accounts
        self.api.list_accounts.side_effect = rebind
        self.read(409)
        self.service.resources.inventory.assert_not_called()

    def test_auto_isolation_and_stop_readback_invalidate_unchanged_revision(self):
        original = self.row()
        old = self.preview('disable')
        self.service._save(2, isolated=True, stop_unconfirmed=True, next_at=None)
        self.confirm(old, 409)
        self.preview('disable', 409, version=original['version'])
        release = self.preview('release')
        self.service._save(2, stop_unconfirmed=False)
        self.confirm(release, 409)
        self.assertEqual(self.service.jobs()['2']['revision'], 'private')
        self.assertTrue(self.row()['isolated'])
        self.api.set_schedulable.assert_not_called()

    def test_disable_keeps_hold_release_follows_current_time_window(self):
        self.target['schedulable'] = False
        self.service._save(2, isolated=True, next_at=None)
        self.assertEqual(self.row()['actions'], ['disable', 'release'])
        release = self.preview('release')
        self.confirm(self.preview('disable'))
        self.confirm(release, 409)
        self.assertTrue(self.row()['isolated'])
        self.assertEqual(self.row()['actions'], ['release'])
        self.preview('resume', 409)
        release = self.preview('release')
        self.assertIn('立即接单', release['message'])
        plan = self.service.store.create('schedules', PLAN | {'start': '10:00'})
        self.confirm(release, 409)
        release = self.preview('release')
        self.service.store.update('schedules', plan['id'], {'last_run_at': NOW.isoformat()})
        self.confirm(release)
        self.api.set_schedulable.assert_not_called()
        self.assertFalse(self.row()['isolated'])
        self.assertFalse(self.row()['enabled'])
        self.assertIsNone(self.row()['next_at'])
        self.service._save(2, isolated=True)
        self.service.store.update('schedules', plan['id'], {'start': '09:00'})
        self.confirm(self.preview('release'))
        self.api.set_schedulable.assert_awaited_once_with(2, True)

    def test_concurrent_release_and_disable_only_apply_one_confirmed_change(self):
        self.target['schedulable'] = False
        self.service._save(2, isolated=True, next_at=None)
        tokens = [self.preview(action)['token'] for action in ('release', 'disable')]

        async def race():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver') as client:
                return await asyncio.gather(*(client.post(f'{ROOT}/2/confirm', headers=self.auth, json={'token': token})
                                              for token in tokens))

        results = self.client.portal.call(race)
        self.assertCountEqual([r.status_code for r in results], [200, 409])
        row = self.row()
        self.assertNotEqual(row['isolated'], row['enabled'])
        self.assertEqual(self.api.set_schedulable.await_count, int(not row['isolated']))

    def test_release_failure_keeps_isolation_and_does_not_replay(self):
        self.target['schedulable'] = False
        self.service._save(2, isolated=True, next_at=None)
        self.api.set_schedulable.side_effect = TimeoutError('private')
        release = self.preview('release')
        self.confirm(release, 502)
        self.confirm(release, 409)
        self.api.set_schedulable.assert_awaited_once_with(2, True)
        self.assertTrue(self.row()['isolated'])

    def test_resume_only_next_period_preserves_last_result_and_does_not_change_routing(self):
        self.target['schedulable'] = False
        self.service.disable(2, 99)
        last = dict(at=NOW.isoformat(), status='passed', manual=False, model='reference', prediction='reference',
                    probability=0.99, message='指纹匹配')
        self.service._save(2, last=last, last_skip=dict(at=NOW.isoformat(), message='未调度'))
        self.assertEqual(self.row()['actions'], ['resume'])
        first, second = self.preview('resume'), self.preview('resume')
        self.assertIn('真实额度', first['message'])
        self.assertIn('停止', first['message'])
        self.assertFalse(self.row()['enabled'])
        self.service.resources.validate_resume.assert_not_called()
        async def verify_in_lock(uid, owner):
            self.assertTrue(self.app.state.engine._tick_lock.locked())
        self.service.resources.validate_resume.side_effect = verify_in_lock
        self.confirm(first)
        self.confirm(second, 409)
        row = self.row()
        self.assertTrue(row['enabled'])
        self.assertIsNone(row['last_skip'])
        self.assertEqual(row['last'], last)
        self.assertEqual(row['next_at'], (NOW + timedelta(minutes=30)).isoformat())
        self.assertFalse(row['schedulable'])
        self.api.account_model_ids.assert_awaited_once_with(2)
        self.service.resources.validate_resume.assert_awaited_once_with(2, 99)
        self.api.set_schedulable.assert_not_called()
        self.assertIn('fingerprint.resume', repr(self.service.store.audits()))

    def test_policy_and_streak_project_separately_from_last_measurement(self):
        row = self.row()
        self.assertEqual((row['strategy'], row['threshold'], row['streak']), ('pessimistic', 95, 0))
        measured = dict(status='recheck', at=NOW.isoformat(), threshold=80, strategy='optimistic', streak=2, manual=False)
        self.service._save(2, settings=SETTINGS | {'strategy': 'optimistic', 'threshold': 80}, streak=2, last=measured)
        row = self.row()
        self.assertEqual((row['strategy'], row['threshold'], row['streak']), ('optimistic', 80, 2))
        self.assertEqual(row['last'], measured)
        self.confirm(self.preview('disable'))
        self.assertEqual(self.row()['streak'], 0)
        preview = self.preview('resume')
        for text in ('80%', '乐观策略', '10 分钟', '连续 3 次', '付费'):
            self.assertIn(text, preview['message'])
        self.assertNotIn('95%', preview['message'])
        self.confirm(preview)
        row = self.row()
        self.assertEqual((row['strategy'], row['threshold'], row['streak']), ('optimistic', 80, 0))
        self.assertEqual(row['last'], measured)
        self.assertEqual(row['next_at'], (NOW + timedelta(minutes=30)).isoformat())
        self.api.set_schedulable.assert_not_called()

    def test_manual_only_legacy_running_and_unready_are_not_resumable(self):
        self.service.disable(2, 99)
        for settings in ({}, SETTINGS | {'expected': 'other'}, SETTINGS | {'interval_minutes': 0},
                         SETTINGS | {'action': 'test'}, SETTINGS | {'interval_minutes': 30.0},
                         SETTINGS | {'strategy': 'unknown'}, SETTINGS | {'threshold': True}):
            self.service._save(2, settings=settings, last={'status': 'error', 'manual': True})
            self.assertNotIn('resume', self.row()['actions'])
            self.preview('resume', 409)
        self.service._save(2, settings=SETTINGS)
        self.service.running_id = 2
        self.preview('resume', 409)
        self.service.running_id = None
        self.service.resources.inventory.return_value = [RESOURCE | {'ready': False, 'stage': 'creating_key'}]
        self.preview('resume', 409)
        self.service.resources.inventory.return_value = []
        self.preview('resume', 409)
        self.service.resources.validate_resume.assert_not_called()

    def test_resume_revalidates_owner_models_bank_and_live_resources(self):
        self.service.disable(2, 99)
        original = self.service.jobs()
        self.api.model_key_owner.return_value = 88
        self.preview('resume', 403)
        self.api.model_key_owner.return_value = 99
        saved = self.preview('resume')
        self.service.resources.inventory.return_value = [RESOURCE | {'key_id': 36}]
        self.confirm(saved, 409)
        self.service.resources.inventory.return_value = [RESOURCE]
        saved = self.preview('resume')
        self.available.return_value = False
        self.confirm(saved, 409)
        self.available.return_value = True
        saved = self.preview('resume')
        self.bank.return_value = set()
        self.confirm(saved, 409)
        self.bank.return_value = {'reference'}
        self.api.account_model_ids.return_value = ['other']
        self.confirm(self.preview('resume'), 409)
        self.api.account_model_ids.return_value = ['reference']
        self.service.resources.validate_resume.side_effect = UpstreamError('private', 409)
        saved = self.preview('resume')
        self.confirm(saved, 409)
        self.confirm(saved, 409)
        self.service.resources.validate_resume.assert_awaited_once_with(2, 99)
        self.assertEqual(self.service.jobs(), original)
        self.api.set_schedulable.assert_not_called()

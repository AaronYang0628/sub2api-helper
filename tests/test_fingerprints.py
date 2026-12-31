"""Offline policy, scheduler and native API checks. Never use a live model or account."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from helper.app import create_app
from helper.config import Config
from helper.engine import Engine, parse_time
from helper.fingerprints import Fingerprints, Selection
from helper.fingerprint_cli import ProbeError
from helper.store import Store
from helper.upstream import UpstreamError

if __package__:
    from .test_app import FakeMailer, FakeUpstream
    from .test_native_integration import FakeNativeProxy, JWT
else:
    from test_app import FakeMailer, FakeUpstream
    from test_native_integration import FakeNativeProxy, JWT


NOW = datetime(2027, 1, 1, 9, 30, tzinfo=timezone.utc)
FORM = dict(model='reference', method='text', api='responses', interval_minutes=30, action='enable')
RESOURCE = dict(account_id=2, owner_id=99, group_id=77, key_id=35, ready=True,
                stage='ready', group_name='exclusive', key_name='dedicated')
SCHEDULE = dict(name='business hours', account_ids=[2], enabled=True, start='09:00', end='18:00', timezone='UTC')


def mocks(case, service):
    case.enterContext(patch('helper.fingerprint_cli.available', return_value=True))
    case.enterContext(patch('helper.fingerprint_cli.reference_ids', return_value={'reference', 'other'}))
    case.enterContext(patch('helper.fingerprints._now', return_value=NOW))
    case.run_cli = case.enterContext(patch('helper.fingerprint_cli.run_probe', return_value=('reference', 0.95)))
    service.upstream.account_model_ids = AsyncMock(return_value=['reference', 'other', 'not-in-bank'])
    service.resources.preview = AsyncMock(return_value=RESOURCE | {'original_groups': [3], 'revision': 'fresh'})
    service.resources.prepare = AsyncMock(return_value=RESOURCE)
    service.resources.inventory = Mock(return_value=[RESOURCE])
    service.resources.begin = AsyncMock(return_value=('only-test-key', 'readback'))
    service.resources.verify = AsyncMock()
    service.resources.before_stop = AsyncMock()
    service.started_at = NOW


class JobTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.site = SimpleNamespace(sub2api_url='https://example.test', native_ui=True)
        self.generation = 1
        self.api = FakeUpstream()
        self.target = self.api.accounts[1]
        self.api.list_active_admins = AsyncMock(return_value=[self.api.users[2]])
        self.api.request = AsyncMock(side_effect=lambda *_: dict(self.target))
        self.api.set_schedulable = AsyncMock(side_effect=lambda uid, state: self.target.update(schedulable=state))
        self.engine = Engine(self.store, self.api, FakeMailer())
        self.service = self.engine.fingerprints = Fingerprints(self.engine, lambda: self.site, lambda: self.generation)
        self.addAsyncCleanup(self.service.close)
        mocks(self, self.service)

    async def setup_job(self, **options):
        data = Selection(**(FORM | options))
        preview = await self.service.preview(2, 99, 'jwt', data)
        self.assertEqual(preview['requests'], 6 if data.method == 'double' else 3)
        async with self.engine._tick_lock:
            await self.service.confirm(2, 99, 'jwt', preview['token'])
        return preview['token']

    async def run_due(self):
        now = parse_time(self.service.describe(2)['next_at'])
        await self.engine.tick(now)
        self.assertIsNotNone(self.service.worker)
        await self.service.worker
        return self.service.describe(2)

    async def test_exact_boundary_then_first_low_confidence_quarantines_and_blocks_window(self):
        self.store.create('schedules', SCHEDULE)
        await self.setup_job(method='double')
        self.run_cli.assert_not_called()
        await self.engine.tick(NOW)
        self.run_cli.assert_not_called()
        self.assertEqual((await self.run_due())['last']['status'], 'passed')
        self.assertEqual(self.run_cli.await_count, 2)
        self.run_cli.return_value = ('reference', 0.9499999)
        state = await self.run_due()
        self.assertEqual(self.run_cli.await_count, 3, 'no second paid round after a failure')
        self.assertTrue(state['isolated'])
        self.assertFalse(state['stop_unconfirmed'])
        self.assertIsNone(state['next_at'])
        self.api.set_schedulable.assert_awaited_once_with(2, False)
        self.service.disable(2, 99)
        await self.service.close()
        restart = self.engine.fingerprints = Fingerprints(self.engine, lambda: self.site, lambda: self.generation)
        self.addAsyncCleanup(restart.close)
        await self.engine.tick(NOW)
        self.assertEqual(self.api.set_schedulable.await_count, 1)
        self.assertIn(2, restart.holds())
        self.target['schedulable'] = True  # changed on the official site
        await self.engine.tick(NOW)
        self.api.set_schedulable.assert_awaited_with(2, False)
        await restart.release(2, 99)
        self.api.set_schedulable.assert_awaited_with(2, True)
        self.assertFalse(restart.describe(2)['enabled'])
        self.assertNotIn(2, restart.holds())

    async def test_image_mismatch_quarantines_only_after_attribution_even_at_high_confidence(self):
        self.run_cli.return_value = ('other', 1)
        await self.setup_job(method='image')
        self.service.resources.verify.side_effect = UpstreamError('归属不符')
        state = await self.run_due()
        self.assertEqual(state['last']['status'], 'error')
        self.api.set_schedulable.assert_not_awaited()
        self.service.resources.verify.side_effect = None
        self.api.set_schedulable.side_effect = TimeoutError('private data')
        state = await self.run_due()
        self.assertTrue(state['isolated'] and state['stop_unconfirmed'])
        self.run_cli.assert_awaited_with(self.site.sub2api_url, 'only-test-key', 'reference', 'responses', image=True)
        self.assertEqual(state['last']['model'], 'reference')
        self.assertEqual(state['last']['message'], '模型指纹不符')
        self.assertNotIn('private data', repr(state))
        self.target['schedulable'] = False  # upstream actually applied the POST
        await self.engine.tick(NOW)
        self.assertFalse(self.service.describe(2)['stop_unconfirmed'])
        self.assertEqual(self.api.set_schedulable.await_count, 1)
        self.store.create('schedules', SCHEDULE | {'start': '10:00'})
        await self.service.release(2, 99)
        self.assertFalse(self.target['schedulable'], 'manual release respects a closed window')
        self.assertIsNotNone(self.service.describe(2)['next_at'])

    async def test_changed_target_at_final_locked_read_does_not_get_quarantined(self):
        await self.setup_job()
        self.run_cli.return_value = ('other', 1)
        async def changed(evidence):
            self.assertTrue(self.engine._tick_lock.locked())
            raise UpstreamError('changed')
        self.service.resources.before_stop.side_effect = changed
        state = await self.run_due()
        self.assertFalse(state['isolated'])
        self.assertEqual(state['last']['status'], 'error')
        self.api.set_schedulable.assert_not_awaited()

    async def test_manual_test_never_overwrites_timer_or_isolates(self):
        await self.setup_job()
        original = self.service.describe(2)
        self.run_cli.return_value = ('reference', 0.99974487)
        await self.setup_job(action='test', method='image', model='other')
        await self.service.worker
        state = self.service.describe(2)
        self.assertEqual(state['last']['status'], 'failed')
        self.assertTrue(state['last']['manual'])
        self.assertEqual(state['last']['message'], '模型指纹不符')
        self.assertEqual((state['model'], state['last']['model'], state['last']['prediction']), ('reference', 'other', 'reference'))
        self.run_cli.assert_awaited_once_with(self.site.sub2api_url, 'only-test-key', 'other', 'responses', image=True)
        self.assertEqual({k:v for k,v in state.items() if k != 'last'}, {k:v for k,v in original.items() if k != 'last'})
        self.api.set_schedulable.assert_not_awaited()
        self.assertNotIn('only-test-key', repr(self.store.audits()) + repr(state))

    async def test_legacy_alias_is_paused_until_reselected_same_name_jobs_continue(self):
        await self.setup_job()
        saved = self.service.jobs()['2']['settings']
        self.assertNotIn('expected', saved)
        self.service._save(2, settings=saved | {'expected': 'reference'})
        self.assertEqual((await self.run_due())['last']['status'], 'passed')
        self.service._save(2, settings=saved | {'expected': 'other'})
        state = self.service.describe(2)
        self.assertTrue(state['needs_reselection'])
        self.assertNotIn('expected', state)
        self.assertIsNone(state['next_at'])
        self.service.tick(NOW + timedelta(hours=2))
        self.assertIsNone(self.service.worker)
        self.api.set_schedulable.assert_not_awaited()
        await self.setup_job(model='other')
        self.assertFalse(self.service.describe(2)['needs_reselection'])
        self.run_cli.return_value = ('other', 1.0)
        self.assertEqual((await self.run_due())['last']['status'], 'passed')

    async def test_model_removed_after_enabling_does_not_bill_or_isolate(self):
        await self.setup_job()
        self.api.account_model_ids.return_value = ['other']
        state = await self.run_due()
        self.assertEqual(state['last']['status'], 'error')
        self.assertEqual(state['last']['model'], 'reference')
        self.assertIn('模型列表', state['last']['message'])
        self.service.resources.begin.assert_not_awaited()
        self.run_cli.assert_not_awaited()
        self.api.set_schedulable.assert_not_awaited()

    async def test_unknown_model_no_result_and_expired_key_do_not_stop(self):
        with self.assertRaises(HTTPException):
            await self.setup_job(model='not-in-bank')
        self.service.resources.prepare.assert_not_awaited()
        await self.setup_job()
        self.run_cli.side_effect = [TimeoutError(), ProbeError('raw response'), ('other', None),
                                    ('other', -1), ('reference', float('nan')), ('other', True)]
        for _ in range(6):
            state = await self.run_due()
            self.assertEqual(state['last']['status'], 'error')
            self.assertNotIn('raw response', str(state))
        self.service.resources.begin.side_effect = UpstreamError('密钥不可用')
        self.assertEqual((await self.run_due())['last']['status'], 'error')
        self.api.set_schedulable.assert_not_awaited()
        self.assertEqual(self.run_cli.await_count, 6)

    async def test_new_hold_notifies_after_readback_but_reconciliation_and_manual_do_not(self):
        await self.setup_job()
        self.run_cli.return_value = ('other', 1)
        await self.setup_job(action='test')
        await self.service.worker
        self.api.list_active_admins.assert_not_awaited()
        self.assertFalse(self.engine.mailer.sent)
        state = await self.run_due()
        self.assertTrue(state['isolated'])
        await self.service.alerts.worker
        self.assertEqual(self.service.describe(2)['alert']['status'], 'sent')
        (to, subject, body), = self.engine.mailer.sent
        self.assertEqual(to, 'admin@example.test')
        self.assertIn('#2', subject)
        self.assertIn('已停止新调度', body)
        self.assertIn('Other account', body)
        self.assertNotIn('only-test-key', body)
        self.target['schedulable'] = True
        await self.engine.tick(NOW)
        self.assertFalse(self.target['schedulable'])
        self.api.list_active_admins.assert_awaited_once()
        self.assertEqual(len(self.engine.mailer.sent), 1)
        await self.service.release(2, 99)
        await self.run_due()
        await self.service.alerts.worker
        self.assertEqual(len(self.engine.mailer.sent), 2)

    async def test_enqueue_failure_keeps_the_hold_and_exposes_a_safe_warning(self):
        await self.setup_job()
        self.run_cli.return_value = ('other', 1)
        with patch.object(self.service.alerts, 'enqueue', side_effect=RuntimeError('sensitive')):
            state = await self.run_due()
        self.assertTrue(state['isolated'])
        self.assertFalse(self.target['schedulable'])
        self.assertEqual(state['alert']['status'], 'failed')
        self.assertIn('未能入队', state['alert']['message'])
        self.assertNotIn('sensitive', repr(state) + repr(self.store.audits()))
        self.api.list_active_admins.assert_not_awaited()

    async def test_uncertain_stop_notifies_once_without_claiming_success(self):
        await self.setup_job()
        self.run_cli.return_value = ('reference', 0.91)
        self.api.set_schedulable.side_effect = TimeoutError()
        await self.run_due()
        await self.service.alerts.worker
        (_, _, body), = self.engine.mailer.sent
        self.assertIn('待核对', body)
        self.assertNotIn('已停止新调度', body)
        self.target['schedulable'] = False
        await self.engine.tick(NOW)
        self.assertFalse(self.service.describe(2)['stop_unconfirmed'])
        self.assertEqual(len(self.engine.mailer.sent), 1)

    async def test_probe_diagnostic_is_for_the_failed_round_and_never_isolates(self):
        await self.setup_job(method='double', api='cc')
        self.run_cli.side_effect = [('reference', 1), ProbeError('incomplete', valid_samples=2, failed_sample=3)]
        state = await self.run_due()
        last = state['last']
        self.assertEqual((last['status'], last['round'], last['method'], last['api']), ('error', 2, 'double', 'cc'))
        self.assertEqual(last['diagnostic'], {'code': 'incomplete', 'valid_samples': 2, 'failed_sample': 3})
        self.assertIn('2/3', last['message'])
        self.assertGreaterEqual(last['elapsed_ms'], 0)
        self.assertNotIn('prediction', last)
        self.assertFalse(state['isolated'])
        self.api.list_active_admins.assert_not_awaited()
        self.api.set_schedulable.assert_not_awaited()

    async def test_offline_and_cooling_targets_skip_before_models_preserving_previous_result(self):
        await self.setup_job()
        previous = (await self.run_due())['last']
        self.api.account_model_ids.reset_mock()
        self.service.resources.begin.reset_mock()
        self.run_cli.reset_mock()
        for change in ({'schedulable': False}, {'status': 'inactive'},
                       {'rate_limit_reset_at': '2027-01-02T10:00:00Z'},
                       {'temp_unschedulable_until': '2027-01-02T10:00:00Z'},
                       {'overload_until': '2027-01-02T10:00:00Z'},
                       {'auto_pause_on_expired': True, 'expires_at': int(NOW.timestamp())}):
            with self.subTest(change=change), patch.dict(self.target, change):
                before = parse_time(self.service.describe(2)['next_at'])
                state = await self.run_due()
                self.assertTrue(state['enabled'] and not state['isolated'])
                self.assertEqual(state['last'], previous)
                self.assertIn('跳过', state['last_skip']['message'])
                self.assertEqual(parse_time(state['next_at']), before + timedelta(minutes=30))
        self.run_cli.assert_not_awaited()
        self.api.set_schedulable.assert_not_awaited()
        self.api.list_active_admins.assert_not_awaited()
        self.api.account_model_ids.assert_not_awaited()
        self.service.resources.begin.assert_not_awaited()
        self.target['overload_until'] = NOW.isoformat()
        self.assertEqual((await self.run_due())['last']['status'], 'passed')
        self.run_cli.assert_awaited_once()

    async def test_unexpected_status_or_incomplete_data_is_not_a_normal_skip(self):
        await self.setup_job()
        for change in ({'id': 9}, {'schedulable': 0}, {'status': 'error'}, {'status': None},
                       {'temp_unschedulable_until': 'invalid'}):
            with patch.dict(self.target, change):
                state = await self.run_due()
                self.assertEqual(state['last']['status'], 'error')
                self.assertIsNone(state['last_skip'])
        self.run_cli.assert_not_awaited()
        self.api.list_active_admins.assert_not_awaited()

    async def test_manual_test_rechecks_before_provision_but_future_plan_can_be_saved(self):
        self.target['schedulable'] = False
        with self.assertRaisesRegex(UpstreamError, '未开启调度'):
            await self.setup_job(action='test')
        self.api.account_model_ids.assert_not_awaited()
        self.service.resources.preview.assert_not_awaited()
        self.target['schedulable'] = True
        selection = Selection(**(FORM | {'action': 'test'}))
        preview = await self.service.preview(2, 99, 'jwt', selection)
        self.target['schedulable'] = False
        with self.assertRaisesRegex(UpstreamError, '未开启调度'):
            await self.service.confirm(2, 99, 'jwt', preview['token'])
        self.service.resources.prepare.assert_not_awaited()
        await self.setup_job()
        self.assertTrue(self.service.describe(2)['enabled'])
        self.api.set_schedulable.assert_not_awaited()
        self.run_cli.assert_not_awaited()

    async def test_closed_between_rounds_does_not_turn_partial_run_into_pass(self):
        await self.setup_job(method='double')
        self.service.resources.verify.side_effect = lambda _: self.target.update(schedulable=False)
        state = await self.run_due()
        self.run_cli.assert_awaited_once()
        self.service.resources.begin.assert_awaited_once()
        self.assertIn('第 2 轮', state['last_skip']['message'])
        self.assertIsNone(state['last'])
        self.api.set_schedulable.assert_not_awaited()
        self.api.list_active_admins.assert_not_awaited()

    async def test_closing_during_usage_baseline_stops_before_cli(self):
        await self.setup_job()
        async def begin(*_):
            self.target.update(schedulable=False)
            return 'dedicated', 'baseline'
        self.service.resources.begin.side_effect = begin
        state = await self.run_due()
        self.assertIsNone(state['last'])
        self.assertIn('未开启调度', state['last_skip']['message'])
        self.run_cli.assert_not_awaited()

    async def test_many_closed_targets_do_not_starve_open_one_or_scan_per_account(self):
        await self.setup_job()
        jobs = self.service.jobs()
        for uid in range(10, 110):
            self.api.accounts.append(dict(self.target, id=uid, schedulable=False))
            jobs[str(uid)] = jobs['2'] | {'next_at': NOW.isoformat()}
        self.store.set_setting(self.service._key(), jobs)
        async def directory():
            self.assertFalse(self.engine._tick_lock.locked())
            return self.api.accounts
        self.api.list_accounts = AsyncMock(side_effect=directory)
        state = await self.run_due()
        self.assertEqual(state['last']['status'], 'passed')
        self.run_cli.assert_awaited_once()
        self.api.list_accounts.assert_awaited_once()
        self.assertTrue(all(args.args[1].endswith('/2') for args in self.api.request.await_args_list))
        jobs = self.service.jobs()
        self.assertTrue(all(jobs[str(i)]['next_at'] == state['next_at'] and jobs[str(i)]['last_skip']
                            for i in range(10, 110)))

    async def test_schedule_phase_closes_before_probe_and_shares_its_directory(self):
        await self.setup_job()
        self.store.create('schedules', SCHEDULE | {'start': '12:00'})
        self.api.list_accounts = AsyncMock(wraps=self.api.list_accounts)
        self.api.account_model_ids.reset_mock()
        await self.engine.tick(NOW + timedelta(minutes=30))
        self.api.list_accounts.assert_awaited_once()
        self.api.set_schedulable.assert_awaited_once_with(2, False)
        self.api.request.assert_not_awaited()
        self.assertIsNone(self.service.worker)
        self.assertIn('未开启调度', self.service.describe(2)['last_skip']['message'])
        self.api.account_model_ids.assert_not_awaited()
        self.run_cli.assert_not_awaited()

    async def test_no_backfill_no_duplicate_job_lock_free_during_probe_and_discard_stale_result(self):
        await self.setup_job()
        self.service.started_at = NOW + timedelta(hours=2)
        await self.engine.tick(self.service.started_at)
        self.assertIsNone(self.service.worker)
        started, finish = asyncio.Event(), asyncio.Event()
        async def slow(*args, **kwargs):
            started.set()
            await finish.wait()
            return 'other', 1
        self.run_cli.side_effect = slow
        await self.engine.tick(NOW + timedelta(hours=3))
        await asyncio.wait_for(started.wait(), 2)
        self.assertFalse(self.engine._tick_lock.locked())
        await self.engine.tick(NOW + timedelta(hours=4))
        self.assertEqual(self.run_cli.await_count, 1)
        self.generation += 1
        finish.set()
        await self.service.worker
        self.api.set_schedulable.assert_not_awaited()
        self.assertIsNone(self.service.describe(2)['last'])

    async def test_disable_cancels_inflight_worker_and_stops_future_probes(self):
        await self.setup_job()
        started = asyncio.Event()
        async def wait(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        self.run_cli.side_effect = wait
        await self.engine.tick(NOW + timedelta(hours=1))
        await asyncio.wait_for(started.wait(), 2)
        worker = self.service.worker
        self.service.disable(2, 99)
        with self.assertRaises(asyncio.CancelledError):
            await worker
        await self.engine.tick(NOW + timedelta(days=1))
        self.assertFalse(self.service.describe(2)['running'])
        self.assertEqual(self.run_cli.await_count, 1)
        self.api.set_schedulable.assert_not_awaited()


class FingerprintApiTests(unittest.TestCase):
    route = '/_helper/api/accounts/2/fingerprint'
    inventory = '/_helper/api/native/fingerprint-resources'
    auth = {'Authorization': 'Bearer ' + JWT, 'X-Admin-UI-Request': '1'}

    def setUp(self):
        config = Config('https://example.test', 'fake', 'a'*32, native_ui=True, db_path=':memory:', price_catalog_url='')
        self.console = {'Authorization': 'Bearer ' + config.admin_token}
        self.proxy = FakeNativeProxy()
        self.api = FakeUpstream()
        self.app = create_app(config, upstream=self.api, native_proxy=self.proxy, mailer=FakeMailer(), background=False)
        self.client = self.enterContext(TestClient(self.app))
        self.service = self.app.state.engine.fingerprints
        mocks(self, self.service)

    def test_picker_scope_unsupported_models_and_forged_selection(self):
        self.api.account_model_ids.return_value = ['reference', 'not-in-bank', '*', 'model-*', '<img>']
        models = self.client.get(self.route + '/models', headers=self.auth)
        self.assertEqual(models.json(), {'items': [{'id': 'reference', 'supported': True},
                                                   {'id': 'not-in-bank', 'supported': False}]})
        self.api.account_model_ids.assert_awaited_once_with(2)
        self.client.get(self.route, headers=self.auth)
        self.api.account_model_ids.assert_awaited_once()
        for extra in ({'expected': 'other'}, {'model': 'other'}, {'model': 'not-in-bank'}):
            response = self.client.post(self.route + '/preview', headers=self.auth, json=FORM | extra)
            self.assertEqual(response.status_code, 422)
        self.service.resources.preview.assert_not_awaited()
        self.service.resources.prepare.assert_not_awaited()
        self.run_cli.assert_not_awaited()

    def test_collapsed_schedule_reports_failure_even_when_models_unavailable(self):
        old = dict(status='failed', manual=True, prediction='other', probability=0.99974487)
        self.service._save(2, last=old)
        self.api.account_model_ids.side_effect = UpstreamError('列表不可用')
        schedule = self.client.get('/_helper/api/accounts/2/schedule', headers=self.auth)
        self.assertEqual(schedule.json()['fingerprint']['last'], {'status': 'failed', 'manual': True})
        self.api.account_model_ids.assert_not_awaited()
        self.assertEqual(self.client.get(self.route + '/models', headers=self.auth).status_code, 502)
        self.assertEqual(self.client.get(self.route, headers=self.auth).json()['last'], old)

    def test_verified_admin_and_single_use_confirmation(self):
        for path in (self.route, self.inventory, self.route + '/models'):
            self.assertEqual(self.client.get(path).status_code, 401)
            self.assertEqual(self.client.get(path, headers={'Authorization': 'Bearer ' + 'ordinary-jwt'}).status_code, 403)
            self.assertEqual(self.client.get(path, headers=self.console).status_code, 401)
        path = self.route + '/preview'
        self.assertEqual(self.client.post(path, headers={'Authorization':'Bearer '+JWT}, json=FORM).status_code, 403)
        for extra in ({'base_url': 'https://evil.invalid'}, {'model': 'a,b'}, {'interval_minutes': 0}, {'api': '--input'}):
            self.assertEqual(self.client.post(path, headers=self.auth, json=FORM | extra).status_code, 422)
        self.assertFalse(self.client.get(self.route, headers=self.auth).json()['enabled'])
        preview = self.client.post(path, headers=self.auth, json=FORM).json()
        self.service.resources.prepare.assert_not_called()
        self.assertNotIn('revision', preview)
        def confirm():
            return self.client.post(self.route + '/confirm', headers=self.auth, json={'token':preview['token']})
        result = confirm()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()['enabled'])
        self.assertEqual(confirm().status_code, 409)
        self.service.resources.prepare.assert_awaited_once_with(2, 99, JWT, 'fresh')
        self.run_cli.assert_not_called()
        self.assertNotIn(JWT, result.text)
        self.assertEqual(self.client.get(self.inventory, headers=self.auth).json()['items'][0]['key_id'], 35)
        self.proxy.profiles[JWT]['id'] = 88
        self.assertIsNone(self.client.get(self.inventory, headers=self.auth).json()['items'][0]['key_id'])

    def test_isolation_cannot_be_undone_via_normal_toggle_or_schedule_or_disabled_probe(self):
        self.service._save(2, isolated=True, enabled=True, settings=FORM)
        base = '/_helper/api/accounts/2'
        for body in ({'mode':'all_day'}, {'mode':'window'}, {'mode':'rule', 'schedule_id':2}):
            self.assertEqual(self.client.put(base+'/schedule', headers=self.auth, json=body).status_code, 409)
        self.assertFalse(self.service.store.list('schedules'))
        self.assertEqual(self.client.post('/_helper/api/admin/accounts/2/schedulable', headers=self.console,
                                          json={'schedulable':True}).status_code, 409)
        self.assertEqual(self.client.post(self.route+'/preview', headers=self.auth, json=FORM).status_code, 409)
        self.assertTrue(self.client.post(self.route+'/disable', headers=self.auth).json()['isolated'])
        self.assertFalse(self.api.writes)

    def test_preview_invalidated_by_disable_and_account_change(self):
        preview = self.client.post(self.route+'/preview', headers=self.auth, json=FORM).json()
        result = self.client.post(self.route.replace('/2/', '/1/')+'/confirm', headers=self.auth,
                                  json={'token':preview['token']})
        self.assertEqual(result.status_code, 409)
        self.service.resources.prepare.assert_not_called()
        self.proxy.profiles[JWT]['role'] = 'user'
        self.assertEqual(self.client.post(self.route+'/disable', headers=self.auth).status_code, 403)

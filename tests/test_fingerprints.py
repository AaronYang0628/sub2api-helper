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
from helper.fingerprint_resources import ResourceCheck, ResourceIssue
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

    async def run_at(self, when):
        with patch('helper.fingerprints._now', return_value=when):
            await self.engine.tick(when)
            if self.service.worker:
                await self.service.worker
        return self.service.describe(2)

    async def test_pessimistic_custom_boundary_and_legacy_job_without_policy(self):
        await self.setup_job(threshold=83, strategy='pessimistic')
        self.run_cli.return_value = ('reference', 0.83)
        state = await self.run_due()
        self.assertEqual((state['last']['status'], state['threshold'], state['streak']), ('passed', 83, 0))
        self.run_cli.return_value = ('reference', 0.8299999)
        state = await self.run_due()
        self.assertTrue(state['isolated'])
        self.assertEqual(state['last']['message'], '置信度低于 83%')
        await self.service.alerts.worker
        self.assertIn('悲观策略（阈值 83%）', self.engine.mailer.sent[0][2])
        await self.service.release(2, 99)
        self.service._save(2, settings={k: v for k, v in FORM.items() if k != 'action'})
        self.run_cli.return_value = ('reference', 0.94)
        state = await self.run_due()
        self.assertTrue(state['isolated'])
        self.assertEqual((state['strategy'], state['threshold']), ('pessimistic', 95))
        self.assertEqual((state['last']['strategy'], state['last']['threshold']), ('pessimistic', 95))

    async def test_optimistic_shared_streak_three_verified_runs_only_then_stop_and_mail(self):
        await self.setup_job(strategy='optimistic', threshold=87, interval_minutes=60)
        self.run_cli.side_effect = [('other', 0.9999), ('reference', 0.86), ('other', 0.60)]
        first = NOW + timedelta(hours=1)
        for n in (1, 2):
            due = first + timedelta(minutes=(n - 1) * 10)
            await self.run_at(due - timedelta(seconds=1))
            self.assertEqual(self.run_cli.await_count, n - 1)
            state = await self.run_at(due)
            self.assertEqual((state['last']['status'], state['last']['streak'], state['streak']), ('recheck', n, n))
            self.assertEqual(state['last']['message'], '模型指纹不符' if n == 1 else '置信度低于 87%')
            self.assertFalse(state['isolated'])
            self.assertEqual(parse_time(state['next_at']), due + timedelta(minutes=10))
            self.assertEqual(self.service.describe(2, summary=True)['streak'], n)
            self.assertEqual(self.service.resources.verify.await_count, n)
            self.service.resources.before_stop.assert_not_awaited()
            self.api.set_schedulable.assert_not_awaited()
            self.api.list_active_admins.assert_not_awaited()
        state = await self.run_at(first + timedelta(minutes=20))
        self.assertEqual((state['last']['status'], state['streak'], state['last']['threshold']), ('failed', 3, 87))
        self.assertTrue(state['isolated'])
        self.assertIsNone(state['next_at'])
        self.assertEqual(self.service.resources.verify.await_count, 3)
        self.service.resources.before_stop.assert_awaited_once()
        self.api.set_schedulable.assert_awaited_once_with(2, False)
        await self.service.alerts.worker
        (_, _, body), = self.engine.mailer.sent
        for part in ('乐观策略', '阈值 87%', '连续 3 次异常', '模型指纹不符'):
            self.assertIn(part, body)
        self.assertNotIn('95%', body)
        await self.service.release(2, 99)
        self.assertEqual(self.service.describe(2)['streak'], 0)
        self.assertEqual(self.service.describe(2)['last']['streak'], 3)

    async def test_recheck_delay_begins_at_completion_and_double_counts_once(self):
        await self.setup_job(strategy='optimistic', threshold=70, method='double')
        self.run_cli.side_effect = [('reference', 0.7), ('reference', 0.65), ('other', 1),
                                    ('reference', 0.70), ('reference', 0.75)]
        start = NOW + timedelta(minutes=30)
        completed = start + timedelta(seconds=40)
        with patch('helper.fingerprints._now', return_value=completed):
            state = await self.run_due()
        self.assertEqual((state['streak'], state['last']['round']), (1, 2))
        self.assertEqual(parse_time(state['next_at']), completed + timedelta(minutes=10))
        await self.run_at(start + timedelta(minutes=10))
        self.assertEqual(self.run_cli.await_count, 2)
        state = await self.run_at(completed + timedelta(minutes=10))
        self.assertEqual((state['streak'], state['last']['round']), (2, 1))
        self.assertEqual(self.run_cli.await_count, 3)
        state = await self.run_at(completed + timedelta(minutes=20))
        self.assertEqual((state['last']['status'], state['streak']), ('passed', 0))
        self.assertEqual(parse_time(state['next_at']), completed + timedelta(minutes=50))
        self.assertEqual(self.run_cli.await_count, 5)
        self.api.set_schedulable.assert_not_awaited()

    async def test_manual_trials_do_not_join_or_interrupt_the_scheduled_chain(self):
        await self.setup_job(strategy='optimistic', threshold=85)
        self.run_cli.return_value = ('reference', 0.80)
        first = await self.run_at(NOW + timedelta(minutes=30))
        for threshold, status in [(90, 'failed'), (80, 'passed')]:
            await self.setup_job(action='test', strategy='optimistic', threshold=threshold)
            await self.service.worker
            state = self.service.describe(2)
            self.assertEqual((state['last']['status'], state['last']['threshold']), (status, threshold))
            self.assertNotIn('streak', state['last'])
            self.assertEqual((state['threshold'], state['next_at'], state['streak']), (85, first['next_at'], 1))
        state = await self.run_at(parse_time(first['next_at']))
        self.assertEqual(state['streak'], 2)
        self.api.set_schedulable.assert_not_awaited()
        self.api.list_active_admins.assert_not_awaited()
        await self.setup_job(strategy='optimistic', threshold=88)
        self.assertEqual(self.service.describe(2)['streak'], 0)
        self.assertEqual(self.service.describe(2)['last']['threshold'], 85)
        self.assertEqual((await self.run_due())['streak'], 1)
        self.service.disable(2, 99)
        state = self.service.describe(2)
        self.assertEqual((state['streak'], state['next_at']), (0, None))

    async def test_no_result_attribution_loss_or_upstream_pause_breaks_streak(self):
        await self.setup_job(strategy='optimistic', threshold=90)
        self.run_cli.return_value = ('reference', 0.89)
        for condition in ('unscored', 'unattributed', 'blocked', 'batch', 'last_check'):
            with self.subTest(condition=condition):
                for count in (1, 2):
                    state = await self.run_at(parse_time(self.service.describe(2)['next_at']))
                    self.assertEqual(state['streak'], count)
                when = parse_time(state['next_at'])
                before = self.run_cli.await_count
                if condition == 'unscored':
                    self.run_cli.side_effect = ProbeError('unscorable')
                elif condition == 'unattributed':
                    self.service.resources.verify.side_effect = UpstreamError('取消归属')
                elif condition == 'blocked':
                    self.target['schedulable'] = False
                elif condition == 'last_check':
                    self.service.resources.before_stop.side_effect = UpstreamError('账号绑定变化')
                if condition == 'batch':
                    self.service.tick(when, {2: self.target | {'schedulable': False}})
                    result = self.service.describe(2)
                else:
                    result = await self.run_at(when)
                self.run_cli.side_effect = self.service.resources.verify.side_effect = None
                self.service.resources.before_stop.side_effect = None
                self.target['schedulable'] = True
                if condition in ('blocked', 'batch'):
                    self.assertEqual(result['last'], state['last'])
                    self.assertEqual(self.run_cli.await_count, before)
                else:
                    self.assertEqual(result['last']['status'], 'error')
                self.assertEqual(result['streak'], 0)
                self.assertEqual(parse_time(result['next_at']), when + timedelta(minutes=30))
                self.assertFalse(result['isolated'])
        self.api.set_schedulable.assert_not_awaited()
        self.api.list_active_admins.assert_not_awaited()

    async def test_batch_keeps_each_accounts_count_and_only_consumes_the_selected_one(self):
        await self.setup_job(strategy='optimistic', threshold=92)
        jobs = self.service.jobs()
        jobs['2']['streak'] = 1
        jobs['7'] = jobs['2'] | {'streak': 2}
        self.api.accounts.append(self.target | {'id': 7})
        self.store.set_setting(self.service._key(), jobs)
        self.run_cli.return_value = ('other', 0.99)
        due = NOW + timedelta(minutes=30)
        state = await self.run_at(due)
        self.assertEqual((state['streak'], state['last']['status']), (2, 'recheck'))
        self.assertEqual(parse_time(state['next_at']), due + timedelta(minutes=10))
        self.assertEqual(self.service.jobs()['7'], jobs['7'])
        self.run_cli.assert_awaited_once()
        self.api.set_schedulable.assert_not_awaited()

    async def test_inflight_recheck_displays_previous_streak_but_disable_cancels_it(self):
        await self.setup_job(strategy='optimistic', threshold=80)
        self.run_cli.return_value = ('other', 1)
        first = await self.run_at(NOW + timedelta(minutes=30))
        started = asyncio.Event()
        async def wait(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        self.run_cli.side_effect = wait
        await self.engine.tick(parse_time(first['next_at']))
        await asyncio.wait_for(started.wait(), 2)
        state = self.service.describe(2)
        self.assertTrue(state['running'] and state['rechecking'])
        self.assertEqual(state['streak'], 1)
        self.assertEqual(self.service.jobs()['2']['streak'], 0, 'restart cannot reuse consumed streak')
        self.assertFalse(self.service.describe(1)['rechecking'])
        worker = self.service.worker
        self.service.disable(2, 99)
        with self.assertRaises(asyncio.CancelledError):
            await worker
        state = self.service.describe(2)
        self.assertFalse(state['rechecking'])
        self.assertEqual((state['streak'], state['next_at']), (0, None))
        self.api.set_schedulable.assert_not_awaited()

    async def test_third_low_score_uses_configured_threshold_in_mail(self):
        await self.setup_job(strategy='optimistic', threshold=77)
        self.run_cli.return_value = ('reference', 0.76)
        for index in range(3):
            state = await self.run_at(NOW + timedelta(minutes=30 + index * 10))
            self.assertEqual((state['streak'], state['isolated']), (index + 1, index == 2))
        await self.service.alerts.worker
        (_, _, body), = self.engine.mailer.sent
        self.assertIn('置信度低于 77%', body)
        self.assertIn('连续 3 次异常', body)
        self.assertNotIn('95%', body)

    async def test_restart_keeps_future_recheck_but_missed_or_interrupted_checks_are_not_replayed(self):
        await self.setup_job(strategy='optimistic')
        self.run_cli.return_value = ('other', 1)
        first = await self.run_at(NOW + timedelta(minutes=30))
        due = parse_time(first['next_at'])
        restarted = Fingerprints(self.engine, lambda: self.site, lambda: self.generation)
        self.addAsyncCleanup(restarted.close)
        restarted.resources = self.service.resources
        self.service = self.engine.fingerprints = restarted
        restarted.started_at = due - timedelta(minutes=1)
        self.assertEqual(restarted.describe(2)['streak'], 1)
        state = await self.run_at(due)
        self.assertEqual(state['streak'], 2)
        restarted.started_at = parse_time(state['next_at']) + timedelta(seconds=1)
        state = await self.run_at(restarted.started_at)
        self.assertEqual((state['streak'], self.run_cli.await_count), (0, 2))
        self.assertIn('错过', state['last_skip']['message'])
        state = await self.run_at(parse_time(state['next_at']))
        self.assertEqual(state['streak'], 1)
        due = parse_time(state['next_at'])
        # A restart after reservation must not replay a partially dispatched check.
        jobs = restarted.jobs()
        restarted._reserve(jobs, restarted._due(jobs, due), due, None)
        self.assertEqual(restarted.describe(2)['streak'], 0)
        await self.run_at(due + timedelta(seconds=30))
        self.assertEqual(self.run_cli.await_count, 3)
        self.api.set_schedulable.assert_not_awaited()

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

    async def test_manual_double_paused_between_rounds_does_not_claim_no_requests(self):
        self.service.resources.verify.side_effect = lambda _: self.target.update(schedulable=False)
        await self.setup_job(action='test', method='double')
        await self.service.worker
        self.run_cli.assert_awaited_once()
        result = self.service.describe(2)['last']
        self.assertIn('第 1 轮已发出请求', result['message'])
        self.assertNotIn('本次未发起', result['message'])
        self.api.set_schedulable.assert_not_awaited()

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

    def test_policy_validation_legacy_defaults_and_reject_stale_client_reset(self):
        def preview(**policy):
            return self.client.post(self.route + '/preview', headers=self.auth, json=FORM | policy)

        for bad in (0, -1, 101, 75.5, '75', True, None):
            self.assertEqual(preview(threshold=bad).status_code, 422)
        for bad in ('', 'other', None, 1):
            self.assertEqual(preview(strategy=bad).status_code, 422)
        self.service.resources.preview.assert_not_awaited()
        state = self.client.get(self.route, headers=self.auth).json()
        self.assertEqual((state['strategy'], state['threshold'], state['streak']), ('pessimistic', 95, 0))
        for value in (1, 100):
            token = preview(strategy='optimistic', threshold=value).json()['token']
            response = self.client.post(self.route + '/confirm', headers=self.auth, json={'token': token})
            self.assertEqual(response.status_code, 200)
            active = response.json()
            self.assertEqual((active['strategy'], active['threshold']), ('optimistic', value))
            self.assertEqual(preview().status_code, 409)
        self.run_cli.assert_not_awaited()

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
        self.service.resources.prepare.assert_awaited_once_with(2, 99, JWT, 'fresh', target=None)
        self.run_cli.assert_not_called()
        self.assertNotIn(JWT, result.text)
        self.assertEqual(self.client.get(self.inventory, headers=self.auth).json()['items'][0]['key_id'], 35)
        self.proxy.profiles[JWT]['id'] = 88
        self.assertIsNone(self.client.get(self.inventory, headers=self.auth).json()['items'][0]['key_id'])

    def test_manual_dispatch_block_is_definite_even_if_the_switch_is_on(self):
        target = dict(id=2, status='active', schedulable=True, temp_unschedulable_until='2027-01-01T10:00:00Z',
                      temp_unschedulable_reason='{"source":"account_scheduling_threshold","threshold_percent":95,"error_message":"private"}')
        self.api.request = AsyncMock(return_value=target)
        old = {'status': 'error', 'manual': True, 'message': '上次接口限流，28 秒后重试'}
        self.service._save(2, last=old)
        def preview():
            return self.client.post(self.route + '/preview', headers=self.auth, json=FORM | {'action': 'test'})
        response = preview()
        self.assertEqual(response.status_code, 409)
        detail = response.json()['detail']
        self.assertEqual(detail['code'], 'dispatch_paused')
        self.assertIn('95%', detail['message'])
        self.assertNotIn('private', response.text)
        self.assertNotIn('28 秒', response.text)
        self.api.account_model_ids.assert_not_awaited()
        self.service.resources.preview.assert_not_awaited()
        target['temp_unschedulable_until'] = None
        token = preview().json()['token']
        target['schedulable'] = False
        response = self.client.post(self.route + '/confirm', headers=self.auth, json={'token': token})
        self.assertEqual(response.json()['detail']['code'], 'dispatch_paused')
        self.service.resources.prepare.assert_not_awaited()
        self.assertEqual(self.service.describe(2)['last'], old)
        self.run_cli.assert_not_called()
        self.assertFalse(self.api.writes)

    def test_resource_check_previews_are_distinct_one_use_and_never_test_or_enable(self):
        r = self.service.resources
        r.check = AsyncMock(return_value=ResourceCheck('原专用 Key 已停用', 'activate', 'current'))
        r.repair = AsyncMock()
        base = self.route + '/resources/'
        for headers in ({}, {'Authorization': 'Bearer '+JWT}, self.console, {'Authorization': 'Bearer ordinary-jwt'}):
            self.assertIn(self.client.post(base+'check', headers=headers).status_code, (401, 403))
        r.check.assert_not_called()
        check = self.client.post(base+'check', headers=self.auth).json()
        self.assertEqual(check, {'action': 'activate', 'message': '原专用 Key 已停用', 'ok': False})
        self.assertFalse(self.service.previews)
        def preview(**fields):
            return self.client.post(base+'preview', headers=self.auth, json={'action': 'activate'} | fields)
        def confirm(token):
            return self.client.post(base+'confirm', headers=self.auth, json={'token': token})
        self.assertEqual(preview(group_id=8).status_code, 422)
        self.assertEqual(preview(action='replace').status_code, 409)
        trial = self.client.post(self.route+'/preview', headers=self.auth, json=FORM).json()
        self.assertEqual(confirm(trial['token']).status_code, 409)
        repair = preview().json()
        self.assertEqual(self.client.post(self.route+'/confirm', headers=self.auth, json={'token':repair['token']}).status_code, 409)
        repair = preview().json()
        self.service.disable(2, 99)
        self.assertEqual(confirm(repair['token']).status_code, 409)
        repair = preview().json()
        self.service.running_id = 2
        self.assertEqual(confirm(repair['token']).status_code, 409)
        self.service.running_id = None
        repair = preview().json()
        self.service._save(2, isolated=True)
        self.assertEqual(confirm(repair['token']).status_code, 409)
        self.service._save(2, isolated=False)
        before = self.service.jobs()
        token = preview().json()['token']
        r.repair.assert_not_awaited()
        self.assertEqual(confirm(token).status_code, 200)
        self.assertEqual(confirm(token).status_code, 409)
        r.repair.assert_awaited_once_with(2, 99, JWT, 'activate', 'current')
        r.prepare.assert_not_awaited()
        self.run_cli.assert_not_awaited()
        self.assertEqual(self.service.jobs(), before)
        self.assertFalse(self.api.writes)

    def test_pending_replacement_reserves_both_ids_but_exposes_no_candidate(self):
        self.service.resources.inventory.return_value = [RESOURCE | {'repair_key_id': 36, 'ready': False, 'stage': 'repair_pending'}]
        self.assertEqual(self.service.reserved(), ({77}, {35, 36}))
        self.assertEqual(self.service.groups_by_owner(), {99: {77}})
        self.assertNotIn('repair_key_id', self.service.describe(2)['resource'])
        self.assertEqual(self.client.get(self.inventory, headers=self.auth).json()['items'], [])

    def test_settings_throttle_precedes_fingerprint_submission_only(self):
        self.api.request = AsyncMock(return_value=self.api.accounts[1])
        self.service._save(2, streak=1, last={'status': 'passed'})
        before = self.service.jobs()
        form = FORM | {'action': 'test'}
        preview = self.client.post(self.route + '/preview', headers=self.auth, json=form).json()
        self.proxy.profile_calls.clear()
        self.service.resources.preview.reset_mock()
        limited = UpstreamError('private', 429, retry_after=13)
        with patch.object(self.api, 'settings', side_effect=limited):
            for suffix, payload in [('/preview', form), ('/confirm', {'token': preview['token']})]:
                response = self.client.post(self.route + suffix, headers=self.auth, json=payload)
                self.assertEqual((response.status_code, response.headers.get('retry-after')), (429, '13'))
                detail = response.json()['detail']
                self.assertEqual((detail['code'], detail['stage']), ('probe_rate_limited', 'settings'))
                self.assertIn('本次未发起模型请求', detail['message'])
                self.assertNotIn('private', response.text)
            # A status read cannot infer whether the running test has already been billed.
            self.service.running_id = 2
            status = self.client.get(self.route, headers=self.auth)
            self.assertNotIn('未发起', status.text)
            self.assertNotIn('probe_rate_limited', status.text)
        self.assertFalse(self.proxy.profile_calls)
        self.service.resources.preview.assert_not_awaited()
        self.service.resources.prepare.assert_not_awaited()
        self.run_cli.assert_not_awaited()
        self.assertFalse(self.api.writes)
        self.assertEqual(self.service.jobs(), before)

    def test_profile_throttle_is_specific_to_submission_and_does_not_bypass_auth(self):
        self.proxy.profiles[JWT] = UpstreamError('private', 429, retry_after=17)
        r = self.client.post(self.route + '/preview', headers=self.auth, json=FORM)
        self.assertEqual((r.status_code, r.headers.get('retry-after')), (429, '17'))
        self.assertEqual(r.json()['detail']['stage'], 'identity')
        self.assertNotIn('private', r.text)
        read = self.client.get(self.route, headers=self.auth)
        self.assertEqual((read.status_code, read.json()['detail']), (502, 'sub2api 登录身份验证失败'))
        self.api.account_model_ids.assert_not_awaited()
        self.run_cli.assert_not_awaited()

    def test_pre_authentication_limit_still_protects_fingerprint_routes(self):
        for _ in range(300):
            self.assertEqual(self.client.get(self.route).status_code, 401)
        refused = self.client.post(self.route + '/preview', headers=self.auth, json=FORM)
        self.assertEqual(refused.status_code, 429)
        self.assertNotIn('probe_rate_limited', refused.text)
        self.assertFalse(self.proxy.profile_calls)
        self.run_cli.assert_not_awaited()

    def test_preflight_throttle_is_not_an_unknown_confirmation(self):
        self.api.request = AsyncMock(return_value=self.api.accounts[1])
        limited = UpstreamError('private', 429, retry_after=13)
        form = FORM | {'action': 'test'}
        with patch.object(self.api, 'account_model_ids', side_effect=limited):
            rejected = self.client.post(self.route + '/preview', headers=self.auth, json=form)
        token = self.client.post(self.route + '/preview', headers=self.auth, json=form).json()['token']
        with patch.object(self.service.resources, 'prepare', side_effect=limited):
            confirmed = self.client.post(self.route + '/confirm', headers=self.auth, json={'token': token})
        for response, stage in [(rejected, 'preview'), (confirmed, 'confirm')]:
            self.assertEqual((response.status_code, response.headers.get('retry-after')), (429, '13'))
            self.assertEqual(response.json()['detail']['stage'], stage)
            self.assertNotIn('private', response.text)
        self.assertEqual(self.client.post(self.route + '/confirm', headers=self.auth, json={'token': token}).status_code, 409)
        self.run_cli.assert_not_awaited()

    def test_admin_fingerprint_actions_do_not_share_ip_quotas(self):
        # Deliberately exceed each former per-minute limit through the same proxy.
        self.service.resources.check = AsyncMock(return_value=ResourceCheck('停用', 'activate', 'current'))
        self.service.resources.repair = AsyncMock()
        def post(path, payload=None):
            response = self.client.post(self.route + path, headers=self.auth, json=payload)
            self.assertEqual(response.status_code, 200, path)
            return response.json()
        for _ in range(21):
            post('/resources/check')
            post('/resources/confirm', {'token': post('/resources/preview', {'action': 'activate'})['token']})
            post('/confirm', {'token': post('/preview', FORM)['token']})
            post('/disable')
        self.assertEqual(len(self.proxy.profile_calls), 126)
        self.assertEqual(self.service.resources.repair.await_count, 21)
        self.run_cli.assert_not_awaited()

    def test_conflicts_are_distinct_from_unknown_writes_and_throttling(self):
        self.service.resources.preview.side_effect = ResourceIssue('原组有多把 Key')
        result = self.client.post(self.route+'/preview', headers=self.auth, json=FORM)
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json()['detail']['code'], 'resource_issue')
        self.service.resources.check = AsyncMock(side_effect=UpstreamError('上游限流', 429, retry_after=28))
        response = self.client.post(self.route+'/resources/check', headers=self.auth)
        self.assertEqual((response.status_code, response.headers.get('retry-after')), (429, '28'))
        self.run_cli.assert_not_awaited()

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

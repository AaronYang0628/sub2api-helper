"""Offline isolation outbox tests: no gateway, SMTP server or persistent secrets."""

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from helper.fingerprint_alerts import FingerprintAlerts
from helper.mailer import MailDeliveryError, MailNotSent
from helper.store import Store
from helper.upstream import Upstream


SITE = 'https://example.test'
JOBS = 'test_jobs'
RESULT = {'at': '2026-12-01T12:30:00+00:00', 'status': 'failed', 'manual': False, 'model': 'requested',
          'prediction': 'other', 'probability': 0.99, 'message': '模型指纹不符'}


def admin(uid, **changes):
    return {'id': uid, 'role': 'admin', 'status': 'active', 'email': f'a{uid}@example.test'} | changes


class AlertTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.site, self.generation = SITE, 1
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.api = SimpleNamespace(list_active_admins=AsyncMock(return_value=[admin(1)]),
                                   get_user=AsyncMock(side_effect=admin))
        self.send = AsyncMock()
        self.engine = SimpleNamespace(store=self.store, upstream=self.api, mailer=SimpleNamespace(send=self.send),
                                      _tick_lock=asyncio.Lock())
        self.restart()

    def restart(self):
        self.alerts = FingerprintAlerts(self.engine, lambda: self.site, lambda: self.generation)
        self.addAsyncCleanup(self.alerts.close)

    def enqueue(self, account=7, *, unconfirmed=False, name='华东节点', result=RESULT):
        jobs = self.store.get_setting(JOBS, {})
        job = jobs.setdefault(str(account), {})
        job.update(last=result, isolated=True, stop_unconfirmed=unconfirmed)
        self.alerts.enqueue(account, name, result, JOBS, jobs)
        return job['alert_id']

    async def drain(self):
        self.alerts.kick()
        worker = self.alerts.worker
        self.alerts.kick()
        self.assertIs(self.alerts.worker, worker)
        if worker:
            await asyncio.wait_for(worker, 2)

    async def test_atomic_isolation_and_distinct_reisolation_after_release(self):
        old = {'8': {'enabled': True}, '9': {'isolated': True}}
        self.store.set_setting(JOBS, old)
        with patch.object(self.store, 'set_settings', wraps=self.store.set_settings) as write:
            first = self.enqueue()
            write.assert_called_once()
            self.assertEqual(len(write.call_args.args[0]), 2)
        jobs = self.store.get_setting(JOBS)
        self.assertEqual(jobs.pop('7')['alert_id'], first)
        self.assertEqual(jobs, old)
        self.assertEqual(self.alerts.summaries()[first]['status'], 'queued')
        await self.drain()
        self.assertEqual(self.enqueue(), first)
        await self.drain()
        self.send.assert_awaited_once()
        jobs = self.store.get_setting(JOBS)
        jobs['7']['isolated'] = False
        self.store.set_setting(JOBS, jobs)
        second = self.enqueue()
        self.assertNotEqual(second, first)
        await self.drain()
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual(set(self.alerts.summaries()), {first, second})

    async def test_waits_for_stop_then_releases_lock_even_for_concurrent_enqueue(self):
        sending, finish = asyncio.Event(), asyncio.Event()
        held = []

        async def pause(*args):
            held.append(self.engine._tick_lock.locked())
            sending.set()
            await finish.wait()

        self.send.side_effect = pause
        async with self.engine._tick_lock:
            first = self.enqueue(unconfirmed=True)
            self.alerts.kick()
            await asyncio.sleep(0)
            self.api.list_active_admins.assert_not_awaited()
            jobs = self.store.get_setting(JOBS)
            jobs['7']['stop_unconfirmed'] = False
            self.store.set_setting(JOBS, jobs)
        await asyncio.wait_for(sending.wait(), 2)
        self.assertEqual(self.alerts.summaries()[first]['status'], 'sending')
        async with self.engine._tick_lock:
            second = self.enqueue(8, unconfirmed=True)
            self.alerts.kick()
            finish.set()
            await asyncio.sleep(0)
            self.send.assert_awaited_once()
        await self.drain()
        self.assertEqual(held, [False, False])
        self.assertIn('已停止新调度', self.send.await_args_list[0].args[2])
        self.assertIn('已隔离，原站停调度待核对', self.send.await_args_list[1].args[2])
        self.assertNotIn('已停止新调度', self.send.await_args_list[1].args[2])
        self.assertEqual(self.alerts.summaries()[second]['status'], 'sent')
        jobs = self.store.get_setting(JOBS)
        jobs['8']['stop_unconfirmed'] = False
        self.store.set_setting(JOBS, jobs)
        await self.drain()
        self.assertEqual(self.send.await_count, 2)

    async def test_current_admin_and_single_valid_unchanged_address_required(self):
        self.api.list_active_admins.return_value = [
            admin(1), admin(2, email='A1@EXAMPLE.TEST'), admin(3), admin(4), admin(5), admin(6),
            admin(7, email='a@x.test, b@x.test'), admin(8, email='a@-bad.test'), admin(9, role='user'),
            admin(10, status='disabled'), admin(11), admin(12), admin(13), admin(14, email=None)]
        self.api.get_user.side_effect = [admin(1), admin(3, role='user'), admin(4, status='disabled'),
                                         admin(5, email='changed@example.test'), admin(99),
                                         OSError('private error'), admin(12), admin(13)]
        self.send.side_effect = [None, MailNotSent(), None]
        alert = self.enqueue()
        await self.drain()
        self.assertEqual([call.args[0] for call in self.send.await_args_list], ['a1@example.test', 'a12@example.test', 'a13@example.test'])
        state = self.alerts.summaries()[alert]
        self.assertEqual((state['status'], state['sent'], state['total']), ('partial', 2, 11))
        self.assertIn('SMTP', state['message'])
        self.assertNotIn('@', repr(state) + repr(self.store.audits()))
        self.assertNotIn('private', repr(state) + repr(self.store.audits()))
        await self.drain()
        self.assertEqual(self.send.await_count, 3)

    async def test_uncertain_and_definite_failure_do_not_block_remaining_admins_or_retry(self):
        self.api.list_active_admins.return_value = [admin(i) for i in range(1, 5)]
        self.send.side_effect = [MailDeliveryError(), MailNotSent(), TimeoutError('private'), None]
        alert = self.enqueue()
        await self.drain()
        await self.alerts.close()
        self.restart()
        await self.drain()
        summary = self.alerts.summaries()[alert]
        self.assertEqual((summary['status'], summary['sent'], summary['total']), ('needs_review', 1, 4))
        self.assertNotIn('private', repr(self.store.audits()))
        self.assertEqual(self.send.await_count, 4)
        self.assertTrue(self.store.get_setting(JOBS)['7']['isolated'])

    async def test_restart_only_continues_unattempted_slots_after_interrupted_smtp(self):
        self.api.list_active_admins.return_value = [admin(1), admin(2), admin(3)]
        blocked = asyncio.Event()

        async def interrupt(to, subject, body):
            if to == admin(2)['email']:
                blocked.set()
                await asyncio.Future()

        self.send.side_effect = interrupt
        alert = self.enqueue()
        self.alerts.kick()
        await asyncio.wait_for(blocked.wait(), 2)
        await self.alerts.close()
        self.restart()
        self.api.list_active_admins.return_value = [admin(4)]
        await self.drain()
        self.api.list_active_admins.assert_awaited_once()
        self.assertEqual([call.args[0] for call in self.send.await_args_list], [admin(i)['email'] for i in range(1, 4)])
        summary = self.alerts.summaries()[alert]
        self.assertEqual((summary['status'], summary['sent'], summary['total']), ('needs_review', 2, 3))
        self.assertEqual(self.store.mail_history_page(scope=SITE)['total'], 2)

    async def test_binding_change_even_at_same_url_blocks_late_result(self):
        async def rebind(uid):
            self.generation += 1
            return admin(uid)

        self.api.get_user.side_effect = rebind
        alert = self.enqueue()
        await self.drain()
        self.send.assert_not_awaited()
        self.alerts.invalidate()
        await self.drain()
        self.assertEqual(self.alerts.summaries()[alert]['status'], 'failed')
        self.assertTrue(self.store.get_setting(JOBS)['7']['isolated'])
        self.site = 'https://other.test'
        self.assertEqual(self.alerts.summaries(), {})
        await self.drain()
        self.send.assert_not_awaited()

    async def test_switch_site_during_send_marks_uncertain_and_cancels_rest(self):
        started = asyncio.Event()

        async def pause(*args):
            started.set()
            await asyncio.Future()

        self.api.list_active_admins.return_value = [admin(1), admin(2)]
        self.send.side_effect = pause
        alert = self.enqueue()
        self.alerts.kick()
        await asyncio.wait_for(started.wait(), 2)
        self.site = 'https://other.test'
        self.generation += 1
        self.alerts.invalidate()
        await asyncio.gather(self.alerts.worker, return_exceptions=True)
        self.assertEqual(self.alerts.summaries(), {})
        self.site = SITE
        self.restart()
        await self.drain()
        self.send.assert_awaited_once()
        self.assertEqual(self.alerts.summaries()[alert]['status'], 'needs_review')
        self.assertEqual(self.store.mail_history_page(scope=SITE)['total'], 0)

    async def test_new_event_during_rebind_drains_after_cancelled_worker(self):
        started, delivered = asyncio.Event(), asyncio.Event()

        async def send(*args):
            if not started.is_set():
                started.set()
                await asyncio.Future()
            delivered.set()

        self.send.side_effect = send
        old = self.enqueue()
        self.alerts.kick()
        await asyncio.wait_for(started.wait(), 2)
        self.generation += 1
        self.alerts.invalidate()
        new = self.enqueue(8)
        self.alerts.kick()
        await asyncio.wait_for(delivered.wait(), 2)
        self.assertEqual(self.alerts.summaries()[old]['status'], 'needs_review')
        self.assertEqual(self.alerts.summaries()[new]['status'], 'sent')
        self.assertEqual(self.send.await_count, 2)

    async def test_no_backfill_manual_error_or_unisolated_alert(self):
        self.store.set_setting(JOBS, {'9': {'isolated': True}})
        for account, result, isolated in ((7, RESULT | {'manual': True}, True),
                                          (8, RESULT | {'status': 'error'}, True),
                                          (9, RESULT, True), (10, RESULT, False)):
            self.alerts.enqueue(account, '测试', result, JOBS, {str(account): {'isolated': isolated}})
        await self.drain()
        self.assertEqual(self.alerts.summaries(), {})
        self.api.list_active_admins.assert_not_awaited()
        self.send.assert_not_awaited()

    async def test_missing_permission_no_admin_or_invalid_mail_show_sanitized_failure(self):
        self.api.list_active_admins.side_effect = [PermissionError('private'), [], [admin(1, email='bad\naddress')]]
        for account in (1, 2, 3):
            alert = self.enqueue(account)
            await self.drain()
            self.assertEqual(self.alerts.summaries()[alert]['status'], 'failed')
        self.send.assert_not_awaited()
        self.assertNotIn('private', repr(self.alerts.summaries()) + repr(self.store.audits()))
        self.assertEqual(self.api.list_active_admins.await_count, 3)

    async def test_scoped_encrypted_archive_not_user_contact_or_reminder(self):
        self.store.record_mail(scope=SITE, kind='manual_console', user_id=1, tone='green')
        before = self.store.row_states(scope=SITE)
        self.api.list_active_admins.return_value = [admin(1), admin(2)]
        result = RESULT | {'prediction': 'requested', 'probability': 0.9499999, 'message': 'private payload'}
        alert = self.enqueue(result=result, name='华东节点\r\nBearer secret-value')
        await self.drain()
        self.assertEqual(self.store.row_states(scope=SITE), before)
        self.assertEqual(self.store.mail_history_page(scope=SITE, kind='manual')['total'], 1)
        self.assertEqual(self.store.mail_history_page(scope=SITE, kind='idle_reminder')['total'], 0)
        page = self.store.mail_history_page(scope=SITE, kind='fingerprint_alert')
        self.assertEqual(page['total'], 2)
        self.assertNotIn('华东节点', repr(page) + repr(self.store.audits()))
        for row in page['items']:
            self.assertTrue(row['has_content'])
            archived = self.store.mail_content(SITE, row['id'])
            to, subject, body = self.send.await_args_list[row['user_id'] - 1].args
            self.assertEqual(archived, {'subject': subject, 'body': body})
            self.assertEqual(row['recipient'], to)
            for text in ('华东节点', '#7', RESULT['at'], 'requested', '94.99999%', '置信度低于 95%', '解除隔离'):
                self.assertIn(text, body)
            self.assertNotIn('secret-value', body)
            self.assertNotIn('private payload', body)
            self.assertIsNone(self.store.mail_content('elsewhere', row['id']))
            self.store.delete_mail_history(SITE, row['id'])
        self.assertEqual(self.alerts.summaries()[alert]['status'], 'sent')
        await self.drain()
        self.assertEqual(self.send.await_count, 2)

    async def test_archive_failure_never_resends(self):
        with patch.object(self.store, 'record_mail', side_effect=[RuntimeError('private'), {'has_content': False}]):
            for account in (1, 2):
                alert = self.enqueue(account)
                await self.drain()
                summary = self.alerts.summaries()[alert]
                self.assertEqual(summary['status'], 'sent')
                self.assertIn('归档', summary['message'])
        await self.drain()
        self.assertEqual(self.send.await_count, 2)
        self.assertNotIn('private', repr(self.store.audits()))

    async def test_pruning_preserves_current_isolations_and_queued_events(self):
        with patch('helper.fingerprint_alerts.HISTORY_LIMIT', 1):
            first = self.enqueue(1)
            await self.drain()
            for _ in range(4):
                jobs = self.store.get_setting(JOBS)
                jobs['2'] = {'isolated': False}
                self.store.set_setting(JOBS, jobs)
                self.enqueue(2)
                await self.drain()
            third = self.enqueue(3)
            fourth = self.enqueue(4)
            await self.drain()
            states = self.alerts.summaries()
            self.assertEqual(len(states), 5)
            for current in (first, third, fourth):
                self.assertEqual(states[current]['status'], 'sent')

    async def test_directory_uses_filtered_admin_pagination_and_projects_only_needed_fields(self):
        adapter = Upstream({}, client=object())
        adapter.request = AsyncMock(side_effect=[{'items': [admin(i) | {'private': 'hidden'}], 'total': 2} for i in (1, 2)])
        self.assertEqual(await adapter.list_active_admins(), [admin(1), admin(2)])
        for page, call in enumerate(adapter.request.await_args_list, 1):
            self.assertEqual(call.args, ('GET', '/api/v1/admin/users'))
            self.assertEqual(call.kwargs['params'], {'page': page, 'page_size': 100, 'role': 'admin',
                                                     'status': 'active', 'include_subscriptions': 'false'})

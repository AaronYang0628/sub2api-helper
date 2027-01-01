"""Dispatch hints depend only on live upstream scheduling facts, not a probe result."""

from datetime import datetime, timezone
import json
import unittest

from helper.fingerprint_dispatch import ProbePaused, check_dispatch, dispatch_block
from helper.upstream import UpstreamError


NOW = datetime(2027, 1, 1, 9, 30, tzinfo=timezone.utc)
ACCOUNT = {'id': 48, 'status': 'active', 'schedulable': True}
UNTIL = '2027-01-01T18:00:00+08:00'
UTC_UNTIL = '2027-01-01T10:00:00+00:00'
THRESHOLD = dict(source='account_scheduling_threshold', window='5h', threshold_percent=95,
                 used_percent=97.7, platform='private', scope='private', error_message='private')


class FingerprintDispatchTests(unittest.TestCase):
    def test_only_official_fields_and_account_deadline_are_used(self):
        for window, label in [('5h', '5 小时'), ('7d', '7 天'), ('weekly', '每周'),
                              ('monthly', '每月'), ('quota', '额度')]:
            with self.subTest(window=window):
                raw = json.dumps(THRESHOLD | {'window': window, 'until_unix': 42})
                account = dict(ACCOUNT, temp_unschedulable_until=UNTIL, temp_unschedulable_reason=raw)
                reason = f'账号用量已达到原站 95% 自动停调阈值（{label}窗口）'
                self.assertEqual(dispatch_block(account, 48, NOW), {'reason': reason, 'until': UTC_UNTIL})
                with self.assertRaises(ProbePaused) as caught:
                    check_dispatch(account, 48, NOW)
                self.assertEqual(caught.exception.status, 409)
                self.assertEqual(caught.exception.until, UTC_UNTIL)
                self.assertEqual(caught.exception.reason, reason)
                self.assertEqual(caught.exception.detail, f'{reason}，本次未发起指纹检测。')

    def test_missing_and_invalid_threshold_or_window_are_not_guessed_or_echoed(self):
        for percent in (None, '95', True, 0, -1, 101, 95.0, 'private', {'private': 'value'}):
            with self.subTest(percent=percent):
                raw = json.dumps(dict(THRESHOLD, threshold_percent=percent, window=['private']))
                account = dict(ACCOUNT, temp_unschedulable_until=UNTIL, temp_unschedulable_reason=raw)
                self.assertEqual(dispatch_block(account, 48, NOW),
                                 {'reason': '账号用量已达到原站自动停调阈值', 'until': UTC_UNTIL})
        for percent in (1, 87, 100):
            raw = json.dumps(dict(THRESHOLD, threshold_percent=percent, window='private'))
            account = dict(ACCOUNT, temp_unschedulable_until=UNTIL, temp_unschedulable_reason=raw)
            reason = dispatch_block(account, 48, NOW)['reason']
            self.assertEqual(reason, f'账号用量已达到原站 {percent}% 自动停调阈值')

    def test_unknown_or_malformed_reason_never_escapes_or_overrides_a_live_block(self):
        for raw in (None, THRESHOLD, 'account_scheduling_threshold: private 95%', '{private', '[]', 'null',
                    '[' * 1500 + ']' * 1500, json.dumps(dict(THRESHOLD, source='other'))):
            with self.subTest(kind=type(raw)):
                account = dict(ACCOUNT, temp_unschedulable_until=UNTIL, temp_unschedulable_reason=raw)
                self.assertEqual(dispatch_block(account, 48, NOW),
                                 {'reason': '原站已临时停调该账号', 'until': UTC_UNTIL})

    def test_old_threshold_and_rate_limit_do_not_block_a_new_round(self):
        for until in (None, NOW.isoformat(), '2026-12-31T20:00:00Z'):
            account = dict(ACCOUNT, temp_unschedulable_until=until, rate_limit_reset_at=until,
                           temp_unschedulable_reason=json.dumps(THRESHOLD), rate_limited_at=NOW.isoformat(),
                           error_message='429 private', credentials={'account_scheduling_threshold': 95})
            self.assertIsNone(check_dispatch(account, 48, NOW))
            self.assertIsNone(dispatch_block(account, 48, NOW))
            account['overload_until'] = UNTIL
            self.assertEqual(dispatch_block(account, 48, NOW), {'reason': '账号处于过载保护期', 'until': UTC_UNTIL})

    def test_other_pauses_keep_their_own_reason_and_deadline(self):
        for change, reason, until in ((dict(status='inactive'), '账号已停用', None),
                                      (dict(schedulable=False), '账号未开启调度', None),
                                      (dict(rate_limit_reset_at=UNTIL), '账号处于限流冷却期', UTC_UNTIL),
                                      (dict(auto_pause_on_expired=True, expires_at=int(NOW.timestamp())),
                                       '账号到期自动暂停', None)):
            with self.subTest(change=change):
                self.assertEqual(dispatch_block(ACCOUNT | change, 48, NOW), {'reason': reason, 'until': until})

    def test_an_unconfirmed_state_is_not_a_confirmed_pause(self):
        for change in (dict(id=True), dict(id=49), dict(status='private'), dict(schedulable=1),
                       dict(temp_unschedulable_until='private'), dict(rate_limit_reset_at='2027-01-01T12:00:00'),
                       dict(auto_pause_on_expired='private'), dict(auto_pause_on_expired=True, expires_at=True)):
            with self.subTest(change=change):
                account = ACCOUNT | change
                with self.assertRaises(UpstreamError) as caught:
                    check_dispatch(account, 48, NOW)
                self.assertNotIsInstance(caught.exception, ProbePaused)
                self.assertNotIn('private', caught.exception.detail)
                self.assertEqual(dispatch_block(account, 48, NOW),
                                 {'reason': '无法确认原站调度状态，请在原站核对', 'until': None})

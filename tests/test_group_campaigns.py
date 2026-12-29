import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from helper.group_campaigns import Campaigns
from helper.store import Store
from helper.upstream import UpstreamError


NOW = datetime(2026, 1, 31, 23, 59, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


def group(gid, rate=1.2):
    return {'id': gid, 'name': f'分组 {gid}', 'status': 'active', 'platform': 'openai',
            'rate_multiplier': rate, 'is_exclusive': False, 'model_pricing': None,
            'subscription_type': 'subscription' if gid % 2 == 0 else 'standard'}


class Upstream:
    def __init__(self):
        self.groups = {i: group(i) for i in range(1, 102)}
        self.gets = []
        self.writes = []
        self.offline = set()
        self.before_write = self.after_write = None

    async def list_groups(self):
        return list(self.groups.values())

    async def get_group(self, gid):
        self.gets.append(gid)
        if gid in self.offline:
            raise UpstreamError('secret-origin')
        return self.groups[gid].copy()

    async def set_group_rate(self, gid, value):
        self.writes.append((gid, value))
        if self.before_write:
            self.before_write(gid)
        self.groups[gid]['rate_multiplier'] = float(value)
        if self.after_write:
            self.after_write(gid)
        return self.groups[gid].copy()


class CampaignTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.site = 'https://first.invalid'
        self.upstream = Upstream()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = tmp.name + '/helper.db'
        self.restart()
        self.addCleanup(lambda: self.store.close())

    def restart(self):
        if hasattr(self, 'store'):
            self.store.close()
        self.store = Store(self.path)
        self.campaigns = Campaigns(self.store, self.upstream, lambda: self.site)

    def preview(self, *ids, reduction='0.1', start=None, minutes=5, now=NOW, template='custom'):
        rows = []
        for gid in ids or (1,):
            row = self.upstream.groups[gid].copy()
            row['rate_multiplier'] = str(row['rate_multiplier'])
            row['model_count'] = len(row.pop('model_pricing') or [])
            rows.append(row)
        return self.campaigns.preview(rows, '', Decimal(reduction), start, minutes, now, banner_template=template)

    def state(self, index=0):
        return self.campaigns.list()[0]['groups'][index]['status']

    async def test_exact_preview_and_immediate_confirmation_start_new_duration(self):
        self.upstream.groups[1]['rate_multiplier'] = 0.1001
        self.upstream.groups[2]['model_pricing'] = [{'models': ['m']}]
        preview = self.preview(1, 2)
        self.assertEqual([(g['original'], g['discounted']) for g in preview['groups']],
                         [('0.1001', '0.0001'), ('1.2', '1.1')])
        self.assertEqual(self.campaigns.list(), [])
        self.assertEqual(self.store.audits(), [])
        self.assertEqual(self.upstream.gets, [])
        preview['banner_text'] = '活动中'
        result = await self.campaigns.confirm(preview, NOW + MINUTE)
        self.assertEqual(result['start_at'], (NOW + MINUTE).isoformat())
        self.assertEqual(result['end_at'], (NOW + 6 * MINUTE).isoformat())
        self.assertEqual(result['status'], 'running')
        self.assertEqual(result['banner_text'], '活动中')
        self.assertFalse(any(key.startswith('_') for key in result))
        self.assertEqual(preview['groups'][0]['status'], 'pending')
        self.assertCountEqual(self.upstream.gets, [1, 1, 2, 2])
        self.assertCountEqual(self.upstream.writes, [(1, '0.0001'), (2, '1.1')])
        await self.campaigns.tick(NOW + 5 * MINUTE)
        self.assertEqual(len(self.upstream.gets), 4)
        self.restart()
        await self.campaigns.tick(NOW + 6 * MINUTE)
        await self.campaigns.tick(NOW + 7 * MINUTE)
        self.assertCountEqual(self.upstream.writes[2:], [(1, '0.1001'), (2, '1.2')])
        self.assertEqual(self.campaigns.list()[0]['status'], 'ended')
        self.assertEqual({a['target'] for a in self.store.audits()}, {'1', '2'})

    async def test_native_banner_reloads_theme_and_defaults_legacy_or_unknown_values(self):
        for gid, theme in enumerate((None, 'blue', 'unsafe', 'teal'), 1):
            preview = self.preview(gid)
            # Records written before automatic copy had no template field;
            # the oldest records also predate the theme selector.
            preview.pop('banner_template')
            preview['banner_text'] = f'活动 {gid}'
            if theme is None:
                preview.pop('banner_theme')
            else:
                preview['banner_theme'] = theme
            await self.campaigns.confirm(preview, NOW)
        self.restart()
        self.assertEqual(self.campaigns.notices(NOW), [])  # restart must verify the actual rates again
        await self.campaigns.verify_notices()
        expected = {'活动 1': 'violet', '活动 2': 'blue', '活动 3': 'violet', '活动 4': 'teal'}
        self.assertEqual({c['banner_text']: c['banner_theme'] for c in self.campaigns.list()}, expected)
        self.assertEqual({n['text']: n['banner_theme'] for n in self.campaigns.notices(NOW)}, expected)

    async def test_template_names_must_still_be_public_on_start_and_every_verification(self):
        preview = self.preview(1, 3, template='compare')
        text = '分组 1、分组 3 1.2× → 1.1× · 倍率直降 0.1×'
        self.assertEqual(preview['banner_text'], text)
        self.upstream.groups[1]['is_exclusive'] = True
        campaign = await self.campaigns.confirm(preview, NOW)
        self.assertEqual(campaign['banner_text'], text)
        self.assertEqual(self.state(), 'active')
        self.assertEqual(self.campaigns.notices(NOW), [])
        self.upstream.groups[1]['is_exclusive'] = False
        await self.campaigns.verify_notices()
        self.assertEqual(self.campaigns.notices(NOW)[0]['text'], text)
        self.upstream.groups[3]['name'] = '新名称'
        await self.campaigns.verify_notices()
        self.assertEqual(self.campaigns.notices(NOW), [])
        self.restart()
        self.upstream.groups[3]['name'] = '分组 3'
        await self.campaigns.verify_notices()
        self.assertEqual(self.campaigns.notices(NOW)[0]['banner_template'], 'compare')
        self.upstream.groups[3].pop('is_exclusive')
        await self.campaigns.verify_notices()
        self.assertEqual(self.campaigns.notices(NOW), [])
        await self.campaigns.tick(NOW + 5 * MINUTE)
        self.assertCountEqual(self.upstream.writes[2:], [(1, '1.2'), (3, '1.2')])

    async def test_anonymous_template_stays_anonymous_when_group_becomes_public(self):
        self.upstream.groups[1]['is_exclusive'] = True
        preview = self.preview(template='drop', start=NOW + MINUTE, reduction='0.0001')
        await self.campaigns.confirm(preview, NOW)
        self.upstream.groups[1]['is_exclusive'] = False
        await self.campaigns.tick(NOW + MINUTE)
        await self.campaigns.verify_notices()
        self.assertEqual(self.campaigns.notices(NOW + MINUTE)[0]['text'], '1 个分组 · 倍率直降 0.0001×')

    def test_business_validation(self):
        for value in ('0', '-0.01', '1.2', '1.3', '0.00001', 'NaN', 'Infinity'):
            with self.subTest(reduction=value), self.assertRaises(HTTPException) as error:
                self.preview(reduction=value)
            self.assertEqual(error.exception.status_code, 422)
        for minutes in (True, 0, 525601):
            with self.assertRaises(HTTPException):
                self.preview(minutes=minutes)
        for ids in ((1, 1), range(1, 102)):
            with self.assertRaises(HTTPException):
                self.preview(*ids)
        for fields in ({'status': 'disabled'}, {'platform': 'other'}, {'id': True},
                       {'rate_multiplier': 1.23456}, {'rate_multiplier': 1_000_000}):
            self.upstream.groups[2] = group(2) | fields
            with self.assertRaises(HTTPException):
                self.preview(1, 2)
        with self.assertRaises(HTTPException):
            self.preview(start=NOW - MINUTE)
        self.assertFalse(self.upstream.writes)

    async def test_overlap_rechecked_on_confirm_and_adjacent_windows_restore_first(self):
        one = self.preview(start=NOW + MINUTE)
        delayed = self.preview(minutes=1)
        await self.campaigns.confirm(one, NOW)
        with self.assertRaises(HTTPException) as replay:
            await self.campaigns.confirm(one, NOW)
        self.assertEqual(replay.exception.status_code, 409)
        with self.assertRaises(HTTPException):
            self.preview(1, 2, start=NOW + 5 * MINUTE)
        with self.assertRaises(HTTPException):
            await self.campaigns.confirm(delayed, NOW + MINUTE / 2)
        two = self.preview(start=NOW + 6 * MINUTE, reduction='0.2')
        await self.campaigns.confirm(two, NOW)
        self.assertEqual(self.upstream.gets, [])
        await self.campaigns.tick(NOW + MINUTE)
        self.upstream.offline.add(1)
        await self.campaigns.tick(NOW + 6 * MINUTE)
        self.assertEqual(self.upstream.writes, [(1, '1.1')])
        with self.assertRaises(HTTPException):
            self.preview(start=NOW + 20 * MINUTE)
        self.upstream.offline.clear()
        await self.campaigns.tick(NOW + 7 * MINUTE)
        self.assertEqual(self.upstream.writes, [(1, '1.1'), (1, '1.2'), (1, '1')])

    async def test_future_booking_uses_restored_rate_while_the_first_campaign_is_live(self):
        await self.campaigns.confirm(self.preview(), NOW)
        self.assertEqual(self.upstream.groups[1]['rate_multiplier'], 1.1)
        next_offer = self.preview(start=NOW + 5 * MINUTE, reduction='0.2', template='compare')
        self.assertEqual(next_offer['banner_text'], '分组 1 1.2× → 1× · 倍率直降 0.2×')
        self.assertEqual(next_offer['groups'][0]['original'], '1.2')
        self.assertEqual(next_offer['groups'][0]['discounted'], '1')
        await self.campaigns.confirm(next_offer, NOW)
        await self.campaigns.tick(NOW + 5 * MINUTE)
        await self.campaigns.tick(NOW + 10 * MINUTE)
        self.assertEqual(self.upstream.writes, [(1, '1.1'), (1, '1.2'), (1, '1'), (1, '1.2')])

    async def test_appointment_changed_original_including_target_is_never_claimed(self):
        await self.campaigns.confirm(self.preview(1, 2, 3, start=NOW + MINUTE), NOW)
        self.upstream.groups[1]['rate_multiplier'] = 1.1
        self.upstream.groups[2]['rate_multiplier'] = 2
        await self.campaigns.tick(NOW + MINUTE)
        self.assertEqual([self.state(i) for i in range(3)], ['skipped', 'skipped', 'active'])
        await self.campaigns.tick(NOW + 6 * MINUTE)
        self.assertEqual(self.upstream.writes, [(3, '1.1'), (3, '1.2')])
        self.assertEqual(self.campaigns.list()[0]['status'], 'attention')

    async def test_no_replay_for_missed_or_cancelled_windows(self):
        one = self.preview(start=NOW + MINUTE)
        await self.campaigns.confirm(one, NOW)
        two = self.preview(2, start=NOW + MINUTE)
        await self.campaigns.confirm(two, NOW)
        cancelled = await self.campaigns.stop(two['id'], NOW)
        self.assertEqual(cancelled['status'], 'cancelled')
        self.restart()
        await self.campaigns.tick(NOW + 6 * MINUTE)
        self.assertEqual(self.state(), 'skipped')
        self.assertEqual(self.upstream.gets, [])
        self.assertEqual(self.upstream.writes, [])

    async def test_site_isolation_including_rebind_during_get(self):
        preview = self.preview()
        self.site = 'https://second.invalid'
        with self.assertRaises(HTTPException):
            await self.campaigns.confirm(preview, NOW)
        self.site = 'https://first.invalid'
        read = self.upstream.get_group

        async def rebind(gid):
            self.site = 'https://second.invalid'
            return await read(gid)

        with patch.object(self.upstream, 'get_group', rebind), self.assertRaises(HTTPException):
            await self.campaigns.confirm(preview, NOW)
        self.assertEqual(self.campaigns.list(), [])
        with self.assertRaises(HTTPException) as error:
            await self.campaigns.stop(preview['id'], NOW)
        self.assertEqual(error.exception.status_code, 404)
        await self.campaigns.tick(NOW)
        self.assertEqual(self.upstream.writes, [])
        self.site = 'https://first.invalid'
        await self.campaigns.tick(NOW)
        self.assertEqual(self.state(), 'active')
        self.site = ''
        await self.campaigns.tick(NOW + 6 * MINUTE)
        self.assertEqual(self.upstream.writes, [(1, '1.1')])
        self.assertNotIn('first.invalid', str(self.store.audits()))

    async def test_incompatible_admin_dto_not_retried_on_start(self):
        invalid = [{'id': False}, {'id': 123}, {'platform': 'other'}, {'status': 'disabled'},
                   {'rate_multiplier': True}, {'rate_multiplier': '1.2'}, {'model_pricing': {}}, {}]
        preview = self.preview(*range(1, len(invalid) + 1))
        for gid, fields in enumerate(invalid, start=1):
            self.upstream.groups[gid].update(fields)
        del self.upstream.groups[len(invalid)]['model_pricing']
        result = await self.campaigns.confirm(preview, NOW)
        self.assertEqual(result['status'], 'attention')
        self.assertTrue(all(g['status'] == 'skipped' for g in result['groups']))
        self.upstream.groups[4] = group(4)
        await self.campaigns.tick(NOW + MINUTE)
        self.assertEqual(self.upstream.writes, [])

    async def test_early_stop_persists_across_restart_and_detects_external_change(self):
        campaign = await self.campaigns.confirm(self.preview(1, 2, 3), NOW)
        self.upstream.offline.add(1)
        self.upstream.groups[2]['rate_multiplier'] = 1.03
        self.upstream.groups[3]['status'] = 'inactive'
        stopped = await self.campaigns.stop(campaign['id'], NOW + MINUTE)
        self.assertEqual(stopped['status'], 'restoring')
        self.assertEqual([self.state(i) for i in range(3)], ['restoring', 'conflict', 'restoring'])
        self.restart()
        self.upstream.offline.clear()
        self.upstream.groups[3]['status'] = 'active'
        await self.campaigns.tick(NOW + 2 * MINUTE)
        again = await self.campaigns.stop(campaign['id'], NOW + 3 * MINUTE)
        self.assertEqual(again['status'], 'attention')
        self.assertCountEqual(self.upstream.writes[3:], [(1, '1.2'), (3, '1.2')])
        self.assertEqual(self.upstream.groups[2]['rate_multiplier'], 1.03)

    async def test_delete_checks_scope_and_every_group_before_removing_only_history(self):
        self.upstream.offline.add(2)
        campaign = await self.campaigns.confirm(self.preview(1, 2), NOW)
        ident = campaign['id']
        stopped = await self.campaigns.stop(ident, NOW + MINUTE)
        self.assertEqual([g['status'] for g in stopped['groups']], ['restored', 'cancelled'])
        self.assertEqual(stopped['status'], 'ended')
        self.restart()
        self.site = 'https://second.invalid'
        with self.assertRaises(HTTPException) as missing:
            self.campaigns.delete(ident)
        self.assertEqual(missing.exception.status_code, 404)
        self.site = 'https://first.invalid'
        audits = self.store.audits()
        for state in ('active', 'pending', 'applying', 'restoring', 'conflict', 'skipped', 'failed', 'unknown', None):
            # Simulate stale aggregate/finished markers; the per-group intent must survive.
            groups = [stopped['groups'][0], {'status': state}] if state else []
            with self.store._lock, self.store._db:
                self.store._db.execute('UPDATE group_campaigns SET value=? WHERE id=?',
                                       (json.dumps(stopped | {'groups': groups}), ident))
            with self.subTest(state=state), self.assertRaises(HTTPException) as unsafe:
                self.campaigns.delete(ident)
            self.assertEqual(unsafe.exception.status_code, 409)
        self.assertEqual(self.store.audits(), audits)
        self.campaigns._save(self.campaigns._scope(), stopped)
        self.campaigns.delete(ident)
        self.restart()
        self.assertEqual(self.campaigns.list(), [])
        self.assertEqual(self.store.audits()[1:], audits)
        self.assertEqual(self.upstream.writes, [(1, '1.1'), (1, '1.2')])

    async def test_timeout_after_commit_and_unreachable_readback_reconcile_on_restart(self):
        def lost(gid):
            self.upstream.offline.add(gid)
            raise TimeoutError('secret-origin')

        self.upstream.after_write = lost
        await self.campaigns.confirm(self.preview(), NOW)
        self.assertEqual(self.state(), 'applying')
        self.restart()
        self.upstream.offline.clear()
        await self.campaigns.tick(NOW + MINUTE)
        self.assertEqual(self.state(), 'active')
        await self.campaigns.tick(NOW + 5 * MINUTE)
        self.assertEqual(self.state(), 'restoring')
        self.restart()
        self.upstream.offline.clear()
        await self.campaigns.tick(NOW + 6 * MINUTE)
        self.assertEqual(self.state(), 'restored')
        self.assertEqual(self.upstream.writes, [(1, '1.1'), (1, '1.2')])
        self.assertNotIn('secret-origin', str(self.campaigns.list()) + str(self.store.audits()))

    async def test_uncertain_put_followed_by_original_does_not_repeat_or_abandon_restoration(self):
        def delayed(gid):
            raise UpstreamError('secret-origin')

        self.upstream.before_write = delayed
        await self.campaigns.confirm(self.preview(), NOW)
        await self.campaigns.tick(NOW + MINUTE)
        self.assertEqual(self.state(), 'applying')
        self.upstream.groups[1]['rate_multiplier'] = 1.1
        await self.campaigns.tick(NOW + 5 * MINUTE)
        self.assertEqual(self.state(), 'restoring')
        self.upstream.before_write = None
        await self.campaigns.tick(NOW + 6 * MINUTE)
        self.assertEqual(self.state(), 'restored')
        self.assertEqual(self.upstream.writes, [(1, '1.1'), (1, '1.2'), (1, '1.2')])

    async def test_early_stop_does_not_release_uncertain_put_after_one_read(self):
        def delayed(gid):
            raise TimeoutError('secret-origin')

        self.upstream.before_write = delayed
        result = await self.campaigns.confirm(self.preview(1, 2), NOW)
        stopped = await self.campaigns.stop(result['id'], NOW)
        self.assertEqual(stopped['status'], 'restoring')
        self.assertFalse(any(key.startswith('_') for key in stopped))
        self.restart()
        self.upstream.before_write = None
        self.upstream.groups[1]['rate_multiplier'] = 1.1
        await self.campaigns.tick(NOW + MINUTE)
        self.assertEqual(self.campaigns.list()[0]['status'], 'ended')
        self.assertFalse(any(key.startswith('_') for key in self.campaigns.list()[0]))
        self.assertCountEqual(self.upstream.writes, [(1, '1.1'), (2, '1.1'), (1, '1.2')])

    async def test_definitive_rejection_is_verified_once_and_redacted(self):
        def denied(gid):
            raise UpstreamError('secret-origin', 403)

        self.upstream.before_write = denied
        await self.campaigns.confirm(self.preview(), NOW)
        await self.campaigns.tick(NOW + MINUTE)
        self.assertEqual(self.state(), 'failed')
        self.assertEqual(self.upstream.gets, [1, 1])
        self.assertNotIn('secret-origin', str(self.campaigns.list()) + str(self.store.audits()))

    async def test_pass_budget_rotates_retries_and_prioritizes_restoration(self):
        await self.campaigns.confirm(self.preview(minutes=1), NOW)
        self.upstream.offline.add(2)
        await self.campaigns.confirm(self.preview(2, 3, start=NOW + MINUTE), NOW)
        with patch('helper.group_campaigns._MAX_PER_PASS', 1):
            await self.campaigns.tick(NOW + MINUTE)
            self.assertEqual(self.upstream.writes[-1], (1, '1.2'))
            await self.campaigns.tick(NOW + 2 * MINUTE)
            self.assertEqual(self.upstream.gets[-1], 2)
            await self.campaigns.tick(NOW + 3 * MINUTE)
            self.assertEqual(self.upstream.writes[-1], (3, '1.1'))

    async def test_definite_rejection_cannot_claim_a_later_manual_edit(self):
        def denied(gid):
            self.upstream.offline.add(gid)
            raise UpstreamError('denied', 403)

        self.upstream.before_write = denied
        await self.campaigns.confirm(self.preview(), NOW)
        self.restart()
        self.upstream.before_write = None
        self.upstream.offline.clear()
        self.upstream.groups[1]['rate_multiplier'] = 1.1
        await self.campaigns.tick(NOW + MINUTE)
        await self.campaigns.tick(NOW + 5 * MINUTE)
        self.assertEqual(self.state(), 'failed')
        self.assertEqual(self.upstream.writes, [(1, '1.1')])

    async def test_uncertain_restore_blocks_adjacent_start_across_restart(self):
        await self.campaigns.confirm(self.preview(minutes=1), NOW)
        await self.campaigns.confirm(self.preview(start=NOW + MINUTE, reduction='0.2'), NOW)
        with patch.object(self.upstream, 'set_group_rate', side_effect=TimeoutError):
            await self.campaigns.tick(NOW + MINUTE)
        self.restart()
        await self.campaigns.tick(NOW + MINUTE + timedelta(seconds=10))
        self.assertEqual(self.upstream.writes, [(1, '1.1')])
        self.upstream.groups[1]['rate_multiplier'] = 1.2  # delayed restore lands
        await self.campaigns.tick(NOW + MINUTE + timedelta(seconds=31))
        self.assertEqual(self.upstream.writes[-1], (1, '1'))

    async def test_failed_restores_do_not_starve_unrelated_groups(self):
        await self.campaigns.confirm(self.preview(1, 2, 3, 4, minutes=1), NOW)
        self.upstream.offline.update([1, 2, 3, 4])
        await self.campaigns.confirm(self.preview(5, start=NOW + MINUTE), NOW)
        with patch('helper.group_campaigns._MAX_PER_PASS', 4):
            await self.campaigns.tick(NOW + MINUTE)
        self.assertEqual(self.upstream.writes[-1], (5, '1.1'))

    async def test_pass_timeout_during_write_preserves_intent_before_network(self):
        async def hang(gid, value):
            self.assertEqual(self.state(), 'applying')
            self.upstream.groups[gid]['rate_multiplier'] = float(value)
            await asyncio.Event().wait()

        with patch.object(self.upstream, 'set_group_rate', hang), patch('helper.group_campaigns._PASS_TIMEOUT', 0.05):
            await self.campaigns.confirm(self.preview(), NOW)
        self.assertEqual(self.state(), 'applying')
        self.restart()
        await self.campaigns.tick(NOW + 6 * MINUTE)
        self.assertEqual(self.state(), 'restored')
        self.assertEqual(self.upstream.writes, [(1, '1.2')])

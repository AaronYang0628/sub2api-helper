"""Offline balance exchange contracts. All mutations go to an in-memory upstream."""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import APIRouter, FastAPI, Header, HTTPException
import httpx

from helper.store import Store
from helper.subscription_exchange import SubscriptionExchange, install_subscription_exchange
from helper.upstream import UpstreamError


SITE = 'https://example.test'
OFFER = {'id': 'month', 'group_id': 3, 'title': '月卡', 'description': '', 'validity_days': 30,
         'price': '10.125001', 'enabled': True}
GROUP = {'id': 3, 'name': '订阅组', 'platform': 'demo', 'status': 'active', 'subscription_type': 'subscription',
         'description': '分组说明', 'is_exclusive': False, 'daily_limit_usd': 5, 'weekly_limit_usd': 20,
         'monthly_limit_usd': 60, 'i18n': {'en': {'name': 'Monthly', 'description': 'For a month'}},
         'internal': 'private-group-data', 'model_pricing': [{'secret': 'never-return'}]}


def subscription(days=5, **fields):
    expires = datetime.now(timezone.utc) + timedelta(days=days)
    return {'id': 37, 'user_id': 7, 'group_id': 3, 'status': 'active', 'expires_at': expires.isoformat(),
            'notes': 'never-return'} | fields


class ExchangeUpstream:
    def __init__(self, store):
        self.store = store
        self.user = {'id': 7, 'role': 'user', 'status': 'active', 'balance': '25.13', 'allowed_groups': [],
                     'email': 'never-return'}
        self.standard = True
        self.groups = [deepcopy(GROUP)]
        self.rows = []
        self.revoked = {}
        self.calls = []
        self.writes = []
        self.fail = {}
        self.after = {}
        self.add_balance = AsyncMock(side_effect=AssertionError('No automatic refunds'))

    async def standard_user_mode(self, token, owner_id):
        self.calls.append(('mode', token, owner_id))
        return self.standard

    async def list_groups(self):
        self.calls.append(('groups',))
        return deepcopy(self.groups)

    async def list_user_subscriptions(self, user_id):
        self.calls.append(('subscriptions', user_id))
        if self.fail.get('list'):
            raise self.fail['list']
        return deepcopy(self.rows)

    async def get_user(self, user_id):
        self.calls.append(('user', user_id))
        if self.fail.get('user'):
            raise self.fail['user']
        return deepcopy(self.user)

    async def write(self, stage, **payload):
        # Observe what was durable *at call time*, not just the order's final state.
        orders = self.store.ledger_list('sub_exchange_order:').values()
        intents = [o for o in orders if o['stage'] == stage and o['status'] in
                   ('deducting', 'revoking', 'granting', 'restoring')]
        self.writes.append((stage, payload, intents))
        await asyncio.sleep(0)
        if stage in self.fail:
            raise self.fail[stage]
        if stage in self.after:
            self.after[stage]()

    async def subtract_balance(self, user_id, amount, idempotency_key, note=None):
        await self.write('deduct', user_id=user_id, amount=amount, key=idempotency_key, note=note)
        self.user['balance'] = str(Decimal(self.user['balance']) - Decimal(str(amount)))

    async def revoke_subscription(self, sub_id):
        await self.write('revoke', sub_id=sub_id)
        self.revoked[sub_id] = next(row for row in self.rows if row['id'] == sub_id)
        self.rows.remove(self.revoked[sub_id])

    async def create_and_redeem_subscription(self, *, user_id, group_id, validity_days, code, idempotency_key, note):
        await self.write('grant', user_id=user_id, group_id=group_id, validity_days=validity_days,
                         code=code, key=idempotency_key, note=note)
        self.rows.append(subscription(validity_days, id=905, user_id=user_id, group_id=group_id))

    async def restore_subscription(self, sub_id):
        await self.write('restore', sub_id=sub_id)
        self.rows.append(self.revoked.pop(sub_id))


class SubscriptionExchangeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(directory.name + '/exchange.db')
        self.addCleanup(self.store.close)
        self.site, self.generation = SITE + '/', 2
        self.api = ExchangeUpstream(self.store)
        self.identity = {'profile': deepcopy(self.api.user), 'token': 'member-jwt', 'generation': 2}
        self.exchange = self.service()
        self.configure(OFFER)

    def service(self):
        return SubscriptionExchange(self.store, self.api, lambda: self.site, lambda: self.generation)

    def configure(self, *offers, enabled=True):
        return self.exchange.save_settings({'enabled': enabled, 'offers': list(offers)}, self.api.groups)

    def quote(self, id='month'):
        return self.exchange.create_quote(self.identity, id, self.generation)

    def redeem(self, quote, confirm=False):
        return self.exchange.redeem(self.identity, quote['quote_token'], confirm, self.generation)

    def record(self, quote):
        return next(row for row in self.store.ledger_list('sub_exchange_order:').values()
                    if row['order_id'] == quote['order_id'])

    def snapshot(self, quote):
        return next(row for row in self.store.ledger_list('sub_exchange_quote:').values()
                    if row['quote_token'] == quote['quote_token'])

    def assert_writes(self, *stages):
        self.assertEqual([stage for stage, _, _ in self.api.writes], list(stages))
        for stage, _, intents in self.api.writes:
            self.assertEqual(len(intents), 1, f'{stage} missing its unique durable intent')

    @contextmanager
    def error(self, status, message=''):
        with self.assertRaises(HTTPException) as caught:
            yield
        self.assertEqual(caught.exception.status_code, status, caught.exception.detail)
        self.assertIn(message, caught.exception.detail)
        self.assertNotIn('never-return', caught.exception.detail)

    def test_admin_config_validation_scoping_and_stale_groups(self):
        self.api.groups.extend([GROUP | {'id': 4, 'subscription_type': 'standard'},
                                GROUP | {'id': 5, 'status': 'inactive'}])
        stored = self.store.get_setting('subscription_exchange')
        self.assertEqual(stored, {SITE: {'enabled': True, 'offers': [OFFER]}})
        for fields in ({'group_id': 4}, {'group_id': 5}, {'group_id': 6}, {'price': '0'}, {'price': -1},
                       {'price': 'NaN'}, {'price': 'Infinity'}, {'price': '0.1234567'}, {'price': 1_000_001},
                       {'validity_days': 0}, {'validity_days': 3651}, {'description': 'bad\n'}, {'title': '\x85a'},
                       {'title': 'a\x00b'}, {'id': 'invalid!'}, {'cost': 99}):
            with self.subTest(fields=fields), self.error(422):
                self.configure(OFFER | fields)
        with self.error(422):
            self.configure(OFFER, OFFER)
        with self.error(422):
            self.configure(*[OFFER | {'id': None}] * 33)
        self.assertEqual(self.store.get_setting('subscription_exchange'), stored)
        new = {k: v for k, v in OFFER.items() if k != 'id'}
        view = self.configure(new | {'validity_days': 1, 'price': '0.000001'},
                              new | {'validity_days': 3650, 'price': '1000000'})
        self.assertEqual([o['price'] for o in view['offers']], ['0.000001', '1000000.00'])
        self.assertRegex(view['offers'][0]['id'], r'^offer-[a-f0-9]{12}$')
        self.assertNotIn('never-return', json.dumps(view))
        self.assertEqual([g['id'] for g in view['groups']], [3])
        self.assertEqual(self.configure(*self.exchange.settings()['offers']), view)
        self.api.groups[0]['status'] = 'inactive'
        stale = self.exchange.admin_config(self.api.groups)['offers'][0]
        self.assertEqual((stale['group_name'], stale['status'], stale['stale']), ('订阅组', 'inactive', True))
        self.assertEqual(self.exchange.admin_config([])['offers'][0]['status'], 'missing')
        self.site = 'https://other.test'
        self.assertEqual(self.exchange.settings(), {'enabled': False, 'offers': []})
        self.configure(enabled=False)
        self.site = '  ' + SITE + '///'
        self.assertEqual(self.exchange.settings()['offers'][0]['id'], stale['id'])
        self.site = ''
        with self.error(409):
            self.configure()

    async def test_offers_filter_permissions_locale_state_and_member_whitelist(self):
        disabled = {'enabled': False, 'offers': []}
        self.configure(OFFER, enabled=False)
        self.assertEqual(await self.exchange.list_member_offers(self.identity), disabled)
        self.assertFalse(self.api.calls)
        self.api.groups += [GROUP | {'id': 4, 'is_exclusive': True}, GROUP | {'id': 5}, GROUP | {'id': 6},
                            GROUP | {'id': 7}, GROUP | {'id': 8}, GROUP | {'id': 9}]
        self.configure(OFFER, *[OFFER | {'id': str(i), 'group_id': i, 'enabled': i != 8} for i in range(4, 10)])
        self.api.standard = False
        self.assertEqual(await self.exchange.list_member_offers(self.identity), disabled)
        self.assertEqual(self.api.calls, [('mode', 'member-jwt', 7)])
        with self.error(409):
            await self.quote()
        self.api.standard = True
        self.api.groups[3]['status'] = 'disabled'
        self.api.groups[4]['subscription_type'] = 'standard'
        del self.api.groups[6]['is_exclusive']
        self.api.rows = [subscription(), subscription(group_id=5, status='suspended', id=39)]
        view = await self.exchange.list_member_offers(self.identity, 'en-US')
        self.assertEqual(view['balance'], '25.13')
        self.assertEqual([o['group_id'] for o in view['offers']], [3, 4, 5, 9])
        live, exclusive, suspended, missing_flag = view['offers']
        self.assertEqual(exclusive['subscription_status'], 'none')
        self.assertFalse(missing_flag['will_reset'])
        self.assertEqual(set(live), {'id', 'group_id', 'group_name', 'platform', 'title', 'description',
                                    'validity_days', 'price', 'daily_limit_usd', 'weekly_limit_usd',
                                    'monthly_limit_usd', 'subscription_status', 'current_expires_at',
                                    'will_reset', 'blocked_reason'})
        self.assertEqual((live['group_name'], live['description']), ('Monthly', 'For a month'))
        self.assertTrue(live['will_reset'])
        self.assertEqual(live['current_expires_at'], self.api.rows[0]['expires_at'])
        self.assertEqual(suspended['subscription_status'], 'suspended')
        self.assertFalse(suspended['will_reset'])
        self.assertTrue(suspended['blocked_reason'])
        for private in ('never-return', 'private-group-data', 'member-jwt', 'allowed_groups', 'user_id', 'is_exclusive'):
            self.assertNotIn(private, json.dumps(view))
        for unavailable in ('6', '7', '8', 'not-listed'):
            with self.subTest(offer=unavailable), self.error(409):
                await self.quote(unavailable)
        with self.error(409, '暂停'):
            await self.quote('5')
        view = await self.exchange.list_member_offers(self.identity, 'en-US,zh')
        self.assertEqual(view['offers'][0]['group_name'], '订阅组')
        self.assert_writes()

    async def test_exclusive_subscription_is_purchasable_without_prior_group_access(self):
        self.api.groups[0]['is_exclusive'] = True
        self.api.groups.append(GROUP | {'id': 4, 'is_exclusive': True})  # never listed by the operator
        self.identity['profile']['balance'] = self.api.user['balance'] = '0'
        view = await self.exchange.list_member_offers(self.identity)
        self.assertEqual([o['group_id'] for o in view['offers']], [3])
        with self.error(400, '余额不足'):
            await self.quote()
        self.assert_writes()
        self.identity['profile']['balance'] = self.api.user['balance'] = '20'
        q = await self.quote()
        self.assertFalse(q['will_reset'])
        self.assertTrue((await self.redeem(q))['ok'])
        self.assert_writes('deduct', 'grant')
        self.assertEqual(self.api.user['allowed_groups'], [])
        self.assertEqual(self.api.rows[0]['group_id'], 3)

    async def test_invalid_balances_and_wrong_ownership_fail_closed(self):
        self.identity['profile'].pop('balance')
        self.assertEqual((await self.exchange.list_member_offers(self.identity))['balance'], '25.13')
        for value in (None, -1, 'NaN', 'Infinity', '1e99999999', True):
            self.api.user['balance'] = value
            with self.subTest(value=value), self.assertRaises(UpstreamError):
                await self.quote()
        self.api.user['balance'] = '20'
        self.api.user['id'] = 8
        with self.error(409):
            await self.quote()
        self.api.user['id'] = 7
        for row in (subscription(user_id=9), subscription(group_id=True), subscription(expires_at='not-a-date'),
                    subscription(status='unknown'), subscription(id=False)):
            self.api.rows = [row]
            with self.assertRaises(UpstreamError):
                await self.quote()
        self.api.rows = [subscription(), subscription(id=38)]
        with self.error(409):
            await self.quote()
        self.assert_writes()

    async def test_subscribe_quote_intent_result_and_idempotent_replay(self):
        q = await self.quote()
        self.assertRegex(q['order_id'], r'^[a-f0-9]{24}$')
        self.assertRegex(q['quote_token'], r'^[a-f0-9]{48}$')
        self.assertEqual((q['balance_before'], q['balance_after']), ('25.13', '15.004999'))
        self.assertFalse(q['will_reset'])
        snap = self.snapshot(q)
        self.assertEqual(snap['expected_sub_status'], 'none')
        self.assertEqual(datetime.fromisoformat(q['expires_at']) - datetime.fromisoformat(snap['created_at']),
                         timedelta(seconds=300))
        self.assertNotIn('member-jwt', json.dumps(snap))
        result = await self.redeem(q)
        oid = q['order_id']
        self.assertEqual(result, {'ok': True, 'order_id': oid, 'group_id': 3, 'group_name': '订阅组',
                                  'validity_days': 30, 'price': '10.125001', 'reset': False,
                                  'new_expires_at': self.api.rows[0]['expires_at'], 'new_balance': '15.004999'})
        self.assertEqual(self.api.writes[0][1], {'user_id': 7, 'amount': 10.125001,
                                                'key': f'helper-subex-deduct-{oid}', 'note': '余额自助兑换订阅：订阅组（30 天）'})
        first_intent = self.api.writes[0][2][0]
        self.assertRegex(first_intent['redeem_code'], r'^HSUB-[A-F0-9]{24}$')
        self.assertNotEqual(first_intent['redeem_code'], f'HSUB-{oid.upper()}')
        self.assertEqual(self.api.writes[1][1], {'user_id': 7, 'group_id': 3, 'validity_days': 30,
                                                'key': f'helper-subex-grant-{oid}', 'code': first_intent['redeem_code'],
                                                'note': f'余额自助兑换订阅（order:{oid}）'})
        self.assertEqual(first_intent['grant_key'], self.api.writes[1][1]['key'])
        self.assertEqual(self.record(q)['status'], 'done')
        self.assertEqual(self.store.audits()[0]['action'], 'sub_exchange.redeem')
        self.configure(enabled=False)
        self.exchange = self.service()
        self.assertEqual(await self.redeem(q), result)
        self.assert_writes('deduct', 'grant')
        public = json.dumps([self.store.audits(), self.exchange.list_orders(), result])
        for secret in ('member-jwt', 'helper-subex-', 'HSUB-', 'redeem_code', 'grant_key', 'deduct_key', q['quote_token']):
            self.assertNotIn(secret, public)

    async def test_expired_renewal_never_revokes_an_expired_subscription(self):
        self.api.rows = [subscription(-1)]  # Upstream has not yet refreshed the status string.
        q = await self.quote()
        self.assertFalse(q['will_reset'])
        self.assertEqual(self.snapshot(q)['expected_sub_status'], 'expired')
        self.assertIsNone(self.snapshot(q)['expected_sub_id'])
        self.assertFalse((await self.redeem(q))['reset'])
        self.assert_writes('deduct', 'grant')
        self.assertIsNone(self.record(q)['old_sub_id'])

    async def test_reset_requires_confirmation_and_replaces_only_quoted_subscription(self):
        self.api.rows = [subscription(), subscription(id=43, group_id=4)]
        q = await self.quote()
        self.assertTrue(q['will_reset'])
        for confirm in (False, 1, 'true'):
            with self.error(409, '勾选确认'):
                await self.redeem(q, confirm)
        self.assert_writes()
        self.assertTrue((await self.redeem(q, True))['reset'])
        self.assert_writes('deduct', 'revoke', 'grant')
        self.assertEqual(self.api.writes[1][1], {'sub_id': 37})
        self.assertEqual([s['id'] for s in self.api.rows], [43, 905])

    async def test_expired_pruning_preserves_consumed_quotes(self):
        now = datetime.now(timezone.utc)
        with patch('helper.subscription_exchange._now', return_value=now):
            unused, used = await self.quote(), await self.quote()
            result = await self.redeem(used)
        with patch('helper.subscription_exchange._now', return_value=now + timedelta(seconds=301)):
            with self.error(410, '报价已过期'):
                await self.redeem(unused)
            await self.quote()
            self.assertEqual(len(self.store.ledger_list('sub_exchange_quote:')), 2)
            self.assertEqual(await self.redeem(used), result)
        self.assert_writes('deduct', 'grant')

    async def test_changed_offer_group_subscription_or_balance_stops_before_debit(self):
        self.api.rows = [subscription()]
        q = await self.quote()
        self.api.groups.append(GROUP | {'id': 4})
        for change in ({'price': 11}, {'validity_days': 2}, {'group_id': 4}, {'enabled': False}):
            self.configure(OFFER | change)
            with self.subTest(change=change), self.error(409, '套餐配置已变动'):
                await self.redeem(q, True)
        self.configure(OFFER)
        self.api.groups[0]['status'] = 'inactive'
        with self.error(409):
            await self.redeem(q, True)
        self.api.groups[0]['status'] = 'active'
        self.api.standard = False
        with self.error(409):
            await self.redeem(q, True)
        self.api.standard = True
        original = self.api.rows[0]
        for row in (subscription(7), original | {'id': 54}, original | {'status': 'expired'},
                    original | {'status': 'suspended'}, None):
            self.api.rows = [row] if row else []
            with self.subTest(row=row), self.error(409):
                await self.redeem(q, True)
        self.api.rows = [original]
        self.api.user['balance'] = '10.125000'
        with self.error(400, '账户余额不足'):
            await self.redeem(q, True)
        with self.error(400):
            await self.quote()
        self.assert_writes()
        self.assertFalse(self.exchange.list_orders())

    async def test_quote_bound_to_site_user_and_generation(self):
        q = await self.quote()
        self.identity['profile']['id'] = 8
        with self.error(404):
            await self.redeem(q)
        self.identity['profile']['id'] = 7
        self.site = 'https://other.test'
        with self.error(404):
            await self.redeem(q)
        self.site = SITE
        self.generation += 1
        with self.error(409):
            await self.redeem(q)
        self.identity['generation'] = self.generation
        with self.error(409):
            await self.redeem(q)
        self.assert_writes()

    async def test_rebind_during_debit_prevents_any_further_writes(self):
        self.api.rows = [subscription()]
        q = await self.quote()
        self.api.after['deduct'] = lambda: setattr(self, 'generation', 3)
        with self.error(409):
            await self.redeem(q, True)
        self.assertEqual(self.record(q)['status'], 'needs_review')
        self.assert_writes('deduct')
        self.site = 'https://other.test'
        self.assertFalse(self.exchange.list_orders())
        with self.error(404):
            await self.exchange.reconcile(q['order_id'], 'mark_resolved', '')

    async def test_same_id_renewed_during_deduction_is_not_revoked(self):
        self.api.rows = [subscription()]
        q = await self.quote()
        renewed = subscription(days=35)
        self.api.after['deduct'] = lambda: self.api.rows.__setitem__(0, renewed)
        with self.error(502):
            await self.redeem(q, True)
        self.assertEqual(self.record(q)['stage'], 'revoke_failed')
        self.assertEqual(self.api.rows, [renewed])
        self.assert_writes('deduct')

    async def test_definite_debit_rejections_invalidate_only_that_quote(self):
        for status in (400, 403, 404, 409, 422):
            q = await self.quote()
            self.api.fail['deduct'] = UpstreamError('never-return', status)
            with self.subTest(status=status), self.error(409 if status == 409 else 400):
                await self.redeem(q)
            self.assertEqual(self.record(q)['status'], 'failed')
            self.assertEqual(self.record(q)['stage'], 'deduct_rejected')
            with self.error(409, '已失效'):
                await self.redeem(q)
        self.assert_writes(*['deduct'] * 5)
        self.assertNotIn('never-return', json.dumps(self.store.audits()))

    async def failed_attempt(self, stage, expected, *, active=True):
        self.api.rows = [subscription()] if active else []
        q = await self.quote()
        self.api.fail[stage] = UpstreamError('never-return', 500)
        with self.error(502):
            await self.redeem(q, active)
        del self.api.fail[stage]
        order = self.exchange.list_orders()[0]
        self.assertEqual((order['status'], order['stage'], order['error']), ('needs_review', expected, 'UpstreamError'))
        self.assertEqual(self.store.audits()[0]['action'], 'sub_exchange.error')
        self.assertNotIn('never-return', json.dumps([self.record(q), self.store.audits()]))
        return q

    async def test_uncertain_debit_blocks_replay_and_requires_explicit_manual_verification(self):
        other = await self.quote()
        q = await self.failed_attempt('deduct', 'deduct_uncertain')
        for item in (q, other):
            with self.error(409, '人工核对'):
                await self.redeem(item, True)
        with self.error(409):
            await self.quote()
        with self.error(409, '核实'):
            await self.exchange.reconcile(q['order_id'], 'retry_revoke_and_grant', '检查')
        with self.error(409, 'retry_revoke_and_grant'):
            await self.exchange.reconcile(q['order_id'], 'retry_grant', '已核实', confirm_deducted=True)
        self.assert_writes('deduct')
        done = await self.exchange.reconcile(q['order_id'], 'retry_revoke_and_grant', '已核实', confirm_deducted=True)
        self.assertEqual(done['status'], 'done')
        self.assert_writes('deduct', 'revoke', 'grant')

    async def test_failed_revoke_retry_must_not_revoke_a_replacement_or_changed_subscription(self):
        q = await self.failed_attempt('revoke', 'revoke_failed')
        self.assert_writes('deduct', 'revoke')
        original = self.api.rows[0]
        for row in (original | {'id': 38}, subscription(days=11)):
            self.api.rows = [row]
            with self.error(409):
                await self.exchange.reconcile(q['order_id'], 'retry_revoke_and_grant', '')
        self.assert_writes('deduct', 'revoke')
        self.api.rows = [original]
        done = await self.exchange.reconcile(q['order_id'], 'retry_revoke_and_grant', '确认重置')
        self.assertEqual(done['status'], 'done')
        self.assertEqual(self.api.writes[-1][1]['code'], self.api.writes[0][2][0]['redeem_code'])
        self.assert_writes('deduct', 'revoke', 'revoke', 'grant')

    async def test_revoke_acknowledged_but_active_readback_blocks_grant(self):
        self.api.rows = [subscription()]
        self.api.after['revoke'] = lambda: self.api.rows.append(subscription(id=47))
        q = await self.quote()
        with self.error(502):
            await self.redeem(q, True)
        self.assertEqual(self.record(q)['stage'], 'revoke_failed')
        self.assert_writes('deduct', 'revoke')

    async def test_concurrent_subscription_created_during_first_debit_blocks_grant(self):
        for raced in (subscription(id=61), subscription(id=62, status='suspended')):
            self.api.rows = []
            q = await self.quote()
            self.api.after['deduct'] = lambda row=raced: self.api.rows.append(row)
            with self.subTest(status=raced['status']), self.error(502):
                await self.redeem(q)
            self.assertEqual(self.record(q)['stage'], 'grant_failed')
            self.assert_writes('deduct')
            self.api.writes.clear()
            await self.exchange.reconcile(q['order_id'], 'mark_resolved', 'done')

    async def test_grant_retry_uses_original_code_key_and_note_even_after_restart(self):
        q = await self.failed_attempt('grant', 'revoked_grant_failed')
        self.exchange = self.service()
        first = self.api.writes[-1][1]
        self.assertEqual(first['code'], self.record(q)['redeem_code'])
        self.api.rows = [subscription(id=49)]
        for action in ('retry_grant', 'restore_old'):
            with self.error(409):
                await self.exchange.reconcile(q['order_id'], action, '')
        self.api.rows = []
        done = await self.exchange.reconcile(q['order_id'], 'retry_grant', '核对后补发')
        self.assertEqual((done['status'], done['reconcile_note']), ('done', '核对后补发'))
        self.assertEqual(self.api.writes[-1][1], first)
        self.assertTrue((await self.redeem(q))['ok'])
        with self.error(409):
            await self.exchange.reconcile(q['order_id'], 'retry_grant', '')
        self.assert_writes('deduct', 'revoke', 'grant', 'grant')

    async def test_restore_old_never_credits_balance_or_replays_order(self):
        q = await self.failed_attempt('grant', 'revoked_grant_failed')
        restored = await self.exchange.reconcile(q['order_id'], 'restore_old', '恢复原订阅')
        self.assertEqual(restored['status'], 'restored')
        self.assertIn('手工调整余额', restored['reconcile_note'])
        self.assertEqual(self.api.rows[0]['id'], 37)
        self.assertEqual(self.api.user['balance'], '15.004999')
        self.api.add_balance.assert_not_awaited()
        with self.error(409):
            await self.redeem(q, True)
        self.assert_writes('deduct', 'revoke', 'grant', 'restore')

    async def test_manual_resolution_is_local_audited_and_not_replayable(self):
        q = await self.failed_attempt('grant', 'grant_failed', active=False)
        self.assertEqual(self.exchange.list_orders()[0]['available_actions'], ['retry_grant', 'mark_resolved'])
        with self.error(409):
            await self.exchange.reconcile(q['order_id'], 'restore_old', '')
        done = await self.exchange.reconcile(q['order_id'], 'mark_resolved', '在原站处理')
        self.assertEqual(done['status'], 'resolved')
        self.assertEqual(done['reconcile_note'], '在原站处理')
        self.assertEqual(self.store.audits()[0]['action'], 'sub_exchange.reconcile')
        with self.error(409):
            await self.redeem(q)
        await self.quote()
        self.assert_writes('deduct', 'grant')

    async def test_interruption_recovery_and_unresolved_check_are_not_limited_to_recent_200(self):
        q = await self.failed_attempt('deduct', 'deduct_uncertain', active=False)
        original = self.record(q)
        prefix = 'sub_exchange_order:' + original['instance'] + ':'
        self.store.ledger_set(prefix + q['order_id'], original | {'status': 'deducting', 'stage': 'deduct'})
        for i in range(201):
            oid = f'{i:024x}'
            self.store.ledger_set(prefix + oid, original | {'status': 'done', 'order_id': oid})
        self.exchange = self.service()
        recovered = self.record(q)
        self.assertEqual((recovered['status'], recovered['stage']), ('needs_review', 'deduct_uncertain'))
        recent = self.exchange.list_orders()
        self.assertEqual(len(recent), 200)
        self.assertEqual(recent[0]['order_id'], f'{200:024x}')
        with self.error(409):
            await self.quote()
        self.assert_writes('deduct')

    async def test_concurrent_redeem_and_optional_display_read_failures(self):
        q = await self.quote()
        self.api.after['grant'] = lambda: self.api.fail.update(list=TimeoutError(), user=TimeoutError())
        result, replay = await asyncio.gather(self.redeem(q), self.redeem(q))
        self.assertTrue(result['ok'])
        self.assertIsNone(result['new_expires_at'])
        self.assertIsNone(result['new_balance'])
        self.assertEqual(result, replay)
        self.assert_writes('deduct', 'grant')

    async def test_installer_auth_validation_and_routes(self):
        app, router = FastAPI(), APIRouter()
        engine = SimpleNamespace(_tick_lock=asyncio.Lock())

        async def admin(authorization: str = Header(default='')):
            if authorization != 'Bearer admin':
                raise HTTPException(401)

        async def native_user(authorization: str = Header(default='')):
            if authorization != 'Bearer member':
                raise HTTPException(401)
            return self.identity

        install_subscription_exchange(app, router, engine, self.store, self.api,
                                      lambda: SimpleNamespace(sub2api_url=self.site), admin, native_user,
                                      lambda *args: None, lambda: self.generation)
        app.include_router(router, prefix='/_helper/api/admin')
        root = '/_helper/api/admin/subscription-exchange'
        native = '/_helper/api/native/subscription-exchange'
        ah = {'Authorization': 'Bearer admin'}
        mh = {'Authorization': 'Bearer member', 'X-Locale': 'en'}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            self.assertEqual((await client.get(root, headers=mh)).status_code, 401)
            self.assertEqual((await client.get(native + '/offers')).status_code, 401)
            self.assertEqual((await client.get(root, headers=ah)).json()['groups'][0]['id'], 3)
            saved = await client.put(root, headers=ah, json={'enabled': True, 'offers': [OFFER]})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual((await client.get(native + '/offers', headers=mh)).json()['offers'][0]['group_name'], 'Monthly')
            invalid = await client.post(native + '/quote', headers=mh, json={'offer_id': 'month', 'price': 0})
            self.assertEqual(invalid.status_code, 422)
            q = (await client.post(native + '/quote', headers=mh, json={'offer_id': 'month'})).json()
            self.assertEqual(q['group_name'], 'Monthly')
            body = {'quote_token': q['quote_token']}
            invalid = await client.post(native + '/redeem', headers=mh, json=body | {'confirm_reset': 1})
            self.assertEqual(invalid.status_code, 422)
            self.api.fail['deduct'] = TimeoutError()
            self.assertEqual((await client.post(native + '/redeem', headers=mh, json=body)).status_code, 502)
            orders = (await client.get(root + '/orders', headers=ah)).json()['orders']
            self.assertEqual(orders[0]['stage'], 'deduct_uncertain')
            path = root + '/orders/' + q['order_id'] + '/reconcile'
            retry = {'action': 'retry_grant', 'note': '经核实扣款已成功'}
            self.assertEqual((await client.post(path, headers=mh, json=retry)).status_code, 401)
            self.assertEqual((await client.post(path, headers=ah, json=retry)).status_code, 409)
            done = await client.post(path, headers=ah, json=retry | {'confirm_deducted': True})
            self.assertEqual(done.json()['order']['status'], 'done')
            self.assert_writes('deduct', 'grant')

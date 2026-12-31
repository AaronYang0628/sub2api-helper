import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from helper.automation import (
    CLAIM_TTL_DAYS, ECONOMICAL_MIN_TOKENS, AutomationEngine, ClaimError, pick_economical_winner,
    rule_economical_enabled, settlement_period, unit_price_per_million, unit_price_text,
)
from helper.engine import Engine
from helper.schemas import (
    AUTOMATION_FIELDS, Automation, MonthlyRewardClaim, SubscriptionExchangeQuoteRequest,
    SubscriptionExchangeReconcileRequest, SubscriptionExchangeRedeemRequest, SubscriptionExchangeSettings,
    SubscriptionOfferInput,
)
from helper.store import BALANCE_USAGE_BASIS, Store
from helper.upstream import UpstreamError


NOW = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)


class RewardAndExchangeInputTests(unittest.TestCase):
    def test_new_rules_opt_in_and_claims_accept_only_month_and_award(self):
        new = Automation(name="Monthly", type="monthly_rewards")
        self.assertTrue(rule_economical_enabled(new.model_dump()))
        self.assertIn("economical_enabled", AUTOMATION_FIELDS["monthly_rewards"])
        self.assertNotIn("economical_enabled", AUTOMATION_FIELDS["balance_below_usage"])
        valid = {"month": "2026-10", "award_id": "rank-1"}
        self.assertEqual(MonthlyRewardClaim(**valid).model_dump(), valid)
        for change in ({"month": "2026-00"}, {"month": "2026-13"}, {"month": "2026-1"},
                       {"award_id": ""}, {"award_id": "x" * 65}, {"user_id": 1}, {"amount": 5}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                MonthlyRewardClaim(**(valid | change))

    def test_exchange_offers_and_requests_validate_boundaries_and_controls(self):
        offer = {"id": "promo_1-M", "group_id": 1, "validity_days": 3650, "price": "0.000001"}
        settings = SubscriptionExchangeSettings(offers=[offer])
        self.assertFalse(settings.enabled)
        self.assertTrue(settings.offers[0].enabled)
        self.assertEqual(settings.offers[0].price, Decimal("0.000001"))
        for change in ({"id": ""}, {"id": "bad!"}, {"group_id": 0}, {"group_id": 2**63},
                       {"price": "0.0000001"}, {"price": 0}, {"price": 1000001}, {"validity_days": 3651},
                       {"title": "\nname"}, {"description": "bad\x85data"}, {"unknown": 1}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                SubscriptionOfferInput(**(offer | change))
        with self.assertRaises(ValidationError):
            SubscriptionExchangeSettings(offers=[offer] * 33)
        with self.assertRaises(ValidationError):
            SubscriptionExchangeQuoteRequest(offer_id="")
        with self.assertRaises(ValidationError):
            SubscriptionExchangeRedeemRequest(quote_token="x" * 15)
        self.assertFalse(SubscriptionExchangeRedeemRequest(quote_token="x" * 16).confirm_reset)
        with self.assertRaises(ValidationError):
            SubscriptionExchangeReconcileRequest(action="retry_grant", note="note\t")
        with self.assertRaises(ValidationError):
            SubscriptionExchangeReconcileRequest(action="invalid")


class FakeAutomationUpstream:
    base_url = "https://sub2api.example.test"

    def __init__(self):
        self.users = {uid: {"id": uid, "status": "active", "role": "user"} for uid in (1, 2, 3, 4, 99)}
        self.users[99]["role"] = "admin"
        self.spending = [{"user_id": uid, "actual_cost": cost, "tokens": 100} for uid, cost in ((1, 40), (2, 30), (3, 20), (4, 10))]
        self.credit_writes = []
        self.balances = {}
        self.spending_calls = []
        self.reads = {}
        self.before_user_read = None
        self.credit_error = None
        # The native users-usage endpoint already totals wallet and subscription charges.
        for uid, balance in ((1, 1.0), (2, 0.0), (3, 10.0), (4, 5.0), (99, 0.0)):
            self.users[uid]["balance"] = balance
            self.users[uid]["email"] = f"user{uid}@example.test"
        self.users[5] = {"id": 5, "status": "disabled", "role": "user", "balance": 0.0, "email": "off@example.test"}
        self.today = {1: 3, 2: 0, 3: 2, 4: 0, 5: 9, 99: 50}
        self.usage_calls = []
        self.zone = "Asia/Shanghai"

    async def get_group(self, group_id):
        return {"id": group_id, "status": "active", "subscription_type": "subscription"}

    async def get_user(self, user_id):
        self.reads[user_id] = self.reads.get(user_id, 0) + 1
        if self.before_user_read:
            self.before_user_read(user_id, self.reads[user_id])
        return deepcopy(self.users[user_id])

    async def list_users(self):
        return [deepcopy(user) for user in self.users.values()]

    async def server_timezone(self):
        return self.zone

    async def users_today_usage(self, user_ids):
        self.usage_calls.append(user_ids)
        return {uid: Decimal(str(self.today[uid])) for uid in user_ids}

    async def monthly_spending(self, start, end, timezone_name, include_admins=False):
        self.spending_calls.append((start, end, timezone_name, include_admins))
        return deepcopy(self.spending)

    async def add_balance(self, user_id, amount, idempotency_key, note=None):
        self.credit_writes.append((user_id, amount, idempotency_key, note))
        self.balances[user_id] = self.balances.get(user_id, 0) + amount
        if self.credit_error:
            raise self.credit_error


class AutomationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "helper.db")
        self.store = Store(self.path)
        self.upstream = FakeAutomationUpstream()
        self.engine = AutomationEngine(self.store, self.upstream)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def legacy_multiplier(self, **changes):
        # Rows of the retired near-expiry multiplier type still exist in deployed
        # databases. They must be completely inert: no execution, no deactivation.
        return {"id": 1, "name": "Near expiry", "type": "subscription_multiplier", "enabled": True, "group_id": 5, "expires_within_days": 2, "remaining_fraction_gt": .5, "quota_period": "month", "multiplier": .5, "scope": "user_group", "restore_on_exit": True} | changes

    def rewards(self, **changes):
        return {"id": 2, "name": "Monthly reward", "type": "monthly_rewards", "enabled": True, "enabled_at": "2026-10-01T00:00:00Z", "timezone": "Asia/Shanghai", "mode": "automatic", "rewards": [{"rank": 1, "amount": "30.50"}, {"rank": 2, "amount": "20"}, {"rank": 3, "amount": "10"}]} | changes

    async def test_previews_never_mutate_upstream_or_persistent_state(self):
        reward_plan = await self.engine.preview(self.rewards(), NOW)
        self.assertEqual(len(reward_plan["actions"]), 3)
        self.assertEqual(self.store.ledger_list("automation:"), {})
        self.assertEqual(self.store.audits(), [])
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_disabled_rules_never_execute_even_with_manual_flag(self):
        await self.engine.run(self.rewards(enabled=False), NOW, manual=True)
        self.assertEqual(self.upstream.credit_writes, [])
        self.assertEqual(self.store.ledger_list("automation:"), {})

    async def test_legacy_multiplier_rows_are_inert_in_tick_preview_and_run(self):
        saved = self.store.create("automations", self.legacy_multiplier())
        results = await self.engine.tick(NOW)
        self.assertEqual(results, [])
        self.assertIsNone(self.store.get("automations", saved["id"]).get("last_run_at"))
        for call in (self.engine.preview, self.engine.run):
            with self.subTest(call=call.__name__):
                with self.assertRaises(ValueError):
                    await call(saved, NOW)
        self.assertEqual(self.store.ledger_list("automation:"), {})
        self.assertEqual(self.store.audits(), [])

    async def test_tick_still_updates_disabled_monthly_rules_last_run(self):
        saved = self.store.create("automations", self.rewards(enabled=False))
        results = await self.engine.tick(NOW)
        self.assertEqual(len(results), 1)
        self.assertEqual(self.store.get("automations", saved["id"])["last_run_at"], NOW.isoformat())
        self.assertEqual(self.upstream.credit_writes, [])

    def balance_rule(self, **changes):
        return {"id": 3, "name": "余额标色", "type": "balance_below_usage", "enabled": True, "color": "green", "timezone": "Asia/Shanghai"} | changes

    async def test_balance_rule_counts_wallet_mixed_and_subscription_only_usage_once(self):
        rule = self.store.create("automations", self.balance_rule())
        for uid, (wallet, subscription) in enumerate([('253.4660', '0'), ('153.4660', '100'), ('0', '253.4660'),
                                                      ('78.28', '100')], 1):
            self.upstream.users[uid]["balance"] = 178.28
            self.upstream.today[uid] = Decimal(wallet) + Decimal(subscription)
        report = await self.engine.preview(rule, NOW)
        self.assertEqual([(a["user_id"], a["balance"], a["spent"]) for a in report["actions"]],
                         [(uid, "178.28", "253.466") for uid in (1, 2, 3)])
        self.assertEqual(report["actions"][0]["email"], "user1@example.test")
        self.assertEqual(self.upstream.usage_calls, [[1, 2, 3, 4]], "not admins or disabled users")
        self.assertIsNone(self.store.get_setting("user_flags"), "a preview never persists")
        self.assertFalse(report["truncated"])
        result = await self.engine.run(rule, NOW, manual=True)
        self.assertEqual(result["actions"], report["actions"])
        flags = self.store.balance_flags(scope=self.upstream.base_url, now=NOW)
        self.assertEqual({uid: row['tone'] for uid, row in flags.items()}, {1: 'green', 2: 'green', 3: 'green'})
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_balance_rule_uses_server_timezone_even_for_existing_rules(self):
        late = datetime(2026, 12, 10, 20, 0, tzinfo=timezone.utc)
        rule = self.store.create('automations', self.balance_rule(timezone='America/Los_Angeles'))
        await self.engine.run(rule, late)
        first = self.store.get_setting('user_flags')
        self.assertEqual((first['day'], first['timezone']), ('2026-12-11', 'Asia/Shanghai'))
        self.assertIn(1, self.store.balance_flags(scope=self.upstream.base_url, now=late))
        self.upstream.zone = 'Europe/Paris'
        await self.engine.run(rule, late)
        second = self.store.get_setting('user_flags')
        self.assertEqual((second['day'], second['timezone']), ('2026-12-10', 'Europe/Paris'))
        self.assertNotEqual(first['episodes'], second['episodes'])
        self.assertEqual(self.store.get('automations', rule['id'])['timezone'], 'America/Los_Angeles')

    async def test_balance_rule_run_persists_flags_and_tick_refreshes_only_every_five_minutes(self):
        saved = self.store.create("automations", self.balance_rule(id=None) | {"name": "余额标色"})
        first = await self.engine.tick(NOW)
        self.assertEqual([r["executed"] for r in first], [1])
        flags = self.store.get_setting("user_flags")
        self.assertEqual((flags["rule_id"], flags["site"], flags["day"], flags["timezone"]), (saved["id"], "https://sub2api.example.test", "2026-11-01", "Asia/Shanghai"))
        self.assertEqual({k: v for k, v in flags["users"]["1"].items() if k != "episode"}, {"balance": "1", "spent": "3"})
        first_episode = flags["users"]["1"]["episode"]
        reads = len(self.upstream.usage_calls)
        self.assertEqual(await self.engine.tick(NOW + timedelta(seconds=290)), [], "not due yet")
        self.assertEqual(len(self.upstream.usage_calls), reads)
        self.upstream.users[1]["balance"] = 50.0
        again = await self.engine.tick(NOW + timedelta(seconds=301))
        self.assertEqual([r["executed"] for r in again], [0])
        self.assertEqual(self.store.get_setting("user_flags")["users"], {})
        self.assertEqual(self.store.get_setting("user_flags")["episodes"], {}, "confirmed recovery ends the episode")
        self.upstream.users[1]["balance"] = 1.0
        await self.engine.tick(NOW + timedelta(seconds=700))
        self.assertNotEqual(self.store.get_setting("user_flags")["users"]["1"]["episode"], first_episode)
        self.store.update("automations", saved["id"], {"enabled": False})
        reads = len(self.upstream.usage_calls)
        self.assertEqual(await self.engine.tick(NOW + timedelta(hours=1)), [])
        self.assertEqual(len(self.upstream.usage_calls), reads, "a disabled rule costs no upstream reads")

    async def test_balance_scan_keeps_exact_amounts_beyond_top_200(self):
        self.upstream.users = {uid: dict(self.upstream.users[1], id=uid, balance=300) for uid in range(1, 202)}
        self.upstream.today = dict.fromkeys(self.upstream.users, 299)
        self.upstream.users[201]['balance'] = 178.28
        self.upstream.today[201] = Decimal('178.280000001')
        rule = self.store.create('automations', self.balance_rule())
        report = await self.engine.run(rule, NOW)
        self.assertFalse(report['truncated'])
        self.assertEqual(report['executed'], 1)
        flags = self.store.balance_flags(scope=self.upstream.base_url, now=NOW)
        self.assertEqual((flags[201]['balance'], flags[201]['spent']), ('178.28', '178.280000001'))
        self.assertEqual(flags[201]['label'], '余额 $178.28 低于今日总消耗（含订阅） $178.280000001')
        self.upstream.today[201] = 0
        self.upstream.users[201]['balance'] = -1
        self.assertEqual((await self.engine.run(rule, NOW))['executed'], 0, 'usage must be positive')

    async def test_balance_upgrade_refreshes_immediately_and_preserves_existing_dismissal(self):
        rule = self.store.create('automations', self.balance_rule(last_run_at=NOW.isoformat()))
        scope = dict(site=self.upstream.base_url, rule_id=rule['id'], day='2026-11-01', timezone='Asia/Shanghai')
        old = dict(scope, computed_at=NOW.isoformat(), episodes={'1': 'existing'},
                   users={'1': {'balance': '1', 'spent': '2', 'episode': 'existing'}})
        self.store.set_setting('user_flags', old)
        self.assertEqual(self.store.balance_flags(scope=scope['site'], now=NOW), {}, 'never show wallet-only figures')
        self.store.set_setting('balance_dismissals', dict(scope, users={'1': 'existing'}))
        self.upstream.today[2] = 5  # subscription only; zero wallet
        with patch.object(self.upstream, 'users_today_usage', side_effect=UpstreamError('failed batch')):
            failed = await self.engine.tick(NOW)
        self.assertEqual(failed[0]['errors'], ['UpstreamError'])
        self.assertEqual(self.store.get_setting('user_flags'), old)
        self.assertEqual(await AutomationEngine(self.store, self.upstream).tick(NOW + timedelta(seconds=30)), [])
        later = NOW + timedelta(minutes=5)
        self.assertEqual((await self.engine.tick(later))[0]['executed'], 2)
        snapshot = self.store.get_setting('user_flags')
        self.assertEqual(snapshot['basis'], BALANCE_USAGE_BASIS)
        self.assertEqual(snapshot['users']['1']['spent'], '3')
        self.assertEqual(snapshot['episodes']['1'], 'existing')
        self.assertEqual(set(self.store.balance_flags(scope=scope['site'], now=later)), {2})

    async def test_balance_upgrade_checks_legacy_instant_in_the_server_day(self):
        rule = self.store.create('automations', self.balance_rule(timezone='UTC'))
        self.upstream.zone = 'Etc/UTC'
        # An old scan before server midnight may already have tomorrow's local date.
        for zone, stamp, local_day, dismissed in [
            ('UTC', NOW, '2026-11-01', True),
            ('America/New_York', NOW, '2026-10-31', True),
            ('Asia/Shanghai', NOW - timedelta(minutes=1), '2026-11-01', False),
            ('UTC', NOW, '2026-10-31', False),
        ]:
            with self.subTest(zone=zone, stamp=stamp):
                scope = dict(site=self.upstream.base_url, rule_id=rule['id'], day=local_day, timezone=zone)
                self.store.set_setting('user_flags', dict(scope, computed_at=stamp.isoformat(), episodes={'1': 'old'}))
                self.store.set_setting('balance_dismissals', dict(scope, users={'1': 'old'}))
                await self.engine.run(rule, NOW)
                self.assertEqual(1 not in self.store.balance_flags(scope=scope['site'], now=NOW), dismissed)
                self.assertEqual(self.store.get_setting('balance_dismissals')['timezone'], self.upstream.zone)
                self.assertEqual(self.store.get_setting('user_flags')['users']['1']['spent'], '3')

    async def test_balance_incomplete_read_or_midnight_preserves_last_complete_snapshot(self):
        rule = self.store.create('automations', self.balance_rule())
        await self.engine.run(rule, NOW)
        before = self.store.get_setting('user_flags')
        midnight = datetime(2026, 11, 1, 16, tzinfo=timezone.utc)
        with patch('helper.automation._now', side_effect=[midnight - timedelta(seconds=1), midnight]):
            with self.assertRaises(UpstreamError):
                await self.engine.run(rule)
        for field in ('balance', 'role', 'status'):
            with self.subTest(field=field), patch.dict(self.upstream.users[3], {field: None}):
                with self.assertRaises(UpstreamError):
                    await self.engine.run(rule, NOW)
        self.assertEqual(self.store.get_setting('user_flags'), before)
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_balance_rule_manual_run_requires_an_enabled_rule_and_persists(self):
        disabled = await self.engine.run(self.balance_rule(enabled=False), NOW, manual=True)
        self.assertEqual(disabled["executed"], 0)
        self.assertIsNone(self.store.get_setting("user_flags"))
        rule = self.store.create("automations", self.balance_rule(id=None))
        result = await self.engine.run(rule, NOW, manual=True)
        self.assertEqual(result["executed"], 1)
        self.assertIn("1", self.store.get_setting("user_flags")["users"])

    async def assert_claim_error(self, code, uid, award_id, now=NOW, month="2026-10"):
        with self.assertRaises(ClaimError) as caught:
            await self.engine.claim_reward(uid, month, award_id, now)
        self.assertEqual(caught.exception.status_code, code, caught.exception.detail)
        return caught.exception.detail

    async def test_rewards_use_previous_full_month_and_positive_actual_spend(self):
        self.upstream.spending += [{"user_id": 99, "actual_cost": 999, "tokens": 999}, {"user_id": 4, "actual_cost": 0, "tokens": 0}]
        # Duplicate IDs are rejected, so remove the prior fourth-place row.
        self.upstream.spending = [row for row in self.upstream.spending if row["user_id"] != 4 or row["actual_cost"] == 0]
        report = await self.engine.run(self.rewards(), NOW)
        self.assertEqual(report["executed"], 3)
        self.assertEqual(self.upstream.spending_calls, [("2026-10-01", "2026-10-31", "Asia/Shanghai", True)])
        self.assertEqual(self.upstream.credit_writes, [])
        self.assertIs(report["snapshot"]["ranking_admins"], True)
        self.assertEqual(report["snapshot"]["claim_ttl_days"], 7)
        self.assertEqual(report["snapshot"]["settled_at"], NOW.isoformat())
        self.assertEqual(report["snapshot"]["claim_expires_at"], (NOW + timedelta(days=7)).isoformat())
        for rank, (award, uid) in enumerate(zip(report["actions"], (99, 1, 2), strict=True), 1):
            self.assertEqual((award["user_id"], award["status"], award["award_type"], award["award_id"]),
                             (uid, "unclaimed", "rank", f"rank-{rank}"))
            self.assertEqual(award["claim_expires_at"], report["snapshot"]["claim_expires_at"])
            key = "helper-monthly-" + hashlib.sha256(f"{report['ledger_key']}:{uid}".encode()).hexdigest()
            self.assertEqual(award["idempotency_key"], key)
            result = await self.engine.claim_reward(uid, "2026-10", award["award_id"], NOW)
            self.assertTrue(result["ok"])
            self.assertEqual(self.upstream.credit_writes[-1][2:], (key, award["note"]))
            self.assertEqual(await self.assert_claim_error(409, uid, award["award_id"]), "该奖励已领取，无需重复操作")
        self.assertEqual([(uid, amount) for uid, amount, _, _ in self.upstream.credit_writes], [(99, 30.5), (1, 20), (2, 10)])

    async def test_rewards_opt_out_blocks_admin_even_if_adapter_returns_one(self):
        self.store.set_setting("modules", {"ranking_admins": False})
        self.upstream.spending = [{"user_id": 99, "actual_cost": 999}]
        report = await self.engine.run(self.rewards(), NOW)
        self.assertIs(self.upstream.spending_calls[0][-1], False)
        self.assertIs(report["snapshot"]["ranking_admins"], False)
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_untouched_admin_credit_uses_frozen_switch_after_restart(self):
        self.upstream.spending.append({"user_id": 99, "actual_cost": 35})  # rank two
        await self.engine.run(self.rewards(), NOW)
        self.store.set_setting("modules", {"ranking_admins": False})
        self.engine = AutomationEngine(self.store, self.upstream)
        await self.engine.claim_reward(99, "2026-10", "rank-2", NOW)
        report = await self.engine.run(self.rewards(), NOW)
        self.assertEqual([a["status"] for a in report["actions"]], ["unclaimed", "done", "unclaimed"])
        self.assertEqual(self.upstream.balances, {99: 20})
        self.assertEqual(len(self.upstream.spending_calls), 1)

    async def test_legacy_snapshot_does_not_credit_admin(self):
        self.store.ledger_set(self.engine._reward_key("2026-10"), {
            "start_date": "2026-10-01", "end_date": "2026-10-31", "actions": [
                {"user_id": 99, "rank": 1, "amount": "30", "status": "ready", "idempotency_key": "legacy-credit"}]})
        report = await self.engine.run(self.rewards(), NOW)
        self.assertEqual(report["actions"][0]["status"], "skipped")
        self.assertEqual((self.upstream.spending_calls, self.upstream.credit_writes), ([], []))

    async def test_frozen_admin_losing_eligibility_is_not_replaced(self):
        self.upstream.spending.append({"user_id": 99, "actual_cost": 999})
        for month, changes in ((11, {"status": "disabled"}), (12, {"role": None})):
            with self.subTest(changes=changes):
                self.upstream.users[99].update(status="active", role="admin")
                self.upstream.reads.clear()
                self.upstream.credit_writes.clear()
                def change_after_snapshot(uid, count):
                    if uid == 99 and count == 1:
                        self.upstream.users[uid].update(changes)
                self.upstream.before_user_read = change_after_snapshot
                report = await self.engine.run(self.rewards(), NOW.replace(month=month))
                self.assertEqual([(a["user_id"], a["status"]) for a in report["actions"]],
                                 [(99, "skipped"), (1, "unclaimed"), (2, "unclaimed")])
                self.assertEqual(self.upstream.credit_writes, [])

    async def test_monthly_activation_after_boundary_and_missing_enabled_at_do_not_backfill(self):
        for activation in (None, "2026-11-01T00:00:00Z"):
            report = await self.engine.run(self.rewards(enabled_at=activation), NOW)
            self.assertEqual(report["executed"], 0)
        self.assertEqual(self.upstream.spending_calls, [])
        self.assertEqual(self.store.ledger_list("automation:"), {})

    async def test_approval_requires_manual_run_and_manual_can_settle_last_month(self):
        rule = self.rewards(mode="approval", enabled_at=NOW.isoformat())
        self.assertEqual((await self.engine.run(rule, NOW))["executed"], 0)
        self.assertEqual((await self.engine.run(rule, NOW, manual=True))["executed"], 3)

    async def test_global_month_snapshot_prevents_cloned_rule_double_credits_after_restart(self):
        first = await self.engine.run(self.rewards(), NOW)
        await self.engine.claim_reward(1, "2026-10", "rank-1", NOW)
        self.store.close()
        self.store = Store(self.path)
        self.engine = AutomationEngine(self.store, self.upstream)
        self.upstream.spending.reverse()
        clone = self.rewards(id=700, rewards=[{"rank": rank, "amount": "999"} for rank in (1, 2, 3)])
        report = await self.engine.run(clone, NOW + timedelta(days=1))
        self.assertEqual(report["executed"], 0)
        self.assertEqual(report["snapshot"]["claim_expires_at"], first["snapshot"]["claim_expires_at"])
        self.assertEqual([a["amount"] for a in report["actions"]], ["30.50", "20", "10"])
        await self.assert_claim_error(409, 1, "rank-1")
        await self.engine.claim_reward(2, "2026-10", "rank-2", NOW + timedelta(days=1))
        self.assertEqual(self.upstream.balances, {1: 30.5, 2: 20})
        self.assertEqual(len(self.upstream.spending_calls), 1)

    async def test_reward_notes_match_the_preview_frozen_snapshot_and_credit(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        rule = self.rewards(rewards=[{"rank": rank, "amount": amount} for rank, amount in
                                     enumerate(("30.50", "12.345", "0.004"), 1)])
        expected = ["2026年11月 月度消耗第 1 名，奖励 $30.50", "2026年11月 月度消耗第 2 名，奖励 $12.345",
                    "2026年11月 月度消耗第 3 名，奖励 $0.004"]
        plan = await self.engine.preview(rule, now)
        self.assertEqual([a["note"] for a in plan["actions"]], expected)
        await self.engine.run(rule, now)
        frozen = self.store.ledger_get(plan["ledger_key"])
        self.assertEqual([a["note"] for a in frozen["actions"]], expected)
        self.assertEqual(self.upstream.credit_writes, [])
        await self.engine.run(self.rewards(), now)
        for award in frozen["actions"]:
            await self.engine.claim_reward(award["user_id"], frozen["month"], award["award_id"], now)
        self.assertEqual([row[3] for row in self.upstream.credit_writes], expected)

    async def test_legacy_reward_snapshot_preserves_original_credit_payload(self):
        plan = await self.engine.preview(self.rewards(), NOW)
        snapshot = plan["snapshot"]
        for award in snapshot["actions"]:
            for field in ("note", "award_id", "award_type", "tokens"):
                del award[field]
        self.store.ledger_set(plan["ledger_key"], snapshot)
        report = await self.engine.run(self.rewards(), NOW)
        self.assertEqual(report["executed"], 3)
        self.assertEqual(self.upstream.credit_writes, [(a["user_id"], float(a["amount"]), a["idempotency_key"], None)
                                                      for a in snapshot["actions"]])
        self.assertTrue(all("note" not in a for a in report["actions"]))

    async def test_next_calendar_month_has_a_separate_settlement_and_idempotency_keys(self):
        first = await self.engine.run(self.rewards(), NOW)
        first_keys = {award["idempotency_key"] for award in first["actions"]}
        second = await self.engine.run(self.rewards(), datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertEqual(self.upstream.credit_writes, [])
        second_keys = {award["idempotency_key"] for award in second["actions"]}
        self.assertEqual(len(first_keys | second_keys), 6)
        self.assertFalse(first_keys.intersection(second_keys))
        self.assertEqual(self.upstream.spending_calls[-1][:2], ("2026-11-01", "2026-11-30"))

    async def test_every_post_intent_credit_error_requires_review_without_replay(self):
        self.upstream.credit_error = RuntimeError("upstream returned HTTP403 after commit")
        first = await self.engine.run(self.rewards(), NOW)
        self.assertEqual(self.upstream.credit_writes, [])
        for award in first["actions"]:
            detail = await self.assert_claim_error(502, award["user_id"], award["award_id"])
            self.assertNotIn("HTTP403", detail)
        snapshot = self.store.ledger_get(first["ledger_key"])
        self.assertTrue(all(a["status"] == "needs_review" and a["error"] == "RuntimeError" for a in snapshot["actions"]))
        self.upstream.credit_error = None
        await self.assert_claim_error(409, 1, "rank-1")
        second = await AutomationEngine(self.store, self.upstream).run(self.rewards(id=777), NOW, manual=True)
        self.assertEqual(second["executed"], 0)
        self.assertEqual(len(self.upstream.credit_writes), 3)
        self.assertTrue(second["errors"])

    async def test_cancellation_after_credit_leaves_pending_intent_that_is_never_replayed(self):
        await self.engine.run(self.rewards(), NOW)
        self.upstream.credit_error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.engine.claim_reward(1, "2026-10", "rank-1", NOW)
        self.upstream.credit_error = None
        self.engine = AutomationEngine(self.store, self.upstream)
        report = await self.engine.run(self.rewards(), NOW)
        await self.assert_claim_error(409, 1, "rank-1")
        self.assertEqual(len(self.upstream.credit_writes), 1)
        self.assertEqual(self.upstream.balances[1], 30.5)
        self.assertEqual(report["actions"][0]["status"], "pending")
        self.assertTrue(report["errors"])

    async def test_frozen_winner_becoming_disabled_is_skipped_without_replacement(self):
        def disable(user_id, count):
            if user_id == 1 and count >= 1:
                self.upstream.users[1]["status"] = "disabled"
        self.upstream.before_user_read = disable
        report = await self.engine.run(self.rewards(), NOW)
        self.assertEqual(self.upstream.credit_writes, [])
        self.assertEqual([(a["user_id"], a["status"]) for a in report["actions"]],
                         [(1, "skipped"), (2, "unclaimed"), (3, "unclaimed")])
        self.assertEqual(report["executed"], 2)
        await self.assert_claim_error(409, 1, "rank-1")

    async def test_unknown_role_inactive_users_and_wrong_identity_are_excluded(self):
        self.upstream.users[1]["role"] = None
        self.upstream.users[2]["status"] = "disabled"
        self.upstream.users[3]["id"] = 999
        plan = await self.engine.preview(self.rewards(), NOW)
        self.assertEqual([a["user_id"] for a in plan["actions"]], [4])

    async def test_duplicate_or_malformed_spending_aborts_without_snapshot_or_credits(self):
        original = deepcopy(self.upstream.spending)
        for bad in (original + [original[0]], [{"user_id": None, "actual_cost": 10}], [{"user_id": 1, "actual_cost": float("inf")}], [{"user_id": 1, "actual_cost": -10}]):
            self.upstream.spending = bad
            with self.assertRaises(ValueError):
                await self.engine.run(self.rewards(), NOW)
            self.assertEqual(self.store.ledger_list("automation:"), {})
            self.assertEqual(self.upstream.credit_writes, [])

    async def test_zero_rewards_do_not_consume_global_settlement(self):
        report = await self.engine.run(self.rewards(rewards=[{"rank": n, "amount": 0} for n in (1, 2, 3)]), NOW)
        self.assertEqual(report["executed"], 0)
        self.assertEqual(self.store.ledger_list("automation:"), {})
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_zero_first_reward_does_not_promote_other_winners(self):
        rule = self.rewards(rewards=[{"rank": 1, "amount": 0}, {"rank": 2, "amount": 20}, {"rank": 3, "amount": 10}])
        report = await self.engine.run(rule, NOW)
        self.assertEqual(report["executed"], 2)
        self.assertEqual(self.upstream.credit_writes, [])
        self.assertEqual([(a["user_id"], a["rank"]) for a in report["actions"] if a["status"] == "unclaimed"],
                         [(2, 2), (3, 3)])

    async def test_ties_follow_actual_cost_then_tokens_then_user_id(self):
        self.upstream.spending = [{"user_id": uid, "actual_cost": 10, "tokens": tokens} for uid, tokens in ((3, 90), (2, 100), (1, 100))]
        plan = await self.engine.preview(self.rewards(), NOW)
        self.assertEqual([a["user_id"] for a in plan["actions"]], [1, 2, 3])

    def test_economical_selection_is_exact_then_more_tokens_then_lower_user_id(self):
        billion = ECONOMICAL_MIN_TOKENS
        self.assertEqual(billion, 1_000_000_000)
        self.assertEqual(unit_price_per_million(Decimal("10"), billion), Decimal("0.01"))
        self.assertEqual(unit_price_text(Decimal("0.023"), billion), "0.000023")
        self.assertIsNone(pick_economical_winner([(Decimal(0), billion, 1), (Decimal(1), billion - 1, 2)]))
        tied = [(Decimal("10"), billion, 1), (Decimal("20"), 2 * billion, 3), (Decimal("20"), 2 * billion, 2)]
        self.assertEqual(pick_economical_winner(tied), tied[2])
        # Rounding either prices or cross-products to 28 places would incorrectly pick user 2.
        cheaper = (Decimal("9.99999999999999999999999999999"), billion, 4)
        self.assertEqual(pick_economical_winner(tied + [cheaper]), cheaper)

    async def test_economical_is_opt_in_for_stored_rules_and_can_reward_outside_top_three(self):
        self.upstream.spending[3]["tokens"] = ECONOMICAL_MIN_TOKENS
        self.upstream.spending.extend([{"user_id": 99, "actual_cost": 0, "tokens": ECONOMICAL_MIN_TOKENS},
                                       {"user_id": 5, "actual_cost": 1, "tokens": 2 * ECONOMICAL_MIN_TOKENS}])
        for rule in (self.rewards(), self.rewards(economical_enabled=False), self.rewards(economical_enabled=1)):
            self.assertFalse(rule_economical_enabled(rule))
            self.assertEqual(len((await self.engine.preview(rule, NOW))["actions"]), 3)
        report = await self.engine.run(self.rewards(economical_enabled=True), NOW)
        self.assertEqual(report["executed"], 4)
        award = report["actions"][-1]
        self.assertEqual((award["award_id"], award["award_type"], award["user_id"], award["rank"]),
                         ("economical", "economical", 4, None))
        self.assertEqual((award["amount"], award["tokens"], award["actual_cost"], award["unit_price"]),
                         ("10", ECONOMICAL_MIN_TOKENS, "10", "0.0100"))
        self.assertNotIn("choice_group", award)
        note = "2026年10月 最省用户奖励（单价 $0.0100/1M），奖励 $10.00"
        self.assertEqual(award["note"], note)
        key = "helper-monthly-" + hashlib.sha256(f"{report['ledger_key']}:economical:4".encode()).hexdigest()
        self.assertEqual(self.upstream.credit_writes, [])
        self.upstream.spending.clear()
        await self.engine.claim_reward(4, "2026-10", "economical", NOW)
        self.assertEqual(self.upstream.credit_writes, [(4, 10, key, note)])

    async def test_economical_threshold_and_zero_rank_amounts(self):
        rule = self.rewards(economical_enabled=True)
        self.upstream.spending[0]["tokens"] = ECONOMICAL_MIN_TOKENS - 1
        self.assertEqual(len((await self.engine.preview(rule, NOW))["actions"]), 3)
        self.upstream.spending[0]["tokens"] += 1
        rule["rewards"][2]["amount"] = 0
        self.assertEqual(len((await self.engine.preview(rule, NOW))["actions"]), 3)
        rule["rewards"][2]["amount"] = "5.25"
        rule["rewards"][0]["amount"] = 0
        first, _, _, eco = (await self.engine.run(rule, NOW))["actions"]
        self.assertEqual((first["status"], eco["status"], eco["amount"]), ("skipped", "unclaimed", "5.25"))
        for award in (first, eco):
            self.assertNotIn("choice_group", award)
            self.assertFalse(award.get("dual_honor"))
        claim, = self.engine.pending_claims_for_user(1, NOW)
        self.assertEqual(claim["award_id"], "economical")

    async def test_dual_honor_claim_closes_other_choice_before_credit(self):
        self.upstream.spending[1]["tokens"] = ECONOMICAL_MIN_TOKENS
        report = await self.engine.run(self.rewards(economical_enabled=True), NOW)
        self.assertEqual(self.upstream.reads[2], 1, "one eligibility recheck for both awards")
        self.assertEqual(self.upstream.credit_writes, [])
        claims = self.engine.pending_claims_for_user(2, NOW)
        self.assertEqual([a["award_id"] for a in claims], ["rank-2", "economical"])
        self.assertEqual([a["amount"] for a in claims], ["20.00", "10.00"])
        for claim in claims:
            self.assertEqual(set(claim), {"month", "award_id", "award_type", "rank", "amount", "actual_cost", "tokens",
                                         "unit_price", "dual_honor", "choice_group", "settled_at", "claim_expires_at", "note"})
            self.assertTrue(claim["dual_honor"])
            self.assertEqual(claim["choice_group"], "month:2026-10")
        self.assertEqual(self.engine.pending_claims_for_user(4, NOW), [])
        credit = self.upstream.add_balance
        async def observe_intent(*args, **kwargs):
            frozen = self.store.ledger_get(report["ledger_key"])
            observed.extend((a["award_id"], a["status"]) for a in frozen["actions"] if a["user_id"] == 2)
            await credit(*args, **kwargs)

        observed = []
        with patch.object(self.upstream, "add_balance", observe_intent):
            result = await self.engine.claim_reward(2, "2026-10", "rank-2", NOW)
        self.assertEqual(observed, [("rank-2", "pending"), ("economical", "forfeited")])
        self.assertEqual(result, {"ok": True, "month": "2026-10", "award_id": "rank-2", "award_type": "rank",
                                  "rank": 2, "amount": "20.00", "claimed_at": NOW.isoformat(), "dual_honor": True,
                                  "forfeited_award_id": "economical"})
        self.assertEqual(self.engine.pending_claims_for_user(2, NOW), [])
        self.assertEqual(await self.assert_claim_error(409, 2, "economical"), "双料获奖仅可二选一，您已领取另一项奖励")
        self.assertEqual(self.upstream.balances, {2: 20})

    async def test_uncertain_economical_claim_never_releases_or_replays_either_award(self):
        self.upstream.spending[0]["tokens"] = ECONOMICAL_MIN_TOKENS
        report = await self.engine.run(self.rewards(economical_enabled=True), NOW)
        self.upstream.credit_error = RuntimeError("post-commit failure")
        await self.assert_claim_error(502, 1, "economical")
        self.upstream.credit_error = None
        self.engine = AutomationEngine(self.store, self.upstream)
        await self.assert_claim_error(409, 1, "rank-1")
        await self.assert_claim_error(409, 1, "economical")
        self.assertEqual(self.engine.expire_unclaimed_rewards(NOW + timedelta(days=7)), 2)
        first, _, _, eco = self.store.ledger_get(report["ledger_key"])["actions"]
        self.assertEqual((first["status"], first["forfeited_at"], eco["status"]),
                         ("forfeited", NOW.isoformat(), "needs_review"))
        self.assertEqual(self.upstream.balances, {1: 10})
        event, = [a for a in self.store.audits() if a["action"] == "automation.reward.claim"]
        self.assertEqual(event["status"], "error")
        self.assertNotIn("post-commit failure", event["detail"])

    async def test_choice_group_rejects_claim_if_sibling_has_intent_or_credit(self):
        self.upstream.spending[2]["tokens"] = ECONOMICAL_MIN_TOKENS
        report = await self.engine.run(self.rewards(economical_enabled=True), NOW)
        for status in ("done", "needs_review", "pending"):
            with self.subTest(status=status):
                report["snapshot"]["actions"][2]["status"] = status
                self.store.ledger_set(report["ledger_key"], report["snapshot"])
                await self.assert_claim_error(409, 3, "economical")
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_claim_checks_ownership_and_eligibility_and_skips_both_choices(self):
        self.upstream.spending[0]["tokens"] = ECONOMICAL_MIN_TOKENS
        report = await self.engine.run(self.rewards(economical_enabled=True), NOW)
        await self.assert_claim_error(404, 2, "rank-1")
        await self.assert_claim_error(404, 2, "economical")
        await self.assert_claim_error(404, 1, "not-an-award")
        await self.assert_claim_error(404, 1, "rank-1", month="2026-09")
        await self.assert_claim_error(422, 1, "rank-1", month="2026-13")
        self.upstream.users[1]["status"] = "disabled"
        self.assertEqual(await self.assert_claim_error(403, 1, "rank-1"), "当前账号已不满足领奖资格")
        self.upstream.users[1]["status"] = "active"
        await self.assert_claim_error(409, 1, "economical")
        snapshot = self.store.ledger_get(report["ledger_key"])
        self.assertEqual([a["status"] for a in snapshot["actions"]], ["skipped", "unclaimed", "unclaimed", "skipped"])
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_eligibility_read_failures_do_not_freeze_or_consume_claim(self):
        def fail_recheck(uid, count):
            if uid == 3 and count == 1:
                raise UpstreamError("unavailable")

        self.upstream.before_user_read = fail_recheck
        failed = await self.engine.run(self.rewards(), NOW)
        self.assertTrue(failed["errors"])
        self.assertEqual(failed["executed"], 0)
        self.assertIsNone(self.store.ledger_get(failed["ledger_key"]))
        settled = await self.engine.run(self.rewards(), NOW)
        with patch.object(self.upstream, "get_user", side_effect=UpstreamError("unavailable")):
            await self.assert_claim_error(502, 1, "rank-1")
        self.assertEqual(self.store.ledger_get(settled["ledger_key"]), settled["snapshot"])
        self.assertEqual(self.upstream.credit_writes, [])
        await self.engine.claim_reward(1, "2026-10", "rank-1", NOW)
        self.assertEqual(self.upstream.balances, {1: 30.5})

    async def test_seven_day_claim_deadline_is_exclusive_and_does_not_reset_on_run(self):
        self.assertEqual(CLAIM_TTL_DAYS, 7)
        settled = NOW + timedelta(days=10)
        deadline = settled + timedelta(days=7)
        rule = self.rewards(mode="approval")
        report = await self.engine.run(rule, settled, manual=True)
        self.assertEqual(report["snapshot"]["claim_expires_at"], deadline.isoformat())
        before = deadline - timedelta(microseconds=1)
        self.assertEqual(self.engine.expire_unclaimed_rewards(before), 0)
        await self.engine.claim_reward(1, "2026-10", "rank-1", before)
        await self.assert_claim_error(410, 2, "rank-2", deadline)
        await self.assert_claim_error(410, 3, "rank-3", deadline + timedelta(days=1))
        await self.assert_claim_error(404, 1, "rank-2", deadline)
        self.assertEqual(self.engine.expire_unclaimed_rewards(deadline), 0)
        report = await self.engine.run(rule, deadline, manual=True)
        self.assertEqual([a["status"] for a in report["actions"]], ["done", "expired", "expired"])
        self.assertEqual(report["actions"][1]["expired_at"], deadline.isoformat())
        self.assertEqual(self.engine.pending_claims_for_user(2, deadline), [])
        events = [a for a in self.store.audits() if a["action"] == "automation.reward.expired"]
        self.assertCountEqual([a["target"] for a in events], ["2", "3"])
        self.assertEqual(self.upstream.balances, {1: 30.5})

    async def test_expiration_is_instance_scoped_and_scheduler_runs_it_without_rules(self):
        report = await self.engine.run(self.rewards(), NOW)
        deadline = NOW + timedelta(days=7)
        for site in ("", None, "https://other.example.test"):
            with self.subTest(site=site), patch.object(self.upstream, "base_url", site):
                self.assertEqual(self.engine.expire_unclaimed_rewards(deadline), 0)
                self.assertEqual(self.engine.pending_claims_for_user(1, NOW), [])
                await self.assert_claim_error(404, 1, "rank-1")
        self.assertEqual(self.store.ledger_get(report["ledger_key"]), report["snapshot"])
        scheduler = Engine(self.store, self.upstream, None)
        await scheduler.tick(deadline)
        frozen = self.store.ledger_get(report["ledger_key"])
        self.assertEqual([a["status"] for a in frozen["actions"]], ["expired"] * 3)
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_expiration_failure_does_not_stop_scheduling(self):
        scheduler = Engine(self.store, self.upstream, None)
        with (patch.object(scheduler.automation, "expire_unclaimed_rewards", side_effect=RuntimeError),
              patch.object(scheduler, "_schedules") as schedules):
            status = await scheduler.tick(NOW)
        schedules.assert_awaited_once_with(NOW)
        self.assertEqual(status["last_error"], "RuntimeError")

    async def test_pending_claims_sort_newest_first_and_expire_without_settlement_run(self):
        late = datetime(2026, 11, 30, tzinfo=timezone.utc)
        next_month = late + timedelta(days=1)
        self.upstream.spending[0]["tokens"] = ECONOMICAL_MIN_TOKENS
        for stamp in (late, next_month):
            await self.engine.run(self.rewards(economical_enabled=True), stamp, manual=True)
        self.assertEqual([(a["month"], a["award_id"]) for a in self.engine.pending_claims_for_user(1, next_month)],
                         [(month, award) for month in ("2026-11", "2026-10") for award in ("rank-1", "economical")])
        remaining = self.engine.pending_claims_for_user(1, late + timedelta(days=7))
        self.assertEqual([a["month"] for a in remaining], ["2026-11"] * 2)
        report = await self.engine.run(self.rewards(), next_month + timedelta(days=7))
        self.assertEqual([a["status"] for a in report["actions"]], ["expired"] * 4)
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_legacy_frozen_outcomes_are_never_rewritten_or_replayed(self):
        key = self.engine._reward_key("2026-10")
        snapshot = {"month": "2026-10", "start_date": "2026-10-01", "end_date": "2026-10-31",
                    "actions": [{"rank": rank, "user_id": rank, "amount": "10", "status": status}
                                for rank, status in enumerate(("done", "needs_review", "pending"), 1)]}
        self.store.ledger_set(key, snapshot)
        late = NOW + timedelta(days=15)
        self.assertEqual(self.engine.expire_unclaimed_rewards(late), 0)
        self.assertEqual(self.engine.pending_claims_for_user(1, late), [])
        await self.assert_claim_error(404, 1, "rank-1", late)
        report = await self.engine.run(self.rewards(economical_enabled=True), late)
        self.assertEqual(report["executed"], 0)
        self.assertEqual(self.store.ledger_get(key), snapshot)
        self.assertEqual((self.upstream.spending_calls, self.upstream.credit_writes), ([], []))

    def test_calendar_month_handles_shanghai_boundary_year_and_leap_day(self):
        self.assertEqual(settlement_period(datetime(2026, 10, 31, 16, tzinfo=timezone.utc))[:3], ("2026-10", "2026-10-01", "2026-10-31"))
        self.assertEqual(settlement_period(datetime(2026, 12, 31, 16, tzinfo=timezone.utc))[:3], ("2026-12", "2026-12-01", "2026-12-31"))
        self.assertEqual(settlement_period(datetime(2024, 3, 1, tzinfo=timezone.utc))[:3], ("2024-02", "2024-02-01", "2024-02-29"))


if __name__ == "__main__":
    unittest.main()

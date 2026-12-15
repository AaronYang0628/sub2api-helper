import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from helper.automation import AutomationEngine, settlement_period
from helper.store import Store


NOW = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)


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
        # Balance rule: wallet balances, today's total usage per user, and usage split by billing type.
        for uid, balance in ((1, 1.0), (2, 0.0), (3, 10.0), (4, 5.0), (99, 0.0)):
            self.users[uid]["balance"] = balance
            self.users[uid]["email"] = f"user{uid}@example.test"
        self.users[5] = {"id": 5, "status": "disabled", "role": "user", "balance": 0.0, "email": "off@example.test"}
        self.today = [{"user_id": 1, "actual_cost": 3.0}, {"user_id": 2, "actual_cost": 5.0}, {"user_id": 3, "actual_cost": 2.0},
                      {"user_id": 5, "actual_cost": 9.0}, {"user_id": 99, "actual_cost": 50.0}]
        self.spent = {(1, None): 3.0, (1, 0): 3.0, (1, 1): 0.0, (2, None): 5.0, (2, 0): 0.0, (2, 1): 5.0}
        self.breakdown_calls, self.spend_calls = [], []
        self.ignore_billing_filter = False

    async def get_group(self, group_id):
        return {"id": group_id, "status": "active", "subscription_type": "subscription"}

    async def get_user(self, user_id):
        self.reads[user_id] = self.reads.get(user_id, 0) + 1
        if self.before_user_read:
            self.before_user_read(user_id, self.reads[user_id])
        return deepcopy(self.users[user_id])

    async def list_users(self):
        return [deepcopy(user) for user in self.users.values()]

    async def user_breakdown(self, start, end, timezone_name=None):
        self.breakdown_calls.append((start, end, timezone_name))
        return deepcopy(self.today)

    async def day_spend(self, user_id, day, timezone_name, *, billing_type=None):
        self.spend_calls.append((user_id, day, timezone_name, billing_type))
        if self.ignore_billing_filter:
            billing_type = None
        return self.spent[(user_id, billing_type)]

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

    async def test_balance_rule_flags_only_wallet_shortfalls_of_ordinary_active_users(self):
        report = await self.engine.preview(self.balance_rule(), NOW)
        # User 1 spent 3 from a 1.0 wallet. User 2 is a subscriber: 5 of usage, none of it from the wallet.
        self.assertEqual([(a["user_id"], a["balance"], a["spent"]) for a in report["actions"]], [(1, "1", "3")])
        self.assertEqual(report["actions"][0]["email"], "user1@example.test")
        # User 3 is within balance, user 5 is disabled, 99 is an admin: none cost a per-user request.
        asked = {call[0] for call in self.upstream.spend_calls}
        self.assertEqual(asked, {1, 2})
        self.assertEqual(self.upstream.breakdown_calls, [("2026-11-01", "2026-11-01", "Asia/Shanghai")])
        self.assertIsNone(self.store.get_setting("user_flags"), "a preview never persists")
        self.assertFalse(report["truncated"])

    async def test_balance_rule_uses_the_rule_timezone_for_today(self):
        late = datetime(2026, 12, 10, 20, 0, tzinfo=timezone.utc)  # already the 11th in Shanghai
        await self.engine.preview(self.balance_rule(), late)
        await self.engine.preview(self.balance_rule(timezone="America/Los_Angeles"), late)
        self.assertEqual([call[0] for call in self.upstream.breakdown_calls], ["2026-12-11", "2026-12-10"])

    async def test_balance_rule_run_persists_flags_and_tick_refreshes_only_every_five_minutes(self):
        saved = self.store.create("automations", self.balance_rule(id=None) | {"name": "余额标色"})
        first = await self.engine.tick(NOW)
        self.assertEqual([r["executed"] for r in first], [1])
        flags = self.store.get_setting("user_flags")
        self.assertEqual((flags["rule_id"], flags["site"], flags["day"], flags["timezone"]), (saved["id"], "https://sub2api.example.test", "2026-11-01", "Asia/Shanghai"))
        self.assertEqual({k: v for k, v in flags["users"]["1"].items() if k != "episode"}, {"balance": "1", "spent": "3"})
        first_episode = flags["users"]["1"]["episode"]
        reads = len(self.upstream.breakdown_calls)
        self.assertEqual(await self.engine.tick(NOW + timedelta(seconds=290)), [], "not due yet")
        self.assertEqual(len(self.upstream.breakdown_calls), reads)
        self.upstream.users[1]["balance"] = 50.0
        again = await self.engine.tick(NOW + timedelta(seconds=301))
        self.assertEqual([r["executed"] for r in again], [0])
        self.assertEqual(self.store.get_setting("user_flags")["users"], {})
        self.assertEqual(self.store.get_setting("user_flags")["episodes"], {}, "confirmed recovery ends the episode")
        self.upstream.users[1]["balance"] = 1.0
        await self.engine.tick(NOW + timedelta(seconds=700))
        self.assertNotEqual(self.store.get_setting("user_flags")["users"]["1"]["episode"], first_episode)
        self.store.update("automations", saved["id"], {"enabled": False})
        reads = len(self.upstream.breakdown_calls)
        self.assertEqual(await self.engine.tick(NOW + timedelta(hours=1)), [])
        self.assertEqual(len(self.upstream.breakdown_calls), reads, "a disabled rule costs no upstream reads")

    async def test_balance_scan_keeps_exact_amounts_and_judges_only_users_it_saw_when_truncated(self):
        self.upstream.users[1]["balance"] = 1.005
        self.upstream.spent[(1, 0)] = 3.125
        self.upstream.spent[(1, None)] = 3.125
        self.upstream.today = [{"user_id": 1, "actual_cost": 3.125}]
        rule = self.store.create("automations", self.balance_rule(id=None))
        with patch("helper.automation.USER_BREAKDOWN_LIMIT", 1):
            await self.engine.run(rule, NOW)
        flags = self.store.get_setting("user_flags")
        self.assertEqual((flags["users"]["1"]["balance"], flags["users"]["1"]["spent"]), ("1.005", "3.125"))
        self.assertTrue(flags["truncated"])
        episode = flags["episodes"]["1"]
        # User 3 is absent from the truncated list: unjudged, so a carried episode is kept.
        self.store.set_setting("user_flags", flags | {"episodes": flags["episodes"] | {"3": "keep3"}})
        with patch("helper.automation.USER_BREAKDOWN_LIMIT", 1):
            await self.engine.run(rule, NOW)
        again = self.store.get_setting("user_flags")
        self.assertEqual(again["episodes"], {"1": episode, "3": "keep3"})
        await self.engine.run(rule, NOW)
        self.assertNotIn("3", self.store.get_setting("user_flags")["episodes"], "a complete list confirms user 3 is fine")

    async def test_balance_rule_refuses_to_act_when_the_billing_filter_is_ignored(self):
        saved = self.store.create("automations", self.balance_rule(id=None))
        self.upstream.ignore_billing_filter = True
        results = await self.engine.tick(NOW)
        self.assertEqual(results[0]["errors"], ["ValueError"])
        self.assertIsNone(self.store.get_setting("user_flags"), "no flags are written from unreliable numbers")
        self.assertEqual(self.store.get(  "automations", saved["id"])["last_error"], "ValueError")

    async def test_balance_rule_marks_a_possibly_incomplete_daily_list(self):
        with patch("helper.automation.USER_BREAKDOWN_LIMIT", 5):
            report = await self.engine.preview(self.balance_rule(), NOW)
        self.assertTrue(report["truncated"])

    async def test_balance_rule_manual_run_requires_an_enabled_rule_and_persists(self):
        disabled = await self.engine.run(self.balance_rule(enabled=False), NOW, manual=True)
        self.assertEqual(disabled["executed"], 0)
        self.assertIsNone(self.store.get_setting("user_flags"))
        rule = self.store.create("automations", self.balance_rule(id=None))
        result = await self.engine.run(rule, NOW, manual=True)
        self.assertEqual(result["executed"], 1)
        self.assertIn("1", self.store.get_setting("user_flags")["users"])

    async def test_rewards_use_previous_full_month_and_positive_actual_spend(self):
        self.upstream.spending += [{"user_id": 99, "actual_cost": 999, "tokens": 999}, {"user_id": 4, "actual_cost": 0, "tokens": 0}]
        # Duplicate IDs are rejected, so remove the prior fourth-place row.
        self.upstream.spending = [row for row in self.upstream.spending if row["user_id"] != 4 or row["actual_cost"] == 0]
        report = await self.engine.run(self.rewards(), NOW)
        self.assertEqual(report["executed"], 3)
        self.assertEqual(self.upstream.spending_calls, [("2026-10-01", "2026-10-31", "Asia/Shanghai", True)])
        self.assertEqual([(uid, amount) for uid, amount, _, _ in self.upstream.credit_writes], [(99, 30.5), (1, 20), (2, 10)])
        self.assertIs(report["snapshot"]["ranking_admins"], True)

    async def test_rewards_opt_out_blocks_admin_even_if_adapter_returns_one(self):
        self.store.set_setting("modules", {"ranking_admins": False})
        self.upstream.spending = [{"user_id": 99, "actual_cost": 999}]
        report = await self.engine.run(self.rewards(), NOW)
        self.assertIs(self.upstream.spending_calls[0][-1], False)
        self.assertIs(report["snapshot"]["ranking_admins"], False)
        self.assertEqual(self.upstream.credit_writes, [])

    async def test_untouched_admin_credit_uses_frozen_switch_after_restart(self):
        self.upstream.spending.append({"user_id": 99, "actual_cost": 35})  # rank two
        self.upstream.credit_error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.engine.run(self.rewards(), NOW)
        self.store.set_setting("modules", {"ranking_admins": False})
        self.upstream.credit_error = None
        report = await AutomationEngine(self.store, self.upstream).run(self.rewards(), NOW)
        self.assertEqual([a["status"] for a in report["actions"]], ["pending", "done", "done"])
        self.assertEqual(self.upstream.balances, {1: 30.5, 99: 20, 2: 10})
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
                    if uid == 99 and count == 2:
                        self.upstream.users[uid].update(changes)
                self.upstream.before_user_read = change_after_snapshot
                report = await self.engine.run(self.rewards(), NOW.replace(month=month))
                self.assertEqual([(a["user_id"], a["status"]) for a in report["actions"]], [(99, "skipped"), (1, "done"), (2, "done")])
                self.assertEqual([u for u, *_ in self.upstream.credit_writes], [1, 2])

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
        await self.engine.run(self.rewards(), NOW)
        self.store.close()
        self.store = Store(self.path)
        self.engine = AutomationEngine(self.store, self.upstream)
        self.upstream.spending.reverse()
        clone = self.rewards(id=700, rewards=[{"rank": rank, "amount": "999"} for rank in (1, 2, 3)])
        report = await self.engine.run(clone, NOW)
        self.assertEqual(report["executed"], 0)
        self.assertEqual(len(self.upstream.credit_writes), 3)
        self.assertEqual([a["amount"] for a in report["actions"]], ["30.50", "20", "10"])
        self.assertEqual(len(self.upstream.spending_calls), 1)

    async def test_reward_notes_match_the_preview_frozen_snapshot_and_credit(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        rule = self.rewards(rewards=[{"rank": rank, "amount": amount} for rank, amount in
                                     enumerate(("30.50", "12.345", "0.004"), 1)])
        expected = ["2026年11月 月度消耗第 1 名，奖励 $30.50", "2026年11月 月度消耗第 2 名，奖励 $12.345",
                    "2026年11月 月度消耗第 3 名，奖励 $0.004"]
        plan = await self.engine.preview(rule, now)
        self.assertEqual([a["note"] for a in plan["actions"]], expected)
        # Interrupt the first credit: even the untouched winners already have their final notes.
        self.upstream.credit_error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.engine.run(rule, now)
        frozen = self.store.ledger_get(plan["ledger_key"])
        self.assertEqual([a["note"] for a in frozen["actions"]], expected)
        self.upstream.credit_error = None
        await self.engine.run(self.rewards(), now)
        self.assertEqual([row[3] for row in self.upstream.credit_writes], expected)

    async def test_legacy_reward_snapshot_preserves_original_credit_payload(self):
        plan = await self.engine.preview(self.rewards(), NOW)
        snapshot = plan["snapshot"]
        for award in snapshot["actions"]:
            del award["note"]
        self.store.ledger_set(plan["ledger_key"], snapshot)
        report = await self.engine.run(self.rewards(), NOW)
        self.assertEqual(report["executed"], 3)
        self.assertEqual(self.upstream.credit_writes, [(a["user_id"], float(a["amount"]), a["idempotency_key"], None)
                                                      for a in snapshot["actions"]])
        self.assertTrue(all("note" not in a for a in report["actions"]))

    async def test_next_calendar_month_has_a_separate_settlement_and_idempotency_keys(self):
        await self.engine.run(self.rewards(), NOW)
        first_keys = {row[2] for row in self.upstream.credit_writes}
        await self.engine.run(self.rewards(), datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertEqual(len(self.upstream.credit_writes), 6)
        second_keys = {row[2] for row in self.upstream.credit_writes[3:]}
        self.assertFalse(first_keys.intersection(second_keys))
        self.assertEqual(self.upstream.spending_calls[-1][:2], ("2026-11-01", "2026-11-30"))

    async def test_every_post_intent_credit_error_requires_review_without_replay(self):
        self.upstream.credit_error = RuntimeError("upstream returned HTTP403 after commit")
        first = await self.engine.run(self.rewards(), NOW)
        self.assertEqual(len(self.upstream.credit_writes), 3)
        self.assertTrue(first["errors"])
        self.assertTrue(all(a["status"] == "needs_review" for a in first["actions"]))
        self.upstream.credit_error = None
        second = await AutomationEngine(self.store, self.upstream).run(self.rewards(id=777), NOW, manual=True)
        self.assertEqual(second["executed"], 0)
        self.assertEqual(len(self.upstream.credit_writes), 3)
        self.assertTrue(second["errors"])

    async def test_cancellation_after_credit_leaves_pending_intent_that_is_never_replayed(self):
        self.upstream.credit_error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.engine.run(self.rewards(), NOW)
        self.assertEqual(len(self.upstream.credit_writes), 1)
        self.upstream.credit_error = None
        report = await self.engine.run(self.rewards(), NOW)
        self.assertEqual(len(self.upstream.credit_writes), 3, "Only untouched second and third rewards may execute")
        self.assertEqual(self.upstream.balances[1], 30.5)
        self.assertEqual(report["actions"][0]["status"], "pending")
        self.assertTrue(report["errors"])

    async def test_frozen_winner_becoming_disabled_is_skipped_without_replacement(self):
        def disable(user_id, count):
            if user_id == 1 and count >= 2:
                self.upstream.users[1]["status"] = "disabled"
        self.upstream.before_user_read = disable
        report = await self.engine.run(self.rewards(), NOW)
        self.assertEqual([(uid, amount) for uid, amount, _, _ in self.upstream.credit_writes], [(2, 20), (3, 10)])
        self.assertEqual(report["actions"][0]["status"], "skipped")
        self.assertNotIn(4, self.upstream.balances)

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
        self.assertEqual([(uid, amount) for uid, amount, _, _ in self.upstream.credit_writes], [(2, 20), (3, 10)])

    async def test_ties_follow_actual_cost_then_tokens_then_user_id(self):
        self.upstream.spending = [{"user_id": uid, "actual_cost": 10, "tokens": tokens} for uid, tokens in ((3, 90), (2, 100), (1, 100))]
        plan = await self.engine.preview(self.rewards(), NOW)
        self.assertEqual([a["user_id"] for a in plan["actions"]], [1, 2, 3])

    def test_calendar_month_handles_shanghai_boundary_year_and_leap_day(self):
        self.assertEqual(settlement_period(datetime(2026, 10, 31, 16, tzinfo=timezone.utc))[:3], ("2026-10", "2026-10-01", "2026-10-31"))
        self.assertEqual(settlement_period(datetime(2026, 12, 31, 16, tzinfo=timezone.utc))[:3], ("2026-12", "2026-12-01", "2026-12-31"))
        self.assertEqual(settlement_period(datetime(2024, 3, 1, tzinfo=timezone.utc))[:3], ("2024-02", "2024-02-01", "2024-02-29"))


if __name__ == "__main__":
    unittest.main()

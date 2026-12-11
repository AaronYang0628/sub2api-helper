"""Automation HTTP contracts with isolated orchestration, no real upstream writes."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx

from helper.app import create_app
from helper.config import Config
from helper.store import Store
try:
    from tests.test_app import FakeMailer, FakeUpstream
except ModuleNotFoundError:
    from test_app import FakeMailer, FakeUpstream


class AutomationUpstream(FakeUpstream):
    def __init__(self):
        super().__init__()
        self.groups = [
            {"id": 3, "name": "Subscription", "status": "active", "subscription_type": "subscription", "rate_multiplier": 1,
             "daily_limit_usd": 20, "weekly_limit_usd": 100, "monthly_limit_usd": 200,
             "private_billing_secret": "never-return", "accounts": [{"secret": "never-return"}]},
            {"id": 4, "name": "Second subscription", "status": "active", "subscription_type": "subscription", "rate_multiplier": 1},
        ]

    async def list_groups(self):
        return deepcopy(self.groups)

    async def get_group(self, group_id):
        for group in self.groups:
            if group["id"] == group_id:
                return deepcopy(group)
        return {"id": group_id}


def orchestration():
    return SimpleNamespace(
        preview=AsyncMock(return_value={"actions": [], "skipped": []}),
        run=AsyncMock(return_value={"actions": [], "executed": 1, "errors": []}),
    )


def rewards(**changes):
    return {"name": "Monthly top-three", "type": "monthly_rewards", "enabled": False,
            "timezone": "Asia/Shanghai", "mode": "automatic",
            "rewards": [{"rank": 1, "amount": "30.25"}, {"rank": 2, "amount": "20"}, {"rank": 3, "amount": "10"}]} | changes


def balance_rule(**changes):
    return {"name": "余额标色", "type": "balance_below_usage", "enabled": False, "timezone": "Asia/Shanghai", "color": "green"} | changes


def legacy_multiplier(**changes):
    # Rows written before the multiplier type was retired.
    return {"name": "Near-expiry subsidy", "type": "subscription_multiplier", "enabled": False,
            "group_id": 3, "expires_within_days": 2, "remaining_fraction_gt": .5,
            "quota_period": "month", "multiplier": .5, "scope": "user_group", "restore_on_exit": True} | changes


class AutomationApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Config(sub2api_url="https://sub2api.example.test", sub2api_admin_key="upstream-secret",
                             admin_token="helper-automation-token", db_path=self.temp.name + "/state.db")
        self.store = Store(self.config.db_path)
        self.upstream = AutomationUpstream()
        self.app = create_app(self.config, upstream=self.upstream, store=self.store, mailer=FakeMailer(), background=False)
        self.worker = orchestration()
        self.app.state.engine.automation = self.worker
        self.auth = {"Authorization": "Bearer " + self.config.admin_token}
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def create(self, value=None):
        response = self.client.post("/_helper/api/admin/automations", headers=self.auth, json=value or rewards())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def update(self, item_id, value):
        return self.client.put(f"/_helper/api/admin/automations/{item_id}", headers=self.auth, json=value)

    def test_automation_routes_require_management_auth(self):
        saved = self.create()
        for method, path, value in [
            ("GET", "/_helper/api/admin/automations", None),
            ("POST", "/_helper/api/admin/automations", rewards()),
            ("PUT", f"/_helper/api/admin/automations/{saved['id']}", rewards()),
            ("DELETE", f"/_helper/api/admin/automations/{saved['id']}", None),
            ("POST", f"/_helper/api/admin/automations/{saved['id']}/preview", None),
            ("POST", f"/_helper/api/admin/automations/{saved['id']}/run", None),
        ]:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.client.request(method, path, json=value).status_code, 401)
                self.assertEqual(self.client.request(method, path, headers={"Authorization": "Bearer upstream-secret"}, json=value).status_code, 401)
        self.assertEqual(len(self.store.list("automations")), 1)
        self.worker.preview.assert_not_awaited()
        self.worker.run.assert_not_awaited()

    def test_retired_multiplier_type_is_rejected_and_never_echoed(self):
        for change in ({}, {"type": "subscription_multiplier"}, {"type": "subscription_multiplier", "enabled": True}):
            with self.subTest(change=change):
                response = self.client.post("/_helper/api/admin/automations", headers=self.auth, json=legacy_multiplier(**change))
                self.assertEqual(response.status_code, 422, response.text)
                self.assertNotIn("subscription_multiplier", response.text)
        self.assertEqual(self.store.list("automations"), [])

    def test_retired_rule_fields_are_rejected_as_extra_input(self):
        for key in ("group_id", "multiplier", "scope", "restore_on_exit", "quota_period", "expires_within_days", "remaining_fraction_gt"):
            with self.subTest(key=key):
                response = self.client.post("/_helper/api/admin/automations", headers=self.auth, json=rewards(**{key: 1}))
                self.assertEqual(response.status_code, 422, response.text)
                self.assertNotIn("multiplier", response.text)
        self.assertEqual(self.store.list("automations"), [])

    def test_legacy_multiplier_rows_are_hidden_and_unreachable(self):
        saved = self.store.create("automations", legacy_multiplier(enabled=True))
        response = self.client.get("/_helper/api/admin/automations", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])
        for method, suffix in (("PUT", ""), ("DELETE", ""), ("POST", "/preview"), ("POST", "/run")):
            with self.subTest(method=method, suffix=suffix):
                response = self.client.request(method, f"/_helper/api/admin/automations/{saved['id']}{suffix}",
                                               headers=self.auth, json=rewards() if method == "PUT" else None)
                self.assertEqual(response.status_code, 404, response.text)
        self.assertIsNotNone(self.store.get("automations", saved["id"]), "Legacy rows are never deleted by the API")
        self.worker.preview.assert_not_awaited()
        self.worker.run.assert_not_awaited()

    def test_legacy_monthly_rows_with_stray_multiplier_fields_remain_editable(self):
        # Rows saved before the schema change can carry stray multiplier keys. The
        # store merges on update, so the inert keys are retained as history, but
        # an ordinary edit must keep working and the rule must keep executing.
        stored = self.store.create("automations", rewards() | {"multiplier": .5, "scope": "user_group", "group_id": 3, "restore_on_exit": True})
        response = self.client.get("/_helper/api/admin/automations", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 1)
        edited = self.update(stored["id"], rewards(name="Renamed campaign"))
        self.assertEqual(edited.status_code, 200, edited.text)
        row = self.store.get("automations", stored["id"])
        self.assertEqual(row["name"], "Renamed campaign")
        self.assertEqual(row["type"], "monthly_rewards")
        preview = self.client.post(f"/_helper/api/admin/automations/{stored['id']}/preview", headers=self.auth)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.worker.preview.assert_awaited_once()

    def test_reward_ranks_and_money_are_validated_before_persisting(self):
        invalid = [
            [{"rank": 1, "amount": 10}, {"rank": 1, "amount": 5}, {"rank": 3, "amount": 1}],
            [{"rank": 0, "amount": 10}, {"rank": 2, "amount": 5}, {"rank": 3, "amount": 1}],
            [{"rank": 1, "amount": -1}, {"rank": 2, "amount": 5}, {"rank": 3, "amount": 1}],
            [{"rank": 1, "amount": "0.0000001"}, {"rank": 2, "amount": 5}, {"rank": 3, "amount": 1}],
            [{"rank": 1, "amount": "NaN"}, {"rank": 2, "amount": 5}, {"rank": 3, "amount": 1}],
            [{"rank": 1, "amount": "1000001"}, {"rank": 2, "amount": 5}, {"rank": 3, "amount": 1}],
            [{"rank": 1, "amount": 10}, {"rank": 2, "amount": 5}],
        ]
        for value in invalid:
            with self.subTest(value=value):
                response = self.client.post("/_helper/api/admin/automations", headers=self.auth, json=rewards(rewards=value))
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.store.list("automations"), [])

    def test_balance_rule_stores_only_its_own_fields_and_validates_the_colour(self):
        saved = self.create(balance_rule(color="red"))
        row = self.store.get("automations", saved["id"])
        self.assertEqual(set(row) - {"id", "created_at", "updated_at"}, {"name", "type", "enabled", "timezone", "color"})
        self.assertEqual(row["color"], "red")
        self.assertEqual(self.create(balance_rule(name="default colour") | {"color": "green"})["color"], "green")
        for bad in ({"color": "hotpink"}, {"color": "#ff0000"}, {"color": ""}, {"timezone": "Nope/Zone"}, {"rewards": []}):
            with self.subTest(bad=bad):
                response = self.client.post("/_helper/api/admin/automations", headers=self.auth, json=balance_rule(**bad))
                self.assertEqual(response.status_code, 422, response.text)
        # A monthly rule does not grow a colour.
        monthly = self.store.get("automations", self.create(rewards(name="m"))["id"])
        self.assertNotIn("color", monthly)

    def test_only_one_balance_rule_may_be_enabled_and_it_does_not_block_monthly_rewards(self):
        self.create(balance_rule(enabled=True))
        response = self.client.post("/_helper/api/admin/automations", headers=self.auth, json=balance_rule(name="second", enabled=True))
        self.assertEqual(response.status_code, 409, response.text)
        self.create(balance_rule(name="draft"))
        self.create(rewards(name="monthly", enabled=True))

    def test_balance_rule_can_be_edited_previewed_run_and_deleted_but_never_changes_type(self):
        saved = self.create(balance_rule(enabled=True))
        edited = self.update(saved["id"], balance_rule(enabled=True, color="blue", name="renamed"))
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.store.get("automations", saved["id"])["color"], "blue")
        self.assertEqual(self.update(saved["id"], rewards()).status_code, 409)
        self.assertEqual(self.client.post(f"/_helper/api/admin/automations/{saved['id']}/preview", headers=self.auth).status_code, 200)
        self.worker.preview.assert_awaited_once()
        self.assertEqual(self.client.post(f"/_helper/api/admin/automations/{saved['id']}/run", headers=self.auth).status_code, 200)
        self.worker.run.assert_awaited_once()
        self.assertEqual(self.client.delete(f"/_helper/api/admin/automations/{saved['id']}", headers=self.auth).status_code, 200)

    def test_invalid_timezone_is_rejected(self):
        response = self.client.post("/_helper/api/admin/automations", headers=self.auth, json=rewards(timezone="Invalid/Time_Zone"))
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.store.list("automations"), [])

    def test_zero_rewards_may_be_draft_but_cannot_be_enabled(self):
        zero = [{"rank": n, "amount": 0} for n in (1, 2, 3)]
        saved = self.create(rewards(rewards=zero))
        response = self.update(saved["id"], rewards(rewards=zero, enabled=True))
        self.assertEqual(response.status_code, 422)
        self.assertFalse(self.store.get("automations", saved["id"])["enabled"])

    def test_only_one_enabled_monthly_settlement_plan_is_allowed(self):
        self.create(rewards(enabled=True))
        for mode in ("automatic", "approval"):
            with self.subTest(mode=mode):
                response = self.client.post("/_helper/api/admin/automations", headers=self.auth, json=rewards(enabled=True, mode=mode))
                self.assertEqual(response.status_code, 409)
        self.create(rewards(name="next draft"))

    def test_activation_timestamp_is_renewed_only_on_enable_transition(self):
        first = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)
        later = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
        with patch("helper.app.datetime") as clock:
            clock.now.return_value = first
            saved = self.create(rewards(enabled=True))
        enabled_at = saved["enabled_at"]
        with patch("helper.app.datetime") as clock:
            clock.now.return_value = later
            renamed = self.update(saved["id"], rewards(name="renamed", enabled=True))
            self.assertEqual(renamed.status_code, 200, renamed.text)
            self.assertEqual(renamed.json()["enabled_at"], enabled_at)
            disabled = self.update(saved["id"], rewards(enabled=False))
            self.assertEqual(disabled.status_code, 200)
            enabled = self.update(saved["id"], rewards(enabled=True))
            self.assertEqual(enabled.status_code, 200, enabled.text)
            self.assertEqual(enabled.json()["enabled_at"], later.isoformat())
            self.assertNotEqual(enabled.json()["enabled_at"], enabled_at)

    def test_material_monthly_edits_reset_activation_after_settlement_boundary(self):
        """A pre-November draft cannot acquire October backfill rights by editing it in November."""
        original_activation = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)
        edited_at = datetime(2026, 11, 17, 12, tzinfo=timezone.utc)
        material_edits = [
            {"mode": "approval"},
            {"timezone": "UTC"},
            {"rewards": [{"rank": 1, "amount": "100"}, {"rank": 2, "amount": "20"}, {"rank": 3, "amount": "10"}]},
        ]
        for change in material_edits:
            with self.subTest(change=change):
                with patch("helper.app.datetime") as clock:
                    clock.now.return_value = original_activation
                    saved = self.create(rewards(enabled=True))
                self.assertEqual(saved["enabled_at"], original_activation.isoformat())
                with patch("helper.app.datetime") as clock:
                    clock.now.return_value = edited_at
                    response = self.update(saved["id"], rewards(enabled=True, **change))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()["enabled"])
                self.assertEqual(response.json()["enabled_at"], edited_at.isoformat())
                self.assertEqual(self.store.get("automations", saved["id"])["enabled_at"], edited_at.isoformat())
                deleted = self.client.delete(f"/_helper/api/admin/automations/{saved['id']}", headers=self.auth)
                self.assertEqual(deleted.status_code, 200, deleted.text)
        self.worker.run.assert_not_awaited()

    def test_name_only_monthly_edit_preserves_existing_activation(self):
        original_activation = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)
        renamed_at = datetime(2026, 11, 17, 12, tzinfo=timezone.utc)
        with patch("helper.app.datetime") as clock:
            clock.now.return_value = original_activation
            saved = self.create(rewards(enabled=True))
        with patch("helper.app.datetime") as clock:
            clock.now.return_value = renamed_at
            response = self.update(saved["id"], rewards(enabled=True, name="Renamed campaign"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["name"], "Renamed campaign")
        self.assertTrue(response.json()["enabled"])
        self.assertEqual(response.json()["enabled_at"], original_activation.isoformat())
        self.worker.run.assert_not_awaited()

    def test_preview_works_for_disabled_rules_without_writes_and_run_is_blocked(self):
        saved = self.create()
        before = deepcopy(self.store.get("automations", saved["id"]))
        self.worker.preview.return_value = {"type": "monthly_rewards", "actions": [{"user_id": 7, "amount": "30.25"}], "skipped": []}
        response = self.client.post(f"/_helper/api/admin/automations/{saved['id']}/preview", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["actions"][0]["user_id"], 7)
        self.worker.preview.assert_awaited_once_with(before)
        self.assertEqual(self.store.get("automations", saved["id"]), before)
        response = self.client.post(f"/_helper/api/admin/automations/{saved['id']}/run", headers=self.auth)
        self.assertEqual(response.status_code, 409)
        self.worker.run.assert_not_awaited()
        self.assertEqual(self.upstream.writes, [])

    def test_enabled_manual_run_is_explicit_and_audited(self):
        saved = self.create(rewards(enabled=True, mode="approval"))
        response = self.client.post(f"/_helper/api/admin/automations/{saved['id']}/run", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.worker.run.assert_awaited_once_with(self.store.get("automations", saved["id"]), manual=True)
        events = [item for item in self.store.audits() if item["action"] == "automation.manual_run"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["target"], str(saved["id"]))

    def test_monthly_rule_deletion_keeps_durable_award_history(self):
        saved = self.create(rewards())
        self.store.ledger_set("monthly-award:test:2026-10:user:7", {"status": "done", "amount": "30"})
        response = self.client.delete(f"/_helper/api/admin/automations/{saved['id']}", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.ledger_get("monthly-award:test:2026-10:user:7")["status"], "done")

    def settlement(self, month="2026-10", **changes):
        snapshot = {"month": month, "start_date": month + "-01", "end_date": month + "-28",
                    "timezone": "Asia/Shanghai", "rule_id": 99,
                    "internal_ledger_key": "do-not-return", "internal_snapshot_version": "do-not-return",
                    "actions": [{"user_id": 7, "rank": 1, "amount": "30.25", "actual_cost": "100.50",
                                 "note": "冻结的奖励备注", "month": month, "status": "done", "completed_at": "2026-11-01T00:00:00+08:00",
                                 "idempotency_key": "do-not-return", "private_future_field": "do-not-return"}]} | changes
        instance = hashlib.sha256(self.config.sub2api_url.rstrip("/").encode()).hexdigest()[:24]
        self.store.ledger_set(f"automation:monthly_rewards:{instance}:{month}", snapshot)
        return snapshot

    def test_settlement_history_requires_admin_auth_and_rejects_ordinary_portal_session(self):
        self.settlement()
        session = self.client.post("/_helper/api/portal/session", json={"token": "user-jwt"})
        self.assertEqual(session.status_code, 200, session.text)
        for headers in ({}, {"Authorization": "Bearer upstream-secret"},
                        {"X-Portal-Session": session.json()["session"]}):
            with self.subTest(headers=list(headers)):
                response = self.client.get("/_helper/api/admin/settlements", headers=headers)
                self.assertEqual(response.status_code, 401, response.text)
                self.assertNotIn("30.25", response.text)
        self.assertEqual(self.client.get("/_helper/api/admin/settlements", headers=self.auth).status_code, 200)

    def test_settlement_history_is_sorted_instance_scoped_and_filters_internal_fields(self):
        self.settlement("2026-09")
        self.settlement("2026-11")
        self.settlement("2026-10")
        self.store.ledger_set("automation:monthly_rewards:another-instance:2026-12", {"month": "2026-12", "actions": []})
        self.store.ledger_set("automation:rate_ownership:unrelated", {"month": "2027-01", "actions": []})
        self.store.ledger_set("rule:1:user:7:usage:abc", {"status": "done"})
        response = self.client.get("/_helper/api/admin/settlements", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()
        self.assertEqual([row["month"] for row in rows], ["2026-11", "2026-10", "2026-09"])
        self.assertEqual(set(rows[0]), {"month", "start_date", "end_date", "timezone", "rule_id", "actions"})
        self.assertEqual(set(rows[0]["actions"][0]), {"user_id", "rank", "amount", "actual_cost", "month", "status", "completed_at", "note"})
        self.assertEqual(rows[0]["actions"][0]["note"], "冻结的奖励备注")
        self.assertNotIn("do-not-return", response.text)
        self.assertNotIn("idempotency_key", response.text)
        self.assertNotIn("ledger_key", response.text)
        self.assertNotIn("internal_snapshot_version", response.text)

    def test_settlement_history_keeps_uncertain_payout_visible_after_rule_deletion(self):
        saved = self.create(rewards())
        pending = {"user_id": 7, "rank": 1, "amount": "30.25", "actual_cost": "100.50", "month": "2026-10",
                   "status": "needs_review", "reason": "Outcome uncertain; reconcile before any manual action",
                   "error": "UpstreamError", "attempted_at": "2026-11-01T00:00:00+08:00", "idempotency_key": "do-not-return"}
        self.settlement(rule_id=saved["id"], actions=[pending])
        response = self.client.delete(f"/_helper/api/admin/automations/{saved['id']}", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(self.store.get("automations", saved["id"]))
        response = self.client.get("/_helper/api/admin/settlements", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()[0]["rule_id"], saved["id"])
        action = response.json()[0]["actions"][0]
        self.assertEqual(action["status"], "needs_review")
        self.assertEqual(action["attempted_at"], pending["attempted_at"])
        self.assertEqual(action["reason"], pending["reason"])
        self.assertNotIn("do-not-return", response.text)
        self.worker.run.assert_not_awaited()

    def test_empty_settlement_history_ignores_other_ledger_kinds(self):
        self.store.ledger_set("automation:rate_ownership:unrelated", {"status": "active"})
        self.store.ledger_set("automation:monthly_rewards:another-instance:2026-10", {"month": "2026-10", "actions": []})
        response = self.client.get("/_helper/api/admin/settlements", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), [])

    def test_missing_automation_does_not_call_the_worker(self):
        for method, path, value in [
            ("PUT", "/_helper/api/admin/automations/999", rewards()), ("DELETE", "/_helper/api/admin/automations/999", None),
            ("POST", "/_helper/api/admin/automations/999/preview", None), ("POST", "/_helper/api/admin/automations/999/run", None),
        ]:
            with self.subTest(path=path):
                response = self.client.request(method, path, headers=self.auth, json=value)
                self.assertEqual(response.status_code, 404, response.text)
        self.worker.run.assert_not_awaited()
        self.worker.preview.assert_not_awaited()


class AutomationApiSerializationTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_and_execution_wait_for_scheduler_mutation_lock(self):
        store = Store(":memory:")
        config = Config(sub2api_url="https://sub2api.example.test", sub2api_admin_key="upstream-secret", admin_token="helper-token", db_path=":memory:")
        app = create_app(config, upstream=AutomationUpstream(), store=store, mailer=FakeMailer(), background=False)
        worker = orchestration()
        app.state.engine.automation = worker
        saved = store.create("automations", rewards(enabled=True))
        auth = {"Authorization": "Bearer " + config.admin_token}
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://helper.test") as client:
                for suffix, method in (("preview", worker.preview), ("run", worker.run)):
                    with self.subTest(suffix=suffix):
                        await app.state.engine._tick_lock.acquire()
                        request = asyncio.create_task(client.post(f"/_helper/api/admin/automations/{saved['id']}/{suffix}", headers=auth))
                        try:
                            await asyncio.sleep(.02)
                            self.assertFalse(request.done(), "Financial preview/execution cannot race an in-flight scheduler change")
                            method.assert_not_awaited()
                        finally:
                            app.state.engine._tick_lock.release()
                        response = await asyncio.wait_for(request, 1)
                        self.assertEqual(response.status_code, 200, response.text)
                        method.assert_awaited_once()
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()

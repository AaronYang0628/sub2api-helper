"""Native row actions use fresh IDs and never adopt accounts on read."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from functools import partial
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import httpx

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from helper.email_templates import set_builtin
from helper.engine import Engine, in_window
from helper.mailer import MailDeliveryError, PROBLEM_TEXT
from helper.native_api import install_native_api
from helper.store import Store


class Upstream:
    def __init__(self):
        self.accounts = [{"id": 1, "name": "Night", "schedulable": False},
                         {"id": 2, "name": "Other", "schedulable": True}]
        self.users = {7: {"id": 7, "username": "Alice", "email": "current@example.test",
                          "role": "user", "status": "active", "password_hash": "never expose"}}
        self.writes = []
        self.applies = True
        self.error = None
        self.user_reads = 0
        self.user_list_reads = 0
        self.account_reads = 0

    async def list_accounts(self):
        self.account_reads += 1
        return deepcopy(self.accounts)

    async def list_users(self):
        self.user_list_reads += 1
        return [deepcopy(row) for row in self.users.values()]

    async def set_schedulable(self, account_id, desired):
        self.writes.append((account_id, desired))
        if self.error:
            raise self.error
        if self.applies:
            next(row for row in self.accounts if row["id"] == account_id)["schedulable"] = desired

    async def get_user(self, user_id):
        self.user_reads += 1
        return deepcopy(self.users.get(user_id, {}))


class Mailer:
    configured = True

    def __init__(self):
        self.sent = []
        self.error = None

    async def status(self):
        problem = None if self.configured else "not_configured"
        return {"configured": self.configured, "source": "legacy" if self.configured else None,
                "problem": problem, "problem_text": PROBLEM_TEXT.get(problem)}

    async def send(self, recipient, subject, body):
        if self.error:
            raise self.error
        self.sent.append((recipient, subject, body))


class NativeApiTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.upstream = Upstream()
        self.mailer = Mailer()
        self.engine = Engine(self.store, self.upstream, self.mailer)
        self.config = SimpleNamespace(timezone="Asia/Shanghai")
        self.limits = []
        app = FastAPI()
        self.app = app

        async def native_admin(authorization: str = Header(default="")):
            if authorization != "Bearer verified-admin":
                raise HTTPException(401, "sign in")
            return {"id": 99, "role": "admin", "status": "active"}

        def limit(request, category, count):
            self.limits.append((category, count))

        install_native_api(app, self.store, self.upstream, self.mailer, self.engine,
                           lambda: self.config, native_admin, limit)
        self.client = TestClient(app)
        self.client.headers.update({"Authorization": "Bearer verified-admin"})
        self.path = "/_helper/api/accounts/1/schedule"
        self.summaries_path = "/_helper/api/accounts/schedule-summaries"

    def tearDown(self):
        self.client.close()
        self.store.close()

    def summaries(self, *ids):
        return self.client.get(self.summaries_path, params=[("account_id", str(i)) for i in ids])

    def plan(self, **changes):
        value = {"name": "Native", "account_ids": [1], "start": "23:00", "end": "09:00",
                 "weekdays": list(range(7)), "timezone": "Asia/Shanghai", "enabled": True,
                 "owner": "native-account", "native_account_id": 1}
        return self.store.create("schedules", value | changes)

    def record(self, *missing, **changes):
        """A stored plan without the ``missing`` keys, as only a hand-edited database could hold it."""
        data = {"name": "Native", "account_ids": [1], "start": "23:00", "end": "09:00",
                "weekdays": list(range(7)), "timezone": "Asia/Shanghai", "enabled": True,
                "owner": "native-account", "native_account_id": 1}
        return partial(self.store.create, "schedules",
                       {k: v for k, v in (data | changes).items() if k not in missing})

    def clear_schedules(self):
        for item in self.store.list("schedules"):
            self.store.delete("schedules", item["id"])

    def window(self, **changes):
        value = {"mode": "window", "start": "23:00", "end": "09:00", "timezone": "Asia/Shanghai",
                 "weekdays": [4]}
        return value | changes

    def test_default_read_is_unmanaged_and_preserves_manual_disabled_state(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["mode"], "all_day")
        self.assertFalse(response.json()["managed"])
        self.assertFalse(response.json()["schedulable"])
        self.assertFalse(response.json()["read_only"])
        self.assertEqual(self.store.list("schedules"), [])
        self.assertEqual(self.upstream.writes, [])
        self.assertFalse(self.upstream.accounts[0]["schedulable"])

    def test_native_dispatch_hint_without_job_uses_only_the_current_directory(self):
        row = self.upstream.accounts[0]
        row.update(status='active', schedulable=True, temp_unschedulable_until='2027-01-01T18:00:00+08:00',
                   temp_unschedulable_reason='{"source":"account_scheduling_threshold","threshold_percent":95,'
                                             '"window":"5h","error_message":"private"}',
                   credentials={'secret': 'private'}, error_message='private')
        with patch('helper.native_api.datetime') as clock:
            clock.now.return_value = datetime(2027, 1, 1, 9, 30, tzinfo=timezone.utc)
            response = self.client.get(self.path)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()['schedulable'])
            self.assertNotIn('fingerprint', response.json())
            self.assertNotIn('private', response.text)
            self.assertEqual(response.json()['dispatch_block'], {
                'reason': '账号用量已达到原站 95% 自动停调阈值（5 小时窗口）', 'until': '2027-01-01T10:00:00+00:00'})
            self.assertEqual(self.upstream.account_reads, 1)
            clock.now.return_value = datetime(2027, 1, 1, 10, tzinfo=timezone.utc)
            self.assertNotIn('dispatch_block', self.client.get(self.path).json())
            self.assertEqual(self.upstream.account_reads, 2)
        self.assertEqual(self.store.list('schedules'), [])
        self.assertEqual(self.upstream.writes, [])

    def test_native_unknown_dispatch_status_does_not_leak_account_errors(self):
        self.upstream.accounts[0].update(status='private', schedulable=True, error_message='private')
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('private', response.text)
        self.assertIn('无法确认', response.json()['dispatch_block']['reason'])
        self.assertIsNone(response.json()['dispatch_block']['until'])
        self.assertEqual(self.upstream.writes, [])

    def test_authentication_dependency_applies_to_every_action(self):
        self.client.headers.clear()
        calls = [("get", self.path, None), ("put", self.path, {"mode": "all_day"}),
                 ("get", "/_helper/api/users/7", None),
                 ("post", "/_helper/api/users/7/email", {"subject": "Hi", "body": "Hi"}),
                 ("get", "/_helper/api/status", None),
                 ("get", "/_helper/api/status?include_mail=false", None),
                 ("get", "/_helper/api/accounts/schedule-summaries?account_id=1", None)]
        for method, path, body in calls:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.client.request(method, path, json=body).status_code, 401)
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(self.mailer.sent, [])

    def test_status_has_capabilities_without_credentials(self):
        self.assertEqual(self.client.get("/_helper/api/status").json(),
                         {"timezone": "Asia/Shanghai", "mail_configured": True, "mail_problem_text": None})

    def test_status_timezone_only_never_resolves_mail_readiness(self):
        # The account list reads this variant for the default timezone alone: no mail status is
        # resolved, so nothing on the upstream SMTP settings path is touched. The plain read and the
        # users page keep the full answer and still pay for the live check.
        original = self.engine.mail_status
        calls = []

        async def spy():
            calls.append(1)
            return await original()

        self.engine.mail_status = spy
        response = self.client.get("/_helper/api/status", params={"include_mail": "false"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"timezone": "Asia/Shanghai"})
        self.assertEqual(calls, [])
        for query in ("", "?include_mail=true", "?include_mail=yes"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get("/_helper/api/status" + query).json()["mail_configured"], True)
        self.assertEqual(len(calls), 3)

    def test_friday_window_still_applies_on_saturday_in_shanghai(self):
        # Saturday 08:00 CST belongs to Friday's 23:00 opening day.
        with patch("helper.native_api.datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 20, 23, 59, tzinfo=timezone.utc)
            response = self.client.put(self.path, json=self.window())
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["managed"])
        self.assertTrue(response.json()["schedulable"])
        self.assertEqual(self.upstream.writes, [(1, True)])
        plan = self.store.list("schedules")[0]
        self.assertEqual(plan["owner"], "native-account")
        self.assertEqual(plan["native_account_id"], 1)
        self.assertEqual(plan["account_ids"], [1])
        self.assertEqual(plan["weekdays"], [4])
        self.assertIn("actor=99", self.store.audits()[0]["detail"])

    def test_window_closes_at_exclusive_end_without_changing_other_account(self):
        self.upstream.accounts[0]["schedulable"] = True
        with patch("helper.native_api.datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 21, 1, 0, tzinfo=timezone.utc)
            response = self.client.put(self.path, json=self.window())
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["schedulable"])
        self.assertEqual(self.upstream.writes, [(1, False)])
        self.assertTrue(self.upstream.accounts[1]["schedulable"])

    def test_update_reuses_native_plan_and_preserves_disabled_foreign_plan(self):
        native = self.plan()
        foreign = self.plan(owner="batch", native_account_id=None, enabled=False)
        response = self.client.put(self.path, json=self.window(start="22:00"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.store.list("schedules")), 2)
        self.assertEqual(self.store.get("schedules", native["id"])["start"], "22:00")
        self.assertEqual(self.store.get("schedules", native["id"])["name"], "Native")
        self.assertEqual(self.store.get("schedules", foreign["id"]), foreign)

    def test_custom_name_is_returned_updated_and_preserved_when_omitted(self):
        self.assertEqual(self.client.get(self.path).json()["name"], "账号 #1 定时调度")
        created = self.client.put(self.path, json=self.window())
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()["name"], "账号 #1 定时调度")
        named = self.client.put(self.path, json=self.window(name="夜间主力账号"))
        self.assertEqual(named.status_code, 200)
        self.assertEqual(named.json()["name"], "夜间主力账号")
        self.assertEqual(self.client.get(self.path).json()["name"], "夜间主力账号")
        preserved = self.client.put(self.path, json=self.window(start="22:30", name="   "))
        self.assertEqual(preserved.status_code, 200)
        self.assertEqual(preserved.json()["name"], "夜间主力账号")
        self.assertEqual(self.store.list("schedules")[0]["name"], "夜间主力账号")

    def test_foreign_enabled_rule_is_read_only_and_cannot_be_overridden(self):
        foreign = self.plan(owner="batch", native_account_id=None, account_ids=[1, 2])
        response = self.client.get(self.path)
        self.assertTrue(response.json()["read_only"])
        self.assertIsInstance(response.json()["conflict"], str)
        for value in ({"mode": "all_day"}, self.window()):
            self.assertEqual(self.client.put(self.path, json=value).status_code, 409)
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(self.store.list("schedules"), [foreign])

    def test_corrupt_or_duplicate_native_ownership_fails_closed(self):
        for changes in ({"account_ids": [1, 2]}, {"account_ids": [2]}, {"native_account_id": 2}):
            with self.subTest(changes=changes):
                item = self.plan(**changes)
                self.assertTrue(self.client.get(self.path).json()["read_only"])
                self.assertEqual(self.client.put(self.path, json={"mode": "all_day"}).status_code, 409)
                self.store.delete("schedules", item["id"])
        self.plan()
        self.plan()
        self.assertEqual(self.client.put(self.path, json=self.window()).status_code, 409)
        self.assertEqual(self.upstream.writes, [])

    def test_explicit_all_day_enables_and_removes_only_own_plan(self):
        self.plan()
        other = self.plan(native_account_id=2, account_ids=[2])
        disabled = self.plan(owner="batch", native_account_id=None, enabled=False)
        response = self.client.put(self.path, json={"mode": "all_day"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["managed"])
        self.assertTrue(response.json()["schedulable"])
        self.assertEqual(self.upstream.writes, [(1, True)])
        self.assertEqual(self.store.list("schedules"), [other, disabled])

    def test_failed_all_day_readback_retains_previous_ownership(self):
        old = self.plan()
        self.upstream.applies = False
        response = self.client.put(self.path, json={"mode": "all_day"})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(self.store.list("schedules"), [old])

    def test_all_day_without_native_ownership_preserves_disabled_batch_schedule(self):
        batch = self.plan(owner="batch", native_account_id=None, enabled=False,
                          account_ids=[1, 2], name="Paused batch shared with another account")
        before = self.client.get(self.path).json()
        self.assertFalse(before["managed"])
        self.assertFalse(before["read_only"])
        response = self.client.put(self.path, json={"mode": "all_day"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["schedulable"])
        self.assertFalse(response.json()["managed"])
        self.assertEqual(self.store.list("schedules"), [batch])
        self.assertTrue(self.upstream.accounts[1]["schedulable"])
        self.assertEqual(self.upstream.writes, [(1, True)])

    def test_failed_window_readback_retains_plan_for_restart_reconciliation(self):
        self.upstream.applies = False
        with patch("helper.native_api.datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc)
            response = self.client.put(self.path, json=self.window())
        self.assertEqual(response.status_code, 502)
        self.assertIn("已保存", response.json()["detail"])
        plans = self.store.list("schedules")
        self.assertEqual(len(plans), 1)
        self.assertTrue(plans[0]["enabled"])
        self.assertEqual(plans[0]["last_error"], "ValueError")
        self.assertTrue(self.client.get(self.path).json()["managed"])

    def test_transport_failure_returns_no_sensitive_detail(self):
        self.upstream.error = RuntimeError("secret administrative credential")
        response = self.client.put(self.path, json={"mode": "all_day"})
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("secret", response.text)

    def test_invalid_windows_rejected_before_store_or_upstream_mutation(self):
        for changes in ({"start": "09:00", "end": "09:00"}, {"start": "25:00"},
                        {"timezone": "Not/AZone"}, {"weekdays": [0, 0]}, {"weekdays": []},
                        {"weekdays": [7]}, {"mode": "unknown"}, {"account_ids": [2]}):
            with self.subTest(changes=changes):
                self.assertEqual(self.client.put(self.path, json=self.window(**changes)).status_code, 422)
        self.assertEqual(self.store.list("schedules"), [])
        self.assertEqual(self.upstream.writes, [])

    def test_missing_or_invalid_account_state_cannot_be_claimed(self):
        self.assertEqual(self.client.put("/_helper/api/accounts/3/schedule", json=self.window()).status_code, 404)
        self.upstream.accounts[0]["schedulable"] = "false"
        self.assertEqual(self.client.put(self.path, json=self.window()).status_code, 502)
        self.assertEqual(self.store.list("schedules"), [])

    def test_user_data_filtered_and_mail_recipient_read_again_on_send(self):
        user = self.client.get("/_helper/api/users/7").json()
        self.assertNotIn("password_hash", user)
        # Upstream returned no balance, so none is projected: the dialog previews {balance} as empty.
        self.assertEqual(set(user), {"id", "username", "email", "status", "role", "last_used_at", "templates"})
        self.upstream.users[7]["email"] = "new@example.test"
        response = self.client.post("/_helper/api/users/7/email", json={"subject": "Notice", "body": "Hello"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.mailer.sent, [("new@example.test", "Notice", "Hello")])
        self.assertEqual(self.upstream.user_reads, 2)
        self.assertEqual(self.limits, [("native.email", 10)])
        self.assertIn("actor=99", self.store.audits()[0]["detail"])

    def test_mail_rejects_supplied_recipient_and_header_injection(self):
        for body in ({"subject": "Hi", "body": "Hello", "email": "attacker@example.test"},
                     {"subject": "Hi\r\nBcc: attacker@example.test", "body": "Hello"}):
            self.assertEqual(self.client.post("/_helper/api/users/7/email", json=body).status_code, 422)
        self.assertEqual(self.mailer.sent, [])

    def test_mail_configuration_identity_and_delivery_failures_do_not_change_user(self):
        payload = {"subject": "Hi", "body": "Hello"}
        before = deepcopy(self.upstream.users)
        self.mailer.configured = False
        response = self.client.post("/_helper/api/users/7/email", json=payload)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": PROBLEM_TEXT["not_configured"]})
        self.assertEqual(self.client.get("/_helper/api/status").json()["mail_problem_text"], PROBLEM_TEXT["not_configured"])
        self.assertEqual(self.upstream.user_reads, 0)
        self.mailer.configured = True
        self.upstream.users[7]["id"] = 8
        self.assertEqual(self.client.post("/_helper/api/users/7/email", json=payload).status_code, 502)
        self.upstream.users[7]["id"] = 7
        self.mailer.error = RuntimeError("smtp-password-secret")
        response = self.client.post("/_helper/api/users/7/email", json=payload)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("smtp-password-secret", response.text)
        for failure in (MailDeliveryError(retryable=True), MailDeliveryError()):
            self.mailer.error = failure
            response = self.client.post("/_helper/api/users/7/email", json=payload)
            self.assertEqual(response.status_code, 502)
            self.assertEqual(response.json(), {"detail": "SMTP 发送失败，请检查配置；未更改用户状态"})
        self.assertEqual(self.upstream.users, before)
        self.assertEqual(self.mailer.sent, [])

    def test_schedule_get_lists_available_rules_and_apply_rule_joins_and_reconciles(self):
        rule = self.plan(owner="setup", native_account_id=None, account_ids=[2], name="夜间主力时段",
                         start="22:00", end="08:00", weekdays=[4], enabled=True)
        paused = self.plan(owner="setup", native_account_id=None, account_ids=[], name="停用规则", enabled=False)
        native_other = self.plan(native_account_id=2, account_ids=[2], name="其他账号原生")
        with patch("helper.native_api.datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc)
            info = self.client.get(self.path).json()
            ids = [item["id"] for item in info["available_schedules"]]
            self.assertEqual(ids, [rule["id"], paused["id"]])
            self.assertNotIn(native_other["id"], ids)
            self.assertEqual(info["available_schedules"][0]["account_count"], 1)
            # Disabled rule cannot be applied
            self.assertEqual(self.client.put(self.path, json={"mode": "rule", "schedule_id": paused["id"]}).status_code, 409)
            # Unknown or native-account rule rejected with 404
            self.assertEqual(self.client.put(self.path, json={"mode": "rule", "schedule_id": native_other["id"]}).status_code, 404)
            # Valid rule joins account 1 and reconciles schedulable
            self.upstream.accounts[0]["schedulable"] = False
            applied = self.client.put(self.path, json={"mode": "rule", "schedule_id": rule["id"]})
            self.assertEqual(applied.status_code, 200, applied.text)
            body = applied.json()
            self.assertTrue(body["read_only"])
            self.assertEqual(body["shared_schedule"]["id"], rule["id"])
            self.assertTrue(body["schedulable"])
            self.assertEqual(self.store.get("schedules", rule["id"])["account_ids"], [2, 1])

    def test_explicit_remove_from_shared_rule_preserves_other_accounts(self):
        shared = self.plan(owner="setup", native_account_id=None, account_ids=[1, 2], name="共享时段", enabled=True)
        self.upstream.accounts[0]["schedulable"] = False
        # Wrong rule ID rejected
        self.assertEqual(
            self.client.put(self.path, json={"mode": "all_day", "remove_from_schedule_id": 9999}).status_code,
            409,
        )
        # Explicit removal removes only account 1 and enables it
        removed = self.client.put(self.path, json={"mode": "all_day", "remove_from_schedule_id": shared["id"]})
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertFalse(removed.json()["read_only"])
        self.assertTrue(removed.json()["schedulable"])
        self.assertEqual(self.store.get("schedules", shared["id"])["account_ids"], [2])
        self.assertTrue(self.store.get("schedules", shared["id"])["enabled"])

    def test_removing_last_account_from_shared_rule_clears_account_ids_and_disables(self):
        solo = self.plan(owner="setup", native_account_id=None, account_ids=[1], name="单账号共享时段", enabled=True)
        self.upstream.accounts[0]["schedulable"] = False
        removed = self.client.put(self.path, json={"mode": "all_day", "remove_from_schedule_id": solo["id"]})
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertFalse(removed.json()["read_only"])
        self.assertTrue(removed.json()["schedulable"])
        updated = self.store.get("schedules", solo["id"])
        self.assertEqual(updated["account_ids"], [])
        self.assertFalse(updated["enabled"])

    def test_schedule_summaries_read_one_listing_and_recheck_plans_after_it(self):
        self.plan(name="夜间主力账号", weekdays=[4])
        rule = self.plan(owner="setup", native_account_id=None, account_ids=[2, 3], name="共享夜间",
                         start="22:00", end="08:00", weekdays=[0, 4], timezone="Asia/Tokyo")
        before = self.store.list("schedules")
        saturday_noon = datetime(2026, 11, 21, 3, 0, tzinfo=timezone.utc)
        self.assertFalse(in_window(self.store.get("schedules", rule["id"]), saturday_noon))
        with patch("helper.native_api.datetime") as clock:
            # Both overnight windows are closed right now and account 1 is not schedulable; the marker
            # only says that a switched-on plan exists, so neither the clock nor ``schedulable`` filters it.
            clock.now.return_value = saturday_noon
            with patch.object(self.store, "list", wraps=self.store.list) as listing:
                response = self.summaries(1, 2, 2, 3)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(self.upstream.accounts[0]["schedulable"])
        # Requested order is kept, the repeated ID is merged and account 3 is not visible upstream.
        self.assertEqual(response.json(), {"items": [
            {"account_id": 1, "mode": "window", "name": "夜间主力账号", "start": "23:00", "end": "09:00",
             "timezone": "Asia/Shanghai", "weekdays": [4]},
            {"account_id": 2, "mode": "rule", "name": "共享夜间", "start": "22:00", "end": "08:00",
             "timezone": "Asia/Tokyo", "weekdays": [0, 4]},
        ]})
        self.assertEqual(self.upstream.account_reads, 1)
        # The plans decide first, and the snapshot is read again after the listing returns so a plan
        # edited while it was in flight cannot produce a stale marker.
        self.assertEqual(listing.call_count, 2)
        self.assertEqual(self.store.list("schedules"), before)
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(self.store.audits(), [])
        # Visibility is whatever the bound management credential lists right now, never cached here.
        self.upstream.accounts = [row for row in self.upstream.accounts if row["id"] != 1]
        self.assertEqual([item["account_id"] for item in self.summaries(1, 2).json()["items"]], [2])
        self.assertEqual(self.upstream.account_reads, 2)
        # An account the listing hides answers nothing, but the read is still the live one.
        self.assertEqual(self.summaries(1).json(), {"items": []})
        self.assertEqual(self.upstream.account_reads, 3)

    def fingerprint_jobs(self, jobs):
        def state(account_id, job):
            return {key: job.get(key) is True for key in
                    ('enabled', 'needs_reselection', 'isolated', 'stop_unconfirmed', 'running')}

        self.engine.fingerprints = SimpleNamespace(state=state, jobs=Mock(side_effect=lambda: deepcopy(jobs)))
        return self.engine.fingerprints.jobs

    def test_fingerprint_marks_share_visibility_and_never_serialize_job_details(self):
        self.plan()
        jobs = {
            '1': {'enabled': True, 'last': {'at': '2026-12-01T02:00:00Z', 'report': 'private'},
                  'last_skip': {'at': '2026-12-01T03:00:00Z', 'message': 'private'}, 'key': 'private'},
            '2': {'enabled': False, 'isolated': True, 'stop_unconfirmed': True, 'alert': {'email': 'private'}},
            '3': {'enabled': True},
        }
        reads = self.fingerprint_jobs(jobs)
        items = self.summaries(2, 1, 1, 3).json()['items']
        self.assertEqual([item['account_id'] for item in items], [2, 1])
        self.assertEqual(items[0], {'account_id': 2, 'fingerprint': {
            'enabled': False, 'isolated': True, 'stop_unconfirmed': True, 'running': False, 'skipped': False}})
        self.assertEqual(items[1]['mode'], 'window')
        self.assertEqual(items[1]['fingerprint'], {
            'enabled': True, 'isolated': False, 'stop_unconfirmed': False, 'running': False, 'skipped': True})
        self.assertNotIn('private', str(items))
        self.assertEqual(reads.call_count, 2, 'one batch snapshot before and after the directory read')
        self.assertEqual(self.upstream.account_reads, 1)
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(self.store.audits(), [])
        jobs['1']['last']['at'] = '2026-12-01T04:00:00Z'
        self.assertFalse(self.summaries(1).json()['items'][0]['fingerprint']['skipped'])

    def test_fingerprint_only_rechecks_snapshot_and_omits_trials_and_paused_jobs(self):
        jobs = {'1': {'enabled': True, 'needs_reselection': True},
                '2': {'last': {'manual': True, 'status': 'failed'}, 'running': True},
                '3': {'enabled': False, 'resource': {'ready': True}}}
        reads = self.fingerprint_jobs(jobs)
        self.assertEqual(self.summaries(1, 2, 3).json(), {'items': []})
        self.assertEqual(self.upstream.account_reads, 0)
        self.assertEqual(reads.call_count, 1)
        jobs['1'] = {'enabled': True}
        listing = self.upstream.list_accounts

        async def changed():
            jobs['1']['enabled'] = False
            jobs['2'] = {'enabled': True, 'running': True}
            return await listing()

        self.upstream.list_accounts = changed
        self.assertEqual(self.summaries(1, 2).json(), {'items': [{'account_id': 2, 'fingerprint': {
            'enabled': True, 'isolated': False, 'stop_unconfirmed': False, 'running': True, 'skipped': False}}]})
        self.assertEqual(self.upstream.account_reads, 1)
        self.client.headers.clear()
        self.assertEqual(self.summaries(2).status_code, 401)
        self.assertEqual(reads.call_count, 3)

    def test_schedule_summaries_name_plans_with_the_same_fallbacks_as_the_panel(self):
        self.plan(name="")
        shared = self.plan(owner="setup", native_account_id=None, account_ids=[2], name="")
        items = self.summaries(1, 2).json()["items"]
        self.assertEqual([item["name"] for item in items],
                         [self.client.get(self.path).json()["name"], f"规则 #{shared['id']}"])
        self.assertEqual(self.client.get("/_helper/api/accounts/2/schedule").json()["shared_schedule"]["name"], f"规则 #{shared['id']}")

    def test_schedule_summaries_give_text_for_a_plan_without_a_usable_name(self):
        self.plan(name=123)
        shared = self.plan(owner="setup", native_account_id=None, account_ids=[2], name="   ")
        items = self.summaries(1, 2).json()["items"]
        self.assertEqual([(item["mode"], item["name"]) for item in items],
                         [("window", "账号 #1 定时调度"), ("rule", f"规则 #{shared['id']}")])

    def test_schedule_summaries_omit_accounts_without_one_valid_switched_on_plan(self):
        def rule(**changes):
            return partial(self.plan, owner="setup", native_account_id=None, **changes)

        # Each listed case is one of these two, broken in a single way.
        for mode, setups in (("window", [partial(self.plan)]), ("rule", [rule()])):
            self.clear_schedules()
            for setup in setups:
                setup()
            self.assertEqual([item["mode"] for item in self.summaries(1).json()["items"]], [mode])
        cases = [
            ("unmanaged all-day", []),
            ("switched-off own plan", [partial(self.plan, enabled=False)]),
            ("paused rule only", [rule(enabled=False)]),
            ("own plan with an unknown timezone", [partial(self.plan, timezone="Not/AZone")]),
            ("own plan whose start equals its end", [partial(self.plan, start="09:00", end="09:00")]),
            ("rule with a malformed time", [rule(start="25:00")]),
            ("rule without weekdays", [rule(weekdays=[])]),
            ("rule with a weekday out of range", [rule(weekdays=[7])]),
            ("rule with a repeated weekday", [rule(weekdays=[4, 4])]),
            ("rule with a string weekday", [rule(weekdays=["4"])]),
            # ownership() matches IDs by equality, where True and 1.0 equal 1.
            ("rule with a boolean account ID", [rule(account_ids=[True])]),
            ("rule with a float account ID", [rule(account_ids=[1.0])]),
            ("rule with a repeated account ID", [rule(account_ids=[1, 1])]),
            ("own plan plus a rule", [partial(self.plan), rule()]),
            ("switched-off own plan plus a rule", [partial(self.plan, enabled=False), rule()]),
            ("two rules", [rule(name="A"), rule(name="B")]),
            ("two own plans", [partial(self.plan), partial(self.plan)]),
            ("own plan that claims another account", [partial(self.plan, native_account_id=2)]),
            ("own plan that lists another account", [partial(self.plan, account_ids=[2])]),
            # The scheduler cannot run these, so no window is invented for them either.
            ("own plan without a start", [self.record("start")]),
            ("own plan without an end", [self.record("end")]),
            ("rule without a timezone", [self.record("timezone", owner="setup", native_account_id=None)]),
            ("rule with no weekdays saved", [self.record("weekdays", owner="setup", native_account_id=None)]),
        ]
        for label, setups in cases:
            with self.subTest(label):
                self.clear_schedules()
                for setup in setups:
                    setup()
                self.assertEqual(self.summaries(1).json(), {"items": []})
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(self.store.audits(), [])
        # A corrupt record only removes its own account; the rest of the batch is still answered.
        self.clear_schedules()
        self.record("start", name="Broken")()
        rule(name="共享夜间", account_ids=[2])()
        self.assertEqual(self.summaries(1, 2).json()["items"], [
            {"account_id": 2, "mode": "rule", "name": "共享夜间", "start": "23:00", "end": "09:00",
             "timezone": "Asia/Shanghai", "weekdays": list(range(7))}])

    def test_schedule_summaries_need_the_saved_boolean_switch(self):
        # The scheduler acts on any truthy ``enabled``, but only the saved boolean is a plan switched
        # on. A stored string or number is corrupt data, and it hides nothing else in the batch.
        rule = partial(self.plan, owner="setup", native_account_id=None)
        for mode, plan in (("window", partial(self.plan)), ("rule", rule)):
            for enabled in ("false", "true", 1):
                with self.subTest(mode=mode, enabled=enabled):
                    self.clear_schedules()
                    plan(enabled=enabled)
                    self.plan(native_account_id=2, account_ids=[2], name="夜间主力账号")
                    self.assertEqual(self.summaries(1, 2).json()["items"], [
                        {"account_id": 2, "mode": "window", "name": "夜间主力账号", "start": "23:00",
                         "end": "09:00", "timezone": "Asia/Shanghai", "weekdays": list(range(7))}])

    def test_schedule_summaries_batch_is_bounded_before_duplicates_are_merged(self):
        self.plan()
        path = self.summaries_path + "?"
        hundred = path + "&".join(f"account_id={n}" for n in range(1, 101))
        self.assertEqual(self.client.get(hundred).status_code, 200)
        # The cap counts the raw values, so a 101st is refused even though it repeats one.
        self.assertEqual(self.client.get(hundred + "&account_id=1").status_code, 422)
        repeated = path + "&".join(["account_id=1"] * 100)
        items = self.client.get(repeated).json()["items"]
        self.assertEqual([item["account_id"] for item in items], [1])
        for query in ("", "account_id=", "account_id=abc", "account_id=1e3", "account_id=0", "account_id=-1",
                      "account_id=9007199254740992", "account_id=1&account_id=x", "account_id%5B%5D=1"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(path + query).status_code, 422)
        self.assertEqual(self.upstream.account_reads, 2)
        # The largest ID JavaScript represents exactly is in range; unknown IDs are simply omitted.
        # Nothing in this batch could produce a marker, so no account listing is paged at all.
        edge = path + "account_id=9007199254740991&account_id=2&other=ignored"
        self.assertEqual(self.client.get(edge).json(), {"items": []})
        self.assertEqual(self.upstream.account_reads, 2)

    def test_schedule_summaries_require_a_verified_administrator(self):
        self.plan()
        self.client.headers.clear()
        self.assertEqual(self.summaries(1).status_code, 401)
        self.assertEqual(self.upstream.account_reads, 0)

    def test_schedule_summaries_never_wait_for_the_engine_tick_lock(self):
        class LockSpy:
            entered = 0

            async def __aenter__(self):
                self.entered += 1

            async def __aexit__(self, *exc):
                return False

        spy = LockSpy()
        self.engine._tick_lock = spy
        # Neither the early return without candidates nor the read with one waits on the tick lock.
        self.assertEqual(self.summaries(1).status_code, 200)
        self.plan()
        self.assertEqual(self.summaries(1).status_code, 200)
        self.assertEqual(spy.entered, 0)
        # The per-account panel read keeps serialising with the engine, as before.
        self.assertEqual(self.client.get(self.path).status_code, 200)
        self.assertEqual(spy.entered, 1)

    def test_schedule_summaries_failed_listing_is_not_reported_as_no_plan(self):
        self.plan()

        async def failing():
            raise RuntimeError("secret administrative credential")

        self.upstream.list_accounts = failing
        with TestClient(self.app, raise_server_exceptions=False) as client:
            client.headers.update({"Authorization": "Bearer verified-admin"})
            response = client.get(self.summaries_path + "?account_id=1")
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("items", response.text)
        self.assertNotIn("secret", response.text)

    def test_schedule_summaries_without_candidates_never_page_the_account_listing(self):
        # Nothing in these batches could ever produce a marker, so the upstream account list is not
        # read at all: that is the whole point of asking the local plans first.
        for label, setups in (
            ("no plans at all", []),
            ("plans for other accounts only",
             [partial(self.plan, account_ids=[2], native_account_id=2)]),
            ("switched-off own plan", [partial(self.plan, enabled=False)]),
            ("invalid own plan", [partial(self.plan, start="09:00", end="09:00")]),
            ("conflicting own plan and rule",
             [partial(self.plan), partial(self.plan, owner="setup", native_account_id=None)]),
        ):
            with self.subTest(label):
                self.clear_schedules()
                for setup in setups:
                    setup()
                before = self.upstream.account_reads
                self.assertEqual(self.summaries(1).json(), {"items": []})
                self.assertEqual(self.upstream.account_reads, before)
        # As soon as one valid candidate exists in the batch, the live listing is read once.
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(self.store.audits(), [])
        self.clear_schedules()
        self.plan(account_ids=[2], native_account_id=2)
        before = self.upstream.account_reads
        self.assertEqual([item["account_id"] for item in self.summaries(2).json()["items"]], [2])
        self.assertEqual(self.upstream.account_reads, before + 1)

    def test_schedule_summaries_recheck_plans_edited_while_the_listing_is_in_flight(self):
        # The first snapshot names a candidate, so the listing is read. Everything the answer reports
        # is judged again against the plans saved after that listing, never the stale first snapshot.
        blocking = asyncio.Event()

        async def slow():
            blocking.set()
            await asyncio.sleep(0.05)
            return deepcopy(self.upstream.accounts)

        async def run(mutate):
            blocking.clear()
            self.upstream.list_accounts = slow

            async def edit():
                await blocking.wait()
                mutate()

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://t",
                                         headers={"Authorization": "Bearer verified-admin"}) as client:
                reading = asyncio.create_task(client.get(self.summaries_path + "?account_id=1&account_id=2"))
                editing = asyncio.create_task(edit())
                response = await reading
                await editing
            return response

        self.plan(native_account_id=1, account_ids=[1], name="夜间主力账号")

        def disable():
            plan = next(row for row in self.store.list("schedules") if row.get("native_account_id") == 1)
            self.store.update("schedules", plan["id"], {"enabled": False})

        response = asyncio.run(run(disable))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"items": []}, "the switched-off plan is no marker")

        self.clear_schedules()
        self.plan(native_account_id=1, account_ids=[1], name="夜间主力账号")

        def create():
            self.plan(native_account_id=2, account_ids=[2], name="新增夜间")

        response = asyncio.run(run(create))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([item["account_id"] for item in response.json()["items"]], [1, 2],
                         "the plan saved during the wait is honoured as well")

    def test_schedule_summaries_follow_the_saved_schedule_without_a_stale_marker(self):
        rule = self.plan(owner="setup", native_account_id=None, account_ids=[2], name="夜间规则")
        self.assertEqual(self.summaries(1).json(), {"items": []})
        saved = self.client.put(self.path, json=self.window(name="夜间主力账号"))
        self.assertEqual(saved.status_code, 200, saved.text)
        items = self.summaries(1).json()["items"]
        self.assertEqual([(item["mode"], item["name"]) for item in items], [("window", "夜间主力账号")])
        applied = self.client.put(self.path, json={"mode": "rule", "schedule_id": rule["id"]})
        self.assertEqual(applied.status_code, 200, applied.text)
        self.assertEqual(self.summaries(1).json()["items"], [
            {"account_id": 1, "mode": "rule", "name": "夜间规则", "start": "23:00", "end": "09:00",
             "timezone": "Asia/Shanghai", "weekdays": list(range(7))}])
        left = self.client.put(self.path, json={"mode": "all_day", "remove_from_schedule_id": rule["id"]})
        self.assertEqual(left.status_code, 200, left.text)
        self.assertEqual(self.summaries(1).json(), {"items": []})

    def test_user_get_exposes_saved_email_templates(self):
        tpl = self.store.create("email_templates", {"name": "维护预告", "subject": "你好 {username}", "body": "邮箱 {email}"})
        user = self.client.get("/_helper/api/users/7").json()
        self.assertIn("templates", user)
        custom = [t for t in user["templates"] if not t["builtin"]]
        builtin = [t for t in user["templates"] if t["builtin"]]
        self.assertEqual(len(custom), 1)
        self.assertGreaterEqual(len(builtin), 1)
        self.assertEqual(custom[0]["id"], str(tpl["id"]))
        self.assertEqual(custom[0]["name"], "维护预告")

    def test_user_detail_returns_the_wallet_balance_only_as_a_finite_number(self):
        # Go marshals whole float64 amounts without decimals, so integers are the common shape upstream.
        for value in (12.5, 7, 0, -2):
            with self.subTest(value=value):
                self.upstream.users[7]["balance"] = value
                self.assertEqual(self.client.get("/_helper/api/users/7").json()["balance"], value)
        for value in (None, "n/a", "12.5", True, float("nan"), float("inf"), [1], 10 ** 400):
            with self.subTest(value=value):
                self.upstream.users[7]["balance"] = value
                response = self.client.get("/_helper/api/users/7")
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("balance", response.json())

    def test_native_builtin_preview_tint_and_sent_snapshot_share_the_sending_site(self):
        site, other = "https://a.test", "https://b.test"
        self.config.sub2api_url = site + "/"
        template_id = "builtin:maintenance"
        template = set_builtin(self.store, site, template_id, {
            "name": "提前维护", "subject": "通知 {username}", "body": "请留意 {email}", "color": "green"})
        self.assertIn(template, self.client.get("/_helper/api/users/7").json()["templates"])
        sent = {"subject": "通知 Alice", "body": "请留意 current@example.test\n<手动补充>"}
        send = self.mailer.send

        async def during_send(*args):
            await send(*args)
            set_builtin(self.store, site, template_id, None)
            self.config.sub2api_url = other

        self.mailer.send = during_send
        response = self.client.post("/_helper/api/users/7/email", json=sent | {"template_id": template_id})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.mailer.sent, [("current@example.test", sent["subject"], sent["body"])])
        self.assertNotIn(template, self.client.get("/_helper/api/users/7").json()["templates"])
        mark = self.store.mail_summaries(scope=site)[7]
        self.assertEqual((mark["tone"], mark["tone_label"]), ("green", "已发模板邮件「提前维护」"))
        row, = self.store.mail_history_page(scope=site)["items"]
        self.assertIs(row["has_content"], True)
        self.assertIsNone(self.store.mail_content(other, row["id"]))
        self.store.clear_mail_marks(scope=site, user_id=7)
        self.assertEqual(self.store.mail_content(site, row["id"]), sent)
        self.assertNotIn("手动补充", str(self.store.audits()))

    def test_native_send_email_records_history_only_on_success_without_body_in_list(self):
        self.mailer.error = MailDeliveryError(retryable=True)
        self.assertEqual(
            self.client.post("/_helper/api/users/7/email", json={"subject": "失败主题", "body": "敏感正文"}).status_code,
            502,
        )
        self.assertEqual(self.store.mail_history_page()["total"], 0)
        self.mailer.error = None
        ok = self.client.post("/_helper/api/users/7/email", json={"subject": "原生提醒", "body": "敏感正文"})
        self.assertEqual(ok.status_code, 200)
        page = self.store.mail_history_page()
        self.assertEqual(page["total"], 1)
        row = page["items"][0]
        self.assertEqual(row["kind"], "manual_native")
        self.assertEqual(row["user_id"], 7)
        self.assertEqual(row["recipient"], "current@example.test")
        self.assertEqual(row["username"], "Alice")
        self.assertEqual(row["subject"], "原生提醒")
        self.assertEqual(row["actor_id"], 99)
        self.assertNotIn("body", row)
        self.assertNotIn("敏感正文", str(row))
        self.assertEqual(self.store.mail_content("", row["id"]), {"subject": "原生提醒", "body": "敏感正文"})

    def test_template_mail_tints_the_row_by_the_servers_colour_for_that_template_only(self):
        saved = self.store.create("email_templates", {"name": "续费提醒", "subject": "s", "body": "b", "color": "red"})
        old = self.store.create("email_templates", {"name": "旧模板", "subject": "s", "body": "b"})  # saved before colours
        templates = {t["id"]: t["color"] for t in self.client.get("/_helper/api/users/7").json()["templates"]}
        self.assertEqual(templates[str(saved["id"])], "red")
        self.assertEqual(templates[str(old["id"])], "gray")
        self.assertEqual((templates["builtin:inactive"], templates["builtin:maintenance"]), ("yellow", "gray"))

        def send(template_id=None):
            body = {"subject": "主题", "body": "正文"} | ({"template_id": template_id} if template_id is not None else {})
            return self.client.post("/_helper/api/users/7/email", json=body)

        self.assertEqual(send().status_code, 200)
        self.assertIsNone(self.store.mail_summaries()[7]["tone"], "free-form mail leaves the row alone")
        self.assertEqual(send(str(saved["id"])).status_code, 200)
        state = self.store.mail_summaries()[7]
        self.assertEqual((state["tone"], state["tone_label"]), ("red", "已发模板邮件「续费提醒」"))
        self.assertEqual(send(str(old["id"])).status_code, 200)
        self.assertEqual(self.store.mail_summaries()[7]["tone"], "gray")
        # A template deleted while the dialog was open, or an id that never existed: the mail still goes out, untinted.
        self.store.delete("email_templates", saved["id"])
        for gone in (str(saved["id"]), "builtin:missing", "not-an-id"):
            self.assertEqual(send(gone).status_code, 200, gone)
        self.assertEqual(self.store.mail_summaries()[7]["tone"], "gray", "the previous tint stands")
        self.assertEqual(self.client.post("/_helper/api/users/7/email", json={"subject": "s", "body": "b", "color": "red"}).status_code, 422,
                         "a browser can never name the colour")

    def test_clear_mail_marks_native_requires_admin_a_visible_user_and_touches_only_marks(self):
        self.store.record_mail(kind="idle_reminder", user_id=7, recipient="current@example.test", username="Alice",
                               rule_id=3, rule_name="闲置30天", subject="主题", at="2026-12-01T00:00:00+00:00")
        self.store.ledger_set("rule:3:user:7:usage:abc", {"status": "done", "email_sent": True, "at": "2026-12-01T00:00:00+00:00"})
        path = "/_helper/api/users/7/mail-marks/clear"
        self.assertEqual(self.client.post(path, headers={"Authorization": "Bearer nope"}).status_code, 401)
        # An id the upstream does not confirm stops before anything is written (same 502 as the other user actions).
        self.assertEqual(self.client.post("/_helper/api/users/999/mail-marks/clear").status_code, 502)
        self.assertEqual(self.store.mail_summaries(user_ids=[999]), {})
        self.assertIn(7, self.store.mail_summaries())
        response = self.client.post(path)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"ok": True, "cleared": True, "reminded": True, "count": 1})
        self.assertNotIn(7, self.store.mail_summaries())
        self.assertEqual(self.store.mail_history_page(user_id=7)["total"], 1)
        self.assertEqual(self.store.ledger_get("rule:3:user:7:usage:abc")["status"], "done")
        self.assertIn(("native.mail_marks_clear", 60), self.limits)
        self.assertEqual([a for a in self.store.audits() if a["action"] == "native.user.mail_marks_clear"][0]["target"], "7")

    def test_user_mail_summaries_batch_visibility_narrow_projection_cap_and_zero_writes(self):
        self.upstream.users[8] = {"id": 8, "username": "Bob", "email": "bob@example.test", "role": "user", "status": "active"}
        self.store.record_mail(kind="idle_reminder", user_id=7, recipient="current@example.test",
                               username="Alice", rule_id=3, rule_name="闲置30天", subject="私密主题A",
                               at="2026-12-01T00:00:00+00:00")
        self.store.record_mail(kind="reminder_test", user_id=7, recipient="current@example.test",
                               username="Alice", rule_id=3, rule_name="闲置30天", subject="私密主题B",
                               at="2026-12-02T00:00:00+00:00")
        self.store.record_mail(kind="manual_console", user_id=8, recipient="bob@example.test",
                               username="Bob", subject="手工通知", at="2026-12-03T00:00:00+00:00")
        self.store.record_mail(kind="idle_reminder", user_id=999, recipient="hidden@example.test",
                               rule_id=1, rule_name="不可见", subject="不可见", at="2026-12-04T00:00:00+00:00")

        class LockSpy:
            entered = 0

            async def __aenter__(self):
                self.entered += 1

            async def __aexit__(self, *exc):
                return False

        spy = LockSpy()
        self.engine._tick_lock = spy
        path = "/_helper/api/users/mail-summaries"
        response = self.client.get(path, params=[("user_id", "8"), ("user_id", "7"), ("user_id", "7"), ("user_id", "999")])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(spy.entered, 0, "read-only mail summaries must not wait on tick lock")
        self.assertEqual(self.upstream.user_list_reads, 1)
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(self.store.audits(), [])
        body = response.json()
        self.assertEqual([item["user_id"] for item in body["items"]], [8, 7])
        self.assertEqual(body["items"][0], {
            "user_id": 8, "reminded": False, "kind": "manual_console",
            "idle_reminder": None, "reminder_test": None,
            "at": "2026-12-03T00:00:00+00:00", "count": 1,
            # A free-form manual mail records no tint.
            "tone": None, "tone_label": "", "tone_at": "", "source": "", "has_mail": True,
        })
        self.assertEqual(body["items"][1], {
            "user_id": 7, "reminded": True, "kind": "reminder_test",
            "idle_reminder": {"rule_id": 3, "rule_name": "闲置30天", "at": "2026-12-01T00:00:00+00:00"},
            "reminder_test": {"rule_id": 3, "rule_name": "闲置30天", "at": "2026-12-02T00:00:00+00:00"},
            "at": "2026-12-02T00:00:00+00:00", "count": 2,
            "tone": "yellow", "tone_label": "已发测试提醒（闲置30天）", "tone_at": "2026-12-02T00:00:00+00:00",
            "source": "mail", "has_mail": True,
        })
        for forbidden in ("current@example.test", "bob@example.test", "hidden@example.test", "私密主题A", "手工通知", "Alice", "Bob"):
            self.assertNotIn(forbidden, response.text)

        # Batch cap 100 and validation
        hundred = path + "?" + "&".join(f"user_id={n}" for n in range(1, 101))
        self.assertEqual(self.client.get(hundred).status_code, 200)
        self.assertEqual(self.client.get(hundred + "&user_id=7").status_code, 422)
        for query in ("", "user_id=0", "user_id=-1", "user_id=abc", "user_id=9007199254740992"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(path + "?" + query).status_code, 422)

        # Auth required
        reads_before = self.upstream.user_list_reads
        self.client.headers.clear()
        self.assertEqual(self.client.get(path + "?user_id=7").status_code, 401)
        self.assertEqual(self.upstream.user_list_reads, reads_before)
        self.assertEqual(self.upstream.writes, [])

    def flag_user(self, uid=7, balance="1", spent="3"):
        now = datetime.now(timezone.utc)
        rule = next(iter(self.store.list("automations")), None) or self.store.create(
            "automations", {"name": "余额", "type": "balance_below_usage", "enabled": True, "color": "green", "timezone": "Asia/Shanghai"})
        self.store.record_balance_scan(rule_id=rule["id"], site="", zone="Asia/Shanghai", now=now, truncated=False, cleared=set(),
                                       day=now.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat(),
                                       flagged=[{"user_id": uid, "balance": balance, "spent": spent}])

    def test_balance_rows_are_rechecked_live_with_one_shared_listing_and_a_targeted_refresh(self):
        self.flag_user()
        self.upstream.users[7]["balance"] = 1
        path = "/_helper/api/users/mail-summaries"
        item = self.client.get(path, params=[("user_id", 7)]).json()["items"][0]
        self.assertEqual((item["tone"], item["source"], item["has_mail"]), ("green", "balance", False))
        self.assertTrue(item["balance_flag_id"])
        self.assertTrue(item["balance_expires_at"].endswith("+00:00"))
        self.assertEqual(item["tone_label"], "余额 $1 低于今日总消耗（含订阅） $3")
        # Top-ups below the usage keep the tint and update the amount; a snapshot is shared, not repeated.
        self.upstream.users[7]["balance"] = 2
        self.assertEqual(self.client.get(path, params=[("user_id", 7)]).json()["items"][0]["tone_label"], "余额 $1 低于今日总消耗（含订阅） $3",
                         "a seconds-old shared snapshot")
        self.assertEqual(self.upstream.user_list_reads, 1)
        # Refresh asks the upstream for that one user only and invalidates the snapshot.
        refreshed = self.client.get(path, params=[("user_id", 7), ("refresh", "true")]).json()["items"][0]
        self.assertEqual(refreshed["tone_label"], "余额 $2 低于今日总消耗（含订阅） $3")
        self.assertEqual((self.upstream.user_list_reads, self.upstream.user_reads), (1, 1))
        self.upstream.users[7]["balance"] = 3
        self.assertEqual(self.client.get(path, params=[("user_id", 7), ("refresh", "true")]).json()["items"], [])
        self.upstream.users[7]["balance"] = 2.5
        self.assertEqual(self.client.get(path, params=[("user_id", 7)]).json()["items"][0]["tone_label"], "余额 $2.5 低于今日总消耗（含订阅） $3")
        self.assertEqual(self.client.get(path, params=[("user_id", 7), ("user_id", 8), ("refresh", "true")]).status_code, 422)
        self.assertEqual(self.client.get(path, params=[("user_id", 999), ("refresh", "true")]).json(), {"items": []})
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(self.store.audits(), [])

    def test_balance_dismiss_is_local_idempotent_and_fails_on_a_stale_target(self):
        self.flag_user()
        self.upstream.users[7]["balance"] = 1
        path = "/_helper/api/users/mail-summaries"
        flag_id = self.client.get(path, params=[("user_id", 7)]).json()["items"][0]["balance_flag_id"]
        dismiss = "/_helper/api/users/7/balance-flag/dismiss"
        self.assertEqual(self.client.post(dismiss, json={"balance_flag_id": flag_id}, headers={"Authorization": "Bearer nope"}).status_code, 401)
        for bad in ({}, {"balance_flag_id": ""}, {"balance_flag_id": "x y"}, {"balance_flag_id": flag_id, "tone": "red"}):
            self.assertEqual(self.client.post(dismiss, json=bad).status_code, 422)
        self.assertEqual(self.client.post(dismiss, json={"balance_flag_id": "stale"}).status_code, 409)
        self.assertEqual(self.client.post("/_helper/api/users/999/balance-flag/dismiss", json={"balance_flag_id": flag_id}).status_code, 502)
        # A wallet that already covers the usage makes the target stale too.
        self.upstream.users[7]["balance"] = 3
        self.assertEqual(self.client.post(dismiss, json={"balance_flag_id": flag_id}).status_code, 409)
        self.upstream.users[7]["balance"] = 1
        self.store.record_mail(kind="idle_reminder", user_id=7, rule_id=1, rule_name="r", subject="s", at="2026-12-01T00:00:00+00:00")
        done = self.client.post(dismiss, json={"balance_flag_id": flag_id})
        self.assertEqual((done.status_code, done.json()), (200, {"ok": True}))
        self.assertEqual(self.upstream.writes, [])
        self.assertIn(("native.balance_flag_dismiss", 60), self.limits)
        self.upstream.users[7]["balance"] = 1.5  # snapshot may still be fresh; the mail tint returns, the balance mark does not
        item = self.client.get(path, params=[("user_id", 7), ("refresh", "true")]).json()["items"][0]
        self.assertEqual((item["source"], item["tone"], item["has_mail"]), ("mail", "yellow", True))
        self.assertNotIn("balance_flag_id", item)
        self.assertEqual(self.store.mail_summaries()[7]["count"], 1, "mail marks and history untouched")
        self.assertEqual(self.client.post(dismiss, json={"balance_flag_id": flag_id}).status_code, 200, "repeating is harmless")

    def test_concurrent_summary_reads_share_one_listing(self):
        self.flag_user()
        calls = []
        original = self.upstream.list_users

        async def slow():
            calls.append(1)
            await asyncio.sleep(0.05)
            return await original()

        self.upstream.list_users = slow

        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://t",
                                         headers={"Authorization": "Bearer verified-admin"}) as client:
                return await asyncio.gather(*(client.get("/_helper/api/users/mail-summaries", params=[("user_id", 7)]) for _ in range(5)))

        responses = asyncio.run(run())
        self.assertEqual([r.status_code for r in responses], [200] * 5)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()

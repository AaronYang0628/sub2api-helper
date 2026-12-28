import asyncio
from copy import deepcopy
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from helper.config import Config
from helper.email_templates import set_builtin
from helper.engine import Engine, eligible_user, in_window, render
from helper.mailer import MailDeliveryError, MailNotSent, PROBLEM_TEXT
from helper.store import BALANCE_USAGE_BASIS, Store


NOW = datetime(2026, 11, 17, 15, 0, tzinfo=timezone.utc)  # Tuesday 23:00 Shanghai
OLD = "2026-10-01T00:00:00Z"


class Upstream:
    def __init__(self):
        self.accounts = [{"id": 1, "schedulable": False}, {"id": 2, "schedulable": False}]
        self.users = [{"id": 7, "username": "user", "email": "user@example.test", "status": "active", "role": "user", "last_used_at": OLD}]
        self.writes = []
        self.disable_failures = 0
        self.account_failures = set()
        self.fresh_usage = None
        self.after_mail_usage = None
        self.fresh_fields = {}  # user id -> fields that differ on the fresh per-user read
        self.reads = 0

    async def list_accounts(self):
        return deepcopy(self.accounts)

    async def set_schedulable(self, account_id, enabled):
        if account_id in self.account_failures:
            raise RuntimeError("upstream failure")
        self.writes.append(("account", account_id, enabled))
        next(a for a in self.accounts if a["id"] == account_id)["schedulable"] = enabled

    async def list_users(self):
        return deepcopy(self.users)

    async def get_user(self, user_id):
        self.reads += 1
        user = deepcopy(next(u for u in self.users if u["id"] == user_id))
        if self.fresh_usage:
            user["last_used_at"] = self.fresh_usage
        if self.after_mail_usage and self.reads >= 2:
            user["last_used_at"] = self.after_mail_usage
        user.update(self.fresh_fields.get(user_id, {}))
        return user

    async def set_user_status(self, user_id, status):
        if self.disable_failures:
            self.disable_failures -= 1
            raise RuntimeError("temporarily unavailable")
        self.writes.append(("user", user_id, status))
        next(u for u in self.users if u["id"] == user_id)["status"] = status


class Mailer:
    configured = True

    def __init__(self):
        self.sent = []
        self.error = None

    async def status(self):
        problem = None if self.configured else "not_configured"
        return {"configured": self.configured, "source": "legacy" if self.configured else None,
                "problem": problem, "problem_text": PROBLEM_TEXT.get(problem)}

    async def send(self, to, subject, body):
        if self.error:
            raise self.error
        self.sent.append((to, subject, body))


class WindowTests(unittest.TestCase):
    def schedule(self, **kwargs):
        return {"start": "23:00", "end": "09:00", "timezone": "Asia/Shanghai", "weekdays": [1]} | kwargs

    def test_overnight_boundaries_and_opening_weekday(self):
        schedule = self.schedule()
        self.assertFalse(in_window(schedule, datetime(2026, 11, 17, 14, 59, 59, tzinfo=timezone.utc)))
        self.assertTrue(in_window(schedule, NOW))
        self.assertTrue(in_window(schedule, datetime(2026, 11, 18, 0, 59, 59, tzinfo=timezone.utc)))
        self.assertFalse(in_window(schedule, datetime(2026, 11, 18, 1, 0, tzinfo=timezone.utc)))
        self.assertFalse(in_window(schedule, datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)))

    def test_same_day_start_inclusive_end_exclusive(self):
        schedule = self.schedule(start="09:00", end="18:00")
        self.assertTrue(in_window(schedule, datetime(2026, 11, 17, 1, 0, tzinfo=timezone.utc)))
        self.assertFalse(in_window(schedule, datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc)))

    def test_dst_uses_local_wall_clock(self):
        schedule = self.schedule(start="01:00", end="03:00", timezone="America/New_York", weekdays=[6])
        self.assertTrue(in_window(schedule, datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)))
        self.assertTrue(in_window(schedule, datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)))
        self.assertFalse(in_window(schedule, datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)))

    def test_naive_time_and_equal_window_rejected(self):
        with self.assertRaises(ValueError):
            in_window(self.schedule(), datetime(2026, 11, 17))
        with self.assertRaises(ValueError):
            in_window(self.schedule(end="23:00"), NOW)

    def test_missing_usage_never_falls_back_to_created_or_panel_activity(self):
        user = {"status": "active", "role": "user", "created_at": OLD, "last_active_at": OLD}
        self.assertIsNone(eligible_user(user, {"days": 30}, NOW))
        user["last_used_at"] = "invalid"
        self.assertIsNone(eligible_user(user, {"days": 30}, NOW))


class RenderTests(unittest.TestCase):
    def test_render_substitutes_wallet_balance_and_never_invents_one(self):
        # Upstream sends a float64 that arrives as int for whole amounts; a broken or absent value stays empty.
        for value, expected in ((12.5, "12.50"), ("7", "7.00"), (0, "0.00"), (-0.0, "0.00"), (-2, "-2.00"), (None, ""),
                               ("n/a", ""), ([], ""), (True, ""), ("nan", ""), (float("inf"), ""), ("", "")):
            with self.subTest(value=value):
                self.assertEqual(render("余额 {balance}。", {"balance": value}, {}), "余额 " + expected + "。")
        self.assertEqual(render("{balance}", {}, {}), "")


class ConfigTests(unittest.TestCase):
    def config(self, **changes):
        environment = {
            "HELPER_ADMIN_TOKEN": "local-admin-token-very-secret",
            "SUB2API_ADMIN_KEY": "upstream-secret-key",
            "SUB2API_URL": "https://sub2api.example.test",
            "TZ": "Asia/Shanghai",
        } | changes
        with patch.dict("os.environ", environment, clear=True):
            return Config.from_env()

    def test_environment_validated_without_exposing_credentials(self):
        cfg = self.config(SMTP_PASSWORD="smtp-secret-password")
        self.assertEqual(cfg.timezone, "Asia/Shanghai")
        self.assertEqual(cfg.smtp_tls, "starttls")
        for secret in ("local-admin-token-very-secret", "upstream-secret-key", "smtp-secret-password"):
            self.assertNotIn(secret, repr(cfg))

    def test_gallery_wait_deadline_is_bounded_and_does_not_echo_invalid_values(self):
        self.assertEqual(self.config().gallery_timeout_seconds, 240)
        for value in ("30", "600", "900"):
            self.assertEqual(self.config(HELPER_GALLERY_TIMEOUT_SECONDS=value).gallery_timeout_seconds, int(value))
        for value in ("0", "29", "901", "bad-secret-value", "1.5"):
            with self.subTest(value=value), self.assertRaises(ValueError) as error:
                self.config(HELPER_GALLERY_TIMEOUT_SECONDS=value)
            self.assertNotIn("bad-secret-value", str(error.exception))

    def test_plaintext_smtp_and_credential_urls_rejected(self):
        for changes in (
            {"SUB2API_URL": "https://user:password@example.test"},
            {"SUB2API_URL": "https://example.test?apikey=secret"},
            {"SMTP_TLS": "none"},
            {"SMTP_HOST": "smtp.example.test"},
            {"TZ": "made-up/timezone"},
            {"HELPER_ADMIN_TOKEN": "short"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.config(**changes)


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "helper.db")
        self.store = Store(self.path)
        self.upstream = Upstream()
        self.mailer = Mailer()
        self.engine = Engine(self.store, self.upstream, self.mailer)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def schedule(self, **kwargs):
        return self.store.create("schedules", {
            "enabled": True, "account_ids": [1], "start": "23:00", "end": "09:00",
            "timezone": "Asia/Shanghai", "weekdays": list(range(7)),
        } | kwargs)

    def rule(self, **kwargs):
        return self.store.create("rules", {
            "enabled": True, "days": 30, "disable_after_email": True,
            "subject": "Hello {username}", "body": "{email} inactive for {days} days; last used {last_used_at}",
        } | kwargs)

    async def test_reconciles_on_restart_and_avoids_duplicate_writes(self):
        self.schedule()
        await self.engine.tick(NOW)
        await Engine(self.store, self.upstream, self.mailer).tick(NOW)
        self.assertEqual(self.upstream.writes, [("account", 1, True)])
        await self.engine.tick(datetime(2026, 11, 18, 1, 0, tzinfo=timezone.utc))
        self.assertEqual(self.upstream.writes[-1], ("account", 1, False))

    async def test_disabled_schedule_stops_managing(self):
        self.schedule(enabled=False)
        await self.engine.tick(NOW)
        self.assertEqual(self.upstream.writes, [])

    async def test_account_failure_does_not_block_other_accounts(self):
        schedule = self.schedule(account_ids=[1, 2])
        self.upstream.account_failures.add(1)
        await self.engine.tick(NOW)
        self.assertEqual(self.upstream.writes, [("account", 2, True)])
        self.assertIsNotNone(self.store.get("schedules", schedule["id"])["last_error"])

    async def test_conflicting_saved_schedules_fail_closed(self):
        self.schedule()
        self.schedule()
        await self.engine.tick(NOW)
        self.assertEqual(self.upstream.writes, [])

    async def test_email_then_disable_once_with_persistent_ledger(self):
        self.rule()
        await self.engine.tick(NOW)
        self.assertEqual(len(self.mailer.sent), 1)
        self.assertIn("30 days", self.mailer.sent[0][2])
        self.assertEqual(self.upstream.writes, [("user", 7, "disabled")])
        # Emulate restoring stale upstream state after a process restart.
        self.upstream.users[0]["status"] = "active"
        self.store.close()
        self.store = Store(self.path)
        await Engine(self.store, self.upstream, self.mailer).tick(NOW)
        self.assertEqual(len(self.mailer.sent), 1)
        self.assertEqual(len(self.upstream.writes), 1)

    async def test_disable_retry_does_not_resend_mail(self):
        self.rule()
        self.upstream.disable_failures = 1
        await self.engine.tick(NOW)
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(len(self.mailer.sent), 1)
        await self.engine.tick(NOW)
        self.assertEqual(len(self.mailer.sent), 1)
        self.assertEqual(self.upstream.writes, [("user", 7, "disabled")])

    async def test_ambiguous_email_failure_never_disables_or_resends(self):
        self.rule()
        self.mailer.error = RuntimeError("connection broke after DATA")
        await self.engine.tick(NOW)
        self.mailer.error = None
        await Engine(self.store, self.upstream, self.mailer).tick(NOW)
        self.assertEqual(self.mailer.sent, [])
        self.assertEqual(self.upstream.writes, [])
        self.assertTrue(any(a["action"] == "rule.mail_review" for a in self.store.audits()))

    async def test_definitively_failed_email_retries_after_backoff(self):
        self.rule()
        self.mailer.error = MailDeliveryError(retryable=True)
        await self.engine.tick(NOW)
        self.assertEqual(self.upstream.writes, [])
        self.mailer.error = None
        await self.engine.tick(NOW)
        self.assertEqual(self.mailer.sent, [])
        await self.engine.tick(datetime(2026, 11, 17, 15, 15, tzinfo=timezone.utc))
        self.assertEqual(len(self.mailer.sent), 1)
        self.assertEqual(self.upstream.writes, [("user", 7, "disabled")])

    async def test_usage_change_after_list_prevents_mail_and_disable(self):
        self.rule()
        self.upstream.fresh_usage = NOW.isoformat()
        await self.engine.tick(NOW)
        self.assertEqual(self.mailer.sent, [])
        self.assertEqual(self.upstream.writes, [])

    async def test_usage_change_during_mail_prevents_disable(self):
        self.rule()
        self.upstream.after_mail_usage = NOW.isoformat()
        await self.engine.tick(NOW)
        self.assertEqual(len(self.mailer.sent), 1)
        self.assertEqual(self.upstream.writes, [])

    async def test_only_active_non_admin_users_with_confirmed_usage(self):
        self.rule()
        base = self.upstream.users[0]
        self.upstream.users = [
            base | {"id": 1, "role": "admin"},
            base | {"id": 2, "status": "disabled"},
            base | {"id": 3, "last_used_at": None, "created_at": OLD},
            base | {"id": 4, "last_used_at": "not a date"},
            base | {"id": 5, "last_used_at": "2027-01-01T00:00:00Z"},
            base | {"id": 6, "role": None},
        ]
        await self.engine.tick(NOW)
        self.assertEqual(self.mailer.sent, [])
        self.assertEqual(self.upstream.writes, [])

    async def test_smtp_missing_never_disables(self):
        rule = self.rule()
        self.mailer.configured = False
        await self.engine.tick(NOW)
        self.assertEqual(self.upstream.writes, [])
        self.assertEqual(self.mailer.sent, [])
        self.assertEqual(self.store.get("rules", rule["id"])["last_error"], PROBLEM_TEXT["not_configured"])
        self.assertEqual(self.store.ledger_list("rule:"), {})
        self.assertEqual(self.upstream.reads, 0)

    async def test_mail_preflight_failure_keeps_unreadable_rows_in_the_rule_error(self):
        rule = self.rule()

        class Unreadable(dict):
            def get(self, *args, **kwargs):
                raise RuntimeError("unreadable row")

        base = self.upstream.users[0]
        self.upstream.users = [Unreadable(base | {"id": 9}), base | {"id": 8}]
        self.mailer.configured = False
        await self.engine.tick(NOW)
        self.assertEqual(self.mailer.sent, [])
        self.assertEqual(self.store.get("rules", rule["id"])["last_error"],
                         PROBLEM_TEXT["not_configured"] + "; user 9: RuntimeError")

    async def test_no_eligible_users_skips_mail_preflight_and_marks_run(self):
        rule = self.rule(days=365)
        self.mailer.status = AsyncMock()
        await self.engine.tick(NOW)
        self.mailer.status.assert_not_awaited()
        saved = self.store.get("rules", rule["id"])
        self.assertEqual(saved["last_run_at"], NOW.isoformat())
        self.assertIsNone(saved["last_error"])

    async def test_unreadable_user_row_does_not_mute_the_rest_of_the_rule(self):
        class Unreadable(dict):
            def get(self, *args, **kwargs):
                raise RuntimeError("unreadable row")

        rule = self.rule()
        base = self.upstream.users[0]
        self.upstream.users = [Unreadable(base | {"id": 9}), base | {"id": 8}]
        await self.engine.tick(NOW)
        # The readable user is still reminded and disabled; the bad row is reported on the rule.
        self.assertEqual(len(self.mailer.sent), 1)
        self.assertEqual(self.upstream.writes, [("user", 8, "disabled")])
        self.assertEqual(self.store.get("rules", rule["id"])["last_error"], "user 9: RuntimeError")
        self.assertTrue(any(a["action"] == "rule.user" and a["target"] == "9" for a in self.store.audits()))
        # A rule with nothing but unreadable rows reports them without a mail preflight.
        self.upstream.users = [Unreadable(base | {"id": 10})]
        self.mailer.status = AsyncMock()
        await self.engine.tick(NOW)
        self.mailer.status.assert_not_awaited()
        self.assertEqual(len(self.mailer.sent), 1)
        self.assertEqual(self.store.get("rules", rule["id"])["last_error"], "user 10: RuntimeError")

    async def test_rule_preflight_cache_expires_after_five_minutes(self):
        self.rule()
        self.mailer.configured = False
        self.mailer.status = AsyncMock(wraps=self.mailer.status)
        with patch("helper.engine.monotonic", return_value=10) as clock:
            await self.engine.tick(NOW)
            self.mailer.configured = True
            clock.return_value = 309
            await self.engine.tick(NOW + timedelta(seconds=299))
            self.mailer.status.assert_awaited_once()
            self.assertEqual(self.store.ledger_list("rule:"), {})
            clock.return_value = 310
            await self.engine.tick(NOW + timedelta(seconds=300))
        self.assertEqual(self.mailer.status.await_count, 2)
        self.assertEqual(len(self.mailer.sent), 1)

    async def test_resolution_failure_after_preflight_records_configuration_backoff(self):
        self.rule()
        self.mailer.error = MailNotSent("settings_unavailable")
        await self.engine.tick(NOW)
        self.assertEqual(list(self.store.ledger_list("rule:").values()), [{
            "status": "mail_failed", "at": NOW.isoformat(), "reason": "configuration",
            "next_attempt_at": (NOW + timedelta(minutes=15)).isoformat(),
        }])
        self.mailer.error = None
        await self.engine.tick(NOW + timedelta(minutes=14))
        self.assertEqual(self.mailer.sent, [])
        self.assertEqual(self.upstream.writes, [])
        await self.engine.tick(NOW + timedelta(minutes=15))
        self.assertEqual(len(self.mailer.sent), 1)
        self.assertEqual(self.upstream.writes, [("user", 7, "disabled")])

    async def test_mailer_with_only_legacy_configured_attribute(self):
        self.rule()
        legacy = SimpleNamespace(configured=True, send=self.mailer.send)
        await Engine(self.store, self.upstream, legacy).tick(NOW)
        self.assertEqual(len(self.mailer.sent), 1)

    async def test_idle_mail_uses_the_fresh_balance_and_survives_a_garbage_balance(self):
        base = self.upstream.users[0]
        # The list snapshot carries a stale balance; the fresh read before sending carries the real one.
        base["balance"] = 12.5
        self.upstream.users.append(base | {"id": 8, "email": "broken@example.test", "balance": "n/a"})
        self.upstream.fresh_fields[7] = {"balance": 3.25}
        rule = self.rule(body="Balance {balance}; last used {last_used_at}")
        await self.engine.tick(NOW)
        self.assertEqual({to: body for to, _, body in self.mailer.sent}, {
            "user@example.test": "Balance 3.25; last used 2026-10-01T00:00:00Z",
            # An unusable balance leaves the variable empty; the reminder is still sent and the rule not failed.
            "broken@example.test": "Balance ; last used 2026-10-01T00:00:00Z",
        })
        self.assertEqual(self.upstream.writes, [("user", 7, "disabled"), ("user", 8, "disabled")])
        self.assertIsNone(self.store.get("rules", rule["id"])["last_error"])
        self.assertIsNone(self.engine.status["last_error"])

    async def test_idle_reminder_records_mail_history_only_on_success_and_isolates_scopes(self):
        rule = self.rule(name="30天闲置", subject="提醒 {username}", body="已闲置 {days} 天\n收件人 {email}")
        # Configuration failure, retryable SMTP error, and ambiguous error must never record mail history.
        for error in (MailNotSent("settings_unavailable"), MailDeliveryError(retryable=True), MailDeliveryError(retryable=False)):
            store = Store(":memory:")
            upstream, mailer = Upstream(), Mailer()
            mailer.error = error
            r = store.create("rules", {"name": "30天闲置", "days": 30, "enabled": True, "subject": "提醒", "body": "秘密正文", "disable_after_email": False})
            eng = Engine(store, upstream, mailer, site=lambda: "https://site-a.test")
            await eng.tick(NOW)
            self.assertEqual(store.mail_history_page(scope="https://site-a.test")["total"], 0)
            self.assertEqual(store.mail_summaries(scope="https://site-a.test"), {})
            store.close()

        # The same-named manual template must never replace an existing rule or change its tint.
        set_builtin(self.store, "https://site-a.test", "builtin:inactive", {
            "name": "手工", "subject": "手工主题", "body": "手工内容", "color": "red"})
        eng = Engine(self.store, self.upstream, self.mailer, site=lambda: "https://site-a.test/")
        await eng.tick(NOW)
        page = self.store.mail_history_page(scope="https://site-a.test")
        self.assertEqual(page["total"], 1)
        row = page["items"][0]
        self.assertEqual(row["kind"], "idle_reminder")
        self.assertEqual(row["user_id"], 7)
        self.assertEqual(row["recipient"], "user@example.test")
        self.assertEqual(row["username"], "user")
        self.assertEqual(row["rule_id"], rule["id"])
        self.assertEqual(row["rule_name"], "30天闲置")
        self.assertEqual(row["subject"], "提醒 user")
        self.assertNotIn("body", row)
        self.assertIs(row["has_content"], True)
        self.assertNotIn("已闲置", str(page))
        self.assertNotIn("已闲置", str(self.store.audits()))
        self.assertEqual(self.mailer.sent, [("user@example.test", "提醒 user", "已闲置 30 天\n收件人 user@example.test")])
        self.store.update("rules", rule["id"], {"body": "后来修改"})
        self.assertEqual(self.store.mail_content("https://site-a.test", row["id"]),
                         {"subject": self.mailer.sent[0][1], "body": self.mailer.sent[0][2]})
        self.assertIsNone(self.store.mail_content("https://site-b.test", row["id"]))
        cols = {r["name"] for r in self.store._db.execute("PRAGMA table_info(mail_history)").fetchall()}
        self.assertNotIn("body", cols)

        # Home site sees summary; another site scope is isolated.
        summaries_a = self.store.mail_summaries(scope="https://site-a.test")
        self.assertIn(7, summaries_a)
        self.assertTrue(summaries_a[7]["reminded"])
        self.assertEqual(summaries_a[7]["tone"], "yellow")
        self.assertEqual(summaries_a[7]["idle_reminder"]["rule_name"], "30天闲置")
        self.assertEqual(summaries_a[7]["count"], 1)
        self.assertEqual(self.store.mail_summaries(scope="https://site-b.test"), {})
        self.assertEqual(self.store.mail_history_page(scope="https://site-b.test")["total"], 0)

    async def test_idle_archive_failure_retains_sent_state_and_never_retries_delivery(self):
        rule = self.rule(disable_after_email=False)
        key = Path(self.path + ".key")
        key.write_bytes(b"unreadable")
        key.chmod(0o600)
        await self.engine.tick(NOW)
        row, = self.store.mail_history_page()["items"]
        self.assertIs(row["has_content"], False)
        self.assertIsNone(self.store.mail_content("", row["id"]))
        self.assertTrue(self.store.mail_summaries()[7]["reminded"])
        self.assertIsNone(self.store.get("rules", rule["id"])["last_error"])
        state, = self.store.ledger_list("rule:").values()
        self.assertEqual((state["status"], state["email_sent"]), ("done", True))
        await Engine(self.store, self.upstream, self.mailer).tick(NOW + timedelta(days=1))
        self.assertEqual(len(self.mailer.sent), 1)
        self.assertEqual(key.read_bytes(), b"unreadable")

    async def test_snapshot_rollback_does_not_erase_success_history_or_marks(self):
        self.rule(disable_after_email=False)
        self.store._db.execute("""CREATE TRIGGER fail_snapshot BEFORE UPDATE OF content_sealed ON mail_history
                                  BEGIN SELECT RAISE(ROLLBACK, 'snapshot failed'); END""")
        await self.engine.tick(NOW)
        await self.engine.tick(NOW + timedelta(days=1))
        self.assertEqual(len(self.mailer.sent), 1)
        row, = self.store.mail_history_page()["items"]
        self.assertIs(row["has_content"], False)
        self.assertEqual(self.store._db.execute("SELECT count FROM mail_user_marks WHERE user_id=7").fetchone()[0], 1)
        state, = self.store.ledger_list("rule:").values()
        self.assertEqual(state["status"], "done")

    async def test_mail_summaries_backfill_only_confirmed_legacy_ledger_on_home_site_and_survive_pruning(self):
        store = Store(":memory:")
        try:
            rule = store.create("rules", {"name": "历史规则", "days": 30, "enabled": True})
            store.ledger_set(f"rule:{rule['id']}:user:11:usage:aaa", {"status": "done", "email_sent": True, "at": "2026-10-01T00:00:00+00:00"})
            store.ledger_set(f"rule:{rule['id']}:user:12:usage:bbb", {"status": "sending", "at": "2026-10-02T00:00:00+00:00"})
            store.ledger_set(f"rule:{rule['id']}:user:13:usage:ccc", {"status": "mail_failed", "at": "2026-10-03T00:00:00+00:00"})
            store.ledger_set(f"rule:{rule['id']}:user:14:usage:ddd", {"status": "needs_review", "at": "2026-10-04T00:00:00+00:00"})
            store.ledger_set("reminder-test:user:15", {"rule_id": rule["id"], "rule_name": "测试规则", "at": "2026-10-05T00:00:00+00:00"})
            home = store.mail_summaries(scope="https://home.test")
            self.assertEqual(sorted(home), [11, 15])
            self.assertEqual(home[11]["idle_reminder"], {"rule_id": rule["id"], "rule_name": "历史规则", "at": "2026-10-01T00:00:00+00:00"})
            self.assertTrue(home[11]["reminded"])
            self.assertEqual(home[15]["reminder_test"], {"rule_id": rule["id"], "rule_name": "测试规则", "at": "2026-10-05T00:00:00+00:00"})
            self.assertTrue(home[15]["reminded"])
            # Legacy entries never leak to a different upstream site.
            self.assertEqual(store.mail_summaries(scope="https://other.test"), {})
            # Pruning mail_history never drops a user's durable mark.
            with patch("helper.store.MAIL_HISTORY_LIMIT", 3):
                other = store.record_mail(scope="https://other.test", kind="manual_native", user_id=20, body="other")
                old = store.record_mail(scope="https://home.test", kind="idle_reminder", user_id=20,
                                        rule_id=1, rule_name="R1", subject="s0", body="prune me")
                for i in range(5):
                    store.record_mail(scope="https://home.test", kind="manual_console", user_id=30 + i, subject=f"m{i}", body=f"b{i}")
            self.assertEqual(store.mail_history_page(scope="https://home.test")["total"], 3)
            self.assertIsNone(store.mail_content("https://home.test", old["id"]))
            self.assertEqual(store.mail_content("https://other.test", other["id"])["body"], "other")
            after = store.mail_summaries(scope="https://home.test", user_ids=[20])
            self.assertIn(20, after)
            self.assertTrue(after[20]["reminded"])
        finally:
            store.close()

    async def test_clear_mail_marks_resets_one_user_keeps_history_and_ledger_and_counts_from_zero(self):
        site = "https://home.test"
        store = Store(":memory:")
        try:
            rule = store.create("rules", {"name": "历史规则", "days": 30, "enabled": True})
            legacy_key = f"rule:{rule['id']}:user:11:usage:aaa"
            store.ledger_set(legacy_key, {"status": "done", "email_sent": True, "at": "2026-10-01T00:00:00+00:00"})
            store.ledger_set("reminder-test:user:11", {"rule_id": rule["id"], "rule_name": "测试", "at": "2026-10-02T00:00:00+00:00"})
            store.record_mail(scope=site, kind="idle_reminder", user_id=11, rule_id=rule["id"], rule_name="历史规则", subject="s", at="2026-11-01T00:00:00+00:00")
            store.record_mail(scope=site, kind="idle_reminder", user_id=12, rule_id=rule["id"], rule_name="历史规则", subject="s", at="2026-11-01T00:00:00+00:00")
            self.assertTrue(store.mail_summaries(scope=site)[11]["reminded"])
            self.assertIn("11", store.reminder_test_marks(scope=site))

            result = store.clear_mail_marks(scope=site, user_id=11)
            self.assertEqual((result["cleared"], result["reminded"]), (True, True))
            # The row is plain again, in both projections; the neighbour is untouched.
            self.assertNotIn(11, store.mail_summaries(scope=site))
            self.assertNotIn("11", store.reminder_test_marks(scope=site))
            self.assertTrue(store.mail_summaries(scope=site)[12]["reminded"])
            # History is the truthful record and the idempotency ledger must survive: deleting it could re-send.
            self.assertEqual(store.mail_history_page(scope=site, user_id=11)["total"], 1)
            self.assertEqual(store.ledger_get(legacy_key)["status"], "done")
            # Clearing again is harmless and reports nothing to clear.
            self.assertEqual(store.clear_mail_marks(scope=site, user_id=11)["cleared"], False)
            # A later send marks the row again, counting from one rather than from the old total.
            store.record_mail(scope=site, kind="idle_reminder", user_id=11, rule_id=rule["id"], rule_name="历史规则", subject="s2")
            again = store.mail_summaries(scope=site)[11]
            self.assertTrue(again["reminded"])
            self.assertEqual(again["count"], 1)
        finally:
            store.close()

    async def test_clear_mail_marks_is_scoped_to_the_site_and_ignores_offsetless_timestamps(self):
        store = Store(":memory:")
        try:
            store.ledger_set("rule:1:user:21:usage:a", {"status": "done", "email_sent": True, "at": "2026-10-01T08:00:00"})
            store.ledger_set("rule:1:user:21:usage:b", {"status": "done", "email_sent": True, "at": "not a time"})
            self.assertTrue(store.mail_summaries(scope="https://home.test")[21]["reminded"])
            store.clear_mail_marks(scope="https://home.test", user_id=21)
            self.assertNotIn(21, store.mail_summaries(scope="https://home.test"))
            # A legacy row stamped after the clear shows again; an unreadable stamp never does.
            store.ledger_set("rule:1:user:21:usage:c", {"status": "done", "email_sent": True, "at": "2999-01-01T00:00:00+00:00"})
            self.assertEqual(store.mail_summaries(scope="https://home.test")[21]["count"], 1)
            # Another site never saw the legacy rows, so a clear there neither shows nor hides anything here.
            store.clear_mail_marks(scope="https://other.test", user_id=21)
            self.assertEqual(store.mail_summaries(scope="https://home.test")[21]["count"], 1)
        finally:
            store.close()

    async def test_template_mail_tints_the_row_free_form_does_not_and_reminders_are_yellow(self):
        site = "https://home.test"
        store = Store(":memory:")
        try:
            # A free-form manual mail leaves no tint (the row is still recorded for the history and count).
            store.record_mail(scope=site, kind="manual_native", user_id=1, subject="x", at="2026-11-01T00:00:00+00:00")
            plain = store.mail_summaries(scope=site)[1]
            self.assertEqual((plain["tone"], plain["tone_label"], plain["count"]), (None, "", 1))
            # A template mail carries the template's tone; the latest toned mail wins.
            store.record_mail(scope=site, kind="manual_native", user_id=1, subject="x", tone="gray", tone_label="已发模板邮件「A」", at="2026-11-02T00:00:00+00:00")
            store.record_mail(scope=site, kind="manual_console", user_id=1, subject="x", tone="blue", tone_label="已发模板邮件「B」", at="2026-11-03T00:00:00+00:00")
            self.assertEqual(store.mail_summaries(scope=site)[1]["tone"], "blue")
            # A later free-form mail does not erase it.
            store.record_mail(scope=site, kind="manual_native", user_id=1, subject="x", at="2026-11-04T00:00:00+00:00")
            kept = store.mail_summaries(scope=site)[1]
            self.assertEqual((kept["tone"], kept["tone_label"], kept["count"]), ("blue", "已发模板邮件「B」", 4))
            # A reminder is always yellow and, being newer, replaces the template tint.
            store.record_mail(scope=site, kind="idle_reminder", user_id=1, rule_id=3, rule_name="闲置规则", subject="s", at="2026-11-05T00:00:00+00:00")
            yellow = store.mail_summaries(scope=site)[1]
            self.assertEqual((yellow["tone"], yellow["tone_label"], yellow["reminded"]), ("yellow", "已发闲置提醒（闲置规则）", True))
            # An unknown tone, or a tone on a reminder kind, is ignored rather than stored.
            store.record_mail(scope=site, kind="manual_native", user_id=2, subject="x", tone="hotpink", at="2026-11-01T00:00:00+00:00")
            store.record_mail(scope=site, kind="idle_reminder", user_id=3, rule_name="r", subject="x", tone="green", at="2026-11-01T00:00:00+00:00")
            states = store.mail_summaries(scope=site)
            self.assertIsNone(states[2]["tone"])
            self.assertEqual(states[3]["tone"], "yellow")
            # Clearing removes the template tint too; the next toned mail starts again.
            store.clear_mail_marks(scope=site, user_id=1)
            self.assertNotIn(1, store.mail_summaries(scope=site))
            store.record_mail(scope=site, kind="manual_native", user_id=1, subject="x", tone="green", tone_label="L")
            self.assertEqual(store.mail_summaries(scope=site)[1]["tone"], "green")
        finally:
            store.close()

    async def test_balance_scan_starts_after_slow_engine_work_without_moving_reward_boundary(self):
        self.upstream.users[0]['balance'] = 178.28
        self.upstream.server_timezone = AsyncMock(return_value='Asia/Shanghai')
        self.upstream.users_today_usage = AsyncMock(return_value={7: Decimal('253.466')})
        self.store.create('automations', {'type': 'balance_below_usage', 'enabled': True, 'timezone': 'UTC'})
        self.store.create('automations', {'type': 'monthly_rewards', 'enabled': False})
        after_mail = NOW + timedelta(hours=1, minutes=1)  # crossed local midnight
        with patch('helper.engine.datetime', wraps=datetime) as parent, patch('helper.automation.datetime', wraps=datetime) as scan:
            parent.now.return_value = NOW
            scan.now.return_value = after_mail
            await self.engine.tick()
        flags = self.store.get_setting('user_flags')
        self.assertEqual((flags['computed_at'], flags['day']), (after_mail.isoformat(), '2026-11-18'))
        self.assertIn(7, self.store.balance_flags(now=after_mail))
        self.assertEqual(self.store.list('automations')[1]['last_run_at'], NOW.isoformat())

    async def test_balance_flags_need_an_enabled_fresh_rule_for_this_site_and_outrank_mail_tint(self):
        site = "https://home.test"
        store = Store(":memory:")
        try:
            rule = store.create("automations", {"name": "余额", "type": "balance_below_usage", "enabled": True, "color": "red", "timezone": "Asia/Shanghai"})
            now = datetime(2026, 12, 11, 4, 0, tzinfo=timezone.utc)
            store.set_setting("user_flags", {"basis": BALANCE_USAGE_BASIS, "rule_id": rule["id"], "site": site, "timezone": "Asia/Shanghai", "day": "2026-12-11",
                                             "computed_at": now.isoformat(), "truncated": False,
                                             "users": {"40": {"balance": "1.2", "spent": "3.4", "episode": "ep40"}}})
            flags = store.balance_flags(scope=site, now=now)
            self.assertEqual(flags[40]["tone"], "red", "the rule's colour as saved now")
            self.assertEqual(flags[40]["label"], "余额 $1.2 低于今日总消耗（含订阅） $3.4")
            # A flag-only user has nothing mail-related to clear.
            states = store.row_states(scope=site, now=now)
            self.assertEqual((states[40]["tone"], states[40]["source"], states[40]["has_mail"], states[40]["count"]), ("red", "balance", False, 0))
            # Live state outranks a past mail tint.
            store.record_mail(scope=site, kind="idle_reminder", user_id=40, rule_name="r", subject="s", at=now.isoformat())
            merged = store.row_states(scope=site, now=now)[40]
            self.assertEqual((merged["tone"], merged["source"], merged["has_mail"], merged["reminded"]), ("red", "balance", True, True))
            self.assertEqual(store.row_states(scope=site, user_ids=[41], now=now), {})
            # No flag survives: another site, a stalled evaluator, a disabled rule or a replaced rule.
            self.assertEqual(store.balance_flags(scope="https://other.test", now=now), {})
            self.assertEqual(store.balance_flags(scope=site, now=now + timedelta(minutes=16)), {})
            self.assertIn(40, store.balance_flags(scope=site, now=now + timedelta(minutes=14)))
            store.update("automations", rule["id"], {"color": "bogus"})
            self.assertEqual(store.balance_flags(scope=site, now=now)[40]["tone"], "green", "an unknown colour falls back to the default")
            store.update("automations", rule["id"], {"enabled": False})
            self.assertEqual(store.balance_flags(scope=site, now=now), {})
            store.update("automations", rule["id"], {"enabled": True})
            store.set_setting("user_flags", {"basis": BALANCE_USAGE_BASIS, "rule_id": rule["id"] + 1, "site": site, "timezone": "Asia/Shanghai", "day": "2026-12-11",
                                             "computed_at": now.isoformat(), "users": {"40": {"balance": "1", "spent": "2", "episode": "ep40"}}})
            self.assertEqual(store.balance_flags(scope=site, now=now), {})
        finally:
            store.close()

    async def test_balance_flag_expiry_live_recheck_day_and_dismissal(self):
        site = "https://home.test"
        store = Store(":memory:")
        try:
            rule = store.create("automations", {"name": "余额", "type": "balance_below_usage", "enabled": True, "color": "green", "timezone": "Asia/Shanghai"})
            now = datetime(2026, 12, 11, 15, 50, tzinfo=timezone.utc)  # 23:50 Shanghai
            scan = dict(rule_id=rule["id"], site=site, zone="Asia/Shanghai", day="2026-12-11", now=now, truncated=False)
            store.record_balance_scan(flagged=[{"user_id": 40, "balance": "1.005", "spent": "3"}], cleared=set(), **scan)
            flag = store.balance_flags(scope=site, now=now)[40]
            # Expiry is the earlier of local midnight and fifteen minutes after the scan.
            self.assertEqual(flag["expires_at"], datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc).isoformat())
            self.assertEqual(store.balance_flags(scope=site, now=now)[40]["balance"], "1.005")
            self.assertEqual(store.balance_flags(scope=site, now=now + timedelta(minutes=11)), {}, "a new local day")
            store.update('automations', rule['id'], {'timezone': 'UTC'})
            self.assertEqual(store.balance_flags(scope=site, now=now)[40], flag, 'legacy timezone cannot override the upstream day')
            store.update('automations', rule['id'], {'timezone': 'Asia/Shanghai'})
            live = lambda balance, **kw: {40: {"role": "user", "status": "active", "balance": balance} | kw}
            self.assertEqual(store.balance_flags(scope=site, now=now, wallets=live(Decimal("2")))[40]["label"], "余额 $2 低于今日总消耗（含订阅） $3")
            for wallets in (live(Decimal("3")), live(Decimal("9")), live(None), live(Decimal("1"), status="disabled"),
                            live(Decimal("1"), role="admin"), {}):
                self.assertEqual(store.balance_flags(scope=site, now=now, wallets=wallets), {})
            # Dismissal: stale ids fail, the right one hides the episode, and a rescan keeps it hidden.
            ok = live(Decimal("1"))[40]
            self.assertFalse(store.dismiss_balance_flag(scope=site, user_id=40, balance_flag_id="nope", wallet=ok, now=now))
            self.assertFalse(store.dismiss_balance_flag(scope=site, user_id=40, balance_flag_id=flag["balance_flag_id"], wallet={**ok, "balance": Decimal("5")}, now=now))
            self.assertTrue(store.dismiss_balance_flag(scope=site, user_id=40, balance_flag_id=flag["balance_flag_id"], wallet=ok, now=now))
            self.assertEqual(store.row_states(scope=site, now=now), {})
            store.record_balance_scan(flagged=[{"user_id": 40, "balance": "1", "spent": "3.5"}], cleared=set(), **scan)
            self.assertEqual(store.row_states(scope=site, now=now), {}, "same episode stays dismissed")
            # A scan that could not judge the user (truncated list) neither clears nor re-arms.
            store.record_balance_scan(flagged=[], cleared=set(), **(scan | {"truncated": True}))
            store.record_balance_scan(flagged=[{"user_id": 40, "balance": "1", "spent": "4"}], cleared=set(), **scan)
            self.assertEqual(store.balance_flags(scope=site, now=now), {})
            # Confirmed recovery, then a new shortfall is a new episode and shows again.
            store.record_balance_scan(flagged=[], cleared={40}, **scan)
            store.record_balance_scan(flagged=[{"user_id": 40, "balance": "1", "spent": "4"}], cleared=set(), **scan)
            again = store.balance_flags(scope=site, now=now)[40]
            self.assertNotEqual(again["balance_flag_id"], flag["balance_flag_id"])
            # Dismissal never crosses a rule, site, timezone or day.
            self.assertTrue(store.dismiss_balance_flag(scope=site, user_id=40, balance_flag_id=again["balance_flag_id"], wallet=ok, now=now))
            store.record_balance_scan(flagged=[{"user_id": 40, "balance": "1", "spent": "4"}], cleared=set(), **(scan | {"day": "2026-12-12"}))
            self.assertIn(40, store.balance_flags(scope=site, now=now + timedelta(minutes=11)))
            self.assertFalse(store.dismiss_balance_flag(scope="https://other.test", user_id=40, balance_flag_id=again["balance_flag_id"], now=now))
        finally:
            store.close()

    async def test_run_stop(self):
        task = asyncio.create_task(self.engine.run())
        await asyncio.sleep(0)
        self.engine.stop()
        await asyncio.wait_for(task, 1)
        self.assertFalse(self.engine.status["running"])
        self.assertIsNotNone(self.engine.status["last_tick_at"])


if __name__ == "__main__":
    unittest.main()

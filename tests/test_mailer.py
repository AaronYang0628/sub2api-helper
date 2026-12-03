"""SMTP resolution, verified transports and delivery outcomes, without a network."""

import asyncio
from dataclasses import replace
from email.utils import parseaddr
import smtplib
from smtplib import SMTP
import ssl
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from pydantic import ValidationError

from helper.config import Config
from helper.mailer import MailConfigurationError, MailDeliveryError, Mailer, MailNotSent, PROBLEM_TEXT
from helper.schemas import SmtpPassword
from helper.upstream import UpstreamError
try:
    from tests.test_app import FakeUpstream
except ImportError:
    from test_app import FakeUpstream


LIVE = {"smtp_host": "smtp.example.test", "smtp_username": "upstream user", "smtp_port": 587,
        "smtp_from_email": "notify@example.test", "smtp_from_name": "通知服务", "smtp_use_tls": True,
        "smtp_password_configured": True}
BOUND = {"host": LIVE["smtp_host"], "port": 587, "username": LIVE["smtp_username"], "password": "vault secret"}
LEGACY = Config("", "", "", smtp_host="legacy.example.test", smtp_from_addr="legacy@example.test",
                smtp_port=465, smtp_user="legacy user", smtp_password="legacy secret", smtp_tls="ssl")
UNSET = LIVE | {"smtp_host": "", "smtp_from_email": ""}
MAIL = ("reader@example.test", "通知", "正文")


class WrongVersion(ssl.SSLError):
    """What OpenSSL reports when an implicit TLS client reads a plaintext SMTP greeting."""
    reason = "WRONG_VERSION_NUMBER"


class Untrusted(ssl.SSLCertVerificationError):
    reason = "CERTIFICATE_VERIFY_FAILED"


class MailerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.upstream = FakeUpstream()
        self.upstream.settings_data.update(LIVE)
        self.vault = Mock()
        self.vault.read_smtp.return_value = BOUND
        self.mailer = Mailer(LEGACY, self.upstream, self.vault)
        self.plain = self.enterContext(patch("helper.mailer.smtplib.SMTP"))
        self.secure = self.enterContext(patch("helper.mailer.smtplib.SMTP_SSL"))
        self.smtp = MagicMock()
        for constructor in (self.plain, self.secure):
            constructor.return_value.__enter__.return_value = self.smtp
        self.smtp.send_message.side_effect = self.send_message
        self.smtp.getreply.return_value = (354, b"send body")

    def send_message(self, message):
        self.smtp.getreply()  # DATA command reply; no message bytes sent yet.
        self.smtp.data(message.as_bytes())
        return {}

    async def test_unset_uses_the_entire_legacy_configuration_only(self):
        self.upstream.settings_data.update(UNSET)
        self.assertEqual(await self.mailer.status(), {"configured": True, "source": "legacy", "problem": None, "problem_text": None})
        # The bind endpoint cannot bind a secret to the legacy fallback.
        with self.assertRaises(MailConfigurationError) as error:
            await self.mailer.upstream_smtp()
        self.assertEqual(error.exception.problem, "not_configured")
        await self.mailer.send(*MAIL)
        self.vault.read_smtp.assert_not_called()
        self.plain.assert_not_called()
        self.assertEqual(self.secure.call_args.args, (LEGACY.smtp_host, 465))
        self.smtp.starttls.assert_not_called()
        self.smtp.login.assert_called_once_with(LEGACY.smtp_user, LEGACY.smtp_password)
        self.assertEqual(str(self.smtp.send_message.call_args.args[0]["From"]), LEGACY.smtp_from_addr)
        self.assertEqual((await Mailer(replace(LEGACY, smtp_host=""), self.upstream, self.vault).status())["problem"], "not_configured")

    async def test_upstream_projection_secret_and_sender(self):
        self.assertEqual(await self.mailer.upstream_smtp(), {
            "host": BOUND["host"], "port": 587, "username": BOUND["username"], "from_email": LIVE["smtp_from_email"],
            "from_name": LIVE["smtp_from_name"], "tls": "starttls"})
        self.vault.read_smtp.assert_not_called()
        self.assertEqual(await self.mailer.status(), {"configured": True, "source": "upstream", "problem": None, "problem_text": None})
        await self.mailer.send(*MAIL)
        self.secure.assert_not_called()
        self.assertEqual(self.plain.call_args.args, (LIVE["smtp_host"], 587))
        self.smtp.login.assert_called_once_with(BOUND["username"], BOUND["password"])
        message = self.smtp.send_message.call_args.args[0]
        self.assertEqual(parseaddr(str(message["From"])), (LIVE["smtp_from_name"], LIVE["smtp_from_email"]))

    async def test_no_username_needs_no_secret_and_port_changes_keep_the_binding(self):
        self.upstream.settings_data["smtp_port"] = 465
        await self.mailer.send(*MAIL)
        self.smtp.login.assert_called_once_with(BOUND["username"], BOUND["password"])
        self.assertEqual(self.secure.call_args.args, (BOUND["host"], 465))
        self.upstream.settings_data["smtp_username"] = ""
        self.vault.reset_mock()
        self.smtp.reset_mock()
        await self.mailer.send(*MAIL)
        self.smtp.login.assert_not_called()
        self.vault.read_smtp.assert_not_called()

    async def assert_problem(self, mailer, problem, source):
        self.assertEqual(await mailer.status(), {"configured": False, "source": source,
                                               "problem": problem, "problem_text": PROBLEM_TEXT[problem]})
        with self.assertRaises(MailNotSent) as error:
            await mailer.send(*MAIL)
        self.assertTrue(error.exception.retryable)
        self.assertEqual(await mailer.test(), {"ok": False, "problem": problem, "problem_text": PROBLEM_TEXT[problem]})
        self.plain.assert_not_called()
        self.secure.assert_not_called()

    async def test_secret_problems_do_not_use_legacy_credentials(self):
        for secret, problem in ((None, "password_missing"), (BOUND | {"host": "old.example.test"}, "secret_mismatch"),
                                (BOUND | {"username": "old account"}, "secret_mismatch")):
            with self.subTest(problem=problem):
                self.vault.read_smtp.return_value = secret
                await self.assert_problem(Mailer(LEGACY, self.upstream, self.vault), problem, "upstream")
        await self.assert_problem(Mailer(LEGACY, self.upstream), "vault_unavailable", "upstream")
        for error in (RuntimeError("private vault error"), MailConfigurationError("not_configured")):
            self.vault.read_smtp.side_effect = error
            await self.assert_problem(Mailer(LEGACY, self.upstream, self.vault), "vault_unavailable", "upstream")

    async def test_fields_an_older_gateway_does_not_know_count_as_unset(self):
        # sub2api reports an untouched setting as its zero value, and an older release may omit the
        # field altogether: both mean "not configured here", never a failed read.
        for settings in ({}, {"smtp_port": 587, "smtp_use_tls": False}):
            with self.subTest(settings=settings):
                self.upstream.settings_data = settings
                self.assertEqual(await self.mailer.status(), {"configured": True, "source": "legacy", "problem": None, "problem_text": None})
                self.assertEqual((await Mailer(Config("", "", ""), self.upstream, self.vault).status())["problem"], "not_configured")
        # A configured gateway that predates the port and TLS fields still resolves, on the default port.
        self.upstream.settings_data = {key: LIVE[key] for key in ("smtp_host", "smtp_username", "smtp_from_email")}
        self.assertEqual((await self.mailer.upstream_smtp())["port"], 587)
        self.mailer.invalidate_status()  # The status read above is still inside its cache window.
        self.assertEqual(await self.mailer.status(), {"configured": True, "source": "upstream", "problem": None, "problem_text": None})

    async def test_settings_fail_closed_even_with_complete_env(self):
        for adapter in (object(), Mock(settings=AsyncMock(side_effect=UpstreamError("private upstream detail"))),
                        Mock(settings=AsyncMock(side_effect=MailConfigurationError("not_configured"))),
                        Mock(settings=AsyncMock(return_value=None)), Mock(settings=AsyncMock(return_value=[]))):
            with self.subTest(adapter=type(adapter)):
                await self.assert_problem(Mailer(LEGACY, adapter, self.vault), "settings_unavailable", None)
        for changes in ({"smtp_host": None}, {"smtp_host": " "}, {"smtp_host": "x" * 254}, {"smtp_host": "x\x00y"},
                        {"smtp_username": True}, {"smtp_username": "bad\x7fuser"}, {"smtp_port": True}, {"smtp_port": "465"},
                        {"smtp_use_tls": 1}, {"smtp_from_name": "x\nnew-header"}, {"smtp_from_name": False},
                        {"smtp_from_email": "nobody"}, {"smtp_from_email": "x@example.test,y@example.test"},
                        {"smtp_from_email": "x@example.test\r\nbcc: somebody@example.test"}):
            with self.subTest(changes=changes):
                self.upstream.settings_data = LIVE | changes
                await self.assert_problem(Mailer(LEGACY, self.upstream, self.vault), "settings_unavailable", None)
        self.vault.read_smtp.assert_not_called()

    async def test_incomplete_configuration_never_uses_env(self):
        for changes in ({"smtp_host": ""}, {"smtp_from_email": ""}, {"smtp_port": 0}, {"smtp_port": 65536}):
            with self.subTest(changes=changes):
                self.upstream.settings_data = LIVE | changes
                await self.assert_problem(Mailer(LEGACY, self.upstream, self.vault), "incomplete", "upstream")

    async def test_verified_tls_in_every_live_mode(self):
        for port in (465, 587, 8465):
            for tls in (True, False):
                with self.subTest(port=port, use_tls=tls):
                    self.upstream.settings_data.update(smtp_port=port, smtp_use_tls=tls)
                    self.smtp.reset_mock()
                    self.secure.reset_mock()
                    self.plain.reset_mock()
                    implicit = tls and port == 465
                    self.assertEqual(await self.mailer.test(), {"ok": True, "problem": None, "problem_text": None})
                    if implicit:
                        self.plain.assert_not_called()
                        self.smtp.starttls.assert_not_called()
                        context = self.secure.call_args.kwargs["context"]
                    else:
                        self.plain.assert_called_once_with(BOUND["host"], port, timeout=30)
                        self.smtp.starttls.assert_called_once()
                        context = self.smtp.starttls.call_args.kwargs["context"]
                    if implicit:
                        self.assertEqual(self.secure.call_count, 1)
                        self.assertEqual(self.secure.call_args.args, (BOUND["host"], port))
                    else:
                        self.secure.assert_not_called()
                    self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
                    self.assertTrue(context.check_hostname)
                    self.smtp.login.assert_called_once_with(BOUND["username"], BOUND["password"])
                    self.smtp.send_message.assert_not_called()

    async def test_implicit_tls_never_retries_in_another_mode(self):
        self.upstream.settings_data.update(smtp_port=465, smtp_use_tls=True)
        for failure in (WrongVersion("plaintext greeting"), Untrusted(1, "certificate verify failed"),
                        TimeoutError("timed out"), ConnectionRefusedError("refused"), ssl.SSLEOFError("EOF")):
            with self.subTest(failure=type(failure).__name__):
                self.plain.reset_mock()
                self.secure.side_effect = failure
                self.assertEqual(await self.mailer.test(), {"ok": False, "problem": "connection_failed",
                                                           "problem_text": PROBLEM_TEXT["connection_failed"]})
                # Nothing after a certificate failure, a timeout or a refusal is retried another way.
                self.plain.assert_not_called()
                self.smtp.login.assert_not_called()
        # An explicit legacy SSL configuration uses only implicit TLS even on a nonstandard port.
        self.secure.side_effect = WrongVersion("wrong version number")
        self.upstream.settings_data.update(UNSET)
        legacy = Mailer(replace(LEGACY, smtp_port=587), self.upstream, self.vault)
        self.assertEqual(await legacy.test(), {"ok": False, "problem": "connection_failed", "problem_text": PROBLEM_TEXT["connection_failed"]})
        self.plain.assert_not_called()

    async def test_tls_failure_never_logs_in_or_sends_in_plaintext(self):
        self.upstream.settings_data.update(smtp_use_tls=False, smtp_port=465)
        for failure in (smtplib.SMTPNotSupportedError("STARTTLS unavailable"), ssl.SSLError("untrusted certificate")):
            with self.subTest(error=type(failure)):
                self.smtp.starttls.side_effect = failure
                with self.assertRaises(MailNotSent) as raised:
                    await self.mailer.send(*MAIL)
                self.assertTrue(raised.exception.retryable)
                self.assertEqual(await self.mailer.test(), {"ok": False, "problem": "connection_failed",
                                                          "problem_text": PROBLEM_TEXT["connection_failed"]})
                self.smtp.login.assert_not_called()
                self.smtp.send_message.assert_not_called()

    async def test_authentication_and_connect_failures(self):
        self.smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b"private detail")
        self.assertEqual(await self.mailer.test(), {"ok": False, "problem": "auth_failed", "problem_text": PROBLEM_TEXT["auth_failed"]})
        with self.assertRaises(MailNotSent):
            await self.mailer.send(*MAIL)
        self.smtp.send_message.assert_not_called()
        for failure in (TimeoutError(), ConnectionRefusedError()):
            self.plain.side_effect = failure
            self.assertEqual((await self.mailer.test())["problem"], "connection_failed")
            with self.assertRaises(MailNotSent):
                await self.mailer.send(*MAIL)

    async def test_send_distinguishes_envelope_and_data_failures(self):
        for error in (smtplib.SMTPSenderRefused(550, b"refused", "sender"), smtplib.SMTPServerDisconnected()):
            self.smtp.send_message.side_effect = error
            with self.assertRaises(MailNotSent):
                await self.mailer.send(*MAIL)
        self.smtp.send_message.side_effect = self.send_message
        for error, retryable in ((smtplib.SMTPServerDisconnected(), False), (TimeoutError(), False),
                                 (smtplib.SMTPDataError(550, b"rejected"), True), (smtplib.SMTPRecipientsRefused({}), True)):
            self.smtp.data.side_effect = error
            with self.assertRaises(MailDeliveryError) as raised:
                await self.mailer.send(*MAIL)
            self.assertEqual(raised.exception.retryable, retryable)

    async def test_disconnect_before_354_and_after_body_have_different_outcomes(self):
        # Exercise the actual send_message/sendmail/data implementation. Stub only
        # its wire I/O and login; constructing SMTP without a host never connects.
        for ready in (False, True):
            with self.subTest(ready_to_receive_body=ready):
                client = SMTP()
                client.helo_resp = b"ok"
                client.login = Mock()
                client.send = Mock()
                replies = [(250, b"MAIL ok"), (250, b"RCPT ok")]
                if ready:
                    replies.append((354, b"send body"))
                client.getreply = Mock(side_effect=[*replies, smtplib.SMTPServerDisconnected(), (221, b"bye")])
                self.secure.return_value = client
                self.upstream.settings_data["smtp_port"] = 465
                with self.assertRaises(MailDeliveryError) as raised:
                    await self.mailer.send(*MAIL)
                self.assertEqual(isinstance(raised.exception, MailNotSent), not ready)
                self.assertEqual(raised.exception.retryable, not ready)
                self.assertEqual(any(isinstance(call.args[0], bytes) for call in client.send.call_args_list), ready)

    async def test_teardown_failure_after_acceptance_is_not_a_delivery_outcome(self):
        # The final 2xx to DATA (or a successful login for a connection test) settles the result. A
        # QUIT that times out afterwards must neither open a manual review nor fail the connection test.
        accepted = [(250, b"MAIL ok"), (250, b"RCPT ok"), (354, b"send body"), (250, b"accepted")]
        for message, replies, invoke in ((MAIL, accepted, self.mailer.send), (None, [], self.mailer.test)):
            with self.subTest(test_only=message is None):
                client = SMTP()
                client.helo_resp = b"ok"
                client.login = Mock()
                client.send = Mock()
                client.getreply = Mock(side_effect=[*replies, TimeoutError("QUIT reply never came")])
                self.secure.return_value = client
                self.upstream.settings_data["smtp_port"] = 465
                if message is None:
                    self.assertEqual(await invoke(), {"ok": True, "problem": None, "problem_text": None})
                else:
                    await invoke(*message)  # Returns normally: there is nothing left to review or retry.
                    self.assertTrue(any(isinstance(sent.args[0], bytes) for sent in client.send.call_args_list))
                self.assertEqual(client.getreply.call_count, len(replies) + 1, "QUIT was attempted and its reply failed")

    async def test_status_only_caches_redacted_results_for_thirty_seconds(self):
        with patch("helper.mailer.monotonic", return_value=10) as clock:
            (await self.mailer.status())["configured"] = False
            self.upstream.settings_data["smtp_username"] = "new user"
            clock.return_value = 39
            self.assertTrue((await self.mailer.status())["configured"])
            self.assertEqual((await self.mailer.test())["problem"], "secret_mismatch")
            with self.assertRaises(MailNotSent):
                await self.mailer.send(*MAIL)
            clock.return_value = 40
            self.assertEqual((await self.mailer.status())["problem"], "secret_mismatch")
            self.upstream.settings_data.update(LIVE)
            self.mailer.invalidate_status()
            self.assertTrue((await self.mailer.status())["configured"])
        self.plain.assert_not_called()
        self.secure.assert_not_called()

    async def test_invalidated_in_flight_status_read_cannot_refill_the_cache(self):
        release = asyncio.Event()

        async def stale():
            await release.wait()
            return {"source": "upstream"}  # Resolved from the settings that existed before the save.

        self.mailer._resolve = stale
        with patch("helper.mailer.monotonic", return_value=10):
            pending = asyncio.create_task(self.mailer.status())
            await asyncio.sleep(0)  # The read has started and is now waiting on its settings.
            self.mailer.invalidate_status()  # A secret was saved while that read was still waiting.
            release.set()
            self.assertTrue((await pending)["configured"])
            # The late result answered its own caller only; the next read must resolve again.
            self.mailer._resolve = AsyncMock(side_effect=MailConfigurationError("password_missing", "upstream"))
            self.assertFalse((await self.mailer.status())["configured"])
            self.mailer._resolve.assert_awaited_once()
            self.assertFalse((await self.mailer.status())["configured"])  # Served from the fresh cache.

    async def test_rejects_header_injection_before_connect(self):
        for to, subject in (("user@example.test\r\nBcc: extra@example.test", "hello"), (MAIL[0], "a\nb")):
            with self.assertRaises(ValueError):
                await self.mailer.send(to, subject, "body")
        self.plain.assert_not_called()
        self.secure.assert_not_called()

    def test_secret_schema_preserves_spaces_without_showing_them_or_accepting_controls(self):
        value = SmtpPassword(password=" leading and trailing ")
        self.assertEqual(value.password, " leading and trailing ")
        self.assertNotIn(value.password, repr(value))
        for invalid in ("", "x" * 513, "x\r", "\ny", "a\x00b", "x\x7f", "x\u0085", 123):
            with self.subTest(invalid=repr(invalid)), self.assertRaises(ValidationError):
                SmtpPassword(password=invalid)


if __name__ == "__main__":
    unittest.main()

"""SMTP comes only from the Helper container's own environment, read once at startup.

sub2api never exports the SMTP password saved in its admin panel, so a Helper that
reads no SMTP_* variables simply has no mail. These tests pin down when mail counts
as configured and that nothing reloads the environment behind a running process.
"""

from dataclasses import FrozenInstanceError
import os
import unittest
from unittest.mock import patch

from helper.config import Config
from helper.mailer import Mailer

ENVIRONMENT = {"HELPER_ADMIN_TOKEN": "local-admin-token-for-unit-tests", "TZ": "Asia/Shanghai"}
CONFIGURED = {"SMTP_HOST": "smtp.example.test", "SMTP_FROM": "helper@example.test"}
CREDENTIALS = {"SMTP_USER": "mailer", "SMTP_PASSWORD": "unit-test-only-value"}


class SmtpEnvironmentTests(unittest.TestCase):
    def read(self, **changes):
        with patch.dict("os.environ", ENVIRONMENT | changes, clear=True):
            return Config.from_env()

    def test_mail_is_configured_only_when_both_host_and_from_were_read_at_startup(self):
        # Neither variable, or SMTP_FROM alone, starts without error and leaves mail off.
        for changes, expected in (({}, False), ({"SMTP_FROM": "helper@example.test"}, False), (CONFIGURED, True)):
            with self.subTest(changes=changes):
                config = self.read(**changes)
                self.assertEqual(Mailer(config).configured, expected)
                self.assertEqual(config.smtp_host, changes.get("SMTP_HOST", ""))
                self.assertEqual(config.smtp_from_addr, changes.get("SMTP_FROM", ""))

    def test_host_without_from_fails_startup_instead_of_silently_skipping_mail(self):
        # A host without a sender would otherwise look configured to the operator while every mail is skipped.
        with self.assertRaises(ValueError) as error:
            self.read(SMTP_HOST="smtp.example.test", **CREDENTIALS)
        self.assertIn("SMTP_FROM", str(error.exception))
        # The startup error names the missing variable and nothing that was supplied.
        for value in ("smtp.example.test", *CREDENTIALS.values()):
            self.assertNotIn(value, str(error.exception))

    def test_environment_is_read_once_and_never_reloaded(self):
        with patch.dict("os.environ", ENVIRONMENT, clear=True):
            config = Config.from_env()
            mailer = Mailer(config)
            self.assertFalse(mailer.configured)
            # Editing the environment of an already running process (what changing a ConfigMap/Secret
            # or a compose file amounts to) changes nothing that has started.
            os.environ.update(CONFIGURED)
            self.assertFalse(mailer.configured)
            self.assertEqual((config.smtp_host, config.smtp_from_addr), ("", ""))
            with self.assertRaises(FrozenInstanceError):
                config.smtp_host = CONFIGURED["SMTP_HOST"]
            # Only a fresh startup, i.e. a recreated container, picks the new values up.
            self.assertTrue(Mailer(Config.from_env()).configured)


if __name__ == "__main__":
    unittest.main()

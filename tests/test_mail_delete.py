"""Deleting an archived message is not a reset of the user's mail state."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from helper.app import ADMIN_SESSION_COOKIE, create_app
from helper.config import Config
from helper.store import Store

if __package__:
    from .test_app import FakeMailer, FakeUpstream
else:
    from test_app import FakeMailer, FakeUpstream


class MailDeleteTests(unittest.TestCase):
    site = "https://site.example.test"
    other = "https://other.example.test"

    def test_store_preserves_marks_ledger_and_audit_without_opening_snapshots(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        manual = store.record_mail(scope=self.site, kind="manual_console", user_id=7, tone="green", body="saved")
        idle = store.record_mail(scope=self.site, kind="idle_reminder", user_id=8, rule_id=2)
        keep = store.record_mail(scope=self.site, kind="reminder_test", user_id=9, body="retained")
        ledger = "rule:2:user:8:usage:1"
        store.ledger_set(ledger, {"email_sent": True, "at": idle["at"]})
        store.audit("user.email", "7")
        marks = store.mail_summaries(scope=self.site)
        self.assertEqual([marks[uid]["tone"] for uid in (7, 8)], ["green", "yellow"])
        self.assertTrue(manual["has_content"])
        self.assertFalse(idle["has_content"])
        with store._db:
            store._db.execute("UPDATE mail_history SET content_sealed=? WHERE id=?", (b"broken", manual["id"]))
        with patch.object(store.mail_vault, "open_mail", side_effect=AssertionError("must not decrypt")):
            for row in (manual, idle):
                self.assertFalse(store.delete_mail_history(self.other, row["id"]))
                self.assertTrue(store.delete_mail_history(self.site + "/", row["id"]))
                self.assertFalse(store.delete_mail_history(self.site, row["id"]))
                self.assertIsNone(store.mail_content(self.site, row["id"]))
        self.assertEqual(store.mail_history_page(scope=self.site)["items"], [keep])
        self.assertEqual(store.mail_summaries(scope=self.site), marks)
        self.assertEqual(store.ledger_get(ledger), {"email_sent": True, "at": idle["at"]})
        self.assertEqual([entry["action"] for entry in store.audits()], ["user.email"])

    def test_admin_delete_is_scoped_and_audits_only_the_id(self):
        config = Config(self.site, "fake", "a" * 32, db_path=":memory:", price_catalog_url="")
        auth = {"Authorization": "Bearer " + config.admin_token}
        mailer = FakeMailer()
        app = create_app(config, upstream=FakeUpstream(), mailer=mailer, background=False)
        with TestClient(app) as client:
            store = app.state.store
            root = "/_helper/api/admin/mail-history"
            message = dict(kind="reminder_test", user_id=7, recipient="private@example.test",
                           subject="private subject", body="private body")
            row = store.record_mail(scope=self.site, **message)
            other = store.record_mail(scope=self.other, **message)
            path = f"{root}/{row['id']}"
            self.assertEqual(client.delete(path).status_code, 401)
            self.assertEqual(client.delete(path, headers={"Cookie": f"{ADMIN_SESSION_COOKIE}=fake"}).status_code, 403)
            foreign = client.delete(f"{root}/{other['id']}", headers=auth)
            self.assertEqual(foreign.status_code, 404)
            self.assertEqual(client.get(path, headers=auth).json()["body"], message["body"])
            self.assertEqual(client.delete(path, headers=auth).json(), {"ok": True})
            self.assertEqual(client.get(path, headers=auth).status_code, 404)
            self.assertEqual(client.get(root, headers=auth).json()["total"], 0)
            for missing in (path, root + "/888"):
                result = client.delete(missing, headers=auth)
                self.assertEqual(result.status_code, 404)
                self.assertEqual(result.json(), foreign.json())
            self.assertEqual(store.mail_content(self.other, other["id"])["body"], message["body"])
            self.assertIn("7", store.reminder_test_marks(scope=self.site))
            self.assertEqual(mailer.sent, [])
            entry, = store.audits()
            self.assertEqual(entry["target"], str(row["id"]))
            self.assertNotIn("private", str(entry))

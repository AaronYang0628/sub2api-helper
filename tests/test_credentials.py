from pathlib import Path
import os
import sqlite3
import stat
import tempfile
import unittest

from cryptography.fernet import Fernet

from helper.credentials import CredentialVault
from helper.store import Store


class CredentialVaultTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "helper.db"
        self.store = Store(str(self.path))
        self.vault = CredentialVault(self.store, str(self.path))
        self.url = "https://private-sub2api.example.test"
        self.key = "administrator-credential-never-plaintext"
        self.key_path = Path(str(self.path) + ".key")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_unbound_read_has_no_side_effects(self):
        self.assertIsNone(self.vault.read())
        self.assertFalse(self.key_path.exists())
        self.assertIsNone(self.store.get_setting("connection_sealed"))

    def test_database_only_contains_authenticated_ciphertext_not_plain_credentials(self):
        self.vault.write(self.url, self.key)
        self.assertEqual(self.vault.read(), {"url": self.url, "admin_key": self.key})
        sealed = self.store.get_setting("connection_sealed")
        self.assertIsInstance(sealed, str)
        self.assertNotIn(self.url, sealed)
        self.assertNotIn(self.key, sealed)
        self.assertEqual(stat.S_IMODE(self.key_path.stat().st_mode), 0o600)
        # SQLite's main database and WAL both contain only the sealed payload.
        for file in self.path.parent.glob("helper.db*"):
            raw = file.read_bytes()
            self.assertNotIn(self.key.encode(), raw)
            self.assertNotIn(self.url.encode(), raw)

    def test_legacy_history_migrates_repeatedly_and_full_sent_content_survives_restart(self):
        path = self.path.parent / "old.db"
        db = sqlite3.connect(path)
        try:
            db.executescript("""
                CREATE TABLE mail_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, at TEXT, kind TEXT, user_id INTEGER,
                    recipient TEXT, username TEXT, rule_id INTEGER, rule_name TEXT, subject TEXT, actor_id INTEGER);
                INSERT INTO mail_history(scope, at, kind, user_id, subject)
                VALUES ('site', '2026-11-01', 'manual_native', 1, 'old');
            """)
        finally:
            db.close()
        content = {"subject": "长" * 200 + "private-subject-tail", "body": "private-body\n保留换行\n"}
        store = Store(path)
        try:
            old, = store.mail_history_page(scope="site")["items"]
            self.assertIs(old["has_content"], False)
            self.assertIsNone(store.mail_content("site", old["id"]))
            self.assertFalse(Path(str(path) + ".key").exists())
            new = store.record_mail(scope="site/", user_id=1, kind="idle_reminder", **content)
            self.assertEqual(new["subject"], content["subject"][:200])
            self.assertIs(new["has_content"], True)
            self.assertNotIn("private-", str(store.mail_history_page(scope="site")))
            for file in path.parent.glob("old.db*"):
                self.assertNotIn(b"private-", file.read_bytes())
        finally:
            store.close()
        store = Store(path)
        try:
            self.assertEqual(store.mail_history_page(scope="site")["items"], [new, old])
            self.assertEqual(store.mail_content("site", new["id"]), content)
            self.assertIsNone(store.mail_content("elsewhere", new["id"]))
        finally:
            store.close()

    def test_mail_alone_protects_the_key_for_every_writer_even_after_restart(self):
        content = {"subject": "test", "body": "private body"}
        row = self.store.record_mail(scope=self.url, kind="manual_console", user_id=1, **content)
        self.assertEqual(stat.S_IMODE(self.key_path.stat().st_mode), 0o600)
        original = self.key_path.read_bytes()
        self.store.close()
        self.store = Store(self.path)
        vault = CredentialVault(self.store, self.path)
        self.store.mail_vault = vault
        for replacement in (None, Fernet.generate_key()):
            with self.subTest(missing=replacement is None):
                if replacement is None:
                    self.key_path.unlink()
                else:
                    self.key_path.write_bytes(replacement)
                    self.key_path.chmod(0o600)
                self.assertIsNone(self.store.mail_content("another-site", row["id"]))
                with self.assertRaises(RuntimeError):
                    self.store.mail_content(self.url, row["id"])
                with self.assertRaises(RuntimeError):
                    vault.write(self.url, self.key)
                with self.assertRaises(RuntimeError):
                    vault.write_smtp("smtp.test", 465, "user", self.key)
                newer = self.store.record_mail(scope="another-site", kind="manual_native", user_id=2, tone="blue", **content)
                self.assertIs(newer["has_content"], False)
                self.assertEqual(self.store.mail_summaries(scope="another-site")[2]["tone"], "blue")
                self.assertEqual(self.key_path.read_bytes() if self.key_path.exists() else None, replacement)
        self.key_path.write_bytes(original)
        self.assertEqual(self.store.mail_content(self.url, row["id"]), content)
        vault.write(self.url, self.key)
        self.assertEqual(vault.read()["admin_key"], self.key)

    def test_one_unreadable_mail_does_not_block_a_verified_key(self):
        def archive():
            return self.store.record_mail(scope=self.url, kind='manual_native', user_id=7, body='archived')

        def corrupt(row):
            with self.store._db:
                self.store._db.execute('UPDATE mail_history SET content_sealed=? WHERE id=?', (b'broken', row['id']))
            with self.assertRaises(RuntimeError):
                self.store.mail_content(self.url, row['id'])

        first = archive()
        corrupt(archive())
        # A second retained snapshot establishes the key even for environment-only sites.
        self.assertTrue(archive()['has_content'])
        self.assertEqual(self.store.mail_content(self.url, first['id'])['body'], 'archived')
        self.vault.write(self.url, self.key)
        with self.store._db:
            self.store._db.execute('UPDATE mail_history SET content_sealed=?', (b'broken',))
        # Verified credentials suffice even with no usable history.
        self.vault.write(self.url, 'rotated')
        self.assertEqual(self.vault.read()['admin_key'], 'rotated')
        self.assertTrue(archive()['has_content'])

    def test_existing_credentials_prevent_archiving_with_a_missing_key(self):
        self.vault.write_smtp("smtp.test", 465, "user", self.key)
        self.key_path.unlink()
        row = self.store.record_mail(kind="reminder_test", user_id=1, body="sent")
        self.assertIs(row["has_content"], False)
        self.assertFalse(self.key_path.exists())

    def test_snapshot_rejects_credential_and_other_message_tokens_without_disclosure(self):
        self.vault.write(self.url, self.key)
        first, second = [self.store.record_mail(scope=self.url, kind="manual_console", user_id=i, body="private body")
                         for i in (1, 2)]
        sealed = self.store._db.execute("SELECT content_sealed FROM mail_history WHERE id=?", (first["id"],)).fetchone()[0]
        for token in (sealed, self.store.get_setting("connection_sealed"), b"corrupt"):
            with self.store._db:
                self.store._db.execute("UPDATE mail_history SET content_sealed=? WHERE id=?", (token, second["id"]))
            with self.assertRaises(RuntimeError) as error:
                self.store.mail_content(self.url, second["id"])
            for private in ("private body", self.key, self.url):
                self.assertNotIn(private, str(error.exception))

    def test_smtp_round_trip_restart_and_clear_only_the_smtp_record(self):
        value = {"host": "smtp.example.test", "port": 587, "username": "service@example.test", "password": "private test value"}
        self.assertIsNone(self.vault.read_smtp())
        self.vault.clear_smtp()
        self.assertFalse(self.key_path.exists())
        self.vault.write_smtp(**value)
        self.vault.write(self.url, self.key)
        other = CredentialVault(self.store, str(self.path))
        self.assertEqual(other.read_smtp(), value)
        for file in self.path.parent.glob("helper.db*"):
            raw = file.read_bytes()
            for key in ("host", "username", "password"):
                self.assertNotIn(value[key].encode(), raw)
        sealed = self.store.get_setting("connection_sealed")
        other.clear_smtp()
        self.assertIsNone(self.vault.read_smtp())
        self.assertEqual(self.store.get_setting("connection_sealed"), sealed)
        self.assertEqual(self.vault.read()["admin_key"], self.key)

    def test_either_binding_prevents_other_writes_with_a_missing_or_swapped_key(self):
        operations = {"connection_sealed": lambda: self.vault.write(self.url, self.key),
                      "smtp_sealed": lambda: self.vault.write_smtp("smtp.test", 465, "user", "saved secret")}
        for setting, save in operations.items():
            save()
            original = self.key_path.read_bytes()
            sealed = {s: self.store.get_setting(s) for s in operations}
            for replacement in (None, Fernet.generate_key()):
                with self.subTest(existing=setting, missing=replacement is None):
                    if replacement is None:
                        self.key_path.unlink()
                    else:
                        self.key_path.write_bytes(replacement)
                        self.key_path.chmod(0o600)
                    for write in operations.values():
                        with self.assertRaises(RuntimeError):
                            write()
                    self.assertEqual({s: self.store.get_setting(s) for s in operations}, sealed)
                    self.assertEqual(self.key_path.read_bytes() if self.key_path.exists() else None, replacement)
            self.key_path.write_bytes(original)
            self.store.delete_setting(setting)

    def test_valid_target_does_not_mask_corrupt_other_binding(self):
        self.vault.write(self.url, self.key)
        self.vault.write_smtp("smtp.test", 465, "user", "saved secret")
        for setting, write in (("smtp_sealed", lambda: self.vault.write(self.url, "changed")),
                               ("connection_sealed", lambda: self.vault.write_smtp("smtp.test", 587, "new", "changed"))):
            with self.subTest(setting=setting):
                good = self.store.get_setting(setting)
                self.store.set_setting(setting, "corrupt")
                before = [self.store.get_setting(s) for s in ("smtp_sealed", "connection_sealed")]
                with self.assertRaises(RuntimeError):
                    write()
                self.assertEqual([self.store.get_setting(s) for s in ("smtp_sealed", "connection_sealed")], before)
                self.store.set_setting(setting, good)
        # Even a valid SMTP blob must not be accepted in the connection slot.
        self.store.set_setting("connection_sealed", self.store.get_setting("smtp_sealed"))
        with self.assertRaises(RuntimeError):
            self.vault.read()

    def test_restart_reuses_master_key_and_recovers_saved_binding(self):
        self.vault.write(self.url, self.key)
        original = self.key_path.read_bytes()
        self.store.close()
        self.store = Store(str(self.path))
        restored = CredentialVault(self.store, str(self.path))
        self.assertEqual(restored.read(), {"url": self.url, "admin_key": self.key})
        restored.write(self.url, "rotated-credential")
        self.assertEqual(self.key_path.read_bytes(), original)
        self.assertEqual(CredentialVault(self.store, str(self.path)).read()["admin_key"], "rotated-credential")

    def test_missing_master_is_not_recreated_when_binding_exists(self):
        self.vault.write(self.url, self.key)
        sealed = self.store.get_setting("connection_sealed")
        self.key_path.unlink()
        for vault in (self.vault, CredentialVault(self.store, str(self.path))):
            with self.subTest(vault=vault):
                with self.assertRaisesRegex(RuntimeError, "restore the original vault key"):
                    vault.read()
                with self.assertRaises(RuntimeError):
                    vault.write(self.url, "must-not-replace")
                self.assertFalse(self.key_path.exists())
                self.assertEqual(self.store.get_setting("connection_sealed"), sealed)

    def test_corrupt_master_is_preserved_and_error_never_echoes_key(self):
        self.vault.write(self.url, self.key)
        self.key_path.write_bytes(b"corrupt-master-key")
        for operation in (self.vault.read, lambda: self.vault.write(self.url, "new-secret")):
            with self.assertRaises(RuntimeError) as raised:
                operation()
            self.assertNotIn(self.key, str(raised.exception))
            self.assertNotIn("corrupt-master-key", str(raised.exception))
            self.assertEqual(self.key_path.read_bytes(), b"corrupt-master-key")

    def test_bad_preexisting_key_is_never_replaced_for_first_binding(self):
        self.key_path.write_bytes(b"preexisting-bad-key")
        self.key_path.chmod(0o600)
        with self.assertRaises(RuntimeError):
            self.vault.write(self.url, self.key)
        self.assertEqual(self.key_path.read_bytes(), b"preexisting-bad-key")
        self.assertIsNone(self.store.get_setting("connection_sealed"))

    def test_changed_valid_master_cannot_silently_replace_existing_binding(self):
        self.vault.write(self.url, self.key)
        original_sealed = self.store.get_setting("connection_sealed")
        replacement = Fernet.generate_key()
        self.key_path.write_bytes(replacement)
        with self.assertRaises(RuntimeError):
            self.vault.read()
        with self.assertRaises(RuntimeError):
            self.vault.write(self.url, "replacement-secret")
        self.assertEqual(self.store.get_setting("connection_sealed"), original_sealed)
        self.assertEqual(self.key_path.read_bytes(), replacement)

    def test_corrupt_ciphertext_does_not_trigger_key_replacement_or_reset(self):
        self.vault.write(self.url, self.key)
        original_key = self.key_path.read_bytes()
        for corrupt in ("not-a-fernet-token", "", {"unexpected": "object"}):
            with self.subTest(corrupt=corrupt):
                self.store.set_setting("connection_sealed", corrupt)
                with self.assertRaises(RuntimeError):
                    self.vault.read()
                with self.assertRaises(RuntimeError):
                    self.vault.write(self.url, "must-not-replace")
                self.assertEqual(self.store.get_setting("connection_sealed"), corrupt)
                self.assertEqual(self.key_path.read_bytes(), original_key)

    def test_ciphertext_tampering_is_detected(self):
        self.vault.write(self.url, self.key)
        sealed = self.store.get_setting("connection_sealed")
        offset = len(sealed) // 2
        altered = sealed[:offset] + ("B" if sealed[offset] == "A" else "A") + sealed[offset + 1:]
        self.store.set_setting("connection_sealed", altered)
        with self.assertRaises(RuntimeError):
            self.vault.read()

    def test_key_file_with_group_or_other_access_is_rejected_without_chmod(self):
        self.vault.write(self.url, self.key)
        original = self.key_path.read_bytes()
        self.key_path.chmod(0o644)
        with self.assertRaises(RuntimeError):
            self.vault.read()
        with self.assertRaises(RuntimeError):
            self.vault.write(self.url, "must-not-replace")
        self.assertEqual(self.key_path.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.key_path.stat().st_mode), 0o644)

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "Symlink protection requires O_NOFOLLOW")
    def test_symlink_key_is_rejected_and_target_preserved(self):
        target = self.path.parent / "unrelated-key"
        original = Fernet.generate_key()
        target.write_bytes(original)
        target.chmod(0o600)
        self.key_path.symlink_to(target)
        with self.assertRaises(RuntimeError):
            self.vault.write(self.url, self.key)
        self.assertEqual(target.read_bytes(), original)
        self.assertTrue(self.key_path.is_symlink())
        self.assertIsNone(self.store.get_setting("connection_sealed"))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO protection requires POSIX")
    def test_fifo_master_path_is_rejected_without_blocking(self):
        os.mkfifo(self.key_path, 0o600)
        with self.assertRaises(RuntimeError):
            self.vault.write(self.url, self.key)
        self.assertTrue(stat.S_ISFIFO(self.key_path.stat().st_mode))
        self.assertIsNone(self.store.get_setting("connection_sealed"))

    def test_memory_vault_uses_no_key_file_and_has_instance_local_lifetime(self):
        memory_store = Store(":memory:")
        try:
            vault = CredentialVault(memory_store, ":memory:")
            vault.write(self.url, self.key)
            self.assertEqual(vault.read(), {"url": self.url, "admin_key": self.key})
            self.assertIsNone(vault.key_path)
            with self.assertRaises(RuntimeError):
                CredentialVault(memory_store, ":memory:").read()
        finally:
            memory_store.close()

    def test_existing_valid_key_is_reused_for_first_binding(self):
        original = Fernet.generate_key()
        self.key_path.write_bytes(original)
        self.key_path.chmod(0o600)
        self.vault.write(self.url, self.key)
        self.assertEqual(self.key_path.read_bytes(), original)
        self.assertEqual(self.vault.read()["admin_key"], self.key)


if __name__ == "__main__":
    unittest.main()

"""Encrypt connection credentials and sent mail using a separate local master key.

The database and its adjacent ``.key`` file together grant access to the saved
data. Protect and back up both files. Losing the key is intentionally not
handled by generating a replacement: that would hide unrecoverable data.
"""

import json
import os
from pathlib import Path
import stat

from cryptography.fernet import Fernet, InvalidToken


_SETTING = "connection_sealed"
SMTP_SETTING = "smtp_sealed"
_MISSING = object()
_ERROR = "Saved credentials or mail are unavailable; restore the original vault key and database together"


class CredentialVault:
    def __init__(self, store, db_path):
        self.store = store
        self.key_path = None if db_path == ":memory:" else Path(str(db_path) + ".key")
        self._ephemeral_key = Fernet.generate_key() if self.key_path is None else None
        # Credential writes read the store; recording a mail calls the vault. Share one RLock.
        self._lock = store._lock

    def _read_masterfile(self):
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(self.key_path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError("Invalid vault key file")
            if info.st_uid != os.geteuid():
                raise ValueError("Invalid vault key owner")
            key = os.read(fd, 128).strip()
            if len(key) != 44:
                raise ValueError("Invalid vault key")
            return key
        finally:
            os.close(fd)

    def _create_masterfile(self):
        key = Fernet.generate_key()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(self.key_path, flags, 0o600)
        except FileExistsError:
            # Another writer won creation. Read its key, never overwrite it.
            return self._read_masterfile()
        try:
            os.fchmod(fd, 0o600)
            remaining = memoryview(key)
            while remaining:
                count = os.write(fd, remaining)
                if count <= 0:
                    raise OSError("Vault key write failed")
                remaining = remaining[count:]
            os.fsync(fd)
        finally:
            os.close(fd)
        # Flush creation before any durable ciphertext can reference this key.
        directory_fd = os.open(self.key_path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return key

    def _cipher(self, allow_create=False):
        if self._ephemeral_key is not None:
            return Fernet(self._ephemeral_key)
        try:
            key = self._read_masterfile()
        except FileNotFoundError:
            if not allow_create:
                raise RuntimeError(_ERROR) from None
            key = self._create_masterfile()
        return Fernet(key)

    @staticmethod
    def _validate(setting, value):
        fields = {"url", "admin_key"} if setting == _SETTING else {"host", "port", "username", "password"}
        if not isinstance(value, dict) or set(value) != fields:
            raise ValueError("Invalid sealed credentials")
        if setting == SMTP_SETTING and (type(value["port"]) is not int or not 1 <= value["port"] <= 65535):
            raise ValueError("Invalid SMTP port")
        for key in fields - {"port"}:
            if not isinstance(value[key], str) or (not value[key] and key != "username"):
                raise ValueError("Invalid sealed credentials")

    def _open(self, setting, sealed, cipher):
        if not isinstance(sealed, str):
            raise ValueError("Invalid sealed credentials")
        value = json.loads(cipher.decrypt(sealed.encode("ascii")))
        self._validate(setting, value)
        return value

    def _read(self, setting):
        with self._lock:
            try:
                sealed = self.store.get_setting(setting, _MISSING)
                return None if sealed is _MISSING else self._open(setting, sealed, self._cipher())
            except (OSError, ValueError, TypeError, InvalidToken, RuntimeError):
                raise RuntimeError(_ERROR) from None

    def _write_cipher(self):
        existing = {s: blob for s in (_SETTING, SMTP_SETTING)
                    if (blob := self.store.get_setting(s, _MISSING)) is not _MISSING}
        if existing:
            # Authenticate every credential before writing. A damaged mail snapshot must
            # not prevent credential rotation when the existing bindings verify the key.
            cipher = self._cipher()
            for name, blob in existing.items():
                self._open(name, blob, cipher)
            return cipher
        # Environment-only sites may depend on the key solely for mail. Check a signature
        # without decrypting the body; allow one damaged row without scanning the archive.
        rows = self.store._db.execute(
            "SELECT content_sealed FROM mail_history WHERE content_sealed IS NOT NULL ORDER BY id DESC LIMIT 2"
        ).fetchall()
        cipher = self._cipher(allow_create=not rows)
        for row in rows:
            try:
                cipher.extract_timestamp(row[0])
                return cipher
            except (InvalidToken, TypeError):
                continue
        if rows:
            raise RuntimeError(_ERROR)
        return cipher

    def _write(self, setting, value):
        with self._lock:
            try:
                sealed = self._write_cipher().encrypt(json.dumps(value, separators=(",", ":")).encode("utf-8"))
                self.store.set_setting(setting, sealed.decode("ascii"))
            except (OSError, ValueError, TypeError, InvalidToken, RuntimeError):
                raise RuntimeError(_ERROR) from None

    def seal_mail(self, scope, history_id, subject, body):
        with self._lock:
            try:
                value = {"scope": scope, "id": history_id, "subject": subject, "body": body}
                return self._write_cipher().encrypt(json.dumps(value, ensure_ascii=False).encode("utf-8"))
            except (OSError, ValueError, TypeError, InvalidToken, RuntimeError):
                raise RuntimeError(_ERROR) from None

    def open_mail(self, scope, history_id, sealed):
        with self._lock:
            try:
                value = json.loads(self._cipher().decrypt(sealed))
                if (not isinstance(value, dict) or set(value) != {"scope", "id", "subject", "body"}
                        or value["scope"] != scope or value["id"] != history_id
                        or not isinstance(value["subject"], str) or not isinstance(value["body"], str)):
                    raise ValueError("Invalid mail snapshot")
                return {"subject": value["subject"], "body": value["body"]}
            except (OSError, ValueError, TypeError, InvalidToken, RuntimeError):
                raise RuntimeError(_ERROR) from None

    def read(self):
        return self._read(_SETTING)

    def write(self, url, admin_key):
        if not isinstance(url, str) or not url or not isinstance(admin_key, str) or not admin_key:
            raise ValueError("Connection URL and administrator key are required")
        self._write(_SETTING, {"url": url, "admin_key": admin_key})

    def read_smtp(self):
        return self._read(SMTP_SETTING)

    def write_smtp(self, host, port, username, password):
        value = {"host": host, "port": port, "username": username, "password": password}
        self._validate(SMTP_SETTING, value)
        self._write(SMTP_SETTING, value)

    def clear_smtp(self):
        with self._lock:
            self.store.delete_setting(SMTP_SETTING)

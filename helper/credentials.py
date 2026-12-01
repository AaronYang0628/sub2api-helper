"""Encrypt connection credentials at rest, using a separate local master key.

The database and its adjacent ``.key`` file together grant access to the saved
credential. Protect and back up both files. Losing the key is intentionally not
handled by generating a replacement: that would hide an unrecoverable binding.
"""

import json
import os
from pathlib import Path
import stat
import threading

from cryptography.fernet import Fernet, InvalidToken


_SETTING = "connection_sealed"
SMTP_SETTING = "smtp_sealed"
_MISSING = object()
_ERROR = "Saved connection credentials are unavailable; restore the original vault key and database together"


class CredentialVault:
    def __init__(self, store, db_path):
        self.store = store
        self.key_path = None if db_path == ":memory:" else Path(str(db_path) + ".key")
        self._ephemeral_key = Fernet.generate_key() if self.key_path is None else None
        self._lock = threading.RLock()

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

    def _write(self, setting, value):
        with self._lock:
            try:
                existing = {s: self.store.get_setting(s, _MISSING) for s in (_SETTING, SMTP_SETTING)}
                cipher = self._cipher(allow_create=all(blob is _MISSING for blob in existing.values()))
                # Authenticate both bindings with the very key used for this write.
                for name, blob in existing.items():
                    if blob is not _MISSING:
                        self._open(name, blob, cipher)
                sealed = cipher.encrypt(json.dumps(value, separators=(",", ":")).encode("utf-8"))
                self.store.set_setting(setting, sealed.decode("ascii"))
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

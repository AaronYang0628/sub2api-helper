"""Small durable SQLite store. Calls are protected across HTTP and scheduler threads."""

from datetime import datetime, time as dt_time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import json
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .credentials import CredentialVault


MAIL_KINDS = frozenset(("idle_reminder", "reminder_test", "manual_console", "manual_native", "fingerprint_alert"))
MAIL_HISTORY_LIMIT = 20000
# Local audit history stays bounded either way: archiving never frees disk and is no backup.
AUDIT_RETENTION = 10000


class AuditArchiveConflict(Exception):
    """The archive snapshot no longer matches the table: nothing was archived."""
# Row tints a user can carry. The names are the whole contract: templates and the balance rule
# store one of these, the server never accepts a CSS value from a browser.
TONES = ("gray", "yellow", "green", "red", "blue")
IDLE_TONE = "yellow"  # automatic idle reminders and test reminders
# A balance flag is recomputed every few minutes; one that stopped refreshing must not keep a row coloured.
BALANCE_FLAG_MAX_AGE_SECONDS = 15 * 60
BALANCE_RULE_TYPE = "balance_below_usage"
BALANCE_USAGE_BASIS = "users-usage.today_actual_cost"
_LEGACY_RULE_KEY = re.compile(r"^rule:([1-9][0-9]*):user:([1-9][0-9]*):usage:")
_LEGACY_TEST_KEY = re.compile(r"^reminder-test:user:([1-9][0-9]*)$")


def utcnow():
    return datetime.now(timezone.utc).isoformat()


class Store:
    kinds = frozenset(("schedules", "rules", "automations", "email_templates"))

    def __init__(self, path):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._path = path
        self.mail_vault = None
        self._db = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS objects (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS audit (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
                  action TEXT NOT NULL, target TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ledger (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS admin_sessions (
                  token_hash TEXT PRIMARY KEY,
                  expires_at REAL NOT NULL,
                  created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS benchmark_runs (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  group_id INTEGER NOT NULL,
                  model TEXT NOT NULL,
                  api_format TEXT NOT NULL,
                  passed INTEGER NOT NULL,
                  graded INTEGER NOT NULL,
                  total INTEGER NOT NULL,
                  error_count INTEGER NOT NULL,
                  latency_ms INTEGER,
                  status TEXT NOT NULL,
                  created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_benchmark_runs_group_model
                  ON benchmark_runs(group_id, model, id DESC);
                CREATE TABLE IF NOT EXISTS mail_history (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  scope TEXT NOT NULL DEFAULT '',
                  at TEXT NOT NULL,
                  kind TEXT NOT NULL,
                  user_id INTEGER NOT NULL,
                  recipient TEXT NOT NULL DEFAULT '',
                  username TEXT NOT NULL DEFAULT '',
                  rule_id INTEGER,
                  rule_name TEXT NOT NULL DEFAULT '',
                  subject TEXT NOT NULL DEFAULT '',
                  actor_id INTEGER,
                  content_sealed BLOB
                );
                CREATE INDEX IF NOT EXISTS idx_mail_history_scope_id ON mail_history(scope, id DESC);
                CREATE INDEX IF NOT EXISTS idx_mail_history_scope_user ON mail_history(scope, user_id, id DESC);
                CREATE TABLE IF NOT EXISTS mail_user_marks (
                  scope TEXT NOT NULL DEFAULT '',
                  user_id INTEGER NOT NULL,
                  kind TEXT NOT NULL,
                  at TEXT NOT NULL,
                  rule_id INTEGER,
                  rule_name TEXT NOT NULL DEFAULT '',
                  count INTEGER NOT NULL DEFAULT 1,
                  PRIMARY KEY (scope, user_id, kind)
                );
                CREATE INDEX IF NOT EXISTS idx_mail_user_marks_scope_user ON mail_user_marks(scope, user_id);
                CREATE TABLE IF NOT EXISTS mail_user_tones (
                  scope TEXT NOT NULL DEFAULT '',
                  user_id INTEGER NOT NULL,
                  tone TEXT NOT NULL,
                  at TEXT NOT NULL,
                  label TEXT NOT NULL DEFAULT '',
                  PRIMARY KEY (scope, user_id)
                );
                CREATE TABLE IF NOT EXISTS mail_user_clears (
                  scope TEXT NOT NULL DEFAULT '',
                  user_id INTEGER NOT NULL,
                  cleared_at TEXT NOT NULL,
                  PRIMARY KEY (scope, user_id)
                );
            """)
            if "content_sealed" not in {row["name"] for row in self._db.execute("PRAGMA table_info(mail_history)")}:
                self._db.execute("ALTER TABLE mail_history ADD COLUMN content_sealed BLOB")
            self._db.execute("CREATE INDEX IF NOT EXISTS idx_mail_history_sealed ON mail_history(id) WHERE content_sealed IS NOT NULL")

    def _kind(self, kind):
        if kind not in self.kinds:
            raise ValueError("Unknown object kind")

    def list(self, kind):
        self._kind(kind)
        with self._lock:
            return [json.loads(r["value"]) | {"id": r["id"]} for r in self._db.execute(
                "SELECT id,value FROM objects WHERE kind=? ORDER BY id", (kind,))]

    def get(self, kind, object_id):
        self._kind(kind)
        with self._lock:
            row = self._db.execute("SELECT id,value FROM objects WHERE kind=? AND id=?", (kind, object_id)).fetchone()
            return json.loads(row["value"]) | {"id": row["id"]} if row else None

    def create(self, kind, value):
        self._kind(kind)
        data = {k: v for k, v in value.items() if k != "id"}
        data["created_at"] = data["updated_at"] = utcnow()
        with self._lock, self._db:
            cur = self._db.execute("INSERT INTO objects(kind,value) VALUES (?,?)", (kind, json.dumps(data)))
            return data | {"id": cur.lastrowid}

    def update(self, kind, object_id, value):
        self._kind(kind)
        with self._lock, self._db:
            old = self.get(kind, object_id)
            if old is None:
                return None
            data = {k: v for k, v in (old | value).items() if k != "id"}
            data["created_at"] = old["created_at"]
            data["updated_at"] = utcnow()
            self._db.execute("UPDATE objects SET value=? WHERE kind=? AND id=?", (json.dumps(data), kind, object_id))
            return data | {"id": object_id}

    def delete(self, kind, object_id):
        self._kind(kind)
        with self._lock, self._db:
            return self._db.execute("DELETE FROM objects WHERE kind=? AND id=?", (kind, object_id)).rowcount > 0

    def get_setting(self, key, default=None):
        with self._lock:
            row = self._db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return json.loads(row["value"]) if row else default

    def set_setting(self, key, value):
        self.set_settings({key: value})

    def set_settings(self, values):
        """Commit related settings together, including publication and its site binding."""
        with self._lock, self._db:
            self._db.executemany("INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 [(key, json.dumps(value)) for key, value in values.items()])

    def delete_setting(self, key):
        with self._lock, self._db:
            self._db.execute("DELETE FROM settings WHERE key=?", (key,))

    def audit(self, action, target, status="ok", detail=""):
        with self._lock, self._db:
            self._db.execute("INSERT INTO audit(at,action,target,status,detail) VALUES (?,?,?,?,?)", (utcnow(), action, str(target), status, str(detail)[:2000]))
            # Keep local history bounded without affecting operation idempotency.
            self._db.execute("DELETE FROM audit WHERE id <= (SELECT COALESCE(MAX(id),0)-? FROM audit)", (AUDIT_RETENTION,))

    def _audit_boundary(self):
        """The soft-archive waterline: rows with ``id <= boundary`` are the archived view.

        Instance-wide like the audit table itself. It only ever moves forward and rows are
        never deleted by archiving, so a stale client snapshot degrades to fewer rows, never
        to an error or to rows from the wrong side of the line.
        """
        data = self.get_setting("audit_archive", None)
        boundary = data.get("boundary") if isinstance(data, dict) else None
        return boundary if type(boundary) is int and boundary > 0 else 0

    def audits(self, limit=100, *, archived=False):
        with self._lock:
            boundary = self._audit_boundary()
            scope, scope_args = ("id <= ?", (boundary,)) if archived else ("id > ?", (boundary,))
            return [dict(r) for r in self._db.execute(
                f"SELECT * FROM audit WHERE {scope} ORDER BY id DESC LIMIT ?",
                (*scope_args, min(max(int(limit), 1), 1000)))]

    def audits_page(self, page=1, page_size=20, max_id=None, *, archived=False):
        page, page_size = max(int(page), 1), min(max(int(page_size), 1), 100)
        with self._lock:
            boundary = self._audit_boundary()
            scope, scope_args = ("id <= ?", (boundary,)) if archived else ("id > ?", (boundary,))
            if max_id is None:
                total, snapshot = self._db.execute(
                    f"SELECT COUNT(*), MAX(id) FROM audit WHERE {scope}", scope_args).fetchone()
                if snapshot is None:
                    return {"items": [], "page": page, "page_size": page_size, "total": 0, "max_id": None}
            else:
                snapshot = int(max_id)
                total = self._db.execute(
                    f"SELECT COUNT(*) FROM audit WHERE {scope} AND id <= ?",
                    (*scope_args, snapshot)).fetchone()[0]
            rows = self._db.execute(
                f"SELECT * FROM audit WHERE {scope} AND id <= ? ORDER BY id DESC LIMIT ? OFFSET ?",
                (*scope_args, snapshot, page_size, (page - 1) * page_size),
            )
            return {"items": [dict(r) for r in rows], "page": page, "page_size": page_size, "total": total, "max_id": snapshot}

    def audit_archive_preview(self, max_id):
        """Exact counts for archiving everything up to one snapshot head.

        The audit table only ever grows at the head, so rows written after the snapshot never
        enter these counts; rolling retention or another administrator archiving first can still
        change them, which is why the archive itself re-verifies every count in its transaction.
        ``stale`` marks a snapshot the table cannot still vouch for: beyond the live head, or
        trimmed away by rolling retention.
        """
        snapshot = int(max_id)
        with self._lock:
            boundary = self._audit_boundary()
            live = self._db.execute("SELECT MAX(id) FROM audit").fetchone()[0]
            pending, failed, warning = self._db.execute(
                """SELECT COUNT(*),
                          COALESCE(SUM(status = 'error'), 0),
                          COALESCE(SUM(status = 'warning'), 0)
                   FROM audit WHERE id > ? AND id <= ?""",
                (boundary, snapshot)).fetchone()
            exists = self._db.execute("SELECT 1 FROM audit WHERE id = ?", (snapshot,)).fetchone() is not None
            return {"max_id": snapshot,
                    "pending": int(pending), "failed": int(failed), "warning": int(warning),
                    "archived_total": int(self._db.execute(
                        "SELECT COUNT(*) FROM audit WHERE id <= ?", (boundary,)).fetchone()[0]),
                    "retention": AUDIT_RETENTION,
                    "stale": bool((live is not None and snapshot > live) or not exists)}

    def archive_audits(self, max_id, *, pending, failed, warning):
        """Move the soft-archive boundary forward to a snapshot head the administrator confirmed.

        Everything is validated in one transaction: the snapshot must not be a future id, its
        row must still exist, and the exact pending/failed/warning counts shown at confirmation
        must still hold (rolling retention could otherwise have trimmed rows inside the range).
        A repeat of an already-archived snapshot succeeds without moving anything. Newer rows
        are never touched. No audit row is written for the archive itself: it would land above
        the boundary, so the current view could never empty even when everything was archived.
        Raises ``AuditArchiveConflict`` when the snapshot no longer matches; nothing changes.
        """
        snapshot = int(max_id)
        with self._lock, self._db:
            if not self._db.in_transaction:
                # Validate and advance inside one immediate transaction: the reads above are part
                # of it, so the boundary and the rows can never be re-checked against another state.
                self._db.execute("BEGIN IMMEDIATE")
            boundary = self._audit_boundary()
            live = self._db.execute("SELECT MAX(id) FROM audit").fetchone()[0]
            if snapshot <= boundary:
                return self._archive_result(boundary, 0)
            if live is None or snapshot > live:
                raise AuditArchiveConflict("记录快照已过期，请刷新执行记录后重试")
            if self._db.execute("SELECT 1 FROM audit WHERE id = ?", (snapshot,)).fetchone() is None:
                raise AuditArchiveConflict("记录快照已被滚动保留清理，请刷新执行记录后重试")
            counts = self._db.execute(
                """SELECT COUNT(*),
                          COALESCE(SUM(status = 'error'), 0),
                          COALESCE(SUM(status = 'warning'), 0)
                   FROM audit WHERE id > ? AND id <= ?""",
                (boundary, snapshot)).fetchone()
            if (int(counts[0]), int(counts[1]), int(counts[2])) != (int(pending), int(failed), int(warning)):
                raise AuditArchiveConflict("记录数量在确认期间发生变化，请刷新执行记录后重试")
            self._db.execute(
                "INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("audit_archive", json.dumps({"boundary": snapshot, "at": utcnow()})))
            return self._archive_result(snapshot, int(counts[0]))

    def _archive_result(self, boundary, newly):
        archived_total = self._db.execute("SELECT COUNT(*) FROM audit WHERE id <= ?", (boundary,)).fetchone()[0]
        current_total = self._db.execute("SELECT COUNT(*) FROM audit WHERE id > ?", (boundary,)).fetchone()[0]
        return {"archived_through": boundary, "newly_archived": int(newly),
                "archived_total": int(archived_total), "current_total": int(current_total),
                "retention": AUDIT_RETENTION}

    def ledger_get(self, key):
        with self._lock:
            row = self._db.execute("SELECT value FROM ledger WHERE key=?", (key,)).fetchone()
            return json.loads(row["value"]) if row else None

    def ledger_set(self, key, value):
        with self._lock, self._db:
            self._db.execute("INSERT INTO ledger(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    def ledger_list(self, prefix):
        """Read an exact prefix without treating '%' or '_' as SQL wildcards."""
        with self._lock:
            return {row["key"]: json.loads(row["value"]) for row in self._db.execute(
                "SELECT key,value FROM ledger WHERE substr(key,1,?)=? ORDER BY key", (len(prefix), prefix))}

    def create_admin_session(self, token_hash, expires_at, now, max_sessions=256):
        with self._lock, self._db:
            self._db.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (float(now),))
            self._db.execute(
                "INSERT OR REPLACE INTO admin_sessions(token_hash,expires_at,created_at) VALUES (?,?,?)",
                (token_hash, float(expires_at), utcnow()),
            )
            self._db.execute(
                """DELETE FROM admin_sessions WHERE token_hash NOT IN (
                       SELECT token_hash FROM admin_sessions ORDER BY expires_at DESC, created_at DESC LIMIT ?
                   )""",
                (int(max_sessions),),
            )

    def has_admin_session(self, token_hash, now):
        with self._lock:
            row = self._db.execute(
                "SELECT expires_at FROM admin_sessions WHERE token_hash=?",
                (token_hash,),
            ).fetchone()
            if row is None:
                return False
            if row["expires_at"] <= float(now):
                with self._db:
                    self._db.execute("DELETE FROM admin_sessions WHERE token_hash=?", (token_hash,))
                return False
            return True

    def delete_admin_session(self, token_hash):
        with self._lock, self._db:
            self._db.execute("DELETE FROM admin_sessions WHERE token_hash=?", (token_hash,))

    def clear_admin_sessions(self):
        with self._lock, self._db:
            self._db.execute("DELETE FROM admin_sessions")

    def record_benchmark_run(self, group_id, model, api_format, passed, graded, total,
                             error_count, latency_ms, status, created_at=None, retain=20):
        stamp = created_at or utcnow()
        with self._lock, self._db:
            cur = self._db.execute(
                """INSERT INTO benchmark_runs(
                       group_id, model, api_format, passed, graded, total,
                       error_count, latency_ms, status, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (int(group_id), str(model), str(api_format), int(passed), int(graded),
                 int(total), int(error_count), None if latency_ms is None else int(latency_ms),
                 str(status), stamp),
            )
            self._db.execute(
                """DELETE FROM benchmark_runs
                   WHERE group_id=? AND model=? AND id NOT IN (
                       SELECT id FROM benchmark_runs WHERE group_id=? AND model=? ORDER BY id DESC LIMIT ?
                   )""",
                (int(group_id), str(model), int(group_id), str(model), int(retain)),
            )
            return {
                "id": cur.lastrowid, "group_id": int(group_id), "model": str(model),
                "api_format": str(api_format), "passed": int(passed), "graded": int(graded),
                "total": int(total), "error_count": int(error_count),
                "latency_ms": None if latency_ms is None else int(latency_ms),
                "status": str(status), "created_at": stamp,
            }

    def benchmark_summaries(self, group_ids):
        ids = sorted({int(gid) for gid in group_ids if type(gid) is int and 0 < gid < 2**63})
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        summaries = {}
        with self._lock:
            rows = self._db.execute(
                f"""SELECT id, group_id, model, api_format, passed, graded, total,
                           error_count, latency_ms, status, created_at
                    FROM benchmark_runs
                    WHERE group_id IN ({placeholders})
                    ORDER BY id DESC""",
                tuple(ids),
            ).fetchall()
        for row in rows:
            key = (row["group_id"], row["model"])
            entry = summaries.setdefault(key, {"latest": None, "graded": []})
            item = {k: row[k] for k in ("passed", "graded", "total", "error_count", "latency_ms", "status", "created_at")}
            if entry["latest"] is None:
                entry["latest"] = item
            if row["status"] == "ok" and row["graded"] > 0 and len(entry["graded"]) < 2:
                entry["graded"].append(item)
        return summaries

    def _mail_scope(self, site, *, bind=True):
        norm = str(site or "").strip().rstrip("/")
        with self._lock:
            row = self._db.execute("SELECT value FROM settings WHERE key=?", ("mail_history_scope",)).fetchone()
            home = json.loads(row["value"]) if row else None
            if home is None and norm:
                if bind:
                    sql = "INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO NOTHING"
                    if self._db.in_transaction:
                        self._db.execute(sql, ("mail_history_scope", json.dumps(norm)))
                    else:
                        with self._db:
                            self._db.execute(sql, ("mail_history_scope", json.dumps(norm)))
                    row = self._db.execute("SELECT value FROM settings WHERE key=?", ("mail_history_scope",)).fetchone()
                    home = json.loads(row["value"]) if row else norm
                else:
                    home = norm
            return norm, (home or "") == norm

    def bind_mail_scope(self, site):
        return self._mail_scope(site, bind=True)

    def _mail_vault(self):
        # Called under the store lock. Standalone engines have no app-provided vault.
        if self.mail_vault is None:
            self.mail_vault = CredentialVault(self, self._path)
        return self.mail_vault

    def mail_content(self, scope, history_id):
        with self._lock:
            scope_key, _ = self._mail_scope(scope, bind=False)
            row = self._db.execute("SELECT content_sealed FROM mail_history WHERE scope=? AND id=?",
                                   (scope_key, history_id)).fetchone()
            if row is None or row["content_sealed"] is None:
                return None
            return self._mail_vault().open_mail(scope_key, history_id, row["content_sealed"])

    def delete_mail_history(self, scope, history_id) -> bool:
        """Remove only the archived message, never its user marks or reminder ledger."""
        with self._lock, self._db:
            scope_key, _ = self._mail_scope(scope, bind=False)
            return self._db.execute("DELETE FROM mail_history WHERE scope=? AND id=?",
                                    (scope_key, history_id)).rowcount == 1

    def record_mail(self, *, scope="", kind, user_id, recipient="", username="",
                    rule_id=None, rule_name="", subject="", body=None, actor_id=None, at=None,
                    tone=None, tone_label=""):
        if kind not in MAIL_KINDS:
            raise ValueError("Unknown mail kind")
        # Only a manual send made from a template can tint a row (idle and test reminders are always yellow,
        # derived from their marks). A free-form mail passes no tone and leaves the row as it was.
        if tone is not None and (tone not in TONES or kind not in ("manual_console", "manual_native")):
            tone = None
        uid = int(user_id)
        rid = None if rule_id is None else int(rule_id)
        aid = None if actor_id is None else int(actor_id)
        stamp = at or utcnow()
        rec = str(recipient or "")[:200]
        uname = str(username or "")[:200]
        rname = str(rule_name or "")[:200]
        subj = str(subject or "")[:200]
        with self._lock, self._db:
            scope_key, _ = self._mail_scope(scope, bind=True)
            cur = self._db.execute(
                """INSERT INTO mail_history(
                       scope, at, kind, user_id, recipient, username,
                       rule_id, rule_name, subject, actor_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (scope_key, stamp, kind, uid, rec, uname, rid, rname, subj, aid),
            )
            # Administrative notifications belong in history, not in the user's contact record.
            if kind != "fingerprint_alert":
                self._db.execute(
                    """INSERT INTO mail_user_marks(scope, user_id, kind, at, rule_id, rule_name, count)
                       VALUES (?,?,?,?,?,?,1)
                       ON CONFLICT(scope, user_id, kind) DO UPDATE SET
                         at = CASE WHEN excluded.at >= mail_user_marks.at THEN excluded.at ELSE mail_user_marks.at END,
                         rule_id = CASE WHEN excluded.at >= mail_user_marks.at THEN excluded.rule_id ELSE mail_user_marks.rule_id END,
                         rule_name = CASE WHEN excluded.at >= mail_user_marks.at THEN excluded.rule_name ELSE mail_user_marks.rule_name END,
                         count = mail_user_marks.count + 1""",
                    (scope_key, uid, kind, stamp, rid, rname),
                )
            if tone is not None:
                self._db.execute(
                    """INSERT INTO mail_user_tones(scope, user_id, tone, at, label) VALUES (?,?,?,?,?)
                       ON CONFLICT(scope, user_id) DO UPDATE SET
                         tone = CASE WHEN excluded.at >= mail_user_tones.at THEN excluded.tone ELSE mail_user_tones.tone END,
                         label = CASE WHEN excluded.at >= mail_user_tones.at THEN excluded.label ELSE mail_user_tones.label END,
                         at = CASE WHEN excluded.at >= mail_user_tones.at THEN excluded.at ELSE mail_user_tones.at END""",
                    (scope_key, uid, tone, stamp, str(tone_label or "")[:200]),
                )
            self._db.execute(
                """DELETE FROM mail_history
                   WHERE scope=? AND id <= COALESCE(
                       (SELECT id FROM mail_history WHERE scope=? ORDER BY id DESC LIMIT 1 OFFSET ?),
                       0
                   )""",
                (scope_key, scope_key, MAIL_HISTORY_LIMIT),
            )
            has_content = False
            if body is not None:
                # SMTP already succeeded. Commit the history and marks before a snapshot failure
                # could roll them back, keeping the lock through both transactions.
                self._db.commit()
                try:
                    sealed = self._mail_vault().seal_mail(scope_key, cur.lastrowid, subject, body)
                    with self._db:
                        self._db.execute("UPDATE mail_history SET content_sealed=? WHERE id=?", (sealed, cur.lastrowid))
                    has_content = True
                except (RuntimeError, sqlite3.Error):
                    pass
            return {
                "id": cur.lastrowid,
                "at": stamp,
                "kind": kind,
                "user_id": uid,
                "recipient": rec,
                "username": uname,
                "rule_id": rid,
                "rule_name": rname,
                "subject": subj,
                "actor_id": aid,
                "has_content": has_content,
            }

    def mail_history_page(self, *, scope="", page=1, page_size=20, max_id=None, kind="all", user_id=None):
        page, page_size = max(int(page), 1), min(max(int(page_size), 1), 100)
        if kind not in ("all", "idle_reminder", "reminder_test", "manual", "fingerprint_alert"):
            raise ValueError("Unknown mail kind filter")
        with self._lock:
            scope_key, _ = self._mail_scope(scope, bind=True)
            clauses = ["scope = ?"]
            params = [scope_key]
            if kind == "manual":
                clauses.append("kind IN ('manual_console', 'manual_native')")
            elif kind != "all":
                clauses.append("kind = ?")
                params.append(kind)
            if user_id is not None:
                clauses.append("user_id = ?")
                params.append(int(user_id))
            where = " AND ".join(clauses)
            if max_id is None:
                total, snapshot = self._db.execute(
                    f"SELECT COUNT(*), MAX(id) FROM mail_history WHERE {where}",
                    tuple(params),
                ).fetchone()
                if snapshot is None:
                    return {"items": [], "page": page, "page_size": page_size, "total": 0, "max_id": None}
            else:
                snapshot = int(max_id)
                total = self._db.execute(
                    f"SELECT COUNT(*) FROM mail_history WHERE {where} AND id <= ?",
                    tuple(params + [snapshot]),
                ).fetchone()[0]
            rows = self._db.execute(
                f"""SELECT id, at, kind, user_id, recipient, username,
                           rule_id, rule_name, subject, actor_id, content_sealed IS NOT NULL AS has_content
                    FROM mail_history
                    WHERE {where} AND id <= ?
                    ORDER BY id DESC LIMIT ? OFFSET ?""",
                tuple(params + [snapshot, page_size, (page - 1) * page_size]),
            ).fetchall()
            return {
                "items": [dict(r, has_content=bool(r["has_content"])) for r in rows],
                "page": page,
                "page_size": page_size,
                "total": total,
                "max_id": snapshot,
            }

    @staticmethod
    def _when(value):
        # Mixed writers stamp ISO strings with and without an offset; compare instants, not text.
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    def _mail_cutoffs(self, scope_key):
        return {int(row["user_id"]): self._when(row["cleared_at"]) for row in self._db.execute(
            "SELECT user_id, cleared_at FROM mail_user_clears WHERE scope=?", (scope_key,))}

    @classmethod
    def _after_clear(cls, cutoff, at):
        # A legacy ledger row survives a clear only when it is provably newer than it.
        if cutoff is None:
            return True
        moment = cls._when(at)
        return moment is not None and moment > cutoff

    def clear_mail_marks(self, *, scope="", user_id):
        """Return one user's mail-derived row state to normal.

        The marks table row goes away and a cut-off is recorded so pre-upgrade ledger
        rows stop counting. The idempotency ledger itself is never touched (deleting it
        could re-send an idle reminder), and mail_history stays as the truthful record.
        """
        uid = int(user_id)
        with self._lock, self._db:
            scope_key, _ = self._mail_scope(scope, bind=True)
            before = self.mail_summaries(scope=scope, user_ids=[uid]).get(uid)
            self._db.execute("DELETE FROM mail_user_marks WHERE scope=? AND user_id=?", (scope_key, uid))
            self._db.execute("DELETE FROM mail_user_tones WHERE scope=? AND user_id=?", (scope_key, uid))
            self._db.execute(
                """INSERT INTO mail_user_clears(scope, user_id, cleared_at) VALUES (?,?,?)
                   ON CONFLICT(scope, user_id) DO UPDATE SET cleared_at = excluded.cleared_at""",
                (scope_key, uid, utcnow()),
            )
            return {"cleared": before is not None, "reminded": bool(before and before.get("reminded")),
                    "count": int(before["count"]) if before else 0}

    def reminder_test_marks(self, *, scope=""):
        # Scope-safe projection for the legacy /reminder-marks endpoint: per-user
        # reminder-test marks from the scoped table, plus pre-upgrade ledger rows
        # only when this DB still belongs to the site that wrote them.
        with self._lock:
            scope_key, is_home = self._mail_scope(scope, bind=True)
            rows = self._db.execute(
                """SELECT user_id, at, rule_id, rule_name FROM mail_user_marks
                   WHERE scope=? AND kind='reminder_test'""",
                (scope_key,),
            ).fetchall()
            marks = {
                str(int(row["user_id"])): {"rule_id": row["rule_id"], "rule_name": row["rule_name"], "at": row["at"]}
                for row in rows
            }
            if is_home:
                cutoffs = self._mail_cutoffs(scope_key)
                for key, val in self.ledger_list("reminder-test:user:").items():
                    if not isinstance(val, dict):
                        continue
                    match = _LEGACY_TEST_KEY.match(key)
                    if not match:
                        continue
                    uid = match.group(1)
                    at = val.get("at") if isinstance(val.get("at"), str) else ""
                    if not self._after_clear(cutoffs.get(int(uid)), at):
                        continue
                    rid = val.get("rule_id") if type(val.get("rule_id")) is int else None
                    existing = marks.get(uid)
                    if existing is None or at > (existing["at"] or ""):
                        marks[uid] = {"rule_id": rid, "rule_name": str(val.get("rule_name") or ""), "at": at}
            return marks

    def mail_summaries(self, *, scope="", user_ids=None):
        with self._lock:
            scope_key, is_home = self._mail_scope(scope, bind=True)
            filter_ids = None
            filter_set = None
            if user_ids is not None:
                filter_ids = sorted({uid for uid in user_ids if type(uid) is int and 0 < uid < 2**63})
                if not filter_ids:
                    return {}
                filter_set = set(filter_ids)
            marks = {}
            if filter_ids is not None:
                placeholders = ",".join("?" for _ in filter_ids)
                rows = self._db.execute(
                    f"""SELECT user_id, kind, at, rule_id, rule_name, count
                        FROM mail_user_marks
                        WHERE scope=? AND user_id IN ({placeholders})""",
                    (scope_key, *filter_ids),
                ).fetchall()
            else:
                rows = self._db.execute(
                    """SELECT user_id, kind, at, rule_id, rule_name, count
                       FROM mail_user_marks
                       WHERE scope=?""",
                    (scope_key,),
                ).fetchall()
            for row in rows:
                uid = int(row["user_id"])
                marks.setdefault(uid, {})[row["kind"]] = {
                    "at": row["at"],
                    "rule_id": row["rule_id"],
                    "rule_name": row["rule_name"],
                    "count": int(row["count"]),
                }
            if is_home:
                cutoffs = self._mail_cutoffs(scope_key)
                rule_names = None
                legacy_idle = {}
                for key, val in self.ledger_list("rule:").items():
                    if not isinstance(val, dict) or val.get("email_sent") is not True:
                        continue
                    match = _LEGACY_RULE_KEY.match(key)
                    if not match:
                        continue
                    rid, uid = int(match.group(1)), int(match.group(2))
                    if filter_set is not None and uid not in filter_set:
                        continue
                    if rule_names is None:
                        rule_names = {
                            int(r["id"]): str(r.get("name") or "")
                            for r in self.list("rules")
                            if type(r.get("id")) is int
                        }
                    raw_at = val.get("at") or val.get("finished_at") or ""
                    at = raw_at if isinstance(raw_at, str) else ""
                    if not self._after_clear(cutoffs.get(uid), at):
                        continue
                    rname = rule_names.get(rid, "")
                    prev = legacy_idle.get(uid)
                    if prev is None:
                        legacy_idle[uid] = {"at": at, "rule_id": rid, "rule_name": rname, "count": 1}
                    else:
                        prev["count"] += 1
                        if (at, rid) >= (prev["at"], prev["rule_id"] or 0):
                            prev["at"] = at
                            prev["rule_id"] = rid
                            prev["rule_name"] = rname
                for uid, legacy in legacy_idle.items():
                    user_marks = marks.setdefault(uid, {})
                    existing = user_marks.get("idle_reminder")
                    if existing is None:
                        user_marks["idle_reminder"] = legacy
                    else:
                        existing["count"] = max(existing["count"], legacy["count"])
                        if legacy["at"] > existing["at"]:
                            existing["at"] = legacy["at"]
                            existing["rule_id"] = legacy["rule_id"]
                            existing["rule_name"] = legacy["rule_name"]
                for key, val in self.ledger_list("reminder-test:user:").items():
                    if not isinstance(val, dict):
                        continue
                    match = _LEGACY_TEST_KEY.match(key)
                    if not match:
                        continue
                    uid = int(match.group(1))
                    if filter_set is not None and uid not in filter_set:
                        continue
                    raw_at = val.get("at")
                    at = raw_at if isinstance(raw_at, str) else ""
                    if not self._after_clear(cutoffs.get(uid), at):
                        continue
                    rid = val.get("rule_id") if type(val.get("rule_id")) is int else None
                    rname = str(val.get("rule_name") or "")
                    user_marks = marks.setdefault(uid, {})
                    existing = user_marks.get("reminder_test")
                    if existing is None:
                        user_marks["reminder_test"] = {"at": at, "rule_id": rid, "rule_name": rname, "count": 1}
                    elif at > existing["at"]:
                        existing["at"] = at
                        existing["rule_id"] = rid
                        existing["rule_name"] = rname
            if filter_ids is not None:
                tone_rows = self._db.execute(
                    f"SELECT user_id, tone, at, label FROM mail_user_tones WHERE scope=? AND user_id IN ({','.join('?' for _ in filter_ids)})",
                    (scope_key, *filter_ids)).fetchall()
            else:
                tone_rows = self._db.execute("SELECT user_id, tone, at, label FROM mail_user_tones WHERE scope=?", (scope_key,)).fetchall()
            template_tones = {int(r["user_id"]): r for r in tone_rows if r["tone"] in TONES}
            result = {}
            for uid in sorted(marks):
                user_marks = marks[uid]
                idle_mark = user_marks.get("idle_reminder")
                test_mark = user_marks.get("reminder_test")
                idle_info = (
                    {"rule_id": idle_mark["rule_id"], "rule_name": idle_mark["rule_name"], "at": idle_mark["at"]}
                    if idle_mark is not None else None
                )
                test_info = (
                    {"rule_id": test_mark["rule_id"], "rule_name": test_mark["rule_name"], "at": test_mark["at"]}
                    if test_mark is not None else None
                )
                manual_candidates = [
                    (kind, user_marks[kind])
                    for kind in ("manual_console", "manual_native")
                    if kind in user_marks
                ]
                if manual_candidates:
                    manual_kind, manual_mark = max(manual_candidates, key=lambda kv: (kv[1]["at"], kv[0]))
                    manual_info = {"at": manual_mark["at"], "kind": manual_kind}
                else:
                    manual_info = None
                latest_kind, latest_mark = max(user_marks.items(), key=lambda kv: (kv[1]["at"], kv[0]))
                # The tint is that of the most recent mail that carries one. Reminders are always yellow.
                tinted = []
                if idle_info:
                    tinted.append((idle_info["at"], IDLE_TONE, "已发闲置提醒" + (f"（{idle_info['rule_name']}）" if idle_info["rule_name"] else "")))
                if test_info:
                    tinted.append((test_info["at"], IDLE_TONE, "已发测试提醒" + (f"（{test_info['rule_name']}）" if test_info["rule_name"] else "")))
                template = template_tones.get(uid)
                if template is not None and manual_info is not None:
                    tinted.append((template["at"], template["tone"], template["label"] or "已发模板邮件"))
                if tinted:
                    floor = datetime.min.replace(tzinfo=timezone.utc)
                    tone_at, tone, tone_label = max(tinted, key=lambda item: (self._when(item[0]) or floor, item[1]))
                else:
                    tone_at, tone, tone_label = "", None, ""
                result[uid] = {
                    "user_id": uid,
                    "tone": tone,
                    "tone_label": tone_label,
                    "tone_at": tone_at,
                    "reminded": bool(idle_info or test_info),
                    "idle_reminder": idle_info,
                    "reminder_test": test_info,
                    "manual": manual_info,
                    "last_at": latest_mark["at"],
                    "last_kind": latest_kind,
                    "count": sum(m["count"] for m in user_marks.values()),
                }
            return result

    @staticmethod
    def _amount(value):
        if not isinstance(value, str):
            return None
        try:
            number = Decimal(value)
        except InvalidOperation:
            return None
        return number if number.is_finite() else None

    @staticmethod
    def _exact(number):
        return "0" if number == 0 else format(Decimal(number).normalize(), "f")

    @classmethod
    def _shown(cls, number, other):
        # Even six decimals can make a real shortfall look like equality.
        try:
            cents = number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if cents != other.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):
                return cls._exact(cents)
        except InvalidOperation:  # Too many integer digits to quantize.
            pass
        return cls._exact(number)

    @staticmethod
    def _flag_scope(data):
        return (data.get("rule_id"), data.get("site"), data.get("timezone"), data.get("day"))

    def balance_flags(self, *, scope="", now=None, wallets=None, include_dismissed=False):
        """Users the balance rule currently flags, ``{user_id: {tone, label, balance, spent, ...}}``.

        Empty unless an enabled rule produced them for this site, the upstream server's day and within
        the last 15 minutes: a disabled rule, a replaced rule, a changed upstream, a stalled evaluator
        or a new day all mean no tint rather than a stale one. ``wallets`` (uid -> role/status/balance
        read now) re-checks every user against the confirmed usage: only an ordinary active user whose
        current balance is still below it keeps the tint, and the label shows that current balance.
        A flag the administrator dismissed stays hidden until a scan confirms the shortfall ended.
        """
        with self._lock:
            rule = next((r for r in self.list("automations") if r.get("enabled") and r.get("type") == BALANCE_RULE_TYPE), None)
            data = self.get_setting("user_flags", None)
            if rule is None or not isinstance(data, dict) or data.get("rule_id") != rule["id"]:
                return {}
            if str(scope or "").strip().rstrip("/") != data.get("site", ""):
                return {}
            computed = self._when(data.get("computed_at"))
            moment = now or datetime.now(timezone.utc)
            if computed is None or not 0 <= (moment - computed).total_seconds() < BALANCE_FLAG_MAX_AGE_SECONDS:
                return {}
            # Old wallet-only amounts are not today's combined usage. The saved
            # rule timezone is retained for old clients, not used by users-usage.
            if data.get("basis") != BALANCE_USAGE_BASIS:
                return {}
            try:
                zone = ZoneInfo(data.get("timezone"))
                local = moment.astimezone(zone)
            except (ZoneInfoNotFoundError, ValueError, TypeError, KeyError):
                return {}
            if data.get("day") != local.date().isoformat():
                return {}
            midnight = datetime.combine(local.date() + timedelta(days=1), dt_time.min, tzinfo=zone).astimezone(timezone.utc)
            expires = min(midnight, computed + timedelta(seconds=BALANCE_FLAG_MAX_AGE_SECONDS)).astimezone(timezone.utc).isoformat()
            tone = rule.get("color") if rule.get("color") in TONES else "green"
            dismissals = self.get_setting("balance_dismissals", None)
            dismissed = {}
            if isinstance(dismissals, dict) and self._flag_scope(dismissals) == self._flag_scope(data) and isinstance(dismissals.get("users"), dict):
                dismissed = dismissals["users"]
            users = data.get("users") if isinstance(data.get("users"), dict) else {}
            result = {}
            for key, item in users.items():
                if not isinstance(item, dict) or not str(key).isdigit():
                    continue
                uid, episode = int(key), item.get("episode")
                balance, spent = self._amount(item.get("balance")), self._amount(item.get("spent"))
                if not isinstance(episode, str) or not episode or balance is None or spent is None:
                    continue
                if not include_dismissed and dismissed.get(str(uid)) == episode:
                    continue
                if wallets is not None:
                    wallet = wallets.get(uid)
                    if not wallet or wallet.get("role") != "user" or wallet.get("status") != "active" or wallet.get("balance") is None:
                        continue
                    balance = wallet["balance"]
                if spent <= 0 or balance >= spent:
                    continue
                result[uid] = {
                    "tone": tone, "balance": self._exact(balance), "spent": self._exact(spent),
                    "label": f"余额 ${self._shown(balance, spent)} 低于今日总消耗（含订阅） ${self._shown(spent, balance)}",
                    "balance_flag_id": episode, "expires_at": expires}
            return result

    @classmethod
    def _continues_balance_day(cls, previous, scope, now):
        if not isinstance(previous, dict) or not isinstance(previous.get("episodes"), dict):
            return False
        if previous.get("basis") == BALANCE_USAGE_BASIS:
            return cls._flag_scope(previous) == cls._flag_scope(scope)
        # On the first scan after upgrading a wallet-only rule, its timezone
        # may not be the server's. Carry only the episode, never the amount.
        if "basis" in previous or any(previous.get(k) != scope[k] for k in ("rule_id", "site")):
            return False
        at = cls._when(previous.get("computed_at"))
        if at is None or at > now:
            return False
        try:
            return all(at.astimezone(ZoneInfo(s["timezone"])).date().isoformat() == s["day"]
                       for s in (previous, scope))
        except (ZoneInfoNotFoundError, ValueError, TypeError, KeyError, OverflowError):
            return False

    def record_balance_scan(self, *, rule_id, site, zone, day, now, flagged, cleared, truncated):
        """Persist one successful scan: the flags, their per-episode ids and the dismissals still in force.

        An episode lasts from the scan that first flags a user until a scan confirms the shortfall is
        gone (``cleared`` holds only users that scan could actually judge). Users the scan could not
        judge, for instance past the cap of a truncated list, keep their episode and dismissal.
        """
        site = str(site or "").strip().rstrip("/")
        scope = {"rule_id": rule_id, "site": site, "timezone": zone, "day": day}
        with self._lock, self._db:
            previous = self.get_setting("user_flags", None)
            old = previous["episodes"] if self._continues_balance_day(previous, scope, now) else {}
            confirmed = {str(uid) for uid in cleared}
            episodes = {uid: episode for uid, episode in old.items() if uid not in confirmed and isinstance(episode, str)}
            users = {}
            for item in flagged:
                uid = str(item["user_id"])
                episodes[uid] = episodes.get(uid) or secrets.token_hex(12)
                users[uid] = {"balance": item["balance"], "spent": item["spent"], "episode": episodes[uid]}
            dismissals = self.get_setting("balance_dismissals", None)
            kept = {}
            if (old and isinstance(dismissals, dict) and self._flag_scope(dismissals) == self._flag_scope(previous)
                    and isinstance(dismissals.get("users"), dict)):
                kept = {uid: episode for uid, episode in dismissals["users"].items() if episodes.get(uid) == episode}
            self.set_settings({
                "user_flags": scope | {"basis": BALANCE_USAGE_BASIS, "computed_at": now.isoformat(),
                                       "truncated": truncated, "episodes": episodes, "users": users},
                "balance_dismissals": scope | {"users": kept},
            })

    def dismiss_balance_flag(self, *, scope="", user_id, balance_flag_id, wallet=None, now=None):
        """Suppress this user's current balance mark episode. False when the target is stale:
        the mark ended, moved to another episode, rule, day or site, or the live wallet no longer matches."""
        with self._lock, self._db:
            uid = int(user_id)
            wallets = {uid: wallet} if wallet is not None else None
            flag = self.balance_flags(scope=scope, now=now, wallets=wallets, include_dismissed=True).get(uid)
            if flag is None or flag["balance_flag_id"] != balance_flag_id:
                return False
            data = self.get_setting("user_flags", {})
            current = self.get_setting("balance_dismissals", None)
            users = dict(current["users"]) if isinstance(current, dict) and self._flag_scope(current) == self._flag_scope(data) and isinstance(current.get("users"), dict) else {}
            users[str(uid)] = balance_flag_id
            self.set_setting("balance_dismissals", {key: data.get(key) for key in ("rule_id", "site", "timezone", "day")} | {"users": users})
            return True

    def row_states(self, *, scope="", user_ids=None, now=None, wallets=None):
        """Everything that can tint a user's row: mail marks and the balance flag, one entry per user.

        ``tone`` is the one colour to paint (the balance flag is live state and outranks a past mail);
        ``has_mail`` says whether the clear-marks action has anything to clear. Balance rows also carry
        ``balance_expires_at`` and ``balance_flag_id`` (the id the dismiss action must quote).
        """
        with self._lock:
            summaries = self.mail_summaries(scope=scope, user_ids=user_ids)
            wanted = None if user_ids is None else {uid for uid in user_ids if type(uid) is int}
            flags = {uid: flag for uid, flag in self.balance_flags(scope=scope, now=now, wallets=wallets).items() if wanted is None or uid in wanted}
            result = {}
            for uid, summary in summaries.items():
                result[uid] = {**summary, "has_mail": True, "source": "mail" if summary["tone"] else ""}
            for uid, flag in flags.items():
                entry = result.setdefault(uid, {
                    "user_id": uid, "tone": None, "tone_label": "", "tone_at": "", "reminded": False,
                    "idle_reminder": None, "reminder_test": None, "manual": None,
                    "last_at": "", "last_kind": "", "count": 0, "has_mail": False, "source": ""})
                entry.update(tone=flag["tone"], tone_label=flag["label"], tone_at="", source="balance",
                             balance_expires_at=flag["expires_at"], balance_flag_id=flag["balance_flag_id"])
            return result

    def close(self):
        with self._lock:
            self._db.close()

"""Announcement polls: questions an administrator drafts here and publishes only by pasting
the exact standalone marker line into one upstream announcement.

The helper never writes upstream: no announcement is created, edited or sent by this module.
A poll becomes reachable only after exactly one active upstream announcement carries its
complete marker line on a line of its own, and stays reachable only while that same
announcement is visible to the calling member (active, inside its time window and matching
the member's targeting) with the marker still in place. Binding is lazy, immutable and
transactional; once bound, copies of the marker elsewhere neither widen eligibility nor
revoke access, because every read and vote re-verifies the bound announcement in the
member's own visible list with the member's own JWT.

Votes are unique per site, poll and verified user, counted transactionally, never changeable
and never logged with the voter's identity. Questions and options freeze at the first vote;
management edits carry a strict revision so a voter can never answer a wording they did not
see. Administrators see counts only, never who chose what.
"""

import asyncio
import json
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from typing import Annotated
from unicodedata import category

from fastapi import Depends, HTTPException, Request
from pydantic import Field, field_validator

from .schemas import Input
from .upstream import UpstreamError

POLL_ID = re.compile(r"[0-9a-f]{32}")
MARKER_PREFIX = "[参与投票](/custom/sub2api-helper-polls?poll="
QUESTION_LENGTH = 200
OPTION_LENGTH = 100
MIN_OPTIONS, MAX_OPTIONS = 2, 10
REBIND = "上游连接已变更，请刷新后重试"

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS polls_questions (
        scope TEXT NOT NULL, poll_id TEXT NOT NULL, question TEXT NOT NULL, options TEXT NOT NULL,
        multiple INTEGER NOT NULL, closes_at TEXT, closed_at TEXT, revision INTEGER NOT NULL,
        announcement_id INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY (scope, poll_id))""",
    """CREATE TABLE IF NOT EXISTS polls_votes (
        scope TEXT NOT NULL, poll_id TEXT NOT NULL, user_id INTEGER NOT NULL,
        choices TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY (scope, poll_id, user_id))""",
    # One row per option and one (-1) for the number of participants, including multi-select.
    """CREATE TABLE IF NOT EXISTS polls_tallies (
        scope TEXT NOT NULL, poll_id TEXT NOT NULL, choice INTEGER NOT NULL, total INTEGER NOT NULL,
        PRIMARY KEY (scope, poll_id, choice))""",
)


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def valid_poll_id(value):
    return isinstance(value, str) and POLL_ID.fullmatch(value) is not None


def marker_line(poll_id):
    """The exact text a poll's marker must form, alone on its own announcement line."""
    return MARKER_PREFIX + poll_id + ")"


def has_marker(content, poll_id):
    """Whether the complete marker stands on a line of its own. Surrounding whitespace on the
    line is tolerated because Markdown renderers strip it; the link itself must match exactly,
    so no extra text, second link or truncated ID can ever count."""
    if not isinstance(content, str):
        return False
    return any(line.strip() == marker_line(poll_id) for line in content.splitlines())


def marked_polls(contents):
    """Poll ID -> sorted announcement IDs whose content carries that poll's exact standalone
    marker line. Extracted once over a member's visible announcements, so verification never
    re-scans every announcement for every draft."""
    found = {}
    for item in contents:
        seen = None
        for line in str(item.get("content") or "").splitlines():
            line = line.strip()
            if line.startswith(MARKER_PREFIX) and line.endswith(")"):
                poll_id = line[len(MARKER_PREFIX):-1]
                if valid_poll_id(poll_id):
                    seen = seen or set()
                    seen.add(poll_id)
        for poll_id in seen or ():
            found.setdefault(poll_id, []).append(item["id"])
    return {poll_id: sorted(set(ids)) for poll_id, ids in found.items()}


def is_plain(text):
    """Single-line visible text: no line breaks, no control characters, no unpaired surrogates,
    so a question or option is always stored and shown exactly as typed."""
    if not isinstance(text, str):
        return False
    return all(char not in "\n\t" and category(char) not in {"Cc", "Cs"} for char in text)


def _instant(value):
    if not isinstance(value, str) or not 20 <= len(value) <= 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


class PollError(RuntimeError):
    """A poll failure whose detail is a fixed message, safe to show in the helper UI."""

    def __init__(self, detail, status=409):
        super().__init__(detail)
        self.detail = detail
        self.status = status
        self.status_code = status


class PollInput(Input):
    question: str = Field(min_length=1, max_length=QUESTION_LENGTH)
    options: list[str] = Field(min_length=MIN_OPTIONS, max_length=MAX_OPTIONS)
    multiple: bool = Field(strict=True)
    closes_at: datetime | None = None

    @field_validator("question")
    @classmethod
    def question_text(cls, value):
        if not value.strip() or not is_plain(value):
            raise ValueError("问题必须为不含控制字符的单行文本")
        return value.strip()

    @field_validator("options")
    @classmethod
    def option_texts(cls, values):
        cleaned = []
        for value in values:
            if not isinstance(value, str) or len(value) > OPTION_LENGTH or not value.strip() or not is_plain(value):
                raise ValueError("选项必须为不含控制字符的单行文本")
            cleaned.append(value.strip())
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("选项不能重复")
        return cleaned

    @field_validator("closes_at")
    @classmethod
    def aware_deadline(cls, value):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("截止时间必须包含时区")
        return value


class PollCreate(PollInput):
    pass


class PollUpdate(PollInput):
    revision: int = Field(gt=0, strict=True)


class PollRevision(Input):
    revision: int = Field(gt=0, strict=True)


class PollVote(Input):
    choices: list[Annotated[int, Field(strict=True, ge=0, le=MAX_OPTIONS - 1)]] = Field(min_length=1, max_length=MAX_OPTIONS)
    revision: int = Field(gt=0, strict=True)

    @field_validator("choices")
    @classmethod
    def distinct_choices(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("不能重复选择同一选项")
        return values


class Polls:
    """One helper's poll tables, sharing the Store connection and lock so every vote and every
    management edit is serialized with the rest of this instance's writes. Rows belong to the
    bound upstream instance by ``scope``: another site's data is invisible, never mixed."""

    def __init__(self, store):
        self._store, self._db, self._lock = store, store._db, store._lock
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            for statement in SCHEMA:
                self._db.execute(statement)

    def _row(self, scope, poll_id):
        row = self._db.execute("SELECT * FROM polls_questions WHERE scope=? AND poll_id=?", (scope, poll_id)).fetchone()
        return self._shape(row) if row else None

    @staticmethod
    def _shape(row):
        try:
            options = json.loads(row["options"])
        except (ValueError, TypeError):
            options = None
        if not isinstance(options, list) or not MIN_OPTIONS <= len(options) <= MAX_OPTIONS or any(not isinstance(item, str) for item in options):
            return None  # a corrupt question can neither be shown nor answered
        return {"poll_id": row["poll_id"], "question": row["question"], "options": options,
                "multiple": bool(row["multiple"]), "closes_at": row["closes_at"], "closed_at": row["closed_at"],
                "revision": row["revision"], "announcement_id": row["announcement_id"],
                "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def get(self, scope, poll_id):
        with self._lock:
            return self._row(scope, poll_id)

    def list(self, scope):
        with self._lock:
            rows = self._db.execute("SELECT * FROM polls_questions WHERE scope=? ORDER BY rowid DESC", (scope,)).fetchall()
            return [shaped for row in rows if (shaped := self._shape(row)) is not None]

    def create(self, scope, question, options, multiple, closes_at):
        with self._lock, self._db:
            self._db.execute('BEGIN IMMEDIATE')
            for _ in range(20):
                poll_id = secrets.token_hex(16)
                if self._row(scope, poll_id) is None:
                    break
            else:
                raise PollError("无法分配投票 ID，请重试", 502)
            stamp = utcnow()
            self._db.execute(
                """INSERT INTO polls_questions(scope, poll_id, question, options, multiple, closes_at,
                       closed_at, revision, announcement_id, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,NULL,1,NULL,?,?)""",
                (scope, poll_id, question, json.dumps(options, ensure_ascii=False), int(multiple), closes_at, stamp, stamp))
            return self._row(scope, poll_id)

    def bind(self, scope, poll_id, announcement_id):
        """Lock the one announcement this poll belongs to, or adopt the binding another
        request just made. Binding never changes once written: either announcement is the one
        every later verification re-checks in the member's own visible list."""
        with self._lock, self._db:
            self._db.execute('BEGIN IMMEDIATE')
            row = self._row(scope, poll_id)
            if row is None:
                return None
            if row["announcement_id"] is not None:
                return row["announcement_id"]
            self._db.execute("UPDATE polls_questions SET announcement_id=?, updated_at=? WHERE scope=? AND poll_id=?",
                             (int(announcement_id), utcnow(), scope, poll_id))
            return int(announcement_id)

    def _has_votes(self, scope, poll_id):
        return self._db.execute('SELECT 1 FROM polls_votes WHERE scope=? AND poll_id=? LIMIT 1',
                                (scope, poll_id)).fetchone() is not None

    def results(self, scope, poll_id, option_count):
        # Never scan or deserialize every voter's ballot to display a running total.
        with self._lock:
            totals = dict(self._db.execute('SELECT choice,total FROM polls_tallies WHERE scope=? AND poll_id=?',
                                           (scope, poll_id)))
        return {'voters': totals.get(-1, 0), 'counts': [totals.get(i, 0) for i in range(option_count)]}

    def vote_of(self, scope, poll_id, user_id):
        with self._lock:
            row = self._db.execute("SELECT choices FROM polls_votes WHERE scope=? AND poll_id=? AND user_id=?",
                                   (scope, poll_id, int(user_id))).fetchone()
            if row is None:
                return None
            try:
                choices = json.loads(row["choices"])
            except (ValueError, TypeError):
                return None
            return choices if isinstance(choices, list) and all(type(choice) is int for choice in choices) else None

    def update_draft(self, scope, poll_id, value):
        """Rewrite a question only while it has no votes at all. The revision check and the
        frozen-at-first-vote rule share one transaction with the write."""
        with self._lock, self._db:
            self._db.execute('BEGIN IMMEDIATE')
            row = self._row(scope, poll_id)
            if row is None:
                raise PollError("投票不存在", 404)
            if row["revision"] != value.revision:
                raise PollError("投票已被其他人修改，请刷新后重试")
            if self._has_votes(scope, poll_id):
                raise PollError("已有用户投票，题目与选项已冻结，不能再修改")
            if self.closed(row):
                raise PollError('投票已结束，不能再修改')
            closes_at = value.closes_at.astimezone(timezone.utc).isoformat() if value.closes_at is not None else None
            self._db.execute(
                """UPDATE polls_questions SET question=?, options=?, multiple=?, closes_at=?, revision=revision+1, updated_at=?
                   WHERE scope=? AND poll_id=?""",
                (value.question, json.dumps(value.options, ensure_ascii=False), int(value.multiple), closes_at,
                 utcnow(), scope, poll_id))
            return self._row(scope, poll_id)

    def close(self, scope, poll_id, revision):
        """End voting now. Closing is idempotent for a matching revision: a double-click or a
        retried request reports the same closed poll instead of failing."""
        with self._lock, self._db:
            self._db.execute('BEGIN IMMEDIATE')
            row = self._row(scope, poll_id)
            if row is None:
                raise PollError("投票不存在", 404)
            if row["revision"] != revision:
                raise PollError("投票已被其他人修改，请刷新后重试")
            if row["closed_at"] is None:
                self._db.execute("UPDATE polls_questions SET closed_at=?, updated_at=? WHERE scope=? AND poll_id=?",
                                 (utcnow(), utcnow(), scope, poll_id))
            return self._row(scope, poll_id)

    def vote(self, scope, poll_id, user_id, choices, revision):
        """Count one ballot exactly once. Everything is re-read inside the transaction: the
        question, its revision, the deadline, the manual close and any ballot this user already
        cast. A replay of the same choices is the same vote and answers as if it just succeeded;
        different choices are refused, because a cast vote never changes."""
        with self._lock, self._db:
            self._db.execute('BEGIN IMMEDIATE')
            row = self._row(scope, poll_id)
            if row is None:
                raise PollError("投票不存在", 404)
            options_count = len(row["options"])
            if any(choice >= options_count for choice in choices):
                raise PollError("所选选项不存在", 422)
            if not row["multiple"] and len(choices) != 1:
                raise PollError("该投票只能选择一项", 422)
            # The gate comes first: once a poll is closed, past its deadline or no longer the
            # wording this submission saw, nothing answers as a counted vote — not even a retry
            # of a ballot that is already in the box.
            if row["closed_at"] is not None or self.expired(row):
                raise PollError("投票已结束")
            if row["revision"] != revision:
                raise PollError("投票内容已更新，请刷新确认最新题目后再投票")
            existing = self._db.execute("SELECT choices FROM polls_votes WHERE scope=? AND poll_id=? AND user_id=?",
                                        (scope, poll_id, int(user_id))).fetchone()
            if existing is not None:
                try:
                    cast = json.loads(existing["choices"])
                except (ValueError, TypeError):
                    cast = None
                if isinstance(cast, list) and sorted(cast) == sorted(choices):
                    return self._row(scope, poll_id), sorted(cast)
                raise PollError("您已投过票，不能更改选择")
            try:
                self._db.execute("INSERT INTO polls_votes(scope, poll_id, user_id, choices, created_at) VALUES (?,?,?,?,?)",
                                 (scope, poll_id, int(user_id), json.dumps(sorted(choices)), utcnow()))
            except sqlite3.IntegrityError:
                # No new ballot exists, so no tally may move either: the conflicting row is
                # re-read below and the totals already count it exactly once. It must not happen
                # under the process lock, but the constraint is the real guarantee.
                cast = self.vote_of(scope, poll_id, user_id)
                if cast is not None and sorted(cast) == sorted(choices):
                    return self._row(scope, poll_id), sorted(cast)
                raise PollError("您已投过票，不能更改选择") from None
            # Count only a newly inserted ballot, in the very same transaction. Tally distinct
            # options alone: a duplicated index is one voter choosing that option once.
            self._db.executemany(
                '''INSERT INTO polls_tallies(scope,poll_id,choice,total) VALUES (?,?,?,1)
                   ON CONFLICT(scope,poll_id,choice) DO UPDATE SET total=total+1''',
                ((scope, poll_id, choice) for choice in {-1, *choices}))
            return row, sorted(choices)

    def delete_draft(self, scope, poll_id, revision):
        """Remove a question only while nothing ties it to the world: never bound to an
        announcement, never voted. The reference scan upstream happens before this transaction;
        here the revision, the binding and the ballot count are verified one last time."""
        with self._lock, self._db:
            self._db.execute('BEGIN IMMEDIATE')
            row = self._row(scope, poll_id)
            if row is None:
                raise PollError("投票不存在", 404)
            if row["revision"] != revision:
                raise PollError("投票已被其他人修改，请刷新后重试")
            if row["announcement_id"] is not None:
                raise PollError("投票已关联公告，不能清理；如需结束请使用提前关闭")
            if self._has_votes(scope, poll_id):
                raise PollError("已有用户投票，不能删除记录")
            self._db.execute("DELETE FROM polls_votes WHERE scope=? AND poll_id=?", (scope, poll_id))
            self._db.execute("DELETE FROM polls_tallies WHERE scope=? AND poll_id=?", (scope, poll_id))
            self._db.execute("DELETE FROM polls_questions WHERE scope=? AND poll_id=?", (scope, poll_id))
            return True

    @staticmethod
    def expired(row, moment=None):
        closes_at = _instant(row["closes_at"]) if row["closes_at"] else None
        if closes_at is None:
            return False
        return closes_at <= (moment or datetime.now(timezone.utc))

    @classmethod
    def closed(cls, row, moment=None):
        return row["closed_at"] is not None or cls.expired(row, moment)


def install_polls(app, admin_api, portal_api, store, upstream, site, native_admin, native_user,
                  admin, portal, module_access, limit, generation):
    """Four entry points over one ballot box: the upstream admin UI's management rows, the
    helper console's identical management API, the embedded portal's vote page and the native
    in-place vote inside the announcement popup. User routes answer through ``module_access``
    only; management routes are always available to verified administrators so drafts can be
    prepared before the menu goes live. Nothing here ever writes upstream."""
    polls = Polls(store)
    prefix = "/_helper/api/native"

    def scope():
        return str(site() or "").strip().rstrip("/")

    def state():
        return scope(), generation()

    def check_state(expected):
        if expected != state():
            raise HTTPException(409, REBIND)

    def require_scope():
        if not scope():
            raise HTTPException(409, "请先连接 sub2api，再使用公告投票")

    def view(row, *, choices, results):
        return {"id": row["poll_id"], "question": row["question"], "options": list(row["options"]),
                "multiple": row["multiple"],
                "closes_at": row["closes_at"], "closed": Polls.closed(row), "revision": row["revision"],
                "choices": choices, "results": results}

    def user_view(row, user_id):
        cast = polls.vote_of(scope(), row["poll_id"], user_id)
        results = polls.results(scope(), row["poll_id"], len(row["options"])) if cast is not None else None
        return view(row, choices=cast or [], results=results)

    def admin_view(row):
        return {**view(row, choices=[], results=polls.results(scope(), row["poll_id"], len(row["options"]))),
                "announcement_id": row["announcement_id"]}

    async def visible_announcements(token):
        """This member's visible announcements in one upstream read, with the member's own JWT.
        A lost login reads as such; anything else is the adapter's upstream failure."""
        try:
            return await upstream.user_announcements(token)
        except UpstreamError as exc:
            if exc.status in (401, 403):
                raise HTTPException(401, "sub2api 登录已失效") from None
            raise

    binding_reads = {}

    async def initial_search(poll_id, expected):
        # A popup can be opened by many readers at the same time. Share only
        # the in-flight management lookup, never a user's announcement list.
        key = (expected, poll_id)
        task = binding_reads.get(key)
        if task is None:
            async def search():
                check_state(expected)
                return await upstream.search_announcements(poll_id)

            task = asyncio.create_task(search())
            binding_reads[key] = task

            def done(completed):
                binding_reads.pop(key, None)
                if not completed.cancelled():
                    completed.exception()  # the last waiter may have disconnected

            task.add_done_callback(done)
        return await asyncio.shield(task)

    async def verify(row, markers, expected, identity):
        """The poll row as the calling member may use it, or a 404. ``markers`` is the exact
        standalone-marker extraction of this member's visible announcements. For an unbound
        poll the one visible announcement carrying its marker must also be the only active
        announcement with that marker anywhere upstream; the management search for the bare
        random ID only narrows candidates and every hit is re-matched line by line. A bound
        poll must still sit in that same announcement, in this member's own visible list."""
        if row["announcement_id"] is None:
            hits = markers.get(row["poll_id"], [])
            if len(hits) != 1:
                raise HTTPException(404, "投票不存在或未发布")
            try:
                # The bare random ID, not the Markdown: any hit is a candidate, none is authority.
                found = await initial_search(row['poll_id'], expected)
            except UpstreamError as exc:
                if exc.status == 409:
                    # Uniqueness cannot be proven, so the poll cannot be published at all.
                    raise HTTPException(404, "投票不存在或未发布") from None
                raise
            # The network is over: a module revoked or a binding replaced mid-verification ends
            # this request before it can write anything, even the immutable binding itself.
            module_access("polls", identity)
            check_state(expected)
            active = [item for item in found if item["status"] == "active" and has_marker(item["content"], row["poll_id"])]
            if len(active) != 1 or active[0]["id"] != hits[0]:
                raise HTTPException(404, "投票不存在或未发布")
            bound = polls.bind(scope(), row["poll_id"], active[0]["id"])
            if bound is None:
                raise HTTPException(404, "投票不存在或未发布")
            row = polls.get(scope(), row["poll_id"])
            if row is None:
                raise HTTPException(404, "投票不存在或未发布")
        if row["announcement_id"] not in markers.get(row["poll_id"], []):
            raise HTTPException(404, "投票不存在或未发布")
        return row

    def check_identity(identity):
        """The JWT was verified against the binding marked in the identity itself. If that is
        not the live binding anymore, the token belongs to another upstream and never leaves
        this process — before the first send, not only after it."""
        if identity.get("generation") != generation():
            raise HTTPException(409, REBIND)

    async def verified_poll(poll_id, identity):
        module_access("polls", identity)
        require_scope()
        if not valid_poll_id(poll_id):
            raise HTTPException(404, "投票不存在或未发布")
        check_identity(identity)
        expected = state()
        visible = await visible_announcements(identity["token"])
        check_state(expected)
        row = polls.get(scope(), poll_id)
        if row is None:
            raise HTTPException(404, "投票不存在或未发布")
        verified_row = await verify(row, marked_polls(visible), expected, identity)
        # The module switch and the binding are re-read after the network: a revoked module or a
        # changed upstream in the middle of verification ends the request rather than trailing it.
        module_access("polls", identity)
        check_state(expected)
        return verified_row

    async def user_read(poll_id, identity):
        row = await verified_poll(poll_id, identity)
        return user_view(row, identity["profile"]["id"])

    async def user_vote(poll_id, value, identity, request):
        # The original proxy can be the peer for an entire site. Separate
        # verified voters, without relying on any forwarded client header.
        limit(request, f"polls.vote:{identity['profile']['id']}", 30)
        row = await verified_poll(poll_id, identity)
        try:
            row, _cast = polls.vote(scope(), poll_id, identity["profile"]["id"], value.choices, value.revision)
        except PollError as exc:
            raise HTTPException(exc.status, exc.detail) from None
        return user_view(row, identity["profile"]["id"])

    async def user_list(identity, focus, after):
        module_access('polls', identity)
        require_scope()
        check_identity(identity)
        expected = state()
        visible = await visible_announcements(identity['token'])
        check_state(expected)
        markers = marked_polls(visible)
        # Only look up IDs in this member's announcements. Prioritize a deep link
        # without granting access to it. Bound the number of first-time lookups,
        # but never silently lose later polls behind five ambiguous markers.
        ordered = sorted(markers, key=lambda ident: (ident != focus, ident))
        if after:
            if after not in markers:
                raise HTTPException(409, '可见公告已变化，请重新加载')
            ordered = ordered[ordered.index(after) + 1:]
        items = []
        attempts = 0
        result = {'items': items}
        for index, poll_id in enumerate(ordered):
            row = polls.get(scope(), poll_id)
            if row is None:
                continue
            needs_search = row['announcement_id'] is None and len(markers[poll_id]) == 1
            if len(items) >= 50 or (needs_search and attempts >= 5):
                result['after'] = ordered[index - 1]
                break
            attempts += int(needs_search)
            try:
                verified_row = await verify(row, markers, expected, identity)
            except HTTPException as exc:
                if exc.status_code == 404:
                    continue
                raise
            items.append(user_view(verified_row, identity['profile']['id']))
        module_access('polls', identity)
        check_state(expected)
        return result

    # Member routes, native and portal alike: both re-verify the announcement and the module
    # on every call, and both count through the same transaction. Reads are rate-limited too:
    # verifying an unbound poll can cost a bounded management search upstream, and a visible
    # marker that never binds must not become an amplification loop.
    @app.get(prefix + "/polls/{poll_id}")
    async def native_read_poll(request: Request, poll_id: str, identity=Depends(native_user)):
        limit(request, f"polls.read:{identity['profile']['id']}", 60)
        return await user_read(poll_id, identity)

    @app.post(prefix + "/polls/{poll_id}/vote")
    async def native_vote_poll(value: PollVote, request: Request, poll_id: str, identity=Depends(native_user)):
        return await user_vote(poll_id, value, identity, request)

    @portal_api.get("/polls")
    async def portal_list_polls(request: Request, focus: str = '', after: str = '', identity=Depends(portal)):
        limit(request, f"polls.read:{identity['profile']['id']}", 60)
        if (focus and not valid_poll_id(focus)) or (after and not valid_poll_id(after)):
            raise HTTPException(422, '投票定位参数无效')
        return await user_list(identity, focus, after)

    @portal_api.post("/polls/{poll_id}/vote")
    async def portal_vote_poll(value: PollVote, request: Request, poll_id: str, identity=Depends(portal)):
        return await user_vote(poll_id, value, identity, request)

    # Management, shared by the helper console API and the native rows. A draft is prepared
    # here; publishing is the administrator pasting the marker into the upstream editor, never
    # a write from this module.
    def actor_id(identity):
        return identity.get("id") if isinstance(identity, dict) else None

    async def manage_list():
        require_scope()
        return {"items": [admin_view(row) for row in polls.list(scope())]}

    async def manage_create(value, actor, request):
        limit(request, "polls.write", 30)
        require_scope()
        if value.closes_at is not None and value.closes_at.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            raise HTTPException(422, "截止时间必须晚于当前时间")
        closes_at = value.closes_at.astimezone(timezone.utc).isoformat() if value.closes_at is not None else None
        row = polls.create(scope(), value.question, value.options, value.multiple, closes_at)
        detail = f"actor={actor_id(actor)}" if actor_id(actor) is not None else ""
        store.audit("polls.create", row["poll_id"], detail=detail)
        return admin_view(row)

    async def manage_update(poll_id, value, actor, request):
        limit(request, "polls.write", 30)
        require_scope()
        if not valid_poll_id(poll_id):
            raise HTTPException(404, "投票不存在")
        if value.closes_at is not None and value.closes_at.astimezone(timezone.utc) <= datetime.now(timezone.utc):
            raise HTTPException(422, "截止时间必须晚于当前时间")
        try:
            row = polls.update_draft(scope(), poll_id, value)
        except PollError as exc:
            raise HTTPException(exc.status, exc.detail) from None
        detail = f"actor={actor_id(actor)}" if actor_id(actor) is not None else ""
        store.audit("polls.update", poll_id, detail=(detail + " " if detail else "") + f"revision={row['revision']}")
        return admin_view(row)

    async def manage_close(poll_id, value, actor, request):
        limit(request, "polls.write", 30)
        require_scope()
        if not valid_poll_id(poll_id):
            raise HTTPException(404, "投票不存在")
        try:
            row = polls.close(scope(), poll_id, value.revision)
        except PollError as exc:
            raise HTTPException(exc.status, exc.detail) from None
        detail = f"actor={actor_id(actor)}" if actor_id(actor) is not None else ""
        store.audit("polls.close", poll_id, detail=detail)
        return admin_view(row)

    async def manage_delete(poll_id, value, actor, request):
        """Remove a never-published draft. Before the local row may go, the upstream announcement
        list — every status, not only active — must provably contain no copy of the marker. A
        search that cannot answer completely refuses the cleanup instead of guessing."""
        limit(request, "polls.write", 30)
        require_scope()
        if not valid_poll_id(poll_id):
            raise HTTPException(404, "投票不存在")
        row = polls.get(scope(), poll_id)
        if row is None:
            raise HTTPException(404, "投票不存在")
        if row["announcement_id"] is not None:
            raise HTTPException(409, "投票已关联公告，不能清理；如需结束请使用提前关闭")
        if polls.results(scope(), poll_id, len(row["options"]))["voters"]:
            raise HTTPException(409, "已有用户投票，不能删除记录")
        expected = state()
        try:
            found = await upstream.search_announcements(poll_id)
        except UpstreamError as exc:
            if exc.status == 409:
                raise HTTPException(409, "无法确认上游公告没有引用该投票，已拒绝清理") from None
            raise
        check_state(expected)
        # Any mention of the ID in any announcement body — marker-shaped or mangled — means the
        # draft is not orphan garbage. Only a body that provably never names it allows cleanup.
        if any(poll_id in item["content"] for item in found):
            raise HTTPException(409, "仍有公告引用该投票，请先在 sub2api 中移除正文内的投票链接")
        try:
            polls.delete_draft(scope(), poll_id, value.revision)
        except PollError as exc:
            raise HTTPException(exc.status, exc.detail) from None
        detail = f"actor={actor_id(actor)}" if actor_id(actor) is not None else ""
        store.audit("polls.delete", poll_id, detail=detail)
        return {"ok": True}

    @admin_api.get("/polls", dependencies=[Depends(admin)])
    async def admin_list_polls():
        return await manage_list()

    @admin_api.post("/polls", dependencies=[Depends(admin)])
    async def admin_create_poll(value: PollCreate, request: Request):
        return await manage_create(value, None, request)

    @admin_api.put("/polls/{poll_id}", dependencies=[Depends(admin)])
    async def admin_update_poll(value: PollUpdate, request: Request, poll_id: str):
        return await manage_update(poll_id, value, None, request)

    @admin_api.post("/polls/{poll_id}/close", dependencies=[Depends(admin)])
    async def admin_close_poll(value: PollRevision, request: Request, poll_id: str):
        return await manage_close(poll_id, value, None, request)

    @admin_api.delete("/polls/{poll_id}", dependencies=[Depends(admin)])
    async def admin_delete_poll(value: PollRevision, request: Request, poll_id: str):
        return await manage_delete(poll_id, value, None, request)

    @app.get(prefix + "/admin/polls")
    async def native_admin_list_polls(actor=Depends(native_admin)):
        return await manage_list()

    @app.post(prefix + "/admin/polls")
    async def native_admin_create_poll(value: PollCreate, request: Request, actor=Depends(native_admin)):
        return await manage_create(value, actor, request)

    @app.put(prefix + "/admin/polls/{poll_id}")
    async def native_admin_update_poll(value: PollUpdate, request: Request, poll_id: str, actor=Depends(native_admin)):
        return await manage_update(poll_id, value, actor, request)

    @app.post(prefix + "/admin/polls/{poll_id}/close")
    async def native_admin_close_poll(value: PollRevision, request: Request, poll_id: str, actor=Depends(native_admin)):
        return await manage_close(poll_id, value, actor, request)

    @app.delete(prefix + "/admin/polls/{poll_id}")
    async def native_admin_delete_poll(value: PollRevision, request: Request, poll_id: str, actor=Depends(native_admin)):
        return await manage_delete(poll_id, value, actor, request)

    return polls

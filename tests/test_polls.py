"""Announcement polls: binding, eligibility, counting and management rules."""

import json
import threading
import unittest
from copy import deepcopy

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from helper.polls import install_polls, marker_line
from helper.store import Store
from helper.upstream import Upstream, UpstreamError

SITE = "https://upstream.test"
ADMIN_JWT = "admin-jwt"


def make_poll_body(**changes):
    return {"question": "最喜欢哪个颜色？", "options": ["红色", "蓝色"], "multiple": False,
            "closes_at": None} | changes


class FakeUpstream:
    """Upstream announcement semantics in memory: the member list answers exactly the active,
    in-window, targeted rows (targeting itself is out of scope, so the caller sets per-user
    visibility), and the management search is the same case-insensitive title-or-content
    contains filter upstream applies, paginated like the real endpoint."""

    def __init__(self, visible=None):
        self.announcements = {}
        self.visible = dict(visible or {7: set(), 8: set(), 98: set()})
        self.user_reads = 0
        self.search_reads = 0
        self.fail_user = None
        self.fail_search = None

    def save(self, row):
        self.announcements[row["id"]] = deepcopy(row)

    def publish(self, announcement_id, poll_id, uid=7, status="active", title="系统公告", content=None):
        if content is None:
            content = "大家好。\n\n" + marker_line(poll_id) + "\n\n谢谢。"
        row = {"id": announcement_id, "title": title, "content": content, "status": status}
        self.save(row)
        self.visible.setdefault(uid, set()).add(announcement_id)
        return row

    async def user_announcements(self, token):
        self.user_reads += 1
        if self.fail_user:
            raise self.fail_user
        uid = int(token.split("-")[1])
        return [{"id": row["id"], "content": row["content"]}
                for aid in sorted(self.visible.get(uid, set()))
                if (row := self.announcements.get(aid)) is not None and row["status"] == "active"]

    async def search_announcements(self, search, max_pages=5):
        self.search_reads += 1
        if self.fail_search:
            raise self.fail_search
        needle = search.lower()
        hits = [{"id": row["id"], "status": row["status"], "content": row["content"]}
                for row in sorted(self.announcements.values(), key=lambda item: item["id"])
                if needle in row["title"].lower() or needle in row["content"].lower()]
        if len(hits) > max_pages * 100:
            raise UpstreamError("sub2api 公告搜索结果过多，无法确认唯一性", 409)
        return hits


class Rig:
    def __init__(self, test, visible=None, site=SITE):
        test.addCleanup(self.close)
        self.store = Store(":memory:")
        self.upstream = FakeUpstream(visible)
        self.modules = {"polls": True}
        self.visibility = {"polls": "user"}
        self.site = [site]
        self.generation = [0]
        self.limits = []
        app = FastAPI()

        @app.exception_handler(UpstreamError)
        async def upstream_error(request, exc):
            return JSONResponse(status_code=502, content={"detail": str(exc)})

        async def native_admin(authorization: str = Header(default="")):
            if authorization != "Bearer " + ADMIN_JWT:
                raise HTTPException(401, "sign in")
            return {"id": 98, "role": "admin", "status": "active"}

        self.bump_after_capture = [False]

        async def capture(uid, token):
            identity = {"profile": {"id": uid, "role": "admin" if uid == 98 else "user", "status": "active"},
                        "token": token, "generation": self.generation[0]}
            if self.bump_after_capture[0]:
                # A rebind lands right after the session verification captured this identity:
                # the handler receives it with a generation that is already stale.
                self.generation[0] += 1
            yield identity

        async def native_user(authorization: str = Header(default="")):
            if not authorization.startswith("Bearer user-"):
                raise HTTPException(401, "sign in")
            uid = int(authorization[len("Bearer user-"):])
            async for identity in capture(uid, authorization[7:]):
                yield identity

        async def portal_user(x_portal_session: str = Header(default="")):
            if not x_portal_session.startswith("session-"):
                raise HTTPException(401, "open from the menu")
            uid = int(x_portal_session[len("session-"):])
            async for identity in capture(uid, "user-" + str(uid)):
                yield identity

        async def admin_user(authorization: str = Header(default="")):
            if authorization != "Bearer helper-admin":
                raise HTTPException(401, "connect first")

        def module_access(module, identity):
            if not self.modules.get(module):
                raise HTTPException(404, "该功能尚未上线")
            if self.visibility.get(module) == "admin" and identity["profile"]["role"] != "admin":
                raise HTTPException(403, "该功能仅管理员可用")
            return {}

        def limit(request, category, count):
            self.limits.append((category, count))

        admin_api, portal_api = APIRouter(), APIRouter()
        self.polls = install_polls(app, admin_api, portal_api, self.store, self.upstream,
                                   lambda: self.site[0], native_admin, native_user, admin_user, portal_user,
                                   module_access, limit, lambda: self.generation[0])
        app.include_router(admin_api, prefix="/_helper/api/admin")
        app.include_router(portal_api, prefix="/_helper/api/portal")
        self.app = app
        self.client = TestClient(app)
        self.client.headers.update({"Authorization": "Bearer user-7"})

    def close(self):
        self.client.close()
        self.store.close()

    # -- client helpers -----------------------------------------------------
    def native_get(self, poll_id, uid=7):
        return self.client.get(f"/_helper/api/native/polls/{poll_id}",
                               headers={"Authorization": f"Bearer user-{uid}"})

    def native_vote(self, poll_id, choices, revision, uid=7):
        return self.client.post(f"/_helper/api/native/polls/{poll_id}/vote",
                                json={"choices": choices, "revision": revision},
                                headers={"Authorization": f"Bearer user-{uid}"})

    def portal_list(self, uid=7):
        return self.client.get("/_helper/api/portal/polls", headers={"X-Portal-Session": f"session-{uid}"})

    def portal_vote(self, poll_id, choices, revision, uid=7):
        return self.client.post(f"/_helper/api/portal/polls/{poll_id}/vote",
                                json={"choices": choices, "revision": revision},
                                headers={"X-Portal-Session": f"session-{uid}"})

    def console(self, method, path, **kwargs):
        return self.client.request(method, "/_helper/api/admin" + path,
                                   headers={"Authorization": "Bearer helper-admin"}, **kwargs)

    def native_admin(self, method, path, **kwargs):
        return self.client.request(method, "/_helper/api/native/admin" + path,
                                   headers={"Authorization": "Bearer " + ADMIN_JWT}, **kwargs)

    def manage(self, use_console=False):
        # both management clients already carry their full prefix; the path is the same shape
        return (self.console, "/polls") if use_console else (self.native_admin, "/polls")

    def create(self, use_console=False, **changes):
        client, prefix = self.manage(use_console)
        response = client("POST", prefix, json=make_poll_body(**changes))
        assert response.status_code == 200, response.text
        return response.json()

    def update(self, poll, use_console=False, **changes):
        client, prefix = self.manage(use_console)
        body = {"question": poll["question"], "options": poll["options"], "multiple": poll["multiple"],
                "closes_at": poll["closes_at"], "revision": poll["revision"]} | changes
        return client("PUT", f"{prefix}/{poll['id']}", json=body)

    def close_poll(self, poll, revision=None, use_console=False):
        client, prefix = self.manage(use_console)
        return client("POST", f"{prefix}/{poll['id']}/close", json={"revision": poll["revision"] if revision is None else revision})

    def delete_poll(self, poll, revision=None, use_console=False):
        client, prefix = self.manage(use_console)
        return client("DELETE", f"{prefix}/{poll['id']}", json={"revision": poll["revision"] if revision is None else revision})

    def publish(self, poll, **kwargs):
        return self.upstream.publish(1, poll["id"], **kwargs)


class ContractTests(unittest.TestCase):
    def test_marker_is_the_exact_standalone_link_line(self):
        self.assertEqual(marker_line("ab" * 16), "[参与投票](/custom/sub2api-helper-polls?poll=" + "ab" * 16 + ")")


class CreationTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(self)

    def test_console_create_returns_the_full_question_without_results(self):
        poll = self.rig.create(use_console=True, closes_at="2030-01-01T00:00:00+08:00")
        self.assertEqual(poll["revision"], 1)
        self.assertEqual(len(poll["id"]), 32)
        self.assertEqual(poll["announcement_id"], None)
        self.assertEqual(poll["results"], {"voters": 0, "counts": [0, 0]})
        self.assertEqual(poll["choices"], [])
        self.assertEqual(poll["closed"], False)
        # normalized to an explicit instant, regardless of the input offset spelling
        self.assertEqual(poll["closes_at"], "2029-12-31T16:00:00+00:00")
        listing = self.rig.console("GET", "/polls").json()
        self.assertEqual([item["id"] for item in listing["items"]], [poll["id"]])

    def test_create_validation(self):
        invalid = [
            {"options": ["只有一个"]},
            {"options": ["重复", "重复"]},
            {"options": ["x"] * 11},
            {"options": ["好", "坏\n带换行"]},
            {"question": ""},
            {"question": "控制\x01字符"},
            {"multiple": "yes"},
            {"closes_at": "2020-01-01T00:00:00+00:00"},  # 过去
            {"closes_at": "2030-01-01T00:00:00"},  # 无时区
            {"unexpected": 1},
        ]
        for changes in invalid:
            response = self.rig.native_admin("POST", "/polls", json=make_poll_body(**changes))
            self.assertEqual(response.status_code, 422, (changes, response.text))
        self.assertEqual(self.rig.console("GET", "/polls").json()["items"], [])

    def test_management_is_available_before_the_module_is_enabled(self):
        self.rig.modules["polls"] = False
        poll = self.rig.create()
        self.assertEqual(self.rig.console("GET", "/polls").status_code, 200)
        # but user routes still follow the module gate
        self.rig.publish(poll)
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 404)

    def test_unbound_helper_refuses_polls(self):
        self.rig.site[0] = ""
        self.assertEqual(self.rig.native_admin("POST", "/polls", json=make_poll_body()).status_code, 409)
        self.assertEqual(self.rig.console("GET", "/polls").status_code, 409)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(self)

    def test_unpublished_draft_is_invisible_to_members(self):
        poll = self.rig.create()
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 404)
        self.assertEqual(self.rig.portal_list().json(), {"items": []})
        self.assertEqual(self.rig.upstream.search_reads, 0)  # no visible marker: never scans upstream

    def test_publishing_binds_and_serves_the_member_view(self):
        poll = self.rig.create()
        self.rig.publish(poll)
        response = self.rig.native_get(poll["id"])
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["id"], body["question"], body["revision"]), (poll["id"], poll["question"], 1))
        self.assertIsNone(body["results"])  # not voted yet
        self.assertEqual(body["choices"], [])
        self.assertNotIn("announcement_id", body)  # the management view is never served to members
        stored = self.rig.console("GET", "/polls").json()["items"][0]
        self.assertEqual(stored["announcement_id"], 1)
        self.assertEqual(self.rig.upstream.user_reads, 1)

    def test_marker_must_stand_alone_on_its_own_line(self):
        poll = self.rig.create()
        for content in ("见 " + marker_line(poll["id"]),
                        "前缀" + marker_line(poll["id"]),
                        marker_line(poll["id"]) + " 后缀",
                        "[" + marker_line(poll["id"]),  # extra bracket
                        marker_line(poll["id"]).replace("?poll=", "?poll=x")):
            self.rig.upstream.save({"id": 1, "title": "t", "content": content, "status": "active"})
            self.rig.upstream.visible[7] = {1}
            self.assertEqual(self.rig.native_get(poll["id"]).status_code, 404, content)
            self.assertIsNone(self.rig.polls.get(SITE, poll["id"])["announcement_id"])
        # the exact line with ordinary surrounding whitespace is the marker
        self.rig.upstream.save({"id": 1, "title": "t", "content": "  " + marker_line(poll["id"]) + "  ", "status": "active"})
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 200)

    def test_binding_requires_the_unique_active_announcement(self):
        poll = self.rig.create()
        # the visible one plus a second active copy anywhere upstream: ambiguous, never bound
        self.rig.publish(poll)
        self.rig.upstream.save({"id": 2, "title": "其他", "content": marker_line(poll["id"]), "status": "active"})
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 404)
        self.assertIsNone(self.rig.polls.get(SITE, poll["id"])["announcement_id"])
        # a draft copy is not an active duplicate: binding proceeds once the active copy is gone
        self.rig.upstream.announcements[2]["status"] = "draft"
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 200)
        self.assertEqual(self.rig.polls.get(SITE, poll["id"])["announcement_id"], 1)

    def test_title_only_hits_are_not_markers(self):
        poll = self.rig.create()
        self.rig.publish(poll)
        self.rig.upstream.save({"id": 2, "title": "公告 " + marker_line(poll["id"]), "content": "正文没有链接", "status": "active"})
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 200)

    def test_marker_in_an_invisible_announcement_binds_nothing(self):
        poll = self.rig.create()
        # the marker exists upstream but this member cannot see that announcement
        self.rig.publish(poll, uid=8)
        self.assertEqual(self.rig.native_get(poll["id"], uid=7).status_code, 404)
        self.assertIsNone(self.rig.polls.get(SITE, poll["id"])["announcement_id"])
        # the member it targets can use it; eligibility comes from visibility alone
        self.assertEqual(self.rig.native_get(poll["id"], uid=8).status_code, 200)

    def test_copying_the_link_neither_widens_nor_revokes_a_bound_poll(self):
        poll = self.rig.create()
        self.rig.publish(poll)
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 200)  # bound to announcement 1
        # someone copies the marker into a second announcement another member can see
        self.rig.upstream.save({"id": 2, "title": "t", "content": marker_line(poll["id"]), "status": "active"})
        self.rig.upstream.visible[8] = {2}
        self.assertEqual(self.rig.native_get(poll["id"], uid=8).status_code, 404)  # no widening
        self.assertEqual(self.rig.native_get(poll["id"], uid=7).status_code, 200)  # no revocation either

    def test_archiving_editing_or_retargeting_ends_access(self):
        poll = self.rig.create()
        self.rig.publish(poll)
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 200)
        # archived
        self.rig.upstream.announcements[1]["status"] = "archived"
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 404)
        self.rig.upstream.announcements[1]["status"] = "active"
        # marker edited away
        self.rig.upstream.announcements[1]["content"] = "链接已经移除"
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 404)
        self.rig.upstream.announcements[1]["content"] = marker_line(poll["id"])
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 200)
        # audience change: the member no longer sees the announcement at all
        self.rig.upstream.visible[7] = set()
        self.assertEqual(self.rig.native_get(poll["id"]).status_code, 404)
        self.assertEqual(self.rig.portal_list().json(), {"items": []})

    def test_malformed_ids_are_not_found_and_never_scan_upstream(self):
        for bad in ("xyz", "ab", "A" * 32, "ab" * 16 + "0", "g" + "a" * 31):
            self.assertEqual(self.rig.native_get(bad).status_code, 404, bad)
        self.assertEqual((self.rig.upstream.user_reads, self.rig.upstream.search_reads), (0, 0))


class VotingTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(self)
        self.poll = self.rig.create(multiple=True, options=["甲", "乙", "丙"])
        self.rig.publish(self.poll)

    def vote(self, choices, revision=1, uid=7):
        return self.rig.native_vote(self.poll["id"], choices, revision, uid=uid)

    def test_vote_flow_counts_once_and_locks_the_ballot(self):
        response = self.vote([0, 2])
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["choices"], [0, 2])
        self.assertEqual(body["results"], {"voters": 1, "counts": [1, 0, 1]})
        # a retry of the identical ballot is the same vote, not a second count
        again = self.vote([2, 0])
        self.assertEqual((again.status_code, again.json()["results"]["voters"]), (200, 1))
        # changing a cast vote is never allowed
        change = self.vote([1])
        self.assertEqual(change.status_code, 409)
        self.assertIn("不能更改", change.text)
        # another member adds one more ballot
        other = self.vote([1], uid=8)
        self.assertEqual(other.status_code, 404)  # not in the audience
        self.rig.upstream.visible[8] = {1}
        other = self.vote([1], uid=8)
        self.assertEqual(other.json()["results"], {"voters": 2, "counts": [1, 1, 1]})

    def test_results_need_a_ballot(self):
        reader = self.rig.native_get(self.poll["id"])
        self.assertIsNone(reader.json()["results"])
        self.vote([0], uid=7)
        # a second member who can see the announcement but has not voted sees no tally either
        self.rig.upstream.visible[8] = {1}
        self.assertIsNone(self.rig.native_get(self.poll["id"], uid=8).json()["results"])
        self.assertEqual(self.rig.native_get(self.poll["id"], uid=7).json()["results"]["voters"], 1)

    def test_administration_never_learns_who_voted(self):
        self.vote([0, 1])
        listing = self.rig.console("GET", "/polls").json()["items"][0]
        self.assertEqual(listing["results"], {"voters": 1, "counts": [1, 1, 0]})
        raw = json.dumps(listing, ensure_ascii=False)
        self.assertNotIn("user", raw)
        self.assertNotIn('"7"', raw)
        audits = self.rig.store.audits()
        self.assertFalse(any("user_id" in row["detail"] or "choices" in row["detail"] for row in audits))
        self.assertFalse(any(row["action"].startswith("polls.vote") for row in audits))

    def test_stale_revision_is_refused(self):
        self.assertEqual(self.vote([0], revision=7).status_code, 409)
        # editing bumps the revision; an answer to the old wording fails closed
        updated = self.rig.update(self.poll, question="改过的题目？")
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["revision"], 2)
        self.assertEqual(self.vote([0], revision=1).status_code, 409)
        reread = self.rig.native_get(self.poll["id"]).json()
        self.assertEqual(self.vote([0], revision=reread["revision"]).status_code, 200)

    def test_choice_shape_rules(self):
        single = self.rig.create(multiple=False)
        self.rig.upstream.publish(2, single["id"], uid=7)
        self.assertEqual(self.rig.native_vote(single["id"], [0, 1], 1).status_code, 422)
        self.assertEqual(self.rig.native_vote(single["id"], [1], 1).status_code, 200)
        for choices in ([9], [2, 9]):
            self.assertEqual(self.vote(choices).status_code, 422, choices)
        # empty or duplicated ballots are rejected by input validation before any counting
        self.assertEqual(self.rig.native_vote(self.poll["id"], [], 1).status_code, 422)
        self.assertEqual(self.rig.native_vote(self.poll["id"], [1, 1], 1).status_code, 422)
        # nothing was counted
        self.assertIsNone(self.rig.native_get(self.poll["id"]).json()["results"])

    def test_portal_vote_counts_in_the_same_box(self):
        response = self.rig.portal_vote(self.poll["id"], [1], 1)
        self.assertEqual(response.status_code, 200, response.text)
        listed = self.rig.portal_list().json()["items"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["results"], {"voters": 1, "counts": [0, 1, 0]})
        self.assertEqual(listed[0]["choices"], [1])
        # the native view agrees: one ballot box, one member, one vote
        self.assertEqual(self.rig.native_get(self.poll["id"]).json()["results"]["voters"], 1)

    def test_concurrent_duplicate_ballots_count_once(self):
        # The unique ballot key is a database guarantee: hammer the transactional layer from
        # threads and the same member still counts exactly one vote, however often retried.
        poll_id = self.poll["id"]
        failures = []

        def cast():
            try:
                for _ in range(5):
                    self.rig.polls.vote(SITE, poll_id, 7, [0, 2], 1)
            except Exception as exc:
                failures.append(exc)

        threads = [threading.Thread(target=cast) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(failures, [])
        self.assertEqual(self.rig.polls.results(SITE, poll_id, 3), {"voters": 1, "counts": [1, 0, 1]})
        self.assertEqual(self.rig.polls.vote_of(SITE, poll_id, 7), [0, 2])
        # diverging ballots racing the same key never win either
        with self.assertRaisesRegex(Exception, "不能更改"):
            self.rig.polls.vote(SITE, poll_id, 7, [1], 1)
        self.assertEqual(self.rig.polls.results(SITE, poll_id, 3)["voters"], 1)


class ClosingTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(self)
        self.poll = self.rig.create()
        self.rig.publish(self.poll)

    def vote(self, choices=(0,), revision=1, uid=7):
        return self.rig.native_vote(self.poll["id"], list(choices), revision, uid=uid)

    def test_close_stops_new_votes_but_voters_keep_their_summary(self):
        self.vote()
        closed = self.rig.close_poll(self.poll)
        self.assertEqual((closed.status_code, closed.json()["closed"]), (200, True))
        # a change of a cast vote stays refused — and after closing even an identical retry
        # of the ballot already in the box answers as closed, never as a success
        changed = self.vote((1,))
        self.assertEqual((changed.status_code, "已结束" in changed.text), (409, True))
        retry = self.vote()
        self.assertEqual((retry.status_code, "已结束" in retry.text), (409, True))
        # a fresh member in the audience cannot start voting anymore
        self.rig.upstream.visible[8] = {1}
        fresh = self.vote(uid=8)
        self.assertEqual((fresh.status_code, "已结束" in fresh.text), (409, True))
        # the voter keeps their own tally while the announcement stays visible
        voter = self.rig.native_get(self.poll["id"]).json()
        self.assertEqual((voter["closed"], voter["results"]["voters"]), (True, 1))
        # the fresh non-voter sees the question but never any tally
        bystander = self.rig.native_get(self.poll["id"], uid=8).json()
        self.assertEqual((bystander["closed"], bystander["results"]), (True, None))
        # a closing replay with the same revision answers the same closed poll
        replay = self.rig.close_poll(self.poll)
        self.assertEqual((replay.status_code, replay.json()["closed"]), (200, True))

    def test_close_revision_is_checked(self):
        self.assertEqual(self.rig.close_poll(self.poll, revision=9).status_code, 409)
        self.assertFalse(self.rig.console("GET", "/polls").json()["items"][0]["closed"])

    def test_deadline_passes_on_its_own(self):
        self.vote()
        with self.rig.store._lock, self.rig.store._db:
            self.rig.store._db.execute("UPDATE polls_questions SET closes_at=? WHERE poll_id=?",
                                       ("2020-01-01T00:00:00+00:00", self.poll["id"]))
        self.rig.upstream.visible[8] = {1}
        fresh = self.vote(uid=8)
        self.assertEqual((fresh.status_code, "已结束" in fresh.text), (409, True))
        body = self.rig.native_get(self.poll["id"]).json()
        self.assertEqual((body["closed"], body["results"]["voters"]), (True, 1))

    def test_more_than_five_first_views_have_a_cursor_and_deep_link_priority(self):
        ids = [self.poll['id']]
        for announcement_id in range(2, 9):
            item = self.rig.create()
            self.rig.upstream.publish(announcement_id, item['id'])
            ids.append(item['id'])
        focus = max(ids)
        path = '/_helper/api/portal/polls?focus=' + focus
        headers = {'X-Portal-Session': 'session-7'}
        first = self.rig.client.get(path, headers=headers).json()
        self.assertEqual(first['items'][0]['id'], focus)
        self.assertEqual(len(first['items']), 5)
        second = self.rig.client.get(path + '&after=' + first['after'], headers=headers).json()
        self.assertEqual(sorted(row['id'] for row in first['items'] + second['items']), sorted(ids))
        self.assertNotIn('after', second)
        self.assertEqual(self.rig.upstream.user_reads, 2)
        self.assertEqual(self.rig.upstream.search_reads, len(ids))
        # The cursor is never an authorization grant: removing the original notice takes effect now.
        self.rig.upstream.visible[7].clear()
        self.assertEqual(self.rig.client.get(path, headers=headers).json(), {'items': []})

    def test_portal_listing_shows_only_visible_polls(self):
        second = self.rig.create()
        self.rig.upstream.publish(2, second["id"], uid=8)  # targets only member 8
        draft = self.rig.create()  # never published at all
        mine = self.rig.portal_list().json()["items"]
        self.assertEqual([item["id"] for item in mine], [self.poll["id"]])
        theirs = self.rig.portal_list(uid=8).json()["items"]
        self.assertEqual([item["id"] for item in theirs], [second["id"]])


class EditingTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(self)
        self.poll = self.rig.create()

    def test_draft_editing_bumps_the_revision_and_is_audited(self):
        updated = self.rig.update(self.poll, question="新的问题？", options=["一", "二", "三"], multiple=True)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual((updated.json()["revision"], updated.json()["multiple"]), (2, True))
        audits = [row for row in self.rig.store.audits() if row["action"] == "polls.update"]
        self.assertEqual(len(audits), 1)
        self.assertNotIn("新的问题", audits[0]["detail"])  # content never enters the audit log
        self.assertIn("revision=2", audits[0]["detail"])
        self.assertIn("actor=98", audits[0]["detail"])

    def test_first_vote_freezes_the_question(self):
        self.rig.publish(self.poll)
        self.rig.native_vote(self.poll["id"], [0], 1)
        response = self.rig.update(self.poll, question="太迟了")
        self.assertEqual(response.status_code, 409)
        self.assertIn("冻结", response.text)
        self.assertEqual(self.rig.native_get(self.poll["id"]).json()["question"], self.poll["question"])

    def test_update_revision_conflict(self):
        self.assertEqual(self.rig.update(self.poll, revision=7).status_code, 409)
        self.assertEqual(self.rig.update({**self.poll, "id": "00" * 16}, revision=1).status_code, 404)

    def test_console_and_native_share_one_box(self):
        updated = self.rig.update(self.poll, use_console=True, question="控制台改的？")
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(self.rig.native_admin("GET", "/polls").json()["items"][0]["question"], "控制台改的？")


class DeletionTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(self)
        self.poll = self.rig.create()

    def test_clean_draft_deletion_requires_a_reference_scan(self):
        response = self.rig.delete_poll(self.poll)
        self.assertEqual((response.status_code, response.json()), (200, {"ok": True}))
        self.assertEqual(self.rig.console("GET", "/polls").json()["items"], [])
        self.assertEqual(self.rig.upstream.search_reads, 1)

    def test_marker_reference_anywhere_blocks_deletion(self):
        # even pasted into a mere draft upstream, the marker means the poll is not orphan garbage
        self.rig.upstream.save({"id": 5, "title": "t", "content": marker_line(self.poll["id"]), "status": "draft"})
        response = self.rig.delete_poll(self.poll)
        self.assertEqual(response.status_code, 409)
        self.assertIn("移除", response.text)
        self.assertEqual(len(self.rig.console("GET", "/polls").json()["items"]), 1)

    def test_mangled_non_standalone_reference_still_blocks_deletion(self):
        # not the exact marker line at all — but the body names the ID, so it is no orphan
        self.rig.upstream.save({"id": 5, "title": "t", "content": "见 poll=" + self.poll["id"] + " 后缀", "status": "archived"})
        self.assertEqual(self.rig.delete_poll(self.poll).status_code, 409)
        self.assertEqual(len(self.rig.console("GET", "/polls").json()["items"]), 1)
        # a hit that mentions the ID only in the title is not a body reference: cleanup proceeds
        self.rig.upstream.announcements[5] = {"id": 5, "title": "公告 " + self.poll["id"], "content": "正文干净", "status": "draft"}
        self.assertEqual(self.rig.delete_poll(self.poll).status_code, 200)

    def test_unverifiable_upstream_refuses_deletion(self):
        self.rig.upstream.fail_search = UpstreamError("sub2api 公告搜索结果过多，无法确认唯一性", 409)
        self.assertEqual(self.rig.delete_poll(self.poll).status_code, 409)
        self.rig.upstream.fail_search = UpstreamError("无法连接 sub2api，请检查服务地址、网络及证书")
        self.assertEqual(self.rig.delete_poll(self.poll).status_code, 502)
        self.assertEqual(len(self.rig.console("GET", "/polls").json()["items"]), 1)

    def test_bound_or_voted_polls_are_kept(self):
        self.rig.publish(self.poll)
        self.assertEqual(self.rig.delete_poll(self.poll).status_code, 409)
        # unbound again is impossible; a ballot also keeps the record forever
        self.rig.native_vote(self.poll["id"], [0], 1)
        self.assertEqual(self.rig.delete_poll(self.poll).status_code, 409)
        self.assertEqual(self.rig.delete_poll(self.poll, revision=99).status_code, 409)


class IsolationTests(unittest.TestCase):
    def test_module_and_visibility_gates_apply_to_both_user_paths(self):
        rig = Rig(self)
        poll = rig.create()
        rig.publish(poll)
        rig.modules["polls"] = False
        for response in (rig.native_get(poll["id"]), rig.portal_list()):
            self.assertEqual(response.status_code, 404)
        self.assertEqual(rig.native_vote(poll["id"], [0], 1).status_code, 404)
        rig.modules["polls"] = True
        rig.visibility["polls"] = "admin"
        self.assertEqual(rig.native_get(poll["id"]).status_code, 403)  # ordinary member
        self.assertEqual(rig.portal_list().status_code, 403)
        # an administrator using the member endpoints passes the admin-only visibility gate
        self.assertEqual(rig.native_get(poll["id"], uid=98).status_code, 404)  # …but sees no announcement
        rig.upstream.visible[98] = {1}
        self.assertEqual(rig.native_get(poll["id"], uid=98).status_code, 200)

    def test_rebind_generation_kills_in_flight_reads(self):
        rig = Rig(self)
        poll = rig.create()
        rig.publish(poll)
        original = rig.upstream.user_announcements

        async def rebinded(token):
            rows = await original(token)
            rig.generation[0] += 1  # a rebind lands between the read and the verification
            return rows

        rig.upstream.user_announcements = rebinded
        self.assertEqual(rig.native_get(poll["id"]).status_code, 409)
        self.assertEqual(rig.portal_list().status_code, 409)
        self.assertEqual(rig.native_vote(poll["id"], [0], 1).status_code, 409)
        self.assertIsNone(rig.polls.get(SITE, poll["id"])["announcement_id"])  # nothing was bound or counted

    def test_identity_from_a_replaced_binding_never_sends_its_token(self):
        rig = Rig(self)
        poll = rig.create()
        rig.publish(poll)
        # The rebind completed between session verification and this very request: the
        # identity's captured generation is stale before anything is sent upstream.
        rig.bump_after_capture[0] = True
        self.assertEqual(rig.native_get(poll["id"]).status_code, 409)
        self.assertEqual(rig.portal_list().status_code, 409)
        self.assertEqual(rig.native_vote(poll["id"], [0], 1).status_code, 409)
        self.assertEqual(rig.upstream.user_reads, 0)  # the stale JWT never left the process

    def test_module_revoked_during_the_binding_search_writes_nothing(self):
        rig = Rig(self)
        poll = rig.create()
        rig.publish(poll)
        original = rig.upstream.search_announcements

        async def revoked(search, max_pages=5):
            rows = await original(search, max_pages)
            rig.modules["polls"] = False  # switched off while the management read was in flight
            return rows

        rig.upstream.search_announcements = revoked
        self.assertEqual(rig.native_get(poll["id"]).status_code, 404)
        self.assertIsNone(rig.polls.get(SITE, poll["id"])["announcement_id"])
        rig.upstream.search_announcements = original
        rig.modules["polls"] = True
        self.assertEqual(rig.native_get(poll["id"]).status_code, 200)  # retry binds normally

    def test_site_scope_separates_instances(self):
        rig = Rig(self)
        poll = rig.create()
        rig.publish(poll)
        rig.native_vote(poll["id"], [0], 1)
        rig.site[0] = "https://other-site.test"
        self.assertEqual(rig.console("GET", "/polls").json()["items"], [])
        self.assertEqual(rig.native_get(poll["id"]).status_code, 404)
        self.assertEqual(rig.portal_list().json()["items"], [])
        # the original site's data is untouched underneath
        stored = rig.polls.get(SITE, poll["id"])
        self.assertEqual((stored["announcement_id"], rig.polls.results(SITE, poll["id"], 2)["voters"]), (1, 1))

    def test_every_member_read_fetches_announcements_fresh(self):
        rig = Rig(self)
        poll = rig.create()
        rig.publish(poll)
        rig.native_get(poll["id"])
        rig.native_get(poll["id"])
        rig.native_vote(poll["id"], [0], 1)
        # each user-facing call re-read the visible list with the member JWT: nothing is cached
        self.assertEqual(rig.upstream.user_reads, 3)


class DurabilityTests(unittest.TestCase):
    def test_votes_and_bindings_survive_a_restart(self):
        import tempfile
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = directory.name + "/helper.db"
        store = Store(path)
        upstream = FakeUpstream()
        try:
            from helper.polls import Polls
            polls = Polls(store)
            row = polls.create(SITE, "重启前的题目", ["好", "坏"], False, None)
            polls.bind(SITE, row["poll_id"], 42)
            polls.vote(SITE, row["poll_id"], 7, [1], 1)
        finally:
            store.close()
        reopened = Store(path)
        try:
            from helper.polls import Polls
            polls = Polls(reopened)
            row = polls.get(SITE, row["poll_id"])
            self.assertEqual((row["announcement_id"], row["revision"]), (42, 1))
            self.assertEqual(polls.results(SITE, row["poll_id"], 2), {"voters": 1, "counts": [0, 1]})
            self.assertEqual(polls.vote_of(SITE, row["poll_id"], 7), [1])
            # the constraint still holds after reopening: a different ballot is refused,
            # an identical replay counts nothing twice
            with self.assertRaisesRegex(Exception, "不能更改"):
                polls.vote(SITE, row["poll_id"], 7, [0], 1)
            polls.vote(SITE, row["poll_id"], 7, [1], 1)
            self.assertEqual(polls.results(SITE, row["poll_id"], 2)["voters"], 1)
        finally:
            reopened.close()


def success(data):
    return httpx.Response(200, json={"code": 0, "message": "success", "data": data})


class ConcurrentFirstReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_share_only_the_binding_search_not_eligibility(self):
        import asyncio
        rig = Rig(self)
        poll = rig.create()
        rig.publish(poll)
        rig.upstream.visible[8] = {1}
        original = rig.upstream.search_announcements
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow_search(search):
            entered.set()
            await release.wait()
            return await original(search)

        rig.upstream.search_announcements = slow_search
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rig.app), base_url='http://test') as client:
            async def read(uid):
                return await client.get('/_helper/api/portal/polls', headers={'X-Portal-Session': f'session-{uid}'})
            first = asyncio.create_task(read(7))
            await asyncio.wait_for(entered.wait(), 2)
            second = asyncio.create_task(read(8))
            outsider = await read(9)
            await asyncio.sleep(0)
            release.set()
            readers = await asyncio.gather(first, second)
            self.assertEqual(outsider.json(), {'items': []})
            self.assertEqual([r.json()['items'][0]['id'] for r in readers], [poll['id']] * 2)
            self.assertEqual(rig.upstream.user_reads, 3)
            self.assertEqual(rig.upstream.search_reads, 1)


class UpstreamAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def use_adapter(self, handler, **client_options):
        from types import SimpleNamespace
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), **client_options)
        self.addAsyncCleanup(client.aclose)
        return Upstream(SimpleNamespace(upstream_url="https://upstream.test", admin_key="admin-secret", timezone="Asia/Shanghai"), client)

    async def test_user_announcements_use_only_the_member_token(self):
        def handler(request):
            self.assertEqual(request.url.path, "/api/v1/announcements")
            self.assertEqual(request.headers["authorization"], "Bearer member-jwt")
            self.assertNotIn("x-api-key", request.headers)
            self.assertNotIn("cookie", request.headers)
            return success([{"id": 3, "title": "t", "content": "正文", "notify_mode": "silent"}])

        adapter = await self.use_adapter(handler, headers={"x-api-key": "default-key", "cookie": "session=abc"})
        self.assertEqual(await adapter.user_announcements("member-jwt"), [{"id": 3, "content": "正文"}])

    async def test_user_announcements_reject_incompatible_rows(self):
        for data in ({"items": []}, [{"id": "3", "content": "x"}], [{"id": 3}], [{"id": 3, "content": None}],
                     [{"id": 3, "content": "a"}, {"id": 3, "content": "b"}]):
            adapter = await self.use_adapter(lambda request: success(data))
            with self.assertRaises(UpstreamError):
                await adapter.user_announcements("member-jwt")

    async def test_search_uses_the_management_key_and_walks_pages(self):
        pages = []

        def handler(request):
            self.assertEqual(request.url.path, "/api/v1/admin/announcements")
            self.assertEqual(request.headers["x-api-key"], "admin-secret")
            self.assertNotIn("authorization", request.headers)
            self.assertEqual(request.url.params["search"], "ab" * 16)
            page = int(request.url.params["page"])
            pages.append(page)
            items = [{"id": 1, "status": "active", "content": "x"}] if page == 1 else [{"id": 2, "status": "draft", "content": "y"}]
            return success({"items": items, "total": 2, "page": page, "page_size": 100, "pages": 2})

        adapter = await self.use_adapter(handler)
        rows = await adapter.search_announcements("ab" * 16)
        self.assertEqual([row["id"] for row in rows], [1, 2])
        self.assertEqual(set(rows[0]), {"id", "status", "content"})
        self.assertEqual(pages, [1, 2])

    async def test_search_fails_closed_when_hits_overflow_the_cap(self):
        def handler(request):
            return success({"items": [{"id": 1, "status": "active", "content": "x"}], "total": 9000,
                            "page": 1, "page_size": 100, "pages": 90})

        adapter = await self.use_adapter(handler)
        with self.assertRaises(UpstreamError) as caught:
            await adapter.search_announcements("marker")
        self.assertEqual(caught.exception.status, 409)

    async def test_search_rejects_a_total_that_moves_between_pages(self):
        def handler(request):
            page = int(request.url.params["page"])
            item = {"id": page, "status": "active", "content": "x"}
            return success({"items": [item], "total": 10 + page, "page": page, "page_size": 1, "pages": 11})

        adapter = await self.use_adapter(handler)
        with self.assertRaisesRegex(UpstreamError, "变化"):
            await adapter.search_announcements("marker")

    async def test_search_rejects_a_wrong_page_number(self):
        def handler(request):
            return success({"items": [{"id": 1, "status": "active", "content": "x"}], "total": 200,
                            "page": 99, "page_size": 100, "pages": 2})

        adapter = await self.use_adapter(handler)
        with self.assertRaisesRegex(UpstreamError, "页码"):
            await adapter.search_announcements("marker")

    async def test_search_rejects_inconsistent_pages(self):
        adapter = await self.use_adapter(lambda request: success({"items": [], "total": 3, "page": 1, "page_size": 100, "pages": 1}))
        with self.assertRaises(UpstreamError):
            await adapter.search_announcements("marker")
        adapter = await self.use_adapter(lambda request: success({"items": [{"id": 1, "status": "active"}], "total": 1}))
        with self.assertRaises(UpstreamError):
            await adapter.search_announcements("marker")


if __name__ == "__main__":
    unittest.main()

"""Soft archiving of the execution log: exact counts, snapshot validation and the legacy contract.

The HTTP half installs the audit API on a bare router the way app.py does; the store half
exercises the transaction semantics directly. Everything is local SQLite, nothing touches a
network or an upstream.
"""

import tempfile
import unittest

from fastapi import APIRouter, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from helper.audit_api import install_audit_api
from helper.store import AUDIT_RETENTION, AuditArchiveConflict, Store


def make_store():
    temp = tempfile.TemporaryDirectory()
    return temp, Store(temp.name + "/state.db")


def seed(store, count, *, start_error_every=0):
    """Write ``count`` rows; every ``start_error_every``-th is an error and one in the middle a warning."""
    for index in range(1, count + 1):
        status = "ok"
        if start_error_every and index % start_error_every == 0:
            status = "error"
        if index == count // 2:
            status = "warning"
        store.audit("fixture.action", f"target-{index}", status=status)


class StoreArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.store = make_store()

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def boundary(self):
        return self.store._audit_boundary()

    def test_unarchived_views_are_unchanged(self):
        seed(self.store, 5)
        flat = self.store.audits(200)
        self.assertEqual(len(flat), 5)
        self.assertEqual([row["id"] for row in flat], sorted((row["id"] for row in flat), reverse=True))
        page = self.store.audits_page(page=1, page_size=2)
        self.assertEqual((page["total"], len(page["items"]), page["max_id"]), (5, 2, flat[0]["id"]))
        self.assertEqual(self.store.audits(archived=True), [])
        self.assertEqual(self.store.audits_page(archived=True)["total"], 0)

    def test_archive_splits_the_views_without_losing_rows(self):
        seed(self.store, 10)
        head = self.store.audits(1)[0]["id"]
        result = self.store.archive_audits(head - 4, pending=6, failed=0, warning=1)
        self.assertEqual((result["archived_through"], result["newly_archived"]), (head - 4, 6))
        self.assertEqual((result["archived_total"], result["current_total"]), (6, 4))
        current = self.store.audits(200)
        archived = self.store.audits(200, archived=True)
        self.assertEqual((len(current), len(archived)), (4, 6))
        self.assertTrue(all(row["id"] > head - 4 for row in current))
        self.assertTrue(all(row["id"] <= head - 4 for row in archived))
        # archiving never deletes: every row still answers from exactly one view
        self.assertFalse({row["id"] for row in current} & {row["id"] for row in archived})
        self.assertEqual(len(current) + len(archived), 10)

    def test_counts_are_exact_and_statuses_split(self):
        seed(self.store, 20, start_error_every=4)  # errors at 4,8,12,16,20; warning at 10
        boundary_at = 10
        preview = self.store.audit_archive_preview(boundary_at)
        self.assertEqual((preview["pending"], preview["failed"], preview["warning"]), (10, 2, 1))
        self.assertEqual(preview["stale"], False)
        self.assertEqual(preview["archived_total"], 0)
        self.assertEqual(preview["retention"], AUDIT_RETENTION)
        self.store.archive_audits(boundary_at, pending=10, failed=2, warning=1)
        # a second range counts only what is still above the boundary
        head = self.store.audits(1)[0]["id"]
        followup = self.store.audit_archive_preview(head)
        self.assertEqual((followup["pending"], followup["failed"], followup["warning"]), (10, 3, 0))
        self.assertEqual(followup["archived_total"], 10)

    def test_future_snapshot_is_rejected_and_nothing_moves(self):
        seed(self.store, 5)
        head = self.store.audits(1)[0]["id"]
        with self.assertRaises(AuditArchiveConflict):
            self.store.archive_audits(head + 1, pending=6, failed=0, warning=0)
        self.assertEqual(self.boundary(), 0)
        self.assertEqual(len(self.store.audits(200)), 5)

    def test_trimmed_snapshot_is_rejected(self):
        seed(self.store, 5)
        ids = [row["id"] for row in self.store.audits_page(page=1, page_size=100)["items"]]
        victim = ids[2]
        with self.store._lock, self.store._db:
            self.store._db.execute("DELETE FROM audit WHERE id = ?", (victim,))
        with self.assertRaises(AuditArchiveConflict):
            self.store.archive_audits(victim, pending=3, failed=0, warning=0)
        self.assertEqual(self.boundary(), 0)

    def test_count_mismatch_is_rejected_atomically(self):
        seed(self.store, 10)
        head = self.store.audits(1)[0]["id"]
        for pending, failed, warning in ((9, 0, 1), (10, 1, 1), (10, 0, 0), (11, 0, 1)):
            with self.subTest(counts=(pending, failed, warning)):
                with self.assertRaises(AuditArchiveConflict):
                    self.store.archive_audits(head, pending=pending, failed=failed, warning=warning)
        self.assertEqual(self.boundary(), 0)
        self.assertEqual(len(self.store.audits(200)), 10)
        self.assertEqual(len(self.store.audits(200, archived=True)), 0)

    def test_repeat_of_archived_snapshot_is_idempotent(self):
        seed(self.store, 10)
        first = self.store.archive_audits(6, pending=6, failed=0, warning=1)
        self.assertEqual(first["newly_archived"], 6)
        again = self.store.archive_audits(6, pending=6, failed=0, warning=0)
        self.assertEqual((again["archived_through"], again["newly_archived"]), (6, 0))
        self.assertEqual(again["archived_total"], first["archived_total"])
        # the boundary never moves backwards, even for an older snapshot
        older = self.store.archive_audits(3, pending=3, failed=0, warning=0)
        self.assertEqual((older["archived_through"], older["newly_archived"]), (6, 0))

    def test_rows_written_during_confirmation_stay_current(self):
        seed(self.store, 10)
        head = self.store.audits(1)[0]["id"]
        self.store.audit("fixture.concurrent", "during-confirmation")
        result = self.store.archive_audits(head, pending=10, failed=0, warning=1)
        self.assertEqual(result["newly_archived"], 10)
        current = self.store.audits(200)
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0]["target"], "during-confirmation")
        self.assertEqual(len(self.store.audits(200, archived=True)), 10)

    def test_no_audit_row_is_written_for_the_archive_itself(self):
        seed(self.store, 5)
        head = self.store.audits(1)[0]["id"]
        self.store.archive_audits(head, pending=5, failed=0, warning=1)
        # otherwise the current view could never empty: archiving everything would always leave one row
        self.assertEqual(self.store.audits(200), [])
        self.assertEqual(len(self.store.audits(200, archived=True)), 5)

    def test_archived_pages_are_independent_and_snapshot_anchored(self):
        seed(self.store, 30)
        self.store.archive_audits(20, pending=20, failed=0, warning=1)
        archived_first = self.store.audits_page(page=1, page_size=10, archived=True)
        self.assertEqual((archived_first["total"], archived_first["max_id"]), (20, 20))
        self.assertEqual(len(archived_first["items"]), 10)
        # a stale snapshot below the boundary degrades to fewer rows, never to wrong-side rows
        anchored = self.store.audits_page(page=1, page_size=10, max_id=15, archived=True)
        self.assertEqual(anchored["total"], 15)
        self.assertTrue(all(row["id"] <= 15 for row in anchored["items"]))
        # advancing the boundary mid-browsing only narrows what a stale client can still see
        self.store.archive_audits(25, pending=5, failed=0, warning=0)
        expired = self.store.audits_page(page=1, page_size=10, max_id=20, archived=True)
        self.assertEqual(expired["total"], 20)
        current = self.store.audits_page(page=1, page_size=10)
        self.assertEqual(current["total"], 5)
        self.assertTrue(all(row["id"] > 25 for row in current["items"]))

    def test_boundary_survives_reopen(self):
        seed(self.store, 5)
        self.store.archive_audits(3, pending=3, failed=0, warning=1)
        path = self.temp.name + "/state.db"
        self.store.close()
        reopened = Store(path)
        try:
            self.assertEqual(len(reopened.audits(200)), 2)
            self.assertEqual(len(reopened.audits(200, archived=True)), 3)
        finally:
            reopened.close()
        self.store = Store(path)  # keep tearDown symmetric

    def test_retention_trimming_inside_the_range_turns_confirm_into_conflict(self):
        seed(self.store, 10)
        head = self.store.audits(1)[0]["id"]
        preview = self.store.audit_archive_preview(head)
        self.assertEqual((preview["pending"], preview["failed"], preview["warning"]), (10, 0, 1))
        # rolling retention trims the oldest rows while the confirmation dialog is open
        with self.store._lock, self.store._db:
            self.store._db.execute("DELETE FROM audit WHERE id IN (1, 2)")
        with self.assertRaises(AuditArchiveConflict):
            self.store.archive_audits(head, pending=preview["pending"], failed=preview["failed"], warning=preview["warning"])
        self.assertEqual(self.boundary(), 0)
        # re-reading gives the operator exact fresh counts, and archiving those succeeds
        refreshed = self.store.audit_archive_preview(head)
        self.assertEqual((refreshed["pending"], refreshed["failed"], refreshed["warning"]), (8, 0, 1))
        result = self.store.archive_audits(head, pending=refreshed["pending"], failed=refreshed["failed"], warning=refreshed["warning"])
        self.assertEqual(result["newly_archived"], 8)

    def test_archiving_leaves_ledger_mail_and_rows_untouched(self):
        seed(self.store, 5)
        self.store.ledger_set("rule:1:user:7:usage:x", {"email_sent": True})
        self.store.record_mail(scope="https://site.example.test", kind="reminder_test", user_id=7)
        before_ledger = self.store.ledger_list("")
        before_mail = self.store.mail_history_page(scope="https://site.example.test")["total"]
        ids_before = sorted(row["id"] for row in self.store.audits_page(page=1, page_size=100)["items"])
        self.store.archive_audits(5, pending=5, failed=0, warning=1)
        self.assertEqual(self.store.ledger_list(""), before_ledger)
        self.assertEqual(self.store.mail_history_page(scope="https://site.example.test")["total"], before_mail)
        ids_after = sorted(
            row["id"] for row in self.store.audits_page(page=1, page_size=100)["items"]
        ) + sorted(row["id"] for row in self.store.audits_page(page=1, page_size=100, archived=True)["items"])
        self.assertEqual(ids_after, ids_before)


class AuditApiTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.store = make_store()
        router = APIRouter()
        seen = {"calls": 0}

        async def admin(authorization: str = Header(default="")):
            seen["calls"] += 1
            if authorization != "Bearer fixture-token":
                raise HTTPException(401, "未授权")

        def limit(request, category, count=30, seconds=60):
            return None

        install_audit_api(router, self.store, admin, limit)
        self.app = FastAPI()
        self.app.include_router(router, prefix="/_helper/api/admin")
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.admin = admin
        self.auth = {"Authorization": "Bearer fixture-token"}

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def get(self, query="", auth=True):
        return self.client.get(f"/_helper/api/admin/audit{query}", headers=self.auth if auth else {})

    def post(self, payload, auth=True):
        return self.client.post("/_helper/api/admin/audit/archive", json=payload, headers=self.auth if auth else {})

    def test_every_endpoint_rejects_missing_and_wrong_credentials(self):
        seed(self.store, 3)
        payload = {"max_id": 3, "pending": 3, "failed": 0, "warning": 1}
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.get("/_helper/api/admin/audit", headers=headers).status_code, 401)
                self.assertEqual(self.client.get("/_helper/api/admin/audit?page=1&page_size=20&archived=true", headers=headers).status_code, 401)
                self.assertEqual(self.client.get("/_helper/api/admin/audit/archive/preview?max_id=3", headers=headers).status_code, 401)
                self.assertEqual(self.client.post("/_helper/api/admin/audit/archive", json=payload, headers=headers).status_code, 401)
        # the store is untouched: nothing was archived by the rejected calls
        self.assertEqual(self.store._audit_boundary(), 0)
        self.assertEqual(self.get("?page=1&page_size=20").status_code, 200)
        self.assertEqual(self.client.get("/_helper/api/admin/audit/archive/preview?max_id=3", headers=self.auth).status_code, 200)
        self.assertEqual(self.post(payload).status_code, 200)

    def archive_payload(self, max_id, store=None):
        preview = (store or self.store).audit_archive_preview(max_id)
        return {"max_id": max_id, "pending": preview["pending"], "failed": preview["failed"], "warning": preview["warning"]}

    def test_legacy_bare_list_contract_survives(self):
        seed(self.store, 5)
        response = self.get()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsInstance(response.json(), list)
        self.assertEqual(len(response.json()), 5)
        # an archived row is not part of the legacy current-view list either
        self.store.archive_audits(3, pending=3, failed=0, warning=1)
        flat = self.get().json()
        self.assertIsInstance(flat, list)
        self.assertEqual(len(flat), 2)
        self.assertTrue(all(row["id"] > 3 for row in flat))

    def test_archived_view_is_opt_in_and_paginated(self):
        seed(self.store, 10)
        self.store.archive_audits(6, pending=6, failed=0, warning=1)
        current = self.get("?page=1&page_size=20").json()
        self.assertEqual((current["total"], len(current["items"])), (4, 4))
        archived = self.get("?page=1&page_size=20&archived=true").json()
        self.assertEqual((archived["total"], len(archived["items"])), (6, 6))
        self.assertTrue(all(row["id"] <= 6 for row in archived["items"]))
        explicit_current = self.get("?archived=false").json()
        self.assertEqual(explicit_current["total"], 4)

    def test_empty_table_keeps_the_exact_legacy_empty_shape(self):
        # archive never ran here; the legacy empty contract object must not grow keys either way
        body = self.get("?page=1&page_size=10").json()
        self.assertEqual(body, {"items": [], "page": 1, "page_size": 10, "total": 0, "max_id": None})
        empty_archived = self.get("?archived=true&page=1&page_size=10").json()
        self.assertEqual(empty_archived, {"items": [], "page": 1, "page_size": 10, "total": 0, "max_id": None})

    def test_invalid_view_values_are_rejected(self):
        seed(self.store, 1)
        for query in ("archived=banana", "archived=2"):
            with self.subTest(query=query):
                self.assertEqual(self.get(f"?{query}").status_code, 422)

    def test_preview_reports_exact_counts(self):
        seed(self.store, 20, start_error_every=4)
        response = self.client.get("/_helper/api/admin/audit/archive/preview?max_id=10", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["pending"], body["failed"], body["warning"]), (10, 2, 1))
        self.assertEqual((body["stale"], body["archived_total"], body["retention"]), (False, 0, AUDIT_RETENTION))
        self.assertEqual(self.client.get("/_helper/api/admin/audit/archive/preview", headers=self.auth).status_code, 422)
        self.assertEqual(self.client.get("/_helper/api/admin/audit/archive/preview?max_id=0", headers=self.auth).status_code, 422)
        stale = self.client.get("/_helper/api/admin/audit/archive/preview?max_id=99", headers=self.auth).json()
        self.assertEqual(stale["stale"], True)

    def test_archive_round_trip_and_repeat(self):
        seed(self.store, 10)
        response = self.post(self.archive_payload(6))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["archived_through"], body["newly_archived"]), (6, 6))
        self.assertEqual((body["archived_total"], body["current_total"], body["retention"]), (6, 4, AUDIT_RETENTION))
        repeat = self.post(self.archive_payload(6, store=None)).json()
        self.assertEqual((repeat["archived_through"], repeat["newly_archived"]), (6, 0))

    def test_archive_conflicts_return_409_and_move_nothing(self):
        seed(self.store, 10)
        future = self.post({"max_id": 11, "pending": 11, "failed": 0, "warning": 1})
        self.assertEqual(future.status_code, 409, future.text)
        mismatched = self.post({"max_id": 10, "pending": 9, "failed": 0, "warning": 1})
        self.assertEqual(mismatched.status_code, 409)
        self.assertEqual(self.get("?page=1&page_size=20").json()["total"], 10)
        self.assertEqual(self.get("?page=1&page_size=20&archived=true").json()["total"], 0)

    def test_archive_body_is_strict(self):
        seed(self.store, 3)
        valid = self.archive_payload(3)
        for payload in ({k: v for k, v in valid.items() if k != "warning"},
                        valid | {"max_id": "3"},
                        valid | {"pending": -1},
                        valid | {"extra": 1},
                        valid | {"max_id": 0}):
            with self.subTest(payload=payload):
                self.assertEqual(self.post(payload).status_code, 422, str(payload))
        self.assertEqual(self.store._audit_boundary(), 0)


if __name__ == "__main__":
    unittest.main()

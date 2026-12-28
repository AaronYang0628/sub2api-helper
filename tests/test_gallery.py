"""Durable gallery scheduling and paid-request intent tests without model traffic."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from helper.gallery import CONFLICT, DEFAULT_PROMPT, FAILED, INTERRUPTED, ROUND_CONFLICT, Gallery, GalleryError, _decode_diagnostic, effective_config
from helper.gallery_generation import FAILURE_MESSAGES, GenerationFailure, GalleryGenerationError, UnsupportedReasoningEffort, generate_artwork
from helper.store import Store


class Clock:
    def __init__(self):
        self.now = datetime(2026, 11, 1, 1, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)


def record_fixture_pass(gallery, group_id, cfg):
    """Seed the proof a successful test generation leaves for exactly one setup.

    These cases exercise what happens after qualification; the gate has its own tests. The row
    is keyed by the backend's own hash and read back by the real gate, which is never patched.
    """
    with gallery._lock, gallery._db:
        gallery._db.execute("INSERT OR REPLACE INTO gallery_test_passes(setup,tested_at) VALUES (?,?)",
                            (gallery._test_setup(group_id, cfg), gallery._now().isoformat()))


class GalleryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.clock = Clock()
        self.calls = []
        self.fixture_configs = {}
        self.result = {"kind": "html", "content": "<h1>作品</h1>", "title": "模型作品", "latency_ms": 321}

        async def generate(job):
            self.calls.append(job)
            return self.result

        self.generate = generate
        self.gallery = Gallery(self.store, generate, clock=self.clock, interval=.001)

    async def asyncTearDown(self):
        await self.gallery.close()
        self.store.close()

    def draft(self, **data):
        """What an administrator saves for one group in these cases."""
        return {"name": "示例分组", "model": "example-model", "key_id": 7, **data}

    def configure(self, group_id=1, **data):
        """Create, or save, a configuration that already qualified for the setup it stores."""
        data = self.draft(**data)
        config_id = self.fixture_configs.get(group_id)
        if config_id is not None:
            return self.qualified_save(config_id, **data)
        record_fixture_pass(self.gallery, group_id, self.gallery._config(group_id, data))
        view = self.gallery.create(group_id, data)
        self.fixture_configs[group_id] = view["group"]["config_id"]
        return view

    def qualified_save(self, config_id, **data):
        """Save ``data`` on a stored configuration whose resulting setup already qualified."""
        row = self.gallery._job(config_id)
        record_fixture_pass(self.gallery, row["group_id"],
                            self.gallery._config(row["group_id"], data, json.loads(row["config"])))
        return self.gallery.configure(config_id, data)

    async def complete(self, group_id=1):
        pending = await self.gallery.start(group_id)
        await asyncio.gather(*list(self.gallery._tasks.values()))
        return self.gallery.work(group_id, pending["id"])

    def saved_by_older_release(self, config_id, effort):
        """Store a configuration the way a database written by an older release holds it.

        That database has no ``requires_test`` column: the migration adds it as 0, so an
        existing configuration is never asked to qualify for the schedule it already kept.
        """
        with self.store._lock, self.store._db:
            row = self.store._db.execute("SELECT config FROM gallery_jobs WHERE config_id=?", (config_id,)).fetchone()
            self.store._db.execute("UPDATE gallery_jobs SET config=?,requires_test=0 WHERE config_id=?",
                                   (json.dumps(json.loads(row[0]) | {"reasoning_effort": effort}), config_id))

    def legacy_none(self, *config_ids):
        """Store a retired ``none`` effort the way a database written by an older release holds it."""
        for config_id in config_ids:
            self.saved_by_older_release(config_id, "none")

    def stored_effort(self, config_id):
        return json.loads(self.store._db.execute("SELECT config FROM gallery_jobs WHERE config_id=?", (config_id,)).fetchone()[0])["reasoning_effort"]

    async def settle(self):
        await asyncio.gather(*list(self.gallery._tasks.values()))

    async def test_default_is_paused_and_next_deadline_is_durable(self):
        view = self.configure()
        self.assertFalse(view["group"]["enabled"])
        self.assertEqual(view["group"]["interval_minutes"], 30)
        self.assertIsNone(view["group"]["next_at"])
        self.assertEqual(view["stats"], {"success_24h": 0, "failed_24h": 0, "total": 0})
        deadline = self.store._db.execute("SELECT next_at FROM gallery_jobs").fetchone()[0]
        self.assertEqual(deadline, (self.clock.now + timedelta(minutes=30)).timestamp())
        self.clock.advance(minutes=30)
        await self.gallery.tick()
        self.assertEqual(self.calls, [])

    async def test_timeout_persists_defaults_and_freezes_at_start_for_each_group(self):
        self.assertIsNone(self.configure()["group"]["timeout_seconds"])
        for invalid in (True, "600", 600.5, 29, 901, [], {}):
            # Straight to the backend: a refused save must not stop in the fixture's own check.
            with self.subTest(invalid=invalid), self.assertRaises(GalleryError):
                self.gallery.configure(1, self.draft(timeout_seconds=invalid))
        self.configure(timeout_seconds=600)
        self.configure(name="renamed")
        self.assertEqual(self.gallery.view(1)["group"]["timeout_seconds"], 600)
        pending = await self.gallery.start(1)
        self.configure(timeout_seconds=900)
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual(self.calls[0]["timeout_seconds"], 600)
        self.assertEqual(self.gallery.work(1, pending["id"])["status"], "success")
        self.configure(timeout_seconds=600)
        self.configure(2, timeout_seconds=900)
        self.gallery.configure_comparison({"config_ids": [1, 2]})
        await self.gallery.start_comparison()
        self.configure(2, timeout_seconds=30)
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual([job["timeout_seconds"] for job in self.calls[-2:]], [600, 900])
        self.assertIsNone(self.configure(timeout_seconds=None)["group"]["timeout_seconds"])

    async def test_old_gallery_timeout_migration_keeps_deadline_without_model_replay(self):
        self.configure(enabled=True)
        deadline = self.store._db.execute("SELECT next_at FROM gallery_jobs").fetchone()[0]
        with self.store._db:
            row = self.store._db.execute("SELECT config FROM gallery_jobs").fetchone()
            cfg = json.loads(row[0]); cfg.pop("timeout_seconds")
            self.store._db.execute("UPDATE gallery_jobs SET config=?", (json.dumps(cfg),))
        await self.gallery.close()
        self.gallery = Gallery(self.store, self.generate, clock=self.clock)
        self.assertIsNone(self.gallery.view(1)["group"]["timeout_seconds"])
        self.assertEqual(self.store._db.execute("SELECT next_at FROM gallery_jobs").fetchone()[0], deadline)
        self.assertEqual(self.calls, [])

    async def test_manual_generation_works_while_module_and_job_disabled(self):
        self.configure()
        work = await self.complete()
        self.assertEqual(work["status"], "success")
        self.assertEqual(work["content"], self.result["content"])
        self.assertEqual(work["prompt"], DEFAULT_PROMPT)
        self.assertEqual((work["title"], work["latency_ms"]), ("模型作品", 321))
        self.assertEqual(self.calls[0]["key_id"], 7)
        self.assertNotIn("api_key", self.calls[0])
        view = self.gallery.view(1)
        self.assertEqual(view["works"][0]["preview"], self.result["content"])
        self.assertNotIn("prompt", view["works"][0])
        self.assertEqual(view["stats"], {"success_24h": 1, "failed_24h": 0, "total": 1})

    async def test_start_returns_before_model_and_global_slot_blocks_duplicates(self):
        self.configure()
        self.configure(2)
        started, release = asyncio.Event(), asyncio.Event()

        async def generate(job):
            started.set()
            await release.wait()
            return self.result

        self.gallery.generate = generate
        pending = await self.gallery.start(1)
        self.assertEqual(pending["status"], "running")
        self.assertTrue(self.gallery.view(1)["group"]["running"])
        await started.wait()
        for group_id in (1, 2):
            with self.assertRaises(GalleryError) as error:
                await self.gallery.start(group_id)
            self.assertEqual(error.exception.status, 409)
        release.set()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual(self.gallery.view(1)["stats"]["total"], 1)

    async def test_paid_intent_is_committed_before_callback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "gallery.db")
            store = Store(path)
            observed = []

            async def generate(job):
                other = Store(path)
                observed.append(other._db.execute("SELECT status FROM gallery_runs WHERE id=?", (job["work_id"],)).fetchone()[0])
                other.close()
                return self.result

            gallery = Gallery(store, generate, clock=self.clock)
            gallery.create(1, {"model": "m", "key_id": 1})
            await gallery.start(1)
            await asyncio.gather(*list(gallery._tasks.values()))
            self.assertEqual(observed, ["running"])
            await gallery.close()
            store.close()

    async def test_failures_are_generic_counted_and_never_retried(self):
        self.configure()

        async def fail(job):
            self.calls.append(job)
            raise RuntimeError("ordinary-secret-key and private upstream body")

        self.gallery.generate = fail
        work = await self.complete()
        self.assertEqual(work["status"], "failed")
        self.assertEqual(work["error"], FAILED)
        self.assertIsNone(work["content"])
        view = self.gallery.view(1)
        self.assertEqual(view["stats"], {"success_24h": 0, "failed_24h": 1, "total": 0})
        self.assertNotIn("ordinary-secret-key", json.dumps(view))
        await self.gallery.tick()
        self.assertEqual(len(self.calls), 1)

    async def test_only_whitelisted_generation_diagnostics_are_persisted(self):
        self.configure()
        for code, message in FAILURE_MESSAGES.items():
            summary = {'status': 502, 'type': None, 'code': None, 'message': '仅管理端可见',
                       'request_id': 'req-test-123', 'retry_after': None, 'elapsed_ms': 1}
            failure = GenerationFailure(code, 'http=502', summary)
            self.assertEqual(str(failure), message)
            failure.args = ("ordinary-secret-key upstream-body",)

            async def fail(job):
                self.calls.append(job)
                raise failure

            self.gallery.generate = fail
            work = await self.complete()
            self.assertEqual(work["status"], "failed")
            self.assertEqual(work["error"], message)
            self.assertEqual(self.gallery.view(1)["group"]["last_error"], message)
            self.assertNotIn("ordinary-secret-key", json.dumps(self.gallery.view(1)))
        await self.gallery.tick()
        self.assertEqual(len(self.calls), len(FAILURE_MESSAGES))

    async def test_failure_diagnostics_are_persisted_for_management_and_cleared_by_success(self):
        self.configure()
        detail = "http=502 effort=high format=chat"
        summary = {"status": 502, "type": "gateway", "code": None, "message": "暂不可用", "request_id": "req-12345",
                   "retry_after": None, "elapsed_ms": 80}

        async def fail(job):
            self.calls.append(job)
            raise GenerationFailure("gateway", detail, summary)

        self.gallery.generate = fail
        work = await self.complete()
        self.assertEqual((work["status"], work["error"], work["diagnostic"]), ("failed", FAILURE_MESSAGES["gateway"], detail))
        self.assertEqual(self.gallery.view(1)["works"][0]["diagnostic"], detail)
        self.assertEqual(self.gallery.groups()[0]["latest_work"]["diagnostic"], detail)
        self.assertEqual(self.gallery.feed()["items"][0]["work"]["diagnostic"], detail)
        self.assertEqual(work["summary"], summary)
        raw = self.store._db.execute("SELECT diagnostic FROM gallery_runs WHERE id=?", (work["id"],)).fetchone()[0]
        self.assertEqual(json.loads(raw), {"v": 1, "d": detail, "e": summary})
        self.assertEqual(self.gallery.log()["items"][0]["summary"], summary)

        async def reject(job):
            raise UnsupportedReasoningEffort(422)

        self.gallery.generate = reject
        rejected = await self.complete()
        self.assertEqual((rejected["error"], rejected["diagnostic"]), (str(UnsupportedReasoningEffort()), "http=422"))

        class Foreign(RuntimeError):
            detail = "ordinary-secret-key upstream-body"

        async def crash(job):
            raise Foreign("ordinary-secret-key")

        # Another exception leaves no diagnostic even when it carries one; a success stores none.
        for generate, status in ((crash, "failed"), (self.generate, "success")):
            self.gallery.generate = generate
            settled = await self.complete()
            self.assertEqual((settled["status"], settled["diagnostic"]), (status, None))
        for invalid in ("", "x" * 201, 5, "http=502\nsecret", "http://ordinary-secret-key/?x=1"):

            async def fail_invalid(job, invalid=invalid):
                raise GenerationFailure("gateway", invalid)

            self.gallery.generate = fail_invalid
            self.assertIsNone((await self.complete())["diagnostic"])
        # Newest first: five rejected details, the crash, the success, then the two recorded diagnostics.
        self.assertEqual([item["diagnostic"] for item in self.gallery.view(1)["works"]], [None] * 7 + ["http=422", detail])
        for snapshot in (self.gallery.view(1), self.gallery.groups(), self.gallery.feed(), self.gallery.comparison()):
            self.assertNotIn("ordinary-secret-key", json.dumps(snapshot))

    async def test_listed_efforts_are_bound_to_original_request_and_private(self):
        from helper.gallery_api import project_work
        self.configure(model='glm-5.3', api_format='responses', reasoning_effort='medium')
        message = "'reasoning_effort' must be one of: 'low', 'high', 'max'"
        summary = {'status': 400, 'type': 'invalid_request_error', 'code': 'invalid_parameter_error',
                   'message': message, 'request_id': None, 'retry_after': None, 'elapsed_ms': 443}
        async def reject(job):
            raise UnsupportedReasoningEffort(400, summary, ['low', 'high', 'max'])
        self.gallery.generate = reject
        work = await self.complete()
        self.configure(key_id=9, api_format='chat', model='new-model')
        logged, = self.gallery.log()['items']
        self.assertEqual((logged['config_id'], logged['group_id'], logged['model'], logged['reasoning_effort']),
                         (1, 1, 'glm-5.3', 'medium'))
        self.assertEqual(logged['effort_hint'], {'levels': ['low', 'high', 'max'], 'key_id': 7, 'api_format': 'responses'})
        for k in ('effort_hint', 'logged_efforts', 'key_id', 'summary', 'diagnostic'):
            self.assertNotIn(k, project_work(work, detail=True))
        # An old failure can explain the text in the log, but never knows the original Key.
        with self.store._db:
            self.store._db.execute('UPDATE gallery_runs SET diagnostic=? WHERE id=?',
                                   (json.dumps({'v': 1, 'e': summary, 'd': 'http=400'}), work['id']))
        old, = self.gallery.log()['items']
        self.assertEqual(old['logged_efforts'], ['low', 'high', 'max'])
        self.assertNotIn('effort_hint', old)

    def test_decode_legacy_unknown_version_and_malformed_diagnostics(self):
        self.assertEqual(_decode_diagnostic('http=503'), ('http=503', None))
        for raw in (None, '{"v":', '{"v":2,"d":"http=503"}', '{"v":true,"d":"http=503"}',
                    '{"v":1,"d":"https://private.test","e":{"message":"private"}}', '["private"]'):
            self.assertEqual(_decode_diagnostic(raw), (None, None))

    async def test_log_filters_before_paging_and_reads_only_metadata(self):
        self.configure()
        self.configure(2, name='second', api_format='responses')
        async def fail(job):
            raise GenerationFailure('unavailable', 'http=503')
        ids = []
        for cid, generate in ((1, fail), (2, fail), (1, self.generate), (1, fail), (2, self.generate)):
            self.gallery.generate = generate
            ids.append((await self.complete(cid))['id'])
        running = await self.gallery.start(2)
        self.assertEqual(self.gallery.log(failures=False, limit=1)['items'][0]['status'], 'running')
        await self.gallery.close()
        interrupted = self.gallery.log(limit=1)['items'][0]
        self.assertEqual((interrupted['id'], interrupted['status'], interrupted['error']), (running['id'], 'failed', INTERRUPTED))
        before = interrupted['id']
        queries = []
        self.store._db.set_trace_callback(queries.append)
        try:
            page = self.gallery.log(limit=2, before_id=before)
            last = self.gallery.log(before_id=page['next_before_id'], limit=1)
            scoped = self.gallery.log(1, limit=2)
        finally:
            self.store._db.set_trace_callback(None)
        self.assertEqual([w['id'] for w in page['items']], [ids[3], ids[1]])
        self.assertEqual(page['next_before_id'], ids[1])
        self.assertEqual([w['id'] for w in last['items']], [ids[0]])
        self.assertIsNone(last['next_before_id'])
        self.assertEqual([w['id'] for w in scoped['items']], [ids[3], ids[0]])
        self.assertIsNone(scoped['next_before_id'])
        self.assertEqual([(w['config_name'], w['api_format']) for w in page['items']], [('示例分组', 'chat'), ('second', 'responses')])
        for w in page['items']:
            self.assertEqual(set(w), {'id', 'config_id', 'group_id', 'round_id', 'config_name', 'model', 'api_format',
                                      'reasoning_effort', 'created_at', 'finished_at', 'latency_ms', 'status', 'error', 'diagnostic', 'summary'})
        for query in queries:
            for forbidden in ('SELECT *', 'prompt', 'content', 'preview', 'title', 'storage_bytes'):
                self.assertNotIn(forbidden.lower(), query.lower())

    async def test_log_reads_name_and_interface_from_matching_config_after_edit(self):
        self.configure(1, name='before', api_format='chat')

        async def fail(job):
            raise GenerationFailure('unavailable', 'http=503')

        self.gallery.generate = fail
        old = await self.complete(1)
        self.gallery.configure(self.fixture_configs[1], {'name': 'after', 'api_format': 'responses'})
        new = await self.complete(1)
        rows = {row['id']: (row['config_name'], row['api_format']) for row in self.gallery.log()['items']}
        self.assertEqual((rows[old['id']], rows[new['id']]), (('after', 'responses'), ('after', 'responses')))

    async def test_comparison_items_carry_diagnostics_for_management(self):
        self.configure()
        self.configure(2, api_format="responses")
        self.gallery.configure_comparison({"config_ids": [1, 2]})
        detail = "responses items=reasoning,message parts=output_text thought=0 status=incomplete reason=max_output_tokens"

        async def generate(job):
            self.calls.append(job)
            if job["group_id"] == 1:
                raise UnsupportedReasoningEffort(400)
            raise GenerationFailure("artwork_incomplete", detail)

        self.gallery.generate = generate
        await self.gallery.start_comparison()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        first, second = self.gallery.comparison()["round"]["items"]
        self.assertEqual([item["status"] for item in (first, second)], ["failed", "failed"])
        self.assertEqual((first["work"]["diagnostic"], second["work"]["diagnostic"]), ("http=400", detail))
        self.assertEqual(second["work"]["error"], FAILURE_MESSAGES["artwork_incomplete"])
        self.assertEqual(self.gallery.view(2)["works"][0]["diagnostic"], detail)

    async def test_real_upstream_markers_never_reach_the_durable_diagnostic(self):
        self.configure()
        marker = "private-marker"
        # A real generation against a gateway that echoes a private marker wherever it can.
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
            "error": {"message": marker, "code": marker}, "choices": [{"message": {"content": None, "reasoning_content": marker},
                                                                        "finish_reason": marker, "vendor": marker}]})))
        config = SimpleNamespace(sub2api_url="https://sub2api.example.test")

        async def generate(job):
            return await generate_artwork(config, SimpleNamespace(**(job | {"api_key": "ordinary-secret-key"})), client)

        self.gallery.generate = generate
        try:
            work = await self.complete()
        finally:
            await client.aclose()
        self.assertEqual(work["status"], "failed")
        self.assertEqual((work["error"], work["diagnostic"]), (FAILURE_MESSAGES["empty_output"], "chat items=message parts=- thought=0 status=other reason=-"))
        row = self.store._db.execute("SELECT error,diagnostic FROM gallery_runs WHERE id=?", (work["id"],)).fetchone()
        for stored in (row["error"], row["diagnostic"], json.dumps(self.gallery.view(1)), json.dumps(self.gallery.groups()), json.dumps(self.gallery.feed())):
            for forbidden in (marker, "ordinary-secret-key", "sub2api.example.test"):
                self.assertNotIn(forbidden, stored)

    async def test_old_database_without_diagnostic_column_is_migrated_without_replay(self):
        self.configure(enabled=True)
        work = await self.complete()
        deadline = self.store._db.execute("SELECT next_at FROM gallery_jobs").fetchone()[0]
        await self.gallery.close()
        with self.store._lock, self.store._db:
            self.store._db.execute("ALTER TABLE gallery_runs DROP COLUMN diagnostic")
        self.gallery = Gallery(self.store, self.generate, clock=self.clock)
        self.assertIn("diagnostic", {row["name"] for row in self.store._db.execute("PRAGMA table_info(gallery_runs)")})
        self.assertIsNone(self.gallery.work(1, work["id"])["diagnostic"])
        self.assertEqual(self.gallery.view(1)["works"][0]["diagnostic"], None)
        self.assertEqual(self.gallery.groups()[0]["latest_work"]["diagnostic"], None)
        self.assertEqual(self.store._db.execute("SELECT next_at FROM gallery_jobs").fetchone()[0], deadline)
        self.assertEqual(len(self.calls), 1)

        async def fail(job):
            raise GenerationFailure("unavailable", "http=503 effort=default format=chat")

        # The migrated column is writable, and reopening again needs no second migration.
        self.gallery.generate = fail
        failed = await self.complete()
        self.assertEqual(failed["diagnostic"], "http=503 effort=default format=chat")
        await self.gallery.close()
        self.gallery = Gallery(self.store, self.generate, clock=self.clock)
        self.assertEqual(self.gallery.work(1, failed["id"])["diagnostic"], "http=503 effort=default format=chat")
        self.assertEqual(len(self.calls), 1)

    async def test_invalid_and_oversized_artifacts_fail_without_retaining_payload(self):
        self.configure()
        for invalid in ({"kind": "svg", "content": "x"}, {"kind": "text", "content": ""},
                        {"kind": "text", "content": "x" * (16 * 1024 + 1)},
                        {"kind": "html", "content": "x" * (128 * 1024 + 1)}):
            self.result = invalid
            work = await self.complete()
            self.assertEqual(work["status"], "failed")
            self.assertIsNone(work["content"])
        self.assertEqual(self.gallery.view(1)["stats"]["failed_24h"], 4)

    async def test_image_uri_and_unicode_text_with_bounded_titles(self):
        self.configure()
        self.result = {"kind": "image", "content": "data:image/png;base64,AA==", "mime": "image/png", "title": "unsafe\nheader", "latency_ms": -1}
        work = await self.complete()
        self.assertEqual(work["mime"], "image/png")
        self.assertNotIn("unsafe", work["title"])
        self.assertGreaterEqual(work["latency_ms"], 0)
        self.assertEqual(self.gallery.view(1)["works"][0]["preview"], self.result["content"])
        self.result = {"kind": "text", "content": "中文作品"}
        text = await self.complete()
        self.assertEqual(text["content_bytes"], len("中文作品".encode()))

    async def test_config_validation_no_raw_key_field_and_human_character_limits(self):
        for data in ({"api_key": "must-not-store"}, {"interval_minutes": 4}, {"interval_minutes": 1441},
                     {"enabled": 1}, {"key_id": True}, {"model": "m", "enabled": True},
                     {"name": "x" * 101}, {"api_format": "other"}, {"api_format": []}):
            with self.assertRaises(GalleryError):
                self.gallery.create(1, data)
        self.assertIsNone(self.store._db.execute("SELECT * FROM gallery_jobs").fetchone())
        saved = self.configure(name="中" * 100, prompt="中" * 8000)
        self.assertEqual(saved["group"]["prompt"], DEFAULT_PROMPT)

    async def test_group_limit_sorted_summaries_and_no_preview_in_catalog(self):
        with patch("helper.gallery.MAX_CONFIGS", 2):
            self.configure(name="Zed")
            self.configure(2, name="Alpha")
            with self.assertRaises(GalleryError):
                self.gallery.create(3, self.draft())
            self.configure(1, name="Beta")
        await self.complete()
        groups = self.gallery.groups()
        self.assertEqual([group["group_id"] for group in groups], [2, 1])
        self.assertNotIn("preview", groups[1]["latest_work"])
        self.assertEqual(groups[1]["latest_work"]["content_bytes"], len(self.result["content"].encode()))

    async def test_duplicate_tuple_after_normalization_and_immutable_upstream_group(self):
        cfg = {"model": "M", "key_id": 7}
        first = self.gallery.create(80, cfg)["group"]
        other = self.gallery.create(80, cfg | {"reasoning_effort": "high"})["group"]
        for operation in (
            lambda: self.gallery.create(80, cfg | {"model": " M ", "name": "另一个名称", "prompt": "另一个题目"}),
            lambda: self.gallery.configure(other["config_id"], {"reasoning_effort": "default"}),
        ):
            with self.assertRaises(GalleryError) as error:
                operation()
            self.assertEqual(error.exception.status, 409)
        with self.assertRaises(GalleryError):
            self.gallery.configure(first["config_id"], {"group_id": 99})
        with self.assertRaises(GalleryError) as missing:
            self.gallery.configure(80, cfg)  # Updates never upsert by upstream ID.
        self.assertEqual(missing.exception.status, 404)
        self.assertEqual(self.gallery.view(other["config_id"])["group"]["reasoning_effort"], "high")
        for update in ({"model": "m2"}, {"key_id": 8}, {"api_format": "responses"}):
            self.gallery.create(80, cfg | update)
        self.gallery.create(81, cfg)
        self.assertEqual(len(self.gallery.groups()), 6)
        with patch("helper.gallery.MAX_CONFIGS", 6), self.assertRaises(GalleryError) as cap:
            self.gallery.create(80, cfg | {"model": "another"})
        self.assertEqual(cap.exception.status, 409)

    async def test_sibling_history_stats_pruning_and_acl_by_real_group(self):
        def create(group_id, key_id):
            return self.gallery.create(group_id, {"model": "M", "key_id": key_id})["group"]["config_id"]

        first, second = create(80, 4), create(80, 5)
        hidden = create(first, 4)  # Upstream group collides with a visible local config ID.
        with patch("helper.gallery.MAX_WORKS_PER_CONFIG", 2):
            for cid in (first, second, hidden, first, first):
                await self.complete(cid)
        self.assertEqual([(job["config_id"], job["group_id"], job["key_id"]) for job in self.calls],
                         [(first, 80, 4), (second, 80, 5), (hidden, first, 4), (first, 80, 4), (first, 80, 4)])
        self.assertEqual(self.gallery.view(first)["stats"], {"total": 2, "success_24h": 3, "failed_24h": 0})
        self.assertEqual(self.gallery.view(second)["stats"], {"total": 1, "success_24h": 1, "failed_24h": 0})
        feed = self.gallery.feed(allowed={80})["items"]
        self.assertEqual([item["config_id"] for item in feed], [first, second])
        self.assertEqual([len(item["history"]) for item in feed], [1, 0])
        for item in feed:
            for row in [item, item["work"], *item["history"]]:
                self.assertEqual((row["config_id"], row["group_id"]), (item["config_id"], 80))
        self.assertEqual([item["config_id"] for item in self.gallery.feed(allowed={first})["items"]], [hidden])
        with self.assertRaises(GalleryError) as missing:
            self.gallery.work(second, feed[0]["work"]["id"])
        self.assertEqual(missing.exception.status, 404)

    async def test_same_group_comparison_deletion_checks_frozen_round_and_cascades(self):
        ids = []
        for key in (5, 6, 7):  # Each configuration qualified before joining the round.
            data = {"model": "M", "key_id": key}
            record_fixture_pass(self.gallery, 40, self.gallery._config(40, data))
            ids.append(self.gallery.create(40, data)["group"]["config_id"])
        first, second, third = ids

        def blocked(cid):
            with self.assertRaises(GalleryError) as error:
                self.gallery.delete(cid)
            self.assertEqual(error.exception.status, 409)

        await self.gallery.start(first)
        blocked(first)
        await asyncio.gather(*self.gallery._tasks.values())
        self.gallery.configure_comparison({"config_ids": ids})
        blocked(second)  # Even a paused comparison owns its configured participants.
        entered, release = asyncio.Event(), asyncio.Event()

        async def generate(job):
            self.calls.append(job)
            if job["config_id"] == second:
                entered.set()
                await release.wait()
            return self.result

        self.gallery.generate = generate
        await self.gallery.start_comparison()
        await entered.wait()
        self.gallery.clear_comparison()
        for cid in ids:
            blocked(cid)  # First settled, second running, third queued; snapshot still owns all three.
        release.set()
        await asyncio.gather(*self.gallery._tasks.values())
        self.assertEqual([(job["config_id"], job["group_id"], job["key_id"]) for job in self.calls[-3:]],
                         [(first, 40, 5), (second, 40, 6), (third, 40, 7)])
        siblings = [self.gallery.view(cid) for cid in (second, third)]
        self.gallery.delete(first)
        self.assertEqual([self.gallery.view(cid) for cid in (second, third)], siblings)
        for table in ("gallery_runs", "gallery_stats", "gallery_jobs"):
            self.assertIsNone(self.store._db.execute(f"SELECT 1 FROM {table} WHERE config_id=?", (first,)).fetchone())
        items = self.gallery.comparison()["round"]["items"]
        self.assertEqual([(item["config_id"], item["group_id"], item["work"]["config_id"]) for item in items],
                         [(second, 40, second), (third, 40, third)])
        self.gallery.delete(second)
        self.gallery.delete(third)
        self.assertIsNone(self.gallery.comparison()["round"])
        replacement = self.gallery.create(40, {"model": "M", "key_id": 7})
        self.assertGreater(replacement["group"]["config_id"], max(ids))
        self.assertEqual(replacement["works"], [])

    async def test_group_work_isolation_and_missing_configuration(self):
        with self.assertRaises(GalleryError) as missing:
            await self.gallery.start(1)
        self.assertEqual(missing.exception.status, 404)
        self.configure()
        work = await self.complete()
        with self.assertRaises(GalleryError) as hidden:
            self.gallery.work(2, work["id"])
        self.assertEqual(hidden.exception.status, 404)
        for invalid in (True, -1, "1", 2**63):
            with self.assertRaises(GalleryError):
                self.gallery.view(invalid)

    async def test_schedule_requires_module_and_enabled_and_runs_only_one(self):
        self.configure(enabled=True, interval_minutes=5)
        self.configure(2, enabled=True, interval_minutes=5)
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        self.assertEqual(self.calls, [])
        self.store.set_setting("modules", {"benchmark": True})
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        self.assertEqual(len(self.gallery._tasks), 1)
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual(len(self.calls), 1)
        await self.gallery.tick()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual(len(self.calls), 2)

    async def test_skips_missed_intervals_without_catchup_burst(self):
        self.configure(enabled=True, interval_minutes=5)
        self.store.set_setting("modules", {"benchmark": True})
        self.clock.advance(hours=2)
        await self.gallery.tick()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.gallery.view(1)["group"]["next_at"], (self.clock.now + timedelta(minutes=5)).isoformat())
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual(len(self.calls), 1)

    async def test_saving_while_running_keeps_executed_prompt_snapshot(self):
        for group_id in (1, 2, 3):
            self.configure(group_id)
        self.gallery.configure_comparison({"config_ids": [2, 3], "prompt": "生成星空"})
        started, release = asyncio.Event(), asyncio.Event()

        async def generate(job):
            started.set()
            await release.wait()
            self.calls.append(job)
            return self.result

        self.gallery.generate = generate
        pending = await self.gallery.start(1)
        await started.wait()
        self.gallery.configure_comparison({"prompt": "新的提示词"})
        self.configure(model="new-model", enabled=False)
        release.set()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        work = self.gallery.work(1, pending["id"])
        self.assertEqual((work["prompt"], work["model"]), ("生成星空", "example-model"))
        self.assertEqual(self.calls[0]["prompt"], "生成星空")
        self.assertEqual(self.gallery.comparison()["config"]["prompt"], "新的提示词")
        self.gallery.clear_comparison()
        self.assertEqual((await self.complete())["prompt"], DEFAULT_PROMPT)
        self.assertEqual(self.calls[-1]["prompt"], DEFAULT_PROMPT)

    async def test_scheduled_nonmember_uses_shared_prompt_without_rewriting_legacy_config(self):
        self.store.set_setting("modules", {"benchmark": True})
        for gid in (1, 2, 3):
            self.configure(gid)
        cfg = json.loads(self.store._db.execute("SELECT config FROM gallery_jobs WHERE config_id=1").fetchone()[0])
        cfg["prompt"] = "旧版本保存的题目"
        self.store._db.execute("UPDATE gallery_jobs SET config=? WHERE config_id=1", (json.dumps(cfg),))
        view = self.configure(enabled=True, interval_minutes=5, prompt="忽略")
        self.assertEqual(view["group"]["prompt"], cfg["prompt"])
        self.gallery.configure_comparison({"config_ids": [2, 3], "prompt": "共享题目"})
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        await asyncio.gather(*self.gallery._tasks.values())
        self.assertEqual([(job["config_id"], job["prompt"]) for job in self.calls], [(1, "共享题目")])
        self.assertEqual(self.gallery.work(1, self.calls[0]["work_id"])["prompt"], "共享题目")

    async def test_close_before_task_enters_records_interrupted_attempt_once(self):
        self.configure()
        pending = await self.gallery.start(1)
        await self.gallery.close()
        work = self.gallery.work(1, pending["id"])
        self.assertEqual((work["status"], work["error"]), ("failed", INTERRUPTED))
        self.assertFalse(self.gallery.view(1)["group"]["running"])
        self.assertEqual(self.calls, [])
        await self.gallery.close()
        self.assertEqual(self.gallery.view(1)["stats"]["failed_24h"], 1)
        with self.assertRaises(GalleryError) as closed:
            await self.gallery.start(1)
        self.assertEqual(closed.exception.status, 503)

    async def test_close_cancels_inflight_without_retry_and_run_loop_stops(self):
        self.configure()
        entered = asyncio.Event()

        async def blocked(job):
            self.calls.append(job)
            entered.set()
            await asyncio.Event().wait()

        self.gallery.generate = blocked
        pending = await self.gallery.start(1)
        await entered.wait()
        runner = asyncio.create_task(self.gallery.run())
        await asyncio.sleep(0)
        await self.gallery.close()
        await asyncio.wait_for(runner, 1)
        self.assertEqual(self.gallery.work(1, pending["id"])["status"], "failed")
        self.assertEqual(len(self.calls), 1)

    async def test_restart_marks_durable_incomplete_intent_failed_without_model_call(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "gallery.db")
            store = Store(path)
            original = Gallery(store, self.generate, clock=self.clock)
            data = {"model": "m", "key_id": 1, "enabled": True, "interval_minutes": 5}
            record_fixture_pass(original, 1, original._config(1, data))
            original.create(1, data)
            pending = await original.start(1)
            task = original._tasks[1]
            task.cancel()  # Simulate shutdown before worker entry, without graceful close.
            await asyncio.gather(task, return_exceptions=True)
            store.close()
            self.clock.advance(hours=1)
            reopened = Store(path)
            restored = Gallery(reopened, self.generate, clock=self.clock)
            self.assertEqual(restored.work(1, pending["id"])["error"], INTERRUPTED)
            self.assertEqual(restored.view(1)["stats"]["failed_24h"], 1)
            self.assertEqual(self.calls, [])
            self.assertGreater(datetime.fromisoformat(restored.view(1)["group"]["next_at"]), self.clock.now)
            await restored.close()
            again = Gallery(reopened, self.generate, clock=self.clock)
            self.assertEqual(again.view(1)["stats"]["failed_24h"], 1)
            await again.close()
            reopened.close()

    async def test_retention_caps_history_but_preserves_24_hour_counts(self):
        self.configure()
        with patch("helper.gallery.MAX_WORKS_PER_CONFIG", 3):
            for _ in range(7):
                await self.complete()
        view = self.gallery.view(1)
        self.assertEqual(len(view["works"]), 3)
        self.assertEqual(view["stats"], {"success_24h": 7, "failed_24h": 0, "total": 3})
        self.result = {"kind": "text", "content": "0123456789"}
        budget = 2 * (len(DEFAULT_PROMPT.encode()) + 10)
        with patch("helper.gallery.MAX_HISTORY_BYTES", budget):
            first = await self.complete()
            last = await self.complete()
            self.assertEqual([w["id"] for w in self.gallery.view(1)["works"]], [last["id"], first["id"]])
            used = self.store._db.execute("SELECT COALESCE(SUM(storage_bytes),0) FROM gallery_runs").fetchone()[0]
            self.assertLessEqual(used, budget)
        self.assertEqual(self.gallery.view(1)["stats"]["success_24h"], 9)

    async def test_24_hour_counts_expire_at_second_boundary(self):
        self.configure()
        await self.complete()
        self.clock.advance(seconds=1)
        self.result = {"kind": "text", "content": ""}
        await self.complete()
        self.clock.advance(hours=24)
        stats = self.gallery.view(1)["stats"]
        self.assertEqual((stats["success_24h"], stats["failed_24h"]), (0, 1))
        self.clock.advance(seconds=1)
        self.assertEqual(self.gallery.view(1)["stats"]["failed_24h"], 0)

    async def test_latest_twelve_include_errors_and_running_with_bounded_previews(self):
        self.configure()
        for index in range(13):
            self.configure(model=f"model-{index // 5}")
            await self.complete()
        with patch("helper.gallery.MAX_PREVIEW_BYTES", len(self.result["content"].encode()) * 2):
            view = self.gallery.view(1)
        self.assertEqual(len(view["works"]), 12)
        self.assertEqual(sum("preview" in item for item in view["works"]), 2)
        self.assertEqual([item["id"] for item in view["works"]], sorted([item["id"] for item in view["works"]], reverse=True))
        self.result = {"kind": "text", "content": ""}
        await self.complete()
        pending = await self.gallery.start(1)
        self.assertEqual([item["status"] for item in self.gallery.view(1)["works"][:2]], ["running", "failed"])
        self.assertEqual(self.gallery.view(1)["works"][0]["id"], pending["id"])

    async def test_per_model_cap_keeps_five_newest_successes_across_configs_and_triggers(self):
        c1 = self.configure(1, name="Solo-A", model="shared-model", key_id=7)["group"]["config_id"]
        c2 = self.configure(2, name="Scheduled-B", model="shared-model", key_id=8, enabled=True, interval_minutes=5)["group"]["config_id"]
        c3 = self.configure(3, name="Compare-C", model="shared-model", key_id=9)["group"]["config_id"]
        c4 = self.configure(4, name="Compare-D", model="shared-model", key_id=10)["group"]["config_id"]
        other = self.configure(5, name="Other-E", model="other-model", key_id=11)["group"]["config_id"]
        self.gallery.configure_comparison({"config_ids": [c3, c4], "prompt": "同题测试"})
        # 1-2: comparison round generates works for c3 and c4.
        await self.gallery.start_comparison()
        await self.settle()
        round_items = self.gallery.comparison()["round"]["items"]
        work_ids = [item["work"]["id"] for item in round_items]
        pruned_config, pruned_work = round_items[0]["config_id"], round_items[0]["work"]["id"]
        # 3-4: manual runs on c1.
        for _ in range(2):
            self.clock.advance(minutes=1)
            work_ids.append((await self.complete(c1))["id"])
        # 5: scheduled run on c2 via tick().
        self.store.set_setting("modules", {"benchmark": True})
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        await self.settle()
        work_ids.append(self.gallery.view(c2)["works"][0]["id"])
        # 6: one more manual run on c1 pushes total successes for shared-model to 6 -> oldest (round item 0) is pruned.
        self.clock.advance(minutes=1)
        work_ids.append((await self.complete(c1))["id"])
        kept_ids = [row[0] for row in self.store._db.execute(
            "SELECT id FROM gallery_runs WHERE model='shared-model' AND status='success' ORDER BY id").fetchall()]
        self.assertEqual(kept_ids, work_ids[1:])
        self.assertEqual(len(kept_ids), 5)
        # The pruned comparison-round work returns 404 and leaves no dead work or work_id reference.
        with self.assertRaises(GalleryError) as missing:
            self.gallery.work(pruned_config, pruned_work)
        self.assertEqual(missing.exception.status, 404)
        comp_items = self.gallery.comparison()["round"]["items"]
        self.assertEqual([item["status"] for item in comp_items], ["success", "success"])
        self.assertNotIn("work", comp_items[0])
        self.assertEqual(comp_items[1]["work"]["id"], work_ids[1])
        stored_items = json.loads(self.store._db.execute("SELECT items FROM gallery_rounds").fetchone()[0])
        self.assertNotIn("work_id", stored_items[0])
        self.assertEqual(stored_items[1]["work_id"], work_ids[1])
        feed_work_ids = {item["work"]["id"] for item in self.gallery.feed()["items"] if "work" in item}
        feed_history_ids = {w["id"] for item in self.gallery.feed()["items"] for w in item["history"]}
        self.assertNotIn(pruned_work, feed_work_ids | feed_history_ids)
        self.assertNotIn(pruned_config, {item["config_id"] for item in self.gallery.feed()["items"]})
        # All 5 remaining works still load cleanly.
        for row in self.store._db.execute("SELECT config_id,id FROM gallery_runs WHERE model='shared-model' AND status='success'").fetchall():
            self.assertEqual(self.gallery.work(row["config_id"], row["id"])["status"], "success")
        # 24-hour counts still reflect all 6 successes even after pruning.
        self.assertEqual(sum(self.gallery.view(cid)["stats"]["success_24h"] for cid in (c1, c2, c3, c4)), 6)
        # 6 failed runs for shared-model must not evict any of the 5 successful works.
        async def fail(job):
            raise RuntimeError("boom")

        self.gallery.generate = fail
        for _ in range(6):
            self.clock.advance(minutes=1)
            await self.complete(c1)
        still_kept = [row[0] for row in self.store._db.execute(
            "SELECT id FROM gallery_runs WHERE model='shared-model' AND status='success' ORDER BY id").fetchall()]
        self.assertEqual(still_kept, kept_ids)
        self.assertEqual(self.store._db.execute("SELECT COUNT(*) FROM gallery_runs WHERE model='shared-model' AND status='failed'").fetchone()[0], 6)
        # A second model retains its own 5 newest works independently (10 total successes).
        self.gallery.generate = self.generate
        other_ids = []
        for _ in range(6):
            self.clock.advance(minutes=1)
            other_ids.append((await self.complete(other))["id"])
        self.assertEqual([row[0] for row in self.store._db.execute(
            "SELECT id FROM gallery_runs WHERE model='other-model' AND status='success' ORDER BY id").fetchall()], other_ids[1:])
        self.assertEqual([row[0] for row in self.store._db.execute(
            "SELECT id FROM gallery_runs WHERE model='shared-model' AND status='success' ORDER BY id").fetchall()], kept_ids)
        self.assertEqual(self.store._db.execute("SELECT COUNT(*) FROM gallery_runs WHERE status='success'").fetchone()[0], 10)

    async def test_comparison_round_with_six_same_model_configs_prunes_oldest_without_stale_ref(self):
        cids = [self.configure(gid, name=f"M-{gid}", model="same-round-model", key_id=gid)["group"]["config_id"] for gid in range(1, 7)]
        self.gallery.configure_comparison({"config_ids": cids, "prompt": "六路同模型对比"})
        await self.gallery.start_comparison()
        await self.settle()
        current = self.gallery.comparison()["round"]
        self.assertEqual(current["status"], "success")
        self.assertEqual([item["status"] for item in current["items"]], ["success"] * 6)
        self.assertNotIn("work", current["items"][0])
        stored_items = json.loads(self.store._db.execute("SELECT items FROM gallery_rounds").fetchone()[0])
        self.assertNotIn("work_id", stored_items[0])
        kept = [item["work"]["id"] for item in current["items"][1:]]
        self.assertEqual(len(kept), 5)
        for item in current["items"][1:]:
            self.assertEqual(self.gallery.work(item["config_id"], item["work"]["id"])["status"], "success")
        self.assertEqual([row[0] for row in self.store._db.execute(
            "SELECT id FROM gallery_runs WHERE model='same-round-model' AND status='success' ORDER BY id").fetchall()], kept)
        feed_configs = [item["config_id"] for item in self.gallery.feed()["items"]]
        self.assertEqual(set(feed_configs), set(cids[1:]))

    async def test_startup_prunes_existing_database_above_five_successes_per_model(self):
        c1 = self.configure(1, name="Legacy-1", model="legacy-model", key_id=1)["group"]["config_id"]
        c2 = self.configure(2, name="Legacy-2", model="legacy-model", key_id=2)["group"]["config_id"]
        await self.gallery.close()
        with self.store._lock, self.store._db:
            inserted = []
            for idx in range(8):
                cid = c1 if idx % 2 == 0 else c2
                cur = self.store._db.execute(
                    "INSERT INTO gallery_runs(config_id,group_id,round_id,title,model,reasoning_effort,prompt,created_at,finished_at,status,kind,content,storage_bytes) "
                    "VALUES (?,?,?,?,'legacy-model','default','p',?,?,'success','html','<p>ok</p>',10)",
                    (cid, cid, 9 if idx < 2 else None, f"w{idx}", self.clock.now.isoformat(), self.clock.now.isoformat()),
                )
                inserted.append(cur.lastrowid)
            for idx in range(3):
                self.store._db.execute(
                    "INSERT INTO gallery_runs(config_id,group_id,title,model,reasoning_effort,prompt,created_at,finished_at,status,error,storage_bytes) "
                    "VALUES (?,?,'err','legacy-model','default','p',?,?,'failed','err',1)",
                    (c1, c1, self.clock.now.isoformat(), self.clock.now.isoformat()),
                )
            round_items = [
                {"config_id": c1, "group_id": c1, "name": "Legacy-1", "model": "legacy-model", "reasoning_effort": "default", "status": "success", "work_id": inserted[0]},
                {"config_id": c2, "group_id": c2, "name": "Legacy-2", "model": "legacy-model", "reasoning_effort": "default", "status": "success", "work_id": inserted[1]},
            ]
            self.store._db.execute(
                "INSERT INTO gallery_rounds(id,prompt,items,status,created_at,finished_at) VALUES (9,'p',?,'success',?,?)",
                (json.dumps(round_items), self.clock.now.isoformat(), self.clock.now.isoformat()),
            )
        self.gallery = Gallery(self.store, self.generate, clock=self.clock)
        kept = [row[0] for row in self.store._db.execute(
            "SELECT id FROM gallery_runs WHERE model='legacy-model' AND status='success' ORDER BY id").fetchall()]
        self.assertEqual(kept, inserted[-5:])
        self.assertEqual(self.store._db.execute("SELECT COUNT(*) FROM gallery_runs WHERE model='legacy-model' AND status='failed'").fetchone()[0], 3)
        for item in self.gallery.comparison()["round"]["items"]:
            self.assertEqual(item["status"], "success")
            self.assertNotIn("work", item)
        for item in json.loads(self.store._db.execute("SELECT items FROM gallery_rounds WHERE id=9").fetchone()[0]):
            self.assertNotIn("work_id", item)

    async def test_comparison_config_defaults_validation_and_member_timer_suppression(self):
        self.assertEqual(self.gallery.comparison(), {"config": None, "round": None})
        self.configure(enabled=True)
        self.configure(2, enabled=True)
        for invalid in ({"config_ids": [1]}, {"config_ids": [1, 1]}, {"config_ids": [1, True]},
                        {"config_ids": [1, 3]}, {"config_ids": [1, 2], "prompt": " "},
                        {"config_ids": [1, 2], "interval_minutes": 4}, {"config_ids": [1, 2], "api_key": "secret"}):
            with self.assertRaises(GalleryError):
                self.gallery.configure_comparison(invalid)
        configured = self.gallery.configure_comparison({"config_ids": [2, 1], "prompt": "同一道题"})
        self.assertFalse(configured["config"]["enabled"])
        self.assertEqual(configured["config"]["interval_minutes"], 30)
        self.assertIsNone(configured["config"]["next_at"])
        self.assertTrue(self.gallery.view(1)["group"]["comparison_member"])
        self.assertIsNone(self.gallery.view(1)["group"]["next_at"])
        self.assertTrue(all(group["comparison_member"] for group in self.gallery.groups()))
        for group_id in (1, 2):
            with self.assertRaises(GalleryError) as member:
                await self.gallery.start(group_id)
            self.assertEqual(member.exception.status, 409)

    async def test_same_round_uses_shared_prompt_and_frozen_model_key_per_group(self):
        self.configure(key_id=11, model="anthropic", reasoning_effort="low", max_output_tokens=16384)
        self.configure(2, key_id=22, model="kimi", api_format="responses", reasoning_effort="high", max_output_tokens=None)
        self.gallery.configure_comparison({"config_ids": [1, 2], "prompt": "生成相同的海洋世界"})
        entered, release = asyncio.Event(), asyncio.Event()

        async def generate(job):
            self.calls.append(job)
            if job["group_id"] == 1:
                entered.set()
                await release.wait()
            return self.result

        self.gallery.generate = generate
        initial = await self.gallery.start_comparison()
        round_id = initial["round"]["id"]
        self.assertEqual([item["status"] for item in initial["round"]["items"]], ["queued", "queued"])
        await entered.wait()
        self.configure(2, key_id=99, model="changed", api_format="chat", reasoning_effort="minimal", max_output_tokens=32768)
        self.gallery.configure_comparison({"prompt": "下一轮的题目"})
        release.set()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        current = self.gallery.comparison()
        self.assertEqual(current["round"]["status"], "success")
        self.assertEqual(current["round"]["prompt"], "生成相同的海洋世界")
        self.assertEqual([(job["model"], job["key_id"], job["api_format"]) for job in self.calls], [("anthropic", 11, "chat"), ("kimi", 22, "responses")])
        self.assertEqual([job["reasoning_effort"] for job in self.calls], ["low", "high"])
        self.assertEqual([job["max_output_tokens"] for job in self.calls], [16384, None])
        self.assertEqual({job["prompt"] for job in self.calls}, {"生成相同的海洋世界"})
        for item in current["round"]["items"]:
            work = self.gallery.work(item["config_id"], item["work"]["id"])
            self.assertEqual((work["round_id"], work["prompt"]), (round_id, current["round"]["prompt"]))
            self.assertEqual(work["reasoning_effort"], item["reasoning_effort"])
            self.assertNotIn("key_id", item)
            self.assertNotIn("config", item)
        self.assertEqual(current["config"]["prompt"], "下一轮的题目")

    async def test_effort_validation_and_work_snapshot_survive_group_edit(self):
        # ``none`` is retired: it is no longer accepted for a new or edited configuration.
        for invalid in (None, True, [], "", "HIGH", "ultra", "none"):
            # Straight to the backend: a refused save must not stop in the fixture's own check.
            with self.assertRaises(GalleryError):
                self.gallery.create(1, self.draft(reasoning_effort=invalid))
        self.configure(reasoning_effort="xhigh")
        work = await self.complete()
        self.configure(reasoning_effort="minimal")
        self.assertEqual(self.gallery.view(1)["group"]["reasoning_effort"], "minimal")
        self.assertEqual(self.gallery.work(1, work["id"])["reasoning_effort"], "xhigh")
        self.assertEqual(self.gallery.groups()[0]["latest_work"]["reasoning_effort"], "xhigh")

    async def test_legacy_none_effort_is_used_as_default_and_history_keeps_its_value(self):
        self.configure(reasoning_effort="low")
        legacy = self.fixture_configs[1]
        old_work = await self.complete()
        with self.store._lock, self.store._db:  # A finished round from before the conversion.
            self.store._db.execute("INSERT INTO gallery_rounds(prompt,items,status,created_at) VALUES (?,?,?,?)",
                                   ("旧题目", json.dumps([{"config_id": legacy, "group_id": 1, "name": "示例分组", "model": "example-model",
                                                           "reasoning_effort": "none", "status": "success",
                                                           "config": {"reasoning_effort": "none"}}]), "success", self.clock.now.isoformat()))
        self.legacy_none(legacy)
        # Views report the converted level with no conflict; stored history is not rewritten.
        for view in (self.gallery.view(1)["group"], self.gallery.groups()[0]):
            self.assertEqual((view["reasoning_effort"], view["conflicts"]), ("default", []))
        self.gallery.configure(legacy, {"enabled": True})
        self.assertIsNotNone(self.gallery.view(legacy)["group"]["next_at"], "a converted config without a sibling keeps its schedule")
        self.gallery.configure(legacy, {"enabled": False})
        self.assertEqual(self.gallery.work(1, old_work["id"])["reasoning_effort"], "low")
        self.assertEqual(self.gallery.log(failures=False)["items"][0]["reasoning_effort"], "low")
        self.assertEqual(self.gallery.comparison()["round"]["items"][0]["reasoning_effort"], "none")
        self.assertEqual(effective_config({"reasoning_effort": "none"}), {"reasoning_effort": "default"})
        self.assertEqual(effective_config({"reasoning_effort": "high"}), {"reasoning_effort": "high"})
        self.assertEqual(effective_config({}), {})
        # A manual run builds the request from the converted config and omits the effort field.
        sent = []

        def handler(request):
            sent.append((request.url.path, json.loads(request.content)))
            if request.url.path.endswith("responses"):
                return httpx.Response(200, json={"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "<p>完成</p>"}]}]})
            return httpx.Response(200, json={"choices": [{"message": {"content": "<div>完成</div>"}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        async def generate(job):
            self.calls.append(job)
            return await generate_artwork(SimpleNamespace(sub2api_url="https://sub2api.example.test"), SimpleNamespace(**(job | {"api_key": "ordinary-secret-key"})), client)

        self.gallery.generate = generate
        try:
            # Both protocols omit the effort field for the converted default. Another interface
            # is a changed setup, previewed successfully before its timer runs again.
            for api_format in ("chat", "responses"):
                self.qualified_save(legacy, api_format=api_format)
                work = await self.complete(legacy)
                self.assertEqual((work["status"], work["reasoning_effort"]), ("success", "default"))
                path, body = sent[-1]
                self.assertEqual(path, "/v1/responses" if api_format == "responses" else "/v1/chat/completions")
                for field in ("reasoning_effort", "reasoning", "thinking"):
                    self.assertNotIn(field, body)
            # The scheduled start and the round preflight use the converted config as well.
            self.gallery.configure(legacy, {"enabled": True, "interval_minutes": 5})
            self.store.set_setting("modules", {"benchmark": True})
            self.clock.advance(minutes=5)
            before = len(self.calls)
            await self.gallery.tick()
            await self.settle()
            self.assertEqual(len(self.calls), before + 1, "the converted config keeps its schedule")
            self.assertEqual(self.calls[-1]["reasoning_effort"], "default")
            self.gallery.configure(legacy, {"enabled": False})
            self.configure(2, api_format="responses")
            self.gallery.configure_comparison({"config_ids": [legacy, self.fixture_configs[2]]})
            await self.gallery.start_comparison()
            await self.settle()
            self.assertEqual([job["reasoning_effort"] for job in self.calls[-2:]], ["default", "default"])
            item = self.gallery.comparison()["round"]["items"][0]
            self.assertEqual((item["reasoning_effort"], item["status"], item["work"]["reasoning_effort"]), ("default", "success", "default"))
            snapshot = json.loads(self.store._db.execute("SELECT items FROM gallery_rounds ORDER BY id DESC LIMIT 1").fetchone()[0])[0]
            self.assertEqual(snapshot["config"]["reasoning_effort"], "default")
            self.assertNotIn("none", json.dumps(snapshot))
        finally:
            await client.aclose()
        # The stored marker stays until an administrator saves a level; none is ever accepted again.
        self.assertEqual(self.stored_effort(legacy), "none")
        with self.assertRaises(GalleryError):
            self.gallery.configure(legacy, {"reasoning_effort": "none"})
        self.assertEqual(self.stored_effort(legacy), "none")
        self.gallery.configure(legacy, {"reasoning_effort": "medium"})
        self.assertEqual(self.stored_effort(legacy), "medium")

    async def test_converted_legacy_none_that_equals_a_sibling_is_blocked_and_never_billed_twice(self):
        base = {"model": "M", "key_id": 7, "api_format": "chat"}
        legacy = self.gallery.create(80, base | {"name": "legacy", "reasoning_effort": "minimal", "interval_minutes": 7})["group"]["config_id"]
        sibling = self.gallery.create(80, base | {"name": "sibling", "reasoning_effort": "default", "interval_minutes": 5})["group"]["config_id"]
        self.assertEqual([group["conflicts"] for group in self.gallery.groups()], [[], []])
        # A pair only an older release could have saved: ``none`` beside ``default`` on one setup.
        self.legacy_none(legacy)
        self.saved_by_older_release(sibling, "default")
        for config_id, others in ((legacy, [sibling]), (sibling, [])):
            self.assertEqual(self.gallery.view(config_id)["group"]["conflicts"], others)
            self.assertEqual(next(group for group in self.gallery.groups() if group["config_id"] == config_id)["conflicts"], others)
        # Both configs and their history stay, both report the converted level.
        self.assertEqual(len(self.gallery.groups()), 2)
        self.assertEqual({self.gallery.view(config_id)["group"]["reasoning_effort"] for config_id in (legacy, sibling)}, {"default"})
        self.gallery.configure(legacy, {"enabled": True})
        self.gallery.configure(sibling, {"enabled": True})
        self.assertIsNone(self.gallery.view(legacy)["group"]["next_at"], "a blocked config advertises no upcoming run")
        self.assertIsNotNone(self.gallery.view(sibling)["group"]["next_at"])
        # A manual start is refused with a fixed message; nothing is requested or recorded.
        with self.assertRaises(GalleryError) as blocked:
            await self.gallery.start(legacy)
        self.assertEqual((blocked.exception.status, str(blocked.exception)), (409, CONFLICT.format(others=f"#{sibling}")))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.gallery.view(legacy)["works"], [])
        self.assertEqual(self.gallery.view(legacy)["stats"], {"success_24h": 0, "failed_24h": 0, "total": 0})
        # The sibling it equals is not affected.
        await self.gallery.start(sibling)
        await self.settle()
        self.assertEqual([job["config_id"] for job in self.calls], [sibling])
        # The scheduler re-arms the blocked config like a comparison member and starts only the sibling.
        self.store.set_setting("modules", {"benchmark": True})
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        await self.settle()
        self.assertEqual([job["config_id"] for job in self.calls], [sibling, sibling])
        deadlines = dict(self.store._db.execute("SELECT config_id,next_at FROM gallery_jobs").fetchall())
        self.assertLess(deadlines[legacy], deadlines[sibling], "the blocked deadline would be the earliest if it were advertised")
        feed = self.gallery.feed()
        self.assertEqual(feed["next_at"], datetime.fromtimestamp(deadlines[sibling], timezone.utc).isoformat())
        self.assertTrue(all(item["config_id"] == sibling for item in feed["items"]))
        # A round containing the blocked config is refused before anything is written.
        self.gallery.configure_comparison({"config_ids": [legacy, sibling], "prompt": "同一道题"})
        with self.assertRaises(GalleryError) as round_blocked:
            await self.gallery.start_comparison()
        self.assertEqual((round_blocked.exception.status, str(round_blocked.exception)), (409, ROUND_CONFLICT.format(config=f"#{legacy}")))
        self.assertIsNone(self.gallery.comparison()["round"])
        self.assertEqual([group["running"] for group in self.gallery.groups()], [False, False])
        # Enabling its timer is refused; saving it paused, pausing, renaming and deleting still work.
        with self.assertRaises(GalleryError) as enabled:
            self.gallery.configure_comparison({"enabled": True})
        self.assertEqual((enabled.exception.status, str(enabled.exception)), (409, ROUND_CONFLICT.format(config=f"#{legacy}")))
        self.gallery.configure_comparison({"enabled": False})
        self.gallery.configure(legacy, {"enabled": False})
        self.assertFalse(self.gallery.view(legacy)["group"]["enabled"])
        self.gallery.configure(legacy, {"name": "renamed", "enabled": True})
        self.assertEqual((self.gallery.view(legacy)["group"]["name"], self.stored_effort(legacy)), ("renamed", "none"))
        # A timer enabled before the conversion never requests the round either.
        with self.store._lock, self.store._db:
            row = self.store._db.execute("SELECT config FROM gallery_comparison WHERE id=1").fetchone()
            self.store._db.execute("UPDATE gallery_comparison SET config=?,next_at=? WHERE id=1", (json.dumps(json.loads(row[0]) | {"enabled": True}), self.clock.now.timestamp()))
        await self.gallery.tick()
        self.assertIsNone(self.gallery.comparison()["round"])
        self.assertTrue(self.gallery.comparison()["config"]["enabled"], "the saved setting is left for the administrator to fix")
        self.assertGreater(self.store._db.execute("SELECT next_at FROM gallery_comparison WHERE id=1").fetchone()[0], self.clock.now.timestamp())
        self.assertEqual(len(self.calls), 2)
        # The feed advertises no deadline for a round that will be refused.
        with self.store._lock, self.store._db:
            self.store._db.execute("UPDATE gallery_comparison SET next_at=? WHERE id=1", ((self.clock.now + timedelta(minutes=3)).timestamp(),))
        self.assertIsNone(self.gallery.feed()["next_at"])
        # Every read path agrees: the saved switch stays on, but a refused round shows no next run.
        shared_view = self.gallery.comparison()
        self.assertEqual((shared_view["config"]["enabled"], shared_view["config"]["next_at"], shared_view["config"]["conflicts"]), (True, None, [legacy]))
        for config_id in (legacy, sibling):
            self.assertIsNone(self.gallery.view(config_id)["group"]["comparison_next_at"])
        self.assertTrue(all(group["comparison_next_at"] is None for group in self.gallery.groups()))
        # Saving the converted level again, or adding a config equal to it, stays a duplicate.
        for operation in (lambda: self.gallery.configure(legacy, {"reasoning_effort": "default"}),
                          lambda: self.gallery.create(80, base | {"name": "third"})):
            with self.assertRaises(GalleryError) as duplicate:
                operation()
            self.assertEqual(duplicate.exception.status, 409)
        self.assertEqual(len(self.gallery.groups()), 2)
        # Choosing another level, previewed successfully beforehand, restores the config and the round.
        self.qualified_save(legacy, reasoning_effort="low")
        self.assertEqual((self.gallery.view(legacy)["group"]["conflicts"], self.stored_effort(legacy)), ([], "low"))
        await self.gallery.start_comparison()
        await self.settle()
        self.assertEqual([(job["config_id"], job["reasoning_effort"]) for job in self.calls[-2:]], [(legacy, "low"), (sibling, "default")])
        self.assertEqual(self.gallery.comparison()["round"]["status"], "success")
        # Once the participants no longer conflict, the shared deadline is advertised again.
        shared_deadline = self.store._db.execute("SELECT next_at FROM gallery_comparison WHERE id=1").fetchone()[0]
        self.assertEqual(self.gallery.feed()["next_at"], datetime.fromtimestamp(shared_deadline, timezone.utc).isoformat())
        recovered = self.gallery.comparison()["config"]
        self.assertEqual((recovered["conflicts"], recovered["next_at"]), ([], datetime.fromtimestamp(shared_deadline, timezone.utc).isoformat()))
        self.assertIsNotNone(self.gallery.view(sibling)["group"]["comparison_next_at"])

    async def test_blocked_legacy_config_recovers_when_the_sibling_changes_or_is_deleted(self):
        base = {"model": "M", "key_id": 7, "api_format": "chat"}
        legacy = self.gallery.create(80, base | {"name": "legacy", "reasoning_effort": "minimal"})["group"]["config_id"]
        sibling = self.gallery.create(80, base | {"name": "sibling"})["group"]["config_id"]
        self.legacy_none(legacy)
        self.assertEqual(self.gallery.view(legacy)["group"]["conflicts"], [sibling])
        self.gallery.configure(sibling, {"reasoning_effort": "high"})
        self.assertEqual(self.gallery.view(legacy)["group"]["conflicts"], [])
        await self.complete(legacy)
        self.assertEqual(self.calls[-1]["reasoning_effort"], "default")
        # A new collision cannot be made after the conversion: an edit back to the converted setup is a duplicate.
        with self.assertRaises(GalleryError) as duplicate:
            self.gallery.configure(sibling, {"reasoning_effort": "default"})
        self.assertEqual(duplicate.exception.status, 409)
        self.assertEqual(self.stored_effort(sibling), "high")
        self.gallery.configure(sibling, {"key_id": 8})
        self.gallery.delete(sibling)
        self.assertEqual(self.gallery.view(legacy)["group"]["conflicts"], [])
        # Configs in other groups never count as siblings.
        other = self.gallery.create(81, base | {"name": "other group"})["group"]["config_id"]
        self.assertEqual(self.gallery.view(other)["group"]["conflicts"], [])
        # Two configs that were never converted are ordinary duplicates and cannot be created at all.
        with self.assertRaises(GalleryError) as duplicate:
            self.gallery.create(81, base | {"name": "same"})
        self.assertEqual(duplicate.exception.status, 409)
        self.assertEqual([group["conflicts"] for group in self.gallery.groups()], [[], []])

    async def test_glm_length_cutoff_is_classified_from_one_request_and_never_retried(self):
        # Offline stand-in for the reported glm-5.4 run on Chat Completions: the gateway answers
        # finish_reason=length without displayable artwork. Usage and reasoning text prove nothing
        # about how many tokens were really spent, so none of it may reach the durable record.
        self.configure(model="glm-5.4", reasoning_effort="high")
        glm = {"choices": [{"message": {"role": "assistant", "content": [{"type": "text", "text": ""}],
                                        "reasoning_content": "private chain of thought"}, "finish_reason": "length"}],
               "id": "chatcmpl-glm-fixture", "created": 1793692629,
               "usage": {"prompt_tokens": 4211, "completion_tokens": 8192, "total_tokens": 12403, "prompt_tokens_details": None}}
        shape = "chat items=message parts=text thought=0 status=length reason=-"
        variants = [(glm, "output_truncated"),
                    ({"choices": [{"message": {"content": " "}, "finish_reason": "length"}]}, "output_truncated"),
                    ({"choices": [{"message": {"content": [{"type": "text", "text": "```html\n<div><span>画到一半", "thought": False}]}, "finish_reason": "length"}]}, "artwork_incomplete")]
        sent = []

        def handler(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json=variants[len(sent) - 1][0])

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        async def generate(job):
            self.calls.append(job)
            return await generate_artwork(SimpleNamespace(sub2api_url="https://sub2api.example.test"), SimpleNamespace(**(job | {"api_key": "ordinary-secret-key"})), client)

        self.gallery.generate = generate
        try:
            for payload, code in variants:
                with self.subTest(code=code):
                    before = len(sent)
                    work = await self.complete()
                    self.assertEqual(len(sent) - before, 1, "exactly one paid request per run")
                    self.assertEqual(work["status"], "failed")
                    self.assertEqual(work["error"], FAILURE_MESSAGES[code])
                    self.assertIn("不会自动重试", work["error"])
                    self.assertIsNone(work["summary"], "a 200 response carries no gateway error to summarize")
                    self.assertEqual(work["diagnostic"], shape)
                    row = self.gallery.log(failures=True)["items"][0]
                    self.assertEqual((row["id"], row["status"], row["reasoning_effort"], row["model"]), (work["id"], "failed", "high", "glm-5.4"))
                    self.assertEqual((row["error"], row["diagnostic"], row["summary"]), (FAILURE_MESSAGES[code], shape, None))
                    for forbidden in ("8192", "12403", "4211", "private chain", "画到一半", "chatcmpl-glm-fixture", "sub2api.example.test"):
                        self.assertNotIn(forbidden, json.dumps(self.gallery.log(failures=False)) + json.dumps(self.gallery.view(1)) + json.dumps(self.gallery.groups()))
                    # The request is unchanged: the configured level, the same output limit, no retry.
                    body = sent[-1]
                    self.assertEqual(body["reasoning_effort"], "high")
                    self.assertNotIn("max_tokens", body, "new configurations defer to the gateway unless a budget is set")
                    self.assertEqual((body["model"], body["stream"]), ("glm-5.4", False))
                    self.assertEqual(len(self.calls), before + 1)
            # No automatic retry: the scheduler does not start it again before its own interval.
            self.configure(1, enabled=True, interval_minutes=5)
            self.store.set_setting("modules", {"benchmark": True})
            await self.gallery.tick()
            self.assertEqual(len(sent), len(variants))
            self.assertEqual(self.gallery.view(1)["group"]["last_error"], FAILURE_MESSAGES["artwork_incomplete"])
            self.assertEqual(self.gallery.view(1)["stats"], {"success_24h": 0, "failed_24h": 3, "total": 0})
        finally:
            await client.aclose()

    async def test_old_database_defaults_effort_without_replaying_or_changing_schedule(self):
        self.configure(enabled=True)
        self.configure(2)
        self.gallery.configure_comparison({"config_ids": [1, 2]})
        await self.gallery.start_comparison()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        old_work = self.gallery.view(1)["works"][0]
        deadline = self.store._db.execute("SELECT next_at FROM gallery_jobs WHERE group_id=1").fetchone()[0]
        await self.gallery.close()
        with self.store._lock, self.store._db:
            self.store._db.execute("ALTER TABLE gallery_runs DROP COLUMN reasoning_effort")
            for row in self.store._db.execute("SELECT group_id,config FROM gallery_jobs").fetchall():
                cfg = json.loads(row["config"])
                cfg.pop("reasoning_effort")
                self.store._db.execute("UPDATE gallery_jobs SET config=? WHERE group_id=?", (json.dumps(cfg), row["group_id"]))
            row = self.store._db.execute("SELECT items FROM gallery_rounds").fetchone()
            items = json.loads(row[0])
            for item in items:
                item.pop("reasoning_effort")
                item["config"].pop("reasoning_effort")
            self.store._db.execute("UPDATE gallery_rounds SET items=?", (json.dumps(items),))
        self.gallery = Gallery(self.store, self.generate, clock=self.clock)
        self.assertEqual(self.gallery.view(1)["group"]["reasoning_effort"], "default")
        self.assertEqual(self.gallery.work(1, old_work["id"])["reasoning_effort"], "default")
        self.assertTrue(all(item["reasoning_effort"] == "default" for item in self.gallery.comparison()["round"]["items"]))
        self.assertEqual(self.store._db.execute("SELECT next_at FROM gallery_jobs WHERE group_id=1").fetchone()[0], deadline)
        self.assertEqual(len(self.calls), 2)

    async def test_only_fixed_effort_rejection_is_public_and_round_continues(self):
        self.configure(reasoning_effort="high")
        self.configure(2, reasoning_effort="default")
        self.gallery.configure_comparison({"config_ids": [1, 2]})

        async def generate(job):
            self.calls.append(job)
            if job["group_id"] == 1:
                raise UnsupportedReasoningEffort()
            raise GalleryGenerationError("secret model key from an arbitrary error")

        self.gallery.generate = generate
        await self.gallery.start_comparison()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        first, second = self.gallery.comparison()["round"]["items"]
        self.assertEqual(first["work"]["error"], str(UnsupportedReasoningEffort()))
        self.assertEqual(second["work"]["error"], FAILED)
        self.assertNotIn("secret model key", json.dumps(self.gallery.comparison()))
        self.assertEqual(len(self.calls), 2)

    async def test_comparison_failure_continues_next_and_all_failures_are_visible(self):
        self.configure()
        self.configure(2)
        self.configure(3)
        self.gallery.configure_comparison({"config_ids": [1, 2, 3], "prompt": "共同题目"})

        async def generate(job):
            self.calls.append(job)
            if job["group_id"] != 2:
                raise RuntimeError("secret upstream details")
            return self.result

        self.gallery.generate = generate
        await self.gallery.start_comparison()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        current = self.gallery.comparison()
        self.assertEqual(current["round"]["status"], "partial")
        self.assertEqual([item["status"] for item in current["round"]["items"]], ["failed", "success", "failed"])
        self.assertEqual([job["group_id"] for job in self.calls], [1, 2, 3])
        self.assertNotIn("secret upstream", json.dumps(current))
        self.assertEqual(self.gallery.view(1)["stats"]["failed_24h"], 1)
        self.result = {"kind": "text", "content": ""}
        self.gallery.generate = self.generate
        await self.gallery.start_comparison()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual(self.gallery.comparison()["round"]["status"], "failed")

    async def test_comparison_has_one_global_slot_and_no_overlapping_manual_work(self):
        for group_id in (1, 2, 3):
            self.configure(group_id)
        self.gallery.configure_comparison({"config_ids": [1, 2]})
        entered, release = asyncio.Event(), asyncio.Event()
        active = maximum = 0

        async def generate(job):
            nonlocal active, maximum
            self.calls.append(job)
            active += 1
            maximum = max(maximum, active)
            entered.set()
            await release.wait()
            active -= 1
            return self.result

        self.gallery.generate = generate
        await self.gallery.start_comparison()
        await entered.wait()
        for operation in (self.gallery.start_comparison(), self.gallery.start(3)):
            with self.assertRaises(GalleryError) as busy:
                await operation
            self.assertEqual(busy.exception.status, 409)
        release.set()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual((maximum, len(self.calls)), (1, 2))
        await self.complete(3)
        self.assertEqual(len(self.calls), 3)

    async def test_shared_timer_is_prioritized_and_member_timers_never_double_bill(self):
        for group_id in (1, 2, 3):
            self.configure(group_id, enabled=True, interval_minutes=5)
        self.store.set_setting("modules", {"benchmark": True})
        self.gallery.configure_comparison({"config_ids": [1, 2], "prompt": "定时统一题目", "enabled": True, "interval_minutes": 5})
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual([job["group_id"] for job in self.calls], [1, 2])
        self.assertEqual({job["prompt"] for job in self.calls}, {"定时统一题目"})
        await self.gallery.tick()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual([job["group_id"] for job in self.calls], [1, 2, 3])
        for _ in range(3):
            await self.gallery.tick()
        self.assertEqual(len(self.calls), 3)
        self.gallery.pause_comparison()
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual([job["group_id"] for job in self.calls[-1:]], [3])

    async def test_comparison_timer_requires_module_and_skips_offline_periods(self):
        self.configure()
        self.configure(2)
        self.gallery.configure_comparison({"config_ids": [1, 2], "enabled": True, "interval_minutes": 5})
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        self.assertEqual(self.calls, [])
        self.store.set_setting("modules", {"benchmark": True})
        self.clock.advance(hours=3)
        await self.gallery.tick()
        self.assertEqual(self.calls, [])
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual(len(self.calls), 2)

    async def test_leaving_comparison_rearms_individual_timer_and_latest_round_only(self):
        for group_id in (1, 2, 3):
            self.configure(group_id, enabled=True, interval_minutes=5)
        self.gallery.configure_comparison({"config_ids": [1, 2]})
        first = await self.gallery.start_comparison()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.clock.advance(minutes=2)
        self.gallery.configure_comparison({"config_ids": [2, 3]})
        group = self.gallery.view(1)["group"]
        self.assertFalse(group["comparison_member"])
        self.assertEqual(group["next_at"], (self.clock.now + timedelta(minutes=5)).isoformat())
        second = await self.gallery.start_comparison()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertGreater(second["round"]["id"], first["round"]["id"])
        self.assertEqual(self.store._db.execute("SELECT COUNT(*) FROM gallery_rounds").fetchone()[0], 1)
        self.assertEqual(self.gallery.view(1)["works"][0]["round_id"], first["round"]["id"])

    async def test_stop_comparison_preserves_finished_work_and_waits_for_resistant_worker(self):
        for cid in (1, 2, 3):
            self.configure(cid)
        self.gallery.configure_comparison({"config_ids": [1, 2, 3], "enabled": True, "interval_minutes": 5})
        self.store.set_setting("modules", {"benchmark": True})
        entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def generate(job):
            self.calls.append(job)
            if job["config_id"] == 2:
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cleaning.set()
                    await release.wait()  # Simulate an adapter returning a result after cancellation.
            return self.result

        self.gallery.generate = generate
        rid = (await self.gallery.start_comparison())["round"]["id"]
        await asyncio.wait_for(entered.wait(), 1)
        stop = asyncio.create_task(self.gallery.stop_comparison(rid))
        try:
            await asyncio.wait_for(cleaning.wait(), 1)
            self.assertFalse(stop.done())
            self.assertTrue(self.gallery.comparison()["config"]["running"])
            with self.assertRaises(GalleryError):
                self.gallery.configure_comparison({"prompt": "too soon"})
            self.clock.advance(minutes=6)  # The original next window expires during teardown.
            await self.gallery.tick()
            stop.cancel()  # A lost HTTP caller does not abandon or interrupt cleanup.
            with self.assertRaises(asyncio.CancelledError):
                await stop
            retry = asyncio.create_task(self.gallery.stop_comparison(rid))
            await asyncio.sleep(0)
            self.assertFalse(retry.done())
        finally:
            release.set()
        stopped = await asyncio.wait_for(retry, 1)
        self.assertEqual(stopped["round"]["status"], "interrupted")
        first, second, third = stopped["round"]["items"]
        self.assertEqual([item["status"] for item in (first, second, third)], ["success", "interrupted", "interrupted"])
        self.assertEqual(first["work"]["preview"], self.result["content"])
        interrupted = self.gallery.work(2, second["work"]["id"])
        self.assertEqual((interrupted["status"], interrupted["error"], interrupted["content"]), ("failed", INTERRUPTED, None))
        self.assertNotIn("work", third)
        self.assertEqual([self.gallery.view(cid)["stats"]["failed_24h"] for cid in (1, 2, 3)], [0, 1, 0])
        self.assertFalse(stopped["config"]["running"])
        self.assertTrue(stopped["config"]["enabled"])
        self.assertEqual(stopped["config"]["next_at"], (self.clock.now + timedelta(minutes=5)).isoformat())
        self.clock.advance(minutes=1)
        self.assertEqual(await self.gallery.stop_comparison(rid), stopped)
        await self.gallery.tick()
        self.assertEqual([job["config_id"] for job in self.calls], [1, 2])
        self.assertFalse(self.gallery._tasks)
        edited = self.gallery.configure_comparison({"prompt": "下一轮改用这个题目"})
        self.assertEqual(edited["config"]["prompt"], "下一轮改用这个题目")
        self.clock.advance(minutes=5)
        self.gallery.generate = self.generate
        await self.gallery.tick()
        await self.settle()
        self.assertEqual([job["prompt"] for job in self.calls[2:]], [edited["config"]["prompt"]] * 3)

    async def test_stop_before_worker_entry_and_stale_stop_never_cancel_other_work(self):
        for cid in (1, 2, 3):
            self.configure(cid)
        self.gallery.configure_comparison({"config_ids": [1, 2]})
        rid = (await self.gallery.start_comparison())["round"]["id"]
        initial = await self.gallery.stop_comparison(rid)
        self.assertEqual([item["status"] for item in initial["round"]["items"]], ["interrupted"] * 2)
        self.assertFalse(self.calls)
        solo = await self.gallery.start(3)
        self.assertEqual(await self.gallery.stop_comparison(rid), initial)
        await self.settle()
        self.assertEqual(self.gallery.work(3, solo["id"])["status"], "success")
        next_round = await self.gallery.start_comparison()
        self.assertGreater(next_round["round"]["id"], rid)
        with self.assertRaises(GalleryError) as stale:
            await self.gallery.stop_comparison(rid)
        self.assertEqual(stale.exception.status, 409)
        await self.settle()
        self.assertEqual(self.gallery.comparison()["round"]["status"], "success")
        self.assertEqual([job["config_id"] for job in self.calls], [3, 1, 2])

    async def test_comparison_shutdown_interrupts_pending_and_running_without_next_charge(self):
        self.configure()
        self.configure(2)
        self.gallery.configure_comparison({"config_ids": [1, 2]})
        entered = asyncio.Event()

        async def blocked(job):
            self.calls.append(job)
            entered.set()
            await asyncio.Event().wait()

        self.gallery.generate = blocked
        await self.gallery.start_comparison()
        await entered.wait()
        await self.gallery.close()
        current = self.gallery.comparison()
        self.assertEqual(current["round"]["status"], "interrupted")
        self.assertEqual([item["status"] for item in current["round"]["items"]], ["interrupted", "interrupted"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.gallery.view(1)["stats"]["failed_24h"], 1)
        self.assertEqual(self.gallery.view(2)["stats"]["failed_24h"], 0)

    async def test_comparison_recovery_preserves_success_and_never_resumes_queued_work(self):
        for group_id in (1, 2, 3):
            self.configure(group_id)
        self.gallery.configure_comparison({"config_ids": [1, 2, 3], "prompt": "已冻结的题目", "enabled": True})
        initial = await self.gallery.start_comparison()
        task = self.gallery._tasks["comparison"]
        # A process crash, unlike a stop, does not run the worker completion callback.
        with patch.object(self.gallery, "_comparison_done"):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.gallery._tasks.clear()
        with self.store._lock, self.store._db:
            row = self.store._db.execute("SELECT * FROM gallery_rounds").fetchone()
            items = json.loads(row["items"])
            first_cfg = items[0]["config"] | {"prompt": row["prompt"]}
            first_id = self.gallery._begin_work(1, first_cfg, self.clock.now, row["id"])
            self.gallery._finish(1, first_id, self.clock.now, status="success", result=self.result)
            items[0].update(status="running", work_id=first_id)  # Crash after success, before progress update.
            second_cfg = items[1]["config"] | {"prompt": row["prompt"]}
            second_id = self.gallery._begin_work(2, second_cfg, self.clock.now, row["id"])
            items[1].update(status="running", work_id=second_id)
            self.store._db.execute("UPDATE gallery_rounds SET items=?", (json.dumps(items),))
        recovered = Gallery(self.store, self.generate, clock=self.clock)
        current = recovered.comparison()
        self.assertEqual(current["round"]["id"], initial["round"]["id"])
        self.assertEqual(current["round"]["status"], "interrupted")
        self.assertEqual([item["status"] for item in current["round"]["items"]], ["success", "interrupted", "interrupted"])
        self.assertEqual(recovered.work(2, second_id)["error"], INTERRUPTED)
        self.assertEqual(self.calls, [])
        self.store.set_setting("modules", {"benchmark": True})
        await recovered.tick()
        self.assertEqual(self.calls, [])
        await recovered.close()

    async def test_feed_history_keeps_same_model_only_and_zero_score_is_failed(self):
        self.configure(1, model="model-old")
        await self.complete(1)
        self.clock.advance(minutes=5)
        self.configure(1, model="model-new")
        await self.complete(1)
        self.clock.advance(minutes=5)
        await self.complete(1)
        self.store.record_benchmark_run(1, "model-new", "chat", 5, 5, 5, 0, 200, "ok", created_at="2026-11-20T01:00:00+00:00")
        self.store.record_benchmark_run(1, "model-new", "chat", 0, 5, 5, 0, 210, "ok", created_at="2026-11-20T02:00:00+00:00")
        feed = self.gallery.feed()
        self.assertEqual(len(feed["items"]), 1)
        item = feed["items"][0]
        self.assertEqual(item["model"], "model-new")
        self.assertEqual(len(item["history"]), 1)
        self.assertTrue(all(work["model"] == "model-new" for work in item["history"]))
        self.assertNotIn("benchmark", item)

    async def test_comparison_intent_commits_before_each_callback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "gallery.db")
            store = Store(path)
            observed = []

            async def generate(job):
                other = Store(path)
                round_row = other._db.execute("SELECT * FROM gallery_rounds WHERE id=?", (job["round_id"],)).fetchone()
                work_row = other._db.execute("SELECT * FROM gallery_runs WHERE id=?", (job["work_id"],)).fetchone()
                item = next(item for item in json.loads(round_row["items"]) if item["group_id"] == job["group_id"])
                observed.append((item["status"], item["work_id"], work_row["status"]))
                other.close()
                return self.result

            gallery = Gallery(store, generate, clock=self.clock)
            for group_id in (1, 2):  # Each configuration qualified before joining the round.
                data = {"model": "m", "key_id": group_id}
                record_fixture_pass(gallery, group_id, gallery._config(group_id, data))
                gallery.create(group_id, data)
            gallery.configure_comparison({"config_ids": [1, 2]})
            await gallery.start_comparison()
            await asyncio.gather(*list(gallery._tasks.values()))
            self.assertEqual([(status, work_status) for status, _, work_status in observed], [("running", "running"), ("running", "running")])
            self.assertEqual(len({work_id for _, work_id, _ in observed}), 2)
            await gallery.close()
            store.close()

    async def test_comparison_deadline_stays_anchored_to_start_and_clear_releases_members(self):
        self.configure(enabled=True, interval_minutes=5)
        self.configure(2, enabled=True, interval_minutes=5)
        self.gallery.configure_comparison({"config_ids": [1, 2], "enabled": True, "interval_minutes": 30})

        async def generate(job):
            self.calls.append(job)
            self.clock.advance(minutes=1)
            return self.result

        self.gallery.generate = generate
        initial = await self.gallery.start_comparison()
        deadline = initial["config"]["next_at"]
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertEqual(self.gallery.comparison()["config"]["next_at"], deadline)
        group = self.gallery.view(1)["group"]
        self.assertTrue(group["comparison_enabled"])
        self.assertEqual(group["comparison_next_at"], deadline)
        cleared = self.gallery.clear_comparison()
        self.assertIsNone(cleared["config"])
        self.assertEqual(cleared["round"]["status"], "success")
        for group_id in (1, 2):
            group = self.gallery.view(group_id)["group"]
            self.assertFalse(group["comparison_member"])
            self.assertEqual(group["next_at"], (self.clock.now + timedelta(minutes=5)).isoformat())
            self.assertEqual(len(self.gallery.view(group_id)["works"]), 1)

    async def test_clearing_comparison_during_round_preserves_snapshot_and_finishes(self):
        self.configure()
        self.configure(2)
        self.gallery.configure_comparison({"config_ids": [1, 2], "prompt": "清除前的题目"})
        entered, release = asyncio.Event(), asyncio.Event()

        async def generate(job):
            self.calls.append(job)
            if job["group_id"] == 1:
                entered.set()
                await release.wait()
            return self.result

        self.gallery.generate = generate
        await self.gallery.start_comparison()
        await entered.wait()
        self.gallery.clear_comparison()
        release.set()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        self.assertIsNone(self.gallery.comparison()["config"])
        self.assertEqual(self.gallery.comparison()["round"]["status"], "success")
        self.assertEqual([job["prompt"] for job in self.calls], ["清除前的题目", "清除前的题目"])

    async def test_latest_comparison_round_is_kept_as_a_unit_during_retention(self):
        for group_id in (1, 2, 3):
            self.configure(group_id, model=f"model-{group_id}")
        self.result = {"kind": "text", "content": "x" * 150}
        previous = await self.complete(3)
        self.gallery.configure_comparison({"config_ids": [1, 2], "prompt": "p"})
        self.result = {"kind": "text", "content": "x" * 90}
        with patch("helper.gallery.MAX_HISTORY_BYTES", 280):
            await self.gallery.start_comparison()
            await asyncio.gather(*list(self.gallery._tasks.values()))
            await self.complete(3)
            current = self.gallery.comparison()
            self.assertEqual(current["round"]["status"], "success")
            self.assertTrue(all(item.get("work", {}).get("status") == "success" for item in current["round"]["items"]))
            self.assertLessEqual(self.store._db.execute("SELECT SUM(storage_bytes) FROM gallery_runs").fetchone()[0], 280)
            with self.assertRaises(GalleryError):
                self.gallery.work(3, previous["id"])
        self.gallery.clear_comparison()
        with patch("helper.gallery.MAX_WORKS_PER_CONFIG", 2):
            for _ in range(4):
                await self.complete(1)
        latest = self.gallery.comparison()["round"]["items"][0]
        self.assertEqual(latest["work"]["status"], "success")
        self.assertEqual(self.gallery.view(1)["stats"]["total"], 2)

    async def test_large_image_preview_is_omitted_without_losing_metadata_or_detail(self):
        self.configure()
        self.configure(2)
        self.result = {"kind": "image", "content": "data:image/png;base64," + "A" * (200 * 1024), "mime": "image/png"}
        self.gallery.configure_comparison({"config_ids": [1, 2]})
        await self.gallery.start_comparison()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        for item in self.gallery.comparison()["round"]["items"]:
            self.assertNotIn("preview", item["work"])
            self.assertEqual(item["work"]["content_bytes"], len(self.result["content"]))
            group_work = self.gallery.view(item["config_id"])["works"][0]
            self.assertNotIn("preview", group_work)
            self.assertEqual(group_work["content_bytes"], len(self.result["content"]))
            self.assertEqual(self.gallery.work(item["config_id"], item["work"]["id"])["content"], self.result["content"])

    async def test_summary_never_reads_run_bodies_prompts_or_diagnostics(self):
        self.configure(enabled=True)
        self.configure(2)
        self.result = {'kind': 'text', 'content': '字' * 3000}
        first = await self.complete()
        second = await self.complete()
        hidden = await self.complete(2)
        self.store.set_setting('modules', {'benchmark': True})
        reads = []
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
                if table == 'gallery_runs' and column in ('prompt', 'content', 'diagnostic'):
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.store._db.set_authorizer(authorize)
        try:
            with patch('helper.gallery.MAX_PREVIEW_BYTES', 8000):
                summary = self.gallery.feed(allowed={1}, summary=True)
                self.assertEqual(self.gallery.previews([(2, hidden['id']), (1, first['id'])], allowed={1}), [])
        finally:
            self.store._db.set_authorizer(None)
        self.assertIn(('gallery_runs', 'body_bytes'), reads)
        self.assertFalse(any(table == 'gallery_rounds' and col == 'prompt' for table, col in reads))
        item, = summary['items']
        self.assertEqual(summary['next_at'], (self.clock.now + timedelta(minutes=30)).isoformat())
        self.assertIs(item['work']['has_preview'], True)
        self.assertIs(item['history'][0]['has_preview'], False)
        self.assertEqual(item['work']['content_bytes'], 9000)
        self.assertNotIn('preview', item['work'])
        preview, = self.gallery.previews([(1, second['id']), (1, second['id'])], allowed={1})
        self.assertEqual(preview['preview'], '字' * 2000)

    async def test_feed_has_no_untested_placeholders_and_empty_acl_reads_nothing(self):
        self.assertEqual(self.gallery.feed(), {"items": [], "next_at": None})
        self.configure()
        self.assertEqual(self.gallery.feed(), {"items": [], "next_at": None})
        statements = []
        self.store._db.set_trace_callback(statements.append)
        try:
            self.assertEqual(self.gallery.feed(allowed=set()), {"items": [], "next_at": None})
        finally:
            self.store._db.set_trace_callback(None)
        self.assertEqual(statements, [])

    async def test_feed_prioritizes_latest_per_group_then_recent_history_without_duplicates(self):
        self.configure(name="First", reasoning_effort="high")
        self.configure(2, name="Second", reasoning_effort="low")
        self.configure(3, name="Untested")
        oldest = await self.complete(1)
        self.clock.advance(minutes=1)
        second = await self.complete(2)
        self.clock.advance(minutes=1)
        middle = await self.complete(1)
        self.clock.advance(minutes=1)
        newest = await self.complete(1)
        self.configure(name="Renamed first", model="next-model", reasoning_effort="minimal")
        before = self.store._db.total_changes
        feed = self.gallery.feed()
        self.assertEqual([item["work"]["id"] for item in feed["items"]], [newest["id"], second["id"]])
        self.assertEqual([w["id"] for w in feed["items"][0]["history"]], [middle["id"], oldest["id"]])
        self.assertEqual(feed["items"][1]["history"], [])
        self.assertEqual(feed["items"][0]["name"], "Renamed first")
        self.assertEqual((feed["items"][0]["model"], feed["items"][0]["reasoning_effort"]), ("example-model", "high"))
        all_ids = [item["work"]["id"] for item in feed["items"]] + [w["id"] for item in feed["items"] for w in item["history"]]
        self.assertEqual(len(set(all_ids)), 4)
        self.assertNotIn('"prompt"', json.dumps(feed))
        self.assertNotIn('"key_id"', json.dumps(feed))
        self.assertEqual(self.store._db.total_changes, before)

    async def test_feed_filters_hidden_groups_and_uses_only_visible_active_deadlines(self):
        self.configure(name="Visible", enabled=True, interval_minutes=30)
        self.configure(2, name="Hidden", model="private-hidden-model", enabled=True, interval_minutes=5)
        self.configure(3, name="Hidden second", enabled=False)
        await self.complete(1)
        await self.complete(2)
        self.store.set_setting("modules", {"benchmark": True})
        visible = self.gallery.feed(allowed={1})
        self.assertEqual([item["group_id"] for item in visible["items"]], [1])
        self.assertNotIn("private-hidden-model", json.dumps(visible))
        self.assertEqual(visible["next_at"], (self.clock.now + timedelta(minutes=30)).isoformat())
        self.assertEqual(self.gallery.feed()["next_at"], (self.clock.now + timedelta(minutes=5)).isoformat())
        self.gallery.configure_comparison({"config_ids": [2, 3], "enabled": True, "interval_minutes": 10})
        self.assertEqual(self.gallery.feed(allowed={1})["next_at"], visible["next_at"])
        self.assertEqual(self.gallery.feed(allowed={2})["next_at"], (self.clock.now + timedelta(minutes=10)).isoformat())
        self.gallery.pause_comparison()
        self.assertIsNone(self.gallery.feed(allowed={2})["next_at"], "paused comparison members must not expose a suppressed solo deadline")
        self.store.set_setting("modules", {"benchmark": False})
        self.assertIsNone(self.gallery.feed(allowed={1})["next_at"])

    async def test_portal_roster_precedes_history_budget_and_deadlines_without_changing_solo_jobs(self):
        self.store.set_setting('modules', {'benchmark': True})
        self.configure(10)
        self.configure(20)
        self.configure(30, enabled=True, interval_minutes=5)
        old, latest, hidden = await self.complete(1), await self.complete(1), await self.complete(3)
        self.gallery.configure_comparison({'config_ids': [1, 2], 'enabled': True, 'interval_minutes': 30})
        before = self.store._db.total_changes
        pairs = [(3, hidden['id']), (1, latest['id']), (1, old['id'])]
        with patch('helper.gallery.MAX_PREVIEW_BYTES', 2 * len(self.result['content'].encode())):
            self.assertFalse(self.gallery.feed(summary=True)['items'][1]['history'][0]['has_preview'])
            self.assertEqual(self.gallery.feed()['next_at'], (self.clock.now + timedelta(minutes=5)).isoformat())
            feed = self.gallery.feed(portal=True, summary=True)
            self.assertEqual(feed['next_at'], (self.clock.now + timedelta(minutes=30)).isoformat())
            item, = feed['items']
            self.assertEqual(item['config_id'], 1)
            self.assertTrue(item['history'][0]['has_preview'])
            self.assertEqual([w['id'] for w in self.gallery.previews(pairs, portal=True)], [latest['id'], old['id']])
            self.assertEqual(self.gallery.feed(portal=True, allowed={30}), {'items': [], 'next_at': None})
        self.assertEqual(self.store._db.total_changes, before)
        self.gallery.pause_comparison()
        self.assertIsNone(self.gallery.feed(portal=True)['next_at'])
        self.clock.advance(minutes=5)
        await self.gallery.tick()
        await self.settle()
        self.assertEqual([job['config_id'] for job in self.calls], [1, 1, 3, 3])
        self.assertEqual([row['config_id'] for row in self.gallery.feed(portal=True)['items']], [1])
        self.gallery.clear_comparison()
        self.assertEqual(self.gallery.feed(portal=True), self.gallery.feed())

    async def test_feed_includes_actual_shared_progress_and_failures_without_empty_jobs(self):
        for group_id in (1, 2, 3, 4):
            self.configure(group_id)
        previous = await self.complete(1)
        self.clock.advance(minutes=1)
        self.gallery.configure_comparison({"config_ids": [1, 2, 3]})
        entered, release = asyncio.Event(), asyncio.Event()

        async def generate(job):
            if job["group_id"] == 1:
                raise RuntimeError("private failure detail")
            if job["group_id"] == 2:
                entered.set()
                await release.wait()
            return self.result

        self.gallery.generate = generate
        started = await self.gallery.start_comparison()
        await entered.wait()
        feed = self.gallery.feed()
        latest = {item["group_id"]: item for item in feed["items"]}
        self.assertEqual({group_id: item["status"] for group_id, item in latest.items()}, {1: "failed", 2: "running", 3: "queued"})
        self.assertNotIn("work", latest[3])
        self.assertTrue(all(item["round_id"] == started["round"]["id"] for item in latest.values()))
        self.assertEqual([w["id"] for w in latest[1]["history"]], [previous["id"]])
        self.assertNotIn("benchmark", latest[1])
        self.assertNotIn(4, {item["group_id"] for item in feed["items"]})
        self.assertEqual([item["group_id"] for item in self.gallery.feed(allowed={3})["items"]], [3])
        release.set()
        await asyncio.gather(*list(self.gallery._tasks.values()))
        done = self.gallery.feed()
        self.assertEqual(len(done["items"]), 3)
        done_by_group = {item["group_id"]: item for item in done["items"]}
        self.assertEqual([w["id"] for w in done_by_group[1]["history"]], [previous["id"]])

    async def test_feed_is_bounded_to_four_history_per_group_and_one_global_preview_budget(self):
        self.configure(model="model-1")
        self.configure(2, model="model-2")
        for group_id in (1, 2):
            for _ in range(14):
                self.clock.advance(seconds=1)
                await self.complete(group_id)
        with patch.object(self.gallery, "_stats", side_effect=AssertionError("feed must not calculate per-group stats")), patch("helper.gallery.MAX_PREVIEW_BYTES", len(self.result["content"].encode()) * 2):
            feed = self.gallery.feed()
        self.assertEqual(len(feed["items"]), 2)
        self.assertEqual([item["group_id"] for item in feed["items"]], [2, 1])
        self.assertTrue(all(len(item["history"]) == 4 for item in feed["items"]))
        self.assertEqual([item["work"].get("preview") for item in feed["items"]], [self.result["content"], self.result["content"]])
        self.assertTrue(all(w.get("preview") is None for item in feed["items"] for w in item["history"]))

    async def test_feed_read_snapshot_stays_consistent_with_another_database_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "gallery.db")
            store = Store(path)
            gallery = Gallery(store, self.generate, clock=self.clock)
            gallery.create(1, {"model": "m", "key_id": 1})
            pending = await gallery.start(1)
            await asyncio.gather(*list(gallery._tasks.values()))
            writer = Store(path)
            original = gallery.work(1, pending["id"])["title"]
            changed = []

            def concurrent_write(statement):
                if statement.lstrip().startswith("WITH recent") and not changed:
                    with writer._lock, writer._db:
                        writer._db.execute("UPDATE gallery_runs SET title='Concurrent update' WHERE id=?", (pending["id"],))
                    changed.append(True)

            store._db.set_trace_callback(concurrent_write)
            try:
                self.assertEqual(gallery.feed()["items"][0]["work"]["title"], original)
            finally:
                store._db.set_trace_callback(None)
            self.assertEqual(changed, [True])
            self.assertEqual(gallery.work(1, pending["id"])["title"], "Concurrent update")
            await gallery.close()
            writer.close()
            store.close()


class GalleryMigrationTests(unittest.IsolatedAsyncioTestCase):
    """Build the pre-config-ID schema independently of the current DDL."""

    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.db = self.store._db
        self.clock = Clock()
        self.deadline = self.clock().timestamp() + 700
        self.cfg = {"name": "组", "model": "m", "key_id": 7, "api_format": "chat", "prompt": "p",
                    "enabled": True, "interval_minutes": 30}
        self.db.executescript('''
            CREATE TABLE gallery_jobs(group_id INTEGER PRIMARY KEY, config TEXT NOT NULL, next_at REAL NOT NULL,
                running_id INTEGER, last_error TEXT, updated_at TEXT NOT NULL);
            CREATE TABLE gallery_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL,
                title TEXT NOT NULL, model TEXT NOT NULL, prompt TEXT NOT NULL, created_at TEXT NOT NULL, finished_at TEXT,
                latency_ms INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, kind TEXT, mime TEXT, content TEXT,
                error TEXT, storage_bytes INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX gallery_group_history ON gallery_runs(group_id,id DESC);
            CREATE TABLE gallery_stats(group_id INTEGER NOT NULL,bucket INTEGER NOT NULL,counts TEXT NOT NULL,
                PRIMARY KEY(group_id,bucket));
        ''')
        with self.db:
            self.db.executemany("INSERT INTO gallery_jobs VALUES(?,?,?,NULL,NULL,?)",
                                [(gid, json.dumps(self.cfg), self.deadline, self.clock().isoformat()) for gid in (12, 27)])
            self.db.execute('''INSERT INTO gallery_runs(id,group_id,title,model,prompt,created_at,status,kind,content,storage_bytes)
                               VALUES(75,12,'title','m','p',?,'success','text','work',5)''', (self.clock().isoformat(),))
            # Pruned old IDs must not be reused either.
            self.db.execute("UPDATE sqlite_sequence SET seq=89 WHERE name='gallery_runs'")
            self.db.execute('INSERT INTO gallery_stats VALUES(12,?,?)', (int(self.clock().timestamp()), '{"0":[8,2]}'))
        self.calls = []

    async def generate(self, job):
        self.calls.append(job)
        return {"kind": "text", "content": "new"}

    def old_round(self, state):
        # A frozen member can differ from its current job configuration.
        items = [{"group_id": gid, "name": "old", "model": "old-model", "config": self.cfg | {"model": "old-model"},
                  "status": state if gid == 12 else ("queued" if state == "running" else "failed")}
                 for gid in (12, 27)]
        items[0]["work_id"] = 75
        with self.db:
            self.db.execute('ALTER TABLE gallery_runs ADD COLUMN round_id INTEGER')
            self.db.execute('UPDATE gallery_runs SET round_id=71,status=? WHERE id=75', (state,))
            if state == 'running':
                self.db.execute('UPDATE gallery_jobs SET running_id=75 WHERE group_id=12')
            self.db.execute('CREATE TABLE gallery_comparison(id INTEGER PRIMARY KEY,config TEXT NOT NULL,next_at REAL NOT NULL)')
            shared = {"enabled": True, "group_ids": [12, 27], "interval_minutes": 15, "prompt": "new prompt"}
            self.db.execute('INSERT INTO gallery_comparison VALUES(1,?,?)', (json.dumps(shared), self.deadline))
            self.db.execute('''CREATE TABLE gallery_rounds(id INTEGER PRIMARY KEY AUTOINCREMENT,prompt TEXT NOT NULL,
                               items TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,finished_at TEXT)''')
            self.db.execute("INSERT INTO gallery_rounds VALUES(71,'old prompt',?,?,?,?)",
                            (json.dumps(items), "running" if state == "running" else "partial", self.clock().isoformat(),
                             None if state == "running" else self.clock().isoformat()))
        return items

    async def test_earliest_schema_and_stats_primary_key_no_id_reuse(self):
        gallery = Gallery(self.store, self.generate, clock=self.clock)
        self.assertEqual(gallery.view(12)["stats"], {"total": 1, "success_24h": 8, "failed_24h": 2})
        self.assertEqual(gallery.view(27)["group"]["next_at"], datetime.fromtimestamp(self.deadline, timezone.utc).isoformat())
        old = gallery.work(12, 75)
        self.assertTrue(gallery.feed(allowed={12}, summary=True)['items'][0]['work']['has_preview'])
        self.assertEqual(gallery.previews([(12, 75)], allowed={12})[0]['preview'], 'work')
        self.assertEqual((old["config_id"], old["group_id"], old["content"], old["round_id"], old["diagnostic"], old["reasoning_effort"]),
                         (12, 12, "work", None, None, "default"))
        self.assertEqual([row["name"] for row in self.db.execute('PRAGMA table_info(gallery_stats)') if row["pk"]], ["config_id", "bucket"])
        # A configuration added after the migration qualifies before its timer is switched on.
        data = self.cfg | {"key_id": 9}
        record_fixture_pass(gallery, 12, gallery._config(12, data))
        sibling = gallery.create(12, data)["group"]["config_id"]
        self.assertGreater(sibling, 27)
        pending = await gallery.start(sibling)
        await asyncio.gather(*gallery._tasks.values())
        self.assertGreater(pending["id"], 89)
        self.assertEqual(gallery.view(sibling)["stats"], {"total": 1, "success_24h": 1, "failed_24h": 0})
        self.assertEqual(gallery.view(12)["stats"], {"total": 1, "success_24h": 8, "failed_24h": 2})
        await gallery.close()

    async def test_completed_round_migrates_once_preserving_frozen_items_and_schedule(self):
        items = self.old_round("success")
        expected = [item | {"config_id": item["group_id"]} for item in items]
        for _ in range(2):
            gallery = Gallery(self.store, self.generate, clock=self.clock)
            self.assertEqual(json.loads(self.db.execute('SELECT items FROM gallery_rounds').fetchone()[0]), expected)
            comparison = gallery.comparison()
            self.assertEqual(comparison["config"]["config_ids"], [12, 27])
            self.assertNotIn("group_ids", comparison["config"])
            self.assertEqual(comparison["round"]["prompt"], "old prompt")
            self.assertEqual(comparison["round"]["items"][0]["work"]["id"], 75)
            for table in ('gallery_jobs', 'gallery_comparison'):
                self.assertEqual({r[0] for r in self.db.execute(f'SELECT next_at FROM {table}')}, {self.deadline})
            await gallery.tick()
            await gallery.close()
        self.assertEqual(self.calls, [])

    async def test_migrate_running_round_interrupts_once_and_never_replays_queue(self):
        self.old_round("running")
        self.store.set_setting("modules", {"benchmark": True})
        for _ in range(2):
            gallery = Gallery(self.store, self.generate, clock=self.clock)
            state = gallery.comparison()["round"]
            self.assertEqual(state["status"], "interrupted")
            self.assertEqual([(item["config_id"], item["group_id"], item["status"]) for item in state["items"]],
                             [(12, 12, "interrupted"), (27, 27, "interrupted")])
            self.assertEqual(gallery.work(12, 75)["error"], INTERRUPTED)
            self.assertEqual(gallery.view(12)["stats"]["failed_24h"], 3)
            self.assertEqual(gallery.view(27)["stats"]["failed_24h"], 0)
            await gallery.tick()
            self.assertFalse(gallery._tasks)
            await gallery.close()
        self.assertEqual(self.calls, [])

    async def test_late_migration_failure_rolls_back_ddl_json_and_interruption_stats(self):
        self.old_round("running")
        before = list(self.db.iterdump())
        with patch.object(Gallery, '_settle_comparison', side_effect=RuntimeError('fixture failure')):
            with self.assertRaisesRegex(RuntimeError, 'fixture failure'):
                Gallery(self.store, self.generate, clock=self.clock)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(list(self.db.iterdump()), before)
        gallery = Gallery(self.store, self.generate, clock=self.clock)
        self.assertEqual(gallery.work(12, 75)["error"], INTERRUPTED)
        self.assertEqual(gallery.view(12)["stats"]["failed_24h"], 3)
        await gallery.close()
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()

"""Group gallery configuration, generation and ordinary-user access contracts."""

import asyncio
from copy import deepcopy
from dataclasses import replace
import json
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from helper.app import create_app
from helper.config import Config
from helper.gallery import DEFAULT_PROMPT
from helper.gallery_generation import FAILURE_MESSAGES, GenerationFailure, generate_artwork
from helper.store import Store
from helper.upstream import UpstreamError
try:
    from tests.test_app import FakeMailer, FakeUpstream
except ModuleNotFoundError:
    from test_app import FakeMailer, FakeUpstream


MODEL_KEY = "ordinary-model-key-server-only"
CONFIG_PROMPT = "Private configured prompt: draw a blue clock as a self-contained SVG."
COMPARISON_PROMPT = "Draw the same animated clock scene for a fair cross-model comparison."


class GalleryUpstream(FakeUpstream):
    def __init__(self):
        super().__init__()
        self.keys = [
            {"id": 31, "name": "Group three key", "group_id": 3, "group_name": "Group three"},
            {"id": 41, "name": "Group four key", "group_id": 4, "group_name": "Group four"},
        ]
        self.key_lookups = []
        self.key_options_reads = 0
        self.key_material = {31: MODEL_KEY, 41: MODEL_KEY}
        self.key_unavailable = False
        self.group_catalog_error = None
        self.key_catalog_error = None
        self.directory_groups = [
            {"id": 3, "name": "Anthropic directory", "platform": "anthropic", "status": "active", "private_internal": "not public"},
            {"id": 4, "name": "Kimi directory", "platform": "openai", "status": "active"},
            {"id": 5, "name": "GLM without model key", "platform": "openai", "status": "active"},
        ]
        self.allowed = {"user-jwt": [3], "other-user-jwt": [4]}
        self.available_calls = []

    async def benchmark_keys(self):
        self.key_options_reads += 1
        if self.key_catalog_error:
            raise self.key_catalog_error
        return deepcopy(self.keys)

    async def list_groups(self):
        if self.group_catalog_error:
            raise self.group_catalog_error
        return deepcopy(self.directory_groups)

    async def benchmark_key(self, key_id, group_id):
        self.key_lookups.append((key_id, group_id))
        if self.key_unavailable or not any(item["id"] == key_id and item["group_id"] == group_id for item in self.keys):
            raise UpstreamError("Selected model key is unavailable for this group", 403)
        return self.key_material[key_id]

    async def available_groups(self, token):
        self.available_calls.append(token)
        result = self.allowed.get(token, [])
        if isinstance(result, Exception):
            raise result
        return list(result)

    async def available_group_rows(self, token, accept_language=None):
        return [{"id": gid, "name": f"Group {gid}", "platform": "openai", "status": "active"}
                for gid in await self.available_groups(token)]


class GalleryApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Config(sub2api_url="https://sub2api.example.test", sub2api_admin_key="upstream-administrator-secret",
                             admin_token="local-gallery-administrator-token", native_ui=False,
                             public_url="https://helper.example.test", db_path=self.temp.name + "/helper.db")
        self.store = Store(self.config.db_path)
        self.upstream = GalleryUpstream()
        self.generated = []
        self.config_ids = {}  # Primary fixture config for each upstream group, assigned by POST.

        async def generate(config, selection):
            self.generated.append({"model": selection.model, "api_format": selection.api_format,
                                   "prompt": selection.prompt, "api_key": selection.api_key,
                                   "reasoning_effort": selection.reasoning_effort})
            return {"kind": "html", "content": '<svg xmlns="http://www.w3.org/2000/svg"><text>Fixture artwork</text></svg>',
                    "mime": "text/html", "latency_ms": 12}

        self.generator = AsyncMock(side_effect=generate)
        self.generator_patch = patch("helper.app.generate_artwork", new=self.generator)
        self.generator_patch.start()
        self.app = create_app(self.config, store=self.store, upstream=self.upstream, mailer=FakeMailer(), background=False)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.client.__enter__()
        self.auth = {"Authorization": "Bearer " + self.config.admin_token}
        self.store.set_setting("modules", {"benchmark": True, "pricing": False, "ranking": False})

    def tearDown(self):
        try:
            self.client.__exit__(None, None, None)
        finally:
            self.generator_patch.stop()
            self.temp.cleanup()

    @staticmethod
    def job(**changes):
        return {"name": "Group three gallery", "model": "fixture-model", "key_id": 31,
                "api_format": "chat", "interval_minutes": 30, "enabled": False} | changes

    def qualify(self, group_id, data, previous=None):
        """Seed the proof a successful test generation leaves for the setup ``data`` saves.

        These cases start from configurations that already qualified; the test-generation
        contract is exercised separately without a seeded pass. The row is keyed by the
        backend's own hash of that exact setup and read back by the real gate, never patched.
        """
        gallery = self.app.state.gallery
        setup = gallery._test_setup(group_id, gallery._config(group_id, data, previous))
        with self.store._lock, self.store._db:
            self.store._db.execute('INSERT OR REPLACE INTO gallery_test_passes(setup,tested_at) VALUES (?,?)',
                                   (setup, gallery._now().isoformat()))

    def stored_config(self, config_id):
        return json.loads(self.app.state.gallery._job(config_id)["config"])

    def create_config(self, group_id, **changes):
        body = self.job(key_id=41 if group_id == 4 else 31) | changes | {"group_id": group_id}
        # Exactly what the endpoint hands to the gallery.
        self.qualify(group_id, {key: value for key, value in body.items() if key not in ("group_id", "prompt")})
        response = self.client.post("/_helper/api/admin/gallery/configs", headers=self.auth, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(MODEL_KEY, response.text)
        return response.json()

    def configure(self, group_id=3, **changes):
        if group_id not in self.config_ids:
            view = self.create_config(group_id, **changes)
            self.config_ids[group_id] = view["group"]["config_id"]
            return view
        value = self.job(key_id=41 if group_id == 4 else 31) | changes
        # As the endpoint forwards it: no prompt, and a stored timeout kept when it is omitted.
        self.qualify(group_id, {key: item for key, item in value.items() if key != "prompt"},
                     self.stored_config(self.config_ids[group_id]))
        response = self.client.put(f"/_helper/api/admin/gallery/configs/{self.config_ids[group_id]}", headers=self.auth, json=value)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(MODEL_KEY, response.text)
        return response.json()

    def portal(self, jwt="user-jwt"):
        response = self.client.post("/_helper/api/portal/session", json={"token": jwt})
        self.assertEqual(response.status_code, 200, response.text)
        return {"X-Portal-Session": response.json()["session"]}

    def admin_view(self, group_id=3):
        response = self.client.get(f"/_helper/api/admin/gallery/configs/{self.config_ids[group_id]}", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def generate_one(self, group_id=3, *, config_id=None):
        work = self.settle_one(group_id, config_id=config_id)
        self.assertEqual(work["status"], "success", work)
        return work

    def settle_one(self, group_id=3, *, config_id=None):
        """Run once and wait for the work to settle, whatever its status."""
        cid = self.config_ids[group_id] if config_id is None else config_id
        path = f"/_helper/api/admin/gallery/configs/{cid}"
        response = self.client.post(path + "/run", headers=self.auth)
        self.assertEqual(response.status_code, 202, response.text)
        work_id = response.json()["id"]
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            work = self.client.get(f"{path}/works/{work_id}", headers=self.auth)
            self.assertEqual(work.status_code, 200, work.text)
            if work.json()["status"] != "running":
                return work.json()
            time.sleep(.01)
        self.fail("The mocked background generation did not settle within three seconds")

    def comparison(self, **changes):
        return {"config_ids": [self.config_ids.get(3, 1), self.config_ids.get(4, 2)], "prompt": COMPARISON_PROMPT, "interval_minutes": 30, "enabled": False} | changes

    def configure_comparison(self, **changes):
        self.upstream.key_material = {31: "anthropic-key-server-only", 41: "kimi-key-server-only"}
        self.configure(3, name="Anthropic gallery", model="fixture-claude", api_format="chat")
        self.configure(4, name="Kimi gallery", model="fixture-kimi", api_format="responses")
        response = self.client.put("/_helper/api/admin/gallery/comparison", headers=self.auth, json=self.comparison(**changes))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def generate_comparison(self):
        response = self.client.post("/_helper/api/admin/gallery/comparison/run", headers=self.auth)
        self.assertEqual(response.status_code, 202, response.text)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            response = self.client.get("/_helper/api/admin/gallery/comparison", headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text)
            latest = response.json().get("round")
            if latest and latest["status"] not in {"queued", "running"}:
                self.assertEqual(latest["status"], "success", response.text)
                return latest
            time.sleep(.01)
        self.fail("The mocked comparison did not finish within three seconds")

    def test_gallery_configuration_and_manual_generation_require_management_auth(self):
        self.configure()
        ordinary = self.portal()
        requests = [("POST", "/_helper/api/admin/gallery/configs", self.job(group_id=3)),
                    ("DELETE", f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}", None),
                    ("GET", "/_helper/api/admin/gallery", None), ("GET", f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}", None),
                    ("PUT", f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}", self.job()), ("POST", f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}/run", None),
                    ("POST", f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}/pause", None), ("GET", f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}/works/1", None)]
        for method, path, value in requests:
            for headers in ({}, ordinary, {"Authorization": "Bearer " + self.config.sub2api_admin_key}):
                with self.subTest(method=method, path=path, headers=list(headers)):
                    response = self.client.request(method, path, headers=headers, json=value)
                    self.assertEqual(response.status_code, 401, response.text)
        self.generator.assert_not_awaited()

    def test_targeted_stop_requires_admin_and_allows_edit_without_replacing_the_schedule(self):
        path = "/_helper/api/admin/gallery/comparison"
        self.configure_comparison(enabled=True)

        async def blocked(*args):
            await asyncio.Event().wait()

        self.generator.side_effect = blocked
        started = self.client.post(path + "/run", headers=self.auth)
        self.assertEqual(started.status_code, 202, started.text)
        rid = started.json()["round"]["id"]
        stop = f"{path}/rounds/{rid}/stop"
        for headers in ({}, self.portal()):
            self.assertEqual(self.client.post(stop, headers=headers).status_code, 401)
        self.assertEqual(self.client.post(f"{path}/rounds/{rid + 1}/stop", headers=self.auth).status_code, 409)
        self.assertEqual(self.client.get(path, headers=self.auth).json()["round"]["status"], "running")
        self.upstream.key_unavailable = True  # Stopping must not need a still-working model Key.
        stopped = self.client.post(stop, headers=self.auth)
        self.assertEqual(stopped.status_code, 200, stopped.text)
        self.assertEqual(stopped.json()["round"]["status"], "interrupted")
        self.assertTrue(stopped.json()["config"]["enabled"])
        self.assertEqual(self.client.post(stop, headers=self.auth).json(), stopped.json())
        self.upstream.key_unavailable = False
        saved = self.client.put(path, headers=self.auth, json=self.comparison(prompt="修改后的题目", enabled=True))
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["config"]["prompt"], "修改后的题目")
        self.generator.assert_awaited_once()

    def test_targeted_stop_validates_id_and_has_separate_rate_limit(self):
        path = "/_helper/api/admin/gallery/comparison/rounds/{}/stop"
        for bad in (0, -1, 2**63, "invalid"):
            self.assertEqual(self.client.post(path.format(bad), headers=self.auth).status_code, 422)
        self.configure_comparison()
        rid = self.generate_comparison()["id"]
        for _ in range(15):
            self.assertEqual(self.client.post(path.format(rid), headers=self.auth).status_code, 200)
        self.assertEqual(self.client.post(path.format(rid), headers=self.auth).status_code, 429)
        self.assertEqual(self.generate_comparison()["status"], "success")

    def test_admin_log_auth_validation_filters_and_cursor(self):
        path = '/_helper/api/admin/gallery/logs'
        for headers in ({}, self.portal()):
            self.assertEqual(self.client.get(path, headers=headers).status_code, 401)
        for query in ('limit=101', 'limit=0', 'config_id=0', 'config_id=-1', 'before_id=nope', 'before_id=0', 'before_id=-1',
                      'before_id=9223372036854775808', 'failures=nope'):
            response = self.client.get(path + '?' + query, headers=self.auth)
            self.assertEqual(response.status_code, 422, response.text)
        cid = self.configure()['group']['config_id']
        success = self.generate_one()
        self.upstream.key_unavailable = True
        failed = self.settle_one()
        page = self.client.get(path, headers=self.auth).json()
        self.assertEqual(set(page), {'items', 'timezone', 'next_before_id'})
        self.assertEqual(page['timezone'], self.config.timezone)
        self.assertIsNone(page['next_before_id'])
        self.assertEqual([w['id'] for w in page['items']], [failed['id']])
        params = {'config_id': cid, 'failures': 'false', 'limit': 1}
        page = self.client.get(path, headers=self.auth, params=params).json()
        self.assertEqual(page['next_before_id'], failed['id'])
        page = self.client.get(path, headers=self.auth, params=params | {'before_id': page['next_before_id']}).json()
        self.assertEqual([w['id'] for w in page['items']], [success['id']])
        self.assertIsNone(page['next_before_id'])
        self.assertEqual(self.client.get(path, headers=self.auth, params={'config_id': cid + 1}).json()['items'], [])

    def test_configuration_checks_owned_key_group_and_defaults_to_paused(self):
        value = self.job(prompt=CONFIG_PROMPT)  # Old clients may still submit a creative prompt.
        del value["enabled"]
        response = self.client.post("/_helper/api/admin/gallery/configs", headers=self.auth, json=value | {"group_id": 3})
        self.assertEqual(response.status_code, 200, response.text)
        self.config_ids[3] = response.json()["group"]["config_id"]
        self.assertEqual(self.upstream.key_lookups, [(31, 3)])
        view = self.admin_view()
        self.assertEqual(view["group"]["group_id"], 3)
        self.assertFalse(view["group"]["enabled"])
        self.assertEqual(view["group"]["prompt"], DEFAULT_PROMPT)
        self.assertEqual(self.configure(prompt=CONFIG_PROMPT)["group"]["prompt"], DEFAULT_PROMPT)
        self.assertEqual(view["group"]["key_id"], 31)
        response = self.client.get("/_helper/api/admin/gallery", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["groups"][0]["group_id"], 3)
        self.assertNotIn(MODEL_KEY, response.text)
        self.generator.assert_not_awaited()

    def test_unusable_or_cross_group_model_key_cannot_replace_existing_config(self):
        self.configure()
        before = self.admin_view()["group"]
        response = self.client.put(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}", headers=self.auth, json=self.job(key_id=41))
        self.assertGreaterEqual(response.status_code, 400, response.text)
        self.assertEqual(self.admin_view()["group"], before)
        self.upstream.key_unavailable = True
        response = self.client.put(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}", headers=self.auth, json=self.job(enabled=True))
        self.assertGreaterEqual(response.status_code, 400, response.text)
        self.assertEqual(self.admin_view()["group"], before)
        self.generator.assert_not_awaited()

    def test_old_numeric_gallery_routes_are_not_aliases(self):
        cid = self.configure()["group"]["config_id"]
        ordinary = self.portal()
        for numeric_id in {3, cid}:
            admin = f"/_helper/api/admin/gallery/{numeric_id}"
            portal = f"/_helper/api/portal/gallery/{numeric_id}"
            for method, path, headers in (("GET", admin, self.auth), ("PUT", admin, self.auth),
                                          ("DELETE", admin, self.auth), ("POST", admin + "/run", self.auth),
                                          ("POST", admin + "/pause", self.auth), ("GET", admin + "/works/1", self.auth),
                                          ("GET", portal, ordinary), ("GET", portal + "/works/1", ordinary)):
                with self.subTest(method=method, path=path):
                    response = self.client.request(method, path, headers=headers, json=self.job() if method == "PUT" else None)
                    self.assertEqual(response.status_code, 404, response.text)
        self.generator.assert_not_awaited()

    def test_same_group_configs_keep_separate_histories_and_delete_only_the_selected_config(self):
        first = self.create_config(3)["group"]["config_id"]
        second = self.create_config(3, reasoning_effort="high")["group"]["config_id"]
        self.assertGreater(second, first)
        ordinary = self.portal()
        portal = "/_helper/api/portal/gallery"
        admin = "/_helper/api/admin/gallery/configs"
        self.assertEqual(self.client.put(f"{admin}/{first}", headers=self.auth, json=self.job(group_id=4)).status_code, 422)
        self.assertEqual(self.client.post(admin, headers=self.auth, json=self.job(group_id=3)).status_code, 409)
        self.assertEqual(self.client.put(f"{admin}/{second}", headers=self.auth, json=self.job()).status_code, 409)
        a1 = self.generate_one(config_id=first)["id"]
        b1 = self.generate_one(config_id=second)["id"]
        a2 = self.generate_one(config_id=first)["id"]
        b2 = self.generate_one(config_id=second)["id"]
        feed = self.client.get(portal + "/feed", headers=ordinary).json()
        self.assertEqual({(item["config_id"], item["group_id"], item["work"]["id"], tuple(w["id"] for w in item["history"]))
                          for item in feed["items"]}, {(first, 3, a2, (a1,)), (second, 3, b2, (b1,))})
        for cid, ids in ((first, [a2, a1]), (second, [b2, b1])):
            view = self.client.get(f"{portal}/configs/{cid}", headers=ordinary).json()
            self.assertEqual((view["group"]["config_id"], view["group"]["group_id"], view["stats"]["total"]), (cid, 3, 2))
            self.assertEqual([(w["config_id"], w["group_id"], w["id"]) for w in view["works"]], [(cid, 3, i) for i in ids])
        self.assertEqual(self.client.get(f"{portal}/configs/{first}/works/{b2}", headers=ordinary).status_code, 404)
        comparison = "/_helper/api/admin/gallery/comparison"
        saved = self.client.put(comparison, headers=self.auth, json=self.comparison(config_ids=[first, second]))
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(self.client.delete(f"{admin}/{first}", headers=self.auth).status_code, 409)
        self.assertEqual(self.client.delete(comparison, headers=self.auth).status_code, 200)
        self.assertEqual(self.client.delete(f"{admin}/{first}", headers=self.auth).status_code, 200)
        self.assertEqual(self.client.get(f"{portal}/configs/{first}", headers=ordinary).status_code, 404)
        self.assertEqual(self.client.get(f"{portal}/configs/{second}/works/{b1}", headers=ordinary).status_code, 200)

    def test_config_id_matching_an_allowed_group_does_not_grant_access_or_leak_a_schedule(self):
        visible = self.create_config(3)["group"]["config_id"]
        other = self.create_config(4, model="other hidden model")["group"]["config_id"]
        hidden = self.create_config(4, name="hidden config", enabled=True)["group"]["config_id"]
        self.assertEqual(hidden, 3, "fixture: hidden config ID equals the viewer's authorized upstream group ID")
        also_visible = self.create_config(3, model="another visible model")["group"]["config_id"]
        self.assertEqual(also_visible, 4, "fixture: visible config ID equals the revoked upstream group ID")
        ordinary = self.portal()
        portal = "/_helper/api/portal/gallery"
        hidden_path = f"{portal}/configs/{hidden}"
        saved = self.client.put("/_helper/api/admin/gallery/comparison", headers=self.auth,
                                json=self.comparison(config_ids=[hidden, other], enabled=True))
        self.assertEqual(saved.status_code, 200, saved.text)
        latest = self.generate_comparison()
        work_id = next(item["work"]["id"] for item in latest["items"] if item["config_id"] == hidden)
        for allowed in ([3, 4], [3]):  # Same session; revoke group 4 before the next request.
            self.upstream.allowed["user-jwt"] = allowed
            listed = self.client.get(portal, headers=ordinary).json()["groups"]
            feed = self.client.get(portal + "/feed", headers=ordinary).json()
            comparison = self.client.get(portal + "/comparison", headers=ordinary).json()
            detail = self.client.get(hidden_path, headers=ordinary)
            work = self.client.get(f"{hidden_path}/works/{work_id}", headers=ordinary)
            if 4 in allowed:
                self.assertEqual({row["config_id"] for row in listed}, {other, hidden})
                self.assertIsNotNone(feed["next_at"])
                self.assertEqual(set(comparison["config"]["config_ids"]), {other, hidden})
                self.assertEqual((detail.status_code, work.status_code), (200, 200))
            else:
                self.assertEqual(listed, [], "No selected config belongs to the remaining group")
                for cid in (visible, also_visible):
                    self.assertEqual(self.client.get(f"{portal}/configs/{cid}", headers=ordinary).status_code, 404)
                self.assertEqual((feed["items"], feed["next_at"]), ([], None))
                self.assertEqual((comparison["config"], comparison["round"]), (None, None))
                missing = self.client.get(f"{portal}/configs/999", headers=ordinary)
                for response in (detail, work, missing):
                    self.assertEqual(response.status_code, 404, response.text)
                    self.assertEqual(response.json(), missing.json())

    def test_invalid_gallery_config_is_rejected_before_key_lookup(self):
        invalid = [{"name": ""}, {"model": ""}, {"key_id": 0}, {"prompt": ""}, {"prompt": "x" * 8001},
                   {"api_format": "unsupported"}, {"interval_minutes": 4}, {"interval_minutes": 1441}]
        for change in invalid:
            with self.subTest(change=change):
                response = self.client.post("/_helper/api/admin/gallery/configs", headers=self.auth, json=self.job(**change) | {"group_id": 3})
                self.assertEqual(response.status_code, 422, response.text)
        for group_id in (0, -1):
            response = self.client.post("/_helper/api/admin/gallery/configs", headers=self.auth, json=self.job() | {"group_id": group_id})
            self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.upstream.key_lookups, [])
        self.assertEqual(self.client.get("/_helper/api/admin/gallery", headers=self.auth).json()["groups"], [])

    def test_group_timeout_is_saved_cleared_and_preserved_for_old_clients_and_pause(self):
        self.configure(timeout_seconds=600)
        self.assertEqual(self.admin_view()["group"]["timeout_seconds"], 600)
        self.assertEqual(self.client.get("/_helper/api/admin/gallery", headers=self.auth).json()["default_timeout_seconds"], 240)
        self.configure()  # Older client omitted the added field.
        self.assertEqual(self.admin_view()["group"]["timeout_seconds"], 600)
        response = self.client.post(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}/pause", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["group"]["timeout_seconds"], 600)
        self.generate_one()
        self.assertEqual(self.generator.call_args.args[1].timeout_seconds, 600)
        self.configure(timeout_seconds=None)
        self.assertIsNone(self.admin_view()["group"]["timeout_seconds"])
        for invalid in (29, 901, 600.5, True, "600", "bad-secret-value"):
            with self.subTest(invalid=invalid):
                response = self.client.put(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}", headers=self.auth, json=self.job(timeout_seconds=invalid))
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("bad-secret-value", response.text)
        with self.store._db:
            self.store._db.execute("UPDATE gallery_jobs SET config=json_remove(config, '$.timeout_seconds') WHERE group_id=3")
        response = self.client.post(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}/pause", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["group"]["timeout_seconds"])

    def test_output_budget_round_trips_without_older_clients_resetting_it(self):
        self.assertIsNone(self.configure()['group']['max_output_tokens'])
        route = f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}"
        changed = self.client.put(route, headers=self.auth, json=self.job(max_output_tokens=24576))
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertTrue(changed.json()['group']['test_required'])
        saved = self.client.put(route, headers=self.auth, json=self.job(name='Old client rename'))
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['group']['max_output_tokens'], 24576)
        self.generate_one()
        self.assertEqual(self.generator.call_args.args[1].max_output_tokens, 24576)
        for invalid in (0, 393217, True, '8192', 8192.0):
            with self.subTest(invalid=invalid):
                result = self.client.put(route, headers=self.auth, json=self.job(max_output_tokens=invalid))
                self.assertEqual(result.status_code, 422, result.text)
        reset = self.client.put(route, headers=self.auth, json=self.job(max_output_tokens=None))
        self.assertEqual(reset.status_code, 200, reset.text)
        self.assertIsNone(reset.json()['group']['max_output_tokens'])
        self.assertFalse(reset.json()['group']['test_required'], 'the exact earlier qualified setup is restored')

    def test_interval_boundaries_are_supported(self):
        for interval in (5, 1440):
            with self.subTest(interval=interval):
                self.configure(interval_minutes=interval)
                self.assertEqual(self.admin_view()["group"]["interval_minutes"], interval)

    def test_manual_generation_uses_existing_group_key_and_persists_exact_executed_prompt(self):
        self.configure(api_format="responses")
        summary = self.generate_one()
        self.assertEqual(self.generator.await_count, 1)
        self.assertEqual(self.generated[0], {"model": "fixture-model", "api_format": "responses",
                                            "prompt": DEFAULT_PROMPT, "api_key": MODEL_KEY, "reasoning_effort": "default"})
        self.assertGreaterEqual(self.upstream.key_lookups.count((31, 3)), 2, "The worker must resolve the key again at execution time")
        response = self.client.get(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}/works/{summary['id']}", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("Fixture artwork", response.text)
        self.assertEqual(response.json()["prompt"], self.generated[0]["prompt"])
        for secret in (MODEL_KEY, self.config.sub2api_admin_key):
            self.assertNotIn(secret, response.text)

    def test_key_revoked_before_execution_has_safe_diagnostic_and_no_model_call(self):
        self.configure()
        self.upstream.key_unavailable = True
        response = self.client.post(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}/run", headers=self.auth)
        self.assertEqual(response.status_code, 202, response.text)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            latest = self.admin_view()["works"][0]
            if latest["status"] == "failed":
                break
            time.sleep(.01)
        self.assertEqual(latest["status"], "failed")
        self.assertEqual(latest["error"], FAILURE_MESSAGES["key_lookup"])
        self.assertEqual(latest["diagnostic"], "lookup status=403")
        self.assertIsNone(latest["summary"], "a local key lookup has no model response to describe")
        self.assertNotIn("Selected model key", str(latest))
        self.assertNotIn(MODEL_KEY, str(latest))
        self.generator.assert_not_awaited()

    def test_generation_diagnostics_reach_management_but_never_portal_responses(self):
        self.configure()
        diagnostic = "chat items=message parts=text thought=2 status=length reason=-"

        async def fail(config, selection):
            self.generated.append({"model": selection.model, "prompt": selection.prompt, "api_key": selection.api_key})
            raise GenerationFailure("output_truncated", diagnostic)

        self.generator.side_effect = fail
        failed = self.settle_one()
        self.assertEqual(self.generator.await_count, 1)
        self.assertEqual((failed["status"], failed["error"], failed["diagnostic"]), ("failed", FAILURE_MESSAGES["output_truncated"], diagnostic))
        # Management reads the diagnostic beside the public error, from every management view.
        self.assertEqual(self.admin_view()["works"][0]["diagnostic"], diagnostic)
        self.assertEqual(self.admin_view()["group"]["last_error"], FAILURE_MESSAGES["output_truncated"])
        self.assertEqual(self.client.get("/_helper/api/admin/gallery", headers=self.auth).json()["groups"][0]["latest_work"]["diagnostic"], diagnostic)
        detail = self.client.get(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}/works/{failed['id']}", headers=self.auth)
        self.assertEqual((detail.status_code, detail.json()["diagnostic"], detail.json()["error"]), (200, diagnostic, FAILURE_MESSAGES["output_truncated"]))
        # Ordinary users get the public error only: no diagnostic key and none of its tokens.
        ordinary = self.portal()
        for path in ("/_helper/api/portal/gallery", f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}", f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}/works/{failed['id']}",
                     "/_helper/api/portal/gallery/feed", "/_helper/api/portal/gallery/comparison"):
            with self.subTest(path=path):
                response = self.client.get(path, headers=ordinary)
                self.assertEqual(response.status_code, 200, response.text)
                for hidden in ("diagnostic", "thought=2", "status=length", "reason=-"):
                    self.assertNotIn(hidden, response.text)
                self.assertNotIn(MODEL_KEY, response.text)
        self.assertIn(FAILURE_MESSAGES["output_truncated"], self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}", headers=ordinary).text)

    def test_comparison_diagnostics_reach_management_but_never_portal_responses(self):
        self.configure_comparison()
        diagnostic = "responses items=reasoning,message parts=output_text thought=0 status=incomplete reason=max_output_tokens"

        async def fail(config, selection):
            self.generated.append({"api_format": selection.api_format})
            raise GenerationFailure("artwork_incomplete", diagnostic)

        self.generator.side_effect = fail
        response = self.client.post("/_helper/api/admin/gallery/comparison/run", headers=self.auth)
        self.assertEqual(response.status_code, 202, response.text)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            current = self.client.get("/_helper/api/admin/gallery/comparison", headers=self.auth).json()["round"]
            if current["status"] != "running":
                break
            time.sleep(.01)
        self.assertEqual(current["status"], "failed", current)
        self.assertEqual([item["work"]["error"] for item in current["items"]], [FAILURE_MESSAGES["artwork_incomplete"]] * 2)
        self.assertEqual([item["work"]["diagnostic"] for item in current["items"]], [diagnostic] * 2)
        ordinary = self.portal()
        response = self.client.get("/_helper/api/portal/gallery/comparison", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("diagnostic", response.text)
        self.assertNotIn("max_output_tokens", response.text)
        visible = response.json()["round"]["items"]
        self.assertEqual([item["group_id"] for item in visible], [3])
        work = self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}/works/{visible[0]['work']['id']}", headers=ordinary)
        self.assertEqual(work.status_code, 200, work.text)
        self.assertEqual(work.json()["error"], FAILURE_MESSAGES["artwork_incomplete"])
        self.assertNotIn("diagnostic", work.text)

    def test_gateway_fields_are_scrubbed_before_storage_and_admin_log_response(self):
        self.configure()
        host = 'gallery-gateway'
        email, url = 'operator@example.test', 'https://fixture.test/private'
        opaque = 'a1' * 16
        trace_id = 'b2' * 16
        cases = [(MODEL_KEY, MODEL_KEY, MODEL_KEY), ('error.' + opaque, 'x' * 48, 'sk-' + opaque),
                 (host, 'www.private.test', host), ('model', 'unknown', '12345678-1234-4321-abcd-123456789012'),
                 ('model', 'unknown', trace_id)]
        portal = self.portal()
        for kind, code, request_id in cases:
            async def generate(config, selection):
                payload = {'error': {'type': kind, 'code': code, 'message': f'错误 {MODEL_KEY} {email} {url} {opaque} {host}'}}
                transport = httpx.MockTransport(lambda _: httpx.Response(400, json=payload, headers={'X-Client-Request-ID': request_id}))
                async with httpx.AsyncClient(transport=transport) as client:
                    return await generate_artwork(replace(config, sub2api_url='https://' + host), selection, client)

            self.generator.side_effect = generate
            work = self.settle_one()
            raw = self.store._db.execute('SELECT diagnostic FROM gallery_runs WHERE id=?', (work['id'],)).fetchone()[0]
            response = self.client.get('/_helper/api/admin/gallery/logs?limit=1', headers=self.auth)
            self.assertEqual(response.status_code, 200)
            row = response.json()['items'][0]
            self.assertEqual(row['id'], work['id'])
            for field in ('prompt', 'title', 'content', 'preview', 'storage_bytes'):
                self.assertNotIn(field, row)
            self.assertEqual(row['summary'], json.loads(raw)['e'])
            self.assertIn('错误', row['summary']['message'])
            for private in (MODEL_KEY, email, url, opaque, 'x' * 48, host, 'www.private.test'):
                self.assertNotIn(private, raw)
                self.assertNotIn(private, response.text)
            expected = (kind, code, request_id) if kind == 'model' else (None, None, None)
            self.assertEqual(tuple(row['summary'][k] for k in ('type', 'code', 'request_id')), expected)
            if expected[2]:
                feed = self.client.get('/_helper/api/portal/gallery/feed', headers=portal)
                self.assertEqual(feed.status_code, 200)
                self.assertNotIn(request_id, feed.text)

    def test_gateway_summary_is_admin_only_including_failed_round_and_feed_history(self):
        self.configure_comparison()
        cid = self.config_ids[3]
        summary = {'status': 429, 'type': 'quota', 'code': None, 'message': 'gateway quota marker',
                   'request_id': 'req-marker-123', 'retry_after': 5, 'elapsed_ms': 120}
        self.generator.side_effect = GenerationFailure('rate_limited', 'http=429 effort=default format=chat', summary)
        path = '/_helper/api/admin/gallery/comparison'
        for _ in range(2):
            self.assertEqual(self.client.post(path + '/run', headers=self.auth).status_code, 202)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                current = self.client.get(path, headers=self.auth).json()['round']
                if current['status'] != 'running':
                    break
                time.sleep(.01)
            self.assertEqual(current['status'], 'failed')
        rows = self.client.get('/_helper/api/admin/gallery/logs', headers=self.auth, params={'config_id': cid}).json()['items']
        self.assertEqual([row['summary'] for row in rows], [summary, summary])
        for jwt in ('user-jwt', 'admin-jwt'):
            auth = self.portal(jwt)
            for suffix in ('', '/feed', '/comparison', f'/configs/{cid}', f'/configs/{cid}/works/{rows[0]["id"]}'):
                response = self.client.get('/_helper/api/portal/gallery' + suffix, headers=auth)
                self.assertEqual(response.status_code, 200, response.text)
                for hidden in ('diagnostic', 'summary', 'request_id', summary['request_id'], summary['message']):
                    self.assertNotIn(hidden, response.text)

    def test_pause_stops_future_generation_even_if_the_selected_key_was_revoked(self):
        self.configure(enabled=True)
        self.upstream.key_unavailable = True
        previous = list(self.upstream.key_lookups)
        response = self.client.post(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}/pause", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(self.admin_view()["group"]["enabled"])
        self.assertEqual(self.upstream.key_lookups, previous, "Pausing must not depend on a still-usable billing key")
        self.generator.assert_not_awaited()

    def test_portal_requires_session_and_enabled_benchmark_module(self):
        self.configure()
        self.assertEqual(self.client.get("/_helper/api/portal/gallery").status_code, 401)
        self.assertEqual(self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}").status_code, 401)
        ordinary = self.portal()
        self.store.set_setting("modules", {"benchmark": False, "pricing": False, "ranking": False})
        for path in ("/_helper/api/portal/gallery", f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}", f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}/works/1"):
            with self.subTest(path=path):
                response = self.client.get(path, headers=ordinary)
                self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(self.upstream.available_calls, [])

    def test_ordinary_list_and_group_config_are_projected_to_current_accessible_groups(self):
        self.configure()
        self.configure(4, name="Inaccessible gallery")
        ordinary = self.portal()
        response = self.client.get("/_helper/api/portal/gallery", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        groups = response.json()["groups"]
        self.assertEqual([group["group_id"] for group in groups], [3])
        self.assertNotIn("key_id", groups[0])
        self.assertNotIn("prompt", groups[0])
        self.assertNotIn(DEFAULT_PROMPT, response.text)
        self.assertNotIn("Inaccessible gallery", response.text)
        self.assertNotIn(MODEL_KEY, response.text)
        response = self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("key_id", response.json()["group"])
        self.assertNotIn("prompt", response.json()["group"])
        self.assertTrue(self.upstream.available_calls)
        self.assertTrue(all(token == "user-jwt" for token in self.upstream.available_calls))

    def test_portal_work_detail_contains_executed_prompt_without_exposing_configuration_key(self):
        self.configure()
        summary = self.generate_one()
        ordinary = self.portal()
        listing = self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}", headers=ordinary)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertNotIn(DEFAULT_PROMPT, listing.text)
        response = self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}/works/{summary['id']}", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["prompt"], self.generated[0]["prompt"])
        self.assertIn("Fixture artwork", response.text)
        self.assertNotIn("key_id", response.json())
        self.assertNotIn(MODEL_KEY, response.text)
        self.assertNotIn(self.config.sub2api_admin_key, response.text)
        self.assertIn("application/json", response.headers["content-type"])
        self.assertIn("script-src 'self'", response.headers["content-security-policy"])
        self.assertNotIn("'unsafe-inline'", response.headers["content-security-policy"])
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_existing_work_retains_its_executed_prompt_after_configuration_changes(self):
        self.configure()
        summary = self.generate_one()
        executed = self.generated[0]["prompt"]
        self.configure_comparison(prompt="New private configuration for future work only")
        response = self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}/works/{summary['id']}", headers=self.portal())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["prompt"], executed)
        self.assertNotIn("New private configuration for future work only", response.text)

    def test_cross_group_and_work_id_access_cannot_reveal_another_groups_work(self):
        self.configure()
        self.configure(4)
        summary = self.generate_one(4)
        ordinary = self.portal()
        for path in (f"/_helper/api/portal/gallery/configs/{self.config_ids[4]}", f"/_helper/api/portal/gallery/configs/{self.config_ids[4]}/works/{summary['id']}",
                     f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}/works/{summary['id']}"):
            with self.subTest(path=path):
                response = self.client.get(path, headers=ordinary)
                self.assertEqual(response.status_code, 404, response.text)
                self.assertNotIn("Fixture artwork", response.text)

    def test_group_access_is_rechecked_after_a_permission_change(self):
        self.configure()
        summary = self.generate_one()
        ordinary = self.portal()
        self.assertEqual(self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}", headers=ordinary).status_code, 200)
        self.upstream.allowed["user-jwt"] = []
        response = self.client.get("/_helper/api/portal/gallery", headers=ordinary)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["groups"], [])
        for path in (f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}", f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}/works/{summary['id']}"):
            self.assertEqual(self.client.get(path, headers=ordinary).status_code, 404)

    def test_group_lookup_failure_does_not_fall_back_to_the_admins_all_group_visibility(self):
        self.configure()
        ordinary = self.portal()
        self.upstream.allowed["user-jwt"] = UpstreamError("Group access lookup failed", 503)
        for path in ("/_helper/api/portal/gallery", f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}"):
            with self.subTest(path=path):
                response = self.client.get(path, headers=ordinary)
                self.assertGreaterEqual(response.status_code, 400)
                self.assertNotIn("Group three gallery", response.text)
                self.assertNotIn(DEFAULT_PROMPT, response.text)

    def test_administrator_portal_can_view_all_configured_groups(self):
        self.configure()
        self.configure(4)
        administrator = self.portal("admin-jwt")
        response = self.client.get("/_helper/api/portal/gallery", headers=administrator)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual({group["group_id"] for group in response.json()["groups"]}, {3, 4})
        self.assertEqual(self.upstream.available_calls, [])

    def test_comparison_configuration_and_execution_require_management_auth(self):
        ordinary = self.portal()
        for method, path, value in (("GET", "/_helper/api/admin/gallery/comparison", None),
                                    ("PUT", "/_helper/api/admin/gallery/comparison", self.comparison()),
                                    ("POST", "/_helper/api/admin/gallery/comparison/run", None),
                                    ("POST", "/_helper/api/admin/gallery/comparison/pause", None)):
            for headers in ({}, ordinary, {"Authorization": "Bearer " + self.config.sub2api_admin_key}):
                with self.subTest(method=method, path=path, headers=list(headers)):
                    response = self.client.request(method, path, json=value, headers=headers)
                    self.assertEqual(response.status_code, 401, response.text)
        self.generator.assert_not_awaited()

    def test_comparison_requires_distinct_configured_groups_and_valid_shared_settings(self):
        invalid = [{"config_ids": [3]}, {"config_ids": [3, 3]}, {"config_ids": [0, 4]},
                   {"config_ids": [-1, 4]}, {"config_ids": [3, 2**63]}, {"config_ids": list(range(1, 34))},
                   {"prompt": ""}, {"interval_minutes": 4}, {"interval_minutes": 1441}]
        for changes in invalid:
            with self.subTest(changes=changes):
                response = self.client.put("/_helper/api/admin/gallery/comparison", headers=self.auth, json=self.comparison(**changes))
                self.assertEqual(response.status_code, 422, response.text)
        self.configure(3)
        response = self.client.put("/_helper/api/admin/gallery/comparison", headers=self.auth, json=self.comparison())
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.upstream.key_options_reads, 0, "Unconfigured participants must be rejected before key discovery")
        self.generator.assert_not_awaited()

    def test_comparison_validates_the_exact_stored_key_for_every_group_before_updating(self):
        self.configure_comparison()
        self.assertEqual(self.upstream.key_options_reads, 1)
        before = self.client.get("/_helper/api/admin/gallery/comparison", headers=self.auth).json()["config"]
        invalid_live_options = [
            [{"id": 32, "group_id": 3}, {"id": 41, "group_id": 4}],
            [{"id": 31, "group_id": 4}, {"id": 41, "group_id": 4}],
            [{"id": 31, "group_id": 3}],
        ]
        for options in invalid_live_options:
            with self.subTest(options=options):
                self.upstream.keys = options
                response = self.client.put("/_helper/api/admin/gallery/comparison", headers=self.auth,
                                           json=self.comparison(prompt="Should not replace the valid shared prompt", enabled=True))
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(self.client.get("/_helper/api/admin/gallery/comparison", headers=self.auth).json()["config"], before)
        self.generator.assert_not_awaited()

    def test_comparison_rejects_key_changed_while_reading_upstream_options(self):
        before = self.configure_comparison()["config"]
        cid = self.config_ids[3]
        # The replacement setup was previewed too, so the key is all that changes during the
        # read and the refused save can still be compared with the earlier view as a whole.
        self.qualify(3, {"key_id": 32}, self.stored_config(cid))

        async def change_key_during_lookup():
            options = deepcopy(self.upstream.keys)
            self.app.state.gallery.configure(cid, {"key_id": 32})
            return options

        with patch.object(self.upstream, "benchmark_keys", side_effect=change_key_during_lookup):
            response = self.client.put("/_helper/api/admin/gallery/comparison", headers=self.auth,
                                       json=self.comparison(enabled=True))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.client.get("/_helper/api/admin/gallery/comparison", headers=self.auth).json()["config"], before)
        self.generator.assert_not_awaited()

    def test_comparison_runs_distinct_model_keys_with_one_identical_persisted_prompt(self):
        self.configure_comparison(enabled=True)
        latest = self.generate_comparison()
        self.assertEqual(latest["prompt"], COMPARISON_PROMPT)
        self.assertEqual({item["group_id"] for item in latest["items"]}, {3, 4})
        self.assertEqual(self.generator.await_count, 2)
        self.assertEqual({item["prompt"] for item in self.generated}, {COMPARISON_PROMPT})
        self.assertEqual({item["model"] for item in self.generated}, {"fixture-claude", "fixture-kimi"})
        self.assertEqual({item["api_key"] for item in self.generated}, {"anthropic-key-server-only", "kimi-key-server-only"})
        self.assertEqual({item["api_format"] for item in self.generated}, {"chat", "responses"})
        for item in latest["items"]:
            self.assertEqual(item["status"], "success")
            self.assertEqual(item["work"]["round_id"], latest["id"])
            self.assertEqual((item["work"]["config_id"], item["work"]["group_id"]), (self.config_ids[item["group_id"]], item["group_id"]))
            response = self.client.get(f"/_helper/api/admin/gallery/configs/{item['config_id']}/works/{item['work']['id']}", headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["round_id"], latest["id"])
            self.assertEqual(response.json()["prompt"], COMPARISON_PROMPT)
            self.assertNotIn("anthropic-key-server-only", response.text)
            self.assertNotIn("kimi-key-server-only", response.text)

    def test_individual_generation_cannot_use_a_different_prompt_for_a_shared_participant(self):
        self.configure_comparison(enabled=True)
        for group_id in (3, 4):
            response = self.client.post(f"/_helper/api/admin/gallery/configs/{self.config_ids[group_id]}/run", headers=self.auth)
            self.assertEqual(response.status_code, 409, response.text)
        self.generator.assert_not_awaited()

    def test_shared_comparison_pause_does_not_need_currently_usable_model_keys(self):
        self.configure_comparison(enabled=True)
        options_before = self.upstream.key_options_reads
        lookups_before = list(self.upstream.key_lookups)
        self.upstream.key_unavailable = True
        self.upstream.keys = []
        response = self.client.post("/_helper/api/admin/gallery/comparison/pause", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        response = self.client.get("/_helper/api/admin/gallery/comparison", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["config"]["enabled"])
        self.assertEqual(self.upstream.key_options_reads, options_before)
        self.assertEqual(self.upstream.key_lookups, lookups_before)
        self.generator.assert_not_awaited()

    def test_portal_comparison_filters_future_config_and_only_returns_currently_allowed_participants(self):
        self.configure_comparison()
        latest = self.generate_comparison()
        response = self.client.put("/_helper/api/admin/gallery/comparison", headers=self.auth,
                                   json=self.comparison(prompt="Future private shared prompt; not yet executed"))
        self.assertEqual(response.status_code, 200, response.text)
        ordinary = self.portal()
        response = self.client.get("/_helper/api/portal/gallery/comparison", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        visible = response.json()
        self.assertEqual(visible["config"]["config_ids"], [self.config_ids[3]])
        self.assertNotIn("prompt", visible["config"])
        self.assertEqual(visible["round"]["id"], latest["id"])
        self.assertEqual(visible["round"]["prompt"], COMPARISON_PROMPT)
        self.assertEqual([item["group_id"] for item in visible["round"]["items"]], [3])
        self.assertEqual(visible["round"]["items"][0]["work"]["round_id"], latest["id"])
        for hidden in ("Kimi gallery", "fixture-kimi", DEFAULT_PROMPT, "Future private shared prompt",
                       "key_id", "anthropic-key-server-only", "kimi-key-server-only"):
            self.assertNotIn(hidden, response.text)
        self.upstream.allowed["user-jwt"] = []
        response = self.client.get("/_helper/api/portal/gallery/comparison", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["config"])
        self.assertIsNone(response.json()["round"])

    def test_saved_roster_filters_both_portal_roles_but_not_management_and_preserves_history(self):
        admin, portal = '/_helper/api/admin/gallery', '/_helper/api/portal/gallery'
        removed = self.create_config(3, name='Removed sibling', enabled=True)['group']['config_id']
        kept = self.create_config(3, reasoning_effort='high')['group']['config_id']
        foreign = self.create_config(4)['group']['config_id']
        old = self.seed_work(removed, 'Removed history')
        members = [removed, kept, foreign]

        def save(ids):
            response = self.client.put(admin + '/comparison', headers=self.auth, json=self.comparison(config_ids=ids, enabled=True))
            self.assertEqual(response.status_code, 200, response.text)

        save(members)
        latest = self.generate_comparison()
        works = {item['config_id']: item['work'] for item in latest['items']}
        batch = {'works': [old, *({'config_id': cid, 'work_id': work['id']} for cid, work in works.items())]}
        config = f'/configs/{removed}'
        detail = f"{config}/works/{works[removed]['id']}"
        user, administrator = self.portal(), self.portal('admin-jwt')
        feed = portal + '/feed?view=summary'
        revision = self.client.get(feed, headers=user).json()['revision']
        save([kept, foreign])
        changed = self.client.get(feed + '&revision=' + revision, headers=user).json()
        self.assertEqual([item['config_id'] for item in changed['items']], [kept])
        self.assertNotEqual(changed['revision'], revision)
        self.assertIsNotNone(changed['next_at'])
        self.assertEqual(self.client.post(admin + '/comparison/pause', headers=self.auth).status_code, 200)
        for headers, expected in ((user, [kept]), (administrator, [kept, foreign])):
            with self.subTest(expected=expected):
                groups = self.client.get(portal, headers=headers).json()['groups']
                self.assertCountEqual([group['config_id'] for group in groups], expected)
                for suffix in ('/feed', '/feed?view=summary'):
                    data = self.client.get(portal + suffix, headers=headers).json()
                    self.assertCountEqual([item['config_id'] for item in data['items']], expected)
                    self.assertIsNone(data['next_at'])
                    self.assertNotIn('Removed', json.dumps(data))
                previews = self.client.post(portal + '/previews', headers=headers, json=batch).json()
                self.assertEqual([item['config_id'] for item in previews['items']], expected)
                self.assertEqual(previews['deferred'], [])
                with patch('helper.gallery.MAX_PREVIEW_BYTES', len(works[kept]['preview'].encode())):
                    comparison = self.client.get(portal + '/comparison', headers=headers).json()
                self.assertEqual(comparison['config']['config_ids'], expected)
                self.assertFalse(comparison['config']['enabled'])
                self.assertEqual([it['config_id'] for it in comparison['round']['items']], expected)
                self.assertIn('preview', comparison['round']['items'][0]['work'])
                for suffix in (config, detail, f"{config}/works/{old['work_id']}"):
                    hidden = self.client.get(portal + suffix, headers=headers)
                    self.assertEqual(hidden.status_code, 404, hidden.text)
                    self.assertEqual(hidden.json(), {'detail': '当前分组没有可用的作品'})

        self.assertEqual(self.client.get(admin + '/comparison', headers=self.auth).json()['round'], latest)
        self.assertEqual(len(self.client.get(admin, headers=self.auth).json()['groups']), 3)
        management = self.client.get(admin + '/feed?view=summary', headers=self.auth).json()
        self.assertEqual(len(management['items']), 3)
        self.assertIsNotNone(management['next_at'])
        self.assertEqual(len(self.client.post(admin + '/previews', headers=self.auth, json=batch).json()['items']), 4)
        self.assertEqual(self.client.get(admin + detail, headers=self.auth).status_code, 200)
        save(members)
        restored = self.client.get(portal + config, headers=user).json()
        self.assertEqual(restored['stats']['total'], 2)
        self.assertEqual([work['id'] for work in restored['works']], [works[removed]['id'], old['work_id']])
        self.assertEqual(self.client.get(portal + detail, headers=user).status_code, 200)
        save([kept, foreign])
        self.assertEqual(self.client.delete(admin + '/comparison', headers=self.auth).status_code, 200)
        self.assertEqual(self.client.get(portal + detail, headers=user).status_code, 200)
        self.assertIsNotNone(self.client.get(feed, headers=user).json()['next_at'])
        self.assertEqual(self.generator.await_count, len(members), 'roster edits and reads never generate work')

    def test_legacy_portal_link_checks_current_roster_after_reopening_saved_gallery(self):
        removed = self.create_config(3, reasoning_effort='high')['group']['config_id']
        work = self.seed_work(removed, 'Old link')
        self.configure_comparison()
        legacy = create_app(replace(self.config, legacy_routes=True), upstream=GalleryUpstream(), mailer=FakeMailer(), background=False)
        with TestClient(legacy) as client:
            session = client.post('/api/portal/session', json={'token': 'user-jwt'}).json()['session']
            headers = {'X-Portal-Session': session}
            path = f"/api/portal/gallery/configs/{removed}/works/{work['work_id']}"
            self.assertEqual(client.get(path, headers=headers).status_code, 404)
            saved = client.put('/api/gallery/comparison', headers=self.auth,
                               json=self.comparison(config_ids=[removed, self.config_ids[3]]))
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(client.get(path, headers=headers).json()['content'], 'Old link')
        self.generator.assert_not_awaited()

    def test_public_comparison_status_depends_only_on_visible_items_not_hidden_failures(self):
        self.configure_comparison()
        ordinary = self.portal()
        hidden_state = {
            "config": {"config_ids": [self.config_ids[3], self.config_ids[4]], "prompt": "Unexecuted private configuration", "enabled": True,
                       "interval_minutes": 30, "next_at": None, "running": False},
            "round": {"id": 17, "prompt": COMPARISON_PROMPT, "status": "partial", "created_at": "2026-11-18T00:00:00Z", "finished_at": "2026-11-18T00:00:01Z",
                      "items": [
                          {"config_id": 1, "group_id": 3, "name": "Anthropic gallery", "model": "fixture-claude", "status": "success",
                           "work": {"id": 11, "config_id": 1, "group_id": 3, "round_id": 17, "status": "success", "kind": "html", "content": "<svg></svg>",
                                    "prompt": "Do not expose prompt in nested list metadata", "key_id": 31, "api_key": MODEL_KEY}},
                          {"config_id": 2, "group_id": 4, "name": "Hidden failed Kimi", "model": "hidden-model", "status": "failed",
                           "work": {"id": 12, "config_id": 2, "group_id": 4, "round_id": 17, "status": "failed", "error": "Hidden failure details"}},
                      ]},
        }
        for headers in (ordinary, self.portal('admin-jwt')):
            if headers != ordinary:
                # The administrator has access to both groups, but the failed job left the roster.
                replacement = self.create_config(3, model='replacement')['group']['config_id']
                ids = [self.config_ids[3], replacement]
                self.app.state.gallery.configure_comparison({'config_ids': ids})
                hidden_state['config']['config_ids'] = ids
            with patch.object(self.app.state.gallery, "comparison", return_value=hidden_state):
                response = self.client.get("/_helper/api/portal/gallery/comparison", headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["round"]["status"], "success")
            self.assertIsNone(response.json()["round"]["finished_at"], "the hidden participant's finish time is not public")
            self.assertEqual(len(response.json()["round"]["items"]), 1)
            for hidden in ("Hidden failed Kimi", "hidden-model", "Hidden failure details", "Unexecuted private configuration",
                           "Do not expose prompt", "key_id", MODEL_KEY):
                self.assertNotIn(hidden, response.text)

    def test_interrupted_round_stays_interrupted_after_removing_a_participant(self):
        self.configure_comparison()
        ids = [self.config_ids[3], self.config_ids[4]]
        items = [{'group_id': gid, 'config_id': cid, 'status': status}
                 for gid, cid, status in [(3, ids[0], 'success'), (4, ids[1], 'interrupted'), (4, 999, 'interrupted')]]
        state = {'config': {'config_ids': ids}, 'round': {'status': 'interrupted', 'items': items}}
        with patch.object(self.app.state.gallery, 'comparison', return_value=state):
            response = self.client.get('/_helper/api/portal/gallery/comparison', headers=self.portal('admin-jwt'))
        result = response.json()['round']
        self.assertEqual([item['config_id'] for item in result['items']], ids)
        self.assertEqual(result['status'], 'interrupted')

    def test_public_comparison_requires_a_session_and_an_enabled_benchmark_module(self):
        self.assertEqual(self.client.get("/_helper/api/portal/gallery/comparison").status_code, 401)
        ordinary = self.portal()
        self.store.set_setting("modules", {"benchmark": False, "pricing": False, "ranking": False})
        response = self.client.get("/_helper/api/portal/gallery/comparison", headers=ordinary)
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(self.upstream.available_calls, [])

    def test_dedicated_probe_resources_are_not_selectable_for_artwork(self):
        self.app.state.engine.fingerprints.resources.inventory = lambda: [{'group_id': 4, 'key_id': 41}]
        url = '/_helper/api/admin/gallery'
        data = self.client.get(url + '/options', headers=self.auth).json()
        self.assertEqual([g['id'] for g in data['groups']], [3, 5])
        self.assertEqual([k['id'] for k in data['keys']], [31])
        for group, key in ((3, 41), (4, 31), (4, 41)):
            result = self.client.post(url + '/test', headers=self.auth,
                                      json={'group_id': group, 'key_id': key, 'model': 'offline'})
            self.assertEqual(result.status_code, 409)
        self.assertFalse(self.generated or self.upstream.key_lookups)

    def test_admin_options_include_official_groups_even_before_keys_or_gallery_config_exist(self):
        self.assertEqual(self.client.get("/_helper/api/admin/gallery/options").status_code, 401)
        self.assertEqual(self.client.get("/_helper/api/admin/gallery/options", headers=self.portal()).status_code, 401)
        response = self.client.get("/_helper/api/admin/gallery/options", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual({group["id"] for group in data["groups"]}, {3, 4, 5})
        self.assertTrue(any(group["name"] == "GLM without model key" for group in data["groups"]))
        self.assertEqual({key["group_id"] for key in data["keys"]}, {3, 4})
        self.assertIsNone(data["group_error"])
        self.assertIsNone(data["key_error"])
        self.assertNotIn("private_internal", response.text)
        self.assertNotIn(MODEL_KEY, response.text)
        self.assertEqual(self.client.get("/_helper/api/admin/gallery", headers=self.auth).json()["groups"], [])

    def test_admin_options_degrade_independently_when_one_catalog_is_unavailable(self):
        self.upstream.key_catalog_error = UpstreamError("Model key catalog unavailable", 403)
        response = self.client.get("/_helper/api/admin/gallery/options", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual({group["id"] for group in response.json()["groups"]}, {3, 4, 5})
        self.assertEqual(response.json()["keys"], [])
        self.assertIsNotNone(response.json()["key_error"])
        self.assertIsNone(response.json()["group_error"])
        self.upstream.key_catalog_error = None
        self.upstream.group_catalog_error = UpstreamError("Group directory unavailable", 503)
        response = self.client.get("/_helper/api/admin/gallery/options", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["groups"], [])
        self.assertEqual({key["id"] for key in response.json()["keys"]}, {31, 41})
        self.assertIsNotNone(response.json()["group_error"])
        self.assertIsNone(response.json()["key_error"])

    def test_reasoning_effort_supports_the_documented_choices_and_defaults(self):
        self.configure()
        self.assertEqual(self.admin_view()["group"]["reasoning_effort"], "default")
        for effort in ("default", "minimal", "low", "medium", "high", "xhigh", "max"):
            with self.subTest(effort=effort):
                self.configure(reasoning_effort=effort)
                self.assertEqual(self.admin_view()["group"]["reasoning_effort"], effort)
        # ``none`` is retired: it is refused like any other unknown level, before the model key is read.
        for effort in ("none", "auto", "HIGH", "very-high", None, 1):
            with self.subTest(invalid=effort):
                lookups = list(self.upstream.key_lookups)
                response = self.client.put(f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}", headers=self.auth, json=self.job(reasoning_effort=effort))
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(self.upstream.key_lookups, lookups)

    def test_public_work_preserves_executed_reasoning_setting_after_group_configuration_changes(self):
        self.configure(reasoning_effort="high")
        summary = self.generate_one()
        self.assertEqual(self.generated[0]["reasoning_effort"], "high")
        self.configure(reasoning_effort="low")
        ordinary = self.portal()
        listing = self.client.get("/_helper/api/portal/gallery", headers=ordinary)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.json()["groups"][0]["reasoning_effort"], "low")
        self.assertNotIn("key_id", listing.text)
        detail = self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}", headers=ordinary)
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["group"]["reasoning_effort"], "low")
        self.assertEqual(detail.json()["works"][0]["reasoning_effort"], "high")
        self.assertNotIn(DEFAULT_PROMPT, detail.text)
        work = self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}/works/{summary['id']}", headers=ordinary)
        self.assertEqual(work.status_code, 200, work.text)
        self.assertEqual(work.json()["reasoning_effort"], "high")
        self.assertEqual(work.json()["prompt"], DEFAULT_PROMPT)
        self.assertNotIn(MODEL_KEY, work.text)

    def stored_effort(self, config_id, effort):
        """Write a stored level the way a database saved by an older release holds it.

        That database has no ``requires_test`` column: the migration adds it as 0, so an
        existing configuration is never asked to qualify for the schedule it already kept.
        """
        with self.store._lock, self.store._db:
            row = self.store._db.execute("SELECT config FROM gallery_jobs WHERE config_id=?", (config_id,)).fetchone()
            self.store._db.execute("UPDATE gallery_jobs SET config=?,requires_test=0 WHERE config_id=?",
                                   (json.dumps(json.loads(row[0]) | {"reasoning_effort": effort}), config_id))

    def legacy_effort(self, config_id):
        self.stored_effort(config_id, "none")

    def test_public_comparison_retains_each_visible_models_requested_reasoning_setting(self):
        self.configure_comparison()
        self.configure(3, model="fixture-claude", reasoning_effort="xhigh")
        self.configure(4, model="fixture-kimi", reasoning_effort="minimal")
        completed = self.generate_comparison()
        self.assertEqual({item["group_id"]: item["reasoning_effort"] for item in completed["items"]}, {3: "xhigh", 4: "minimal"})
        self.configure(3, reasoning_effort="low")
        response = self.client.get("/_helper/api/portal/gallery/comparison", headers=self.portal())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["round"]["items"]), 1)
        item = response.json()["round"]["items"][0]
        self.assertEqual(item["reasoning_effort"], "xhigh")
        self.assertEqual(item["work"]["reasoning_effort"], "xhigh")
        self.assertNotIn("fixture-kimi", response.text)
        self.assertNotIn("key_id", response.text)

    def test_legacy_none_effort_is_reported_and_sent_as_default_while_history_keeps_none(self):
        self.configure(reasoning_effort="low")
        old = self.generate_one()
        # A work and a log row written by an older release keep the level they were sent with.
        self.legacy_effort(self.config_ids[3])
        with self.store._lock, self.store._db:
            self.store._db.execute("UPDATE gallery_runs SET reasoning_effort='none' WHERE id=?", (old["id"],))
        view = self.admin_view()
        self.assertEqual((view["group"]["reasoning_effort"], view["group"]["conflicts"]), ("default", []))
        listing = self.client.get("/_helper/api/admin/gallery", headers=self.auth).json()
        self.assertEqual([(group["reasoning_effort"], group["conflicts"]) for group in listing["groups"]], [("default", [])])
        # The portal sees the converted level and never the management-only conflict field.
        ordinary = self.portal()
        portal = self.client.get("/_helper/api/portal/gallery", headers=ordinary)
        self.assertEqual([(group["reasoning_effort"], "conflicts" in group) for group in portal.json()["groups"]], [("default", False)])
        detail = self.client.get(f"/_helper/api/portal/gallery/configs/{self.config_ids[3]}/works/{old['id']}", headers=ordinary).json()
        self.assertEqual(detail["reasoning_effort"], "none")
        logs = self.client.get("/_helper/api/admin/gallery/logs?failures=false", headers=self.auth).json()["items"]
        self.assertEqual(next(row["reasoning_effort"] for row in logs if row["id"] == old["id"]), "none")
        # A run sends ``default`` on both protocols: the generator receives the converted level.
        for api_format in ("chat", "responses"):
            self.configure(api_format=api_format)
            work = self.generate_one()
            self.assertEqual((self.generated[-1]["reasoning_effort"], self.generated[-1]["api_format"]), ("default", api_format))
            self.assertEqual(work["reasoning_effort"], "default")
        # ``none`` is no longer accepted, on create or on edit, and no model key is read for it.
        lookups = list(self.upstream.key_lookups)
        for method, path, body in (("POST", "/_helper/api/admin/gallery/configs", self.job(reasoning_effort="none") | {"group_id": 3}),
                                   ("PUT", f"/_helper/api/admin/gallery/configs/{self.config_ids[3]}", self.job(reasoning_effort="none"))):
            response = self.client.request(method, path, headers=self.auth, json=body)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(self.upstream.key_lookups, lookups)
            self.assertNotIn(MODEL_KEY, response.text)
        self.assertEqual(self.admin_view()["group"]["reasoning_effort"], "default")
        # Saving any other level replaces the stored marker.
        self.configure(reasoning_effort="medium")
        self.assertEqual(self.admin_view()["group"]["reasoning_effort"], "medium")

    def test_converted_legacy_none_that_equals_a_sibling_is_blocked_with_a_fixed_message(self):
        legacy = self.create_config(3, model="fixture-glm")["group"]["config_id"]
        sibling = self.create_config(3, model="fixture-glm", reasoning_effort="high")["group"]["config_id"]
        # A pair only an older release could have saved: ``none`` beside ``default`` on one setup.
        self.legacy_effort(legacy)
        self.stored_effort(sibling, "default")
        configs, comparison = "/_helper/api/admin/gallery/configs", "/_helper/api/admin/gallery/comparison"
        # Management views name the conflict; both configs are kept and report the converted level.
        groups = self.client.get("/_helper/api/admin/gallery", headers=self.auth).json()["groups"]
        self.assertEqual({group["config_id"]: (group["reasoning_effort"], group["conflicts"]) for group in groups},
                         {legacy: ("default", [sibling]), sibling: ("default", [])})
        detail = self.client.get(f"{configs}/{legacy}", headers=self.auth).json()
        self.assertEqual((detail["group"]["conflicts"], detail["group"]["reasoning_effort"]), ([sibling], "default"))
        # A manual run of the blocked config is refused with fixed wording; nothing is requested.
        lookups = len(self.upstream.key_lookups)
        response = self.client.post(f"{configs}/{legacy}/run", headers=self.auth)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json(), {"detail": f"旧的「关闭」思考强度现按「默认」使用，与同分组配置 #{sibling} 的模型、Key、接口格式和档位重复；请为其中一个配置选择不同思考强度后再生成"})
        self.assertEqual(len(self.upstream.key_lookups), lookups)
        self.generator.assert_not_awaited()
        self.assertEqual(self.client.get(f"{configs}/{legacy}", headers=self.auth).json()["works"], [])
        # The sibling it equals is not affected.
        self.generate_one(config_id=sibling)
        # A round containing the blocked config is refused before any work, by hand or when enabled.
        saved = self.comparison(config_ids=[legacy, sibling])
        response = self.client.put(comparison, headers=self.auth, json=saved)
        self.assertEqual(response.status_code, 200, response.text)
        response = self.client.post(comparison + "/run", headers=self.auth)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json(), {"detail": f"同题对比中的配置 #{legacy} 因旧的「关闭」思考强度按「默认」使用而与同分组配置重复；请调整参测配置，或为其选择不同思考强度后再生成"})
        self.assertIsNone(self.client.get(comparison, headers=self.auth).json()["round"])
        response = self.client.put(comparison, headers=self.auth, json=saved | {"enabled": True})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertFalse(self.client.get(comparison, headers=self.auth).json()["config"]["enabled"])
        # A timer saved before the conversion is refused as well, and no feed advertises its deadline.
        with self.store._lock, self.store._db:
            row = self.store._db.execute("SELECT config FROM gallery_comparison WHERE id=1").fetchone()
            self.store._db.execute("UPDATE gallery_comparison SET config=?,next_at=? WHERE id=1", (json.dumps(json.loads(row[0]) | {"enabled": True}), time.time() + 180))
        for path, headers in (("/_helper/api/admin/gallery/feed", self.auth), ("/_helper/api/portal/gallery/feed", self.portal())):
            response = self.client.get(path, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIsNone(response.json()["next_at"])
            self.assertTrue(all(item["config_id"] == sibling for item in response.json()["items"]))
        # Every read path agrees: the saved switch stays on, but a refused round shows no next run.
        shared = self.client.get(comparison, headers=self.auth).json()["config"]
        self.assertEqual((shared["enabled"], shared["next_at"], shared["conflicts"]), (True, None, [legacy]))
        groups = self.client.get("/_helper/api/admin/gallery", headers=self.auth).json()["groups"]
        self.assertEqual([group["comparison_next_at"] for group in groups], [None, None])
        portal_shared = self.client.get("/_helper/api/portal/gallery/comparison", headers=self.portal()).json()["config"]
        self.assertEqual((portal_shared["enabled"], portal_shared["next_at"]), (True, None))
        self.assertNotIn("conflicts", portal_shared)
        self.generator.assert_awaited_once()
        # Pausing still works; saving or adding the converted setup again is an ordinary duplicate.
        response = self.client.post(f"{configs}/{legacy}/pause", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        for response in (self.client.put(f"{configs}/{legacy}", headers=self.auth, json=self.job(model="fixture-glm")),
                         self.client.post(configs, headers=self.auth, json=self.job(model="fixture-glm") | {"group_id": 3})):
            self.assertEqual(response.status_code, 409, response.text)
        # The portal never learns about the conflict.
        ordinary = self.portal()
        for path in ("/_helper/api/portal/gallery", "/_helper/api/portal/gallery/feed", "/_helper/api/portal/gallery/comparison"):
            text = self.client.get(path, headers=ordinary).text
            self.assertNotIn("conflicts", text)
            self.assertNotIn("关闭", text)
        # Choosing another level for the legacy config restores it; that setup was previewed first.
        level = self.job(model="fixture-glm", reasoning_effort="low")
        self.qualify(3, level, self.stored_config(legacy))
        response = self.client.put(f"{configs}/{legacy}", headers=self.auth, json=level)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get(f"{configs}/{legacy}", headers=self.auth).json()["group"]["conflicts"], [])
        recovered = self.client.get(comparison, headers=self.auth).json()["config"]
        self.assertEqual(recovered["conflicts"], [])
        self.assertIsNotNone(recovered["next_at"])

    def seed_work(self, cid, content, *, kind='html', model='fixture-model'):
        # Large read-only fixtures without starting or counting model calls.
        gid = self.app.state.gallery.group_id_for(cid)
        body_size = len(content.encode())
        with self.store._lock, self.store._db:
            wid = self.store._db.execute('''INSERT INTO gallery_runs
                (config_id,group_id,title,model,prompt,created_at,status,kind,mime,content,storage_bytes,body_bytes)
                VALUES(?,?,'Fixture',?,'private','2026-11-01T00:00:00Z','success',?,'text/html',?,?,?)''',
                (cid, gid, model, kind, content, body_size + 7, body_size)).lastrowid
        return {'config_id': cid, 'work_id': wid}

    def test_summary_and_unchanged_bound_payload_for_both_readers(self):
        cids = [self.create_config(3, model=f'model-{i}')['group']['config_id'] for i in range(2)]
        for cid in cids:
            for _ in range(4):
                self.seed_work(cid, 'x' * (128 * 1024), model=f'model-{cid}')
        for audience, headers in [('portal', self.portal()), ('admin', self.auth)]:
            path = f'/_helper/api/{audience}/gallery/feed'
            legacy = self.client.get(path, headers=headers)
            summary = self.client.get(path, headers=headers, params={'view': 'summary'})
            self.assertEqual((legacy.status_code, summary.status_code), (200, 200))
            data = summary.json()
            self.assertEqual(set(data), {'items', 'next_at', 'timezone', 'revision'})
            self.assertRegex(data['revision'], r'^[a-f0-9]{64}$')
            self.assertGreater(len(legacy.content), 1024 * 1024)
            self.assertLess(len(summary.content), len(legacy.content) // 10)
            for item, before in zip(data['items'], legacy.json()['items'], strict=True):
                for work, original in zip([item['work'], *item['history']], [before['work'], *before['history']], strict=True):
                    self.assertIs(work.pop('has_preview'), True)
                    self.assertIn('preview', original)
                    self.assertEqual(work, {k: v for k, v in original.items() if k != 'preview'})
            saved = self.client.get(path, headers=headers, params={'view': 'summary', 'revision': data['revision']})
            self.assertEqual(saved.json(), {'unchanged': True, 'revision': data['revision']})
            self.assertLess(len(saved.content), 1024)
            self.assertEqual(self.client.get(path, headers=headers, params={'view': 'summary', 'revision': 'a' * 63}).status_code, 422)
        self.generator.assert_not_awaited()

    def test_summary_revision_tracks_only_visible_metadata_locale_and_live_deadline(self):
        cid = self.configure(enabled=True)['group']['config_id']
        self.seed_work(cid, 'visible')
        headers = self.portal() | {'X-Locale': 'zh'}
        path = '/_helper/api/portal/gallery/feed?view=summary'
        first = self.client.get(path, headers=headers).json()
        self.assertIsNotNone(first['next_at'])
        rev = first['revision']
        hidden = self.configure(4, enabled=True)['group']['config_id']
        self.seed_work(hidden, 'hidden')
        self.upstream.available_calls.clear()
        self.assertEqual(self.client.get(path, headers=headers, params={'view': 'summary', 'revision': rev}).json(),
                         {'unchanged': True, 'revision': rev})
        self.assertEqual(self.upstream.available_calls, ['user-jwt'])
        self.assertNotEqual(self.client.get(path, headers=headers | {'X-Locale': 'en'}).json()['revision'], rev)
        async def renamed(token, accept_language=None):
            return [{'id': 3, 'status': 'active', 'platform': 'openai', 'name': '新名称'}]
        with patch.object(self.upstream, 'available_group_rows', side_effect=renamed):
            self.assertNotEqual(self.client.get(path, headers=headers).json()['revision'], rev)
        with self.store._db:
            self.store._db.execute('UPDATE gallery_jobs SET next_at=0 WHERE config_id=?', (cid,))
        due = self.client.get(path, headers=headers).json()
        self.assertIsNone(due['next_at'])
        self.assertNotEqual(due['revision'], rev)
        self.upstream.allowed['user-jwt'] = []
        revoked = self.client.get(path + '&revision=' + due['revision'], headers=headers).json()
        self.assertEqual((revoked['items'], revoked['next_at']), ([], None))
        self.assertNotEqual(revoked['revision'], due['revision'])

    def test_rebind_during_acl_read_refuses_old_snapshot_and_invalidates_revision(self):
        pair = self.seed_work(self.configure()['group']['config_id'], 'same work')
        headers = self.portal()
        base = '/_helper/api/portal/gallery'
        feed = base + '/feed?view=summary'
        rev = self.client.get(feed, headers=headers).json()['revision']
        original = self.upstream.available_group_rows

        async def rebind(token, accept_language=None):
            rows = await original(token, accept_language)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://helper.test') as client:
                response = await client.post('/_helper/api/admin/connection', json={
                    'url': self.config.sub2api_url, 'admin_key': self.config.sub2api_admin_key})
                self.assertEqual(response.status_code, 200)
            return rows

        candidate = AsyncMock()
        candidate.request.return_value = {'required': False}
        with patch('helper.app.Upstream', return_value=candidate), patch.object(self.upstream, 'available_group_rows', rebind):
            for response in (self.client.get(feed + '&revision=' + rev, headers=headers),
                             self.client.post(base + '/previews', headers=headers, json={'works': [pair]})):
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(set(response.json()), {'detail'})
        renewed = self.client.get(feed + '&revision=' + rev, headers=headers).json()
        self.assertNotEqual(rev, renewed['revision'])
        self.assertEqual(renewed['items'][0]['work']['id'], pair['work_id'])

    def test_batch_reads_only_requested_visible_feed_pairs_once_and_rechecks_access(self):
        cid = self.configure()['group']['config_id']
        sibling = self.create_config(3, model='other')['group']['config_id']
        foreign = self.configure(4)['group']['config_id']
        pairs = [self.seed_work(cid, f'body {i}') for i in range(6)]
        big = self.seed_work(sibling, 'x' * (128 * 1024 + 1), kind='image')
        hidden = self.seed_work(foreign, 'hidden')
        query = {'works': [pairs[1], pairs[0], pairs[-1], pairs[1], hidden, big,
                            pairs[-1] | {'config_id': sibling}, pairs[-1] | {'work_id': 9999}]}
        portal, admin = '/_helper/api/portal/gallery/previews', '/_helper/api/admin/gallery/previews'
        headers = self.portal()
        self.assertEqual(self.client.post(admin, headers=headers, json=query).status_code, 401)
        self.assertEqual(self.client.post(portal, headers=self.auth, json=query).status_code, 401)
        self.upstream.available_calls.clear()
        reply = self.client.post(portal, headers=headers, json=query)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json(), {'items': [
            {'config_id': cid, 'group_id': 3, 'id': pairs[i]['work_id'], 'kind': 'html', 'mime': 'text/html', 'preview': f'body {i}'}
            for i in (1, 5)], 'deferred': []})
        self.assertEqual(self.upstream.available_calls, ['user-jwt'])
        self.assertEqual([w['id'] for w in self.client.post(admin, headers=self.auth, json=query).json()['items']],
                         [pairs[1]['work_id'], pairs[-1]['work_id'], hidden['work_id']])
        self.assertEqual(self.client.delete(f'/_helper/api/admin/gallery/configs/{cid}', headers=self.auth).status_code, 200)
        self.assertEqual(self.client.post(portal, headers=headers, json=query).json(), {'items': [], 'deferred': []})
        self.upstream.allowed['user-jwt'] = [4]
        self.assertEqual([w['id'] for w in self.client.post(portal, headers=headers, json=query).json()['items']], [hidden['work_id']])
        self.store.set_setting('modules', {'benchmark': True, 'visibility': {'benchmark': 'admin'}})
        self.assertEqual(self.client.post(portal, headers=headers, json=query).status_code, 403)
        self.store.set_setting('modules', {'benchmark': False})
        self.assertEqual(self.client.post(portal, headers=headers, json=query).status_code, 404)
        self.generator.assert_not_awaited()

    def test_batch_strict_shape_and_bounds(self):
        pair = {'config_id': 1, 'work_id': 1}
        path = '/_helper/api/admin/gallery/previews'
        for invalid in ([], [pair] * 17, [pair | {'group_id': 1}], [pair | {'config_id': 0}],
                        *([pair | {'work_id': n}] for n in (False, 2**63, '2', 3.4, -1))):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.client.post(path, headers=self.auth, json={'works': invalid}).status_code, 422)
        self.assertEqual(self.client.post(path, headers=self.auth, json={'works': [pair] * 16}).status_code, 200)

    def test_batch_budget_includes_json_escaping_metadata_delimiters_and_deferred(self):
        path = '/_helper/api/portal/gallery/previews'
        headers = self.portal()
        cid = self.configure()['group']['config_id']
        one = self.seed_work(cid, '汉"\\\n' * 8000)
        two = self.seed_work(cid, 'y')
        three = self.seed_work(cid, '"' * (128 * 1024))  # Cannot fit even alone once escaped.
        def post(*pairs):
            return self.client.post(path, headers=headers, json={'works': pairs})
        tiny = post(one, two)
        self.assertEqual(tiny.status_code, 200)
        # Pad the second HTML preview to hit precisely 256 KiB after encoding.
        # A quote adds two bytes to JSON but is only one byte of stored content.
        extra = 256 * 1024 - len(tiny.content)
        content = 'y' + '"' * (extra // 2) + 'a' * (extra % 2)
        self.assertLess(len(content), 128 * 1024)
        def replace_body(text):
            with self.store._db:
                self.store._db.execute('UPDATE gallery_runs SET content=?,body_bytes=?,storage_bytes=? WHERE id=?',
                                       (text, len(text), len(text) + 7, two['work_id']))
        replace_body(content)
        exact = post(one, two, three)
        self.assertEqual(len(exact.content), 256 * 1024)
        self.assertEqual([w['id'] for w in exact.json()['items']], [one['work_id'], two['work_id']])
        self.assertEqual(exact.json()['deferred'], [])
        replace_body(content + 'a')
        over = post(one, two, three)
        self.assertLessEqual(len(over.content), 256 * 1024)
        self.assertEqual([w['id'] for w in over.json()['items']], [one['work_id']])
        self.assertEqual(over.json()['deferred'], [two])
        self.assertEqual(post(two).json()['items'][0]['preview'], content + 'a')
        self.assertEqual(post(three).json(), {'items': [], 'deferred': []})

        # Two previews can each require the entire envelope. Preserve both
        # references instead of exceeding the cap or silently dropping either.
        empty_item = self.seed_work(cid, 'z')
        needed = 256 * 1024 - len(post(empty_item).content)
        full = 'z' + '"' * (needed // 2) + 'a' * (needed % 2)
        a, b = self.seed_work(cid, full), self.seed_work(cid, full)
        self.assertEqual(post(a, b).json(), {'items': [], 'deferred': [a, b]})
        self.assertEqual(len(post(b).content), 256 * 1024)

    def test_feed_literal_routes_require_their_own_auth_and_return_an_empty_snapshot(self):
        ordinary = self.portal()
        self.assertEqual(self.client.get("/_helper/api/admin/gallery/feed").status_code, 401)
        self.assertEqual(self.client.get("/_helper/api/admin/gallery/feed", headers=ordinary).status_code, 401)
        self.assertEqual(self.client.get("/_helper/api/admin/gallery/feed", headers={"Authorization": "Bearer " + self.config.sub2api_admin_key}).status_code, 401)
        self.assertEqual(self.client.get("/_helper/api/portal/gallery/feed").status_code, 401)
        self.assertEqual(self.client.get("/_helper/api/portal/gallery/feed", headers=self.auth).status_code, 401)
        for path, headers in (("/_helper/api/admin/gallery/feed", self.auth), ("/_helper/api/portal/gallery/feed", ordinary)):
            with self.subTest(path=path):
                response = self.client.get(path, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {"items": [], "next_at": None, "timezone": self.config.timezone})
        self.assertEqual(self.upstream.available_calls, ["user-jwt"])
        self.generator.assert_not_awaited()

    def test_feed_returns_recent_works_together_after_one_current_group_access_check(self):
        self.configure(3, name="Visible Anthropic", model="visible-claude", reasoning_effort="high")
        self.configure(4, name="Private Kimi source", model="private-kimi")
        first = self.generate_one(3)
        latest = self.generate_one(3)
        hidden = self.generate_one(4)
        ordinary = self.portal()
        self.upstream.available_calls.clear()
        with patch.object(self.app.state.gallery, "feed", wraps=self.app.state.gallery.feed) as snapshot:
            response = self.client.get("/_helper/api/portal/gallery/feed", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        snapshot.assert_called_once_with(allowed={3}, summary=False, portal=True)
        self.assertEqual(self.upstream.available_calls, ["user-jwt"], "One aggregate feed must resolve current ACL only once")
        items = response.json()["items"]
        self.assertEqual([item["work"]["id"] for item in items], [latest["id"]])
        self.assertEqual([w["id"] for w in items[0]["history"]], [first["id"]])
        self.assertNotIn("benchmark", items[0])
        self.assertEqual((items[0]["group_name"], items[0]["platform"]), ("Group 3", "openai"))
        self.assertTrue(all(item["group_id"] == 3 and item["name"] == "Visible Anthropic" for item in items))
        self.assertTrue(all(item["reasoning_effort"] == "high" and item["work"]["reasoning_effort"] == "high" for item in items))
        self.assertIn("preview", items[0]["work"])
        self.assertIn("preview", items[0]["history"][0])
        for private in ("Private Kimi source", "private-kimi", DEFAULT_PROMPT,
                        "key_id", "api_key", "content_bytes", MODEL_KEY, self.config.sub2api_admin_key):
            self.assertNotIn(private, response.text)
        self.assertIsNone(response.json()["next_at"])
        self.upstream.available_calls.clear()
        admin = self.client.get("/_helper/api/admin/gallery/feed", headers=self.auth)
        self.assertEqual(admin.status_code, 200, admin.text)
        self.assertEqual({item["work"]["id"] for item in admin.json()["items"]}, {latest["id"], hidden["id"]}, "One row per source with latest work")
        self.assertEqual(self.upstream.available_calls, [], "Management feed does not borrow an ordinary user's group access")

    def test_feed_hides_restricted_schedule_and_rechecks_revoked_group_access(self):
        self.configure(3, enabled=False)
        self.configure(4, name="Private scheduled source", enabled=True, interval_minutes=5)
        self.generate_one(3)
        ordinary = self.portal()
        management = self.client.get("/_helper/api/admin/gallery/feed", headers=self.auth)
        self.assertEqual(management.status_code, 200, management.text)
        self.assertIsNotNone(management.json()["next_at"])
        response = self.client.get("/_helper/api/portal/gallery/feed", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["next_at"], "A hidden source must not disclose its upcoming execution time")
        self.assertNotIn("Private scheduled source", response.text)
        self.upstream.allowed["user-jwt"] = []
        self.upstream.available_calls.clear()
        response = self.client.get("/_helper/api/portal/gallery/feed", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items"], [])
        self.assertIsNone(response.json()["next_at"])
        self.assertEqual(self.upstream.available_calls, ["user-jwt"])

    def test_feed_does_not_invent_placeholders_for_unexecuted_configured_sources(self):
        self.configure(3)
        self.configure(4)
        for path, headers in (("/_helper/api/admin/gallery/feed", self.auth), ("/_helper/api/portal/gallery/feed", self.portal())):
            response = self.client.get(path, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["items"], [], "Configuration alone does not prove participation in a generation round")
        self.generator.assert_not_awaited()

    def test_feed_projection_excludes_future_and_nested_internal_fields(self):
        ordinary = self.portal()
        data = {"items": [
            {"config_id": 1, "group_id": 3, "name": "Visible source", "model": "visible-model", "reasoning_effort": "xhigh", "status": "success",
             "created_at": "2026-11-18T00:00:00Z", "round_id": 12, "prompt": "Private future prompt", "key_id": 31,
             "work": {"id": 123, "config_id": 1, "group_id": 3, "round_id": 12, "title": "Visible artwork", "model": "visible-model",
                      "reasoning_effort": "xhigh", "status": "success", "kind": "html", "preview": "<p>Safe preview</p>",
                      "prompt": "Private executed prompt only belongs in detail", "api_key": MODEL_KEY, "key_id": 31,
                      "content_bytes": 10, "future_internal": "Do not expose future metadata"}},
            {"config_id": 2, "group_id": 4, "name": "Unauthorized source", "model": "unauthorized-model", "status": "queued", "round_id": 12},
        ], "next_at": None, "config": {"prompt": "Private future prompt"}}
        with patch.object(self.app.state.gallery, "feed", return_value=data) as snapshot:
            response = self.client.get("/_helper/api/portal/gallery/feed", headers=ordinary)
        self.assertEqual(response.status_code, 200, response.text)
        snapshot.assert_called_once_with(allowed={3}, summary=False, portal=True)
        self.assertEqual(set(response.json()), {"items", "next_at", "timezone"})
        self.assertEqual(len(response.json()["items"]), 1)
        item = response.json()["items"][0]
        self.assertEqual(set(item), {"config_id", "group_id", "name", "model", "reasoning_effort", "status", "created_at", "round_id", "work", "history", "group_name", "platform"})
        self.assertEqual(item["work"]["preview"], "<p>Safe preview</p>")
        for private in ("Unauthorized source", "unauthorized-model", "Private future prompt", "Private executed prompt", "key_id",
                        "api_key", "content_bytes", "future_internal", MODEL_KEY):
            self.assertNotIn(private, response.text)

    def test_feed_rejects_disabled_module_profile_and_acl_errors_before_snapshot_read(self):
        ordinary = self.portal()
        with patch.object(self.app.state.gallery, "feed", wraps=self.app.state.gallery.feed) as snapshot:
            self.store.set_setting("modules", {"benchmark": False})
            response = self.client.get("/_helper/api/portal/gallery/feed", headers=ordinary)
            self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(self.upstream.available_calls, [])
            snapshot.assert_not_called()
            self.store.set_setting("modules", {"benchmark": True})
            self.upstream.users[0]["status"] = "disabled"
            response = self.client.get("/_helper/api/portal/gallery/feed", headers=ordinary)
            self.assertEqual(response.status_code, 403, response.text)
            self.assertEqual(self.upstream.available_calls, [])
            snapshot.assert_not_called()
            self.upstream.users[0]["status"] = "active"
            self.upstream.allowed["user-jwt"] = UpstreamError("Current group access unavailable", 503)
            response = self.client.get("/_helper/api/portal/gallery/feed", headers=ordinary)
            self.assertEqual(response.status_code, 502, response.text)
            self.assertEqual(self.upstream.available_calls, ["user-jwt"])
            snapshot.assert_not_called()

    def test_shared_round_feed_exposes_only_visible_participants_and_no_shared_prompt(self):
        self.configure_comparison()
        completed = self.generate_comparison()
        response = self.client.get("/_helper/api/portal/gallery/feed", headers=self.portal())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["items"]), 1)
        item = response.json()["items"][0]
        self.assertEqual(item["group_id"], 3)
        self.assertEqual(item["round_id"], completed["id"])
        self.assertEqual(item["work"]["round_id"], completed["id"])
        self.assertEqual(item["model"], "fixture-claude")
        for private in ("Kimi gallery", "fixture-kimi", COMPARISON_PROMPT, DEFAULT_PROMPT,
                        "key_id", "anthropic-key-server-only", "kimi-key-server-only"):
            self.assertNotIn(private, response.text)


if __name__ == "__main__":
    unittest.main()

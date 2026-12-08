"""The models one ordinary key may use in one group, for a gallery configuration:
GET /_helper/api/admin/gallery/groups/{group_id}/models?key_id=N, and the binding check that
stands between resolving a key and sending a paid gallery request.

Everything is offline: sub2api is an httpx mock transport behind the real Upstream adapter, the
public catalog an in-memory snapshot, and a rebind goes through the real POST /connection."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx

from helper.app import create_app
from helper.config import Config
from helper.gallery_generation import FAILURE_MESSAGES, GenerationFailure
from helper.model_catalog import ModelCatalog
from helper.pricing_catalog import PriceCatalog
from helper.store import Store
from helper.upstream import Upstream
try:
    from tests.test_app import FakeMailer, FakeUpstream
except ModuleNotFoundError:
    from test_app import FakeMailer, FakeUpstream

URL = "https://sub2api.example.test"
ADMIN_KEY = "management-key-never-sent-to-the-gateway"
OTHER_ADMIN_KEY = "management-key-entered-by-a-rebind"
HELPER_TOKEN = "helper-admin-token-never-expose"
PATH = "/_helper/api/admin/gallery/groups/%s/models"
KEY_THREE = "group-three-ordinary-key-server-only"
KEY_THREE_SECOND = "group-three-second-ordinary-key-server-only"
KEY_FOUR = "group-four-ordinary-key-server-only"
ORDINARY_KEY = "held-ordinary-key-server-only"
REBIND_MESSAGE = "上游连接已变更，请刷新后重试"

# Shapes copied from the public price catalog (Wei-Shaw/model-price-repo).
CATALOG = {
    "o3": {"mode": "chat", "input_cost_per_token": 2e-6, "supports_reasoning": True, "default_reasoning_effort": "high",
           "supports_minimal_reasoning_effort": False, "supports_none_reasoning_effort": False},
    "gpt-5.2": {"mode": "responses", "input_cost_per_token": 1.25e-6, "supports_reasoning": True,
                "supports_minimal_reasoning_effort": False, "supports_none_reasoning_effort": True,
                "supports_xhigh_reasoning_effort": True, "default_reasoning_effort": "none"},
    "gpt-image-1": {"mode": "image_generation", "input_cost_per_token": 5e-6},
    "gpt-5.2-2026-01-15": {"input_cost_per_token": 9e-9},
    "legacy-flagship": {"alias_of": "gpt-5.2"},
}
O3_LEVELS, GPT_LEVELS = ["low", "medium", "high"], ["low", "medium", "high", "xhigh"]
# What the gateway answers for the group three key, and what leaves the helper.
LISTING = {"object": "list", "data": [
    {"id": "grok-4.7", "owned_by": "openai", "reasoningEfforts": [
        {"value": "low", "label": "Low"}, {"value": "none", "label": "None"}, {"value": "high", "label": "High", "default": True},
        {"value": "turbo", "label": "Invented"}]},
    {"id": "o3"},
    {"id": "openai/o3"},
    {"id": "o3-2025-04-16"},
    {"id": "gpt-5.2-2026-01-15"},
    {"id": "legacy-flagship"},
    {"id": "GPT-5.2"},
    {"id": "gpt-image-1"},
    {"id": "unknown-custom-model", "secret": "channel-internal"},
]}
OPTIONS = [
    {"name": "grok-4.7", "efforts": ["low", "high"], "default": "high", "source": "gateway"},
    {"name": "o3", "efforts": O3_LEVELS, "default": "high", "source": "catalog"},
    {"name": "openai/o3", "efforts": None, "default": None, "source": None},
    {"name": "o3-2025-04-16", "efforts": None, "default": None, "source": None},
    {"name": "gpt-5.2-2026-01-15", "efforts": [], "default": None, "source": "catalog"},
    {"name": "legacy-flagship", "efforts": GPT_LEVELS, "default": None, "source": "catalog"},
    {"name": "GPT-5.2", "efforts": GPT_LEVELS, "default": None, "source": "catalog"},
    {"name": "gpt-image-1", "efforts": [], "default": None, "source": "catalog"},
    {"name": "unknown-custom-model", "efforts": None, "default": None, "source": None},
]
# (gateway answer, what leaves the helper): the gateway's own statement wins whole.
GATEWAY_CASES = [
    ({"data": [{"id": "o3", "reasoningEfforts": [{"value": "medium"}, {"value": "high"}]}]},
     [{"name": "o3", "efforts": ["medium", "high"], "default": None, "source": "gateway"}]),
    # Only none is stated: nothing is selectable, which is the gateway's own definite answer (an
    # empty list, as for a model the catalog states does not reason). The catalog's four levels
    # are not substituted for it.
    ({"data": [{"id": "gpt-5.2", "reasoningEfforts": [{"value": "none"}]}]},
     [{"name": "gpt-5.2", "efforts": [], "default": None, "source": "gateway"}]),
    ({"models": [{"slug": "gpt-5.3-codex", "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}, {"effort": "high"}],
                  "default_reasoning_level": {"effort": "medium"}}]},
     [{"name": "gpt-5.3-codex", "efforts": ["low", "medium", "high"], "default": "medium", "source": "gateway"}]),
    # Narrower than the catalog's, and its default is not one of its levels: both are the gateway's to say.
    ({"data": [{"id": "legacy-flagship", "reasoningEfforts": [{"value": "low"}, {"value": "turbo", "default": True}]}]},
     [{"name": "legacy-flagship", "efforts": ["low"], "default": None, "source": "gateway"}]),
]


class Sub2api:
    """What the bound instance answers. Management reads carry the management key, the gateway's
    /v1/models one ordinary key, exactly as the real service requires."""

    def __init__(self):
        self.keys = [  # as /api/v1/admin/users/1/api-keys lists them
            {"id": 31, "user_id": 1, "name": "Group three", "key": KEY_THREE, "group_id": 3, "status": "active", "quota": 0,
             "group": {"id": 3, "name": "Group three", "status": "active"}},
            {"id": 32, "user_id": 1, "name": "Group three, second key", "key": KEY_THREE_SECOND, "group_id": 3, "status": "active",
             "quota": 0, "group": {"id": 3, "name": "Group three", "status": "active"}},
            {"id": 41, "user_id": 1, "name": "Group four", "key": KEY_FOUR, "group_id": 4, "status": "active", "quota": 0,
             "group": {"id": 4, "name": "Group four", "status": "active"}},
        ]
        self.listings = {KEY_THREE: deepcopy(LISTING), KEY_THREE_SECOND: {"data": [{"id": "only-the-second-key-sees-this"}]},
                         KEY_FOUR: {"data": [{"id": "group-four-model"}]}}
        self.refusals = {}  # ordinary key -> status the gateway answers instead of a list
        self.delays = {}  # path -> seconds before answering
        self.seen = []

    async def handle(self, request):
        self.seen.append(request)
        path = request.url.path
        if path in self.delays:
            await asyncio.sleep(self.delays[path])
        if path == "/v1/models":
            key = request.headers.get("authorization", "").removeprefix("Bearer ")
            if key in self.refusals:
                # A body naming the presented key, as a careless gateway might send.
                return httpx.Response(self.refusals[key], json={"error": "refused", "key": key})
            return httpx.Response(200, json=self.listings[key]) if key in self.listings else httpx.Response(401, json={})
        return httpx.Response(200, json={"code": 0, "message": "success", "data": self.management(path)})

    def management(self, path):
        if path.endswith("/compliance"):
            return {"required": False, "acknowledgement": {"admin_user_id": 1}}
        if path == "/api/v1/admin/users/1":
            return {"id": 1, "username": "Administrator", "role": "admin", "status": "active"}
        if path == "/api/v1/admin/users/1/api-keys":
            return {"items": self.keys, "total": len(self.keys), "page": 1, "page_size": 100, "pages": 1}
        raise AssertionError("unexpected management read " + path)

    def management_reads(self):
        return [request for request in self.seen if request.url.path.startswith("/api/v1/admin/")]

    def gateway_reads(self):
        return [request for request in self.seen if request.url.path == "/v1/models"]


def bound_instance(**changes):
    return Config(**{"sub2api_url": URL, "sub2api_admin_key": ADMIN_KEY, "admin_token": HELPER_TOKEN,
                     "public_url": "https://helper.example.test"} | changes)


class ModelOptionsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = bound_instance(db_path=self.temp.name + "/state.db")
        self.sub2api = Sub2api()
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.sub2api.handle))
        self.addCleanup(asyncio.run, self.http.aclose())
        self.upstream = Upstream(self.config, self.http)
        self.prices = PriceCatalog("https://prices.example.test/models.json")
        self.prices.models = {name.lower(): deepcopy(entry) for name, entry in CATALOG.items()}
        self.prices.loaded_at, self.prices.ttl = 0.0, float("inf")
        self.auth = {"Authorization": "Bearer " + HELPER_TOKEN}
        self.client = self.open()
        self.addCleanup(self.client.__exit__, None, None, None)

    def open(self, **options):
        client = TestClient(create_app(self.config, upstream=self.upstream, store=Store(self.config.db_path), mailer=FakeMailer(),
                                       background=False, price_catalog=self.prices, model_catalog=ModelCatalog(self.upstream, **options)),
                            raise_server_exceptions=False)
        client.__enter__()
        return client

    def read(self, group_id=3, key_id=31, client=None):
        return (client or self.client).get(PATH % group_id, params={"key_id": key_id}, headers=self.auth)

    def test_lists_what_the_exact_key_sees_with_efforts_and_nothing_else(self):
        response = self.read()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"models": OPTIONS})
        gateway, management = self.sub2api.gateway_reads(), self.sub2api.management_reads()
        self.assertEqual([(call.method, call.headers.get("authorization")) for call in gateway], [("GET", "Bearer " + KEY_THREE)])
        self.assertTrue(all("x-api-key" not in call.headers and not call.content for call in gateway), "the gateway sees the ordinary key alone")
        self.assertTrue(management and all(call.headers.get("x-api-key") == ADMIN_KEY and "authorization" not in call.headers
                                           for call in management), "management reads carry the management key alone")
        self.assertTrue(all(call.method == "GET" for call in self.sub2api.seen), "reading options is never an inference request")
        for private in (KEY_THREE, ADMIN_KEY, "channel-internal", "owned_by", "server-only"):
            self.assertNotIn(private, response.text)
        # The near match the 可用模型 page accepts does exist; a gallery picker borrows nothing from it.
        self.assertIs(self.prices.entry_for("openai/o3"), self.prices.models["o3"])

    def test_gateway_levels_win_whole_and_a_none_only_statement_offers_nothing(self):
        for answer, expected in GATEWAY_CASES:
            with self.subTest(answer=answer):
                self.sub2api.listings[KEY_THREE] = deepcopy(answer)
                response = self.read()
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {"models": expected})

    def test_another_key_or_group_is_never_tried(self):
        # Another group's key, another group, an unknown key: the gateway is not asked at all.
        for group_id, key_id in ((3, 41), (4, 31), (3, 99)):
            with self.subTest(group_id=group_id, key_id=key_id):
                response = self.read(group_id, key_id)
                self.assertEqual(response.status_code, 502, response.text)
                self.assertNotIn("group-four-model", response.text)
        self.assertEqual(self.sub2api.gateway_reads(), [])
        # A key the gateway refuses is not replaced by a second key of the same group, and the
        # gateway's own error body does not reach the browser.
        self.sub2api.refusals[KEY_THREE] = 403
        response = self.read()
        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual([call.headers["authorization"] for call in self.sub2api.gateway_reads()], ["Bearer " + KEY_THREE])
        self.assertNotIn("only-the-second-key-sees-this", response.text)
        self.assertNotIn(KEY_THREE, response.text)

    def test_a_key_revoked_or_moved_after_a_read_is_not_remembered(self):
        self.assertEqual(self.read().status_code, 200)
        key, reads = self.sub2api.keys[0], len(self.sub2api.gateway_reads())
        key["status"] = "disabled"
        response = self.read()
        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(len(self.sub2api.gateway_reads()), reads, "a revoked key is never presented again")
        self.assertNotIn("grok-4.7", response.text, "the earlier listing is not answered from memory")
        key["status"], key["group_id"], key["group"] = "active", 4, {"id": 4, "name": "Group four", "status": "active"}
        response = self.read()
        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(len(self.sub2api.gateway_reads()), reads, "a key moved to another group no longer serves this one")
        # Its new group is the exact match, and is read with that same key.
        self.assertEqual(self.read(4, 31).json(), {"models": OPTIONS})

    def test_admin_and_valid_ids_are_required_before_any_upstream_read(self):
        path = PATH % 3
        self.assertEqual(self.client.get(path, params={"key_id": 31}).status_code, 401)
        self.assertEqual(self.client.get(path, params={"key_id": 31}, headers={"Authorization": "Bearer not-the-helper-token"}).status_code, 401)
        for query in ("", "key_id=0", "key_id=-1", "key_id=abc", "key_id=31.5", "key_id=%d" % 2**63):
            with self.subTest(query=query):
                response = self.client.get(path + ("?" + query if query else ""), headers=self.auth)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertNotIn("abc", response.text)
        for group_id in (0, -3, 2**63):
            with self.subTest(group_id=group_id):
                response = self.client.get(PATH % group_id, params={"key_id": 31}, headers=self.auth)
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.sub2api.seen, [], "nothing upstream is read before the caller and both ids are found valid")

    def test_rate_limit_precedes_upstream_reads(self):
        for _ in range(30):
            self.assertEqual(self.read().status_code, 200)
        reads = len(self.sub2api.seen)
        response = self.read()
        self.assertEqual(response.status_code, 429, response.text)
        self.assertEqual(len(self.sub2api.seen), reads, "the limiter acts before any upstream read")

    def test_one_deadline_bounds_key_resolution_and_the_listing(self):
        short = self.open(timeout=0.05)
        self.addCleanup(short.__exit__, None, None, None)
        self.sub2api.delays["/v1/models"] = 0.6
        started, response = time.monotonic(), self.read(client=short)
        self.assertEqual(response.status_code, 504, response.text)
        self.assertEqual(response.json(), {"detail": "读取模型清单超时，请稍后重试"})
        self.assertLess(time.monotonic() - started, 0.5, "one deadline bounds the whole read")
        # Resolving the key is itself several management reads, under the same deadline.
        self.sub2api.delays = {"/api/v1/admin/users/1/api-keys": 0.6}
        started, response = time.monotonic(), self.read(client=short)
        self.assertEqual(response.status_code, 504, response.text)
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(len(self.sub2api.gateway_reads()), 1, "the key was never resolved, so the gateway was not asked again")

    def test_a_cold_catalog_is_not_waited_for(self):
        self.prices.models, self.prices.loaded_at = {}, None

        async def hang(request):
            await asyncio.sleep(5)
            return httpx.Response(500)

        self.prices.client = httpx.AsyncClient(transport=httpx.MockTransport(hang))
        started, response = time.monotonic(), self.read()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertLess(time.monotonic() - started, 0.5, "the names are not held up by the public catalog")
        models = {model["name"]: model for model in response.json()["models"]}
        self.assertEqual(models["grok-4.7"], {"name": "grok-4.7", "efforts": ["low", "high"], "default": "high", "source": "gateway"})
        self.assertEqual(models["o3"], {"name": "o3", "efforts": None, "default": None, "source": None})
        self.assertIsNone(self.prices.loaded_at, "the catalog is not fetched on the request's way")


class PausingUpstream(FakeUpstream):
    """A bound instance whose key resolution and gateway listing can be held mid-request while the
    test re-binds the helper to it through POST /connection."""

    def __init__(self):
        super().__init__()
        self.lookups, self.listings = [], []
        self.hold = None  # "resolve" or "list": where the next request waits
        self.entered = threading.Event()
        self._release = None

    async def benchmark_key(self, key_id, group_id):
        self.lookups.append((key_id, group_id))
        await self._wait("resolve")
        return ORDINARY_KEY

    async def list_models(self, api_key):
        self.listings.append(api_key)
        await self._wait("list")
        return [{"name": "held-model", "efforts": ["low", "high"], "default": "high"}]

    async def _wait(self, stage):
        if self.hold != stage:
            return
        loop, gate = asyncio.get_running_loop(), asyncio.Event()
        self._release = lambda: loop.call_soon_threadsafe(gate.set)
        self.entered.set()
        # Bounded, like any request: a test that fails before releasing must end, not wait here.
        await asyncio.wait_for(gate.wait(), 30)

    def release(self):
        if self._release is not None:
            self._release()


class NewCredential:
    """What POST /connection verifies the re-entered management key against."""

    async def request(self, method, path, params=None):
        return {"required": False}

    async def close(self):
        pass


HELD = {"name": "held-model", "efforts": ["low", "high"], "default": "high", "source": "gateway"}
JOB = {"key_id": 31, "group_id": 3, "model": "held-model", "api_format": "chat", "prompt": "Draw a clock."}


class BindingTests(unittest.TestCase):
    """Requests and gallery work in flight while the helper is re-bound: the same address, a
    re-entered management key, which is the only rebind a bound helper allows."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = bound_instance(db_path=self.temp.name + "/state.db")
        self.upstream = PausingUpstream()
        self.auth = {"Authorization": "Bearer " + HELPER_TOKEN}
        self.client = TestClient(create_app(self.config, upstream=self.upstream, store=Store(self.config.db_path), mailer=FakeMailer(),
                                            background=False, connector=lambda config: NewCredential()), raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def read(self):
        return self.client.get(PATH % 3, params={"key_id": 31}, headers=self.auth)

    def rebind(self, *keys):
        def change():
            for key in keys:
                connected = self.client.post("/_helper/api/admin/connection", json={"url": URL, "admin_key": key}, headers=self.auth)
                self.assertEqual(connected.status_code, 200, connected.text)
        return change

    def save_public_address(self):
        saved = self.client.put("/_helper/api/admin/menu-settings", json={"public_origin": "https://menus.example.test"}, headers=self.auth)
        self.assertEqual(saved.status_code, 200, saved.text)

    def while_held(self, stage, call, change):
        """Run `call` on another thread and `change()` on this one while it is held at `stage`,
        then let the call finish. Returns the future: its result is whatever the call returned or
        raised. The held call is released even when `change` fails, so a failing test ends here
        instead of waiting on its own thread forever."""
        self.upstream.hold = stage
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(call)
            try:
                self.assertTrue(self.upstream.entered.wait(10), "the request never reached " + stage)
                change()
            finally:
                self.upstream.hold = None
                self.upstream.release()
        return future

    def test_rebind_while_the_key_is_resolved_makes_no_gateway_call(self):
        response = self.while_held("resolve", self.read, self.rebind(OTHER_ADMIN_KEY)).result(20)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json(), {"detail": REBIND_MESSAGE})
        self.assertEqual(self.upstream.lookups, [(31, 3)])
        self.assertEqual(self.upstream.listings, [], "a key read under the previous binding is never presented to the gateway")

    def test_a_binding_changed_and_changed_back_still_counts_as_changed(self):
        # The original key re-entered: address and key look untouched afterwards, yet the key may
        # have been read from the binding in between. One count per rebind sees that; a comparison
        # of the two with what was captured cannot.
        response = self.while_held("resolve", self.read, self.rebind(OTHER_ADMIN_KEY, ADMIN_KEY)).result(20)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.upstream.listings, [])

    def test_rebind_while_the_listing_is_read_drops_that_answer(self):
        response = self.while_held("list", self.read, self.rebind(OTHER_ADMIN_KEY)).result(20)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertNotIn("held-model", response.text)
        self.assertEqual(self.upstream.listings, [ORDINARY_KEY])
        # What follows is read under the new binding.
        self.assertEqual(self.read().json(), {"models": [HELD]})
        self.assertEqual(self.upstream.listings, [ORDINARY_KEY, ORDINARY_KEY])

    def generate(self):
        return self.client.portal.call(self.client.app.state.gallery.generate, dict(JOB))

    def test_no_paid_request_is_sent_when_rebound_while_the_key_is_resolved(self):
        with patch("helper.app.generate_artwork", new=AsyncMock()) as send:
            future = self.while_held("resolve", self.generate, self.rebind(OTHER_ADMIN_KEY))
        with self.assertRaises(GenerationFailure) as raised:
            future.result(20)
        self.assertEqual((raised.exception.code, raised.exception.detail, str(raised.exception)),
                         ("key_lookup", "lookup binding changed", FAILURE_MESSAGES["key_lookup"]))
        self.assertEqual(send.await_count, 0, "the request is stopped before anything is sent")
        self.assertEqual(self.upstream.lookups, [(31, 3)])

    def test_no_paid_request_after_a_binding_changed_and_changed_back(self):
        # Address and key are the ones captured, so only the count can tell: nothing is sent.
        with patch("helper.app.generate_artwork", new=AsyncMock()) as send:
            future = self.while_held("resolve", self.generate, self.rebind(OTHER_ADMIN_KEY, ADMIN_KEY))
        with self.assertRaises(GenerationFailure) as raised:
            future.result(20)
        self.assertEqual(raised.exception.code, "key_lookup")
        self.assertEqual(send.await_count, 0)

    def test_the_paid_request_keeps_the_binding_the_key_was_read_under(self):
        with patch("helper.app.generate_artwork", new=AsyncMock(return_value={"kind": "svg"})) as send:
            self.assertEqual(self.generate(), {"kind": "svg"})
        (bound, selection), _ = send.await_args
        self.assertEqual((bound.sub2api_url, bound.sub2api_admin_key), (URL, ADMIN_KEY))
        self.assertEqual((selection.api_key, selection.model, selection.prompt), (ORDINARY_KEY, "held-model", JOB["prompt"]))

    def test_public_address_change_while_resolving_does_not_stop_the_request(self):
        with patch("helper.app.generate_artwork", new=AsyncMock(return_value={"kind": "svg"})) as send:
            self.assertEqual(self.while_held("resolve", self.generate, self.save_public_address).result(20), {"kind": "svg"})
        (bound, _), _ = send.await_args
        self.assertEqual((bound.sub2api_url, bound.sub2api_admin_key), (URL, ADMIN_KEY))


if __name__ == "__main__":
    unittest.main()

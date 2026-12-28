"""可用模型: per-group gateway listings, public model facts, and where each feature page is shown."""

import asyncio
from copy import deepcopy
from datetime import date
from unittest.mock import AsyncMock, patch
import hashlib
import json
import tempfile
import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx

from helper.app import MENU_ICONS, MODULE_NAMES, create_app
from helper.config import Config
from helper.model_catalog import (ModelCatalog, model_profile, official_missing_fields,
                                  prune_custom_with_official, reasoning_levels)
from helper.pricing_catalog import CustomPrices, PriceCatalog
from helper.schemas import ModuleVisibility, Modules
from helper.store import Store
from helper.upstream import Upstream, UpstreamError
try:
    from tests.test_app import FakeMailer, FakeUpstream
    from tests.test_connection import Candidate
except ModuleNotFoundError:
    from test_app import FakeMailer, FakeUpstream
    from test_connection import Candidate


# Shapes copied from the public price catalog (Wei-Shaw/model-price-repo).
CATALOG = {
    "gpt-5.2": {"mode": "responses", "litellm_provider": "openai", "input_cost_per_token": 1.25e-6, "output_cost_per_token": 1e-5,
                "cache_read_input_token_cost": 1.25e-7, "max_input_tokens": 400000, "max_output_tokens": 128000,
                "supported_modalities": ["text", "image"], "supported_output_modalities": ["text"],
                "supports_reasoning": True, "supports_minimal_reasoning_effort": False, "supports_none_reasoning_effort": True,
                "supports_xhigh_reasoning_effort": True, "default_reasoning_effort": "none"},
    "o3": {"mode": "chat", "input_cost_per_token": 2e-6, "output_cost_per_token": 8e-6, "max_input_tokens": 200000,
           "supports_reasoning": True, "supports_minimal_reasoning_effort": False, "supports_none_reasoning_effort": False},
    "claude-opus-4-5": {"mode": "chat", "input_cost_per_token": 5e-6, "output_cost_per_token": 2.5e-5,
                        "max_input_tokens": 200000, "max_output_tokens": 64000, "supports_reasoning": True, "supports_vision": True},
    "gpt-image-1": {"mode": "image_generation", "input_cost_per_token": 5e-6, "output_cost_per_token": 4e-5,
                    "supported_modalities": ["text", "image"], "supported_output_modalities": ["image"]},
    "text-embedding-3-small": {"mode": "embedding", "input_cost_per_token": 2e-8, "max_input_tokens": 8191},
    "deepseek-chat": {"mode": "chat", "input_cost_per_token": 0, "output_cost_per_token": 0},
    "gpt-5.2-2026-01-15": {"input_cost_per_token": 9e-9},
    "legacy-flagship": {"alias_of": "gpt-5.2"},
}
KEY_THREE, KEY_FOUR, KEY_FIVE = "group-three-key-server-only", "group-four-key-server-only", "group-five-key-server-only"
GROK_ITEM = {"id": "grok-4.7", "object": "model", "reasoningEffort": "high",
             "reasoningEfforts": [{"value": "low", "label": "Low"}, {"value": "medium", "label": "Medium"},
                                  {"value": "high", "label": "High", "default": True}, {"value": "xhigh", "label": "xHigh"},
                                  {"value": "turbo", "label": "Invented"}]}
# What Upstream.list_models returns for each key, and the raw gateway bodies behind them.
LISTINGS = {
    KEY_THREE: [{"name": "gpt-5.2"}, {"name": "o3"}, {"name": "grok-4.7"}],
    KEY_FOUR: [],
    KEY_FIVE: [{"name": "grok-4.7", "efforts": ["low", "medium", "high", "xhigh"], "default": "high"}, {"name": "unknown-custom-model"}],
}
RAW = {
    KEY_THREE: {"object": "list", "data": [{"id": "gpt-5.2"}, {"id": " o3 "}, {"id": "gpt-5.2"},
                                          {"id": "grok-4.7", "owned_by": "openai", "secret": "channel-internal"}]},
    KEY_FOUR: {"object": "list", "data": []},
    KEY_FIVE: {"object": "list", "data": [GROK_ITEM, {"id": "unknown-custom-model"}]},
}
GROUPS = {"benchmark": False, "pricing": False, "ranking": False, "catalog": False, "operations": False, "guide": False, "polls": False}  # every module off


class ListingTests(unittest.IsolatedAsyncioTestCase):
    async def adapter(self, reply):
        seen = []

        def handler(request):
            seen.append(request)
            return reply(request) if callable(reply) else reply

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        return Upstream(SimpleNamespace(upstream_url="https://upstream.test", admin_key="admin-secret-never-sent", timezone="Asia/Shanghai"), client), seen

    async def test_listing_uses_only_the_ordinary_key_and_keeps_gateway_order_without_duplicates(self):
        adapter, seen = await self.adapter(httpx.Response(200, json=RAW[KEY_THREE]))
        models = await adapter.list_models(KEY_THREE)
        self.assertEqual(models, LISTINGS[KEY_THREE])
        self.assertEqual((seen[0].method, seen[0].url.path, seen[0].url.query), ("GET", "/v1/models", b""))
        self.assertEqual(seen[0].headers["authorization"], "Bearer " + KEY_THREE)
        self.assertNotIn("x-api-key", seen[0].headers)
        self.assertNotIn("channel-internal", json.dumps(models))

    async def test_every_raw_listing_parses_to_its_adapter_shape(self):
        # The fake upstream used by the API tests answers in this adapter shape.
        for key, raw in RAW.items():
            with self.subTest(key=key):
                adapter, _ = await self.adapter(httpx.Response(200, json=raw))
                self.assertEqual(await adapter.list_models(key), LISTINGS[key])

    async def test_oauth_image_alias_and_window_metadata_stay_within_the_public_projection(self):
        # v0.2.30: a pinned /v1/models can include both image aliases and Codex windows.
        rows = [{"id": "custom-img", "owned_by": "openai"},
                {"id": "gpt-6.3-astra", "context_window": 272000, "max_context_window": 1050000},
                {"id": "gpt-image-2"}, {"id": "custom-img"}]
        adapter, seen = await self.adapter(httpx.Response(200, json={"object": "list", "data": rows}))
        listed = await adapter.list_models(KEY_THREE)
        self.assertEqual(listed, [{"name": name} for name in ("custom-img", "gpt-6.3-astra", "gpt-image-2")])
        self.assertEqual(model_profile(None, listed[0])["output_modalities"], [])
        # A gateway window is not a verified max_input_tokens or an output limit.
        profile = model_profile(None, listed[1])
        self.assertIsNone(profile["context_tokens"])
        self.assertIsNone(profile["max_output_tokens"])
        self.assertEqual([r.url.path for r in seen], ["/v1/models"])

    async def test_empty_listing_is_a_valid_answer(self):
        adapter, _ = await self.adapter(httpx.Response(200, json={"object": "list", "data": []}))
        self.assertEqual(await adapter.list_models("k"), [])

    async def test_grok_reasoning_efforts_come_from_the_gateway(self):
        adapter, _ = await self.adapter(httpx.Response(200, json={"data": [GROK_ITEM]}))
        self.assertEqual(await adapter.list_models("k"), [{"name": "grok-4.7", "efforts": ["low", "medium", "high", "xhigh"], "default": "high"}])

    async def test_pinned_codex_manifest_is_read_by_slug_with_its_levels(self):
        manifest = {"models": [{"slug": "gpt-5.3-codex", "display_name": "GPT-5.3 Codex",
                                "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "low"}, {"effort": "high"}],
                                "default_reasoning_level": {"effort": "medium"}},
                               {"slug": "gpt-5.3-codex"}]}
        adapter, _ = await self.adapter(httpx.Response(200, json=manifest))
        self.assertEqual(await adapter.list_models("k"), [{"name": "gpt-5.3-codex", "efforts": ["low", "medium", "high"], "default": "medium"}])

    async def test_codex_astra_string_default_and_standard_efforts(self):
        # v0.2.29 codex_gpt63_astra.json: the default is a string. Codex-specific modes
        # aren't ordinary reasoning_effort choices for a gallery model request.
        levels = ['low', 'medium', 'high', 'xhigh', 'max']
        row = {'slug': 'gpt-6.3-astra', 'default_reasoning_level': 'low',
               'supported_reasoning_levels': [{'effort': level} for level in [*levels, 'ultra', 'persistent']]}
        adapter, _ = await self.adapter(httpx.Response(200, json={'models': [row]}))
        listed, = await adapter.list_models('k')
        self.assertEqual(listed, {'name': row['slug'], 'efforts': levels, 'default': 'low'})
        self.assertEqual(model_profile(None, listed)['reasoning'], {'supported': True, 'efforts': levels, 'default': 'low'})
        self.assertEqual(Upstream.listed_efforts({**row, 'default_reasoning_level': 'minimal'}), {'efforts': levels})

    async def test_unrecognised_effort_shapes_state_nothing(self):
        for item in ({"id": "m", "supported_reasoning_efforts": "high"}, {"id": "m", "reasoningEfforts": [{"value": "ultra"}]},
                     {"id": "m", "reasoningEfforts": "high"}, {"id": "m", "reasoningEfforts": [42, None]}):
            with self.subTest(item=item):
                adapter, _ = await self.adapter(httpx.Response(200, json={"data": [item]}))
                self.assertEqual(await adapter.list_models("k"), [{"name": "m"}])

    async def test_incompatible_listings_are_rejected_instead_of_partially_shown(self):
        for payload in ({}, {"data": None}, {"data": {}}, {"data": [None]}, {"data": [{"slug": "a"}, "x"]}, {"data": [{"id": 7}]},
                        {"data": [{"id": "  "}]}, {"data": [{}]}, {"data": [{"id": "x" * 201}]}, {"models": [{"name": "no slug"}]}):
            with self.subTest(payload=payload):
                adapter, _ = await self.adapter(httpx.Response(200, json=payload))
                with self.assertRaises(UpstreamError):
                    await adapter.list_models("k")

    async def test_gateway_refusal_keeps_its_status_and_never_echoes_the_body(self):
        adapter, _ = await self.adapter(httpx.Response(403, json={"error": {"code": "SUBSCRIPTION_NOT_FOUND", "message": "secret upstream detail"}}))
        with self.assertRaises(UpstreamError) as caught:
            await adapter.list_models("k")
        self.assertEqual(caught.exception.status, 403)
        self.assertNotIn("secret upstream detail", caught.exception.detail)

    async def test_a_missing_key_never_reaches_upstream(self):
        adapter, seen = await self.adapter(httpx.Response(200, json={"data": []}))
        with self.assertRaises(UpstreamError):
            await adapter.list_models("  ")
        self.assertEqual(seen, [])

    async def test_admin_model_keys_delegate_to_the_existing_key_resolution(self):
        adapter, _ = await self.adapter(httpx.Response(200, json={}))
        keys = [{"id": 31, "key": "k", "group_id": 3}]
        adapter._benchmark_keys = lambda: asyncio.sleep(0, result=keys)
        self.assertEqual(await adapter.admin_model_keys(), keys)

    async def test_available_group_rows_keep_how_each_group_is_billed(self):
        # The price page judges only a group billed by usage, so the adapter must not drop the billing type.
        envelope = {"code": 0, "message": "success", "data": [
            {"id": 3, "name": "S", "subscription_type": "subscription", "rate_multiplier": 1.5, "secret": "x"},
            {"id": 4, "name": "T", "subscription_type": "standard"}]}
        adapter, seen = await self.adapter(httpx.Response(200, json=envelope))
        rows = await adapter.available_group_rows("user-jwt")
        self.assertEqual((seen[0].method, seen[0].url.path, seen[0].headers["authorization"]), ("GET", "/api/v1/groups/available", "Bearer user-jwt"))
        self.assertNotIn("x-api-key", seen[0].headers)
        self.assertEqual(rows, [{"id": 3, "name": "S", "platform": None, "status": None, "rate_multiplier": 1.5, "subscription_type": "subscription"},
                                {"id": 4, "name": "T", "platform": None, "status": None, "rate_multiplier": None, "subscription_type": "standard"}])
        self.assertNotIn("secret", json.dumps(rows))


class ProfileTests(unittest.TestCase):
    def test_levels_follow_the_public_catalogs_own_rule_without_none(self):
        self.assertEqual(reasoning_levels(CATALOG["gpt-5.2"]), ["low", "medium", "high", "xhigh"])
        self.assertEqual(reasoning_levels(CATALOG["o3"]), ["low", "medium", "high"])
        self.assertIsNone(reasoning_levels(CATALOG["claude-opus-4-5"]), "supports_reasoning alone publishes no levels")
        self.assertEqual(reasoning_levels(CATALOG["deepseek-chat"]), [])
        self.assertEqual(reasoning_levels({}), [])
        self.assertEqual(reasoning_levels({"supports_reasoning": False, "supports_xhigh_reasoning_effort": True}), [])
        self.assertEqual(reasoning_levels({"supports_xhigh_reasoning_effort": True}), ["minimal", "low", "medium", "high", "xhigh"],
                         "a level flag implies reasoning, and none is never published")
        self.assertEqual(reasoning_levels({"supports_reasoning": True, "supports_low_reasoning_effort": False, "supports_max_reasoning_effort": True}),
                         ["minimal", "medium", "high", "max"])
        self.assertEqual(reasoning_levels({"supports_reasoning": True, "reasoning_effort_levels": ["high", "low", "bogus", {"effort": "low"}]}), ["low", "high"])
        for entry in ({"supports_reasoning": True, "reasoning_effort_levels": ["none"]}, {"supports_reasoning": True, "reasoning_effort_levels": ["none", "bogus"]}):
            self.assertIsNone(reasoning_levels(entry), "only none: no other level is invented, and the model still reasons")
        self.assertEqual(reasoning_levels({"supports_reasoning": True, "reasoning_effort_levels": ["bogus"]}), [])

    def test_profile_reports_only_what_the_catalog_states(self):
        full = model_profile(CATALOG["gpt-5.2"], {"name": "gpt-5.2"})
        self.assertEqual(full, {"name": "gpt-5.2", "known": True, "mode": "responses", "input_modalities": ["text", "image"],
                                "output_modalities": ["text"], "reasoning": {"supported": True, "default": None,
                                "efforts": ["low", "medium", "high", "xhigh"]}, "context_tokens": 400000, "max_output_tokens": 128000,
                                "price": {"input": 1.25, "output": 10.0, "cache_read": 0.125, "cache_write": None}, "price_source": "catalog"})
        claude = model_profile(CATALOG["claude-opus-4-5"], {"name": "claude-opus-4-5"})
        self.assertEqual(claude["input_modalities"], ["text", "image"], "a vision flag still states the image input")
        self.assertEqual(claude["output_modalities"], [], "a missing output list states nothing")
        self.assertEqual(claude["reasoning"], {"supported": True, "efforts": None, "default": None})
        self.assertEqual(model_profile(CATALOG["deepseek-chat"], {"name": "deepseek-chat"})["reasoning"], {"supported": False, "efforts": [], "default": None})
        image = model_profile(CATALOG["gpt-image-1"], {"name": "gpt-image-1"})
        self.assertEqual((image["mode"], image["output_modalities"]), ("image_generation", ["image"]))
        self.assertEqual(model_profile(CATALOG["text-embedding-3-small"], {"name": "text-embedding-3-small"})["reasoning"],
                         {"supported": False, "efforts": [], "default": None}, "an entry without reasoning facts accepts no effort level")
        self.assertEqual(model_profile({"supported_modalities": ["text", "hologram"]}, {"name": "m"})["input_modalities"], ["text"])

    def test_unknown_models_carry_no_invented_facts(self):
        self.assertEqual(model_profile(None, {"name": "private-finetune"}), {
            "name": "private-finetune", "known": False, "mode": None, "input_modalities": [], "output_modalities": [],
            "reasoning": None, "context_tokens": None, "max_output_tokens": None, "price": None, "price_source": None})

    def test_gateway_levels_win_over_the_public_catalog(self):
        listed = {"name": "grok-4.7", "efforts": ["low", "medium", "high", "xhigh"], "default": "high"}
        self.assertEqual(model_profile(CATALOG["o3"], listed)["reasoning"], {"supported": True, "default": "high", "efforts": listed["efforts"]})
        self.assertEqual(model_profile(None, listed)["reasoning"], {"supported": True, "default": "high", "efforts": listed["efforts"]})

    def test_gateway_levels_lose_none_as_well(self):
        base = {"name": "m"}
        self.assertEqual(model_profile(None, base | {"efforts": ["none", "low"], "default": "none"})["reasoning"],
                         {"supported": True, "efforts": ["low"], "default": None})
        self.assertEqual(model_profile(CATALOG["o3"], base | {"efforts": ["none"], "default": "none"})["reasoning"],
                         {"supported": True, "efforts": None, "default": None}, "only none from the gateway: it still reasons, no level is invented")

    def test_a_default_outside_the_published_levels_is_dropped(self):
        self.assertIsNone(model_profile({**CATALOG["o3"], "default_reasoning_effort": "none"}, {"name": "o3"})["reasoning"]["default"])
        self.assertIsNone(model_profile({**CATALOG["o3"], "default_reasoning_effort": {"effort": "high"}}, {"name": "o3"})["reasoning"]["default"])
        self.assertIsNone(model_profile(CATALOG["o3"], {"name": "o3", "efforts": ["low"], "default": "high"})["reasoning"]["default"])

    def test_prices_are_public_reference_prices_per_million_or_absent(self):
        self.assertEqual(model_profile(CATALOG["gpt-image-1"], {"name": "gpt-image-1"})["price"], {"input": 5.0, "output": 40.0, "cache_read": None, "cache_write": None})
        self.assertEqual(model_profile(CATALOG["gpt-image-1"], {"name": "gpt-image-1"})["price_source"], "catalog")
        self.assertEqual(model_profile({"mode": "chat"}, {"name": "m"}), {"name": "m", "known": True, "mode": "chat", "input_modalities": [],
                         "output_modalities": [], "reasoning": {"supported": False, "efforts": [], "default": None}, "context_tokens": None,
                         "max_output_tokens": None, "price": None, "price_source": None})
        without = model_profile(CATALOG["gpt-5.2"], {"name": "gpt-5.2"}, include_price=False, custom=CustomPrices({"gpt-5.2": {"input": "9"}}))
        self.assertNotIn("price", without, "a switched-off price setting removes the field instead of nulling it")
        self.assertNotIn("price_source", without, "and its provenance with it")

    def test_entered_prices_stand_in_where_the_public_catalog_has_none(self):
        custom = CustomPrices({"private-finetune": {"input": "1.5", "output": None, "cache_read": "0.2", "cache_write": 0},
                               "gpt-image-1": {"input": "9", "output": "9", "cache_read": "1", "cache_write": "1"},
                               "gpt-5.2-2026-01-15": {"input": "3", "output": "4"}, "o3": {"input": "7"}, "text-embedding-3-small": {"input": "7"}})
        entered = model_profile(None, {"name": "private-finetune"}, custom=custom)
        self.assertEqual((entered["price"], entered["price_source"], entered["known"]),
                         ({"input": 1.5, "output": None, "cache_read": 0.2, "cache_write": 0.0}, "custom", False))
        self.assertEqual((entered["mode"], entered["reasoning"], entered["context_tokens"]), (None, None, None), "an entered price states no other fact")
        # A public price is taken whole and wins; it is never completed from the entered one, category by category.
        public = model_profile(CATALOG["gpt-image-1"], {"name": "gpt-image-1"}, custom=custom)
        self.assertEqual((public["price"], public["price_source"]), ({"input": 5.0, "output": 40.0, "cache_read": None, "cache_write": None}, "catalog"))
        dated = model_profile(CATALOG["gpt-5.2-2026-01-15"], {"name": "gpt-5.2-2026-01-15"}, custom=custom)
        self.assertEqual((dated["price_source"], dated["price"]), ("catalog", {"input": 0.009, "output": None, "cache_read": None, "cache_write": None}))
        self.assertEqual(model_profile(CATALOG["o3"], {"name": "openai/o3"}, custom=custom)["price_source"], "catalog")
        self.assertEqual(model_profile(CATALOG["text-embedding-3-small"], {"name": "text-embedding-3-small"}, custom=custom)["price_source"], "catalog")
        # An entry without any price, or a model the catalog does not know, takes the entered price, matched the same way.
        self.assertEqual(model_profile({"mode": "chat"}, {"name": "gpt-5.2-2026-01-15"}, custom=custom)["price"], {"input": 3.0, "output": 4.0, "cache_read": None, "cache_write": None})
        self.assertEqual(model_profile(CATALOG["claude-opus-4-5"], {"name": "provider/legacy-flagship"}, custom=custom)["price_source"], "catalog")
        self.assertIsNone(model_profile(None, {"name": "unknown-custom-model"}, custom=custom)["price"])
        self.assertIsNone(model_profile(None, {"name": "private-finetune"}, custom=CustomPrices({}))["price"])
        self.assertIsNone(model_profile(None, {"name": "private-finetune"})["price"])

    def test_price_catalog_exposes_entries_without_prices_and_keeps_lookup_semantics(self):
        catalog = PriceCatalog("")
        catalog.models = {name.lower(): entry for name, entry in CATALOG.items()}
        self.assertEqual(catalog.entry_for("GPT-5.2-2026-01-15")["input_cost_per_token"], 9e-9)
        self.assertEqual(catalog.entry_for("openai/o3")["max_input_tokens"], 200000)
        self.assertEqual(catalog.entry_for("legacy-flagship")["mode"], "responses", "aliases resolve to their target")
        self.assertEqual(catalog.entry_for("deepseek-chat")["mode"], "chat")
        self.assertIsNone(catalog.entry_for("nothing-here"))
        self.assertEqual(catalog.lookup("openai/o3"), {"input": 2.0, "output": 8.0, "cache_read": None, "cache_write": None})
        self.assertEqual(catalog.lookup("legacy-flagship")["output"], 10.0)
        self.assertEqual(catalog.lookup("deepseek-chat"), {"input": 0, "output": 0, "cache_read": None, "cache_write": None})
        self.assertIsNone(catalog.lookup("nothing-here"))


class FakeKeys:
    """The two upstream calls the catalog makes, with a controllable clock."""

    def __init__(self):
        self.now = 1000.0
        self.reads = []
        self.key_reads = 0
        self.keys = [{"key": KEY_THREE, "id": 31, "group_id": 3}, {"key": KEY_FOUR, "id": 41, "group_id": 4}, {"key": KEY_FIVE, "id": 51, "group_id": 5}]
        self.key_error = None
        self.answers = {key: deepcopy(value) for key, value in LISTINGS.items()}
        self.gate = None

    def clock(self):
        return self.now

    async def admin_model_keys(self):
        self.key_reads += 1
        if self.key_error:
            raise self.key_error
        return deepcopy(self.keys)

    async def list_models(self, api_key):
        self.reads.append(api_key)
        answer = deepcopy(self.answers[api_key])  # fixed when the request is made, as upstream would
        if self.gate is not None:
            await self.gate.acquire()
        if isinstance(answer, Exception):
            raise answer
        return answer


def group(group_id):
    return {"id": group_id, "name": "Group %d" % group_id, "platform": "openai"}


class CatalogCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fake = FakeKeys()
        self.catalog = ModelCatalog(self.fake, clock=self.fake.clock, keys_ttl=60, failure_ttl=60, timeout=0.05)

    async def test_each_group_is_read_with_its_own_key_and_listing_states_are_distinct(self):
        listings = await self.catalog.listings([group(3), group(4), group(5), group(6)])
        self.assertEqual(listings[3]["status"], "ok")
        self.assertEqual([model["name"] for model in listings[3]["models"]], ["gpt-5.2", "o3", "grok-4.7"])
        self.assertEqual(listings[4]["status"], "empty", "an empty gateway list is not a failure")
        self.assertEqual(listings[5]["models"][0]["default"], "high")
        self.assertEqual(listings[6]["status"], "unavailable")
        self.assertIn("管理员模型 Key", listings[6]["note"])
        self.assertEqual(listings[6]["models"], [])
        self.assertNotIn("server-only", json.dumps(listings))
        self.assertTrue(all(listings[group_id]["updated_at"] for group_id in (3, 4, 5)), "a listing remembers when it was read")
        self.assertIsNone(listings[6]["updated_at"])

    async def test_only_requested_groups_are_read_and_fresh_listings_are_reused(self):
        await self.catalog.listings([group(3)])
        self.assertEqual(self.fake.reads, [KEY_THREE], "a visitor's request never reads other groups")
        await self.catalog.listings([group(3), group(4)])
        self.assertEqual(self.fake.reads, [KEY_THREE, KEY_FOUR])
        self.fake.now += 299
        await self.catalog.listings([group(3), group(4)])
        self.assertEqual(self.fake.reads, [KEY_THREE, KEY_FOUR])
        self.fake.now += 1
        await self.catalog.listings([group(3)])
        self.assertEqual(self.fake.reads, [KEY_THREE, KEY_FOUR, KEY_THREE])

    async def test_expired_directory_is_single_flight_and_its_ttl_starts_on_completion(self):
        await self.catalog.listings([group(3)])
        self.fake.now += 60
        started, release = asyncio.Event(), asyncio.Event()
        original = self.fake.admin_model_keys

        async def delayed():
            started.set()
            await release.wait()
            return await original()

        self.fake.keys = []
        self.fake.admin_model_keys = delayed
        first = asyncio.create_task(self.catalog.listings([group(3)]))
        await asyncio.wait_for(started.wait(), 1)
        second = asyncio.create_task(self.catalog.listings([group(3)], quick=True))
        try:
            await asyncio.sleep(0)  # let the second caller reach the directory lock
            self.assertFalse(second.done(), "never serve a cached listing while its key is being rechecked")
            self.fake.now += 70
        finally:
            release.set()
        for result in await asyncio.gather(first, second):
            self.assertEqual((result[3]['status'], result[3]['models']), ('unavailable', []))
        await self.catalog.listings([group(3)])
        self.assertEqual((self.fake.key_reads, len(self.fake.reads)), (2, 1))

    async def test_queued_and_inflight_reads_cannot_use_a_changed_directory(self):
        catalog = ModelCatalog(self.fake, clock=self.fake.clock, concurrency=1)
        started, release = asyncio.Event(), asyncio.Event()
        original = self.fake.list_models
        calls = []

        async def delayed(key):
            calls.append(key)
            if len(calls) == 1:
                started.set()
                await release.wait()
                return [{'name': 'discarded-model'}]
            return await original(key)

        self.fake.list_models = delayed
        request = asyncio.create_task(catalog.listings([group(3), group(4)]))
        await asyncio.wait_for(started.wait(), 1)
        try:
            self.fake.keys[0]['group_id'] = 7  # first key moved while its gateway call was in flight
            self.fake.keys.pop(1)  # second key revoked while queued
            self.fake.now += 60
            await catalog.listings([group(6)])  # publish the changed directory without using the gate
        finally:
            release.set()
        rows = await asyncio.wait_for(request, 1)
        self.assertEqual(calls, [KEY_THREE])
        self.assertEqual([row['models'] for row in rows.values()], [[], []])
        self.assertFalse(catalog._entries)
        self.assertFalse(catalog._failures)

    async def test_rebind_while_a_group_waits_for_the_gateway_slot(self):
        catalog = ModelCatalog(self.fake, clock=self.fake.clock, concurrency=1)
        started, release = asyncio.Event(), asyncio.Event()
        original = self.fake.list_models

        async def delayed(key):
            answer = await original(key)
            if key == KEY_THREE:
                started.set()
                await release.wait()
            return answer

        self.fake.list_models = delayed
        request = asyncio.create_task(catalog.listings([group(3), group(4)]))
        await asyncio.wait_for(started.wait(), 1)
        catalog.clear()
        self.fake.keys = [{'id': 51, 'group_id': 4, 'key': KEY_FIVE}]
        release.set()
        rows = await asyncio.wait_for(request, 1)
        self.assertEqual(self.fake.reads, [KEY_THREE, KEY_FIVE])
        self.assertEqual(rows[3]['models'], [])
        self.assertEqual(rows[4]['models'], LISTINGS[KEY_FIVE])

    async def test_quick_does_not_treat_a_stale_listing_as_a_fresh_hit(self):
        await self.catalog.listings([group(3)])
        self.fake.now += 300
        self.fake.answers[KEY_THREE] = UpstreamError('offline', 502)
        self.assertTrue((await self.catalog.listings([group(3)]))[3]['stale'])
        rows = await self.catalog.listings([group(3), group(4)], quick=True)
        self.assertEqual((rows[3]['stale'], rows[4]['status']), (True, 'empty'))
        self.assertEqual(self.fake.reads, [KEY_THREE, KEY_THREE, KEY_FOUR])

    async def test_adding_or_reordering_backup_keys_keeps_a_fresh_listing(self):
        await self.catalog.listings([group(3)])
        self.fake.keys.insert(0, {'id': 32, 'group_id': 3, 'key': KEY_FOUR})
        for _ in range(2):
            self.fake.now += 60
            rows = await self.catalog.listings([group(3)], quick=True)
            self.assertEqual(rows[3]['models'], LISTINGS[KEY_THREE])
            self.fake.keys.reverse()
        self.assertEqual(self.fake.reads, [KEY_THREE])

    async def test_negative_cache_does_not_outlive_a_replaced_key(self):
        catalog = ModelCatalog(self.fake, clock=self.fake.clock, keys_ttl=10)
        self.fake.answers[KEY_THREE] = UpstreamError('refused', 403)
        self.assertEqual((await catalog.listings([group(3)]))[3]['status'], 'unavailable')
        # Key material replaced, id retained, refusal still within its 60s TTL.
        self.fake.keys[0]['key'] = KEY_FIVE
        self.fake.now += 10
        rows = await catalog.listings([group(3)])
        self.assertEqual(rows[3]['models'], LISTINGS[KEY_FIVE])
        self.assertEqual(self.fake.reads, [KEY_THREE, KEY_FIVE])

    async def test_concurrent_views_share_one_refresh_per_group(self):
        self.fake.gate = asyncio.Semaphore(0)
        catalog = ModelCatalog(self.fake, clock=self.fake.clock, timeout=30)
        tasks = [asyncio.create_task(catalog.listings([group(3), group(5)])) for _ in range(10)]
        await asyncio.sleep(0.02)
        self.assertEqual(sorted(self.fake.reads), [KEY_FIVE, KEY_THREE])
        [self.fake.gate.release() for _ in range(2)]
        results = await asyncio.gather(*tasks)
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(len(self.fake.reads), 2)
        self.assertEqual(results[0][3]["status"], "ok")

    async def test_cancel_after_one_key_refuses_cannot_revive_its_stale_listing(self):
        self.fake.keys.append({'id': 32, 'group_id': 3, 'key': KEY_FOUR})
        await self.catalog.listings([group(3)])
        self.fake.now += 300
        started = asyncio.Event()

        async def list_models(key):
            if key == KEY_THREE:
                raise UpstreamError('refused', 403)
            started.set()
            await asyncio.Event().wait()

        self.fake.list_models = list_models
        request = asyncio.create_task(self.catalog.listings([group(3)]))
        await asyncio.wait_for(started.wait(), 1)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        self.fake.list_models = AsyncMock(side_effect=UpstreamError('offline', 502))
        row = (await self.catalog.listings([group(3)]))[3]
        self.assertEqual((row['models'], row['status'], row['stale']), ([], 'unavailable', False))

    async def test_a_refusal_never_falls_back_to_an_older_listing_and_is_not_retried_at_once(self):
        await self.catalog.listings([group(3)])
        self.fake.answers[KEY_THREE] = UpstreamError("refused", 403)
        self.fake.now += 300
        listing = (await self.catalog.listings([group(3)]))[3]
        self.assertEqual((listing["status"], listing["stale"], listing["models"]), ("unavailable", False, []))
        self.assertIn("有效订阅", listing["note"])
        await self.catalog.listings([group(3)])
        self.assertEqual(len(self.fake.reads), 2, "a refusal is remembered for the failure TTL")
        self.fake.now += 60
        self.fake.answers[KEY_THREE] = deepcopy(LISTINGS[KEY_THREE])
        self.assertEqual((await self.catalog.listings([group(3)]))[3]["status"], "ok")

    async def test_a_transient_failure_may_serve_the_last_listing_of_the_same_key_as_stale(self):
        await self.catalog.listings([group(3)])
        first = (await self.catalog.listings([group(3)]))[3]
        self.fake.now += 300
        self.fake.answers[KEY_THREE] = UpstreamError("无法连接 sub2api", 502)
        listing = (await self.catalog.listings([group(3)]))[3]
        self.assertEqual((listing["status"], listing["stale"], listing["updated_at"]), ("ok", True, first["updated_at"]))
        self.assertEqual([model["name"] for model in listing["models"]], ["gpt-5.2", "o3", "grok-4.7"])
        self.assertEqual(listing["note"], "无法连接 sub2api")
        self.fake.now += 60
        hung = []
        async def hang(api_key):
            hung.append(api_key)
            await asyncio.sleep(1)
        self.fake.list_models = hang
        self.assertEqual((await self.catalog.listings([group(3)]))[3]["stale"], True, "a timeout also keeps the last listing")
        self.assertEqual((await self.catalog.listings([group(3)]))[3]["note"], "读取模型清单超时，请稍后重试")
        self.assertEqual(hung, [KEY_THREE], "the remembered outcome covers the second view")

    async def test_a_first_time_transient_failure_is_unavailable_until_it_recovers(self):
        self.fake.answers[KEY_THREE] = UpstreamError("无法连接 sub2api", 502)
        listing = (await self.catalog.listings([group(3)]))[3]
        self.assertEqual((listing["status"], listing["stale"], listing["note"]), ("unavailable", False, "无法连接 sub2api"))
        self.assertEqual(self.fake.reads, [KEY_THREE])
        self.fake.now += 60
        self.fake.answers[KEY_THREE] = deepcopy(LISTINGS[KEY_THREE])
        self.assertEqual((await self.catalog.listings([group(3)]))[3]["status"], "ok")

    async def test_unreadable_administrator_keys_are_reported_once_and_retried_after_the_key_ttl(self):
        self.fake.key_error = UpstreamError("请先在 sub2api 管理界面完成部署与运营确认", 423)
        listing = (await self.catalog.listings([group(3)]))[3]
        self.assertEqual((listing["status"], listing["note"]), ("unavailable", "请先在 sub2api 管理界面完成部署与运营确认"))
        await self.catalog.listings([group(3)])
        self.assertEqual((self.fake.key_reads, self.fake.reads), (1, []))
        self.fake.now += 60
        self.fake.key_error = None
        self.assertEqual((await self.catalog.listings([group(3)]))[3]["status"], "ok")

    async def test_a_listing_never_outlives_the_key_that_produced_it(self):
        await self.catalog.listings([group(3)])
        self.fake.keys = [{"key": "replacement-key-server-only", "id": 32, "group_id": 3}]
        self.fake.answers["replacement-key-server-only"] = [{"name": "new-model"}]
        self.fake.now += 61  # the administrator's keys are re-read; the old listing is still inside its TTL
        self.assertEqual([model["name"] for model in (await self.catalog.listings([group(3)]))[3]["models"]], ["new-model"])
        self.fake.keys = []
        self.fake.now += 61
        self.assertEqual((await self.catalog.listings([group(3)]))[3]["status"], "unavailable")
        self.fake.keys = [{"key": KEY_THREE, "id": 31, "group_id": 3}]
        self.catalog.clear()  # a re-bound upstream forgets the keys it had read
        self.assertEqual([model["name"] for model in (await self.catalog.listings([group(3)]))[3]["models"]], ["gpt-5.2", "o3", "grok-4.7"])

    async def test_a_key_moved_to_another_group_takes_its_listing_with_it(self):
        self.fake.answers[KEY_THREE] = UpstreamError("无法连接 sub2api", 502)
        await self.catalog.listings([group(3)])  # no listing yet: unavailable
        self.fake.answers[KEY_THREE] = deepcopy(LISTINGS[KEY_THREE])
        self.fake.now += 60  # past the remembered failure
        await self.catalog.listings([group(3)])
        self.assertEqual((await self.catalog.listings([group(3)]))[3]["status"], "ok")
        self.fake.answers[KEY_THREE] = UpstreamError("无法连接 sub2api", 502)
        self.fake.now += 300
        self.assertEqual((await self.catalog.listings([group(3)]))[3]["stale"], True, "a transient failure keeps the last listing")
        # The same key id now serves group four; group three has a different key.
        self.fake.keys = [{"key": KEY_THREE, "id": 31, "group_id": 4}, {"key": "second-group-key-server-only", "id": 33, "group_id": 3}]
        self.fake.answers["second-group-key-server-only"] = [{"name": "re-read-model"}]
        self.fake.now += 61
        self.assertEqual([model["name"] for model in (await self.catalog.listings([group(3)]))[3]["models"]], ["re-read-model"],
                         "the old group is re-read with its own key instead of the listing the moved key produced")
        self.assertEqual((await self.catalog.listings([group(4)]))[4]["status"], "unavailable", "nor does the moved key drag its old listing along")
        self.fake.keys = [{"key": KEY_THREE, "id": 31, "group_id": 4}]
        self.fake.now += 61
        listing = (await self.catalog.listings([group(3)]))[3]
        self.assertEqual((listing["status"], listing["stale"], listing["models"]), ("unavailable", False, []), "a remembered stale copy goes with the key too")

    async def test_an_answer_that_arrives_after_a_rebind_is_not_cached(self):
        self.fake.gate = asyncio.Semaphore(0)
        catalog = ModelCatalog(self.fake, clock=self.fake.clock, timeout=30)
        task = asyncio.create_task(catalog.listings([group(3)]))
        await asyncio.sleep(0.02)
        self.assertEqual(self.fake.reads, [KEY_THREE])
        catalog.clear()  # the administrator re-binds the upstream while the read is in flight
        self.fake.answers[KEY_THREE] = [{"name": "new-upstream-model"}]
        self.fake.gate.release()
        await asyncio.sleep(0.02)
        self.assertEqual(self.fake.reads, [KEY_THREE, KEY_THREE], "the view is read again for the new binding")
        self.fake.gate.release()
        listing = (await task)[3]
        self.assertEqual([model["name"] for model in listing["models"]], ["new-upstream-model"])
        self.assertNotIn("gpt-5.2", json.dumps(catalog._entries), "the previous binding's answer was dropped on arrival")
        self.fake.gate = None
        self.assertEqual([model["name"] for model in (await catalog.listings([group(3)]))[3]["models"]], ["new-upstream-model"])

    async def test_keys_read_before_a_rebind_are_dropped_too(self):
        self.fake.key_gate = asyncio.Event()
        original = self.fake.admin_model_keys
        calls = []
        async def slow_keys():
            calls.append(1)
            if len(calls) == 1:
                await self.fake.key_gate.wait()
            return [{"key": "new-binding-key-server-only", "id": 99, "group_id": 3}]
        self.fake.admin_model_keys = slow_keys
        catalog = ModelCatalog(self.fake, clock=self.fake.clock)
        task = asyncio.create_task(catalog.listings([group(3)]))
        await asyncio.sleep(0.02)
        catalog.clear()
        self.fake.key_gate.set()
        self.fake.answers["new-binding-key-server-only"] = [{"name": "new-binding-model"}]
        listing = (await task)[3]
        self.assertEqual((len(calls), [model["name"] for model in listing["models"]]), (2, ["new-binding-model"]))

    async def test_a_disabled_key_is_skipped_for_the_next_usable_key_of_the_group(self):
        self.fake.keys.insert(0, {"key": "exhausted-key-server-only", "id": 30, "group_id": 3})
        self.fake.answers["exhausted-key-server-only"] = UpstreamError("disabled", 401)
        listing = (await self.catalog.listings([group(3)]))[3]
        self.assertEqual((listing["status"], listing["note"]), ("ok", None))
        self.assertEqual(self.fake.reads, ["exhausted-key-server-only", KEY_THREE])


class CatalogUpstream(FakeUpstream):
    def __init__(self):
        super().__init__()
        self.fake = FakeKeys()
        # Group names as sub2api stores them: a base name plus optional translations per interface language.
        self.directory = [{"id": 3, "name": "OpenAI 主力", "platform": "openai", "status": "active", "private": "not public",
                          "i18n": {"zh-CN": {"name": "主力分组（中文）"}, "en": {"name": "OpenAI mainline"}}},
                         {"id": 4, "name": "空分组", "platform": "openai", "status": "active", "i18n": {"zh": {"name": "空分组（中文）"}}},
                         {"id": 5, "name": "Grok 分组", "platform": "grok", "status": "active", "i18n": {"zh-CN": {"name": ""}}},
                         {"id": 6, "name": "无 Key 分组", "platform": "anthropic", "status": "active"},
                         {"id": 7, "name": "停用分组", "platform": "openai", "status": "inactive"},
                         {"id": 8, "name": "订阅分组", "platform": "openai", "status": "active"}]
        for group in self.directory:
            group.update(subscription_type="standard", is_exclusive=False)
        self.directory[-1]["subscription_type"] = "subscription"
        self.allowed = {"user-jwt": [3, 4, 8], "other-user-jwt": [5]}
        self.group_language = None

    async def list_groups(self):
        return deepcopy(self.directory)

    async def available_group_rows(self, token, accept_language=None):
        self.group_language = accept_language
        # The user API answers with names already localised by the Accept-Language it received.
        return [{**self.directory[group_id - 3], "name": f"{self.directory[group_id - 3]['name']}@{accept_language}" if accept_language
                else self.directory[group_id - 3]["name"], "rate_multiplier": 9} for group_id in self.allowed[token]]

    async def admin_model_keys(self):
        return await self.fake.admin_model_keys()

    async def list_models(self, api_key):
        return await self.fake.list_models(api_key)

    async def user_benchmark_keys(self, token):
        return []


class CatalogApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Config(sub2api_url="https://sub2api.example.test", sub2api_admin_key="upstream-key-never-expose",
                             admin_token="helper-admin-token-never-expose", public_url="https://helper.example.test",
                             db_path=self.temp.name + "/state.db")
        self.store = Store(self.config.db_path)
        self.upstream = CatalogUpstream()
        self.prices = PriceCatalog("https://prices.example.test/models.json")
        self.prices.models = {name.lower(): entry for name, entry in CATALOG.items()}
        self.prices.loaded_at, self.prices.ttl = 0.0, float("inf")
        self.model_catalog = ModelCatalog(self.upstream, clock=lambda: self.upstream.fake.now)
        self.client = self.make_client(self.config)
        self.auth = {"Authorization": "Bearer " + self.config.admin_token}
        self.modules = {"benchmark": True, "pricing": True, "ranking": True, "catalog": True}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def make_client(self, config, **extra):
        # A second app gets its own store: each app's shutdown closes the one it was given.
        client = TestClient(create_app(config, upstream=self.upstream, store=Store(config.db_path), mailer=FakeMailer(), background=False,
                                        price_catalog=self.prices, model_catalog=self.model_catalog, **extra), raise_server_exceptions=False)
        client.__enter__()
        return client

    def portal(self, token="user-jwt", client=None):
        response = (client or self.client).post("/_helper/api/portal/session", json={"token": token})
        self.assertEqual(response.status_code, 200, response.text)
        return {"X-Portal-Session": response.json()["session"]}

    def read(self, token="user-jwt", client=None, **headers):
        response = (client or self.client).get("/_helper/api/portal/catalog", headers={**self.portal(token, client), **headers})
        self.assertEqual(response.status_code, 200, response.text)
        return response.text, response.json()

    def pricing_models(self):
        response = self.client.get('/_helper/api/admin/pricing-models', headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        for secret in (KEY_THREE, KEY_FOUR, KEY_FIVE, self.config.admin_token, self.config.sub2api_admin_key):
            self.assertNotIn(secret, response.text)
        return response.json()

    def test_pricing_models_unites_usage_listings_and_saved_names_without_public_prices(self):
        # The subscription group carries a key whose listing must never be read or offered:
        # supplements only render for pay-as-you-go lineups.
        key_eight = "group-eight-key-server-only"
        self.upstream.fake.keys.append({"key": key_eight, "id": 81, "group_id": 8})
        self.upstream.fake.answers[key_eight] = [{"name": "subscription-only-model"}]
        self.upstream.models = AsyncMock(return_value={'models': [{'model': name} for name in
            ('used-only', 'grok-4.7', 'existing', 'deepseek-chat', 'provider/GPT-5.2-20260101')]})
        self.prices.models['unknown-custom-model'] = {'mode': 'chat'}  # metadata alone isn't a price
        self.store.set_setting('pricing_settings', {'model_prices': {name: {'input': '0'} for name in
            ('Existing', 'saved-only', 'legacy-flagship')}})
        body = self.pricing_models()
        self.assertEqual(body['coverage'], 'ok')
        self.assertEqual(body['days'], 366)
        start, end = self.upstream.models.await_args.args
        self.assertEqual((date.fromisoformat(end) - date.fromisoformat(start)).days, 365)
        self.assertFalse(self.upstream.models.await_args.kwargs)  # no group and no user credential
        self.assertEqual(sorted(self.upstream.fake.reads), sorted([KEY_THREE, KEY_FOUR, KEY_FIVE]))
        self.assertNotIn(key_eight, self.upstream.fake.reads, "the subscription group's key is never read")
        self.assertNotIn('subscription-only-model', [item['name'] for item in body['models']],
                         "a subscription group's lineup is not offered for supplementation")
        all_missing = ['price', 'context_tokens', 'max_output_tokens', 'input_modalities', 'output_modalities', 'reasoning']
        self.assertEqual(body['models'], [
            {'name': 'deepseek-chat', 'used': True, 'priced': False, 'missing': all_missing[1:]},
            {'name': 'Existing', 'used': True, 'priced': True, 'missing': all_missing},
            {'name': 'grok-4.7', 'used': True, 'priced': False, 'missing': all_missing},
            {'name': 'legacy-flagship', 'used': False, 'priced': True, 'missing': []},
            {'name': 'o3', 'used': False, 'priced': False, 'missing': ['max_output_tokens', 'input_modalities', 'output_modalities']},
            {'name': 'saved-only', 'used': False, 'priced': True, 'missing': all_missing},
            {'name': 'unknown-custom-model', 'used': False, 'priced': False, 'missing': all_missing},
            {'name': 'used-only', 'used': True, 'priced': False, 'missing': all_missing},
        ])
        self.assertIs(body['incomplete'], True)
        self.assertIn('管理员模型 Key', ' '.join(body['notes']))  # active group six has no key

    def test_pricing_models_empty_usage_is_not_a_failed_listing(self):
        self.upstream.models = AsyncMock(return_value={'models': None})
        self.upstream.directory = self.upstream.directory[:2]
        body = self.pricing_models()
        self.assertIs(body['incomplete'], False)
        self.assertEqual(body['notes'], [])
        all_missing = ['price', 'context_tokens', 'max_output_tokens', 'input_modalities', 'output_modalities', 'reasoning']
        self.assertEqual(body['models'], [
            {'name': 'grok-4.7', 'used': False, 'priced': False, 'missing': all_missing},
            {'name': 'o3', 'used': False, 'priced': False, 'missing': ['max_output_tokens', 'input_modalities', 'output_modalities']},
        ])

    def test_pricing_models_reports_timeouts_and_keeps_stale_names_with_the_note(self):
        self.upstream.directory = self.upstream.directory[:1]
        fake = self.upstream.fake
        fake.answers[KEY_THREE] = asyncio.TimeoutError()
        first = self.pricing_models()
        self.assertIs(first['incomplete'], True)
        self.assertIn('超时', ' '.join(first['notes']))
        self.assertNotIn('grok-4.7', [m['name'] for m in first['models']])
        fake.answers[KEY_THREE] = LISTINGS[KEY_THREE]
        fake.now += 60
        fresh = self.pricing_models()
        self.assertIs(fresh['incomplete'], False)
        self.assertEqual(fresh['notes'], [])
        self.assertIn('grok-4.7', [m['name'] for m in fresh['models']])
        fake.now += 300
        fake.answers[KEY_THREE] = asyncio.TimeoutError()
        stale = self.pricing_models()
        self.assertEqual(stale['models'], fresh['models'])
        self.assertIs(stale['incomplete'], True)
        self.assertEqual(stale['notes'], first['notes'])

    def test_pricing_models_reads_independent_sources_on_errors_or_excess_groups(self):
        self.upstream.directory = self.upstream.directory[:1]
        with unittest.mock.patch.object(self.upstream, 'models', side_effect=UpstreamError('usage unavailable')):
            body = self.pricing_models()
            self.assertIs(body['incomplete'], True)
            self.assertIn('grok-4.7', [m['name'] for m in body['models']])
        with unittest.mock.patch.object(self.upstream, 'list_groups', side_effect=UpstreamError('groups unavailable')):
            body = self.pricing_models()
            self.assertIs(body['incomplete'], True)
            self.assertEqual(body['models'], [{
                'name': 'gpt-sample', 'used': True, 'priced': False,
                'missing': ['price', 'context_tokens', 'max_output_tokens', 'input_modalities', 'output_modalities', 'reasoning'],
            }])
        self.upstream.directory = [dict(group(n), status='active') for n in range(1, 502)]
        body = self.pricing_models()
        self.assertIs(body['incomplete'], True)
        self.assertIn('500', ' '.join(body['notes']))

    def test_pricing_models_unverified_only_lists_saved_names_and_does_not_gate_puts(self):
        self.prices.ensure = AsyncMock(return_value=False)
        self.upstream.models = AsyncMock()
        self.upstream.list_groups = AsyncMock()
        path = '/_helper/api/admin/pricing-models'
        for headers in (self.portal(), self.portal('admin-jwt')):
            self.assertEqual(self.client.get(path, headers=headers).status_code, 401)
        self.prices.ensure.assert_not_awaited()
        self.assertEqual(self.pricing_models()['models'], [])
        payload = {'model_prices': {'not-in-the-list': {'input': '1'}}}
        self.assertEqual(self.client.put('/_helper/api/admin/pricing-settings', headers=self.auth, json=payload).status_code, 200)
        body = self.pricing_models()
        self.assertEqual(body['coverage'], 'unavailable')
        self.assertEqual(body['models'], [{'name': 'not-in-the-list', 'used': False, 'priced': True, 'missing': []}])
        self.upstream.models.assert_not_awaited()
        self.upstream.list_groups.assert_not_awaited()
        self.assertEqual(self.upstream.fake.key_reads, 0)

    def test_the_catalog_is_off_until_an_admin_turns_it_on(self):
        self.assertEqual(self.client.get("/_helper/api/portal/catalog", headers=self.portal()).status_code, 404)
        self.assertEqual(self.client.get("/_helper/features/catalog").status_code, 404)
        self.assertEqual(self.upstream.fake.reads, [])

    def test_a_warm_listing_is_rechecked_if_its_key_expires_during_price_loading(self):
        self.store.set_setting('modules', self.modules)
        self.read()  # both visible groups are now warm
        fake = self.upstream.fake

        async def prices_after_revocation():
            fake.now += 60
            fake.keys = []
            return True

        self.prices.ensure = prices_after_revocation
        _, body = self.read()
        self.assertEqual([(g['status'], g['models']) for g in body['groups']], [('unavailable', []), ('unavailable', [])])
        self.assertEqual((fake.key_reads, len(fake.reads)), (2, 2))

    def test_quick_catalog_defers_only_mixed_reads_and_rechecks_access_on_completion(self):
        self.store.set_setting('modules', self.modules)
        headers = self.portal()
        url = '/_helper/api/portal/catalog'
        fake = self.upstream.fake
        allowed = self.upstream.allowed['user-jwt']

        def read(quick=True):
            response = self.client.get(url, params={'view': 'quick'} if quick else {}, headers=headers)
            self.assertEqual(response.status_code, 200)
            return response.json()

        allowed[:] = [8]  # subscription only: don't even look up model keys
        self.assertEqual((read()['groups'], fake.key_reads, len(fake.reads)), ([], 0, 0))
        allowed[:] = [3]
        cold = read()
        self.assertIs(cold['pending'], False)
        self.assertEqual(cold['groups'][0]['status'], 'ok')
        self.assertEqual(read(), cold)
        self.assertEqual((fake.key_reads, len(fake.reads)), (1, 1))
        allowed.append(4)
        mixed = read()
        self.assertIs(mixed['pending'], True)
        self.assertEqual([(row['status'], len(row['models'])) for row in mixed['groups']], [('ok', 3), ('pending', 0)])
        self.assertEqual(len(fake.reads), 1, 'quick reads do not start a background refresh')
        allowed[:] = [4]  # the formerly warm group is no longer authorised
        headers['X-Locale'] = 'en'
        full = read(quick=False)
        self.assertNotIn('pending', full)
        self.assertEqual([(row['id'], row['name'], row['status']) for row in full['groups']], [(4, '空分组@en', 'empty')])
        self.assertEqual((fake.key_reads, len(fake.reads)), (1, 2))

    def test_catalog_only_projects_the_admin_latency_read_for_currently_listed_names(self):
        self.store.set_setting('modules', self.modules)
        allowed = self.upstream.allowed['user-jwt']
        allowed[:] = [3]
        headers = self.portal()
        url = '/_helper/api/portal/catalog'

        def usage(method, path, *, params):
            self.assertEqual((method, path), ('GET', '/api/v1/admin/usage'))
            items = [{'id': i, 'model': name, 'created_at': params['start_date'] + 'T00:00:00+08:00',
                      'first_token_ms': i, 'duration_ms': 500, 'output_tokens': 99} for i, name in enumerate(
                ['gpt-5.2', 'Gpt-5.2', 'grok-4.7', 'unknown-custom-model', 'private-model'], 1)]
            return {'items': items, 'total': len(items)}

        self.upstream.request = AsyncMock(side_effect=usage)
        self.assertNotIn('latency', self.read()[1])
        self.upstream.request.assert_not_awaited()
        response = self.client.get('/_helper/api/admin/model-latency', headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        allowed.append(5)  # Pending in quick mode: its unique model is still absent.
        quick = self.client.get(url + '?view=quick', headers=headers).json()
        self.assertTrue(quick['pending'])
        self.assertEqual([m['model'] for m in quick['latency']['models']], ['gpt-5.2', 'grok-4.7'])
        full = self.client.get(url, headers=headers).json()
        self.assertEqual([m['model'] for m in full['latency']['models']], ['gpt-5.2', 'grok-4.7', 'unknown-custom-model'])
        self.assertEqual(full['latency']['updated_at'], response.json()['updated_at'])
        self.assertEqual(full['latency']['models'][0]['hours'][0], {'label': '00:00',
                         'first_token': {'p50': 1, 'p95': 1}, 'duration': {'p50': 500, 'p95': 500}})
        allowed[:] = [4]
        self.assertNotIn('latency', self.client.get(url, headers=headers).json())
        self.upstream.request.assert_awaited_once()

    def test_ordinary_users_see_only_their_active_groups_and_only_those_are_read(self):
        self.store.set_setting("modules", self.modules)
        text, body = self.read()
        self.assertEqual([(item["id"], item["name"], item["platform"], item["status"]) for item in body["groups"]],
                         [(3, "OpenAI 主力", "openai", "ok"), (4, "空分组", "openai", "empty")])
        for hidden in ("未授权分组", "Grok 分组", "无 Key 分组", "停用分组", "订阅分组"):
            self.assertNotIn(hidden, text)
        self.assertNotIn(8, [item["id"] for item in body["groups"]],
                         "a subscription group is never listed even when the visitor may use it")
        self.assertEqual(sorted(self.upstream.fake.reads), [KEY_FOUR, KEY_THREE])
        other = self.read("other-user-jwt")[1]
        self.assertEqual([item["name"] for item in other["groups"]], ["Grok 分组"])
        self.assertEqual(self.upstream.fake.reads[-1], KEY_FIVE)

    def test_administrators_see_every_active_group_and_nothing_private(self):
        self.store.set_setting("modules", self.modules)
        text, body = self.read("admin-jwt")
        self.assertEqual([(item["id"], item["status"]) for item in body["groups"]], [(3, "ok"), (4, "empty"), (5, "ok"), (6, "unavailable")])
        self.assertNotIn(7, [item["id"] for item in body["groups"]], "an inactive group is not listed")
        self.assertNotIn(8, [item["id"] for item in body["groups"]], "administrators see no subscription group either")
        self.assertNotIn("订阅分组", text)
        for forbidden in ("server-only", "not public", "rate_multiplier", "actual", "multiplier", "upstream-key", "helper-admin-token", "cost_per_token"):
            self.assertNotIn(forbidden, text)

    def test_why_a_listing_is_missing_is_administrator_detail(self):
        self.store.set_setting("modules", self.modules)
        self.upstream.fake.answers[KEY_FOUR] = UpstreamError("refused", 403)
        user = self.read()[1]
        self.assertEqual([item["status"] for item in user["groups"]], ["ok", "unavailable"])
        self.assertTrue(all("note" not in item for item in user["groups"]))
        self.assertIn("有效订阅", self.read("admin-jwt")[1]["groups"][1]["note"])
        self.upstream.fake.key_error = UpstreamError("请先在 sub2api 管理界面完成部署与运营确认", 423)
        self.upstream.fake.now += 60
        self.assertEqual({(item["status"], item["note"]) for item in self.read("admin-jwt")[1]["groups"]},
                         {("unavailable", "请先在 sub2api 管理界面完成部署与运营确认")})
        self.upstream.fake.now += 60
        user = self.read()[1]
        self.assertEqual({item["status"] for item in user["groups"]}, {"unavailable"})
        self.assertTrue(all("note" not in item for item in user["groups"]))

    def test_group_titles_are_the_group_names_in_the_viewers_interface_language(self):
        self.store.set_setting("modules", self.modules)
        self.assertEqual([item["name"] for item in self.read("admin-jwt")[1]["groups"]],
                         ["OpenAI 主力", "空分组", "Grok 分组", "无 Key 分组"], "without a language sub2api keeps the group's own name")
        zh = self.read("admin-jwt", **{"X-Locale": "zh-CN"})[1]
        self.assertEqual([item["name"] for item in zh["groups"]],
                         ["主力分组（中文）", "空分组（中文）", "Grok 分组", "无 Key 分组"], "whole language, then primary language; no translation keeps the base name")
        self.assertNotIn("i18n", json.dumps(zh), "the translation table itself is never passed on")
        self.assertEqual(self.read("admin-jwt", **{"X-Locale": "en"})[1]["groups"][0]["name"], "OpenAI mainline")
        self.assertEqual(self.read("admin-jwt", **{"X-Locale": "ZH-cn"})[1]["groups"][0]["name"], "主力分组（中文）")
        self.assertEqual(self.read(**{"X-Locale": "zh-TW"})[1]["groups"][0]["name"], "OpenAI 主力@zh-TW", "ordinary users get the names sub2api localises for their JWT")
        self.assertEqual(self.upstream.group_language, "zh-TW")
        self.assertEqual(self.read(**{"X-Locale": "zh-CN,zh;q=0.9"})[1]["groups"][0]["name"], "OpenAI 主力", "anything but one language tag is ignored")
        self.assertIsNone(self.upstream.group_language)
        self.read(**{"X-Locale": "a" * 500})
        self.assertIsNone(self.upstream.group_language)
        session = {**self.portal("admin-jwt"), "X-Locale": "en"}
        self.assertEqual([group["name"] for group in self.client.get("/_helper/api/portal/models", headers=session).json()["groups"]
                          if group["id"] == 3], ["OpenAI mainline"], "the price page names groups the same way")
        user = {**self.portal(), "X-Locale": "zh-CN"}
        feed = self.client.get("/_helper/api/portal/gallery/feed", headers=user).json()
        self.assertEqual(feed["items"], [])

    def test_an_ordinary_user_is_offered_active_groups_only_on_every_page(self):
        self.store.set_setting("modules", self.modules)
        self.upstream.allowed["other-user-jwt"] = [5, 7]  # 7 is the inactive group
        other = {**self.portal("other-user-jwt"), "X-Locale": "zh-CN"}
        self.assertEqual([(group["id"], group["status"]) for group in self.client.get("/_helper/api/portal/catalog", headers=other).json()["groups"]],
                         [(5, "ok")], "the catalog leaves an inactive group out")
        self.assertEqual([group["id"] for group in self.client.get("/_helper/api/portal/models", headers=other).json()["groups"]], [5],
                         "site-wide price statistics need no key binding, only an active public group")
        self.upstream.user_key_group_ids = AsyncMock(return_value={5, 7})
        self.assertEqual([group["id"] for group in self.client.get("/_helper/api/portal/models", headers=other).json()["groups"]], [5],
                         "the price page still excludes inactive groups even when the user's key is bound")
        self.assertEqual(self.client.get("/_helper/api/portal/models?group_id=7", headers=other).status_code, 403)
        self.assertEqual(self.client.get("/_helper/api/portal/models?group_id=7", headers=self.portal("admin-jwt")).status_code, 403,
                         "inactive groups are outside price statistics for administrators too")

    def test_model_facts_and_reference_prices_come_from_the_public_catalog(self):
        self.store.set_setting("modules", self.modules)
        body = self.read()[1]
        gpt, o3, grok = body["groups"][0]["models"]
        self.assertEqual(gpt, {"name": "gpt-5.2", "known": True, "mode": "responses", "input_modalities": ["text", "image"], "output_modalities": ["text"],
                               "reasoning": {"supported": True, "default": None, "efforts": ["low", "medium", "high", "xhigh"]},
                               "context_tokens": 400000, "max_output_tokens": 128000,
                               "price": {"input": 1.25, "output": 10.0, "cache_read": 0.125, "cache_write": None}, "price_source": "catalog"})
        self.assertEqual(o3["reasoning"], {"supported": True, "default": None, "efforts": ["low", "medium", "high"]})
        self.assertEqual(grok, {"name": "grok-4.7", "known": False, "mode": None, "input_modalities": [], "output_modalities": [],
                                "reasoning": None, "context_tokens": None, "max_output_tokens": None, "price": None, "price_source": None})
        gateway_grok, unknown = self.read("other-user-jwt")[1]["groups"][0]["models"]
        self.assertEqual(gateway_grok["reasoning"], {"supported": True, "default": "high", "efforts": ["low", "medium", "high", "xhigh"]}, "the gateway's own levels win")
        self.assertEqual(unknown["known"], False)
        self.assertEqual(set(body) - {"groups"}, {"catalog", "prices", "updated_at", "catalog_verified_at", "catalog_stale"})
        self.assertFalse(body["catalog_stale"])
        self.assertEqual((body["catalog"], body["prices"]), (True, True))
        self.assertTrue(body["updated_at"])

    def test_switching_reference_prices_off_removes_them_and_their_source_from_the_response(self):
        self.store.set_setting("modules", {**self.modules, "catalog_prices": False})
        self.store.set_setting("pricing_settings", {"model_prices": {"grok-4.7": {"output": "8"}}})
        text, body = self.read()
        self.assertNotIn('"price"', text)
        self.assertNotIn("price_source", text, "the provenance goes with the price")
        self.assertFalse(body["prices"])
        self.assertTrue(all("price" not in model and "price_source" not in model for item in body["groups"] for model in item["models"]))
        self.assertEqual(body["groups"][0]["models"][0]["reasoning"]["efforts"], ["low", "medium", "high", "xhigh"], "model facts remain")
        self.store.set_setting("modules", self.modules)
        self.assertIn('"price"', self.read()[0])

    def test_portal_pages_share_verified_disk_prices_but_never_cached_usage(self):
        self.store.set_setting('modules', self.modules)
        self.store.set_setting('price_basis', {'credits_per_cny': '10', 'cny_per_usd': '7'})
        stat = {'model': 'gpt-5.2', 'requests': 1, 'input_tokens': 1_000_000, 'output_tokens': 0,
                'cache_creation_tokens': 0, 'cache_read_tokens': 0, 'total_tokens': 1_000_000, 'cost': 10, 'actual_cost': 10}
        self.upstream.models = AsyncMock(return_value={'models': [stat]})

        async def run():
            raw = json.dumps(CATALOG).encode()
            now = [1000]
            calls, instances = [], []
            first_refresh, release = asyncio.Event(), asyncio.Event()

            async def fetch(request):
                calls.append(request.url.path)
                if now[0] > 1000:
                    await release.wait()
                    return httpx.Response(503)
                await first_refresh.wait()
                return httpx.Response(200, content=hashlib.sha256(raw).hexdigest().encode() if request.url.path.endswith('.sha256') else raw)

            def new_catalog(url, *, cache_dir):  # exercise the app's production cache_dir/constructor path
                item = PriceCatalog(url, httpx.AsyncClient(transport=httpx.MockTransport(fetch)), clock=lambda: now[0],
                                    wall_clock=lambda: now[0], ttl=10, cache_dir=cache_dir)
                instances.append(item)
                return item

            async def pages(restarted):
                app = create_app(self.config, upstream=self.upstream, mailer=FakeMailer(), background=False)
                async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                    session = await client.post('/_helper/api/portal/session', json={'token': 'user-jwt'})
                    headers = {'X-Portal-Session': session.json()['session']}
                    async def read(path):
                        response = await client.get('/_helper/api/portal/' + path, headers=headers)
                        self.assertEqual(response.status_code, 200, response.text)
                        return response.json()
                    if not restarted:
                        # First visit can use the image's seed without waiting for a fetch. Let the
                        # mock refresh finish before checking the live fixture and later disk restore.
                        first_listing, first_stats = await asyncio.wait_for(asyncio.gather(read('catalog'), read('models?group_id=3')), 2)
                        self.assertTrue(first_listing['catalog_bundled'])
                        self.assertTrue(first_stats['comparison']['reference_bundled'])
                        self.assertEqual(first_listing['catalog_verified_at'], first_stats['comparison']['reference_at'])
                        self.assertGreater(float(first_stats['models'][0]['comparison']['reference_usd']), 0)
                        first_refresh.set(); await instances[-1]._flight
                    listing, stats = await asyncio.wait_for(asyncio.gather(read('catalog'), read('models?group_id=3')), 2)
                    self.assertFalse(listing.get('catalog_bundled', False))
                    self.assertNotIn('reference_bundled', stats['comparison'])
                    self.assertEqual(listing['groups'][0]['models'][0]['price']['input'], 1.25)
                    self.assertEqual(stats['models'][0]['comparison']['reference_cny'], '8.75')
                    self.assertEqual(listing['catalog_verified_at'], stats['comparison']['reference_at'])
                    self.assertEqual(listing['catalog_stale'], restarted)
                    self.assertEqual(stats['comparison'].get('reference_stale', False), restarted)
                    if restarted:
                        # The refresh cannot finish; both endpoints already answered from the old catalog.
                        self.assertIsNone(listing['groups'][0]['models'][2]['price'], 'no guessing when the snapshot lacks the model')
                        self.assertEqual(len(calls), 3, 'one digest refresh, not one fetch per page')
                        release.set()
                        await instances[-1]._flight
                        self.assertEqual(stats['models'][0]['comparison']['site_cny'], '2.00')
                        stat['actual_cost'] = 30
                        self.assertEqual((await read('models?group_id=3'))['models'][0]['comparison']['site_cny'], '3.00')
                        self.assertEqual(len(calls), 3, 'failure uses the old prices without retrying')
                    else:
                        self.assertEqual(stats['models'][0]['comparison']['site_cny'], '1.00')
                    return listing['catalog_verified_at']

            with patch('helper.app.PriceCatalog', side_effect=new_catalog):
                first = await pages(False)
                now[0] += 11
                stat['actual_cost'] = 20
                self.assertEqual(await pages(True), first, 'restarting and failed refresh do not advance the price date')
        asyncio.run(run())

    def test_an_unavailable_public_catalog_still_lists_the_models(self):
        self.store.set_setting("modules", self.modules)
        self.prices.models, self.prices.loaded_at, self.prices.retry_at = {}, None, float("inf")  # unavailable, and not re-fetched now
        body = self.read()[1]
        self.assertFalse(body["catalog"])
        self.assertEqual([model["name"] for model in body["groups"][0]["models"]], ["gpt-5.2", "o3", "grok-4.7"])
        self.assertTrue(all(not model["known"] and model["price"] is None and model["price_source"] is None for model in body["groups"][0]["models"]))

    def test_entered_prices_are_shown_for_models_the_public_catalog_does_not_price(self):
        self.store.set_setting("modules", self.modules)
        self.store.set_setting("pricing_settings", {"cost_items": [{"name": "rent", "period": "month", "amount": "30"}],
                                                    "model_prices": {"unknown-custom-model": {"input": "3", "output": "4"}, "grok-4.7": {"output": "8"},
                                                                    "gpt-5.2": {"input": "99"}}})
        text, body = self.read()
        gpt, o3, grok = body["groups"][0]["models"]
        self.assertEqual((gpt["price_source"], gpt["price"]["input"]), ("catalog", 1.25), "a public price is never replaced by an entered one")
        self.assertEqual((grok["price_source"], grok["price"], grok["known"]), ("custom", {"input": None, "output": 8.0, "cache_read": None, "cache_write": None}, False))
        gateway_grok, unknown = self.read("other-user-jwt")[1]["groups"][0]["models"]
        self.assertEqual((gateway_grok["price_source"], gateway_grok["price"]), ("custom", {"input": None, "output": 8.0, "cache_read": None, "cache_write": None}))
        self.assertEqual((unknown["price_source"], unknown["price"], unknown["reasoning"]), ("custom", {"input": 3.0, "output": 4.0, "cache_read": None, "cache_write": None}, None))
        for forbidden in ("model_prices", "cost_items", "rent", "rate_multiplier", "server-only"):
            self.assertNotIn(forbidden, text, "only the four unit prices leave, never the settings document or anything else in it")

    def test_dated_model_keeps_its_own_capabilities_but_inherits_a_public_base_price_before_custom(self):
        self.store.set_setting("modules", self.modules)
        name = "gpt-5.2-2026-01-15"
        self.prices.models[name] = {"max_input_tokens": 12345}
        self.upstream.fake.answers[KEY_THREE] = [{"name": name}]
        self.store.set_setting("pricing_settings", {"model_prices": {name: {"input": "99"}}})
        row, = self.read()[1]["groups"][0]["models"]
        self.assertEqual((row["context_tokens"], row["price_source"], row["price"]),
                         (12345, "catalog", self.prices.lookup(name)))

    def test_an_unreadable_public_catalog_shows_entered_prices_as_entered(self):
        self.store.set_setting("modules", self.modules)
        self.store.set_setting("pricing_settings", {"model_prices": {"gpt-5.2": {"input": "3"}}})
        self.prices.models, self.prices.loaded_at, self.prices.retry_at = {}, None, float("inf")  # unavailable, and not re-fetched now
        body = self.read()[1]
        self.assertFalse(body["catalog"])
        gpt, o3, grok = body["groups"][0]["models"]
        self.assertEqual((gpt["known"], gpt["price_source"], gpt["price"]), (False, "custom", {"input": 3.0, "output": None, "cache_read": None, "cache_write": None}),
                         "nothing claims the public list lacks the model; the entered price is labelled as entered")
        self.assertEqual([(model["price_source"], model["price"]) for model in (o3, grok)], [(None, None)] * 2)
        # Once the public catalog can be read again, its price wins over the entered one.
        self.prices.models, self.prices.loaded_at = {name.lower(): entry for name, entry in CATALOG.items()}, 0.0
        gpt = self.read()[1]["groups"][0]["models"][0]
        self.assertEqual((gpt["known"], gpt["price_source"], gpt["price"]["input"]), (True, "catalog", 1.25))

    def test_module_settings_match_the_menu_and_schema(self):
        self.assertEqual(tuple(ModuleVisibility.model_fields), tuple(MODULE_NAMES))
        self.assertEqual(set(MENU_ICONS), set(MODULE_NAMES))
        self.assertIn("<svg", MENU_ICONS["catalog"])
        self.assertEqual(Modules(**{"benchmark": True}).model_dump()["visibility"], ModuleVisibility().model_dump(),
                         "each page keeps its own default placement; a new money module starts admin-only")
        self.assertEqual(self.client.get("/_helper/api/admin/modules", headers=self.auth).json(),
                         {**GROUPS, "catalog_prices": True, "ranking_admins": True, "guide_public": False, "visibility": ModuleVisibility().model_dump()})

    def test_an_admin_side_page_refuses_its_data_to_signed_in_users_on_every_portal_route(self):
        self.store.set_setting("modules", self.modules)
        session = self.portal()
        for path in ("/models", "/ranking", "/benchmark/options", "/catalog", "/gallery", "/gallery/feed", "/gallery/comparison"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get("/_helper/api/portal" + path, headers=session).status_code, 200)
        response = self.client.put("/_helper/api/admin/modules", json={**self.modules, "visibility": {key: "admin" for key in MODULE_NAMES}}, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        # The very next request of the already signed-in ordinary user is refused, artwork details included.
        for path in ("/models", "/ranking", "/benchmark/options", "/catalog", "/gallery", "/gallery/feed", "/gallery/comparison",
                     "/gallery/configs/3", "/gallery/configs/3/works/1"):
            with self.subTest(path=path):
                response = self.client.get("/_helper/api/portal" + path, headers=session)
                self.assertEqual(response.status_code, 403, response.text)
                self.assertEqual(response.json()["detail"], "该功能仅管理员可用")
        selection = {"key_id": 31, "group_id": 3, "model": "fixture-model", "api_format": "chat"}
        self.assertEqual(self.client.post("/_helper/api/portal/benchmark", json=selection, headers=session).status_code, 403)
        self.assertEqual(self.client.get("/_helper/api/portal/modules", headers=session).json(), GROUPS, "an admin-side page reads as offline")
        admin = self.portal("admin-jwt")
        for path in ("/catalog", "/ranking", "/models", "/gallery"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get("/_helper/api/portal" + path, headers=admin).status_code, 200)
        self.assertEqual(self.client.get("/_helper/api/portal/modules", headers=admin).json(), {**self.modules, "operations": False, "guide": False, "polls": False})
        reads = len(self.upstream.fake.reads)
        self.client.get("/_helper/api/portal/catalog", headers=session)
        self.assertEqual(len(self.upstream.fake.reads), reads, "a refused request reads no group listing")

    def test_legacy_route_aliases_share_the_same_gate(self):
        client = self.make_client(Config(sub2api_url=self.config.sub2api_url, sub2api_admin_key=self.config.sub2api_admin_key,
                                          admin_token=self.config.admin_token, public_url="https://helper.example.test", db_path=":memory:", legacy_routes=True))
        try:
            client.app.state.store.set_setting("modules", self.modules)
            session = self.portal(client=client)
            self.assertEqual(client.get("/api/portal/ranking", headers=session).status_code, 200)
            response = client.put("/api/modules", json={**self.modules, "visibility": {"ranking": "admin"}}, headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(client.get("/api/portal/ranking", headers=session).status_code, 403)
            self.assertEqual(client.get("/features/ranking").status_code, 200, "the page shell has no data and stays reachable")
        finally:
            client.__exit__(None, None, None)

    def test_partial_updates_keep_settings_an_older_client_cannot_know(self):
        moved = {"benchmark": "user", "pricing": "user", "ranking": "admin", "catalog": "admin", "operations": "admin", "guide": "user", "polls": "user"}
        self.store.set_setting("modules", {**self.modules, "catalog_prices": False, "ranking_admins": False, "visibility": moved})
        # An older console states the three original switches only.
        response = self.client.put("/_helper/api/admin/modules", json={"benchmark": True, "pricing": True, "ranking": True}, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        stored = self.store.get_setting("modules")
        self.assertEqual((stored["catalog"], stored["catalog_prices"], stored["visibility"]), (True, False, moved))
        # {} still takes the original modules offline, and leaves the newer settings alone.
        self.client.put("/_helper/api/admin/modules", json={}, headers=self.auth)
        stored = self.store.get_setting("modules")
        self.assertEqual((stored["benchmark"], stored["pricing"], stored["ranking"]), (False, False, False))
        self.assertEqual((stored["catalog"], stored["visibility"]["catalog"]), (True, "admin"))
        response = self.client.put("/_helper/api/admin/modules", json={"catalog": True, "visibility": {"catalog": "user"}}, headers=self.auth)
        self.assertEqual(response.json()["visibility"], {"benchmark": "user", "pricing": "user", "ranking": "admin", "catalog": "user", "operations": "admin", "guide": "user", "polls": "user"})
        self.assertEqual(response.json()["catalog_prices"], False)
        self.assertIs(response.json()["ranking_admins"], False)
        for body in ({"ranking_admins": "false"}, {"catalog_prices": 2}, {"visibility": {"catalog": "everyone"}}, {"visibility": {"unknown": "admin"}}, {"visibility": []}, {"catalog": None}):
            with self.subTest(body=body):
                self.assertEqual(self.client.put("/_helper/api/admin/modules", json=body, headers=self.auth).status_code, 422)

    def test_placement_is_written_to_the_owned_menu_items_under_the_same_ids(self):
        response = self.client.put("/_helper/api/admin/modules", json={**self.modules, "visibility": {"ranking": "admin"}}, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        menus = {item["id"]: item for item in self.upstream.settings_data["custom_menu_items"]}
        self.assertEqual(menus["sub2api-helper-ranking"], {
            "id": "sub2api-helper-ranking", "label": "用户用量排名", "url": "https://helper.example.test/_helper/features/ranking",
            "icon_svg": MENU_ICONS["ranking"], "visibility": "admin", "sort_order": 3, "hide_open_button": True})
        self.assertEqual((menus["sub2api-helper-catalog"]["visibility"], menus["sub2api-helper-catalog"]["label"]), ("user", "可用模型"))
        self.assertTrue(self.client.get("/_helper/api/admin/menu-settings", headers=self.auth).json()["in_sync"])
        # An administrator moves a page back: the existing item is updated in place, not duplicated.
        self.client.put("/_helper/api/admin/modules", json={**self.modules, "visibility": {"ranking": "user"}}, headers=self.auth)
        menus = {item["id"]: item for item in self.upstream.settings_data["custom_menu_items"]}
        self.assertEqual(menus["sub2api-helper-ranking"]["visibility"], "user")
        self.assertEqual(len(menus), 5)

    def test_a_stale_menu_placement_is_reported_and_repaired_by_sync(self):
        self.client.put("/_helper/api/admin/modules", json={**self.modules, "visibility": {"pricing": "admin"}}, headers=self.auth)
        for item in self.upstream.settings_data["custom_menu_items"]:
            if item["id"] == "sub2api-helper-pricing":
                item["visibility"] = "user"
        self.assertFalse(self.client.get("/_helper/api/admin/menu-settings", headers=self.auth).json()["in_sync"])
        response = self.client.post("/_helper/api/admin/menu-settings/sync", headers=self.auth, json={}).json()
        self.assertEqual((response["sync_status"], response["changed"], response["in_sync"]), ("verified", True, True))
        self.assertEqual(next(item for item in self.upstream.settings_data["custom_menu_items"] if item["id"] == "sub2api-helper-pricing")["visibility"], "admin")

    def test_turning_the_catalog_off_removes_only_its_menu_item(self):
        self.client.put("/_helper/api/admin/modules", json={**self.modules, "visibility": {"catalog": "admin"}}, headers=self.auth)
        self.client.put("/_helper/api/admin/modules", json={**self.modules, "catalog": False}, headers=self.auth)
        self.assertEqual({item["id"] for item in self.upstream.settings_data["custom_menu_items"]},
                         {"existing-docs", "sub2api-helper-benchmark", "sub2api-helper-pricing", "sub2api-helper-ranking"})
        self.assertEqual(self.store.get_setting("modules")["visibility"]["catalog"], "admin", "placement survives while the page is offline")

    def test_reconnecting_the_upstream_drops_cached_listings(self):
        self.store.set_setting("modules", self.modules)
        client = self.make_client(self.config, connector=lambda config: Candidate(config, {"/api/v1/admin/compliance": {"required": False}}))
        try:
            client.app.state.store.set_setting("modules", self.modules)
            self.assertEqual(client.get("/_helper/api/portal/catalog", headers=self.portal(client=client)).status_code, 200)
            reads = len(self.upstream.fake.reads)
            response = client.post("/_helper/api/admin/connection", headers=self.auth,
                                   json={"url": self.config.sub2api_url, "admin_key": self.config.sub2api_admin_key})
            self.assertEqual(response.status_code, 200, response.text)
            client.get("/_helper/api/portal/catalog", headers=self.portal(client=client))
            self.assertEqual(len(self.upstream.fake.reads), reads * 2)
        finally:
            client.__exit__(None, None, None)

    def test_invalid_module_settings_are_rejected_before_any_write(self):
        for body in ({"unknown": True}, {"catalog": {"value": True}}, {"visibility": "user"}):
            with self.subTest(body=body):
                self.assertEqual(self.client.put("/_helper/api/admin/modules", json=body, headers=self.auth).status_code, 422)
        self.assertEqual(self.upstream.writes, [])

    def test_custom_capabilities_fill_missing_facts_respect_priority_and_work_with_prices_hidden(self):
        # Unit level: official & gateway always win per field; custom only fills gaps.
        custom = CustomPrices({
            "o3": {
                "context_tokens": 999999,  # official 200000 wins
                "max_output_tokens": 32768,  # missing officially -> filled
                "input_modalities": ["text", "image"],  # missing officially -> filled
                "output_modalities": ["text"],
                "reasoning_efforts": ["max"],  # official ["low", "medium", "high"] wins
            },
            "grok-4.7": {
                "context_tokens": 131072,
                "max_output_tokens": 16384,
                "input_modalities": ["text", "image"],
                "output_modalities": ["text"],
                "reasoning_efforts": ["minimal", "max"],
            },
            "claude-opus-4-5": {
                "reasoning_efforts": ["low", "medium", "high"],
            },
            "no-think": {
                "supports_reasoning": False,
                "context_tokens": 64000,
            },
            "deepseek-chat": {
                "reasoning_efforts": ["medium", "high"],
            },
        })
        o3 = model_profile(CATALOG["o3"], {"name": "o3"}, include_price=True, custom=custom)
        self.assertEqual(o3["context_tokens"], 200000)
        self.assertEqual(o3["max_output_tokens"], 32768)
        self.assertEqual(o3["input_modalities"], ["text", "image"])
        self.assertEqual(o3["output_modalities"], ["text"])
        self.assertEqual(o3["reasoning"], {"supported": True, "efforts": ["low", "medium", "high"], "default": None})
        self.assertEqual(o3["price_source"], "catalog")

        # Gateway efforts beat custom efforts on grok-4.7 while custom still fills missing context/modalities.
        grok = model_profile(None, LISTINGS[KEY_FIVE][0], include_price=True, custom=custom)
        self.assertEqual(grok["reasoning"], {"supported": True, "efforts": ["low", "medium", "high", "xhigh"], "default": "high"})
        self.assertEqual(grok["context_tokens"], 131072)
        self.assertIsNone(grok["price"])
        self.assertIsNone(grok["price_source"], "capability-only custom row never produces a custom price")

        # Official supports_reasoning=True without concrete efforts lets custom reasoning_efforts show.
        claude = model_profile(CATALOG["claude-opus-4-5"], {"name": "claude-opus-4-5"}, include_price=False, custom=custom)
        self.assertEqual(claude["reasoning"], {"supported": True, "efforts": ["low", "medium", "high"], "default": None})

        # Official entry with NO reasoning fields lets custom fill reasoning, whereas explicit False wins.
        ds = model_profile(CATALOG["deepseek-chat"], {"name": "deepseek-chat"}, include_price=False, custom=custom)
        self.assertEqual(ds["reasoning"], {"supported": True, "efforts": ["medium", "high"], "default": None})
        explicit_false = model_profile({"supports_reasoning": False}, {"name": "deepseek-chat"}, include_price=False, custom=custom)
        self.assertEqual(explicit_false["reasoning"], {"supported": False, "efforts": [], "default": None})
        no_think = model_profile(None, {"name": "no-think"}, include_price=False, custom=custom)
        self.assertEqual(no_think["reasoning"], {"supported": False, "efforts": [], "default": None})

        # Portal /catalog with catalog_prices=False omits price/price_source while still showing custom capabilities.
        self.store.set_setting("modules", {**self.modules, "catalog_prices": False})
        self.assertEqual(self.client.put("/_helper/api/admin/pricing-settings", headers=self.auth, json={
            "model_prices": {
                "grok-4.7": {"context_tokens": 131072, "max_output_tokens": 16384,
                             "input_modalities": ["text", "image"], "output_modalities": ["text"],
                             "reasoning_efforts": ["low", "high"]},
            },
        }).status_code, 200)
        text, body = self.read()
        self.assertNotIn('"price"', text)
        self.assertNotIn("price_source", text)
        grok_row = next(m for m in body["groups"][0]["models"] if m["name"] == "grok-4.7")
        self.assertEqual(grok_row["context_tokens"], 131072)
        self.assertEqual(grok_row["max_output_tokens"], 16384)
        self.assertEqual(grok_row["input_modalities"], ["text", "image"])
        self.assertEqual(grok_row["reasoning"], {"supported": True, "efforts": ["low", "high"], "default": None})

    def test_sync_model_endpoint_handles_full_partial_unchanged_and_failed_refresh(self):
        put_path = "/_helper/api/admin/pricing-settings"
        sync_path = "/_helper/api/admin/pricing-settings/sync-model"
        saved = self.client.put(put_path, headers=self.auth, json={
            "model_prices": {
                "GPT-5.2": {"input": "9", "context_tokens": 1000, "max_output_tokens": 500,
                            "input_modalities": ["text"], "output_modalities": ["text"], "reasoning_efforts": ["high"]},
                "o3": {"input": "9", "context_tokens": 1000, "max_output_tokens": 32768,
                       "input_modalities": ["text", "image"], "reasoning_efforts": ["high"]},
                "claude-opus-4-5": {"supports_reasoning": True, "reasoning_efforts": ["low", "high"]},
                "grok-4.7": {"context_tokens": 131072},
            },
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        etag = saved.headers["etag"]

        # Failed refresh returns 502 and leaves custom entries untouched.
        self.prices.refresh = AsyncMock(return_value=False)
        failed = self.client.post(sync_path, headers=self.auth, json={"model": "GPT-5.2"})
        self.assertEqual(failed.status_code, 502)
        self.assertIn("GPT-5.2", self.client.get(put_path, headers=self.auth).json()["model_prices"])

        # Auth and input validation
        self.prices.refresh = AsyncMock(return_value=True)
        self.assertEqual(self.client.post(sync_path, headers=self.portal(), json={"model": "GPT-5.2"}).status_code, 401)
        for bad in ({"model": ""}, {"model": "   "}, {"model": "bad\n"}, {"model": "a" * 201}, {"model": "x", "extra": 1}):
            self.assertEqual(self.client.post(sync_path, headers=self.auth, json=bad).status_code, 422)
        self.assertEqual(self.client.post(sync_path, headers=self.auth, json={"model": "missing-model"}).status_code, 404)
        self.assertEqual(self.client.post(sync_path, headers=self.auth | {"If-Match": '"stale"'}, json={"model": "GPT-5.2"}).status_code, 412)

        # Full sync (case-insensitive lookup) removes GPT-5.2 completely and rotates ETag.
        full = self.client.post(sync_path, headers=self.auth | {"If-Match": etag}, json={"model": "gpt-5.2"})
        self.assertEqual(full.status_code, 200, full.text)
        body = full.json()
        self.assertEqual(body["status"], "removed")
        self.assertEqual(body["model"], "GPT-5.2")
        self.assertEqual(body["synced_fields"], ["price", "context_tokens", "max_output_tokens", "input_modalities", "output_modalities", "reasoning"])
        self.assertEqual(body["remaining_fields"], [])
        self.assertNotIn("GPT-5.2", body["settings"]["model_prices"])
        self.assertNotEqual(full.headers["etag"], etag)
        self.assertEqual(self.store.audits()[0]["action"], "pricing.sync_model")

        # Partial sync on o3 prunes price, context_tokens, reasoning and keeps max_output_tokens + input_modalities.
        partial = self.client.post(sync_path, headers=self.auth | {"If-Match": full.headers["etag"]}, json={"model": "o3"})
        self.assertEqual(partial.status_code, 200, partial.text)
        pbody = partial.json()
        self.assertEqual(pbody["status"], "updated")
        self.assertEqual(pbody["synced_fields"], ["price", "context_tokens", "reasoning"])
        self.assertEqual(pbody["remaining_fields"], ["max_output_tokens", "input_modalities"])
        self.assertEqual(pbody["settings"]["model_prices"]["o3"], {
            "input": None, "output": None, "cache_read": None, "cache_write": None,
            "max_output_tokens": 32768, "input_modalities": ["text", "image"],
        })

        # Official supports_reasoning=True without concrete efforts prunes supports_reasoning but preserves reasoning_efforts.
        claude_sync = self.client.post(sync_path, headers=self.auth, json={"model": "claude-opus-4-5"})
        self.assertEqual(claude_sync.status_code, 200, claude_sync.text)
        self.assertEqual(claude_sync.json()["status"], "updated")
        self.assertEqual(claude_sync.json()["synced_fields"], ["reasoning"])
        self.assertEqual(claude_sync.json()["remaining_fields"], ["reasoning"])
        self.assertEqual(claude_sync.json()["settings"]["model_prices"]["claude-opus-4-5"]["reasoning_efforts"], ["low", "high"])
        self.assertNotIn("supports_reasoning", claude_sync.json()["settings"]["model_prices"]["claude-opus-4-5"])
        # Re-syncing claude-opus-4-5 is unchanged because concrete reasoning_efforts are preserved.
        claude_again = self.client.post(sync_path, headers=self.auth, json={"model": "claude-opus-4-5"})
        self.assertEqual(claude_again.json()["status"], "unchanged")

        # Unchanged sync on grok-4.7 does not rewrite settings or change ETag.
        etag_before = self.client.get(put_path, headers=self.auth).headers["etag"]
        audits_before = len(self.store.audits())
        unchanged = self.client.post(sync_path, headers=self.auth, json={"model": "grok-4.7"})
        self.assertEqual(unchanged.status_code, 200)
        self.assertEqual(unchanged.json()["status"], "unchanged")
        self.assertEqual(unchanged.json()["synced_fields"], [])
        self.assertEqual(unchanged.json()["remaining_fields"], ["context_tokens"])
        self.assertEqual(unchanged.headers["etag"], etag_before)
        self.assertEqual(len(self.store.audits()), audits_before)

        # Verify official_missing_fields & prune_custom_with_official directly when official explicitly sets supports_reasoning=False.
        self.prices.models["strict-non-reasoner"] = {"supports_reasoning": False}
        pruned, synced, remaining = prune_custom_with_official(
            {"reasoning_efforts": ["high"], "supports_reasoning": True}, self.prices, "strict-non-reasoner"
        )
        self.assertEqual((pruned, synced, remaining), (None, ["reasoning"], []))
        self.assertNotIn("reasoning", official_missing_fields(self.prices, "strict-non-reasoner"))

        # supports_reasoning=True alone states no levels: reasoning is a fillable gap,
        # and the model must appear in the 补录 dropdown candidates.
        self.prices.models["bare-reasoner"] = {
            "supports_reasoning": True, "input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6,
            "max_input_tokens": 200000, "max_output_tokens": 64000,
            "supported_modalities": ["text"], "supported_output_modalities": ["text"],
        }
        self.assertIn("reasoning", official_missing_fields(self.prices, "bare-reasoner"))
        bare_filled = model_profile(self.prices.models["bare-reasoner"], {"name": "bare-reasoner"},
                                    include_price=False, custom=CustomPrices({"bare-reasoner": {"reasoning_efforts": ["low", "high"]}}))
        self.assertEqual(bare_filled["reasoning"], {"supported": True, "efforts": ["low", "high"], "default": None},
                         "silent officials still let supplemented efforts publish")
        pruned, synced, remaining = prune_custom_with_official(
            {"reasoning_efforts": ["low", "high"], "supports_reasoning": True}, self.prices, "bare-reasoner")
        self.assertEqual((pruned, synced, remaining), ({"reasoning_efforts": ["low", "high"]}, ["reasoning"], ["reasoning"]),
                         "sync prunes supports_reasoning but keeps concrete supplemented efforts")

        # An explicit official list of only "none" is decisive: supplemented efforts neither
        # publish nor survive a sync, and the dropdown no longer offers the model for reasoning.
        self.prices.models["none-only-reasoner"] = {
            "supports_reasoning": True, "reasoning_effort_levels": ["none"],
            "input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6,
            "max_input_tokens": 200000, "max_output_tokens": 64000,
            "supported_modalities": ["text"], "supported_output_modalities": ["text"],
        }
        self.assertNotIn("reasoning", official_missing_fields(self.prices, "none-only-reasoner"))
        none_filled = model_profile(self.prices.models["none-only-reasoner"], {"name": "none-only-reasoner"},
                                    include_price=False, custom=CustomPrices({"none-only-reasoner": {"reasoning_efforts": ["high"]}}))
        self.assertEqual(none_filled["reasoning"], {"supported": True, "efforts": None, "default": None},
                         "an explicit only-none list must not be overridden by supplemented efforts")
        pruned, synced, remaining = prune_custom_with_official(
            {"reasoning_efforts": ["high"], "supports_reasoning": True}, self.prices, "none-only-reasoner")
        self.assertEqual((pruned, synced, remaining), (None, ["reasoning"], []),
                         "sync prunes supplemented efforts that contradict an explicit official list")

        # An explicit list wins even without supports_reasoning or any effort flag.
        self.assertEqual(reasoning_levels({"reasoning_effort_levels": ["high"]}), ["high"])


if __name__ == "__main__":
    unittest.main()

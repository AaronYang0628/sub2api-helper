"""Official price catalog: integrity check, caching, name matching and the price comparison."""

import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from decimal import Decimal
from unittest.mock import patch

import httpx

from helper.pricing_catalog import (CustomPrices, PriceCatalog, PriceComparison, admin_cost, admin_models, basis_decimals,
                                    comparison_scope, console_analytics, display_price, model_row, money_text, percent_text,
                                    reference_price)

CATALOG = {
    "gpt-sample": {"input_cost_per_token": 1e-06, "output_cost_per_token": 4e-06,
                   "cache_read_input_token_cost": 1e-07, "cache_creation_input_token_cost": 2e-06},
    "claude-alias": {"alias_of": "gpt-sample"},
    "partial": {"input_cost_per_token": 2e-06},
    "free": {"input_cost_per_token": 0, "output_cost_per_token": 0},
    "no-prices": {"max_input_tokens": 10},
}
URL = "https://prices.example.test/models.json"
BASIS = {"credits_per_cny": "10", "cny_per_usd": "7.2", "effective_at": "2026-12-01T00:00:00+00:00"}
GROUPS = [{"id": 3, "subscription_type": "standard"}, {"id": 4, "subscription_type": "subscription"}, {"id": 5}]


def body_and_digest(data=CATALOG):
    body = json.dumps(data).encode()
    return body, hashlib.sha256(body).hexdigest()


def client_for(body, digest, calls=None):
    def handler(request):
        if calls is not None:
            calls.append(str(request.url))
        if str(request.url) == URL:
            return httpx.Response(200, content=body)
        if str(request.url) == "https://prices.example.test/models.sha256":
            return httpx.Response(200, text=digest + "  models.json\n")
        return httpx.Response(404)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def usage(model, paid, input_tokens=0, output_tokens=0, cache_read=0, cache_write=0, **changes):
    return {"model": model, "requests": 5, "input_tokens": input_tokens, "output_tokens": output_tokens,
            "cache_read_tokens": cache_read, "cache_creation_tokens": cache_write, "total_tokens": input_tokens + output_tokens,
            "cost": paid * 2, "actual_cost": paid, "account_cost": 99.0} | changes


def comparison(catalog, model_prices=None, available=True, basis=BASIS, scope="standard"):
    return PriceComparison(catalog, model_prices, available, basis, scope)


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now = 1000
        self.body, self.digest = body_and_digest()
        self.calls = []
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.release.set()
        self.broken = False

    async def handler(self, request):
        self.calls.append(request.url.path)
        self.entered.set()
        await self.release.wait()
        if self.broken:
            return httpx.Response(503)
        return httpx.Response(200, content=self.digest.encode() if request.url.path.endswith('.sha256') else self.body)

    def instance(self, url=URL):
        item = PriceCatalog(url, httpx.AsyncClient(transport=httpx.MockTransport(self.handler)), ttl=10,
                            clock=lambda: self.now, wall_clock=lambda: self.now, cache_dir=self.dir.name)
        self.addAsyncCleanup(item.close)
        return item

    def snapshot(self):
        path, = Path(self.dir.name).glob('*.cache')
        return path

    async def test_cold_singleflight_and_cancelled_caller(self):
        self.release.clear()
        item = self.instance()
        viewers = [asyncio.create_task(item.ensure()) for _ in range(10)]
        await self.entered.wait()
        viewers[0].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await viewers[0]
        self.release.set()
        self.assertEqual(await asyncio.gather(*viewers[1:]), [True] * 9)
        self.assertCountEqual(self.calls, ['/models.json', '/models.sha256'])
        self.assertEqual(self.snapshot().read_bytes().split(b'\n', 1)[1], self.body)
        self.assertEqual(self.snapshot().stat().st_mode & 0o777, 0o600)

    async def test_restart_expiry_backoff_recovery_and_shutdown(self):
        cold = self.instance()
        self.assertTrue(await cold.ensure())
        first = cold.reference_at
        await cold.close()
        self.now += 9
        item = self.instance()
        self.assertTrue(await item.ensure())
        self.assertFalse(item.stale)
        self.assertEqual(len(self.calls), 2, 'fresh disk snapshot does not fetch')
        self.entered.clear()
        self.release.clear()
        self.now += 1
        self.broken = True
        self.assertEqual(await asyncio.wait_for(asyncio.gather(*(item.ensure() for _ in range(8))), 1), [True] * 8)
        await self.entered.wait()
        self.release.set()
        await item._flight
        self.assertEqual((item.reference_at, item.stale, len(self.calls)), (first, True, 3))
        self.assertTrue(await item.ensure())
        self.now += 299
        self.assertTrue(await item.ensure())
        self.assertEqual(len(self.calls), 3, 'failed refresh is throttled even with a usable old catalog')
        self.now += 1
        self.broken = False
        self.body, self.digest = body_and_digest({'new': {'input_cost_per_token': 0.0}})
        self.assertTrue(await item.ensure())
        await item._flight
        self.assertEqual(item.lookup('new')['input'], 0.0)
        self.assertFalse(item.stale)
        self.assertNotEqual(first, item.reference_at)
        self.assertEqual(self.instance().lookup('new'), item.lookup('new'))
        self.now += 12
        self.entered.clear()
        self.release.clear()
        self.assertTrue(await item.ensure())
        await self.entered.wait()
        await asyncio.wait_for(item.close(), 1)
        self.assertTrue(item.client.is_closed and item._flight.cancelled())

    async def test_bad_refresh_never_replaces_a_good_snapshot(self):
        item = self.instance()
        self.assertTrue(await item.ensure())
        path, first = self.snapshot(), item.reference_at
        saved = path.read_bytes()
        invalid = [b'{', b'[]', b'{}', b'{"error":{"message":"bad"}}', b'{"x":{"mode":"chat"}}',
                   b'{"a":{"input_cost_per_token":1},"bad":{"input_cost_per_token":"invalid"}}',
                   b'{"a":{"input_cost_per_token":1},"bad":false}', b'{"bad":{"input_cost_per_token":NaN}}']
        for body, digest in [(self.body, '0' * 64)] + [(b, hashlib.sha256(b).hexdigest()) for b in invalid]:
            with self.subTest(body=body[:60]):
                self.now += 310
                self.body, self.digest = body, digest
                self.assertTrue(await item.ensure())
                await item._flight
                self.assertTrue(item.stale)
                self.assertEqual((item.lookup('gpt-sample')['input'], item.reference_at, path.read_bytes()), (1.0, first, saved))

    async def test_local_snapshot_is_checked_on_read_and_bound_to_source(self):
        item = self.instance()
        self.assertTrue(await item.ensure())
        path = self.snapshot()
        self.broken = True
        other = self.instance('https://other.test/models.json')
        self.assertFalse(await other.ensure())
        other._path.write_bytes(path.read_bytes())  # copied file still belongs to its original URL
        self.assertFalse(await self.instance(other.url).ensure())
        header, raw = path.read_bytes().split(b'\n', 1)
        for data in [header + b'\n' + raw.replace(b'1e-06', b'2e-06'), b'old-format',
                     header.replace(self.digest.encode(), hashlib.sha256(b'{}').hexdigest().encode()) + b'\n{}']:
            with self.subTest(data=data[:32]):
                path.write_bytes(data)
                rejected = self.instance()
                self.assertFalse(await rejected.ensure())
                self.assertIsNone(rejected.reference_at)
                self.assertIsNone(rejected.lookup('gpt-sample'))
        self.assertFalse(await self.instance('').ensure(), 'disabled source does not use a cache')

    async def test_oversized_or_interrupted_store_preserves_previous_snapshot(self):
        item = self.instance()
        self.assertTrue(await item.ensure())
        path, first = self.snapshot(), item.reference_at
        previous = path.read_bytes()
        self.now += 310
        with patch('helper.pricing_catalog.MAX_BYTES', len(self.body) - 1):
            self.assertFalse(self.instance().models, 'oversized disk snapshot is rejected')
            self.assertTrue(await item.ensure())
            await item._flight
        self.assertEqual((first, previous), (item.reference_at, path.read_bytes()))
        self.now += 310
        self.body, self.digest = body_and_digest({'new': {'input_cost_per_token': 0}})
        with patch.object(Path, 'replace', side_effect=OSError), self.assertLogs('helper.pricing_catalog', 'WARNING'):
            self.assertTrue(await item.ensure())
            await item._flight
        self.assertEqual(list(path.parent.iterdir()), [path], 'no partial write is left')
        self.assertEqual(path.read_bytes(), previous)
        self.assertIsNotNone(item.lookup('new'), 'verified data is still usable in RAM')

    async def test_refresh_bypasses_ttl_and_backoff_and_keeps_trusted_data_on_failure(self):
        item = self.instance()
        self.assertTrue(await item.ensure())
        self.assertEqual(len(self.calls), 2)
        # Warm cache within TTL: ensure() does not fetch, refresh() forces live fetch.
        self.body, self.digest = body_and_digest({'fresh-model': {'input_cost_per_token': 2e-6}})
        self.assertTrue(await item.refresh())
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(item.lookup('fresh-model')['input'], 2.0)
        # Failure returns False and preserves previous verified models.
        self.broken = True
        self.assertFalse(await item.refresh())
        self.assertEqual(item.lookup('fresh-model')['input'], 2.0)
        # Even during retry_at backoff, refresh() bypasses backoff and succeeds once upstream recovers.
        self.broken = False
        self.body, self.digest = body_and_digest({'recovered-model': {'input_cost_per_token': 3e-6}})
        self.assertTrue(await item.refresh())
        self.assertEqual(item.lookup('recovered-model')['input'], 3.0)
        # Disabled or closed catalog returns False.
        self.assertFalse(await self.instance('').refresh())
        await item.close()
        self.assertFalse(await item.refresh())

    async def test_forced_refresh_joins_then_retries_after_an_inherited_failure(self):
        # Orchestration-level contract: refresh() may join a flight started before the call,
        # but when that flight fails it starts one fetch of its own instead of inheriting
        # the failure — and only one, reporting False when the retry also fails.
        item = self.instance()
        self.assertTrue(await item.ensure())
        for retry_succeeds in (True, False):
            with self.subTest(retry_succeeds=retry_succeeds):
                started, gate = [], asyncio.Event()
                async def fake():
                    started.append(len(started))
                    if len(started) == 1:
                        await gate.wait()
                        return False  # the flight that predates refresh() fails
                    return retry_succeeds
                with patch.object(item, '_refresh', side_effect=fake):
                    item._flight = asyncio.create_task(item._refresh())
                    await asyncio.sleep(0)  # the pre-existing flight is now in progress
                    pending = asyncio.create_task(item.refresh())
                    gate.set()
                    self.assertEqual(await pending, retry_succeeds)
                    self.assertEqual(started, [0, 1], 'exactly one retry of its own, never the inherited failure alone')
                await item._flight
        self.assertIsNotNone(item.lookup('gpt-sample'), 'trusted data survives the failures')


class BundledCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_offline_seed_is_immediate_then_replaced_by_verified_live_cache(self):
        from helper.pricing_catalog import DEFAULT_URL, BUNDLED_AT
        entered, release = asyncio.Event(), asyncio.Event()
        body, digest = body_and_digest({'new-live-model': {'input_cost_per_token': 2e-6}})
        failing, calls, now = True, [], [1000]
        async def handler(request):
            calls.append(request.url.path); entered.set(); await release.wait()
            if failing:
                return httpx.Response(503)
            return httpx.Response(200, content=digest.encode() if request.url.path.endswith('.sha256') else body)
        with tempfile.TemporaryDirectory() as directory:
            cat = PriceCatalog(DEFAULT_URL, httpx.AsyncClient(transport=httpx.MockTransport(handler)), cache_dir=directory, clock=lambda: now[0])
            self.addAsyncCleanup(cat.close)
            self.assertTrue(await asyncio.wait_for(cat.ensure(), 1)); await entered.wait()
            self.assertEqual((cat.bundled, cat.reference_at), (True, BUNDLED_AT))
            self.assertEqual(cat.lookup('glm-5.3')['input'], 1.4)
            self.assertEqual(cat.lookup('gpt-6.3-astra'),
                             {'input': 8, 'output': 40, 'cache_read': 0.4, 'cache_write': 10})
            self.assertEqual(comparison(cat).summary()['reference_bundled'], True)
            self.assertIsNone(cat.lookup('not-a-known-model'))
            release.set(); await cat._flight
            self.assertTrue(await cat.ensure()); self.assertEqual(len(calls), 1)
            self.assertFalse(list(Path(directory).glob('*.cache')), 'bundle is not masquerading as a download')
            now[0] += 301; failing = False
            self.assertTrue(await cat.ensure()); await cat._flight
            self.assertFalse(cat.bundled); self.assertEqual(cat.lookup('new-live-model')['input'], 2)
            warm = PriceCatalog(DEFAULT_URL, cache_dir=directory); self.addAsyncCleanup(warm.close)
            self.assertFalse(warm.bundled); self.assertEqual(warm.lookup('new-live-model'), cat.lookup('new-live-model'))
            self.assertIsNone(warm.lookup('glm-5.3'), 'do not mix entries into a verified live directory')
            warm._path.write_bytes(b'corrupted cache')
            self.assertTrue(PriceCatalog(DEFAULT_URL, cache_dir=directory).bundled)
            self.assertFalse(PriceCatalog(URL, cache_dir=directory).models, 'no cross-source fallback')
            self.assertFalse(PriceCatalog('', cache_dir=directory).models)
            with patch('helper.pricing_catalog.BUNDLED_SHA256', '0' * 64):
                self.assertFalse(PriceCatalog(DEFAULT_URL, cache_dir=directory).models, 'tampered seed is refused')


class PriceCatalogTests(unittest.TestCase):
    def test_verified_catalog_is_cached_and_prices_are_per_million(self):
        async def run():
            calls = []
            body, digest = body_and_digest()
            catalog = PriceCatalog(URL, client_for(body, digest, calls), clock=lambda: 100.0)
            self.assertIsNone(catalog.reference_at)
            self.assertTrue(await catalog.ensure())
            self.assertTrue(await catalog.ensure())
            self.assertEqual(len(calls), 2, "one JSON and one hash request, then served from memory")
            self.assertEqual(catalog.lookup("gpt-sample"), {"input": 1.0, "output": 4.0, "cache_read": 0.1, "cache_write": 2.0})
            self.assertRegex(catalog.reference_at, r"^2\d{3}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$", "when these prices were loaded")
            await catalog.close()
        asyncio.run(run())

    def test_hash_mismatch_is_rejected_and_not_retried_immediately(self):
        async def run():
            calls = []
            body, _ = body_and_digest()
            clock = [0.0]
            catalog = PriceCatalog(URL, client_for(body, "0" * 64, calls), clock=lambda: clock[0])
            self.assertFalse(await catalog.ensure())
            self.assertIsNone(catalog.lookup("gpt-sample"))
            self.assertIsNone(catalog.reference_at, "a rejected load is not a price date")
            before = len(calls)
            self.assertFalse(await catalog.ensure())
            self.assertEqual(len(calls), before, "failure is throttled")
            await catalog.close()
        asyncio.run(run())

    def test_stale_catalog_survives_a_failed_refresh(self):
        async def run():
            body, digest = body_and_digest()
            clock = [0.0]
            catalog = PriceCatalog(URL, client_for(body, digest), ttl=10, clock=lambda: clock[0])
            self.assertTrue(await catalog.ensure())
            first = catalog.reference_at
            await catalog.client.aclose()
            catalog.client = client_for(body, "f" * 64)
            clock[0] = 11.0
            self.assertTrue(await catalog.ensure())
            await catalog._flight
            self.assertGreater(catalog.retry_at, clock[0], "the attempted refresh actually failed")
            self.assertIsNotNone(catalog.lookup("gpt-sample"))
            self.assertEqual(catalog.reference_at, first, "the date belongs to the load still served")
            await catalog.close()
        asyncio.run(run())

    def test_name_matching_handles_prefix_date_suffix_alias_and_missing_prices(self):
        catalog = PriceCatalog("")
        catalog.models = {key.lower(): value for key, value in CATALOG.items()}
        self.assertIsNotNone(catalog.lookup("openai/GPT-Sample"))
        self.assertIsNotNone(catalog.lookup("gpt-sample-2026-10-01"))
        self.assertIsNotNone(catalog.lookup("gpt-sample-20261001"))
        self.assertEqual(catalog.lookup("claude-alias")["input"], 1.0)
        self.assertEqual(catalog.lookup("free"), {"input": 0, "output": 0, "cache_read": None, "cache_write": None}, "zero is a published price")
        self.assertIsNone(catalog.lookup("no-prices"))
        self.assertIsNone(catalog.lookup("unknown"))
        self.assertIsNone(catalog.lookup(None))

    def test_reference_price_precedence_is_per_model_not_per_category(self):
        catalog = PriceCatalog("")
        catalog.models = {key.lower(): value for key, value in CATALOG.items()}
        custom_price = {"input": "2.01", "output": "3.00", "cache_read": None, "cache_write": None}
        custom = CustomPrices({name: custom_price for name in ("PARTIAL", "No-Prices", "local")})
        self.assertEqual(reference_price({"model": "Partial"}, catalog, custom, True),
                         ({"input": 2.0, "output": None, "cache_read": None, "cache_write": None}, "catalog"),
                         "a public price is taken whole; its missing output is not filled from the entered price")
        self.assertEqual(reference_price({"model": "provider/NO-PRICES-20260101"}, catalog, custom, True), (custom_price, "custom"))
        self.assertEqual(reference_price({"model": "other"}, catalog, custom, True), (None, None))
        # While the public catalog cannot be read the entered price stands in, still labelled as entered.
        self.assertEqual(reference_price({"model": "PARTIAL"}, catalog, custom, False), (custom_price, "custom"))
        self.assertEqual(reference_price({"model": "other"}, catalog, custom, False), (None, None))
        self.assertEqual(reference_price({"model": "local"}, catalog, None, False), (None, None))

    def test_display_price_is_per_million_and_never_invented(self):
        self.assertEqual(display_price({"input": "9", "output": None, "cache_read": "0.1", "cache_write": 0}),
                         {"input": 9.0, "output": None, "cache_read": 0.1, "cache_write": 0.0}, "saved prices are already per million")
        self.assertEqual(display_price({"input": "1.23456789"}), {"input": 1.234568, "output": None, "cache_read": None, "cache_write": None})
        for price in (None, {}, {"input": None}, {"input": "x"}, {"input": "-1"}, {"input": True}, {"input": "NaN"}, {"input": "1e400"}):
            with self.subTest(price=price):
                self.assertIsNone(display_price(price))

    def test_catalog_costing_uses_decimal_source_not_public_display_rounding(self):
        body = b'{"precise":{"input_cost_per_token":0.000000000000015}}'
        catalog = PriceCatalog("")
        catalog.models = catalog.parse(body, hashlib.sha256(body).hexdigest())
        stat = {"model": "precise", "actual_cost": 1, "input_tokens": 100_000_000, "output_tokens": 0,
                "cache_read_tokens": 0, "cache_creation_tokens": 0}
        self.assertEqual(model_row(stat, catalog)["official"]["input"], 0.0)  # legacy response
        price, source = reference_price(stat, catalog, CustomPrices({}), True)
        self.assertEqual(source, "catalog")
        self.assertEqual(admin_cost(stat, price), (Decimal("0.0000015"), [], False))
        rows, summary = admin_models([stat], catalog, True, comparison(catalog, basis=None))
        self.assertEqual(rows[0]["official"], model_row(stat, catalog)["official"])
        self.assertEqual((rows[0]["comparison"]["status"], rows[0]["comparison"]["reference_usd"]), ("no_basis", "0.0000015"))
        self.assertEqual(summary["actual_cost"], "1.00")

    def test_admin_cost_uses_exact_counts_and_only_flags_missing_nonzero_categories(self):
        stat = {"actual_cost": 2.5, "input_tokens": 2, "output_tokens": 3, "cache_read_tokens": 4, "cache_creation_tokens": 5}
        price = {"input": 0.1, "output": "1.02", "cache_read": "0.05", "cache_write": "2.12"}
        self.assertEqual(admin_cost(stat, price), (Decimal("0.00001406"), [], False))
        self.assertEqual(admin_cost(stat | {"output_tokens": 0}, price | {"cache_write": None, "output": None}),
                         (Decimal("0.0000004"), ["cache_write"], False))
        self.assertEqual(admin_cost(stat | {"actual_cost": None}, price), (Decimal("0.00001406"), [], False))
        for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens"):
            for value in (None, True, -1, "1", float("nan"), float("inf")):
                with self.subTest(key=key, value=value):
                    self.assertEqual(admin_cost(stat | {key: value}, price), (None, [], True))
            self.assertEqual(admin_cost({k: v for k, v in stat.items() if k != key}, price), (None, [], True))
        self.assertEqual(admin_cost(stat | {"input_tokens": 1.0}, price), (None, [], True))

    def test_money_text_keeps_cents_and_rounds_only_beyond_eight_places(self):
        for value, expected in [("0", "0.00"), ("4.5", "4.50"), ("-0.000000001", "0.00"),
                                ("-0.00000001", "-0.00000001"), ("1.023456789", "1.02345679")]:
            self.assertEqual(money_text(Decimal(value)), expected)

    def test_percent_is_signed_in_percent_points_and_never_taken_against_zero(self):
        for difference, reference, expected in [("-1.8", "9", "-20.00"), ("1.8", "9", "20.00"), ("0", "9", "0.00"),
                                                ("-0.0000001", "9", "0.00"), ("2", "3", "66.67"), ("-2", "3", "-66.67"),
                                                ("5", "0", None), ("0", "0", None)]:
            with self.subTest(difference=difference, reference=reference):
                self.assertEqual(percent_text(Decimal(difference), Decimal(reference)), expected)

    def test_effective_price_scales_official_price_by_observed_multiplier(self):
        catalog = PriceCatalog("")
        catalog.models = {"gpt-sample": CATALOG["gpt-sample"]}
        row = model_row({"model": "gpt-sample", "cost": 4, "actual_cost": 3, "requests": 2, "total_tokens": 9,
                         "cache_creation_tokens": 5, "account_cost": 77}, catalog)
        self.assertEqual(row["multiplier"], 0.75)
        self.assertEqual(row["actual"]["input"], 0.75)
        self.assertEqual(row["cache_write_tokens"], 5)
        self.assertNotIn("account_cost", row)
        zero = model_row({"model": "gpt-sample", "cost": 0, "actual_cost": 0}, catalog)
        self.assertIsNone(zero["multiplier"])
        self.assertIsNone(zero["actual"])
        self.assertIsNotNone(zero["official"])
        self.assertNotIn("comparison", zero, "without a comparison the legacy projection carries none")


class ComparisonScopeTests(unittest.TestCase):
    def test_only_one_explicit_group_billed_by_usage_may_be_judged(self):
        self.assertEqual(comparison_scope(GROUPS, 3), "standard")
        self.assertEqual(comparison_scope(GROUPS, 4), "subscription")
        self.assertEqual(comparison_scope(GROUPS, 5), "unknown", "a group that does not say how it bills")
        self.assertEqual(comparison_scope(GROUPS, 6), "mixed", "a group outside the viewer's rows")
        for group_id in (None, 0, "3"):
            with self.subTest(group_id=group_id):
                self.assertEqual(comparison_scope(GROUPS, group_id), "mixed", "all groups mix every billing type")
        self.assertEqual(comparison_scope([], 3), "mixed")
        self.assertEqual(comparison_scope([None, {"id": 3}], 3), "unknown", "a row that does not say how it bills is not pay-as-you-go")

    def test_basis_values_must_be_finite_and_positive(self):
        self.assertEqual(basis_decimals(BASIS), {"credits_per_cny": Decimal("10"), "cny_per_usd": Decimal("7.2")})
        self.assertEqual(basis_decimals({"credits_per_cny": 10, "cny_per_usd": "1E+2"}), {"credits_per_cny": Decimal("10"), "cny_per_usd": Decimal("1E+2")})
        self.assertEqual(basis_decimals({"credits_per_cny": " 3.5 "}), {"credits_per_cny": Decimal("3.5"), "cny_per_usd": None})
        self.assertEqual(basis_decimals({"credits_per_cny": "0", "cny_per_usd": "7.2"}), {"credits_per_cny": None, "cny_per_usd": Decimal("7.2")})
        self.assertEqual(basis_decimals({"credits_per_cny": None, "cny_per_usd": "7.2"}), {"credits_per_cny": None, "cny_per_usd": Decimal("7.2")})
        for document in (None, [], {}, {"credits_per_cny": "0", "cny_per_usd": "-1"}, {"credits_per_cny": "NaN", "cny_per_usd": "Infinity"},
                         {"credits_per_cny": "abc", "cny_per_usd": True}, {"credits_per_cny": "", "cny_per_usd": " "},
                         {"credits_per_cny": "1,5", "cny_per_usd": "3.5.5"}):
            with self.subTest(document=document):
                self.assertEqual(basis_decimals(document), {"credits_per_cny": None, "cny_per_usd": None})


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.catalog = PriceCatalog("")
        self.catalog.models = {key.lower(): value for key, value in CATALOG.items()}

    def compare(self, stats, **options):
        instance = comparison(self.catalog, **options)
        return [instance.row(stat) for stat in stats], instance.summary()

    def test_the_same_usage_cheap_dear_and_level_against_the_reference(self):
        stat = usage("gpt-sample", 72, input_tokens=1_000_000, output_tokens=62_500)  # US$1 input + US$0.25 output
        rows, summary = self.compare([stat])
        self.assertEqual(rows, [{"source": "catalog", "status": "ok", "site_cny": "7.20", "reference_usd": "1.25",
                                 "reference_cny": "9.00", "difference_cny": "-1.80", "percent": "-20.00"}])
        self.assertEqual(summary, {"basis": BASIS, "break_even_credits_per_usd": "72", "reference_at": None, "excluded": 0, "scope": "standard",
                                   "official": {"rows": 1, "actual_cost": "72.00", "reference_usd": "1.25", "site_cny": "7.20",
                                                "reference_cny": "9.00", "difference_cny": "-1.80", "percent": "-20.00"},
                                   "custom": None})
        dear, _ = self.compare([usage("gpt-sample", 108, input_tokens=1_000_000, output_tokens=62_500)])
        self.assertEqual((dear[0]["difference_cny"], dear[0]["percent"]), ("1.80", "20.00"))
        level, _ = self.compare([usage("gpt-sample", 90, input_tokens=1_000_000, output_tokens=62_500)])
        self.assertEqual((level[0]["difference_cny"], level[0]["percent"]), ("0.00", "0.00"))

    def test_zero_reference_has_no_percentage_and_no_usage_is_not_a_saving(self):
        (free, _), = [self.compare([usage("free", 5, input_tokens=1000)])]
        self.assertEqual((free[0]["status"], free[0]["site_cny"], free[0]["reference_usd"], free[0]["reference_cny"],
                          free[0]["difference_cny"], free[0]["percent"]), ("ok", "0.50", "0.00", "0.00", "0.50", None))
        idle, _ = self.compare([usage("gpt-sample", 0)])
        self.assertEqual((idle[0]["site_cny"], idle[0]["reference_usd"], idle[0]["difference_cny"], idle[0]["percent"]), ("0.00", "0.00", "0.00", None))

    def test_a_used_category_without_a_price_excludes_the_whole_row(self):
        stat = usage("partial", 72, input_tokens=1_000_000, output_tokens=62_500)
        rows, summary = self.compare([stat])
        self.assertEqual(rows, [{"source": "catalog", "status": "incomplete", "site_cny": "7.20", "reference_usd": None,
                                 "reference_cny": None, "difference_cny": None, "percent": None,
                                 "missing": {"reference_cny": "缺少已用 Token 类别的单价"}}], "the priced input is not summed alone")
        self.assertEqual((summary["excluded"], summary["official"]), (1, None))
        rows, summary = self.compare([usage("partial", 72, input_tokens=1_000_000)])
        self.assertEqual((rows[0]["status"], rows[0]["reference_usd"]), ("ok", "2.00"))
        self.assertIsNone(summary["custom"])

    def test_excluded_deductions_are_separate_and_converted_after_summing(self):
        stats = [usage('unknown', 1), usage('partial', 1, output_tokens=1)]
        _, summary = self.compare(stats, basis={'credits_per_cny': '3'})
        self.assertEqual(summary['excluded_usage'], {'actual_cost': '2.00', 'site_cny': '0.66666667'})
        self.assertIsNone(summary['official'])
        self.assertIsNone(summary['custom'])
        self.assertEqual(self.compare(stats, basis=None)[1]['excluded_usage'], {'actual_cost': '2.00', 'site_cny': None})
        self.assertEqual(self.compare([usage('unknown', 0)])[1]['excluded_usage'], {'actual_cost': '0.00', 'site_cny': '0.00'})
        for bad in (None, -1, False, float('nan')):
            for rows in (stats + [stats[0] | {'actual_cost': bad}], [stats[0] | {'actual_cost': bad}] + stats):
                self.assertNotIn('excluded_usage', self.compare(rows)[1])

    def test_without_a_basis_the_raw_amounts_remain_and_nothing_is_compared(self):
        stat = usage("gpt-sample", 72, input_tokens=1_000_000, output_tokens=62_500)
        raw = {"rows": 1, "actual_cost": "72.00", "reference_usd": "1.25", "site_cny": None, "reference_cny": None,
               "difference_cny": None, "percent": None}
        for basis in (None, {}, {"credits_per_cny": None, "cny_per_usd": None, "effective_at": "2026-12-01T00:00:00+00:00"}):
            with self.subTest(basis=basis):
                rows, summary = self.compare([stat], basis=basis)
                self.assertEqual((rows[0]["status"], rows[0]["reference_usd"]), ("no_basis", "1.25"))
                self.assertTrue(all(rows[0][key] is None for key in ("site_cny", "reference_cny", "difference_cny", "percent")))
                self.assertIsNone(summary["basis"])
                self.assertEqual(summary["official"], raw)
        for basis, shown in (({"credits_per_cny": "10", "effective_at": "2026-12-01T00:00:00+00:00"},
                              {"credits_per_cny": "10", "cny_per_usd": None, "effective_at": "2026-12-01T00:00:00+00:00"}),
                             ({"credits_per_cny": "0", "cny_per_usd": "7.2"}, {"credits_per_cny": "0", "cny_per_usd": "7.2", "effective_at": None})):
            with self.subTest(basis=basis):
                rows, summary = self.compare([stat], basis=basis)
                self.assertEqual(summary["basis"], shown, "a half-entered basis is shown as it is, and still compares nothing")
                expected = raw | ({"site_cny": "7.20"} if basis.get("credits_per_cny") == "10" else {"reference_cny": "9.00"})
                self.assertEqual((rows[0]["status"], summary["official"]), ("no_basis", expected))
                for key in ("site_cny", "reference_cny", "difference_cny", "percent"):
                    self.assertEqual(rows[0][key], expected[key])

    def test_totals_add_amounts_and_never_average_percentages(self):
        cheap = usage("gpt-sample", 72, input_tokens=1_000_000, output_tokens=62_500)  # ¥1.80 cheaper: 20%
        dear = usage("claude-alias", 18, output_tokens=31_250)  # US$0.125 = ¥0.90, paid ¥1.80: 100% dearer
        rows, summary = self.compare([cheap, dear])
        self.assertEqual([(row["difference_cny"], row["percent"]) for row in rows], [("-1.80", "-20.00"), ("0.90", "100.00")])
        self.assertEqual(summary["official"], {"rows": 2, "actual_cost": "90.00", "reference_usd": "1.375", "site_cny": "9.00",
                                               "reference_cny": "9.90", "difference_cny": "-0.90", "percent": "-9.09"})
        # The same rows in another order give the same totals: they are amounts, not a mean of shares.
        self.assertEqual(self.compare([dear, cheap])[1]["official"], summary["official"])

    def test_cny_figures_are_decimal_and_rounded_once(self):
        basis = {"credits_per_cny": "3", "cny_per_usd": "7", "effective_at": "2026-12-01T00:00:00+00:00"}
        rows, summary = self.compare([usage("gpt-sample", 1, input_tokens=1)], basis=basis)
        self.assertEqual((rows[0]["site_cny"], rows[0]["reference_usd"], rows[0]["reference_cny"], rows[0]["difference_cny"]),
                         ("0.33333333", "0.000001", "0.000007", "0.33332633"))
        self.assertEqual(summary["official"]["difference_cny"], "0.33332633", "the total is rounded after adding, not before")

    def test_public_prices_are_taken_whole_and_entered_ones_stay_apart(self):
        custom = {"gpt-sample": {"input": "9", "output": "9"}, "local": {"input": "1.5", "output": "2"}}
        public, local, unknown = (usage("gpt-sample", 10, input_tokens=1_000_000), usage("local", 30, input_tokens=1_000_000, output_tokens=1_000_000),
                                  usage("unknown", 5))
        rows, summary = self.compare([public, local, unknown], model_prices=custom)
        self.assertEqual([row["source"] for row in rows], ["catalog", "custom", None])
        self.assertEqual((rows[0]["reference_usd"], rows[1]["reference_usd"]), ("1.00", "3.50"))
        self.assertEqual((rows[2]["status"], summary["excluded"]), ("unpriced", 1))
        self.assertEqual(summary["official"], {"rows": 1, "actual_cost": "10.00", "reference_usd": "1.00", "site_cny": "1.00",
                                               "reference_cny": "7.20", "difference_cny": "-6.20", "percent": "-86.11"})
        self.assertEqual(summary["custom"], {"rows": 1, "actual_cost": "30.00", "reference_usd": "3.50", "site_cny": "3.00",
                                             "reference_cny": "25.20", "difference_cny": "-22.20", "percent": "-88.10"})
        # A public price is not completed with the entered one, category by category.
        rows, _ = self.compare([usage("partial", 1, output_tokens=1_000_000)], model_prices={"partial": {"output": "1"}})
        self.assertEqual((rows[0]["source"], rows[0]["status"]), ("catalog", "incomplete"))

    def test_an_unreadable_public_catalog_still_compares_against_entered_prices(self):
        self.catalog.reference_at = "2026-12-01T00:00:00+00:00"
        stat = usage("local", 30, input_tokens=1_000_000, output_tokens=1_000_000)
        rows, summary = self.compare([stat, usage("unknown", 5)], model_prices={"local": {"input": "1.5", "output": "2"}}, available=False)
        self.assertEqual((rows[0]["source"], rows[0]["status"], rows[0]["difference_cny"]), ("custom", "ok", "-22.20"))
        self.assertEqual(rows[1], {"source": None, "status": "unavailable", "site_cny": "0.50", "reference_usd": None,
                                   "reference_cny": None, "difference_cny": None, "percent": None,
                                   "missing": {"reference_cny": "参考价暂不可用"}}, "no price at all is unavailable, not unpriced")
        self.assertEqual((summary["official"], summary["custom"]["rows"], summary["excluded"]), (None, 1, 1))
        self.assertIsNone(summary["reference_at"], "entered prices have no public price date")
        self.assertEqual(self.compare([stat], available=False)[1]["official"], None, "without any entered price nothing is compared")
        self.assertEqual(self.compare([stat], available=False)[0][0]["status"], "unavailable")
        self.assertEqual(self.compare([usage("gpt-sample", 1, input_tokens=1_000_000)])[1]["reference_at"], "2026-12-01T00:00:00+00:00")

    def test_invalid_counts_or_costs_are_excluded_and_never_read_as_free(self):
        base = usage("gpt-sample", 72, input_tokens=1_000_000)
        for change in ({"input_tokens": True}, {"input_tokens": -1}, {"input_tokens": 1.0}, {"actual_cost": None}, {"actual_cost": float("nan")},
                       {"actual_cost": "1"}, {"output_tokens": None}):
            with self.subTest(change=change):
                rows, summary = self.compare([base | change])
                bad_cost = "actual_cost" in change
                self.assertEqual((rows[0]["status"], rows[0]["site_cny"], rows[0]["reference_usd"], rows[0]["reference_cny"]),
                                 ("invalid", None, "1.00", "7.20") if bad_cost else ("invalid", "7.20", None, None))
                self.assertIsNone(rows[0]["difference_cny"])
                self.assertIsNone(rows[0]["percent"])
                self.assertEqual((summary["excluded"], summary["official"]), (1, None))

    def test_a_subscription_or_mixed_scope_is_never_judged(self):
        stats = [usage("gpt-sample", 72, input_tokens=1_000_000), usage("unknown", 5)]
        for scope in ("subscription", "mixed", "unknown"):
            with self.subTest(scope=scope):
                rows, summary = self.compare(stats, scope=scope)
                self.assertEqual([(row["status"], row["source"]) for row in rows], [("scope", "catalog"), ("scope", None)])
                self.assertTrue(all(row[key] is None for row in rows for key in ("site_cny", "difference_cny", "percent")))
                self.assertEqual([(row["reference_usd"], row["reference_cny"]) for row in rows], [("1.00", "7.20"), (None, None)])
                self.assertEqual(set(rows[1]["missing"]), {"reference_cny", "site_cny"})
                self.assertEqual(summary, {"basis": BASIS, "break_even_credits_per_usd": "72", "reference_at": None, "official": None, "custom": None, "excluded": 2, "scope": scope})

    def test_rows_keep_the_unit_prices_and_carry_the_comparison(self):
        instance = comparison(self.catalog, {"local": {"input": "1.5", "output": "2"}})
        public = model_row(usage("gpt-sample", 3, input_tokens=1_000_000, cost=4), self.catalog, instance)
        self.assertEqual(public["official"], {"input": 1.0, "output": 4.0, "cache_read": 0.1, "cache_write": 2.0})
        self.assertEqual((public["multiplier"], public["actual"]["input"]), (0.75, 0.75))
        self.assertEqual((public["price_source"], public["comparison"]["status"]), ("catalog", "ok"))
        self.assertNotIn("custom", public)
        for retired in ("standard", "balance", "invalid", "incomplete"):
            self.assertNotIn(retired, public, "the old per-row profit fields are not computed")
        entered = model_row(usage("local", 30, input_tokens=1_000_000, output_tokens=1_000_000, cost=40), self.catalog, instance)
        self.assertIsNone(entered["official"])
        self.assertEqual(entered["custom"], {"input": 1.5, "output": 2.0, "cache_read": None, "cache_write": None})
        self.assertEqual((entered["multiplier"], entered["actual"]["input"], entered["price_source"]), (0.75, 1.125, "custom"))
        self.assertEqual(entered["comparison"]["reference_usd"], "3.50")
        unknown = model_row(usage("unknown", 5), self.catalog, instance)
        self.assertEqual((unknown["official"], unknown["price_source"], unknown["comparison"]["status"]), (None, None, "unpriced"))
        self.assertNotIn("custom", unknown)
        broken = model_row(usage("gpt-sample", float("nan"), input_tokens=1_000_000), self.catalog, instance)
        self.assertEqual((broken["actual_cost"], broken["multiplier"], broken["actual"], broken["comparison"]["status"]), (None, None, None, "invalid"))

    def test_admin_models_sum_the_raw_deduction_and_keep_net_null(self):
        stats = [usage("gpt-sample", 72, input_tokens=1_000_000), usage("local", 30, input_tokens=1_000_000, output_tokens=1_000_000),
                 usage("unknown", 5), usage("partial", 1, output_tokens=10)]
        rows, summary = admin_models(stats, self.catalog, True, comparison(self.catalog, {"local": {"input": "1.5", "output": "2"}}))
        self.assertEqual([row["price_source"] for row in rows], ["catalog", "custom", None, "catalog"])
        self.assertEqual(summary, {"rows": 4, "unpriced": 1, "estimated": 1, "actual_cost": "102.00", "net": None, "coverage": "ok"})
        rows, summary = admin_models(stats, self.catalog, False, comparison(self.catalog, {}, available=False))
        self.assertEqual((summary["unpriced"], summary["actual_cost"], summary["net"], summary["coverage"]), (None, "0.00", None, "unavailable"))
        self.assertEqual([row["comparison"]["status"] for row in rows], ["unavailable"] * 4)
        self.assertNotIn("net", rows[0])

    def test_console_analytics_keeps_upstream_fields_and_compares_the_same_way(self):
        stats = [usage("gpt-sample", 72, input_tokens=1_000_000, extra_field={"future": [1]}), usage("local", 30, input_tokens=1_000_000, output_tokens=1_000_000),
                 usage("unknown", float("nan"), input_tokens=1_000_000)]
        payload = {"models": [None, 1, *stats], "scope": "admin", "extra": float("inf")}
        body = console_analytics(payload, True, comparison(self.catalog, {"local": {"input": "1.5", "output": "2"}}))
        self.assertEqual((body["scope"], body["extra"]), ("admin", None))
        self.assertEqual(body["pricing"], {"coverage": "ok", "unpriced": 1, "estimated": 0})
        self.assertEqual(body["models"][0]["calculation"]["paid"], "72")
        self.assertEqual({k: v for k, v in body["models"][0].items() if k != "calculation"}, stats[0] | {"price_source": "catalog", "comparison": {
            "source": "catalog", "status": "ok", "site_cny": "7.20", "reference_usd": "1.00", "reference_cny": "7.20", "difference_cny": "0.00", "percent": "0.00"}})
        self.assertEqual(body["models"][1]["comparison"]["difference_cny"], "-22.20")
        self.assertEqual(body["models"][2]["comparison"]["status"], "invalid")
        self.assertEqual((body["models"][2]["actual_cost"], body["models"][2]["invalid"]), (None, True))
        self.assertEqual((body["comparison"]["excluded"], body["comparison"]["scope"]), (1, "standard"))
        for retired in ("official_standard", "margin"):
            self.assertNotIn(retired, body["models"][0])
        for available in (False, True):
            with self.subTest(available=available):
                body = console_analytics({"models": [stats[2]]}, available, comparison(self.catalog, {}, available=available))
                self.assertEqual((body["pricing"]["coverage"], body["models"][0]["comparison"]["status"]), ("ok" if available else "unavailable", "invalid"))
        for scope in ("subscription", "mixed"):
            body = console_analytics({"models": [stats[0]]}, True, comparison(self.catalog, scope=scope))
            self.assertEqual((body["models"][0]["comparison"]["status"], body["comparison"]["scope"], body["comparison"]["official"]), ("scope", scope, None))

    def test_custom_prices_ignore_capability_only_entries_and_fall_back_to_priced_base(self):
        custom = CustomPrices({
            "cap-only": {"input": None, "output": None, "cache_read": None, "cache_write": None, "context_tokens": 128000},
            "base-2026-01-01": {"context_tokens": 200000, "input_modalities": ["text", "image"]},
            "base": {"input": "2.0", "output": "4.0"},
        })
        self.assertEqual(custom.entry_for("cap-only")["context_tokens"], 128000)
        self.assertEqual(custom.match_price("cap-only"), (None, None))
        self.assertIsNone(custom.lookup("cap-only"))
        self.assertEqual(custom.match_entry("base-2026-01-01")[0], "base-2026-01-01")
        self.assertEqual(custom.match_price("base-2026-01-01"), ("base", {"input": "2.0", "output": "4.0"}))
        # Capability-only entries must never enter PriceComparison as source="custom".
        rows, summary = self.compare(
            [usage("cap-only", 10, input_tokens=1_000_000)],
            model_prices={"cap-only": {"context_tokens": 128000, "reasoning_efforts": ["high"]}},
        )
        self.assertEqual((rows[0]["source"], rows[0]["status"]), (None, "unpriced"))
        self.assertIsNone(summary["custom"])
        self.assertEqual(summary["excluded"], 1)


if __name__ == "__main__":
    unittest.main()

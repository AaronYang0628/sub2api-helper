"""Official price catalog: integrity check, caching, name matching and effective prices."""

import asyncio
import hashlib
import json
import unittest
from decimal import Decimal

import httpx

from helper.pricing_catalog import CustomPrices, PriceCatalog, admin_cost, admin_models, console_margin, model_row, money_text, proration, reference_price

CATALOG = {
    "gpt-sample": {"input_cost_per_token": 1e-06, "output_cost_per_token": 4e-06,
                   "cache_read_input_token_cost": 1e-07, "cache_creation_input_token_cost": 2e-06},
    "claude-alias": {"alias_of": "gpt-sample"},
    "no-prices": {"max_input_tokens": 10},
}
URL = "https://prices.example.test/models.json"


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


class PriceCatalogTests(unittest.TestCase):
    def test_verified_catalog_is_cached_and_prices_are_per_million(self):
        async def run():
            calls = []
            body, digest = body_and_digest()
            catalog = PriceCatalog(URL, client_for(body, digest, calls), clock=lambda: 100.0)
            self.assertTrue(await catalog.ensure())
            self.assertTrue(await catalog.ensure())
            self.assertEqual(len(calls), 2, "one JSON and one hash request, then served from memory")
            self.assertEqual(catalog.lookup("gpt-sample"), {"input": 1.0, "output": 4.0, "cache_read": 0.1, "cache_write": 2.0})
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
            catalog.client = client_for(body, "f" * 64)
            clock[0] = 11.0
            self.assertTrue(await catalog.ensure())
            self.assertIsNotNone(catalog.lookup("gpt-sample"))
            await catalog.close()
        asyncio.run(run())

    def test_name_matching_handles_prefix_date_suffix_alias_and_missing_prices(self):
        catalog = PriceCatalog("")
        catalog.models = {key.lower(): value for key, value in CATALOG.items()}
        self.assertIsNotNone(catalog.lookup("openai/GPT-Sample"))
        self.assertIsNotNone(catalog.lookup("gpt-sample-2026-10-01"))
        self.assertIsNotNone(catalog.lookup("gpt-sample-20261001"))
        self.assertEqual(catalog.lookup("claude-alias")["input"], 1.0)
        self.assertIsNone(catalog.lookup("no-prices"))
        self.assertIsNone(catalog.lookup("unknown"))
        self.assertIsNone(catalog.lookup(None))

    def test_reference_price_precedence_is_per_model_not_per_category(self):
        catalog = PriceCatalog("")
        catalog.models = {"partial": {"input_cost_per_token": 0}, "no-prices": CATALOG["no-prices"]}
        custom_price = {"input": "2.01", "output": "3.00", "cache_read": None, "cache_write": None}
        custom = CustomPrices({name: custom_price for name in ("PARTIAL", "No-Prices")})
        self.assertEqual(reference_price({"model": "Partial"}, catalog, custom, True),
                         ({"input": 0.0, "output": None, "cache_read": None, "cache_write": None}, "catalog"))
        self.assertEqual(reference_price({"model": "provider/NO-PRICES-20260101"}, catalog, custom, True), (custom_price, "custom"))
        self.assertEqual(reference_price({"model": "other"}, catalog, custom, True), (None, None))
        for name in ("partial", "no-prices"):
            self.assertEqual(reference_price({"model": name}, catalog, custom, False), (None, None))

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
        rows, _ = admin_models([stat], catalog, True, {"model_prices": {}, "cost_items": []}, 1, False)
        self.assertEqual(rows[0]["official"], model_row(stat, catalog)["official"])
        self.assertEqual(rows[0]["standard"], "0.0000015")

    def test_admin_cost_uses_exact_counts_and_only_flags_missing_nonzero_categories(self):
        stat = {"actual_cost": 2.5, "input_tokens": 2, "output_tokens": 3, "cache_read_tokens": 4, "cache_creation_tokens": 5}
        price = {"input": 0.1, "output": "1.02", "cache_read": "0.05", "cache_write": "2.12"}
        self.assertEqual(admin_cost(stat, price), (Decimal("0.00001406"), [], False))
        self.assertEqual(admin_cost(stat | {"output_tokens": 0}, price | {"cache_write": None, "output": None}),
                         (Decimal("0.0000004"), ["cache_write"], False))
        for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens", "actual_cost"):
            for value in (None, True, -1, "1", float("nan"), float("inf")):
                with self.subTest(key=key, value=value):
                    self.assertEqual(admin_cost(stat | {key: value}, price), (None, [], True))
            self.assertEqual(admin_cost({k: v for k, v in stat.items() if k != key}, price), (None, [], True))
        self.assertEqual(admin_cost(stat | {"input_tokens": 1.0}, price), (None, [], True))

    def test_console_margin_uses_the_best_reference_and_valid_usage(self):
        catalog = PriceCatalog("")
        catalog.models = CATALOG
        custom = CustomPrices({name: {"input": "1.00000001"} for name in ("gpt-sample", "local")})
        stat = {"input_tokens": 1_000_000, "output_tokens": 0, "cache_read_tokens": 0, "cache_creation_tokens": 0,
                "actual_cost": 0.5, "account_cost": 100}
        for name, changes, available, expected in [
            ("gpt-sample", {}, True, ("1.00", "-0.50", "catalog", [])),
            ("local", {}, True, ("1.00000001", "-0.50000001", "custom", [])),
            ("local", {"output_tokens": 1}, True, ("1.00000001", "-0.50000001", "custom", ["output"])),
            ("other", {}, True, (None, None, None, [])),
            ("local", {"cache_read_tokens": -1}, True, (None, None, "custom", [])),
            ("gpt-sample", {"actual_cost": float("nan")}, True, (None, None, "catalog", [])),
            ("local", {}, False, (None, None, None, [])),
        ]:
            with self.subTest(name=name, changes=changes, available=available):
                self.assertEqual(console_margin(stat | {"model": name} | changes, catalog, custom, available), expected)

    def test_money_text_keeps_cents_and_rounds_only_beyond_eight_places(self):
        for value, expected in [("0", "0.00"), ("4.5", "4.50"), ("-0.000000001", "0.00"),
                                ("-0.00000001", "-0.00000001"), ("1.023456789", "1.02345679")]:
            self.assertEqual(money_text(Decimal(value)), expected)

    def test_proration_for_day_month_and_year_uses_range_not_calendar_month(self):
        items = [{"name": period, "period": period, "amount": amount}
                 for period, amount in (("day", "0.50"), ("month", "45.00"), ("year", "90.00"))]
        for days in (1, 30, 31, 366):
            with self.subTest(days=days):
                total, costs = proration(days, items)
                self.assertEqual(total, days * Decimal("2.25"))
                for cost, item, monthly, daily in zip(costs, items, ("15.00", "45.00", "7.50"), ("0.5", "1.5", "0.25")):
                    self.assertEqual(cost, item | {"monthly": monthly, "share": format(days * Decimal(daily), ".2f"),
                                                   "payment_icon": "", "payment_method": "", "paid_at": None})

    def test_payment_details_are_display_only_for_proration(self):
        item = {"name": "rent", "period": "month", "amount": "30"}
        details = {"payment_icon": "bank", "payment_method": "转账", "paid_at": "2024-02-29"}
        total, costs = proration(10, [item])
        with_date, with_details = proration(10, [item | details])
        self.assertEqual(total, Decimal("10"))
        self.assertEqual(with_date, total)
        self.assertEqual(with_details, [costs[0] | details])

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


if __name__ == "__main__":
    unittest.main()

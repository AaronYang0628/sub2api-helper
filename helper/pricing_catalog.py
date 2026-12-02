"""Official model price catalog (same LiteLLM-derived list sub2api bills against).

The catalog is fetched server-side, verified against its published SHA-256 and
cached in memory. Nothing about users or this deployment is sent upstream.
"""

import asyncio
import hashlib
import hmac
import json
import math
import re
import time
from decimal import Decimal
from typing import Any

import httpx

DEFAULT_URL = "https://raw.githubusercontent.com/Wei-Shaw/model-price-repo/main/model_prices_and_context_window.json"
MAX_BYTES = 8 * 1024 * 1024
TTL_SECONDS = 6 * 3600
RETRY_SECONDS = 300
PRICE_KEYS = {
    "input": "input_cost_per_token",
    "output": "output_cost_per_token",
    "cache_read": "cache_read_input_token_cost",
    "cache_write": "cache_creation_input_token_cost",
}
_DATE_SUFFIX = re.compile(r"-(?:\d{8}|\d{4}-\d{2}-\d{2})$")


def _per_million(value: Any, *, exact=False):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    decimal = Decimal(str(value))
    if not decimal.is_finite() or decimal < 0:
        return None
    # Both API projections must fit a JSON number. Keep the historical float rounding only
    # for the public display; costing must not multiply a prematurely rounded unit price.
    display = float(decimal) * 1_000_000
    if not math.isfinite(display):
        return None
    return decimal * 1_000_000 if exact else round(display, 6)


def official_price(entry: Any, *, exact=False):
    if not isinstance(entry, dict):
        return None
    prices = {name: _per_million(entry.get(key), exact=exact) for name, key in PRICE_KEYS.items()}
    return prices if any(value is not None for value in prices.values()) else None


def name_candidates(model):
    name = str(model or "").strip().lower()
    candidates = [name, name.rsplit("/", 1)[-1]]
    candidates += [_DATE_SUFFIX.sub("", item) for item in candidates]
    return dict.fromkeys(candidates)


class PriceCatalog:
    def __init__(self, url: str = DEFAULT_URL, client: httpx.AsyncClient | None = None,
                 ttl: float = TTL_SECONDS, clock=time.monotonic):
        self.url = url
        self.client = client
        self.ttl = ttl
        self.clock = clock
        self.models: dict[str, Any] = {}
        self.loaded_at: float | None = None
        self.retry_at = 0.0
        self.lock = asyncio.Lock()

    @staticmethod
    def parse(body: bytes, digest_text: str) -> dict[str, Any]:
        expected = digest_text.strip().split()[0].lower() if digest_text.strip() else ""
        if not re.fullmatch(r"[0-9a-f]{64}", expected) or not hmac.compare_digest(hashlib.sha256(body).hexdigest(), expected):
            raise ValueError("价格库校验失败")
        data = json.loads(body, parse_float=Decimal)
        if not isinstance(data, dict):
            raise ValueError("价格库格式不兼容")
        return {str(name).lower(): entry for name, entry in data.items() if isinstance(entry, dict)}

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()

    async def _fetch(self, url: str) -> bytes:
        if self.client is None:
            self.client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=8.0), follow_redirects=False)
        async with self.client.stream("GET", url) as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    raise ValueError("价格库过大")
            return bytes(body)

    async def refresh(self) -> None:
        body, digest = await asyncio.gather(self._fetch(self.url), self._fetch(re.sub(r"\.json$", "", self.url) + ".sha256"))
        self.models = self.parse(body, digest.decode("utf-8", "replace"))
        self.loaded_at = self.clock()

    async def ensure(self) -> bool:
        """Load or refresh when stale. Returns True when any catalog is available."""
        if not self.url:
            return False
        now = self.clock()
        if self.loaded_at is not None and now - self.loaded_at < self.ttl:
            return True
        if now < self.retry_at:
            return bool(self.models)
        async with self.lock:
            now = self.clock()
            if self.loaded_at is not None and now - self.loaded_at < self.ttl:
                return True
            try:
                await self.refresh()
            except (httpx.HTTPError, ValueError, UnicodeError):
                self.retry_at = self.clock() + RETRY_SECONDS
        return bool(self.models)

    def _entries(self, model: str):
        """Catalog entries for a model name, best candidate first (see lookup)."""
        for candidate in name_candidates(model):
            entry = self.models.get(candidate)
            if isinstance(entry, dict):
                if isinstance(entry.get("alias_of"), str):
                    entry = self.models.get(entry["alias_of"].lower(), entry)
                yield entry

    def lookup(self, model: str, *, exact=False):
        for entry in self._entries(model):
            price = official_price(entry, exact=exact)
            if price:
                return price
        return None

    def entry_for(self, model: str) -> Any:
        """The public catalog entry behind lookup(): the same name matching, but the
        entry is returned even when it carries no price (modalities and reasoning levels)."""
        return next(self._entries(model), None)


def model_row(stat: dict[str, Any], catalog: PriceCatalog) -> dict[str, Any]:
    """Project one upstream ModelStat into official vs. effective unit prices.

    sub2api exposes only per-model cost totals, so the effective price is the
    official price scaled by the observed multiplier actual_cost / cost.
    """
    return _model_row(stat, catalog.lookup(stat.get("model")))


def _valid_actual(value):
    return (isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)
            and Decimal(str(value)).is_finite() and value >= 0)


def _model_row(stat, official, *, finite_only=False):
    def number(key):
        value = stat.get(key)
        if finite_only and isinstance(value, float) and not math.isfinite(value):
            return 0  # JSON cannot represent non-finite upstream values; admin_cost checks the original.
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    cost, actual = number("cost"), number("actual_cost")
    if finite_only and not _valid_actual(stat.get("actual_cost")):
        actual = None  # Unknown is not a free request. Keep the ordinary viewer's legacy projection above.
    multiplier = round(actual / cost, 6) if cost > 0 and actual is not None else None
    effective = None
    if official and multiplier is not None:
        effective = {key: None if value is None else round(value * multiplier, 6) for key, value in official.items()}
    return {
        "model": str(stat.get("model") or ""),
        "requests": number("requests"),
        "input_tokens": number("input_tokens"),
        "output_tokens": number("output_tokens"),
        "cache_read_tokens": number("cache_read_tokens"),
        "cache_write_tokens": number("cache_creation_tokens"),
        "total_tokens": number("total_tokens"),
        "cost": cost,
        "actual_cost": actual,
        "multiplier": multiplier,
        "official": official,
        "actual": effective,
    }


class CustomPrices:
    def __init__(self, model_prices):
        self.prices = {name.strip().lower(): price for name, price in model_prices.items()}

    def lookup(self, model):
        return next((self.prices[key] for key in name_candidates(model) if key in self.prices), None)


def reference_price(stat, catalog, custom, catalog_available):
    if catalog_available:
        model = stat.get("model")
        price = catalog.lookup(model, exact=True)
        if price is not None:
            return price, "catalog"
        price = custom.lookup(model)
        if price is not None:
            return price, "custom"
    return None, None


TOKEN_FIELDS = {"input": "input_tokens", "output": "output_tokens", "cache_read": "cache_read_tokens",
                "cache_write": "cache_creation_tokens"}


def admin_cost(stat, price):
    """Validate raw upstream data before model_row's display defaults can hide a missing value."""
    if (not _valid_actual(stat.get("actual_cost"))
            or any(type(stat.get(key)) is not int or stat[key] < 0 for key in TOKEN_FIELDS.values())):
        return None, [], True
    if price is None:
        return None, [], False
    standard, incomplete = Decimal(0), []
    for category, key in TOKEN_FIELDS.items():
        unit = price.get(category)
        if unit is not None:
            standard += stat[key] * Decimal(str(unit)) / 1_000_000
        elif stat[key]:
            incomplete.append(category)
    return standard, incomplete, False


def money_text(value: Decimal) -> str:
    whole, fraction = format(value, ".8f").split(".")
    fraction = fraction.rstrip("0").ljust(2, "0")
    return "0.00" if whole == "-0" and fraction == "00" else f"{whole}.{fraction}"


def console_margin(stat, catalog, custom, available):
    """The portal's per-model estimate, without changing the console's upstream fields."""
    price, source = reference_price(stat, catalog, custom, available)
    standard, incomplete, _ = admin_cost(stat, price)
    if standard is None:
        return None, None, source, incomplete
    return money_text(standard), money_text(Decimal(str(stat["actual_cost"])) - standard), source, incomplete


def _finite_json(value):
    if isinstance(value, dict):
        return {key: _finite_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite_json(item) for item in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def console_analytics(payload, catalog, model_prices, available):
    custom = CustomPrices(model_prices)
    rows = []
    unpriced = estimated = 0
    for stat in payload["models"]:
        if not isinstance(stat, dict):
            continue
        standard, margin, source, incomplete = console_margin(stat, catalog, custom, available)
        row = {**stat, "official_standard": standard, "margin": margin}
        if not _valid_actual(stat.get("actual_cost")):
            row.update(actual_cost=None, invalid=True)
        if available and source is None:
            unpriced += 1
        if incomplete:
            estimated += 1
        rows.append(row)
    return _finite_json({**payload, "models": rows, "pricing": {"coverage": "ok" if available else "unavailable",
                                                                "unpriced": unpriced, "estimated": estimated}})


def proration(days, items):
    total, costs = Decimal(0), []
    for item in items:
        period, amount = item["period"], Decimal(item["amount"])
        monthly = amount * 30 if period == "day" else amount / 12 if period == "year" else amount
        share = monthly * days / 30
        total += share
        costs.append({"name": item["name"], "period": period, "amount": money_text(amount),
                      "monthly": money_text(monthly), "share": money_text(share), "paid_at": item.get("paid_at"),
                      "payment_method": item.get("payment_method", ""), "payment_icon": item.get("payment_icon", "")})
    return total, costs


def admin_models(stats, catalog, available, settings, days, group_scope):
    """Price the full upstream result. Round only at projection, never when adding row totals."""
    custom = CustomPrices(settings["model_prices"])
    summary = {"scope": "group" if group_scope else "all", "days": days, "rows": len(stats),
               "unpriced": None, "estimated": None, "actual_cost": None, "standard": None, "balance": None,
               "fixed_cost": None, "net": None, "costs": [], "coverage": "ok" if available else "unavailable"}
    models = []
    unpriced = estimated = 0
    total_actual = total_standard = Decimal(0)
    for stat in stats:
        price, source = reference_price(stat, catalog, custom, available)
        # Keep the existing public unit-price projection; only the new estimate uses exact units.
        official = catalog.lookup(stat.get("model")) if source == "catalog" else None
        row = _model_row(stat, official, finite_only=True)
        row.update(price_source=source, standard=None, balance=None)
        models.append(row)
        if not available:
            continue
        standard, incomplete, invalid = admin_cost(stat, price)
        if invalid:
            row["invalid"] = True
        if source is None:
            unpriced += 1
        if source == "custom":
            row["custom"] = {k: None if v is None else money_text(Decimal(v)) for k, v in price.items()}
            if row["multiplier"] is not None:
                # The legacy multiplier is rounded for display; use the underlying costs here.
                paid, billed = Decimal(str(row["actual_cost"])), Decimal(str(row["cost"]))
                row["actual"] = {k: None if v is None else float(money_text(Decimal(v) * paid / billed))
                                 for k, v in price.items()}
        if standard is not None:
            actual = Decimal(str(stat["actual_cost"]))
            row.update(standard=money_text(standard), balance=money_text(actual - standard))
            total_standard += standard
            total_actual += actual
            if incomplete:
                row["incomplete"] = incomplete
                estimated += 1
    if available:
        balance = total_actual - total_standard
        summary.update(unpriced=unpriced, estimated=estimated, actual_cost=money_text(total_actual),
                       standard=money_text(total_standard), balance=money_text(balance))
        if not group_scope:
            fixed_cost, summary["costs"] = proration(days, settings["cost_items"])
            summary.update(fixed_cost=money_text(fixed_cost), net=money_text(balance - fixed_cost))
    return models, summary

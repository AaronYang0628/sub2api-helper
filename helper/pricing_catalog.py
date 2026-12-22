"""Official model price catalog (same LiteLLM-derived list sub2api bills against).

The catalog is fetched server-side, verified against its published SHA-256 and
cached in memory and, when configured, beside the database. Only the public catalog
is cached, never a viewer's usage, group listings or local price settings.
"""

import asyncio
from contextlib import suppress
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile
import time
from decimal import Decimal, localcontext
from typing import Any

import httpx

DEFAULT_URL = "https://raw.githubusercontent.com/Wei-Shaw/model-price-repo/main/model_prices_and_context_window.json"
# Exact published bytes at model-price-repo/8994b45430f8944bf4ca735c322a1f069f3727e5.
# Digest is the upstream .sha256 at that commit; the date is the snapshot's version, not boot time.
BUNDLED_PATH = Path(__file__).with_name('resources') / 'public-model-prices.json'
BUNDLED_SHA256 = 'c0ed6d28a08800f07180cb9368ac99fab3cc93a951f62dc98266f53849668ad9'
BUNDLED_AT = '2026-12-12T02:31:35+00:00'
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
BASIS_KEYS = ("credits_per_cny", "cny_per_usd")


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


def _decimal(value: Any) -> Decimal | None:
    """A unit price or basis value wherever it was stored: JSON text or a number. Zero is a
    price; anything negative, non-finite or unreadable is missing."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        decimal = Decimal(str(value).strip())
    except (ArithmeticError, ValueError):
        return None
    return decimal if decimal.is_finite() and decimal >= 0 else None


def display_price(price: Any):
    """A saved unit price as the public one is shown. Saved prices are already US$ per million
    tokens (the editor's unit), so they are only rounded for display; None where unset."""
    if not isinstance(price, dict):
        return None
    units = {}
    for name in PRICE_KEYS:
        value = _decimal(price.get(name))
        units[name] = None if value is None or not math.isfinite(float(value)) else round(float(value), 6)
    return units if any(value is not None for value in units.values()) else None


def name_candidates(model):
    name = str(model or "").strip().lower()
    candidates = [name, name.rsplit("/", 1)[-1]]
    candidates += [_DATE_SUFFIX.sub("", item) for item in candidates]
    return dict.fromkeys(candidates)


class PriceCatalog:
    def __init__(self, url: str = DEFAULT_URL, client: httpx.AsyncClient | None = None,
                 ttl: float = TTL_SECONDS, clock=time.monotonic, *, cache_dir=None, wall_clock=time.time):
        self.url = url
        self.client = client
        self.ttl = ttl
        self.clock, self.wall_clock = clock, wall_clock
        self.models: dict[str, Any] = {}
        self.loaded_at: float | None = None
        self.reference_at: str | None = None  # last verified download, not last disk read
        self.retry_at = 0.0
        self._flight: asyncio.Task | None = None
        self._closed = False
        self.bundled = False
        self._source = hashlib.sha256(url.encode()).hexdigest()
        self._path = Path(cache_dir) / f"price-catalog-{self._source}.cache" if cache_dir is not None and url else None
        if self._path is not None:
            self._restore()  # once, at app assembly; never read a cache file on the request path
        if not self.models and url == DEFAULT_URL:
            # A factory fallback, not a freshly downloaded snapshot. loaded_at stays None:
            # first access checks for newer data in the background even on the snapshot date.
            try:
                with BUNDLED_PATH.open('rb') as source:
                    body = source.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES:
                    raise ValueError('snapshot too large')
                self.models = self.parse(body, BUNDLED_SHA256)
                self.bundled = True
                self.reference_at = BUNDLED_AT
            except (OSError, ValueError, ArithmeticError, RecursionError):
                logging.getLogger(__name__).warning('内置公开价格目录不可用，将尝试联网校验')

    @property
    def stale(self):
        return self.loaded_at is not None and self.clock() - self.loaded_at >= self.ttl

    @staticmethod
    def parse(body: bytes, digest_text: str) -> dict[str, Any]:
        expected = digest_text.strip().split()[0].lower() if digest_text.strip() else ""
        if not re.fullmatch(r"[0-9a-f]{64}", expected) or not hmac.compare_digest(hashlib.sha256(body).hexdigest(), expected):
            raise ValueError("价格库校验失败")
        def reject_constant(_):
            raise ValueError("价格库包含非 JSON 数值")

        data = json.loads(body, parse_float=Decimal, parse_constant=reject_constant)
        if not isinstance(data, dict):
            raise ValueError("价格库格式不兼容")
        models = {}
        priced = False
        for name, entry in data.items():
            if name == "sample_spec":  # LiteLLM schema documentation, not a model
                continue
            if not name.strip() or not isinstance(entry, dict):
                raise ValueError("价格库条目不兼容")
            for key in PRICE_KEYS.values():
                if (unit := entry.get(key)) is not None:
                    if _per_million(unit) is None:
                        raise ValueError("价格库单价格式不兼容")
                    priced = True
            models[name.lower()] = entry
        if not priced:  # including {}, error envelopes and catalogs carrying no usable price
            raise ValueError("价格库缺少有效单价")
        return models

    def _restore(self):
        # A bounded versioned header + the exact published bytes (Decimal precision and digest).
        # Bind the source inside the snapshot as well as its filename; never persist a URL or key.
        try:
            with self._path.open("rb") as snapshot:
                version, source, timestamp, digest = snapshot.readline(512).decode("ascii").strip().split()
                if version != "v1" or source != self._source:
                    return
                verified = int(timestamp)
                age = self.wall_clock() - verified
                if verified < 0 or age < 0:
                    return
                reference_at = datetime.fromtimestamp(verified, timezone.utc).isoformat(timespec="seconds")
                body = snapshot.read(MAX_BYTES + 1)
            if len(body) <= MAX_BYTES:
                self.models = self.parse(body, digest)
                self.reference_at = reference_at
                self.loaded_at = self.clock() - age
        except (OSError, ValueError, ArithmeticError, RecursionError):
            pass  # missing, truncated or incompatible: try a cold load, not unverified prices

    def _persist(self, body, digest, verified):
        # Same filesystem; a short write, full disk or interruption leaves the old snapshot intact.
        path = self._path
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as stream:
                tmp = Path(stream.name)
                stream.write(f"v1 {self._source} {verified} {digest}\n".encode("ascii"))
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            tmp.replace(path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    async def close(self) -> None:
        self._closed = True
        if self._flight is not None:
            self._flight.cancel()
            with suppress(asyncio.CancelledError):
                await self._flight
        if self.client is not None:
            await self.client.aclose()

    async def _fetch(self, url: str, limit: int) -> bytes:
        if self.client is None:
            self.client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=8.0), follow_redirects=False)
        async with self.client.stream("GET", url) as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(body) + len(chunk) > limit:
                    raise ValueError("价格库过大")
                body.extend(chunk)
            return bytes(body)

    async def _refresh(self):
        phase = '校验文件下载'
        try:
            async with asyncio.timeout(30):
                digest = await self._fetch(re.sub(r"\.json$", "", self.url) + ".sha256", 4096)
                phase = '目录下载'
                body = await self._fetch(self.url, MAX_BYTES)
            phase = '摘要或目录格式校验'
            digest_text = digest.decode("ascii").strip()
            models = await asyncio.to_thread(self.parse, body, digest_text)
            verified = int(self.wall_clock())
            if self._path is not None:
                write = asyncio.create_task(asyncio.to_thread(self._persist, body, digest_text.split()[0], verified))
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    # A thread cannot be cancelled during rename: finish it before leaving shutdown.
                    with suppress(OSError):
                        await write
                    raise
                except OSError:
                    logging.getLogger(__name__).warning("无法保存公开价格库缓存，本次使用内存缓存")
            self.models = models
            self.bundled = False
            self.loaded_at = self.clock()
            self.reference_at = datetime.fromtimestamp(verified, timezone.utc).isoformat(timespec="seconds")
            self.retry_at = 0.0
            return True
        except (httpx.HTTPError, TimeoutError, ValueError, ArithmeticError, RecursionError) as exc:
            self.retry_at = self.clock() + RETRY_SECONDS  # keep the last trusted source and its date
            # Exception messages may contain a configured URL or remote text. Log fixed categories only.
            reason = (f'HTTP {exc.response.status_code}' if isinstance(exc, httpx.HTTPStatusError) else
                      '超时' if isinstance(exc, (TimeoutError, httpx.TimeoutException)) else
                      '网络异常' if isinstance(exc, httpx.HTTPError) else '格式、大小或校验不符')
            source = '内置快照' if self.bundled else '已核验缓存' if self.models else '无可用目录'
            logging.getLogger(__name__).warning('公开价格库刷新失败：%s / %s；%s，%s 秒后可重试', phase, reason, source, RETRY_SECONDS)
            return False

    async def refresh(self) -> bool:
        """Force a fresh verified network refresh bypassing TTL and backoff.

        An in-flight fetch is joined (coalescing is fine for a success), but a forced
        refresh never inherits a failure from a fetch that predates the call: it starts
        one more attempt of its own, since backoff does not apply here."""
        if not self.url or self._closed:
            return False
        for _ in range(2):  # join the current flight once, then at most one retry of our own
            flight = self._flight
            if flight is None or flight.done():
                flight = self._flight = asyncio.create_task(self._refresh())
            if await asyncio.shield(flight):
                return True
            if self._closed:
                return False
        return False

    async def ensure(self) -> bool:
        """Cold callers share one fetch; warm callers never wait for a network refresh."""
        if not self.url or self._closed:
            return False
        if (self.loaded_at is not None and not self.stale) or self.clock() < self.retry_at:
            return bool(self.models)
        # No await between checking and assigning: one task across both pages on this worker.
        if self._flight is None or self._flight.done():
            self._flight = asyncio.create_task(self._refresh())
        if not self.models:
            await asyncio.shield(self._flight)  # one disconnected viewer doesn't cancel the others' fetch
        return bool(self.models)

    def _entries(self, model: str):
        """(Resolved key, entry), in match order. A dangling alias retains its own entry."""
        for candidate in name_candidates(model):
            entry = self.models.get(candidate)
            if isinstance(entry, dict):
                alias = entry.get("alias_of")
                if isinstance(alias, str) and alias.lower() in self.models:
                    candidate = alias.lower()
                    entry = self.models[candidate]
                yield candidate, entry

    def match_price(self, model: str, *, exact=False):
        for key, entry in self._entries(model):
            price = official_price(entry, exact=exact)
            if price:
                return key, price
        return None, None

    def lookup(self, model: str, *, exact=False):
        return self.match_price(model, exact=exact)[1]

    def entry_for(self, model: str) -> Any:
        """The public catalog entry behind lookup(): the same name matching, but the
        entry is returned even when it carries no price (modalities and reasoning levels)."""
        return next((entry for _, entry in self._entries(model)), None)


class CustomPrices:
    def __init__(self, model_prices):
        self.prices = {str(name).strip().lower(): price for name, price in (model_prices or {}).items()}

    def match_entry(self, model):
        return next(((key, self.prices[key]) for key in name_candidates(model)
                     if key in self.prices and isinstance(self.prices[key], dict)), (None, None))

    def entry_for(self, model):
        return self.match_entry(model)[1]

    def match_price(self, model):
        for key in name_candidates(model):
            entry = self.prices.get(key)
            if isinstance(entry, dict) and any(_decimal(entry.get(name)) is not None for name in PRICE_KEYS):
                return key, entry
        return None, None

    def lookup(self, model):
        return self.match_price(model)[1]


def _reference_match(stat, catalog, custom, catalog_available):
    """The reference unit prices of one model, exact and per million: the verified public
    catalog's when it carries any, otherwise the administrator's entered price — also while
    the public catalog cannot be read. The source tells them apart; an entered price is
    never the vendor's and must be labelled as entered wherever it is shown."""
    name = stat.get("model")
    key, price = catalog.match_price(name, exact=True) if catalog_available else (None, None)
    if price is not None:
        return price, "catalog", key
    key, price = custom.match_price(name) if custom is not None else (None, None)
    return (price, "custom", key) if price is not None else (None, None, None)


def reference_price(stat, catalog, custom, catalog_available):
    return _reference_match(stat, catalog, custom, catalog_available)[:2]


TOKEN_FIELDS = {"input": "input_tokens", "output": "output_tokens", "cache_read": "cache_read_tokens",
                "cache_write": "cache_creation_tokens"}


def _operand(value):
    """Keep Decimal operands readable and unrounded (even below the display precision)."""
    if value is None:
        return None
    if not value:
        return "0"
    if not -32 <= value.adjusted() <= 64:
        return str(value)  # do not expand an extreme exponent into a huge response
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _reference_cost(stat, price):
    """One reference estimate and its derivation. Count each billing bucket only once."""
    standard, incomplete, invalid, parts = Decimal(0), [], False, []
    for category, key in TOKEN_FIELDS.items():
        raw = stat.get(key)
        tokens = raw if type(raw) is int and raw >= 0 else None
        unit = _decimal(price.get(category)) if price is not None else None
        subtotal = None
        if tokens is None:
            invalid = True
        elif unit is not None:
            subtotal = tokens * unit / 1_000_000
            standard += subtotal
        elif tokens == 0:
            subtotal = Decimal(0)  # no usage, not a claim that the unit price is zero
        else:
            incomplete.append(category)
        parts.append({"kind": category, "tokens": str(tokens) if tokens is not None else None,
                      "unit_usd_million": _operand(unit), "subtotal_usd": _operand(subtotal)})
    if invalid or price is None:
        return None, [], invalid, parts
    return standard, incomplete, False, parts


def admin_cost(stat, price):
    """Estimate reference USD from raw token counts, independent of how this usage was billed."""
    return _reference_cost(stat, price)[:3]


def _valid_actual(value):
    return (isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)
            and Decimal(str(value)).is_finite() and value >= 0)


def money_text(value: Decimal) -> str:
    whole, fraction = format(value, ".8f").split(".")
    fraction = fraction.rstrip("0").ljust(2, "0")
    return "0.00" if whole == "-0" and fraction == "00" else f"{whole}.{fraction}"


def comparable_amount(value: Decimal) -> str:
    """Preserve tiny nonzero operands: a rounded zero must not change the verdict or denominator."""
    text = money_text(value)
    return _operand(value) if text == "0.00" and value else text


def percent_text(difference: Decimal, reference: Decimal) -> str | None:
    """difference ÷ reference in percent with two decimals, signed like the difference
    (negative is cheaper than the reference). No percentage against a zero reference."""
    if not reference:
        return None
    value = (difference / reference * 100).quantize(Decimal("0.01"))
    return format(Decimal("0.00") if value == 0 else value, "f")


def comparison_scope(rows, group_id) -> str:
    """Which usage a verdict is allowed on. Sub2api sums usage per model; only a request that
    names one current standard group is eligible. The caller must also filter usage records
    by BillingTypeBalance: the group's billing type may have changed during the period. No group, all groups, a group the viewer cannot see
    ("mixed") or a subscription group, whose quota and overage cannot be told apart, must
    not be judged."""
    if group_id is None:
        return "mixed"
    row = next((row for row in rows if isinstance(row, dict) and row.get("id") == group_id), None)
    if row is None:
        return "mixed"
    kind = row.get("subscription_type")
    return kind if kind in ("standard", "subscription") else "unknown"


def basis_decimals(document) -> dict[str, Decimal | None]:
    """The saved comparison basis as Decimals. Each value must be finite and strictly positive;
    a missing or unreadable one stays missing, and a comparison needs both."""
    basis = {}
    for key in BASIS_KEYS:
        value = _decimal(document.get(key)) if isinstance(document, dict) else None
        basis[key] = value if value is not None and value > 0 else None
    return basis


def _model_row(stat, units, official, *, finite_only=False, allow_effective=True):
    def number(key):
        value = stat.get(key)
        if finite_only and isinstance(value, float) and not math.isfinite(value):
            return 0  # JSON cannot represent non-finite upstream values; admin_cost checks the original.
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    cost, actual = number("cost"), number("actual_cost")
    if finite_only and not _valid_actual(stat.get("actual_cost")):
        actual = None  # Unknown is not a free request. Keep the ordinary viewer's legacy projection above.
    multiplier = round(actual / cost, 6) if allow_effective and cost > 0 and actual is not None else None
    effective = None
    if units and multiplier is not None:
        effective = {key: None if value is None else round(value * multiplier, 6) for key, value in units.items()}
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


def model_row(stat: dict[str, Any], catalog: PriceCatalog, comparison: "PriceComparison | None" = None) -> dict[str, Any]:
    """Project one upstream ModelStat into reference vs. effective unit prices, US$ per
    million: `official` is the public catalog's price, `custom` the administrator's entered
    one when that is the reference, and `actual` is the reference scaled by the observed
    multiplier actual_cost / cost (sub2api exposes only per-model cost totals). With a
    PriceComparison the row also carries the CNY comparison of the same usage."""
    if comparison is None:
        price, source = _public_reference(stat, catalog)
    else:
        price, compared, calculation = comparison.explain_row(stat)
        source = compared["source"]
    official = units = None
    if source == "catalog":
        # The public display projection; the exact Decimal units behind it are for costing only.
        official = units = catalog.lookup(stat.get("model"))
    elif source == "custom":
        units = display_price(price)
    # A subscription quota (or a blend of quota and balance) is not a paid unit price.
    row = _model_row(stat, units, official, finite_only=comparison is not None,
                     allow_effective=comparison is None or comparison.scope == "standard")
    if source == "custom":
        row["custom"] = units
    if comparison is not None:
        row.update(price_source=source, comparison=compared, calculation=calculation)
    return row


def _public_reference(stat, catalog):
    price = catalog.lookup(stat.get("model"))
    return (price, "catalog") if price is not None else (None, None)


def _amounts(paid, usd, basis):
    """Convert each side with its own rate. Difference and percentage require both sides."""
    credits, rate = basis["credits_per_cny"], basis["cny_per_usd"]
    site = paid / credits if paid is not None and credits is not None else None
    reference = usd * rate if usd is not None and rate is not None else None
    difference = site - reference if site is not None and reference is not None else None
    return {"site_cny": comparable_amount(site) if site is not None else None,
            "reference_usd": comparable_amount(usd) if usd is not None else None,
            "reference_cny": comparable_amount(reference) if reference is not None else None,
            "difference_cny": comparable_amount(difference) if difference is not None else None,
            "percent": percent_text(difference, reference) if difference is not None else None}


class _Totals:
    """Amounts of the judged rows of one reference source, added unrounded."""

    def __init__(self):
        self.rows = 0
        self.paid = self.usd = Decimal(0)

    def add(self, paid: Decimal, usd: Decimal) -> None:
        self.rows += 1
        self.paid += paid
        self.usd += usd

    def text(self, basis: dict[str, Decimal | None]) -> dict[str, Any]:
        return {"rows": self.rows, "actual_cost": comparable_amount(self.paid), **_amounts(self.paid, self.usd, basis)}


class PriceComparison:
    """What the same usage cost on this site next to its reference price.

    A row is judged (status "ok") only when the request names one group billed by usage, every
    token category that was used has a reference unit price, the counts are whole and both
    basis values are set; a missing price is never a zero, so a row with an unpriced used
    category is excluded whole ("incomplete") rather than partly summed. The USD estimate
    is independent of billing scope, deduction and basis; each CNY amount needs its own rate. Totals add the
    judged rows' amounts — they never average row percentages — and stay apart by reference
    source, so an entered price is never summed up as the vendor's. It is an estimate from
    list prices, not what anyone paid in cash."""

    def __init__(self, catalog: PriceCatalog, model_prices, available: bool, basis, scope: str):
        self.catalog, self.custom, self.available, self.scope = catalog, CustomPrices(model_prices), bool(available), scope
        self.basis = basis_decimals(basis)
        # What the page shows as "the basis": the saved values as written, None while nothing is set.
        self.basis_document = None
        if isinstance(basis, dict) and any(value is not None for value in self.basis.values()):
            self.basis_document = {**{key: basis.get(key) for key in BASIS_KEYS}, "effective_at": basis.get("effective_at")}
        self.totals = {"catalog": _Totals(), "custom": _Totals()}
        self.excluded = self.unpriced = self.estimated = 0
        self.excluded_paid = Decimal(0)

    def reference(self, stat):
        return reference_price(stat, self.catalog, self.custom, self.available)

    def row(self, stat) -> dict[str, Any]:
        return self.explain_row(stat)[1]

    def explain_row(self, stat):
        """Account for this row once, returning its chosen price, verdict, and formula operands."""
        price, source, matched_key = _reference_match(stat, self.catalog, self.custom, self.available)
        standard, incomplete, invalid, parts = _reference_cost(stat, price)
        # Diagnostics of the reference itself, counted whatever the scope.
        if self.available and price is None:
            self.unpriced += 1
        if incomplete:
            self.estimated += 1
        missing = {}
        paid = None
        if self.scope != "standard":
            missing["site_cny"] = {"mixed": "请选择按量分组", "subscription": "订阅额度不可折算"}.get(self.scope, "分组计费方式未知")
        elif not _valid_actual(stat.get("actual_cost")):
            missing["site_cny"] = "扣费数据无效"
        else:
            paid = Decimal(str(stat["actual_cost"]))
            if self.basis["credits_per_cny"] is None:
                missing["site_cny"] = "未设额度兑换率"

        if invalid:
            missing["reference_cny"] = "Token 用量不全或无效"
        elif price is None:
            missing["reference_cny"] = "未收录参考价" if self.available else "参考价暂不可用"
        elif incomplete:
            missing["reference_cny"] = "缺少已用 Token 类别的单价"
            standard = None  # never show a partial sum as a complete estimate
        elif self.basis["cny_per_usd"] is None:
            missing["reference_cny"] = "未设美元汇率"

        # Only matched rows enter source-specific totals; conversion rates affect display, not inclusion.
        if paid is not None and standard is not None:
            self.totals[source].add(paid, standard)
            status = "no_basis" if missing else "ok"
        else:
            self.excluded += 1
            # A missing reference need not hide a known deduction. A missing deduction
            # anywhere in this bucket, however, makes its subtotal unknowable.
            if self.excluded_paid is not None:
                self.excluded_paid = self.excluded_paid + paid if paid is not None else None
            if self.scope != "standard":
                status = "scope"
            elif paid is None or invalid:
                status = "invalid"
            elif incomplete:
                status = "incomplete"
            else:
                status = "unpriced" if self.available else "unavailable"
        result = {"source": source, "status": status, **_amounts(paid, standard, self.basis)}
        if missing:
            result["missing"] = missing
        standard_cost = stat.get("cost")
        calculation = {"paid": _operand(paid),
                       "standard_cost": _operand(Decimal(str(standard_cost))) if _valid_actual(standard_cost) else None,
                       "reference_model": matched_key, "parts": parts}
        if standard is not None and all(self.basis[k] is not None for k in BASIS_KEYS):
            calculation["break_even_credits"] = _operand(standard * self.basis['cny_per_usd'] * self.basis['credits_per_cny'])
        return price, result, calculation

    def summary(self) -> dict[str, Any]:
        """Call after the last row: the judged rows' amounts by source, and how many rows
        were left out of them."""
        credits, cny = (self.basis[k] for k in BASIS_KEYS)
        rate = {}
        if credits is not None and cny is not None:
            # Each validated rate can have 18 significant digits; don't round their product.
            with localcontext() as ctx:
                ctx.prec = max(ctx.prec, len(credits.as_tuple().digits) + len(cny.as_tuple().digits))
                rate["break_even_credits_per_usd"] = _operand(credits * cny)
        excluded = {}
        if self.excluded and self.excluded_paid is not None:
            excluded['excluded_usage'] = {
                'actual_cost': comparable_amount(self.excluded_paid),
                'site_cny': comparable_amount(self.excluded_paid / credits) if credits else None,
            }
        return {"basis": self.basis_document, **rate, **excluded,
                "reference_at": self.catalog.reference_at if self.available else None,
                **({"reference_stale": True} if self.available and self.catalog.stale else {}),
                **({"reference_bundled": True} if self.available and self.catalog.bundled else {}),
                "official": self.totals["catalog"].text(self.basis) if self.totals["catalog"].rows else None,
                "custom": self.totals["custom"].text(self.basis) if self.totals["custom"].rows else None,
                "excluded": self.excluded, "scope": self.scope}


def _finite_json(value):
    if isinstance(value, dict):
        return {key: _finite_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite_json(item) for item in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def admin_models(stats, catalog, available, comparison: PriceComparison):
    """Price the full upstream result for an administrator's view of the price page. The
    comparison summary is attached by the caller after the last row."""
    models = [model_row(stat, catalog, comparison) for stat in stats]
    judged = comparison.totals["catalog"].paid + comparison.totals["custom"].paid
    # net was the retired "profit after budgeted fixed costs". It stays null for an older page
    # and is never computed: nothing here is cash, and no cost item enters a formula.
    return models, {"rows": len(models), "unpriced": comparison.unpriced if available else None,
                    "estimated": comparison.estimated, "actual_cost": money_text(judged), "net": None,
                    "coverage": "ok" if available else "unavailable"}


def console_analytics(payload, available, comparison: PriceComparison):
    """The console's 模型维度价格统计: upstream fields kept as they are (cost and
    account_cost stay secondary troubleshooting fields and enter no formula), each row with
    the same comparison the price page computes, and one summary over all of them."""
    rows = []
    for stat in payload["models"]:
        if not isinstance(stat, dict):
            continue
        _, compared, calculation = comparison.explain_row(stat)
        row = {**stat, "price_source": compared["source"], "comparison": compared, "calculation": calculation}
        if not _valid_actual(stat.get("actual_cost")):
            row.update(actual_cost=None, invalid=True)  # unknown is not shown as a zero deduction
        rows.append(row)
    return _finite_json({**payload, "models": rows, "comparison": comparison.summary(),
                         "pricing": {"coverage": "ok" if available else "unavailable",
                                     "unpriced": comparison.unpriced, "estimated": comparison.estimated}})

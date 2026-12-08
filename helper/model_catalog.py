"""Which model ids each group's clients can use, for the display-only 可用模型 page.

The source of truth is the gateway's own GET /v1/models, read with an ordinary key that
belongs to the administrator for that group. That listing already reflects account mappings,
the group's model allowlist and platform defaults, so it is what a client of the group sees.
Nothing here enables or reads upstream's 可用渠道 feature, touches channel or pricing
settings, or sends an inference request. Model facts and reference prices come from the
public price catalog (helper.pricing_catalog.py); where it carries no price for a listed
model, the administrator's entered reference price is shown instead and labelled as entered
(price_source "custom"). Never this site's own rates or computed site prices.

catalog_entry and effort_options give a gallery configuration the thinking levels it may choose
for one model of one chosen key: the gateway's own statement, else the public catalog's entry for
exactly that name.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import time
from typing import Any

from .pricing_catalog import display_price, official_price
from .upstream import REASONING_EFFORT_ORDER, UpstreamError

TTL_SECONDS = 300  # a listing that was read successfully is reused for this long
KEYS_TTL_SECONDS = 60  # the administrator's usable keys are re-read this often
FAILURE_TTL_SECONDS = 60  # a refused or failed listing is not retried at once
REQUEST_TIMEOUT = 8.0  # one slow group must not hold the whole page
CONCURRENCY = 4
MAX_GROUPS = 500

MODALITIES = ("text", "image", "audio", "video")
_INPUT_FLAGS = (("image", "supports_vision"), ("audio", "supports_audio_input"), ("video", "supports_video_input"))
_EFFORT_FLAGS = {"none": "supports_none_reasoning_effort", "minimal": "supports_minimal_reasoning_effort",
                 "low": "supports_low_reasoning_effort", "xhigh": "supports_xhigh_reasoning_effort",
                 "max": "supports_max_reasoning_effort"}
_NO_KEY = "该分组没有可用的管理员模型 Key：请在 sub2api 为管理员创建并启用一个属于该分组的普通 API Key"
# Shown to administrators only. Upstream error bodies are never echoed.
REFUSALS = {
    401: "该分组的管理员模型 Key 已失效或被停用",
    403: "网关拒绝读取模型清单：订阅分组需管理员持有有效订阅，标准分组需管理员余额充足",
    429: "该分组请求过于频繁，请稍后重试",
}


def reasoning_levels(entry: dict[str, Any]) -> list[str] | None:
    """Reasoning effort levels the public catalog advertises for a model, derived the way
    LiteLLM derives them for a non-Azure deployment (litellm_core_utils/
    reasoning_effort_capability.py): an explicit reasoning_effort_levels list wins; otherwise
    medium and high always belong to a reasoning model, minimal, low and none unless opted out,
    xhigh and max only when opted in. A model that only says supports_reasoning states no
    levels (None). A model without reasoning accepts none ([]).

    `none` itself is never published here: a level the page offers must be a thinking level
    the visitor can copy. When it was the only one, no other level is invented — the model
    still says it reasons (None)."""
    supports = entry.get("supports_reasoning")
    if supports is False:
        return []
    flags = [entry.get(flag) for flag in _EFFORT_FLAGS.values()]
    if supports is not True and all(flag is None for flag in flags):
        return []
    declared = entry.get("reasoning_effort_levels")
    if isinstance(declared, list):
        levels = [level for level in REASONING_EFFORT_ORDER if level in {item for item in declared if isinstance(item, str)}]
    elif all(flag is None for flag in flags):
        return None
    else:
        allowed = {"medium", "high"}
        for level in ("minimal", "low", "none"):
            if entry.get(_EFFORT_FLAGS[level]) is not False:
                allowed.add(level)
        for level in ("xhigh", "max"):
            if entry.get(_EFFORT_FLAGS[level]) is True:
                allowed.add(level)
        levels = [level for level in REASONING_EFFORT_ORDER if level in allowed]
    # A list that stated only `none` still says the model reasons: no other level is invented for it.
    return [level for level in levels if level != "none"] or (None if levels else [])


def _modalities(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    found = [kind for kind in MODALITIES if kind in value]
    return found or None


def _count(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def model_profile(entry: Any, listed: dict[str, Any] | None = None, include_price: bool = True,
                  custom: Any = None, *, lookup_price=None) -> dict[str, Any]:
    """What the public catalog states about one gateway-listed model. A fact the catalog does
    not carry stays None or empty; nothing is inferred from the model name. `listed` is the
    gateway's own entry: where it states reasoning efforts, they win over the catalog.

    `price` is the four reference unit prices (US$ per million) and `price_source` says whose
    they are: "catalog" for the verified public price, which wins whole even when it lacks a
    category, otherwise "custom" for the administrator's entered price (also while the public
    catalog cannot be read — that never claims the public list lacks the model). `custom` is a
    CustomPrices of the saved model prices; an entered price states no other fact, so the
    capability columns stay unknown."""
    entry = entry if isinstance(entry, dict) else None
    inputs = _modalities(entry.get("supported_modalities")) if entry else None
    if entry and inputs is None and any(key in entry for _, key in _INPUT_FLAGS):
        # Entries without a modality list still say whether they read images, audio or video.
        inputs = ["text", *[kind for kind, key in _INPUT_FLAGS if entry.get(key) is True]]
    levels = reasoning_levels(entry) if entry else None
    default = entry.get("default_reasoning_effort") if entry else None
    if listed and listed.get("efforts"):
        # The gateway's own levels, minus none like the catalog's; a default of none is no default here.
        levels = [level for level in listed["efforts"] if level != "none"] or None
        default = listed.get("default")
    if levels is None and not entry:
        reasoning = None  # unknown model: the catalog says nothing
    else:
        reasoning = {"supported": levels is None or bool(levels), "efforts": levels,
                     "default": default if default in (levels or []) else None}
    profile: dict[str, Any] = {
        "name": listed["name"],
        "known": entry is not None,
        "mode": entry.get("mode") if entry and isinstance(entry.get("mode"), str) else None,
        "input_modalities": inputs or [],
        "output_modalities": (_modalities(entry.get("supported_output_modalities")) if entry else None) or [],
        "reasoning": reasoning,
        "context_tokens": _count(entry.get("max_input_tokens")) if entry else None,
        "max_output_tokens": _count(entry.get("max_output_tokens")) if entry else None,
    }
    if include_price:
        # Facts use the closest name match, but the first priced public match may be its base model.
        price, source = (lookup_price(listed["name"]) if lookup_price is not None else official_price(entry)), "catalog"
        if price is None and custom is not None:
            price, source = display_price(custom.lookup(listed["name"])), "custom"
        profile.update(price=price, price_source=source if price is not None else None)
    return profile


def catalog_entry(catalog: Any, model: str) -> Any:
    """The public catalog's entry for exactly this gateway model name, or None. The name is
    lower-cased the way the verified catalog stores its keys, and an ``alias_of`` is followed
    because the catalog itself states that the name is that model. Nothing else is tried: no
    provider prefix or date suffix is removed, so a model never borrows another one's facts."""
    entry = catalog.models.get(model.lower())
    if isinstance(entry, dict):
        alias = entry.get("alias_of")
        if isinstance(alias, str) and alias.lower() in catalog.models:
            entry = catalog.models[alias.lower()]
    return entry if isinstance(entry, dict) else None


def effort_options(entry: Any, listed: dict[str, Any] | None) -> dict[str, Any]:
    """The thinking levels a gallery configuration may choose for one gateway-listed model:
    ``efforts`` (a list, or None where no level is stated), ``default`` (only when it is one of
    them) and ``source``, the one that stated them ("gateway" or "catalog"; None without a list).

    The gateway's own statement wins whole: where it lists levels they are the answer and the
    catalog is not consulted. ``none`` is never offered, so a statement of only ``none`` is an
    empty list, the gateway's definite answer that there is no thinking level to choose.
    Otherwise the levels come from `entry`, the caller's exact catalog entry (see catalog_entry),
    derived by reasoning_levels: [] for a model the catalog states does not reason, None when it
    says the model reasons without naming levels. A fact neither carries stays None: nothing is
    inferred from the model name."""
    if listed and listed.get("efforts"):
        efforts, default, source = [level for level in listed["efforts"] if level != "none"], listed.get("default"), "gateway"
    else:
        efforts = reasoning_levels(entry) if entry else None
        default, source = entry.get("default_reasoning_effort") if entry else None, "catalog"
    if efforts is None:
        return {"efforts": None, "default": None, "source": None}
    return {"efforts": efforts, "default": default if default in efforts else None, "source": source}


class ModelCatalog:
    """Per-group gateway listings, cached in memory and refreshed lazily.

    Authorization is never cached: the caller passes exactly the groups the current visitor
    may see, and only those are read or refreshed. Entries are bound to the administrator key
    that produced them, so a replaced or revoked key, a re-bound upstream (clear()) or a
    gateway refusal discards them.
    """

    def __init__(self, upstream: Any, *, ttl: float = TTL_SECONDS, keys_ttl: float = KEYS_TTL_SECONDS,
                 failure_ttl: float = FAILURE_TTL_SECONDS, timeout: float = REQUEST_TIMEOUT,
                 concurrency: int = CONCURRENCY, clock=time.monotonic):
        self.upstream = upstream
        self.ttl, self.keys_ttl, self.failure_ttl, self.timeout = ttl, keys_ttl, failure_ttl, timeout
        self.clock = clock
        self._keys: list[dict[str, Any]] = []
        self._keys_at: float | None = None
        self._keys_error: str | None = None
        self._entries: dict[int, dict[str, Any]] = {}  # group id -> {key_id, models, fetched_at, updated_at}
        self._failures: dict[int, dict[str, Any]] = {}  # group id -> {at, result}
        self._locks: dict[int, asyncio.Lock] = {}
        self._generation = 0  # bumped by clear(); an answer read under an older one is dropped
        self._keys_lock = asyncio.Lock()
        self._gate = asyncio.Semaphore(concurrency)

    def clear(self) -> None:
        """Forget everything; call when the bound upstream or its credential changes. Answers
        still in flight belong to the previous binding and are dropped when they arrive."""
        self._generation += 1
        self._keys, self._keys_at, self._keys_error = [], None, None
        self._entries.clear()
        self._failures.clear()

    async def listings(self, groups: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        """Listings for the given (already authorised) groups: group id -> status, models, stale, note."""
        if len(groups) > MAX_GROUPS:
            raise UpstreamError("分组数量超出助手处理上限")
        for _ in range(2):  # a re-bind during a read costs one more round
            await self._load_keys()
            self._forget_moved_keys()
            results, pending = self._partition(groups)
            if not pending:
                return results
            await asyncio.gather(*(self._refresh(group_id, candidates) for group_id, candidates in pending))
        results, pending = self._partition(groups)
        for group_id, _ in pending:  # re-bound twice in a row: say so instead of raising
            results[group_id] = {"status": "unavailable", "models": [], "stale": False, "updated_at": None,
                                 "note": "上游连接已变更，正在重新读取，请稍后重试"}
        return results

    def _partition(self, groups: list[dict[str, Any]]) -> tuple[dict[int, dict[str, Any]], list[tuple[int, list[dict[str, Any]]]]]:
        results: dict[int, dict[str, Any]] = {}
        pending: list[tuple[int, list[dict[str, Any]]]] = []
        for group in groups:
            candidates = [key for key in self._keys if key["group_id"] == group["id"]]
            current = self._current(group["id"]) if candidates else None
            if not candidates:
                results[group["id"]] = {"status": "unavailable", "models": [], "stale": False,
                                        "note": self._keys_error or _NO_KEY, "updated_at": None}
            elif current is not None:
                results[group["id"]] = current
            else:
                pending.append((group["id"], candidates))
        return results, pending

    def _current(self, group_id: int) -> dict[str, Any] | None:
        """A fresh listing, else the remembered outcome of a recent failure, else None."""
        entry = self._entries.get(group_id)
        if entry and self.clock() - entry["fetched_at"] < self.ttl:
            return {"status": "ok" if entry["models"] else "empty", "models": entry["models"],
                    "stale": False, "note": None, "updated_at": entry["updated_at"]}
        failure = self._failures.get(group_id)
        if failure and self.clock() - failure["at"] < self.failure_ttl:
            return failure["result"]
        return None

    def _forget_moved_keys(self) -> None:
        """A listing belongs to the group its key was serving when it was read. A key that was
        replaced, revoked or moved to another group takes the listing with it, together with
        any remembered stale copy of it."""
        owners = {key["id"]: key["group_id"] for key in self._keys}
        for group_id, entry in list(self._entries.items()):
            if owners.get(entry["key_id"]) != group_id:
                self._entries.pop(group_id, None)
                self._failures.pop(group_id, None)

    async def _load_keys(self) -> None:
        if self._keys_at is not None and self.clock() - self._keys_at < self.keys_ttl:
            return
        async with self._keys_lock:
            while self._keys_at is None or self.clock() - self._keys_at >= self.keys_ttl:
                generation, self._keys_at = self._generation, self.clock()
                try:
                    keys, error = await self.upstream.admin_model_keys(), None
                except UpstreamError as exc:
                    keys, error = [], exc.detail
                if generation == self._generation:
                    self._keys, self._keys_error = keys, error
                # Otherwise the upstream was re-bound while reading: read again for the new one.

    async def _refresh(self, group_id: int, candidates: list[dict[str, Any]]) -> None:
        lock = self._locks.setdefault(group_id, asyncio.Lock())
        async with lock:  # one refresh per group; later callers reuse its result
            if self._current(group_id) is not None:
                return
            generation = self._generation
            refused, error, timed_out, answer = False, None, False, None
            for key in candidates:
                try:
                    async with self._gate:
                        answer = await asyncio.wait_for(self.upstream.list_models(key["key"]), self.timeout)
                except UpstreamError as exc:
                    # 401/403 are the gateway's current answer about this administrator, not a hiccup.
                    refused, error = refused or exc.status in (401, 403), error or exc
                    continue
                except asyncio.TimeoutError:
                    timed_out = True
                    continue
                break
            if generation != self._generation:
                # Re-bound while reading: this answer belongs to the previous upstream.
                self._entries.pop(group_id, None)
                self._failures.pop(group_id, None)
                return
            if answer is not None:
                self._entries[group_id] = {"key_id": key["id"], "models": answer, "fetched_at": self.clock(),
                                           "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                self._failures.pop(group_id, None)
                return
            if refused:
                # Never answer a refusal with an older listing.
                self._entries.pop(group_id, None)
            entry = self._entries.get(group_id)
            # A transient failure may keep serving the last listing of one of these same keys.
            stale = entry is not None and any(key["id"] == entry["key_id"] for key in candidates)
            result: dict[str, Any] = {"status": "unavailable", "models": [], "stale": False, "updated_at": None,
                                      "note": (REFUSALS.get(error.status, error.detail) if isinstance(error, UpstreamError)
                                               else "读取模型清单超时，请稍后重试")}
            if stale:
                result.update(status="ok" if entry["models"] else "empty", models=entry["models"],
                              stale=True, updated_at=entry["updated_at"])
            self._failures[group_id] = {"at": self.clock(), "result": result}

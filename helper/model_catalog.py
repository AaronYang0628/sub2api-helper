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

from .pricing_catalog import PRICE_KEYS, display_price, official_price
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
    declared = entry.get("reasoning_effort_levels")
    if not isinstance(declared, list) and supports is not True and all(flag is None for flag in flags):
        return []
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


def _catalog_has_reasoning(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if isinstance(entry.get("supports_reasoning"), bool):
        return True
    if isinstance(entry.get("reasoning_effort_levels"), list):
        return True
    return any(entry.get(flag) is not None for flag in _EFFORT_FLAGS.values())


def _custom_efforts(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    found = [level for level in REASONING_EFFORT_ORDER if level != "none" and level in value]
    return found or None


def model_profile(entry: Any, listed: dict[str, Any] | None = None, include_price: bool = True,
                  custom: Any = None, *, lookup_price=None) -> dict[str, Any]:
    """What the public catalog states about one gateway-listed model, filled per missing field
    with administrator-entered model metadata when present. Official catalog and gateway facts
    always win per field; nothing is inferred from the model name.

    `price` is the four reference unit prices (US$ per million) and `price_source` says whose
    they are: "catalog" for the verified public price, which wins whole even when it lacks a
    category, otherwise "custom" for the administrator's entered price (also while the public
    catalog cannot be read — that never claims the public list lacks the model). Capability-only
    custom entries never produce a custom price."""
    entry = entry if isinstance(entry, dict) else None
    name = listed["name"] if isinstance(listed, dict) and listed.get("name") else None
    custom_entry = custom.entry_for(name) if (custom is not None and name) else None
    custom_entry = custom_entry if isinstance(custom_entry, dict) else None

    # `provenance` marks the facts an administrator supplemented — shown so a copied
    # value is never mistaken for the verified public catalog's word.
    provenance: dict[str, bool] = {}

    inputs = _modalities(entry.get("supported_modalities")) if entry else None
    if entry and inputs is None and any(key in entry for _, key in _INPUT_FLAGS):
        # Entries without a modality list still say whether they read images, audio or video.
        inputs = ["text", *[kind for kind, key in _INPUT_FLAGS if entry.get(key) is True]]
    if not inputs and custom_entry:
        inputs = _modalities(custom_entry.get("input_modalities"))
        if inputs:
            provenance["input_modalities"] = True

    outputs = _modalities(entry.get("supported_output_modalities")) if entry else None
    if not outputs and custom_entry:
        outputs = _modalities(custom_entry.get("output_modalities"))
        if outputs:
            provenance["output_modalities"] = True

    context_tokens = _count(entry.get("max_input_tokens")) if entry else None
    if context_tokens is None and custom_entry:
        context_tokens = _count(custom_entry.get("context_tokens"))
        if context_tokens is not None:
            provenance["context_tokens"] = True

    max_output_tokens = _count(entry.get("max_output_tokens")) if entry else None
    if max_output_tokens is None and custom_entry:
        max_output_tokens = _count(custom_entry.get("max_output_tokens"))
        if max_output_tokens is not None:
            provenance["max_output_tokens"] = True

    custom_efforts = _custom_efforts(custom_entry.get("reasoning_efforts")) if custom_entry else None
    custom_supports = (custom_entry.get("supports_reasoning")
                       if custom_entry and type(custom_entry.get("supports_reasoning")) is bool else None)
    if listed and listed.get("efforts"):
        # The gateway's own levels, minus none like the catalog's; a default of none is no default here.
        levels = [level for level in listed["efforts"] if level != "none"] or None
        default = listed.get("default")
        reasoning = {"supported": levels is None or bool(levels), "efforts": levels,
                     "default": default if default in (levels or []) else None}
    elif _catalog_has_reasoning(entry):
        levels = reasoning_levels(entry)
        default = entry.get("default_reasoning_effort")
        # Custom efforts fill the gap only when the official entry is silent about levels.
        # An explicit list — even one holding only `none` — is the catalog's decisive answer.
        official_silent = levels is None and not isinstance(entry.get("reasoning_effort_levels"), list)
        if official_silent and custom_efforts:
            reasoning = {"supported": True, "efforts": custom_efforts, "default": None}
            provenance["efforts"] = True
        else:
            reasoning = {"supported": levels is None or bool(levels), "efforts": levels,
                         "default": default if default in (levels or []) else None}
    elif custom_efforts is not None:
        reasoning = {"supported": True, "efforts": custom_efforts, "default": None}
        provenance["efforts"] = True
    elif custom_supports is True:
        reasoning = {"supported": True, "efforts": None, "default": None}
        provenance["efforts"] = True
    elif custom_supports is False:
        reasoning = {"supported": False, "efforts": [], "default": None}
        provenance["efforts"] = True
    elif entry is not None:
        reasoning = {"supported": False, "efforts": [], "default": None}
    else:
        reasoning = None  # unknown model: neither catalog nor custom says anything

    profile: dict[str, Any] = {
        "name": name,
        "known": entry is not None,
        "mode": entry.get("mode") if entry and isinstance(entry.get("mode"), str) else None,
        "input_modalities": inputs or [],
        "output_modalities": outputs or [],
        "reasoning": reasoning,
        "context_tokens": context_tokens,
        "max_output_tokens": max_output_tokens,
    }
    if provenance:
        profile["provenance"] = provenance
    if include_price:
        # Facts use the closest name match, but the first priced public match may be its base model.
        price, source = (lookup_price(name) if (lookup_price is not None and name) else official_price(entry)), "catalog"
        if price is None and custom is not None and name:
            price, source = display_price(custom.lookup(name)), "custom"
        profile.update(price=price, price_source=source if price is not None else None)
    return profile


def official_missing_fields(price_catalog: Any, model_name: str) -> list[str]:
    """Which public metadata buckets are missing for `model_name` in the official catalog."""
    missing: list[str] = []
    if price_catalog.lookup(model_name) is None:
        missing.append("price")
    entry = price_catalog.entry_for(model_name)
    profile = model_profile(entry, {"name": model_name}, include_price=False, custom=None)
    if profile["context_tokens"] is None:
        missing.append("context_tokens")
    if profile["max_output_tokens"] is None:
        missing.append("max_output_tokens")
    if not profile["input_modalities"]:
        missing.append("input_modalities")
    if not profile["output_modalities"]:
        missing.append("output_modalities")
    if not _catalog_has_reasoning(entry):
        missing.append("reasoning")
    elif entry.get("supports_reasoning") is True and reasoning_levels(entry) is None \
            and not isinstance(entry.get("reasoning_effort_levels"), list):
        # The entry asserts reasoning without naming any level: the one gap an
        # administrator can fill with concrete reasoning_efforts. An explicit list
        # (even one holding only `none`) is decisive and needs nothing.
        missing.append("reasoning")
    return missing


def prune_custom_with_official(custom_entry: dict[str, Any], price_catalog: Any, model_name: str):
    """Drop supplemented fields now covered by the verified official catalog.

    Returns ``(remaining_entry_or_None, synced_fields, remaining_fields)``.
    When official only states ``supports_reasoning: true`` without concrete effort levels,
    ``supports_reasoning`` is pruned while admin-entered ``reasoning_efforts`` are kept.
    """
    pruned = dict(custom_entry)
    synced_fields: list[str] = []
    entry = price_catalog.entry_for(model_name)
    profile = model_profile(entry, {"name": model_name}, include_price=False, custom=None)

    if any(pruned.get(key) is not None for key in PRICE_KEYS) and price_catalog.lookup(model_name) is not None:
        for key in PRICE_KEYS:
            pruned[key] = None
        synced_fields.append("price")

    if pruned.get("context_tokens") is not None and profile["context_tokens"] is not None:
        pruned.pop("context_tokens", None)
        synced_fields.append("context_tokens")

    if pruned.get("max_output_tokens") is not None and profile["max_output_tokens"] is not None:
        pruned.pop("max_output_tokens", None)
        synced_fields.append("max_output_tokens")

    if pruned.get("input_modalities") and profile["input_modalities"]:
        pruned.pop("input_modalities", None)
        synced_fields.append("input_modalities")

    if pruned.get("output_modalities") and profile["output_modalities"]:
        pruned.pop("output_modalities", None)
        synced_fields.append("output_modalities")

    has_custom_efforts = bool(pruned.get("reasoning_efforts"))
    has_custom_supports = pruned.get("supports_reasoning") is not None
    if (has_custom_efforts or has_custom_supports) and _catalog_has_reasoning(entry):
        levels = reasoning_levels(entry)
        official_decisive = (levels is not None
                             or isinstance(entry.get("reasoning_effort_levels"), list)
                             or entry.get("supports_reasoning") is False)
        cleared_reasoning = False
        if official_decisive:
            if has_custom_efforts:
                pruned.pop("reasoning_efforts", None)
                cleared_reasoning = True
            if has_custom_supports:
                pruned.pop("supports_reasoning", None)
                cleared_reasoning = True
        elif has_custom_supports:
            pruned.pop("supports_reasoning", None)
            cleared_reasoning = True
        if cleared_reasoning:
            synced_fields.append("reasoning")

    for list_key in ("input_modalities", "output_modalities", "reasoning_efforts"):
        if list_key in pruned and not pruned[list_key]:
            pruned.pop(list_key, None)

    remaining_fields: list[str] = []
    if any(pruned.get(key) is not None for key in PRICE_KEYS):
        remaining_fields.append("price")
    for key in ("context_tokens", "max_output_tokens"):
        if pruned.get(key) is not None:
            remaining_fields.append(key)
    for key in ("input_modalities", "output_modalities"):
        if pruned.get(key):
            remaining_fields.append(key)
    if pruned.get("reasoning_efforts") or pruned.get("supports_reasoning") is not None:
        remaining_fields.append("reasoning")

    if not remaining_fields:
        return None, synced_fields, []
    return pruned, synced_fields, remaining_fields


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


# Immutable per-group directory snapshots; a refresh may only use and publish against
# the exact snapshot it started with (including when a key moves away and back).
GroupKeys = tuple[tuple[int, str], ...]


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
        self._keys: dict[int, GroupKeys] = {}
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
        self._keys, self._keys_at, self._keys_error = {}, None, None
        self._entries.clear()
        self._failures.clear()

    async def listings(self, groups: list[dict[str, Any]], *, quick=False, check_binding=None) -> dict[int, dict[str, Any]]:
        """Only a mixed quick read defers its cold groups; it starts no background work."""
        if not groups:
            return {}
        if len(groups) > MAX_GROUPS:
            raise UpstreamError("分组数量超出助手处理上限")
        for attempt in range(3):  # reconcile again after refresh, with at most one retry for directory changes
            if check_binding:
                check_binding()  # portal group authorisation belongs to the original binding
            generation = self._generation
            await self._load_keys(generation)
            if generation != self._generation:
                continue
            results, pending = self._partition(groups)
            if not pending:
                return results
            if quick and attempt == 0 and any(row["status"] in ("ok", "empty") and not row["stale"] for row in results.values()):
                for gid, _ in pending:
                    results[gid] = {"status": "pending", "models": [], "stale": False, "updated_at": None, "note": None}
                return results
            if attempt == 2:
                break
            await asyncio.gather(*(self._refresh(gid, candidates, generation) for gid, candidates in pending))
        if check_binding:
            check_binding()
        # Repeated churn: keep only results verified against the current directory.
        results, pending = self._partition(groups)
        for gid, _ in pending:
            results[gid] = {"status": "unavailable", "models": [], "stale": False, "updated_at": None,
                            "note": "上游连接已变更，正在重新读取，请稍后重试"}
        return results

    def _partition(self, groups: list[dict[str, Any]]) -> tuple[dict[int, dict[str, Any]], list[tuple[int, GroupKeys]]]:
        results: dict[int, dict[str, Any]] = {}
        pending: list[tuple[int, GroupKeys]] = []
        for group in groups:
            candidates = self._keys.get(group["id"], ())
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

    def _set_keys(self, rows: list[dict[str, Any]]) -> None:
        grouped: dict[int, list[tuple[int, str]]] = {}
        for key in rows:
            grouped.setdefault(key["group_id"], []).append((key["id"], key["key"]))
        current = {gid: tuple(keys) for gid, keys in grouped.items()}
        for gid, previous in self._keys.items():
            members = set(current.get(gid, ()))
            if members == set(previous):
                current[gid] = previous  # directory order alone cannot invalidate an in-flight read
            else:
                self._failures.pop(gid, None)
                entry = self._entries.get(gid)
                # A fresh success survives an unrelated key change. An expired listing may
                # already have a refusal in flight against the superseded snapshot.
                if entry and (self.clock() - entry["fetched_at"] >= self.ttl or
                              not any(kid == entry["key_id"] and (kid, key) in members for kid, key in previous)):
                    self._entries.pop(gid)
        self._keys = current

    async def _load_keys(self, generation: int) -> None:
        async with self._keys_lock:
            if generation != self._generation or (self._keys_at is not None and self.clock() - self._keys_at < self.keys_ttl):
                return
            try:
                keys, error = await self.upstream.admin_model_keys(), None
            except UpstreamError as exc:
                keys, error = [], exc.detail
            if generation == self._generation:
                self._set_keys(keys)
                self._keys_error, self._keys_at = error, self.clock()

    async def _refresh(self, group_id: int, candidates: GroupKeys, generation: int) -> None:
        lock = self._locks.setdefault(group_id, asyncio.Lock())
        async with lock:  # one refresh per group; later callers reuse its result
            if self._current(group_id) is not None:
                return
            error, answer = None, None
            for key in candidates:
                try:
                    async with self._gate:
                        await self._load_keys(generation)  # the directory can expire while queued
                        if generation != self._generation or self._keys.get(group_id) is not candidates:
                            return  # directory changed while queued on either lock
                        async with asyncio.timeout(self.timeout):
                            answer = await self.upstream.list_models(key[1])
                except UpstreamError as exc:
                    # 401/403 are the gateway's current answer about this administrator, not a hiccup.
                    if exc.status in (401, 403):
                        if self._keys.get(group_id) is not candidates:
                            return
                        # Immediate eviction: cancellation during the next candidate's read
                        # must not leave this listing available as a future stale fallback.
                        self._entries.pop(group_id, None)
                        self._failures.pop(group_id, None)
                        error = exc
                    elif error is None:
                        error = exc
                    continue
                except asyncio.TimeoutError:
                    continue
                break
            if generation != self._generation or self._keys.get(group_id) is not candidates:
                return  # don't write even a failure against a different directory
            if answer is not None:
                self._entries[group_id] = {"key_id": key[0], "models": answer, "fetched_at": self.clock(),
                                           "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                self._failures.pop(group_id, None)
                return
            entry = self._entries.get(group_id)
            # A transient failure may keep serving the last listing of one of these same keys.
            stale = entry is not None  # _set_keys retained it only if the producing key still belongs here
            result: dict[str, Any] = {"status": "unavailable", "models": [], "stale": False, "updated_at": None,
                                      "note": (REFUSALS.get(error.status, error.detail) if isinstance(error, UpstreamError)
                                               else "读取模型清单超时，请稍后重试")}
            if stale:
                result.update(status="ok" if entry["models"] else "empty", models=entry["models"],
                              stale=True, updated_at=entry["updated_at"])
            self._failures[group_id] = {"at": self.clock(), "result": result}

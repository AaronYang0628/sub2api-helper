"""Administrator configuration and access to generated works in a user's groups."""

import asyncio
import hashlib
import json
from typing import Annotated, Literal

from fastapi import Depends, Header, HTTPException, Path, Query, Request, Response
from pydantic import Field, field_validator

from .gallery import GalleryError
from .gallery_generation import MAX_OUTPUT_TOKENS
from .schemas import Input
from .upstream import UpstreamError, safe_locale


class GalleryJob(Input):
    name: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=150)
    key_id: int = Field(gt=0)
    prompt: str | None = Field(default=None, min_length=1, max_length=8000)
    api_format: Literal["chat", "responses"] = "chat"
    # ``none`` is retired: requests carrying it are rejected here. A stored legacy ``none``
    # is used and reported as ``default`` by helper.gallery.
    reasoning_effort: Literal["default", "minimal", "low", "medium", "high", "xhigh", "max"] = "default"
    interval_minutes: int = Field(default=30, ge=5, le=1440)
    timeout_seconds: int | None = Field(default=None, strict=True, ge=30, le=900)
    max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=MAX_OUTPUT_TOKENS)
    enabled: bool = False


class GalleryJobCreate(GalleryJob):
    group_id: int = Field(gt=0, lt=2**63)


class GalleryTest(Input):
    group_id: int = Field(gt=0, lt=2**63, strict=True)
    key_id: int = Field(gt=0, lt=2**63, strict=True)
    model: str = Field(min_length=1, max_length=150)
    api_format: Literal["chat", "responses"] = "chat"
    reasoning_effort: Literal["default", "minimal", "low", "medium", "high", "xhigh", "max"] = "default"
    timeout_seconds: int | None = Field(default=None, strict=True, ge=30, le=900)
    max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=MAX_OUTPUT_TOKENS)
    prompt: str | None = Field(default=None, min_length=1, max_length=8000)


class GalleryComparison(Input):
    config_ids: list[int] = Field(min_length=2, max_length=32)
    prompt: str = Field(min_length=1, max_length=8000)
    interval_minutes: int = Field(default=30, ge=5, le=1440)
    enabled: bool = False

    @field_validator("config_ids")
    @classmethod
    def valid_configs(cls, values):
        if any(not 0 < value < 2**63 for value in values) or len(set(values)) != len(values):
            raise ValueError("请选择不同的有效配置")
        return values


class PreviewPair(Input):
    config_id: int = Field(strict=True, gt=0, lt=2**63)
    work_id: int = Field(strict=True, gt=0, lt=2**63)


class PreviewBatch(Input):
    works: list[PreviewPair] = Field(min_length=1, max_length=16)

    def pairs(self):
        return [(work.config_id, work.work_id) for work in self.works]


Revision = Annotated[str | None, Query(min_length=64, max_length=64, pattern=r"^[a-fA-F0-9]{64}$")]
MAX_PREVIEW_RESPONSE_BYTES = 256 * 1024


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def preview_response(works):
    # Measure the exact response we send, including UTF-8, JSON escapes, the
    # envelope and all deferred references. Never split markup or send a client
    # back for an item that cannot fit even in an otherwise empty response.
    prefix, middle, suffix = b'{"items":[', b'],"deferred":[', b']}'
    envelope = len(prefix) + len(middle) + len(suffix)
    candidates = []
    for work in works:
        item = _json(work)
        if envelope + len(item) <= MAX_PREVIEW_RESPONSE_BYTES:
            ref = _json({"config_id": work["config_id"], "work_id": work["id"]})
            candidates.append((ref, item))

    # Reserve all references first, then replace each with its body if it fits.
    # In the edge case where each body fits only alone, return all their refs:
    # the caller can split the batch or fall back to the existing detail route.
    count = len(candidates)
    size = envelope + sum(len(ref) for ref, _ in candidates) + max(0, count - 1)
    items, deferred = [], []
    for ref, item in candidates:
        promoted = size - len(ref) - int(count > 1) + len(item) + int(bool(items))
        if promoted <= MAX_PREVIEW_RESPONSE_BYTES:
            items.append(item)
            size, count = promoted, count - 1
        else:
            deferred.append(ref)
    body = prefix + b','.join(items) + middle + b','.join(deferred) + suffix
    return Response(body, media_type="application/json")


PUBLIC_GROUP = ("config_id", "group_id", "name", "model", "reasoning_effort", "enabled", "interval_minutes", "next_at", "running",
                "comparison_member", "comparison_enabled", "comparison_next_at")
WORK_METADATA = ("id", "config_id", "group_id", "round_id", "title", "model", "reasoning_effort", "created_at", "finished_at",
                 "latency_ms", "status", "kind", "mime", "error")
PUBLIC_WORK = (*WORK_METADATA, "preview", "content")
SUMMARY_WORK = (*WORK_METADATA, "has_preview")


def project_group(group):
    return {key: group.get(key) for key in PUBLIC_GROUP}


def project_work(work, detail=False):
    fields = (*PUBLIC_WORK, "prompt") if detail else PUBLIC_WORK
    return {key: work[key] for key in fields if key in work}


def belongs_to(work, item):
    return (isinstance(work, dict) and work.get("config_id") == item["config_id"]
            and work.get("group_id") == item["group_id"])


def project_feed(data, allowed=None, directory=None, *, summary=False):
    def nested(work):
        return {key: work[key] for key in SUMMARY_WORK if key in work} if summary else project_work(work)

    fields = ("config_id", "group_id", "name", "model", "reasoning_effort", "status", "created_at", "round_id")
    items = []
    for item in data["items"]:
        gid = item.get("group_id")
        if allowed is not None and gid not in allowed:
            continue
        safe = {key: item.get(key) for key in fields}
        group = (directory or {}).get(gid) or {}
        safe["group_name"] = group.get("name") or item.get("name")
        safe["platform"] = group.get("platform")
        if belongs_to(item.get("work"), item):
            safe["work"] = nested(item["work"])
        history = []
        for entry in item.get("history") or ():
            if belongs_to(entry, item):
                history.append(nested(entry))
                if len(history) >= 4:
                    break
        safe["history"] = history
        items.append(safe)
    return {"items": items, "next_at": data.get("next_at")}


def project_comparison(data, allowed, visible_ids):
    config = data.get("config")
    visible_config = None
    if config:
        config_ids = [cid for cid in config["config_ids"] if visible_ids is None or cid in visible_ids]
        if config_ids:
            visible_config = {key: config.get(key) for key in ("enabled", "interval_minutes", "next_at", "running")}
            visible_config["config_ids"] = config_ids
    source = data.get("round")
    visible_round = None
    if source:
        items = []
        for item in source["items"]:
            if allowed is not None and (item["group_id"] not in allowed or item["config_id"] not in visible_ids):
                continue
            safe = {key: item.get(key) for key in ("config_id", "group_id", "name", "model", "reasoning_effort", "status")}
            if belongs_to(item.get("work"), item):
                safe["work"] = project_work(item["work"])
            items.append(safe)
        if items:
            states = {item["status"] for item in items}
            if allowed is None:
                status = source["status"]
            elif states.intersection({"queued", "running"}):
                status = "running"
            elif len(states) == 1:
                status = states.pop()
            else:
                status = "partial"
            visible_round = {key: source.get(key) for key in ("id", "prompt", "created_at", "finished_at")}
            if len(items) != len(source["items"]):
                # The global finish time can belong to a hidden participant.
                finishes = [item.get("work", {}).get("finished_at") for item in items]
                visible_round["finished_at"] = max(finishes) if status != "running" and all(finishes) else None
            visible_round.update(status=status, items=items)
    if visible_config:
        visible_config["running"] = bool(visible_round and visible_round["status"] == "running")
    return {"config": visible_config, "round": visible_round}


def install_gallery_api(admin_api, portal_api, gallery, upstream, config_provider, admin, portal, module_access, limit,
                        named_groups, binding_generation=lambda: 0):
    async def binding():
        # Capture before the auth dependency awaits its upstream checks.
        return config_provider().sub2api_url, binding_generation()

    def check_binding(stamp):
        if stamp != (config_provider().sub2api_url, binding_generation()):
            raise HTTPException(409, "上游连接已变更，请重新打开页面")

    def feed_response(allowed, directory, view, revision, stamp, locale=None):
        check_binding(stamp)
        summary = view == "summary"
        snapshot = gallery.feed(allowed=allowed, summary=True) if summary else gallery.feed(allowed=allowed)
        data = project_feed(snapshot, allowed, directory, summary=summary) | {"timezone": config_provider().timezone}
        if not summary:
            return data
        version = hashlib.sha256(_json([stamp, safe_locale(locale), data])).hexdigest()
        if revision and revision.lower() == version:
            return {"unchanged": True, "revision": version}
        return data | {"revision": version}

    async def visible(identity, locale=None):
        """Return (allowed ids or None for admins, id -> public name/platform)."""
        # The single module gate for every portal gallery route, artwork details included.
        module_access("benchmark", identity)
        rows = await named_groups(identity, locale)
        module_access("benchmark", identity)  # Access may have changed during the directory read.
        directory = {row["id"]: row for row in rows}
        if identity["profile"]["role"] == "admin":
            return None, directory
        return {row["id"] for row in rows if row.get("status") == "active"}, directory

    async def visible_groups(identity, locale=None):
        return (await visible(identity, locale))[0]

    async def check_access(identity, config_id, locale=None):
        allowed = await visible_groups(identity, locale)
        try:
            owner = gallery.group_id_for(config_id)
        except GalleryError as exc:
            if exc.status != 404:
                raise
            owner = None
        if owner is None or (allowed is not None and owner not in allowed):
            raise HTTPException(404, "当前分组没有可用的作品")

    @admin_api.get("/gallery", dependencies=[Depends(admin)])
    async def list_gallery_jobs():
        return {"groups": gallery.groups(), "timezone": config_provider().timezone,
                "testing": gallery.testing, "default_timeout_seconds": config_provider().gallery_timeout_seconds}

    @admin_api.post("/gallery/test", status_code=202, dependencies=[Depends(admin)])
    async def test_generation(value: GalleryTest, request: Request):
        limit(request, "gallery.run", 5)
        return await gallery.start_test(value.group_id, value.model_dump(exclude={"group_id", "prompt"}), value.prompt)

    @admin_api.get("/gallery/test/{test_id}", dependencies=[Depends(admin)])
    async def test_generation_result(test_id: str = Path(pattern=r"^[a-f0-9]{32}$")):
        return gallery.test_result(test_id)

    @admin_api.get("/gallery/logs", dependencies=[Depends(admin)])
    async def gallery_logs(config_id: int | None = Query(None, gt=0, lt=2**63), failures: bool = True,
                           limit: int = Query(50, ge=1, le=100), before_id: int | None = Query(None, ge=1, lt=2**63)):
        return {**gallery.log(config_id, failures=failures, limit=limit, before_id=before_id),
                "timezone": config_provider().timezone}

    @admin_api.get("/gallery/options", dependencies=[Depends(admin)])
    async def gallery_options():
        # Keep the group directory visible even when the admin has not created
        # model keys yet or a scoped management key cannot read one catalog.
        async def catalog(reader):
            try:
                return await reader(), None
            except UpstreamError as failure:
                return [], failure.detail

        (groups, group_error), (keys, key_error) = await asyncio.gather(
            catalog(upstream.list_groups), catalog(upstream.benchmark_keys))
        return {"groups": [{key: row.get(key) for key in ("id", "name", "platform", "status")} for row in groups],
                "keys": keys, "group_error": group_error, "key_error": key_error}

    @admin_api.get("/gallery/feed", dependencies=[Depends(binding), Depends(admin)])
    async def admin_gallery_feed(view: Literal["summary"] | None = None, revision: Revision = None, stamp=Depends(binding)):
        try:
            directory = {row["id"]: row for row in await upstream.list_groups() if isinstance(row, dict) and type(row.get("id")) is int}
        except UpstreamError:
            directory = {}
        return feed_response(None, directory, view, revision, stamp)

    @admin_api.post("/gallery/previews", dependencies=[Depends(binding), Depends(admin)])
    async def admin_gallery_previews(value: PreviewBatch, stamp=Depends(binding)):
        check_binding(stamp)
        return preview_response(gallery.previews(value.pairs()))

    @admin_api.get("/gallery/comparison", dependencies=[Depends(admin)])
    async def get_comparison():
        return {**gallery.comparison(), "timezone": config_provider().timezone}

    @admin_api.put("/gallery/comparison", dependencies=[Depends(admin)])
    async def save_comparison(value: GalleryComparison, request: Request):
        limit(request, "gallery.configure", 15)
        def participant_keys():
            selected = set(value.config_ids)
            return {row["config_id"]: (row["group_id"], row["key_id"]) for row in gallery.groups()
                    if row["config_id"] in selected}

        keys = participant_keys()
        if len(keys) != len(value.config_ids):
            raise HTTPException(422, "请先为所有参与对比的配置保存模型和 Key")
        options = await upstream.benchmark_keys()
        if keys != participant_keys():
            raise HTTPException(409, "参与配置已变更，请刷新后重新保存")
        live = {(key["group_id"], key["id"]) for key in options}
        if not live.issuperset(keys.values()):
            raise HTTPException(422, "部分参与分组的模型 Key 已失效，请更换后保存")
        return gallery.configure_comparison(value.model_dump())

    @admin_api.post("/gallery/comparison/run", status_code=202, dependencies=[Depends(admin)])
    async def run_comparison(request: Request):
        limit(request, "gallery.run", 5)
        return await gallery.start_comparison()

    @admin_api.post("/gallery/comparison/rounds/{round_id}/stop", dependencies=[Depends(admin)])
    async def stop_comparison(request: Request, round_id: int = Path(gt=0, lt=2**63)):
        limit(request, "gallery.stop", 15)
        return await gallery.stop_comparison(round_id)

    @admin_api.post("/gallery/comparison/pause", dependencies=[Depends(admin)])
    async def pause_comparison():
        return gallery.pause_comparison()

    @admin_api.delete("/gallery/comparison", dependencies=[Depends(admin)])
    async def clear_comparison():
        return gallery.clear_comparison()

    @admin_api.post("/gallery/configs", dependencies=[Depends(admin)])
    async def create_gallery_job(value: GalleryJobCreate, request: Request):
        limit(request, "gallery.configure", 15)
        await upstream.benchmark_key(value.key_id, value.group_id)
        return gallery.create(value.group_id, value.model_dump(exclude={"group_id", "prompt"}))

    @admin_api.get("/gallery/configs/{config_id}", dependencies=[Depends(admin)])
    async def get_gallery_job(config_id: int = Path(gt=0)):
        return gallery.view(config_id)

    @admin_api.put("/gallery/configs/{config_id}", dependencies=[Depends(admin)])
    async def save_gallery_job(value: GalleryJob, request: Request, config_id: int = Path(gt=0)):
        limit(request, "gallery.configure", 15)
        group_id = gallery.group_id_for(config_id)
        await upstream.benchmark_key(value.key_id, group_id)
        data = value.model_dump(exclude={"prompt"})
        # Older clients omit these fields; only explicit null resets an override.
        for field in ("timeout_seconds", "max_output_tokens"):
            if field not in value.model_fields_set:
                data.pop(field)
        return gallery.configure(config_id, data)

    @admin_api.delete("/gallery/configs/{config_id}", dependencies=[Depends(admin)])
    async def delete_gallery_job(config_id: int = Path(gt=0)):
        return gallery.delete(config_id)

    @admin_api.post("/gallery/configs/{config_id}/pause", dependencies=[Depends(admin)])
    async def pause_gallery_job(config_id: int = Path(gt=0)):
        # Stopping billing must work even if the selected model key was revoked.
        return gallery.configure(config_id, {"enabled": False})

    @admin_api.post("/gallery/configs/{config_id}/run", status_code=202, dependencies=[Depends(admin)])
    async def run_gallery_job(request: Request, config_id: int = Path(gt=0)):
        limit(request, "gallery.run", 5)
        return await gallery.start(config_id)

    @admin_api.get("/gallery/configs/{config_id}/works/{work_id}", dependencies=[Depends(admin)])
    async def get_gallery_work(config_id: int = Path(gt=0), work_id: int = Path(gt=0)):
        return gallery.work(config_id, work_id)

    @portal_api.get("/gallery")
    async def portal_gallery(identity=Depends(portal), x_locale: str | None = Header(default=None, alias="X-Locale")):
        allowed = await visible_groups(identity, x_locale)
        return {"groups": [project_group(group) for group in gallery.groups()
                           if allowed is None or group["group_id"] in allowed],
                "timezone": config_provider().timezone}

    @portal_api.get("/gallery/feed")
    async def portal_gallery_feed(view: Literal["summary"] | None = None, revision: Revision = None,
                                  stamp=Depends(binding), identity=Depends(portal), x_locale: str | None = Header(default=None, alias="X-Locale")):
        check_binding(stamp)
        allowed, directory = await visible(identity, x_locale)
        module_access("benchmark", identity)  # The module can change during named_groups().
        return feed_response(allowed, directory, view, revision, stamp, x_locale)

    @portal_api.post("/gallery/previews")
    async def portal_gallery_previews(value: PreviewBatch, stamp=Depends(binding), identity=Depends(portal),
                                      x_locale: str | None = Header(default=None, alias="X-Locale")):
        check_binding(stamp)
        allowed = await visible_groups(identity, x_locale)
        check_binding(stamp)
        module_access("benchmark", identity)
        return preview_response(gallery.previews(value.pairs(), allowed=allowed))

    @portal_api.get("/gallery/comparison")
    async def portal_comparison(identity=Depends(portal), x_locale: str | None = Header(default=None, alias="X-Locale")):
        allowed = await visible_groups(identity, x_locale)
        visible_ids = (None if allowed is None else
                       {row["config_id"] for row in gallery.groups() if row["group_id"] in allowed})
        return {**project_comparison(gallery.comparison(), allowed, visible_ids), "timezone": config_provider().timezone}

    @portal_api.get("/gallery/configs/{config_id}")
    async def portal_gallery_group(config_id: int = Path(gt=0), identity=Depends(portal), x_locale: str | None = Header(default=None, alias="X-Locale")):
        await check_access(identity, config_id, x_locale)
        view = gallery.view(config_id)
        return {"group": project_group(view["group"]), "stats": view["stats"],
                "works": [project_work(work) for work in view["works"]]}

    @portal_api.get("/gallery/configs/{config_id}/works/{work_id}")
    async def portal_gallery_work(config_id: int = Path(gt=0), work_id: int = Path(gt=0), identity=Depends(portal),
                                  x_locale: str | None = Header(default=None, alias="X-Locale")):
        await check_access(identity, config_id, x_locale)
        return project_work(gallery.work(config_id, work_id), detail=True)

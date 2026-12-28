"""Today's per-model latency, summarised from sub2api's usage records.

sub2api has no endpoint that returns per-model latency by hour, so this reads the
day's usage records (administrator list, read only) and keeps just the five
numbers it needs from each one. Nothing about users, keys or requests is kept.

Every refresh reads the whole day again. Records can be removed or committed late
upstream, so positions read earlier cannot be trusted to still hold.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from math import ceil
import time
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException

from .upstream import UpstreamError

PATH = "/api/v1/admin/usage"
PAGE_SIZE = 1000
MAX_RECORDS = 200_000
MAX_MODELS = 100
# Rows a late commit may push out of one read; a larger hole cannot be charted.
MISSING_ALLOWED = 10
# A read of a busy day is split across requests so no proxy times out.
READ_BUDGET = 15.0
FRESH_FOR = 120.0
INCOMPLETE = "sub2api 使用记录读取不完整，请重试"


def _midnight(day, zone):
    return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(timezone.utc)


def _offset(moment):
    text = moment.strftime("%z")
    return f"UTC{text[:3]}" if text[3:5] == "00" else f"UTC{text[:3]}:{text[3:5]}"


def _buckets(day, zone, now):
    """Elapsed hours since local midnight, so a clock change neither merges nor invents an hour."""
    midnight, end = _midnight(day, zone), _midnight(day + timedelta(days=1), zone)
    count = int((now.astimezone(timezone.utc) - midnight).total_seconds() // 3600) + 1
    # A half-hour clock change leaves a short last bucket that stops at the next midnight.
    starts = [min(midnight + timedelta(hours=index), end).astimezone(zone) for index in range(count + 1)]
    labels = [start.strftime("%H:%M") for start in starts]
    repeated = {label for label in labels[:count] if labels[:count].count(label) > 1}
    return [{"label": f"{labels[i]} ({_offset(starts[i])})" if labels[i] in repeated else labels[i],
             "until": labels[i + 1]} for i in range(count)]


def _sample(item, start, end):
    """(hour index, model, first token ms, duration ms, output tokens), or raise."""
    def number(name):
        value = item.get(name)
        if value is None:
            return None
        if type(value) is not int or value < 0:
            raise ValueError(name)
        return value

    model = item["model"]
    if not isinstance(model, str):
        raise ValueError("model")
    created = datetime.fromisoformat(item["created_at"])
    if created.tzinfo is None:
        raise ValueError("created_at")
    if not start <= created < end:
        raise UpstreamError("sub2api 返回了今天以外的使用记录，日期筛选与预期不符")
    hour = int((created - start).total_seconds() // 3600)
    first, duration = number("first_token_ms"), number("duration_ms")
    # v0.2.33 also logs policy rejections with no forward result. Their zero
    # duration is a placeholder, not an observation. Keep the request itself.
    if item.get("request_type") == "cyber" and first is None and duration == 0:
        duration = None
    return hour, model or "未知模型", first, duration, number("output_tokens") or 0


def _percentile(ordered, share):
    """Nearest-rank percentile: always a value that was actually observed."""
    return ordered[max(0, ceil(share * len(ordered)) - 1)] if ordered else None


def _spread(values):
    ordered = sorted(values)
    return {"count": len(ordered), "p50": _percentile(ordered, 0.5), "p95": _percentile(ordered, 0.95)}


def _summary(rows):
    timed = [(duration, tokens) for _, _, duration, tokens in rows if duration and tokens]
    spent = sum(duration for duration, _ in timed)
    return {
        "requests": len(rows),
        # Not every request records a first token time; a missing one is not zero.
        "first_token": _spread([first for _, first, _, _ in rows if first is not None]),
        "duration": _spread([duration for _, _, duration, _ in rows if duration is not None]),
        "tokens_per_second": round(1000 * sum(tokens for _, tokens in timed) / spent, 1) if spent else None,
    }


def summarize(samples, buckets):
    """(busiest models first, how many more were left out)."""
    models = {}
    for hour, model, first, duration, tokens in samples:
        # The upstream clock may run slightly ahead of this one.
        models.setdefault(model, []).append((min(hour, len(buckets) - 1), first, duration, tokens))
    ranked = sorted(models.items(), key=lambda item: (-len(item[1]), item[0]))
    result = []
    for model, rows in ranked[:MAX_MODELS]:
        hours = {}
        for row in rows:
            hours.setdefault(row[0], []).append(row)
        result.append({"model": model, **_summary(rows),
                       "hours": [{**bucket, **_summary(hours.get(index, []))} for index, bucket in enumerate(buckets)]})
    return result, len(ranked) - len(result)


class _Read:
    """One pass over the day, possibly spread across several requests."""

    def __init__(self, key, now):
        self.key = key
        self.touched = now
        self.restarted = False
        self.restart()

    def restart(self):
        self.page = 1
        self.target = None  # how many records existed when the pass began
        self.latest = 0  # the newest total seen, which may include later arrivals
        self.samples = {}  # record id -> sample


class ModelLatency:
    def __init__(self, upstream, binding, timezone, *, clock=None, monotonic=time.monotonic):
        self.upstream = upstream
        self.binding = binding  # () -> (site, rebind generation)
        self.timezone = timezone  # () -> IANA name
        self.clock = clock or (lambda zone: datetime.now(zone))
        self.monotonic = monotonic
        self.lock = asyncio.Lock()
        self.job = None
        self.cached = None  # (key, finished at, result)

    def catalog_snapshot(self, names: set[str]) -> dict | None:
        """Project the last complete local day read, never starting or waiting for a refresh."""
        if not names or not self.cached:
            return None
        (site, generation, day, zone), _, result = self.cached
        if ((site, generation) != self.binding() or zone != self.timezone()
                or day != self.clock(ZoneInfo(zone)).date().isoformat()):
            return None

        def percentiles(metric):
            return {key: metric[key] for key in ("p50", "p95")}

        models = []
        # Don't expose the admin report's popularity order, totals or sample counts.
        for model in sorted(result["models"], key=lambda item: item["model"]):
            if model["model"] not in names or not (model["first_token"]["count"] or model["duration"]["count"]):
                continue
            hours = [{"label": row["label"], "first_token": percentiles(row["first_token"]),
                      "duration": percentiles(row["duration"])} for row in model["hours"]]
            models.append({"model": model["model"], "hours": hours})
        if not models:
            return None
        end = _midnight(datetime.fromisoformat(day).date() + timedelta(days=1), ZoneInfo(zone))
        return {"date": day, "timezone": zone, "updated_at": result["updated_at"],
                "expires_at": end.isoformat(), "models": models}

    def _check(self, binding):
        if binding != self.binding():
            self.job = self.cached = None
            raise HTTPException(409, "上游连接已变更，请重新打开此页")

    async def _page(self, job, binding):
        day, zone = job.key[2], job.key[3]
        payload = await self.upstream.request("GET", PATH, params={
            "start_date": day, "end_date": day, "timezone": zone, "page": job.page, "page_size": PAGE_SIZE,
            # Oldest first: records written while reading land at the end, not between pages.
            "sort_by": "created_at", "sort_order": "asc", "exact_total": "true"})
        self._check(binding)
        items = payload.get("items") if isinstance(payload, dict) else None
        total = payload.get("total") if isinstance(payload, dict) else None
        if (not isinstance(items, list) or type(total) is not int or total < 0 or len(items) > PAGE_SIZE
                or payload.get("total_is_lower_bound", False) is not False
                or payload.get("page_size", PAGE_SIZE) != PAGE_SIZE or payload.get("page", job.page) != job.page):
            raise UpstreamError("sub2api 使用记录分页响应不兼容")
        if total > MAX_RECORDS:
            raise UpstreamError(f"今日使用记录超过 {MAX_RECORDS} 条，为避免拖慢原站未做统计")
        return items, total

    async def _read(self, job, binding):
        """Read on from where the pass stopped. True once it is complete."""
        day, zone = datetime.fromisoformat(job.key[2]).date(), ZoneInfo(job.key[3])
        start, end = _midnight(day, zone), _midnight(day + timedelta(days=1), zone)
        deadline = self.monotonic() + READ_BUDGET
        while True:
            items, total = await self._page(job, binding)
            if job.target is None:
                job.target = total
            # Any drop, even back to where the pass began, means something was removed.
            if total < max(job.target, job.latest):
                # Records were removed while reading, so later positions moved.
                if job.restarted:
                    raise UpstreamError("读取期间使用记录不断被清理，请稍后重试")
                job.restarted = True
                job.restart()
                continue
            job.latest = total
            before = (job.page - 1) * PAGE_SIZE
            wanted = max(0, min(PAGE_SIZE, job.target - before))
            if len(items) < wanted:
                raise UpstreamError(INCOMPLETE)
            try:
                idents = {item["id"] for item in items}
                if not all(type(ident) is int for ident in idents):
                    raise ValueError("id")
                # A late record may repeat a row or two across pages; a page with nothing new means
                # the upstream is not actually paging.
                if len(idents) != len(items) or idents and idents <= job.samples.keys():
                    raise UpstreamError("sub2api 使用记录分页出现重复，请重试")
                # Rows written after the pass began sort behind its end, so only as many new rows
                # as the pass still lacks are kept; the next refresh counts the rest.
                fresh = [item for item in items if item["id"] not in job.samples]
                for item in fresh[:max(0, job.target - len(job.samples))]:
                    job.samples[item["id"]] = _sample(item, start, end)
            except (KeyError, TypeError, ValueError, AttributeError):
                raise UpstreamError("sub2api 使用记录字段不兼容，无法统计耗时") from None
            job.touched = self.monotonic()
            if before + wanted >= job.target:
                if job.target - len(job.samples) > max(MISSING_ALLOWED, job.target // 100):
                    raise UpstreamError(INCOMPLETE)
                return True
            job.page += 1
            if self.monotonic() >= deadline:
                return False

    async def today(self, binding):
        """`binding` is the connection the caller was authorised under."""
        async with self.lock:
            self._check(binding)
            site, generation = binding
            if not site:
                raise HTTPException(409, "尚未连接 sub2api")
            zone = ZoneInfo(self.timezone())
            day = self.clock(zone).date()
            key = (site, generation, day.isoformat(), zone.key)
            if self.cached and self.cached[0] == key and self.monotonic() - self.cached[1] < FRESH_FOR:
                return self.cached[2]
            # Keep the complete read available to the catalog during a slow or failed refresh.
            if self.job is None or self.job.key != key or self.monotonic() - self.job.touched >= FRESH_FOR:
                self.job = _Read(key, self.monotonic())
            job = self.job
            try:
                if not await self._read(job, binding):
                    return {"complete": False, "read": (job.page - 1) * PAGE_SIZE, "total": job.target}
            except Exception:
                self.job = None
                raise
            self.job = None
            now = self.clock(zone)
            models, hidden = [], 0
            if now.date() == day:
                models, hidden = await asyncio.to_thread(summarize, list(job.samples.values()), _buckets(day, zone, now))
                self._check(binding)
            if self.timezone() != zone.key or self.clock(zone).date() != day:
                # The site day changed while reading: the caller asks again for the new day.
                return {"complete": False, "read": 0, "total": 0}
            result = {"complete": True, "date": key[2], "timezone": zone.key,
                      "updated_at": now.isoformat(timespec="seconds"), "records": len(job.samples),
                      "models": models, "hidden_models": hidden}
            self.cached = (key, self.monotonic(), result)
            return result


def install_model_latency(router, latency, admin):
    async def connection():
        return latency.binding()

    # The connection is noted before authentication, so a rebind in between is refused.
    @router.get("/model-latency")
    async def model_latency(binding=Depends(connection), actor=Depends(admin)):
        return await latency.today(binding)

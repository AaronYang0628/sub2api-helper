"""Durable, opt-in model artwork generation, separate from account maintenance."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import time
from uuid import uuid4

from .gallery_migration import prepare_schema
from .gallery_generation import (
    REASONING_EFFORTS, _bounded_detail, _valid_summary, public_generation_detail, public_generation_error,
    public_generation_summary, listed_efforts, UnsupportedReasoningEffort,
    LEGACY_OUTPUT_TOKENS, MAX_OUTPUT_TOKENS, valid_output_budget,
)


MAX_CONFIGS = 32
MAX_WORKS_PER_MODEL = 5
MAX_WORKS_PER_CONFIG = 500
CONTENT_LIMITS = {"html": 128 * 1024, "text": 16 * 1024, "image": 3 * 1024 * 1024}
# A complete latest round (32 images of at most 3 MiB) remains retainable.
MAX_HISTORY_BYTES = 128 * 1024 * 1024
MAX_PREVIEW_BYTES = 1024 * 1024
FAILED = "生成失败，请检查模型、Key 权限或服务连接"
INTERRUPTED = "生成已中断，结果未确认，本次请求不会自动重试"
DEFAULT_PROMPT = "请生成一个精美、有创意、可交互的独立 HTML 或 SVG 作品。只输出完整代码，不使用外部资源。"
FIELDS = {"name", "model", "key_id", "api_format", "reasoning_effort", "prompt", "enabled", "interval_minutes", "timeout_seconds", "max_output_tokens"}
# The fields two configs in one group must not share. They are compared after legacy conversion.
SETUP_FIELDS = ("model", "key_id", "api_format", "reasoning_effort")
# A legacy ``none`` effort is retired: it is used and reported as ``default`` (both protocols omit
# the effort field) but stays stored until an administrator saves another level. That keeps a
# converted setup that now equals a sibling's recognizable, so it is blocked instead of billed twice.
CONFLICT = "旧的「关闭」思考强度现按「默认」使用，与同分组配置 {others} 的模型、Key、接口格式和档位重复；请为其中一个配置选择不同思考强度后再生成"
ROUND_CONFLICT = "同题对比中的配置 {config} 因旧的「关闭」思考强度按「默认」使用而与同分组配置重复；请调整参测配置，或为其选择不同思考强度后再生成"
# ``diagnostic`` and ``summary`` are management-only: the portal projects works through PUBLIC_WORK.
WORK_FIELDS = ("id", "config_id", "group_id", "round_id", "title", "model", "reasoning_effort", "created_at", "finished_at",
               "latency_ms", "status", "kind", "mime", "error")
FEED_COLUMNS = ",".join((*WORK_FIELDS, "body_bytes"))
METADATA_COLUMNS = FEED_COLUMNS + ",diagnostic"
PREVIEW_COLUMNS = METADATA_COLUMNS + ",CASE WHEN body_bytes<=131072 THEN content ELSE NULL END AS content"


def _effort_hint(value):
    if not isinstance(value, dict):
        return None
    levels, key, fmt = (value.get(k) for k in ('levels', 'key_id', 'api_format'))
    if (not isinstance(levels, list) or not 1 <= len(levels) < len(REASONING_EFFORTS) or
            any(not isinstance(x, str) or x == 'default' or x not in REASONING_EFFORTS for x in levels) or
            type(key) is not int or key <= 0 or fmt not in ('chat', 'responses')):
        return None
    return {'levels': list(dict.fromkeys(levels)), 'key_id': key, 'api_format': fmt}


def _encode_diagnostic(diagnostic, summary, hint=None):
    record = {'v': 1, 'd': _bounded_detail(diagnostic), 'e': _valid_summary(summary)}
    if (record['e'] or {}).get('status') in (400, 422):
        record.update(v=2, h=_effort_hint(hint))
    return json.dumps(record, separators=(',', ':'))


def _read_diagnostic(raw):
    if not isinstance(raw, str) or not raw.lstrip().startswith('{'):
        return {'diagnostic': _bounded_detail(raw), 'summary': None}
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError):
        record = {}
    if type(record.get('v')) is not int or record['v'] not in (1, 2) or (record['v'] == 2 and 'h' not in record):
        return {'diagnostic': None, 'summary': None}
    projection = {'diagnostic': _bounded_detail(record.get('d')), 'summary': _valid_summary(record.get('e'))}
    if record['v'] == 2 and (hint := _effort_hint(record.get('h'))):
        projection['effort_hint'] = hint
    elif record['v'] == 1 and (projection['summary'] or {}).get('status') in (400, 422):
        if (levels := listed_efforts(projection['summary']['message'])):
            projection['logged_efforts'] = levels  # No original Key or API snapshot in a legacy log.
    return projection


def _decode_diagnostic(raw):
    value = _read_diagnostic(raw)
    return value['diagnostic'], value['summary']


def _diagnostics(row):
    value = _read_diagnostic(row['diagnostic'])
    if row['reasoning_effort'] not in REASONING_EFFORTS - {'default'}:
        value.pop('logged_efforts', None)
        value.pop('effort_hint', None)
    return value


def effective_config(cfg):
    """The setup a request uses: a stored legacy ``none`` effort is the default (field omitted)."""
    return cfg | {"reasoning_effort": "default"} if cfg.get("reasoning_effort") == "none" else cfg


class GalleryError(RuntimeError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def _id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise GalleryError("分组或作品 ID 无效")
    return value


class Gallery:
    def __init__(self, store, generate, interval=15, clock=None, *, site=lambda: ""):
        self.store, self.generate, self.interval = store, generate, interval
        self._site = site
        self._test = None  # At most one private preview stays in memory.
        self._db, self._lock = store._db, store._lock
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._tasks = {}
        self._stopping_round = None
        self._start_lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._closed = False
        with self._lock, self._db:
            prepare_schema(self._db)
            now = self._now()
            interrupted = self._db.execute("SELECT * FROM gallery_runs WHERE status='running'").fetchall()
            for run in interrupted:
                self._finish(run["config_id"], run["id"], now, status="failed", error=INTERRUPTED)
            # Expired offline periods are skipped, never replayed as paid calls.
            for row in self._db.execute("SELECT * FROM gallery_jobs").fetchall():
                cfg = json.loads(row["config"])
                if any(key not in cfg for key in ("reasoning_effort", "timeout_seconds", "max_output_tokens")):
                    cfg.setdefault("reasoning_effort", "default")
                    cfg.setdefault("timeout_seconds", None)
                    cfg.setdefault("max_output_tokens", LEGACY_OUTPUT_TOKENS)
                    self._db.execute("UPDATE gallery_jobs SET config=? WHERE config_id=?", (json.dumps(cfg), row["config_id"]))
                if row["next_at"] <= now.timestamp() or row["running_id"] is not None:
                    self._db.execute("UPDATE gallery_jobs SET running_id=NULL,next_at=? WHERE config_id=?",
                                     ((now + timedelta(minutes=cfg["interval_minutes"])).timestamp(), row["config_id"]))
            self._settle_comparison(now)
            comparison = self._db.execute("SELECT * FROM gallery_comparison WHERE id=1").fetchone()
            if comparison and comparison["next_at"] <= now.timestamp():
                cfg = json.loads(comparison["config"])
                self._db.execute("UPDATE gallery_comparison SET next_at=? WHERE id=1", ((now + timedelta(minutes=cfg["interval_minutes"])).timestamp(),))
            self._prune(now)

    def _now(self, now=None):
        now = now or self._clock()
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise GalleryError("生成任务需要带时区的时间")
        return now.astimezone(timezone.utc)

    def _job(self, config_id):
        row = self._db.execute("SELECT * FROM gallery_jobs WHERE config_id=?", (_id(config_id),)).fetchone()
        if row is None:
            raise GalleryError("找不到该生成配置", 404)
        return row

    def _config(self, group_id, data, previous=None):
        if not isinstance(data, dict) or set(data) - FIELDS:
            raise GalleryError("生成配置包含不支持的字段")
        cfg = {"name": f"分组 #{group_id}", "model": "", "key_id": None, "api_format": "chat",
               "reasoning_effort": "default", "prompt": DEFAULT_PROMPT, "enabled": False, "interval_minutes": 30,
               "timeout_seconds": None, "max_output_tokens": None} | (previous or {}) | {k: v for k, v in data.items() if k != "prompt"}
        for field, limit in (("name", 100), ("model", 150)):
            if not isinstance(cfg[field], str) or len(cfg[field]) > limit:
                raise GalleryError("生成配置文本无效或过长")
            cfg[field] = cfg[field].strip()
        if not cfg["name"] or type(cfg["enabled"]) is not bool:
            raise GalleryError("分组名称或开关配置无效")
        if type(cfg["interval_minutes"]) is not int or not 5 <= cfg["interval_minutes"] <= 1440:
            raise GalleryError("自动生成间隔应为 5 至 1440 分钟")
        if cfg["timeout_seconds"] is not None and (type(cfg["timeout_seconds"]) is not int or not 30 <= cfg["timeout_seconds"] <= 900):
            raise GalleryError("生成超时应为 30～900 的整数秒，或留空使用服务端默认值")
        if not valid_output_budget(cfg["max_output_tokens"]):
            raise GalleryError(f"最大输出 Token 应为 1～{MAX_OUTPUT_TOKENS} 的整数，或留空由网关决定")
        if not isinstance(cfg["api_format"], str) or cfg["api_format"] not in {"chat", "responses"}:
            raise GalleryError("模型接口格式无效")
        # A submitted ``none`` is no longer accepted. One inherited from a legacy config stays
        # stored as it is, marking the conversion, and is validated and used as ``default``.
        effort = cfg["reasoning_effort"]
        inherited_none = effort == "none" and "reasoning_effort" not in data
        if not isinstance(effort, str) or (effort not in REASONING_EFFORTS and not inherited_none):
            raise GalleryError("思考力度配置无效")
        if cfg["key_id"] is not None:
            _id(cfg["key_id"])
        if cfg["enabled"]:
            self._ready(cfg)
        return cfg

    def _ready(self, cfg):
        if not cfg["model"] or cfg["key_id"] is None:
            raise GalleryError("请先选择模型和对应分组的 API Key", 409)

    def _test_setup(self, group_id, cfg):
        effective = effective_config(cfg)
        fields = [self._site(), group_id, *(effective.get(key) for key in SETUP_FIELDS), effective.get("timeout_seconds")]
        budget = effective.get("max_output_tokens", LEGACY_OUTPUT_TOKENS)
        # Before this field existed, every preview used 8192. Keep those proofs
        # valid only for the same budget; None (gateway default) is distinct.
        if budget != LEGACY_OUTPUT_TOKENS:
            fields.append(budget)
        return hashlib.sha256(json.dumps(fields, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()

    def _passed_test(self, group_id, cfg):
        return self._db.execute("SELECT 1 FROM gallery_test_passes WHERE setup=?", (self._test_setup(group_id, cfg),)).fetchone() is not None

    def _needs_test(self, row, cfg):
        return bool(row["requires_test"] and not self._passed_test(row["group_id"], cfg))

    def _untested_members(self, shared):
        if not shared:
            return []
        rows = (self._job(cid) for cid in shared["config_ids"])
        return [row["config_id"] for row in rows if self._needs_test(row, json.loads(row["config"]))]

    def _require_test(self, config_id):
        raise GalleryError(f"配置 #{config_id} 尚未通过测试生成，请先生成一份可预览的作品", 409)

    def group_id_for(self, config_id):
        """Resolve the immutable upstream identity without loading artwork."""
        with self._lock:
            return self._job(config_id)["group_id"]

    def _check_duplicate(self, group_id, cfg, except_id=None):
        """Reject a setup equal to a sibling's, compared after legacy conversion.

        configure() calls this only for a request that changes part of the setup: pausing or
        renaming a legacy config leaves its stored marker in place, so a converted setup that
        now equals a sibling's keeps being blocked instead of failing to pause.
        """
        for row in self._db.execute("SELECT config_id,config FROM gallery_jobs WHERE group_id=?", (group_id,)):
            other = effective_config(json.loads(row["config"]))
            if row["config_id"] != except_id and all(other.get(field) == cfg[field] for field in SETUP_FIELDS):
                raise GalleryError("该分组已有相同模型、Key、接口格式和思考力度的配置", 409)

    def _conflicts(self, setup_rows=None):
        """Blocked config ID -> the siblings whose setup equals its converted legacy ``none``.

        Such a config keeps its record and history but never sends a request, alone or in
        a round, until an administrator chooses another level or changes the participants.
        The sibling it equals is not affected.
        """
        setups = {}
        if setup_rows is None:
            setup_rows = self._db.execute("SELECT config_id,group_id,config FROM gallery_jobs ORDER BY config_id")
        for row in setup_rows:
            stored = json.loads(row["config"])
            cfg = effective_config(stored)
            key = (row["group_id"],) + tuple(cfg.get(field) for field in SETUP_FIELDS)
            setups.setdefault(key, []).append((row["config_id"], stored.get("reasoning_effort") == "none"))
        return {config_id: [other for other, _ in members if other != config_id]
                for members in setups.values() if len(members) > 1 for config_id, legacy in members if legacy}

    @staticmethod
    def _ids(values):
        return "、".join(f"#{value}" for value in values)

    def create(self, group_id, data):
        if self._closed:
            raise GalleryError("生成服务正在停止", 503)
        group_id, now = _id(group_id), self._now()
        with self._lock, self._db:
            if self._db.execute("SELECT COUNT(*) FROM gallery_jobs").fetchone()[0] >= MAX_CONFIGS:
                raise GalleryError("最多保存 32 个生成配置", 409)
            cfg = self._config(group_id, data)
            self._check_duplicate(group_id, effective_config(cfg))
            if cfg["enabled"] and not self._passed_test(group_id, cfg):
                raise GalleryError("请先通过测试生成，再开启定时", 409)
            cur = self._db.execute("INSERT INTO gallery_jobs(group_id,config,next_at,updated_at,requires_test) VALUES (?,?,?,?,1)",
                                   (group_id, json.dumps(cfg), (now + timedelta(minutes=cfg["interval_minutes"])).timestamp(), now.isoformat()))
            return self.view(cur.lastrowid)

    def configure(self, config_id, data):
        if self._closed:
            raise GalleryError("生成服务正在停止", 503)
        now = self._now()
        with self._lock, self._db:
            row = self._job(config_id)
            previous = json.loads(row["config"])
            cfg = self._config(row["group_id"], data, previous)
            if any(field in data for field in SETUP_FIELDS):
                self._check_duplicate(row["group_id"], effective_config(cfg), except_id=config_id)
            changed_setup = self._test_setup(row["group_id"], cfg) != self._test_setup(row["group_id"], previous)
            requires_test = row["requires_test"] or changed_setup
            if cfg["enabled"] and not previous["enabled"] and requires_test and not self._passed_test(row["group_id"], cfg):
                self._require_test(config_id)
            self._db.execute("UPDATE gallery_jobs SET config=?,next_at=?,updated_at=?,requires_test=? WHERE config_id=?",
                             (json.dumps(cfg), (now + timedelta(minutes=cfg["interval_minutes"])).timestamp(), now.isoformat(), int(requires_test), config_id))
            self._prune(now)
            return self.view(config_id)

    def delete(self, config_id):
        if self._closed:
            raise GalleryError("生成服务正在停止", 503)
        with self._lock, self._db:
            job = self._job(config_id)
            if (job["running_id"] is not None or config_id in self._tasks or config_id in self._comparison_members()
                    or self._db.execute("SELECT 1 FROM gallery_runs WHERE config_id=? AND status='running'", (config_id,)).fetchone()):
                raise GalleryError("配置正在生成或参与共享对比，暂不能删除", 409)
            for row in self._db.execute("SELECT id,status,items FROM gallery_rounds").fetchall():
                items = json.loads(row["items"])
                remaining = [item for item in items if item["config_id"] != config_id]
                if len(remaining) == len(items):
                    continue
                if row["status"] == "running":
                    raise GalleryError("配置参与尚未结束的对比轮次，暂不能删除", 409)
                if remaining:
                    self._db.execute("UPDATE gallery_rounds SET items=?,status=? WHERE id=?",
                                     (json.dumps(remaining), self.round_status(remaining), row["id"]))
                else:
                    self._db.execute("DELETE FROM gallery_rounds WHERE id=?", (row["id"],))
            self._db.execute("DELETE FROM gallery_runs WHERE config_id=?", (config_id,))
            self._db.execute("DELETE FROM gallery_stats WHERE config_id=?", (config_id,))
            self._db.execute("DELETE FROM gallery_jobs WHERE config_id=?", (config_id,))
            return {"deleted": True}

    def _metadata(self, row):
        work = {key: row[key] for key in WORK_FIELDS} | {"content_bytes": row["body_bytes"]}
        if "diagnostic" in row.keys():
            work.update(_diagnostics(row))
        return work

    def log(self, config_id=None, *, failures=True, limit=50, before_id=None):
        """Management-only run history; never load artwork or prompts to list diagnostics."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise GalleryError("日志条数应为 1 至 100")
        conditions, args = [], []
        if failures:
            conditions.append("r.status='failed'")
        if config_id is not None:
            conditions.append("r.config_id=?")
            args.append(_id(config_id))
        if before_id is not None and before_id < 2**63:
            conditions.append("r.id<?")
            args.append(max(0, before_id))
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        with self._lock:
            rows = self._db.execute(f"""SELECT r.id,r.config_id,r.group_id,r.round_id,r.model,r.reasoning_effort,
                r.created_at,r.finished_at,r.latency_ms,r.status,r.error,r.diagnostic,
                json_extract(j.config,'$.name') AS config_name,json_extract(j.config,'$.api_format') AS api_format
                FROM gallery_runs r JOIN gallery_jobs j ON j.config_id=r.config_id
                {where} ORDER BY r.id DESC LIMIT ?""", (*args, limit + 1)).fetchall()
        items = [dict(row) | _diagnostics(row) for row in rows[:limit]]
        return {"items": items, "next_before_id": items[-1]["id"] if len(rows) > limit else None}

    def _stats(self, config_id, now):
        cutoff = int(now.timestamp()) - 24 * 3600
        success = failed = 0
        for row in self._db.execute("SELECT bucket,counts FROM gallery_stats WHERE config_id=? AND bucket>=?", (config_id, cutoff // 60 * 60)):
            for second, counts in json.loads(row["counts"]).items():
                if cutoff <= row["bucket"] + int(second) <= int(now.timestamp()):
                    success += counts[0]
                    failed += counts[1]
        total = self._db.execute("SELECT COUNT(*) FROM gallery_runs WHERE config_id=? AND status='success'", (config_id,)).fetchone()[0]
        return {"success_24h": success, "failed_24h": failed, "total": total}

    def view(self, config_id, now=None):
        now = self._now(now)
        with self._lock:
            row = self._job(config_id)
            cfg = effective_config(json.loads(row["config"]))
            shared = self._comparison_schedule()
            # A blocked legacy config, or a blocked round it belongs to, has no upcoming run to show.
            conflicts = self._conflicts()
            blocked_round = self._blocked_members(shared, conflicts) or self._untested_members(shared)
            comparison_fields = self._comparison_fields(config_id, shared, bool(blocked_round))
            need_test = self._needs_test(row, cfg)
            group = cfg | comparison_fields | {"group_id": row["group_id"], "config_id": config_id,
                                    "test_required": need_test,
                                    "next_at": datetime.fromtimestamp(row["next_at"], timezone.utc).isoformat()
                                    if cfg["enabled"] and not comparison_fields["comparison_member"] and config_id not in conflicts and not need_test else None,
                                    "running": row["running_id"] is not None, "last_error": row["last_error"],
                                    "conflicts": conflicts.get(config_id, [])}
            works, preview_bytes = [], 0
            for work in self._db.execute(f"SELECT {PREVIEW_COLUMNS} FROM gallery_runs WHERE config_id=? ORDER BY id DESC LIMIT 12", (config_id,)):
                item = self._metadata(work)
                content = work["content"]
                if work["status"] == "success" and work["kind"] in {"html", "text", "image"} and content:
                    preview = content[:2000] if work["kind"] == "text" else content
                    length = len(preview.encode("utf-8"))
                    if length <= 128 * 1024 and preview_bytes + length <= MAX_PREVIEW_BYTES:
                        item["preview"] = preview
                        preview_bytes += length
                works.append(item)
            return {"group": group, "stats": self._stats(config_id, now), "works": works}

    def groups(self, *, config_ids=None):
        with self._lock:
            summaries = []
            now = self._now()
            shared = self._comparison_schedule()
            conflicts = self._conflicts()
            blocked_round = bool(self._blocked_members(shared, conflicts) or self._untested_members(shared))
            for row in self._db.execute("SELECT * FROM gallery_jobs"):
                if config_ids is not None and row["config_id"] not in config_ids:
                    continue
                cfg = effective_config(json.loads(row["config"]))
                latest = self._db.execute(f"SELECT {METADATA_COLUMNS} FROM gallery_runs WHERE config_id=? ORDER BY id DESC LIMIT 1", (row["config_id"],)).fetchone()
                # Catalog polling must not load stored artwork bodies.
                comparison_fields = self._comparison_fields(row["config_id"], shared, blocked_round)
                blocked = conflicts.get(row["config_id"], [])
                need_test = self._needs_test(row, cfg)
                summaries.append(cfg | comparison_fields | {"group_id": row["group_id"], "config_id": row["config_id"],
                                       "test_required": need_test,
                                       "next_at": datetime.fromtimestamp(row["next_at"], timezone.utc).isoformat()
                                       if cfg["enabled"] and not comparison_fields["comparison_member"] and not blocked and not need_test else None,
                                       "running": row["running_id"] is not None, "last_error": row["last_error"], "conflicts": blocked,
                                       "stats": self._stats(row["config_id"], now), "latest_work": self._metadata(latest) if latest else None})
        return sorted(summaries, key=lambda item: (item["name"].casefold(), item["config_id"]))

    def work(self, config_id, work_id):
        with self._lock:
            row = self._db.execute("SELECT * FROM gallery_runs WHERE config_id=? AND id=?", (_id(config_id), _id(work_id))).fetchone()
            if row is None:
                raise GalleryError("找不到该分组的作品", 404)
            return self._metadata(row) | {"content": row["content"], "prompt": row["prompt"]}

    @contextmanager
    def _feed_read(self):
        # Keep selection, eligibility and any body reads in the same snapshot,
        # even if a separate SQLite connection changes history concurrently.
        with self._lock:
            self._db.execute("SAVEPOINT gallery_feed")
            try:
                yield
            finally:
                self._db.execute("RELEASE gallery_feed")

    def feed(self, allowed=None, *, summary=False, portal=False):
        if allowed is not None and not allowed:
            return {"items": [], "next_at": None}
        with self._feed_read():
            latest, ids = self._feed_items(allowed, portal=portal, diagnostics=not summary)
            targets = self._preview_targets(latest)
            if not summary:
                bodies = self._read_previews(work for work in targets if work.pop("has_preview"))
                for work in targets:
                    if work["id"] in bodies:
                        work["preview"] = bodies[work["id"]]
            return {"items": latest, "next_at": self._feed_deadline(ids, self._now())}

    def previews(self, requested, allowed=None, *, portal=False):
        """Only fetch bodies requested by exact pair and still eligible in this viewer's feed."""
        if allowed is not None and not allowed:
            return []
        with self._feed_read():
            latest, _ = self._feed_items(allowed, portal=portal, diagnostics=False)
            eligible = {(w["config_id"], w["id"]): w for w in self._preview_targets(latest) if w["has_preview"]}
            works = [eligible[key] for key in dict.fromkeys(requested) if key in eligible]
            bodies = self._read_previews(works)
            return [{key: w[key] for key in ("config_id", "group_id", "id", "kind", "mime")} | {"preview": bodies[w["id"]]}
                    for w in works if bodies.get(w["id"])]

    def _read_previews(self, works):
        ids = [work["id"] for work in works]
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        return dict(self._db.execute(f"SELECT id,CASE WHEN kind='text' THEN substr(content,1,2000) ELSE content END "
                                     f"FROM gallery_runs WHERE id IN ({marks})", ids))

    def _visible_jobs(self, allowed, *, portal):
        # Group access and the saved roster are independent: even a portal admin
        # sees only selected configs. Pausing the timer does not clear the roster.
        if allowed is not None:
            allowed = {value for value in allowed if type(value) is int and 0 < value < 2**63}
        roster = self._saved_comparison_ids() if portal else None
        return {row['config_id']: row for row in self._db.execute(
            "SELECT config_id,group_id,json_extract(config,'$.name') AS name FROM gallery_jobs")
            if (allowed is None or row['group_id'] in allowed) and (roster is None or row['config_id'] in roster)}

    def portal_config_ids(self, allowed):
        with self._lock:
            return set(self._visible_jobs(allowed, portal=True))

    def _feed_items(self, allowed, *, portal, diagnostics):
        jobs = self._visible_jobs(allowed, portal=portal)
        ids = jobs.keys()
        if not ids:
            return [], ids
        placeholders = ",".join("?" for _ in ids)
        # Rank IDs before projecting metadata, so old prompts and large artwork
        # bodies never cross SQLite/Python just to select twelve recent rows.
        rows = self._db.execute(f"""WITH recent AS (
            SELECT id AS work_id,ROW_NUMBER() OVER(PARTITION BY config_id ORDER BY id DESC) AS position
            FROM gallery_runs WHERE config_id IN ({placeholders}))
            SELECT {METADATA_COLUMNS if diagnostics else FEED_COLUMNS} FROM gallery_runs JOIN recent ON id=recent.work_id WHERE recent.position<=12""", tuple(ids)).fetchall()
        # Old rounds may still carry a prompt inside a participant's frozen config.
        # Read only its display fields, never that config or the round's prompt.
        current = self._db.execute('SELECT id,created_at FROM gallery_rounds ORDER BY id DESC LIMIT 1').fetchone()
        round_items = []
        if current:
            parts = self._db.execute('''SELECT value->>'$.config_id' AS config_id,value->>'$.group_id' AS group_id,
                value->>'$.name' AS name,value->>'$.model' AS model,value->>'$.work_id' AS work_id,value->>'$.status' AS status,
                coalesce(value->>'$.reasoning_effort',value->>'$.config.reasoning_effort','default') AS reasoning_effort
                FROM gallery_rounds,json_each(items) WHERE gallery_rounds.id=?''', (current['id'],))
            round_items = [dict(item) for item in parts if item['config_id'] in jobs and jobs[item['config_id']]['group_id'] == item['group_id']]
        by_work = {item["work_id"]: item for item in round_items if item["work_id"] is not None}
        candidates, seen = [], set()
        for row in rows:
            if jobs[row["config_id"]]["group_id"] != row["group_id"]:
                continue
            shared = by_work.get(row["id"], {}) if current and row["round_id"] == current["id"] else {}
            if shared.get("config_id") != row["config_id"]:
                shared = {}
            item = {"group_id": row["group_id"], "config_id": row["config_id"], "name": shared.get("name", jobs[row["config_id"]]["name"]),
                    "model": row["model"], "reasoning_effort": row["reasoning_effort"], "status": row["status"],
                    "created_at": row["created_at"], "round_id": row["round_id"], "work": self._metadata(row)}
            if shared.get("status") == "interrupted" and row["error"] == INTERRUPTED:
                item["status"] = "interrupted"
            candidates.append(item)
            seen.add(row["id"])
        for item in round_items:
            if item.get("work_id") in seen or item["status"] == "success":
                continue
            candidates.append({"group_id": item["group_id"], "config_id": item["config_id"], "name": item["name"], "model": item["model"],
                               "reasoning_effort": item["reasoning_effort"], "status": item["status"],
                               "created_at": current["created_at"], "round_id": current["id"]})
        candidates.sort(key=lambda item: (item["created_at"], "work" not in item, item.get("work", {}).get("id", 0), item["config_id"]), reverse=True)
        latest, history_by_config, latest_model, participants = [], {}, {}, set()
        for item in candidates:
            gid = item["config_id"]
            if gid in participants:
                bucket = history_by_config.setdefault(gid, [])
                work = item.get("work")
                if len(bucket) < 4 and isinstance(work, dict) and work.get("model") == latest_model[gid]:
                    bucket.append(work)
            else:
                latest.append(item)
                latest_model[gid] = item.get("model")
                participants.add(gid)
        for item in latest:
            item["history"] = history_by_config.get(item["config_id"], [])
        return latest, ids

    @staticmethod
    def _preview_targets(latest):
        # Allocate the same per-feed budget in every mode: newest works first,
        # then still-visible history. No body is read to establish eligibility.
        budget = MAX_PREVIEW_BYTES
        targets = [item["work"] for item in latest if "work" in item]
        targets.extend(w for item in latest for w in item["history"])
        for work in targets:
            # SQLite substr counts characters; four bytes per codepoint bounds
            # the existing 2000-character text preview without loading it yet.
            size = min(work["content_bytes"], 8000) if work["kind"] == "text" else work["content_bytes"]
            work["has_preview"] = (work["status"] == "success" and work["kind"] in {"html", "text", "image"}
                                   and 0 < size <= min(128 * 1024, budget))
            if work["has_preview"]:
                budget -= size
        return targets

    def _feed_deadline(self, ids, now):
        if not ids or self.store.get_setting("modules", {}).get("benchmark") is not True:
            return None
        # Setup hashes / conflict checks need the frozen scheduling fields, not
        # creative prompts. At most MAX_CONFIGS rows, shared among both checks.
        rows = self._db.execute("SELECT config_id,group_id,next_at,requires_test,json_remove(config,'$.prompt') AS config "
                                "FROM gallery_jobs ORDER BY config_id").fetchall()
        shared = self._db.execute("SELECT json_extract(config,'$.config_ids') AS members,json_extract(config,'$.enabled') AS enabled,"
                                  "next_at FROM gallery_comparison WHERE id=1").fetchone()
        members = set(json.loads(shared['members'])) if shared else set()
        conflicts = self._conflicts(rows)
        deadlines = []
        if (shared and shared['enabled'] and (ids & members) and shared['next_at'] > now.timestamp()
                and not members.intersection(conflicts) and not any(self._needs_test(row, json.loads(row['config']))
                                                                    for row in rows if row['config_id'] in members)):
            deadlines.append(shared['next_at'])
        deadlines.extend(row['next_at'] for row in rows
                         if row['config_id'] in ids and row['config_id'] not in members and row['config_id'] not in conflicts
                         and row['next_at'] > now.timestamp() and (cfg := json.loads(row['config']))['enabled'] and not self._needs_test(row, cfg))
        return datetime.fromtimestamp(min(deadlines), timezone.utc).isoformat() if deadlines else None

    def _record_stat(self, config_id, now, status):
        second = int(now.timestamp())
        bucket, offset = second // 60 * 60, str(second % 60)
        previous = self._db.execute("SELECT counts FROM gallery_stats WHERE config_id=? AND bucket=?", (config_id, bucket)).fetchone()
        counts = json.loads(previous[0]) if previous else {}
        pair = counts.setdefault(offset, [0, 0])
        pair[0 if status == "success" else 1] += 1
        self._db.execute("INSERT INTO gallery_stats(config_id,bucket,counts) VALUES (?,?,?) ON CONFLICT(config_id,bucket) DO UPDATE SET counts=excluded.counts",
                         (config_id, bucket, json.dumps(counts, separators=(",", ":"))))

    def _prune_round_refs(self):
        for row in self._db.execute("SELECT id,items FROM gallery_rounds").fetchall():
            items = json.loads(row["items"])
            work_ids = [item["work_id"] for item in items if item.get("work_id") is not None]
            if not work_ids:
                continue
            marks = ",".join("?" for _ in work_ids)
            existing = {r[0] for r in self._db.execute(f"SELECT id FROM gallery_runs WHERE id IN ({marks})", work_ids)}
            changed = False
            for item in items:
                work_id = item.get("work_id")
                if work_id is not None and work_id not in existing:
                    item.pop("work_id", None)
                    changed = True
            if changed:
                self._db.execute("UPDATE gallery_rounds SET items=? WHERE id=?", (json.dumps(items), row["id"]))

    def _prune(self, now):
        self._db.execute("DELETE FROM gallery_stats WHERE bucket<?", ((int(now.timestamp()) - 24 * 3600) // 60 * 60,))
        # Keep at most MAX_WORKS_PER_MODEL successful artworks per model across all configs
        # (manual, scheduled, and comparison rounds share the limit; failed and running runs do not count).
        self._db.execute(
            "DELETE FROM gallery_runs WHERE id IN ("
            "SELECT id FROM (SELECT id, ROW_NUMBER() OVER(PARTITION BY model ORDER BY id DESC) AS position "
            "FROM gallery_runs WHERE status='success') WHERE position>?)",
            (MAX_WORKS_PER_MODEL,),
        )
        latest_round = self._db.execute("SELECT COALESCE(MAX(id),0) FROM gallery_rounds").fetchone()[0]
        for row in self._db.execute("SELECT config_id FROM gallery_jobs").fetchall():
            protected = self._db.execute("SELECT COUNT(*) FROM gallery_runs WHERE config_id=? AND (status='running' OR round_id=?)", (row[0], latest_round)).fetchone()[0]
            remaining = max(0, MAX_WORKS_PER_CONFIG - protected)
            self._db.execute("DELETE FROM gallery_runs WHERE config_id=? AND status!='running' AND COALESCE(round_id,-1)!=? AND id NOT IN (SELECT id FROM gallery_runs WHERE config_id=? AND status!='running' AND COALESCE(round_id,-1)!=? ORDER BY id DESC LIMIT ?)",
                             (row[0], latest_round, row[0], latest_round, remaining))
        used = self._db.execute("SELECT COALESCE(SUM(storage_bytes),0) FROM gallery_runs").fetchone()[0]
        if used > MAX_HISTORY_BYTES:
            for row in self._db.execute("SELECT id,storage_bytes FROM gallery_runs WHERE status!='running' AND COALESCE(round_id,-1)!=? ORDER BY id", (latest_round,)).fetchall():
                self._db.execute("DELETE FROM gallery_runs WHERE id=?", (row["id"],))
                used -= row["storage_bytes"]
                if used <= MAX_HISTORY_BYTES:
                    break
        self._prune_round_refs()

    def _finish(self, config_id, work_id, now, *, status, result=None, error=None, diagnostic=None, summary=None, hint=None, latency_ms=0):
        row = self._db.execute("SELECT * FROM gallery_runs WHERE id=? AND config_id=? AND status='running'", (work_id, config_id)).fetchone()
        if row is None:
            return
        result = result or {}
        content = result.get("content")
        body_bytes = len(content.encode("utf-8")) if content else 0
        size = len(row["prompt"].encode("utf-8")) + body_bytes
        record = _encode_diagnostic(diagnostic, summary, hint) if status == "failed" else None
        self._db.execute("UPDATE gallery_runs SET status=?,kind=?,mime=?,content=?,error=?,diagnostic=?,finished_at=?,latency_ms=?,storage_bytes=?,body_bytes=?,title=? WHERE id=? AND status='running'",
                         (status, result.get("kind"), result.get("mime"), content, error, record, now.isoformat(), latency_ms, size, body_bytes, result.get("title") or row["title"], work_id))
        self._record_stat(config_id, now, status)
        job = self._job(config_id)
        cfg = json.loads(job["config"])
        next_at = job["next_at"]
        if next_at <= now.timestamp():
            next_at = (now + timedelta(minutes=cfg["interval_minutes"])).timestamp()
        self._db.execute("UPDATE gallery_jobs SET running_id=NULL,last_error=?,next_at=? WHERE config_id=? AND running_id=?", (error, next_at, config_id, work_id))
        self._prune(now)

    def _begin_work(self, config_id, cfg, now, round_id=None):
        self._prune(now)
        title = cfg["name"] + " · 作品"
        cur = self._db.execute("INSERT INTO gallery_runs(config_id,group_id,round_id,title,model,reasoning_effort,prompt,created_at,status,storage_bytes,body_bytes) VALUES (?,?,?,?,?,?,?,?,'running',?,0)",
                               (config_id, self._job(config_id)["group_id"], round_id, title, cfg["model"], cfg.get("reasoning_effort", "default"), cfg["prompt"], now.isoformat(), len(cfg["prompt"].encode("utf-8"))))
        work_id = cur.lastrowid
        self._db.execute("UPDATE gallery_runs SET title=? WHERE id=?", (f"{title} #{work_id}", work_id))
        self._db.execute("UPDATE gallery_jobs SET running_id=?,last_error=NULL,next_at=? WHERE config_id=?", (work_id, (now + timedelta(minutes=cfg["interval_minutes"])).timestamp(), config_id))
        self._prune(now)
        return work_id

    async def start_test(self, group_id, data, prompt=None):
        async with self._start_lock:
            if self._closed:
                raise GalleryError("生成服务正在停止", 503)
            group_id = _id(group_id)
            with self._lock:
                cfg = self._config(group_id, data)
                self._ready(cfg)
                if (self._tasks or self._db.execute("SELECT 1 FROM gallery_runs WHERE status='running'").fetchone()
                        or self._db.execute("SELECT 1 FROM gallery_rounds WHERE status='running'").fetchone()):
                    raise GalleryError("已有生成任务，请等待结束后再测试", 409)
                shared = self._comparison_schedule()
                text = prompt.strip() if prompt is not None else (shared["prompt"] if shared else DEFAULT_PROMPT)
                if not text:
                    raise GalleryError("测试提示词不能为空")
                setup = self._test_setup(group_id, cfg)
                info = {"id": uuid4().hex, "status": "running", "prompt": text, "model": cfg["model"],
                        "reasoning_effort": cfg["reasoning_effort"], "qualified": False}
                self._test = info
                self._test_site = self._site()
                job = cfg | {"group_id": group_id, "prompt": text}
            task = asyncio.create_task(self._generate_test(info, setup, self._test_site, job))
            self._tasks["test"] = task
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            return {"id": info["id"], "status": "running"}

    @property
    def testing(self):
        return "test" in self._tasks

    def test_result(self, test_id):
        if self._test is None or self._test["id"] != test_id or self._test_site != self._site():
            raise GalleryError("测试结果已失效或不存在", 404)
        return dict(self._test)

    @staticmethod
    def _validate_result(result):
        if (not isinstance(result, dict) or result.get("kind") not in {"html", "text", "image"}
                or not isinstance(result.get("content"), str) or not result["content"].strip()
                or len(result["content"].encode("utf-8")) > CONTENT_LIMITS[result["kind"]]
                or (result.get("mime") is not None and (not isinstance(result["mime"], str) or len(result["mime"]) > 100))):
            raise ValueError("Invalid generated artwork")

    async def _generate_test(self, info, setup, site, job):
        started = time.monotonic()
        try:
            if self._site() != site:
                raise GalleryError("连接已变更，本次未调用模型", 409)
            result = await self.generate(dict(job))
            if self._site() != site:
                info.update(status='failed', error='连接已变更，未采用本次测试结果')
                return
            self._validate_result(result)
            qualified = result['kind'] in {'html', 'image'}
            if qualified:
                with self._lock, self._db:
                    self._db.execute("INSERT OR REPLACE INTO gallery_test_passes(setup,tested_at) VALUES (?,?)",
                                     (setup, self._now().isoformat()))
                    # Bound abandoned draft proofs while retaining those for saved configurations.
                    saved = [self._test_setup(row['group_id'], json.loads(row['config']))
                             for row in self._db.execute("SELECT group_id,config FROM gallery_jobs")]
                    marks = ','.join('?' for _ in saved)
                    self._db.execute(f"DELETE FROM gallery_test_passes WHERE setup NOT IN ({marks}) AND setup NOT IN "
                                     "(SELECT setup FROM gallery_test_passes ORDER BY tested_at DESC,rowid DESC LIMIT 256)", saved)
            info.update(status='success', qualified=qualified, **{key: result.get(key) for key in ('kind', 'content', 'mime')})
        except asyncio.CancelledError:
            info.update(status='failed', error=INTERRUPTED)
            raise
        except Exception as exc:
            info.update(status='failed', error=public_generation_error(exc) or FAILED,
                        diagnostic=public_generation_detail(exc), summary=public_generation_summary(exc))
            if isinstance(exc, UnsupportedReasoningEffort) and exc.allowed:
                info['effort_hint'] = _effort_hint({'levels': exc.allowed, 'key_id': job['key_id'], 'api_format': job['api_format']})
        finally:
            info['latency_ms'] = max(0, round((time.monotonic() - started) * 1000))
            self._tasks.pop('test', None)

    async def start(self, config_id, now=None, *, scheduled=False):
        async with self._start_lock:
            if self._closed:
                raise GalleryError("生成服务正在停止", 503)
            config_id, now = _id(config_id), self._now(now)
            with self._lock, self._db:
                shared = self._comparison_schedule()
                if shared and config_id in shared["config_ids"]:
                    raise GalleryError("该分组参与共享 Prompt 对比，请从对比面板生成整轮作品", 409)
                row = self._job(config_id)
                # Every run uses the converted setup; a legacy config that now equals a sibling is not sent.
                cfg = effective_config(json.loads(row["config"])) | {"prompt": shared["prompt"] if shared else DEFAULT_PROMPT}
                self._ready(cfg)
                conflicts = self._conflicts()
                if config_id in conflicts:
                    raise GalleryError(CONFLICT.format(others=self._ids(conflicts[config_id])), 409)
                if scheduled and self._needs_test(row, cfg):
                    self._require_test(config_id)
                if self._tasks or self._db.execute("SELECT 1 FROM gallery_runs WHERE status='running' LIMIT 1").fetchone():
                    raise GalleryError("已有作品正在生成，请稍后再试", 409)
                work_id = self._begin_work(config_id, cfg, now)
            task = asyncio.create_task(self._generate(config_id, work_id, cfg | {"config_id": config_id, "group_id": row["group_id"], "work_id": work_id}))
            self._tasks[config_id] = task
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            return {key: value for key, value in self.work(config_id, work_id).items() if key not in {"content", "prompt"}}

    async def _generate(self, config_id, work_id, job):
        started = time.monotonic()
        try:
            result = await self.generate(dict(job))
            self._validate_result(result)
            title = result.get("title")
            if not isinstance(title, str) or not title.strip() or len(title) > 100 or any(ord(char) < 32 for char in title):
                title = None
            latency = result.get("latency_ms")
            if type(latency) is not int or not 0 <= latency <= 24 * 3600 * 1000:
                latency = max(0, round((time.monotonic() - started) * 1000))
            result = {key: result.get(key) for key in ("kind", "content", "mime")} | {"title": title}
            with self._lock, self._db:
                self._finish(config_id, work_id, self._now(), status="success", result=result, latency_ms=latency)
        except asyncio.CancelledError:
            with self._lock, self._db:
                self._finish(config_id, work_id, self._now(), status="failed", error=INTERRUPTED, latency_ms=max(0, round((time.monotonic() - started) * 1000)))
            raise
        except Exception as exc:
            with self._lock, self._db:
                error = public_generation_error(exc) or FAILED
                # Use only the request snapshot, never the mutable configuration joined by the log.
                hint = ({'levels': exc.allowed, 'key_id': job['key_id'], 'api_format': job['api_format']}
                        if isinstance(exc, UnsupportedReasoningEffort) and exc.allowed else None)
                self._finish(config_id, work_id, self._now(), status="failed", error=error, diagnostic=public_generation_detail(exc),
                             summary=public_generation_summary(exc), hint=hint, latency_ms=max(0, round((time.monotonic() - started) * 1000)))
        finally:
            self._tasks.pop(config_id, None)

    def _saved_comparison_ids(self):
        row = self._db.execute("SELECT json_extract(config,'$.config_ids') FROM gallery_comparison WHERE id=1").fetchone()
        return set(json.loads(row[0])) if row else None

    def _comparison_members(self):
        return self._saved_comparison_ids() or set()

    def _comparison_schedule(self):
        row = self._db.execute("SELECT * FROM gallery_comparison WHERE id=1").fetchone()
        return json.loads(row["config"]) | {"next_at": row["next_at"]} if row else None

    @staticmethod
    def _comparison_fields(config_id, shared, blocked_round=False):
        member = bool(shared and config_id in shared["config_ids"])
        enabled = bool(member and shared["enabled"])
        # A round that will be refused has no upcoming run to show, like a blocked config.
        return {"comparison_member": member, "comparison_enabled": enabled,
                "comparison_next_at": datetime.fromtimestamp(shared["next_at"], timezone.utc).isoformat() if enabled and not blocked_round else None}

    @staticmethod
    def _blocked_members(shared, conflicts):
        """Members of a saved round whose converted legacy ``none`` setup equals a sibling's."""
        return [config_id for config_id in shared["config_ids"] if config_id in conflicts] if shared else []

    def configure_comparison(self, data):
        if self._closed:
            raise GalleryError("生成服务正在停止", 503)
        if not isinstance(data, dict) or set(data) - {"config_ids", "prompt", "enabled", "interval_minutes"}:
            raise GalleryError("共享 Prompt 配置包含不支持的字段")
        now = self._now()
        with self._lock, self._db:
            self._check_comparison_editable()
            previous = self._db.execute("SELECT config FROM gallery_comparison WHERE id=1").fetchone()
            cfg = {"config_ids": [], "prompt": DEFAULT_PROMPT, "enabled": False, "interval_minutes": 30} | (json.loads(previous[0]) if previous else {}) | data
            ids = cfg["config_ids"]
            if not isinstance(ids, list) or not 2 <= len(ids) <= MAX_CONFIGS:
                raise GalleryError("请选择 2 至 32 个生成配置")
            for config_id in ids:
                _id(config_id)
            if len(set(ids)) != len(ids):
                raise GalleryError("对比配置不能重复")
            if not isinstance(cfg["prompt"], str) or not cfg["prompt"].strip() or len(cfg["prompt"]) > 8000:
                raise GalleryError("共享 Prompt 应为 1 至 8000 个字符")
            cfg["prompt"] = cfg["prompt"].strip()
            if type(cfg["enabled"]) is not bool or type(cfg["interval_minutes"]) is not int or not 5 <= cfg["interval_minutes"] <= 1440:
                raise GalleryError("自动生成开关或间隔无效")
            # A round containing a blocked legacy config is never requested, on a timer or by hand.
            conflicts = self._conflicts()
            previous_ids = set(json.loads(previous[0])["config_ids"]) if previous else set()
            for config_id in ids:
                job = self._job(config_id)
                group_cfg = json.loads(job["config"])
                if cfg["enabled"]:
                    self._ready(group_cfg)
                    if config_id in conflicts:
                        raise GalleryError(ROUND_CONFLICT.format(config=f"#{config_id}"), 409)
                if (cfg["enabled"] or config_id not in previous_ids) and self._needs_test(job, group_cfg):
                    self._require_test(config_id)
            self._db.execute("INSERT INTO gallery_comparison(id,config,next_at) VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET config=excluded.config,next_at=excluded.next_at",
                             (json.dumps(cfg), (now + timedelta(minutes=cfg["interval_minutes"])).timestamp()))
            self._rearm_configs(previous_ids | set(ids), now)
        return self.comparison()

    def pause_comparison(self):
        with self._lock, self._db:
            row = self._db.execute("SELECT config FROM gallery_comparison WHERE id=1").fetchone()
            if row:
                cfg = json.loads(row[0]) | {"enabled": False}
                self._db.execute("UPDATE gallery_comparison SET config=?,next_at=? WHERE id=1", (json.dumps(cfg), (self._now() + timedelta(minutes=cfg["interval_minutes"])).timestamp()))
        return self.comparison()

    def _check_comparison_editable(self):
        if self._stopping_round is not None:
            raise GalleryError("正在终止同题对比，请等待本轮结束后再修改", 409)

    def clear_comparison(self):
        with self._lock, self._db:
            self._check_comparison_editable()
            former = self._comparison_members()
            self._db.execute("DELETE FROM gallery_comparison WHERE id=1")
            self._rearm_configs(former, self._now())
        return self.comparison()

    def _rearm_configs(self, config_ids, now):
        for config_id in config_ids:
            row = self._db.execute("SELECT config FROM gallery_jobs WHERE config_id=?", (config_id,)).fetchone()
            if row:
                cfg = json.loads(row[0])
                self._db.execute("UPDATE gallery_jobs SET next_at=? WHERE config_id=?", ((now + timedelta(minutes=cfg["interval_minutes"])).timestamp(), config_id))

    def comparison(self, *, preview_ids=None):
        with self._lock:
            config_row = self._db.execute("SELECT * FROM gallery_comparison WHERE id=1").fetchone()
            round_row = self._db.execute("SELECT * FROM gallery_rounds ORDER BY id DESC LIMIT 1").fetchone()
            config = None
            if config_row:
                cfg = json.loads(config_row["config"])
                # The saved switch stays as it is; a round that will be refused shows no next run.
                blocked = self._blocked_members(cfg, self._conflicts())
                untested = self._untested_members(cfg)
                config = cfg | {"next_at": datetime.fromtimestamp(config_row["next_at"], timezone.utc).isoformat() if cfg["enabled"] and not (blocked or untested) else None,
                                "running": bool(round_row and round_row["status"] == "running"), "conflicts": blocked, "untested": untested}
            current = None
            if round_row:
                current = {key: round_row[key] for key in ("id", "prompt", "status", "created_at", "finished_at")}
                current["items"], preview_bytes = [], 0
                for item in json.loads(round_row["items"]):
                    public = {key: item[key] for key in ("config_id", "group_id", "name", "model", "status")}
                    public["reasoning_effort"] = item.get("reasoning_effort", item.get("config", {}).get("reasoning_effort", "default"))
                    # Keep the frozen roster for projection of partial round status and
                    # finish time, but never spend a viewer's budget on hidden works.
                    current["items"].append(public)
                    if preview_ids is not None and item["config_id"] not in preview_ids:
                        continue
                    work_id = item.get("work_id")
                    work = self._db.execute(f"SELECT {PREVIEW_COLUMNS} FROM gallery_runs WHERE id=? AND config_id=? AND round_id=?", (work_id, item["config_id"], round_row["id"])).fetchone() if work_id is not None else None
                    if work:
                        public["work"] = self._metadata(work)
                        content = work["content"]
                        if work["status"] == "success" and content:
                            preview = content[:2000] if work["kind"] == "text" else content
                            length = len(preview.encode("utf-8"))
                            if length <= 128 * 1024 and preview_bytes + length <= MAX_PREVIEW_BYTES:
                                public["work"]["preview"] = preview
                                preview_bytes += length
            return {"config": config, "round": current}

    async def start_comparison(self, now=None):
        async with self._start_lock:
            if self._closed:
                raise GalleryError("生成服务正在停止", 503)
            now = self._now(now)
            with self._lock, self._db:
                row = self._db.execute("SELECT * FROM gallery_comparison WHERE id=1").fetchone()
                if row is None:
                    raise GalleryError("请先保存共享 Prompt 与对比分组", 404)
                if self._tasks or self._db.execute("SELECT 1 FROM gallery_runs WHERE status='running'").fetchone() or self._db.execute("SELECT 1 FROM gallery_rounds WHERE status='running'").fetchone():
                    raise GalleryError("已有作品或对比轮次正在生成，请稍后再试", 409)
                cfg, items = json.loads(row["config"]), []
                conflicts = self._conflicts()
                for config_id in cfg["config_ids"]:
                    job = self._job(config_id)
                    if config_id in conflicts:
                        raise GalleryError(ROUND_CONFLICT.format(config=f"#{config_id}"), 409)
                    snapshot = effective_config(json.loads(job["config"]))
                    self._ready(snapshot)
                    if self._needs_test(job, snapshot):
                        self._require_test(config_id)
                    snapshot.pop("prompt", None)
                    items.append({"config_id": config_id, "group_id": job["group_id"], "name": snapshot["name"], "model": snapshot["model"], "reasoning_effort": snapshot.get("reasoning_effort", "default"), "status": "queued", "config": snapshot})
                self._db.execute("DELETE FROM gallery_rounds")
                cur = self._db.execute("INSERT INTO gallery_rounds(prompt,items,status,created_at) VALUES (?,?,'running',?)", (cfg["prompt"], json.dumps(items), now.isoformat()))
                round_id = cur.lastrowid
                self._db.execute("UPDATE gallery_comparison SET next_at=? WHERE id=1", ((now + timedelta(minutes=cfg["interval_minutes"])).timestamp(),))
                self._rearm_configs(cfg["config_ids"], now)
            task = asyncio.create_task(self._generate_comparison(round_id))
            self._tasks["comparison"] = task
            # Runs even when a stop arrives before the worker's first instruction or
            # its HTTP caller disconnects; the worker slot is released only after cleanup.
            task.add_done_callback(lambda done: self._comparison_done(round_id, done))
            return self.comparison()

    def _comparison_done(self, round_id, task):
        if not task.cancelled():
            task.exception()
        with self._lock, self._db:
            self._settle_comparison(self._now(), round_id)
        if self._tasks.get("comparison") is task:
            self._tasks.pop("comparison")
            self._stopping_round = None

    async def stop_comparison(self, round_id):
        round_id = _id(round_id)
        async with self._start_lock:
            with self._lock, self._db:
                row = self._db.execute("SELECT status FROM gallery_rounds WHERE id=?", (round_id,)).fetchone()
                if row is None:
                    raise GalleryError("该轮次已不存在，请刷新后查看当前轮次", 409)
                if row["status"] != "running":
                    return self.comparison()  # A repeated stop must not change any deadlines.
                task = self._tasks["comparison"]  # The only worker for this durable running round.
                if self._stopping_round != round_id:
                    # Settle the in-flight intent before signalling cancellation: even a
                    # generator that absorbs CancelledError cannot commit its late result.
                    for work in self._db.execute("SELECT config_id,id FROM gallery_runs WHERE round_id=? AND status='running'", (round_id,)).fetchall():
                        self._finish(work["config_id"], work["id"], self._now(), status="failed", error=INTERRUPTED)
                    self._stopping_round = round_id
                    task.cancel()
        # Never hold either lock across third-party generator cleanup. Cancelling this
        # waiter must not send another cancellation into the worker's cleanup block.
        await asyncio.shield(asyncio.gather(task, return_exceptions=True))
        current = self.comparison()
        if not current["round"] or current["round"]["id"] != round_id:
            raise GalleryError("该轮次已不存在，请刷新后查看当前轮次", 409)
        if current["round"]["status"] == "running":
            raise GalleryError("本轮尚未完成清理，请刷新后查看状态", 503)
        return current

    @staticmethod
    def round_status(items):
        states = {item["status"] for item in items}
        if "interrupted" in states:
            return "interrupted"
        if states & {"queued", "running"}:
            return "running"
        if len(states) == 1:
            return states.pop()
        return "partial"

    def _settle_comparison(self, now, round_id=None):
        # At startup/shutdown there can only be one running round. Task callbacks
        # always pass their own id and never settle another worker's intent.
        row = self._db.execute("SELECT * FROM gallery_rounds WHERE status='running' AND id=COALESCE(?,id)", (round_id,)).fetchone()
        if row is None:
            return
        items = json.loads(row["items"])
        for item in items:
            work_id = item.get("work_id")
            work = self._db.execute("SELECT * FROM gallery_runs WHERE id=? AND config_id=? AND round_id=?", (work_id, item["config_id"], row["id"])).fetchone() if work_id is not None else None
            if work and work["status"] == "running":
                self._finish(item["config_id"], work["id"], now, status="failed", error=INTERRUPTED)
                item["status"] = "interrupted"
            elif work and work["status"] != "running":
                item["status"] = "interrupted" if work["error"] == INTERRUPTED else work["status"]
            else:
                if work_id is not None:
                    item.pop("work_id", None)
                if item["status"] in {"queued", "running"}:
                    item["status"] = "interrupted"
        status = self.round_status(items)
        self._db.execute("UPDATE gallery_rounds SET items=?,status=?,finished_at=? WHERE id=?", (json.dumps(items), status, None if status == "running" else now.isoformat(), row["id"]))
        if status != "running":
            self._rearm_configs([item["config_id"] for item in items], now)
            cfg = self._db.execute("SELECT * FROM gallery_comparison WHERE id=1").fetchone()
            if cfg and (cfg["next_at"] <= now.timestamp() or status == "interrupted"):
                minutes = json.loads(cfg["config"])["interval_minutes"]
                self._db.execute("UPDATE gallery_comparison SET next_at=? WHERE id=1", ((now + timedelta(minutes=minutes)).timestamp(),))

    async def _generate_comparison(self, round_id):
        with self._lock:
            row = self._db.execute("SELECT items FROM gallery_rounds WHERE id=?", (round_id,)).fetchone()
        for index in range(len(json.loads(row[0]))):
            with self._lock, self._db:
                row = self._db.execute("SELECT * FROM gallery_rounds WHERE id=? AND status='running'", (round_id,)).fetchone()
                if row is None or self._closed or self._stopping_round == round_id:
                    break
                items = json.loads(row["items"])
                item = items[index]
                cfg = item["config"] | {"prompt": row["prompt"]}
                work_id = self._begin_work(item["config_id"], cfg, self._now(), round_id)
                item.update(status="running", work_id=work_id)
                self._db.execute("UPDATE gallery_rounds SET items=? WHERE id=?", (json.dumps(items), round_id))
            await self._generate(item["config_id"], work_id, cfg | {"config_id": item["config_id"], "group_id": item["group_id"], "work_id": work_id, "round_id": round_id})
            with self._lock, self._db:
                if self._stopping_round == round_id:
                    break
                current_row = self._db.execute("SELECT items FROM gallery_rounds WHERE id=? AND status='running'", (round_id,)).fetchone()
                if current_row is None:
                    break
                items = json.loads(current_row["items"])
                item = items[index]
                work = self._db.execute("SELECT status,error FROM gallery_runs WHERE id=?", (work_id,)).fetchone()
                item["status"] = "interrupted" if work and work["error"] == INTERRUPTED else work["status"] if work else "failed"
                self._db.execute("UPDATE gallery_rounds SET items=? WHERE id=? AND status='running'", (json.dumps(items), round_id))

    async def tick(self, now=None):
        now = self._now(now)
        if self._closed or self._tasks:
            return
        module = self.store.get_setting("modules", {}).get("benchmark") is True
        with self._lock, self._db:
            members = self._comparison_members()
            conflicts = self._conflicts()
            shared_due = False
            shared = self._db.execute("SELECT * FROM gallery_comparison WHERE id=1").fetchone()
            if shared and shared["next_at"] <= now.timestamp():
                cfg = json.loads(shared["config"])
                shared_minutes = cfg["interval_minutes"]
                shared_due = (module and cfg["enabled"] and not self._untested_members(cfg)
                              and now.timestamp() - shared["next_at"] < cfg["interval_minutes"] * 60)
                if not shared_due:
                    self._db.execute("UPDATE gallery_comparison SET next_at=? WHERE id=1", ((now + timedelta(minutes=cfg["interval_minutes"])).timestamp(),))
            rows = self._db.execute("SELECT * FROM gallery_jobs WHERE next_at<=? ORDER BY next_at,config_id", (now.timestamp(),)).fetchall()
            due = []
            for row in rows:
                cfg = effective_config(json.loads(row["config"]))
                # A blocked legacy config is re-armed like a comparison member and never started.
                if (row["config_id"] in members or row["config_id"] in conflicts or not module or not cfg["enabled"]
                        or self._needs_test(row, cfg) or now.timestamp() - row["next_at"] >= cfg["interval_minutes"] * 60):
                    self._db.execute("UPDATE gallery_jobs SET next_at=? WHERE config_id=?", ((now + timedelta(minutes=cfg["interval_minutes"])).timestamp(), row["config_id"]))
                elif cfg["enabled"]:
                    due.append(row["config_id"])
            self._prune(now)
        if shared_due:
            try:
                await self.start_comparison(now=now)
            except GalleryError:
                with self._lock, self._db:
                    self._db.execute("UPDATE gallery_comparison SET next_at=? WHERE id=1", ((now + timedelta(minutes=shared_minutes)).timestamp(),))
            return
        if due:
            try:
                await self.start(due[0], now=now, scheduled=True)
            except GalleryError:
                pass

    async def run(self):
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception:
                # No failed scheduler tick is turned into an immediate paid retry.
                self.store.audit("gallery.scheduler", "gallery", "error", "生成调度暂时失败")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except TimeoutError:
                pass

    async def close(self):
        self._closed = True
        self._stop.set()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # A newly created task can be cancelled before its coroutine enters.
        with self._lock, self._db:
            for row in self._db.execute("SELECT id,config_id FROM gallery_runs WHERE status='running'").fetchall():
                self._finish(row["config_id"], row["id"], self._now(), status="failed", error=INTERRUPTED)
            self._settle_comparison(self._now())
        self._tasks.clear()

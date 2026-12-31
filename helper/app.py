import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
from decimal import Decimal
from email.errors import HeaderParseError
from email.headerregistry import Address
from functools import cache
import hmac
import hashlib
import ipaddress
import json
import re
from pathlib import Path
import secrets
import time
from time import perf_counter
from types import SimpleNamespace
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response, Path as ApiPath
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from . import assets
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import __version__
from .audit_api import install_audit_api
from .automation import (CLAIM_TTL_DAYS, ECONOMICAL_MIN_TOKENS, ClaimError, pick_economical_winner,
                         reward_amount_text, rule_economical_enabled, unit_price_per_million, unit_price_text)
from .balance_marks import BalanceFlagDismiss, WalletDirectory, project_user, project_users
from .benchmark import run_benchmark
from .config import Config
from .credentials import CredentialVault, SMTP_SETTING
from .cost_items import CostEdit, CostSettings, SchedulePreview, SkipPeriod
from .operations import CashbookError
from .engine import Engine, eligible_user, reminder_mail
from .fingerprints import Fingerprints, install_fingerprints
from .gallery import Gallery, GalleryError
from .gallery_api import install_gallery_api
from .gallery_generation import LEGACY_OUTPUT_TOKENS, GenerationFailure, generate_artwork
from .group_costs import GroupCosts
from .group_ops import install_group_ops
from .guide_images import GuideImages
from .key_guides import install_key_guide_api
from .onboarding import guide_options, handbook_scope, install_onboarding_api, read_handbook, revision as handbook_revision
from .mailer import MailConfigurationError, Mailer, PROBLEM_TEXT, SEND_FAILED
from .model_catalog import (MAX_GROUPS, ModelCatalog, catalog_entry, effort_options, model_profile,
                            official_missing_fields, prune_custom_with_official)
from .model_latency import ModelLatency, install_model_latency
from .native_proxy import NativeProxy, is_document_request
from .native_api import install_native_api
from .operations_api import install_operations_api
from .polls import install_polls
from .pricing_catalog import CustomPrices, PriceCatalog, PriceComparison, admin_models, console_analytics
from .email_templates import builtin_templates, resolve_template, set_builtin, template_color
from .schemas import (AUTOMATION_FIELDS, Appearance, Automation, Benchmark, BenchmarkSelection, Connection, Email,
                      EmailTemplate, ModelSyncRequest, Modules, MonthlyRewardClaim, PriceBasis, PricingSettings,
                      ReminderTest, Rule, Schedule, Session, SmtpPassword, Toggle, UpdatePolicy, UserStatus)
from .store import Store
from .subscription_exchange import install_subscription_exchange
from .upstream import Upstream, UpstreamError, USER_BREAKDOWN_LIMIT, localized_group_name, safe_locale

BASELINE = json.loads((Path(__file__).resolve().parent.parent / "docs/upstream-baseline.json").read_text())["reviewed_commit"]
STATIC = Path(__file__).parent / "static"
MODULE_NAMES = {"benchmark": "智商检测", "pricing": "模型价格统计", "ranking": "用户用量排名", "catalog": "可用模型",
                "operations": "站点收支公开", "guide": "使用前必读", "polls": "公告投票"}
ACCOUNT_FIELDS = {"id", "name", "platform", "type", "status", "schedulable", "group_ids"}
USER_FIELDS = {"id", "username", "email", "role", "status", "last_used_at", "last_active_at", "created_at"}
HELPER_API_ROOTS = {"status", "appearance", "connection", "accounts", "schedules", "users", "rules", "reminder-marks", "mail-history", "mail-summaries", "email-templates", "modules", "audit", "groups",
                    "automations", "settlements", "analytics", "benchmark", "gallery", "portal", "compatibility", "menu-settings", "smtp-settings", "pricing-settings", "pricing-models", "price-comparison", "operations", "guide",
                    "polls", "group-costs", "group-ops", "subscription-exchange"}
ADMIN_SESSION_COOKIE = "helper_admin_session"
ADMIN_SESSION_TTL = 7 * 24 * 3600
_REAL_WALL_TIME = time.time


def mask_identity(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    local, at, domain = value.rpartition("@")
    if not at:
        local, domain = value, ""
    elif len(domain) > 253 or "." not in domain or any(c.isspace() or not c.isprintable() for c in domain):
        return "***"
    prefix = local[:2] if len(local) > 2 else local[:1]
    masked = prefix + "***" if all(c.isprintable() and not c.isspace() for c in prefix) else "***"
    if masked == local:
        masked = "***"
    # For an all-star mailbox, adding stars can still leave the entire address as a suffix.
    if at and local and masked.endswith(local):
        return "***"
    return masked + at + domain


def _ranking_label(user, rank, *, is_admin, complete):
    email, username = user.get("email"), user.get("username")
    if is_admin:
        return next((v for v in (email, username) if isinstance(v, str) and v.strip()), f"用户 #{user['id']}")
    # A token leader outside the cost table has no known rank. Never substitute their ID.
    base = f"用户 #{rank}" if rank is not None else "最省用户"
    label = mask_identity(email) or mask_identity(username) or base
    if label.strip().lower() not in complete:
        return label
    # A mask, even the fallback itself, may be another (possibly unlisted) user's full identity.
    domain = label.partition("@")[2]
    if domain and ("***@" + domain).lower() not in complete:
        return "***@" + domain
    label = base
    for suffix in range(2, len(complete) + 2):
        if label not in complete:
            break
        label = f"{base}-{suffix}"
    return label


def _unit_price(item):
    if item["total_tokens"] > 0 and item["actual_cost"] > 0:
        return unit_price_text(item["actual_cost"], item["total_tokens"])
    return None


def _economical_progress(item, winner):
    if item is None:
        return None
    tokens, cost = item["total_tokens"], item["actual_cost"]
    qualified = tokens >= ECONOMICAL_MIN_TOKENS and cost > 0
    is_leader = winner is not None and winner[2] == item["user_id"]
    gap = None
    if qualified and winner and not is_leader:
        # Subtract before rounding, especially when the displayed prices are equal.
        difference = unit_price_per_million(cost, tokens) - unit_price_per_million(winner[0], winner[1])
        gap = f"{difference:.6f}"
    return {"total_tokens": tokens, "actual_cost": cost, "unit_price": _unit_price(item),
            "qualified": qualified, "is_leader": is_leader, "gap_to_leader": gap}


def _session_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _wall_time() -> float:
    return float(getattr(time, "time", _REAL_WALL_TIME)())


def _is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"

# sub2api's custom sidebar items take inline SVG, not URLs. Use only our local path/fill assets.
MENU_ICONS = {name: (STATIC / 'feature-icons' / f'{name}.svg').read_text(encoding='ascii').strip()
              for name in MODULE_NAMES}


class MenuOrigin(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    public_origin: str = Field(min_length=1, max_length=2048)


def _http_origin(value, *, allow_path=False):
    """Normalize an HTTP origin without accepting URL credentials or hints."""
    if not isinstance(value, str):
        raise ValueError("公开地址必须是完整的 HTTP(S) 根地址")
    value = value.strip()
    if not value:
        raise ValueError("请先填写用户浏览器可访问的公开根地址")
    if ("\\" in value or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError("公开地址不能包含空白或控制字符")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or (not allow_path and parsed.path not in {"", "/"})):
            raise ValueError
        hostname = parsed.hostname.rstrip(".")
        if not hostname or "%" in hostname:
            raise ValueError
        try:
            address = ipaddress.ip_address(hostname)
            hostname = "[" + address.compressed + "]" if address.version == 6 else address.compressed
        except ValueError:
            if re.fullmatch(r"(?:0[xX][0-9a-fA-F]+|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|[0-9]+))*", hostname):
                raise ValueError
            hostname = hostname.encode("idna").decode("ascii").lower()
            if len(hostname) > 253 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in hostname.split(".")):
                raise ValueError
        port = parsed.port
        if port is not None and port not in range(1, 65536):
            raise ValueError
        suffix = f":{port}" if port is not None and port != (443 if parsed.scheme == "https" else 80) else ""
        return f"{parsed.scheme}://{hostname}{suffix}"
    except (ValueError, UnicodeError):
        raise ValueError("请填写不含路径、凭据、参数的完整 HTTP(S) 根地址") from None


def _internal_origin(origin):
    hostname = urlsplit(origin).hostname
    try:
        return not ipaddress.ip_address(hostname).is_global
    except ValueError:
        return ("." not in hostname or hostname.endswith((".localhost", ".local", ".localdomain", ".internal", ".svc", ".cluster.local", ".lan", ".home.arpa")))


def _default_public_origin(candidate):
    for value, authoritative in ((candidate.sub2api_public_url, True), (candidate.sub2api_url, False)):
        if not value:
            continue
        try:
            origin = _http_origin(value, allow_path=True)
            if authoritative or not _internal_origin(origin):
                return origin
        except ValueError:
            pass
    return ""


def create_app(config=None, upstream=None, store=None, mailer=None, background=True, connector=None, native_proxy=None, price_catalog=None,
               model_catalog=None):
    config = config or Config.from_env()
    environment_public_origin = config.public_url
    store = store or Store(config.db_path)
    vault = CredentialVault(store, config.db_path)
    store.mail_vault = vault
    binding = vault.read()
    saved_public_origin = store.get_setting("public_url", "")
    if saved_public_origin:
        # An explicit UI edit must survive restart even if the deployment kept
        # its original HELPER_PUBLIC_URL bootstrap default.
        config = replace(config, public_url=saved_public_origin)
    if binding:
        if config.sub2api_url and config.sub2api_url != binding["url"]:
            raise RuntimeError("SUB2API_URL 与已绑定实例不符，请保留原地址或使用新的数据卷")
        config = replace(config, sub2api_url=binding["url"],
                         sub2api_admin_key=config.sub2api_admin_key or binding["admin_key"])
    if not config.public_url:
        config = replace(config, public_url=_default_public_origin(config))
    upstream = upstream or Upstream(config)
    price_catalog = price_catalog or PriceCatalog(config.price_catalog_url,
                                                 cache_dir=None if config.db_path == ":memory:" else Path(config.db_path).parent)
    model_catalog = model_catalog or ModelCatalog(upstream)
    if mailer is None:
        mailer = Mailer(config, upstream, vault)
    if config.sub2api_url:
        store.bind_mail_scope(config.sub2api_url)
    engine = Engine(store, upstream, mailer, site=lambda: config.sub2api_url)
    wallet_directory = WalletDirectory(upstream, lambda: config.sub2api_url)
    native_proxy = native_proxy or NativeProxy(lambda: config.sub2api_url,
                                              public_url_provider=lambda: config.sub2api_public_url or config.public_url)
    sessions = {}
    native_sessions = {}
    last_admin_verification = [None]
    requests_by_ip = defaultdict(deque)
    mutations = engine._tick_lock
    benchmark_slots = asyncio.Semaphore(2)
    benchmark_users = set()

    binding_generation = [0]  # bumped by every rebind; a read that began under an older one is dropped

    probes = engine.fingerprints = Fingerprints(engine, lambda: config, lambda: binding_generation[0])
    upstream.probe_groups = probes.groups_by_owner
    upstream.probe_resources = probes.reserved
    upstream.probe_owns = probes.resources.owns

    async def generate_gallery_work(job):
        # The key is read from, and the paid request is then sent to, one binding of this helper.
        # Both are fixed before the first await: the request keeps the captured config whatever a
        # rebind does meanwhile, and none is sent when the binding changed while the key was read.
        # The count also sees a binding changed and changed back; the pair is the request's destination.
        bound, generation = config, binding_generation[0]
        try:
            api_key = await upstream.benchmark_key(job["key_id"], job["group_id"])
            if (generation != binding_generation[0]
                    or (bound.sub2api_url, bound.sub2api_admin_key) != (config.sub2api_url, config.sub2api_admin_key)):
                raise GenerationFailure("key_lookup", "lookup binding changed")
        except UpstreamError as exc:
            status = exc.status if type(exc.status) is int else 0
            raise GenerationFailure("key_lookup", f"lookup status={status}") from None
        selection = SimpleNamespace(model=job["model"], api_format=job["api_format"],
                                    prompt=job["prompt"], api_key=api_key,
                                    reasoning_effort=job.get("reasoning_effort", "default"),
                                    timeout_seconds=job.get("timeout_seconds"),
                                    max_output_tokens=job.get("max_output_tokens", LEGACY_OUTPUT_TOKENS))
        return await generate_artwork(bound, selection)

    # Configurations belong to the bound instance; the callback is read again because a rebind replaces config.
    gallery = Gallery(store, generate_gallery_work, site=lambda: config.sub2api_url)

    @asynccontextmanager
    async def lifespan(app):
        tasks = []
        if background:
            tasks = [asyncio.create_task(engine.run()), asyncio.create_task(compatibility_loop()),
                     asyncio.create_task(gallery.run())]
        yield
        engine.stop()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        await probes.close()
        await gallery.close()
        await upstream.close()
        await price_catalog.close()
        await native_proxy.close()
        store.close()

    app = FastAPI(title="sub2api helper", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine
    app.state.store = store
    app.state.gallery = gallery
    admin_api = APIRouter()
    portal_api = APIRouter()

    @app.exception_handler(UpstreamError)
    async def upstream_error(request, exc):
        if exc.status == 429 and exc.retry_after and '/automations/' in request.url.path:
            return JSONResponse(status_code=429, content={"detail": exc.detail},
                                headers={"Retry-After": str(exc.retry_after)})
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(GalleryError)
    async def gallery_error(request, exc):
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Even a validation location can contain a user-supplied field name.
        if request.url.path.rstrip("/").endswith("/smtp-settings"):
            return JSONResponse(status_code=422, content={"detail": "SMTP 密码格式无效"})

        def safe_location(error):
            loc = error["loc"]
            safe = []
            for i, part in enumerate(loc):
                # Dynamic model keys and unknown fields are input, even when they look like field names.
                dynamic = (i == 2 and loc[1] == "model_prices") or (i == len(loc) - 1 and error["type"] == "extra_forbidden")
                allowed = type(part) is int or (isinstance(part, str) and re.fullmatch(r"[a-z_]{1,64}", part))
                safe.append(part if allowed and not dynamic else "...")
            return safe

        return JSONResponse(status_code=422, content={"detail": [
            {"loc": safe_location(error), "msg": error["msg"], "type": error["type"]}
            for error in exc.errors()]})

    @app.middleware("http")
    async def security_headers(request, call_next):
        path_parts = request.url.path.split("/")
        helper_path = (request.url.path.startswith("/_helper/api/") or
                       (config.legacy_routes and len(path_parts) >= 3
                        and path_parts[1] == "api" and path_parts[2] in HELPER_API_ROOTS))
        if helper_path and request.method in {"POST", "PUT", "DELETE", "PATCH"}:
            # A full 500-model settings document can exceed the normal 64 KiB even without whitespace.
            pricing_paths = {"/_helper/api/admin/pricing-settings", "/api/pricing-settings"}
            max_body = 65536
            path = request.url.path.rstrip("/")
            if request.method == "POST" and (path in {"/_helper/api/admin/guide/images", "/api/guide/images"}
                                             or re.fullmatch(r"/_helper/api/native/groups/[0-9]+/key-guide/images", path)):
                max_body = 2 * 1024 * 1024
            elif request.method == "PUT" and path in pricing_paths:
                max_body = 2 * 1024 * 1024
            elif request.method == "POST" and path in {"/_helper/api/admin/operations/import/preview", "/api/operations/import/preview"}:
                max_body = 4 * 1024 * 1024
            elif request.method == "POST" and path in {"/_helper/api/admin/operations/import/confirm", "/api/operations/import/confirm"}:
                max_body = 192 * 1024  # up to 2,000 explicitly selected rows with original amounts
            try:
                if int(request.headers.get("content-length", "0")) > max_body:
                    return JSONResponse(status_code=413, content={"detail": "请求过大"})
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "无效请求长度"})
            chunks, length = [], 0
            async for chunk in request.stream():
                length += len(chunk)
                if length > max_body:
                    return JSONResponse(status_code=413, content={"detail": "请求过大"})
                chunks.append(chunk)
            # Starlette's wrapped request replays a cached body to the route.
            # Business requests are never relayed through this application.
            request._body = b"".join(chunks)
        started = perf_counter()
        response = await call_next(request)
        if request.url.path.startswith("/_helper/api/portal/"):
            # Numbers only: lets the browser's network panel separate server time from transfer time.
            response.headers["Server-Timing"] = f"app;dur={(perf_counter() - started) * 1000:.0f}"
        if getattr(request.state, "helper_proxied", False):
            return response
        ancestor = menu_parent_origin()
        ancestors = "'self'" + (" " + ancestor if ancestor else "")
        benchmark_page = request.url.path in {"/_helper/setup", "/_helper/console", "/_helper/features/benchmark"}
        if config.legacy_routes and request.url.path in {"/", "/features/benchmark"}:
            benchmark_page = True
        image_sources = "'self' data: https:" if benchmark_page else "'self' data:"
        # A sandboxed srcdoc inherits its parent CSP. Permit artwork CSS here;
        # the child also supplies its own policy blocking all external loads.
        styles = "'self' 'unsafe-inline'" if benchmark_page else "'self'"
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self'; style-src {styles}; "
            f"img-src {image_sources}; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
            f"frame-ancestors {ancestors}"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if not assets.keeps_cache_policy(request.url.path, response.status_code) or "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        if request.url.path in assets.COMPRESSIBLE_PORTAL and response.status_code == 200 \
                and "content-encoding" not in response.headers and assets.wants_gzip(request.headers):
            body = b"".join([chunk async for chunk in response.body_iterator])
            if len(body) >= assets.MIN_COMPRESS:
                body = assets.gzip.compress(body, compresslevel=6, mtime=0)
                response.headers["Content-Encoding"] = "gzip"
            response.headers["Vary"] = "Accept-Encoding"
            headers = {key: value for key, value in response.headers.items() if key.lower() != "content-length"}
            headers["Content-Length"] = str(len(body))
            return Response(body, status_code=200, headers=headers)
        return response

    async def verify_admin_upstream():
        now_mono = time.monotonic()
        if last_admin_verification[0] is None or now_mono - last_admin_verification[0] >= 30:
            try:
                await verify_connection(upstream)
            except UpstreamError as exc:
                if exc.status in (401, 403):
                    store.clear_admin_sessions()
                raise
            last_admin_verification[0] = now_mono

    async def admin(request: Request, authorization: str = Header(default="")):
        expected = "Bearer " + config.admin_token
        if hmac.compare_digest(authorization.encode(), expected.encode()):
            return
        if authorization.startswith("Bearer "):
            token = authorization[7:]
            native_entry = native_sessions.get(token)
            if native_entry:
                if (native_entry["expires"] <= time.monotonic() or
                        native_entry["user_agent"] != request.headers.get("user-agent", "")):
                    native_sessions.pop(token, None)
                    raise HTTPException(401, "请重新打开原生列表中的助手操作")
                try:
                    profile = await verify_native(native_entry["jwt"], native_entry["user_agent"])
                    if profile["id"] != native_entry["actor"]:
                        raise HTTPException(401, "管理员身份已改变，请重新打开操作")
                except (HTTPException, UpstreamError):
                    native_sessions.pop(token, None)
                    raise
                return
            if token and store.has_admin_session(_session_hash(token), _wall_time()):
                await verify_admin_upstream()
                return
            raise HTTPException(401, "请在顶部填写有效的管理员 Key 并连接服务")
        cookie_token = request.cookies.get(ADMIN_SESSION_COOKIE, "")
        if not authorization and cookie_token:
            if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("x-helper-ui") != "1":
                raise HTTPException(403, "缺少浏览器界面校验头，请刷新页面后重试")
            if store.has_admin_session(_session_hash(cookie_token), _wall_time()):
                await verify_admin_upstream()
                return
        raise HTTPException(401, "请在顶部填写有效的管理员 Key 并连接服务")

    def limit(request, category, count=30, seconds=60):
        now = time.monotonic()
        # Ignore X-Forwarded-For: only trust the actual peer, not arbitrary client input.
        key = (request.client.host if request.client else "unknown", category)
        if len(requests_by_ip) > 4096:
            for old_key in list(requests_by_ip):
                if not requests_by_ip[old_key] or now - requests_by_ip[old_key][-1] > seconds:
                    del requests_by_ip[old_key]
        queue = requests_by_ip[key]
        while queue and now - queue[0] > seconds:
            queue.popleft()
        if len(queue) >= count:
            raise HTTPException(429, "请求过于频繁，请稍后再试")
        queue.append(now)

    def validate_profile(profile):
        if (not isinstance(profile, dict) or type(profile.get("id")) is not int
                or profile["id"] <= 0 or profile.get("role") not in {"user", "admin"}
                or profile.get("status") not in {"active", "disabled"}):
            raise HTTPException(502, "上游用户身份响应不完整，已停止验证")
        if profile["status"] != "active":
            raise HTTPException(403, "用户已停用")
        return profile

    async def verify_native(token, user_agent, *, admin_only=True):
        """The identity behind a browser JWT, read again on every call. The same gate
        applies to every native action: the native UI is on, the helper is bound, and
        upstream session binding is explicitly off. Only ``admin_only`` separates the
        administrator row actions and management sessions from reading one's own data."""
        if not config.native_ui:
            raise HTTPException(404, "原生列表增强未启用")
        if not config.sub2api_url or not config.sub2api_admin_key:
            raise HTTPException(503, "请先在 /_helper/setup 绑定服务地址和管理员 Key")
        if not token or len(token) > 8192:
            raise HTTPException(401, "请先登录 sub2api 管理员账号" if admin_only else "请先登录 sub2api 账号")
        # A profile request from another IP can revoke a bound upstream session.
        # Require an explicit false before attempting to use the browser JWT.
        generation = binding_generation[0]
        settings = await upstream.settings()
        check_portal_binding(generation)
        if settings.get("session_binding_enabled") is not False:
            raise HTTPException(409, "上游会话绑定已启用或状态未知，原生助手操作暂不可用")
        try:
            profile = validate_profile(await native_proxy.profile(token, user_agent))
        except UpstreamError as exc:
            if exc.status in (401, 403):
                raise HTTPException(exc.status, "sub2api 登录已失效或没有管理权限" if admin_only else "sub2api 登录已失效") from None
            raise
        check_portal_binding(generation)
        if admin_only and profile["role"] != "admin":
            raise HTTPException(403, "仅 sub2api 管理员可以使用此操作")
        return profile

    async def native_admin(request: Request, authorization: str = Header(default="")):
        limit(request, "native.auth", 300)
        if not authorization.startswith("Bearer "):
            raise HTTPException(401, "请先登录 sub2api 管理员账号")
        return await verify_native(authorization[7:], request.headers.get("user-agent", ""))

    async def native_user(request: Request, authorization: str = Header(default="")):
        """Any signed-in active member, for actions scoped to their own identity.
        The verified JWT is handed back for the caller's own user-scoped upstream
        requests; nothing here grants access to an administrator route."""
        # A site's active tabs can share the same reverse-proxy address. The
        # announcement poll must not consume the row actions' authentication budget.
        category = 'native.campaigns' if request.url.path.rstrip('/') == '/_helper/api/native/campaigns' else 'native.auth'
        limit(request, category, 300)
        if not authorization.startswith("Bearer "):
            raise HTTPException(401, "请先登录 sub2api 账号")
        token = authorization[7:]
        profile = await verify_native(token, request.headers.get("user-agent", ""), admin_only=False)
        return {"profile": profile, "token": token, "generation": binding_generation[0]}

    def check_portal_binding(generation):
        if generation != binding_generation[0]:
            raise HTTPException(409, "上游连接已变更，请从 sub2api 自定义菜单重新打开此页面")

    async def portal_profile(token, generation):
        # Another binding's settings cannot authorise sending this JWT or minting a session.
        settings = await upstream.settings()
        check_portal_binding(generation)
        if settings.get("session_binding_enabled") is not False:
            raise HTTPException(409, "上游会话绑定已启用或状态未知，暂不支持通过助手验证用户身份")
        profile = await upstream.profile(token)
        check_portal_binding(generation)
        return validate_profile(profile), settings

    async def portal(x_portal_session: str = Header(default="")):
        entry = sessions.get(x_portal_session)
        if not entry or entry["expires"] < time.monotonic():
            sessions.pop(x_portal_session, None)
            raise HTTPException(401, "请从 sub2api 自定义菜单重新打开此页面")
        generation = binding_generation[0]
        profile, settings = await portal_profile(entry["token"], generation)
        return {"profile": profile, "token": entry["token"], "guide_options": guide_options(settings, profile['role']),
                "generation": generation}

    def current_modules():
        flags = Modules(**store.get_setting("modules", {}))
        if flags.guide_public:
            # A shared data directory must never publish another site's saved handbook.
            site = handbook_scope(config.sub2api_url)
            flags.guide_public = (flags.guide and flags.visibility.guide == "user" and bool(site)
                                  and store.get_setting("guide_public_scope") == site)
        return flags

    def save_modules(flags):
        scope = handbook_scope(config.sub2api_url) if flags["guide_public"] else None
        store.set_settings({"modules": flags, "guide_public_scope": scope})

    def enabled(module):
        if not store.get_setting("modules", {}).get(module, False):
            raise HTTPException(404, "该功能尚未上线")

    def module_access(module, identity):
        """Gate every portal data route. The page shell only checks that a module is on;
        an admin-only module must also refuse data to signed-in ordinary users."""
        flags = Modules(**store.get_setting("modules", {}))
        if module not in MODULE_NAMES or not getattr(flags, module):
            raise HTTPException(404, "该功能尚未上线")
        if getattr(flags.visibility, module) == "admin" and identity["profile"].get("role") != "admin":
            raise HTTPException(403, "该功能仅管理员可用")
        return flags.model_dump()

    async def named_groups(identity, locale, *, require_directory=False):
        """The groups the viewer may use, named as sub2api shows them to this viewer. Sub2api
        localises names for its user API by Accept-Language; its admin API returns the names
        with their translations, so those are localised here."""
        check_portal_binding(identity["generation"])
        if identity["profile"].get("role") == "admin":
            try:
                rows = await upstream.list_groups()
            except UpstreamError:
                if require_directory:
                    raise
                rows = []
            rows = [{**row, "name": localized_group_name(row, safe_locale(locale))} for row in rows
                    if isinstance(row, dict) and type(row.get("id")) is int]
        else:
            rows = await upstream.available_group_rows(identity["token"], accept_language=safe_locale(locale))
        check_portal_binding(identity["generation"])
        reserved, _ = probes.reserved()
        return [row for row in rows if row.get('id') not in reserved]

    def menu_parent_origin(candidate=None):
        candidate = candidate or config
        try:
            if candidate.sub2api_public_url:
                return _http_origin(candidate.sub2api_public_url, allow_path=True)
            if candidate.sub2api_url:
                origin = _http_origin(candidate.sub2api_url, allow_path=True)
                if not _internal_origin(origin):
                    return origin
        except ValueError:
            pass
        return ""

    def browser_origin(request):
        # A browser's own Origin is a validation hint, never an authority for
        # widening frame-ancestors or setting an upstream address.
        try:
            return _http_origin(request.headers.get("origin") or str(request.base_url))
        except ValueError:
            return ""

    def menu_origin(value, request, candidate=None):
        candidate = candidate or config
        origin = _http_origin(value)
        parent = menu_parent_origin(candidate)
        if _internal_origin(origin):
            direct = ""
            try:
                direct = _http_origin(candidate.sub2api_url, allow_path=True)
            except ValueError:
                pass
            explicit_local_site = bool(candidate.sub2api_public_url and parent and _internal_origin(parent)
                                       and browser_origin(request) == origin)
            direct_same_site = bool(not candidate.sub2api_public_url and origin == direct and browser_origin(request) == origin)
            if origin != parent and not explicit_local_site and not direct_same_site:
                raise ValueError("该地址是 localhost 或内网地址，不能写入远端用户的菜单；请填写浏览器可访问的公开根地址，局域网站点需配置 SUB2API_PUBLIC_URL")
        if parent.startswith("https://") and origin.startswith("http://"):
            raise ValueError("sub2api 使用 HTTPS，菜单公开地址也必须使用 HTTPS")
        return origin

    def public_guide_url(request):
        # Validate the saved root locally. A menu sync or upstream availability problem
        # does not change the address of the standalone reader.
        try:
            return menu_origin(config.public_url, request) + "/_helper/guide"
        except ValueError:
            return ""

    def menu_previews(flags, origin):
        return [{"key": key, "id": "sub2api-helper-" + key, "label": label, "icon_svg": MENU_ICONS[key],
                 "url": origin + "/_helper/features/" + key if origin else "", "enabled": bool(flags[key]),
                 "visibility": flags["visibility"][key], "hide_open_button": True}
                for key, label in MODULE_NAMES.items()]

    def menu_plan(flags, origin, settings):
        current = settings.get("custom_menu_items")
        if not isinstance(current, list) or not all(isinstance(item, dict) for item in current):
            raise HTTPException(502, "上游菜单格式不兼容")
        owned = {"sub2api-helper-" + key for key in MODULE_NAMES}
        managed_fields = ("label", "icon_svg", "url", "visibility", "hide_open_button")
        pending = {item["id"]: {key: item[key] for key in managed_fields}
                   for item in menu_previews(flags, origin) if item["enabled"]}
        merged = []
        for item in current:
            menu_id = item.get("id")
            if not isinstance(menu_id, str) or menu_id not in owned:
                merged.append(item)
            elif menu_id in pending:
                merged.append(item | pending.pop(menu_id))  # Only the first enabled row survives.
        next_order = 1 + max((item["sort_order"] if type(item.get("sort_order")) is int else index
                              for index, item in enumerate(current)), default=-1)
        for offset, (menu_id, fields) in enumerate(pending.items()):
            merged.append({"id": menu_id, **fields, "sort_order": next_order + offset})
        if len(merged) > 20:
            raise HTTPException(409, "上游最多支持 20 个菜单，请先移除部分菜单")
        return current, merged

    async def menu_settings_view(request, settings=None):
        settings = settings if settings is not None else await upstream.settings()
        flags = current_modules().model_dump()
        problems = []
        try:
            origin = menu_origin(config.public_url, request)
        except ValueError as exc:
            problems.append(str(exc))
            try:
                origin = _http_origin(config.public_url)
            except ValueError:
                origin = ""
        if settings.get("session_binding_enabled") is not False:
            problems.append("上游会话绑定已启用或状态未知，Helper 无法安全验证菜单用户；请先在 sub2api 设置中处理")
        previews = menu_previews(flags, origin)
        try:
            current, merged = menu_plan(flags, origin, settings)
            orders = {row['id']: row['sort_order'] for row in merged if isinstance(row.get('id'), str) and 'sort_order' in row}
            for preview in previews:
                if preview['id'] in orders:
                    preview['sort_order'] = orders[preview['id']]
            in_sync = current == merged
        except HTTPException as exc:
            problems.append(str(exc.detail)); in_sync = False
        return {"public_origin": config.public_url, "origin_source": "saved" if store.get_setting("public_url", "") else "environment" if environment_public_origin else "sub2api" if config.public_url else "unset",
                "sub2api_public_origin": menu_parent_origin(), "guide_public_url": public_guide_url(request), "modules": flags,
                "menus": previews, "ready": not problems, "problems": problems, "in_sync": in_sync}

    async def sync_menu_modules(value, request):
        flags = value.model_dump()
        # Only the switches count: placement and the reference-price setting are not modules.
        live = any(flags[key] for key in MODULE_NAMES)
        try:
            origin = menu_origin(config.public_url, request) if live else ""
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        settings = await upstream.settings()
        if live and settings.get("session_binding_enabled") is not False:
            raise HTTPException(409, "上游会话绑定已启用或状态未知，菜单尚未同步；请先在 sub2api 设置中处理")
        current, merged = menu_plan(flags, origin, settings)
        changed = current != merged
        if changed:
            await upstream.update_menus(merged)
            try:
                settings = await upstream.settings()
            except UpstreamError:
                raise HTTPException(502, "菜单写入结果尚未确认，请刷新后重试；本地功能状态未更改") from None
            if settings.get("custom_menu_items") != merged:
                raise HTTPException(502, "菜单写入未确认，请刷新后重试；本地功能状态未更改")
        save_modules(flags)
        store.audit("modules.sync", "menus", detail=str(flags))
        return settings, changed

    def dates(start_date=None, end_date=None):
        today = datetime.now(ZoneInfo(config.timezone)).date()
        try:
            start = date.fromisoformat(start_date) if start_date else today - timedelta(days=29)
            end = date.fromisoformat(end_date) if end_date else today
        except ValueError:
            raise HTTPException(422, "日期格式必须为 YYYY-MM-DD")
        if start > end or (end - start).days > 366:
            raise HTTPException(422, "日期范围需在 367 天内且开始不能晚于结束")
        return start.isoformat(), end.isoformat()

    def check_schedule(value, exclude=None):
        if not value.enabled:
            return
        ids = set(value.account_ids)
        for existing in store.list("schedules"):
            if str(existing["id"]) != str(exclude) and existing.get("enabled") and ids.intersection(existing["account_ids"]):
                raise HTTPException(409, f"账号已由启用中的计划「{existing['name']}」管理，请先停用该计划")

    async def validate_accounts(value):
        found = {a["id"] for a in await upstream.list_accounts()}
        if not set(value.account_ids).issubset(found):
            raise HTTPException(422, "部分账号不存在或当前管理 Key 无权访问")

    def existing(kind, item_id):
        item = store.get(kind, item_id)
        if item is None:
            raise HTTPException(404, "记录不存在")
        return item

    @app.get("/_helper/healthz")
    async def health():
        # Liveness only; detailed upstream/worker state remains authenticated.
        return {"status": "ok", "version": __version__}

    def site_setting_key(name):
        site = (config.sub2api_url or '').strip().rstrip('/')
        return name + ':' + hashlib.sha256(site.encode()).hexdigest() if site else None

    def current_accent():
        key = site_setting_key("appearance")
        return assets.safe_accent(store.get_setting(key) if key else None)

    @app.get("/_helper/setup")
    async def native_setup():
        return HTMLResponse(assets.rewrite((STATIC / "index.html").read_text(), current_accent()))

    @app.get("/_helper/console")
    async def native_console():
        html = assets.rewrite((STATIC / "index.html").read_text(), current_accent())
        html = html.replace('</head>', '<link rel="stylesheet" href="/_helper/console.css"></head>')
        return HTMLResponse(html)

    @app.get("/_helper/console.css")
    async def native_console_css():
        return FileResponse(STATIC / "native-console.css")

    # One same-origin deferred script, covered by the upstream document's existing CSP nonce.
    @cache
    def native_bundle():
        return b"\n;\n".join((STATIC / name).read_bytes() for name in ("guide-steps.js", "key-guide-ui.js", "native.js"))

    @app.get("/_helper/native.js")
    def native_script(request: Request):
        return assets.asset_response(request.headers, native_bundle(), "application/javascript", current=assets.is_current(request))

    @cache
    def native_stylesheet():
        return b"\n".join((STATIC / name).read_bytes() for name in ("guide-steps.css", "native.css"))

    @app.get("/_helper/native.css")
    def native_styles(request: Request):
        return assets.asset_response(request.headers, native_stylesheet(), "text/css", current=assets.is_current(request))

    @app.post("/_helper/api/session")
    async def native_session(request: Request, profile=Depends(native_admin)):
        limit(request, "native.session", 20)
        now = time.monotonic()
        for old in list(native_sessions):
            if native_sessions[old]["expires"] <= now:
                del native_sessions[old]
        if len(native_sessions) >= 256:
            native_sessions.pop(next(iter(native_sessions)))
        token = secrets.token_urlsafe(32)
        native_sessions[token] = {"jwt": request.headers["authorization"][7:],
                                  "user_agent": request.headers.get("user-agent", ""),
                                  "actor": profile["id"], "expires": now + 15 * 60}
        return {"session": token}

    @app.post("/_helper/api/session/revoke")
    async def native_session_revoke(request: Request, authorization: str = Header(default="")):
        # Possession can revoke only matching local sessions. Never validate this
        # logout hint upstream, and never reveal whether a cached token existed.
        limit(request, "native.session.revoke", 60)
        if not authorization.startswith("Bearer "):
            raise HTTPException(401, "请提供需要退出的会话凭证")
        token = authorization[7:]
        if not token or len(token.encode("utf-8")) > 8192:
            raise HTTPException(401, "会话凭证无效")
        native_sessions.pop(token, None)
        for cached, entry in list(native_sessions.items()):
            if hmac.compare_digest(entry["jwt"].encode(), token.encode()):
                native_sessions.pop(cached, None)
        return {"ok": True}

    @app.get("/_helper/features/{module}")
    async def feature(module: str):
        if module not in MODULE_NAMES:
            raise HTTPException(404)
        enabled(module)
        return HTMLResponse(assets.feature_page((STATIC / "feature.html").read_text(), module, current_accent()))

    @admin_api.get("/appearance", dependencies=[Depends(admin)])
    async def appearance():
        return {"accent": current_accent()}

    @admin_api.put("/appearance", dependencies=[Depends(admin)])
    async def save_appearance(value: Appearance, request: Request):
        limit(request, "appearance.save", 20)
        async with mutations:
            key = site_setting_key("appearance")
            if not key:
                raise HTTPException(409, "请先连接 sub2api")
            if value.accent != store.get_setting(key, assets.DEFAULT_ACCENT):
                store.set_setting(key, value.accent)
                store.audit("appearance.save", "accent", detail=value.accent)
            return value

    @admin_api.get("/status", dependencies=[Depends(admin)])
    async def status(request: Request):
        mail = await engine.mail_status()
        return {"upstream_url": config.sub2api_url, "timezone": config.timezone,
                "native_ui": config.native_ui,
                "mail_configured": mail["configured"], "mail_source": mail["source"],
                "mail_problem": mail["problem"], "mail_problem_text": mail["problem_text"],
                "public_url": config.public_url, "guide_public_url": public_guide_url(request),
                "version": __version__, "engine": engine.status}

    @admin_api.get("/smtp-settings", dependencies=[Depends(admin)])
    async def smtp_settings():
        mail = await engine.mail_status()
        # Presence does not imply the sealed record can be opened or matches today's account.
        return {**mail, "password_saved": store.get_setting(SMTP_SETTING) is not None}

    @admin_api.put("/smtp-settings", dependencies=[Depends(admin)])
    async def save_smtp_secret(value: SmtpPassword, request: Request):
        limit(request, "smtp.settings", 20)
        async with mutations:
            try:
                live = await mailer.upstream_smtp()
            except MailConfigurationError as exc:
                if exc.problem == "not_configured" and config.smtp_host and config.smtp_from_addr:
                    # The legacy variables are what sends mail here; the generic text would deny that.
                    raise HTTPException(409, "sub2api 未配置 SMTP，当前使用 Helper 环境变量，无需填写密码") from None
                raise HTTPException(409, exc.problem_text) from None
            if not live["username"]:
                raise HTTPException(409, "sub2api 的 SMTP 未启用账号登录，无需填写密码")
            try:
                vault.write_smtp(live["host"], live["port"], live["username"], value.password)
            except RuntimeError:
                raise HTTPException(409, PROBLEM_TEXT["vault_unavailable"]) from None
            engine.invalidate_mail_status()
            store.audit("smtp.save", "smtp")
            return await smtp_settings()

    @admin_api.delete("/smtp-settings", dependencies=[Depends(admin)])
    async def delete_smtp_secret(request: Request):
        limit(request, "smtp.settings", 20)
        async with mutations:
            vault.clear_smtp()
            engine.invalidate_mail_status()
            store.audit("smtp.clear", "smtp")
            return {"ok": True}

    @admin_api.post("/smtp-settings/test", dependencies=[Depends(admin)])
    async def test_smtp_connection(request: Request):
        limit(request, "smtp.test", 10)
        # test() resolves once, independently of both preflight caches. Classify the
        # configuration actually tested, not a previous (possibly stale) status read.
        result = await mailer.test()
        if not result["ok"] and result["problem"] not in {"auth_failed", "connection_failed"}:
            raise HTTPException(409, result["problem_text"])
        return result

    @admin_api.get("/connection")
    async def connection_info():
        return {"upstream_url": config.sub2api_url, "configured": bool(config.sub2api_admin_key),
                "public_url": config.public_url, "timezone": config.timezone}

    async def verify_connection(candidate):
        try:
            result = await candidate.request("GET", "/api/v1/admin/compliance")
            if not isinstance(result, dict) or type(result.get("required")) is not bool:
                raise HTTPException(502, "上游管理员认证响应不兼容")
            return "请先在 sub2api 管理界面完成部署与运营确认" if result["required"] else None
        except UpstreamError as exc:
            if exc.status != 403:
                raise
            for path in ("/api/v1/admin/accounts", "/api/v1/admin/users", "/api/v1/admin/dashboard/stats"):
                try:
                    result = await candidate.request("GET", path, params={"page": 1, "page_size": 1, "lite": "true"})
                    if isinstance(result, dict):
                        return "当前 Key 为受限权限，部分功能可能不可用"
                except UpstreamError as probe_error:
                    if probe_error.status not in (403, 423):
                        raise
            raise UpstreamError("管理员 Key 缺少助手所需的读取权限，或尚未完成上游运营确认", 403)

    @admin_api.post("/connection")
    async def connection(value: Connection, request: Request, response: Response):
        nonlocal config
        limit(request, "connection", 10)
        async with mutations:
            # A supplied URL is only a suggestion until authenticated. Once bound,
            # never allow an unrelated server to mint local management sessions.
            if config.sub2api_url and value.url != config.sub2api_url:
                raise HTTPException(409, "此助手已限定到一个 sub2api 实例，不能通过登录切换服务地址")
            newconfig = replace(config, sub2api_url=value.url, sub2api_admin_key=value.admin_key)
            candidate = (connector or Upstream)(newconfig)
            try:
                warning = await verify_connection(candidate)
                discovered = False
                if not newconfig.public_url and value.helper_url:
                    try:
                        origin = menu_origin(value.helper_url, request, newconfig)
                        newconfig = replace(newconfig, public_url=origin)
                        discovered = True
                    except ValueError:
                        warning = "；".join(filter(None, (warning, "管理员 Key 已验证，请在「功能与菜单 → 菜单访问地址」填写用户可访问的公开根地址")))
                if not newconfig.public_url:
                    newconfig = replace(newconfig, public_url=_default_public_origin(newconfig))
                vault.write(value.url, value.admin_key)
                store.bind_mail_scope(value.url)
                if discovered:
                    store.set_setting("public_url", newconfig.public_url)
                if config.sub2api_admin_key != value.admin_key:
                    store.clear_admin_sessions()
                    native_sessions.clear()
                    sessions.clear()
                upstream.base_url = value.url
                upstream.admin_key = value.admin_key
                # Listings belong to the previous instance and administrator; never reuse them.
                model_catalog.clear()
                wallet_directory.invalidate()
                # Counted even when the same address and key are entered again: a read held
                # across A, B and back to A still holds a key read from B.
                binding_generation[0] += 1
                upstream.binding_generation = binding_generation[0]
                probes.invalidate()
                engine.invalidate_mail_status()
                config = newconfig
                now_wall = _wall_time()
                token = secrets.token_urlsafe(32)
                store.create_admin_session(_session_hash(token), now_wall + ADMIN_SESSION_TTL, now_wall)
                last_admin_verification[0] = time.monotonic()
                response.set_cookie(
                    ADMIN_SESSION_COOKIE,
                    token,
                    max_age=ADMIN_SESSION_TTL,
                    httponly=True,
                    samesite="strict",
                    path="/_helper",
                    secure=_is_https(request),
                )
                store.audit("connection.validated", "upstream", detail="管理员凭证已验证并加密保存")
                return {"session": token, "upstream_url": config.sub2api_url, "public_url": config.public_url, "warning": warning}
            finally:
                await candidate.close()

    @admin_api.post("/connection/disconnect")
    async def disconnect(request: Request, response: Response, authorization: str = Header(default="")):
        bearer = authorization[7:] if authorization.startswith("Bearer ") else ""
        cookie_token = request.cookies.get(ADMIN_SESSION_COOKIE, "")
        if not bearer and cookie_token and request.headers.get("x-helper-ui") != "1":
            raise HTTPException(403, "缺少浏览器界面校验头，请刷新页面后重试")
        if bearer:
            store.delete_admin_session(_session_hash(bearer))
            native_sessions.pop(bearer, None)
        if cookie_token and (
            not bearer
            or request.headers.get("x-helper-ui") == "1"
            or hmac.compare_digest(cookie_token, bearer)
        ):
            store.delete_admin_session(_session_hash(cookie_token))
            response.delete_cookie(
                ADMIN_SESSION_COOKIE,
                path="/_helper",
                httponly=True,
                samesite="strict",
                secure=_is_https(request),
            )
        return {"ok": True}

    @admin_api.get("/accounts", dependencies=[Depends(admin)])
    async def accounts():
        return [{k: v for k, v in item.items() if k in ACCOUNT_FIELDS} for item in await upstream.list_accounts()]

    @admin_api.post("/accounts/{account_id}/schedulable", dependencies=[Depends(admin)])
    async def account_toggle(value: Toggle, account_id: int = ApiPath(gt=0)):
        async with mutations:
            if value.schedulable:
                probes.guard(account_id)
            for plan in store.list("schedules"):
                if plan.get("enabled") and account_id in plan["account_ids"]:
                    raise HTTPException(409, "账号由定时计划管理，请先停用计划再手动操作")
            await upstream.set_schedulable(account_id, value.schedulable)
            store.audit("account.toggle", str(account_id), detail=str(value.schedulable))
            return {"ok": True}

    @admin_api.get("/schedules", dependencies=[Depends(admin)])
    async def schedules():
        return store.list("schedules")

    @admin_api.post("/schedules", dependencies=[Depends(admin)])
    async def schedule_create(value: Schedule):
        async with mutations:
            check_schedule(value)
            await validate_accounts(value)
            result = store.create("schedules", value.model_dump())
            store.audit("schedule.create", str(result["id"]), detail=value.name)
            return result

    @admin_api.put("/schedules/{item_id}", dependencies=[Depends(admin)])
    async def schedule_update(item_id: str, value: Schedule):
        async with mutations:
            existing("schedules", item_id)
            check_schedule(value, item_id)
            await validate_accounts(value)
            result = store.update("schedules", item_id, value.model_dump())
            store.audit("schedule.update", item_id, detail=value.name)
            return result

    @admin_api.delete("/schedules/{item_id}", dependencies=[Depends(admin)])
    async def schedule_delete(item_id: str):
        async with mutations:
            existing("schedules", item_id)
            store.delete("schedules", item_id)
            store.audit("schedule.delete", item_id)
            return {"ok": True}

    @admin_api.get("/users", dependencies=[Depends(admin)])
    async def users(with_marks: bool = False):
        rows = await upstream.list_users()
        listing = [{k: v for k, v in item.items() if k in USER_FIELDS} for item in rows]
        if not with_marks:
            return listing
        # One listing feeds the rows and the live balance check; marks are the legacy reminder-test marks.
        states = store.row_states(scope=config.sub2api_url, wallets=project_users(rows))
        return {"users": listing, "summaries": {str(uid): item for uid, item in states.items()},
                "marks": store.reminder_test_marks(scope=config.sub2api_url)}

    @admin_api.post("/users/{user_id}/email", dependencies=[Depends(admin)])
    async def user_email(value: Email, request: Request, user_id: int = ApiPath(gt=0)):
        limit(request, "email", 10)
        mail = await engine.mail_status()
        if not mail["configured"]:
            raise HTTPException(409, mail["problem_text"])
        user = await upstream.get_user(user_id)
        recipient = user.get("email", "")
        scope = config.sub2api_url
        tone, tone_label = resolve_template(store, value.template_id, scope)
        try:
            await mailer.send(recipient, value.subject, value.body)
        except Exception:
            store.audit("user.email", str(user_id), status="error", detail="SMTP 发送失败，请检查配置；响应中不包含凭据")
            raise HTTPException(502, SEND_FAILED) from None
        store.record_mail(
            scope=scope,
            kind="manual_console",
            user_id=user_id,
            recipient=str(recipient or ""),
            username=str(user.get("username") or ""),
            subject=value.subject,
            body=value.body,
            tone=tone,
            tone_label=tone_label,
        )
        store.audit("user.email", str(user_id))
        return {"ok": True}

    def reminder_token(rule_id, recipient, subject, body):
        # JSON framing keeps the fields distinct even when a template contains separators.
        message = json.dumps([rule_id, recipient, subject, body], separators=(",", ":"))
        return hashlib.sha256(message.encode()).hexdigest()

    async def reminder_user(user_id):
        user = await upstream.get_user(user_id)
        # A broken detail response must not preview or send somebody else's mail.
        if not isinstance(user, dict) or type(user.get("id")) is not int or user["id"] != user_id:
            return {}
        return user

    def reminder_recipient(user):
        email = user.get("email")
        return email if isinstance(email, str) else ""

    def valid_test_recipient(recipient):
        if not 1 <= len(recipient) <= 254 or not recipient.isprintable():
            return False
        try:
            address = Address(addr_spec=recipient)
            if not address.username or not address.domain or address.addr_spec != recipient:
                return False
            # A single RFC 5322 header address can still have an invalid SMTP destination.
            domain = address.domain
            if domain.startswith("[") and domain.endswith("]"):
                literal = domain[1:-1]
                if literal.lower().startswith("ipv6:"):
                    return "%" not in literal and bool(ipaddress.IPv6Address(literal[5:]))
                return bool(ipaddress.IPv4Address(literal))
            host = domain.encode("idna").decode("ascii")
            return len(host) <= 253 and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                                            for label in host.split("."))
        except (ValueError, IndexError, HeaderParseError):
            return False

    @admin_api.get("/users/{user_id}/reminder-preview", dependencies=[Depends(admin)])
    async def reminder_preview(user_id: int = ApiPath(gt=0), rule_id: int = Query(gt=0)):
        rule = existing("rules", str(rule_id))
        user = await reminder_user(user_id)
        recipient = reminder_recipient(user)
        subject, body = reminder_mail(rule, user)
        return {"rule_id": rule_id, "rule_name": rule["name"], "rule_enabled": rule.get("enabled", False),
                "disable_after_email": rule.get("disable_after_email", False), "recipient": recipient,
                "subject": subject, "body": body, "idle": eligible_user(user, rule, datetime.now(timezone.utc)) is not None,
                "last_used_at": user["last_used_at"] if isinstance(user.get("last_used_at"), str) else None,
                "token": reminder_token(rule_id, recipient, subject, body)}

    @admin_api.post("/users/{user_id}/reminder-test", dependencies=[Depends(admin)])
    async def send_reminder_test(value: ReminderTest, request: Request, user_id: int = ApiPath(gt=0)):
        limit(request, "rule.test_email", 10)
        rule = existing("rules", str(value.rule_id))
        mail = await engine.mail_status()
        if not mail["configured"]:
            raise HTTPException(409, mail["problem_text"])
        user = await reminder_user(user_id)
        recipient = reminder_recipient(user)
        if not valid_test_recipient(recipient):
            raise HTTPException(409, "用户没有有效的单一收件地址")
        subject, body = reminder_mail(rule, user)
        if value.token != reminder_token(value.rule_id, recipient, subject, body):
            raise HTTPException(409, "规则或用户资料在预览后发生了变化，请重新预览后再发送")
        scope = config.sub2api_url
        try:
            await mailer.send(recipient, subject, body)
        except Exception:
            store.audit("rule.test_email", user_id, "error", SEND_FAILED)
            raise HTTPException(502, SEND_FAILED) from None
        at = datetime.now(timezone.utc).isoformat()
        store.record_mail(
            scope=scope,
            kind="reminder_test",
            body=body,
            user_id=user_id,
            recipient=recipient,
            username=str(user.get("username") or ""),
            rule_id=value.rule_id,
            rule_name=str(rule["name"]),
            subject=subject,
            at=at,
        )
        store.audit("rule.test_email", user_id, detail=f"rule={value.rule_id}")
        return {"ok": True, "at": at}

    @admin_api.get("/reminder-marks", dependencies=[Depends(admin)])
    async def reminder_marks():
        return {"marks": store.reminder_test_marks(scope=config.sub2api_url)}

    @admin_api.get("/mail-history", dependencies=[Depends(admin)])
    async def mail_history(
        page: int = Query(default=1, ge=1, le=100000),
        page_size: int = Query(default=20, ge=1, le=100),
        max_id: int | None = Query(default=None, ge=1, le=2**63 - 1),
        kind: Literal["all", "idle_reminder", "reminder_test", "manual"] = Query(default="all"),
        user_id: int | None = Query(default=None, ge=1, le=2**53 - 1),
    ):
        return store.mail_history_page(
            scope=config.sub2api_url, page=page, page_size=page_size,
            max_id=max_id, kind=kind, user_id=user_id,
        )

    @admin_api.get("/mail-history/{history_id}", dependencies=[Depends(admin)])
    async def mail_content(history_id: int = ApiPath(gt=0, le=2**63 - 1)):
        try:
            content = store.mail_content(config.sub2api_url, history_id)
        except RuntimeError:
            raise HTTPException(503, "邮件内容暂时无法解密，请核对数据卷和配套密钥") from None
        if content is None:
            raise HTTPException(404, "找不到该记录或未留存正文")
        return content

    @admin_api.delete("/mail-history/{history_id}", dependencies=[Depends(admin)])
    async def delete_mail_history(request: Request, history_id: int = ApiPath(gt=0, le=2**63 - 1)):
        limit(request, "mail.history_delete", 60)
        generation = binding_generation[0]
        async with mutations:
            if generation != binding_generation[0] or not config.sub2api_url:
                raise HTTPException(409, "上游连接已变更，请刷新后重试")
            if not store.delete_mail_history(config.sub2api_url, history_id):
                raise HTTPException(404, "找不到该邮件发送记录")
            store.audit("mail.history_delete", str(history_id))
            return {"ok": True}

    @admin_api.get("/mail-summaries", dependencies=[Depends(admin)])
    async def mail_summaries():
        # The shared snapshot is only read when some balance mark could be showing at all.
        wallets = await wallet_directory.snapshot() if store.balance_flags(scope=config.sub2api_url, include_dismissed=True) else None
        return {"summaries": {str(uid): item for uid, item in store.row_states(scope=config.sub2api_url, wallets=wallets).items()}}

    @admin_api.post("/users/{user_id}/balance-flag/dismiss", dependencies=[Depends(admin)])
    async def dismiss_balance_flag(value: BalanceFlagDismiss, request: Request, user_id: int = ApiPath(gt=0, le=2**53 - 1)):
        limit(request, "balance.flag_dismiss", 60)
        row = await upstream.get_user(user_id)
        projected = project_user(row)
        if projected is None or row["id"] != user_id:
            raise HTTPException(502, "上游用户身份响应不完整，已停止操作")
        async with mutations:
            done = store.dismiss_balance_flag(scope=config.sub2api_url, user_id=user_id,
                                              balance_flag_id=value.balance_flag_id, wallet=projected)
        if not done:
            raise HTTPException(409, "余额标记已变化或已解除，请刷新后重试")
        store.audit("balance.flag_dismiss", str(user_id))
        return {"ok": True}

    @admin_api.post("/users/{user_id}/mail-marks/clear", dependencies=[Depends(admin)])
    async def clear_mail_marks(request: Request, user_id: int = ApiPath(gt=0, le=2**53 - 1)):
        limit(request, "mail.marks_clear", 60)
        result = store.clear_mail_marks(scope=config.sub2api_url, user_id=user_id)
        store.audit("mail.marks_clear", str(user_id), detail=f"reminded={result['reminded']} count={result['count']}")
        return {"ok": True, **result}

    @admin_api.post("/users/{user_id}/status", dependencies=[Depends(admin)])
    async def user_status(value: UserStatus, user_id: int = ApiPath(gt=0)):
        async with mutations:
            user = await upstream.get_user(user_id)
            if user.get("role") != "user":
                raise HTTPException(409, "助手仅支持更改已确认的普通用户启用状态")
            await upstream.set_user_status(user_id, value.status)
            store.audit("user.status", str(user_id), detail=value.status)
            return {"ok": True}

    async def check_rule(value, exclude=None):
        if not value.enabled:
            return
        mail = await engine.mail_status()
        if not mail["configured"]:
            raise HTTPException(409, "启用自动提醒规则前必须先就绪邮件服务：" + mail["problem_text"])
        if any(r.get("enabled") and str(r["id"]) != str(exclude) for r in store.list("rules")):
            raise HTTPException(409, "当前版本仅允许一个自动闲置规则启用，避免重复发信")

    @admin_api.get("/rules", dependencies=[Depends(admin)])
    async def rules():
        return store.list("rules")

    @admin_api.post("/rules", dependencies=[Depends(admin)])
    async def rule_create(value: Rule):
        async with mutations:
            await check_rule(value)
            result = store.create("rules", value.model_dump())
            store.audit("rule.create", str(result["id"]), detail=value.name)
            return result

    @admin_api.put("/rules/{item_id}", dependencies=[Depends(admin)])
    async def rule_update(item_id: str, value: Rule):
        async with mutations:
            existing("rules", item_id)
            await check_rule(value, item_id)
            result = store.update("rules", item_id, value.model_dump())
            store.audit("rule.update", item_id, detail=value.name)
            return result

    @admin_api.delete("/rules/{item_id}", dependencies=[Depends(admin)])
    async def rule_delete(item_id: str):
        async with mutations:
            existing("rules", item_id)
            store.delete("rules", item_id)
            store.audit("rule.delete", item_id)
            return {"ok": True}

    @admin_api.get("/email-templates", dependencies=[Depends(admin)])
    async def email_templates():
        # A template saved before colours existed reads as the default gray.
        saved = [{**item, "color": template_color(item.get("color"))} for item in store.list("email_templates")]
        return saved + builtin_templates(store, config.sub2api_url)

    def save_builtin(item_id, value):
        result = set_builtin(store, config.sub2api_url, item_id, value)
        if result is None:
            raise HTTPException(404, "内置邮件模板不存在")
        store.audit("email_template.reset" if value is None else "email_template.update", item_id)
        return result

    @admin_api.post("/email-templates/{item_id}/reset", dependencies=[Depends(admin)])
    async def email_template_reset(item_id: str):
        async with mutations:
            return save_builtin(item_id, None)

    @admin_api.post("/email-templates", dependencies=[Depends(admin)])
    async def email_template_create(value: EmailTemplate):
        async with mutations:
            result = store.create("email_templates", value.model_dump())
            store.audit("email_template.create", str(result["id"]), detail=value.name)
            return result

    @admin_api.put("/email-templates/{item_id}", dependencies=[Depends(admin)])
    async def email_template_update(item_id: str, value: EmailTemplate):
        async with mutations:
            if item_id.startswith("builtin:"):
                return save_builtin(item_id, value.model_dump())
            existing("email_templates", item_id)
            result = store.update("email_templates", item_id, value.model_dump())
            store.audit("email_template.update", item_id, detail=value.name)
            return result

    @admin_api.delete("/email-templates/{item_id}", dependencies=[Depends(admin)])
    async def email_template_delete(item_id: str):
        async with mutations:
            if item_id.startswith("builtin:"):
                raise HTTPException(409, "内置邮件模板只能恢复默认，不能删除")
            existing("email_templates", item_id)
            store.delete("email_templates", item_id)
            store.audit("email_template.delete", item_id)
            return {"ok": True}

    @admin_api.get("/modules", dependencies=[Depends(admin)])
    async def modules():
        return current_modules().model_dump()

    def pricing_settings():
        return costs.read()

    @admin_api.get("/pricing-settings", dependencies=[Depends(admin)])
    async def get_pricing_settings(response: Response):
        settings = pricing_settings()
        response.headers["ETag"] = costs.etag(settings)
        return settings

    @admin_api.put("/pricing-settings", dependencies=[Depends(admin)])
    async def save_pricing_settings(value: PricingSettings, request: Request, response: Response,
                                    if_match: str | None = Header(default=None, alias="If-Match")):
        limit(request, "pricing.update", 20)
        async with mutations:
            try:
                settings = costs.save(value, if_match)
            except CashbookError as exc:
                raise HTTPException(exc.status, exc.detail) from None
            response.headers["ETag"] = costs.etag(settings)
            return settings

    @admin_api.post("/pricing-settings/sync-model", dependencies=[Depends(admin)])
    async def sync_pricing_model(value: ModelSyncRequest, request: Request,
                                 if_match: str | None = Header(default=None, alias="If-Match")):
        limit(request, "pricing.sync", 20)
        refreshed = await price_catalog.refresh()
        if not refreshed:
            raise HTTPException(502, "官方模型库刷新失败，未能获取最新官方信息，已保留当前补录")
        async with mutations:
            settings = pricing_settings()
            current_etag = costs.etag(settings)
            if if_match is not None and if_match.strip() != current_etag:
                raise HTTPException(412, "定价设置已被其他管理员修改，请重新打开页面后重试")
            model_prices = settings.get("model_prices") or {}
            target_key = value.model if value.model in model_prices else next(
                (key for key in model_prices if key.lower() == value.model.lower()), None)
            if target_key is None:
                raise HTTPException(404, "未找到该模型的补录记录")
            pruned, synced_fields, remaining_fields = prune_custom_with_official(
                model_prices[target_key], price_catalog, target_key)
            if not synced_fields:
                return JSONResponse(
                    {"status": "unchanged", "model": target_key, "synced_fields": [],
                     "remaining_fields": remaining_fields, "settings": settings},
                    headers={"ETag": current_etag},
                )
            updated_prices = dict(model_prices)
            if pruned is None:
                updated_prices.pop(target_key, None)
                sync_status = "removed"
            else:
                updated_prices[target_key] = pruned
                sync_status = "updated"
            updated_doc = {**settings, "model_prices": updated_prices}
            try:
                saved = costs.save(PricingSettings.model_validate(updated_doc), if_match)
            except CashbookError as exc:
                raise HTTPException(exc.status, exc.detail) from None
            store.audit("pricing.sync_model", target_key,
                        detail=f"status={sync_status}, synced={','.join(synced_fields)}")
            return JSONResponse(
                {"status": sync_status, "model": target_key, "synced_fields": synced_fields,
                 "remaining_fields": remaining_fields, "settings": saved},
                headers={"ETag": costs.etag(saved)},
            )

    @admin_api.get("/operations/cost-items", dependencies=[Depends(admin)])
    async def operation_cost_items(response: Response):
        settings = pricing_settings()
        response.headers["ETag"] = costs.etag(settings)
        try:
            return {"items": costs.list_items(settings), "categories": book.categories()}
        except CashbookError as exc:
            raise HTTPException(exc.status, exc.detail) from None

    @admin_api.post("/operations/cost-items/preview-schedule", dependencies=[Depends(admin)])
    async def operation_cost_preview(value: SchedulePreview):
        try:
            return {"next_due": costs.preview(value)}
        except CashbookError as exc:
            raise HTTPException(exc.status, exc.detail) from None

    @admin_api.post("/operations/cost-items/{cost_id}/skip-period", dependencies=[Depends(admin)])
    async def operation_cost_skip(cost_id: str, value: SkipPeriod, request: Request):
        limit(request, 'operations.write', 30)
        async with mutations:
            try:
                return costs.skip(cost_id, value.next_due)
            except CashbookError as exc:
                raise HTTPException(exc.status, exc.detail) from None

    @admin_api.put("/operations/cost-items/{cost_id}", dependencies=[Depends(admin)])
    async def operation_cost_edit(cost_id: str, value: CostEdit, request: Request, response: Response,
                                  if_match: str | None = Header(default=None, alias="If-Match")):
        limit(request, "pricing.update", 20)
        async with mutations:
            try:
                settings = costs.save(None, if_match, edit=(cost_id, value))
                result = next(item for item in costs.list_items(settings) if item['cost_id'] == cost_id)
            except CashbookError as exc:
                raise HTTPException(exc.status, exc.detail) from None
            response.headers["ETag"] = costs.etag(settings)
            return result

    def price_basis():
        """The 价格比较基准 as stored. Nothing is prefilled; an unreadable document reads as unset,
        so nothing is converted until an administrator has entered both values."""
        stored = store.get_setting("price_basis", {})
        stored = stored if isinstance(stored, dict) else {}
        try:
            value = PriceBasis.model_validate({key: stored.get(key) for key in ("credits_per_cny", "cny_per_usd")})
        except ValidationError:
            value = PriceBasis()
        basis = value.model_dump(mode="json")
        if basis["credits_per_cny"] is None and basis["cny_per_usd"] is None:
            return {**basis, "effective_at": None}
        effective_at = stored.get("effective_at")
        return {**basis, "effective_at": effective_at if isinstance(effective_at, str) and len(effective_at) <= 40 else None}

    def price_basis_etag(basis):
        return '"' + hashlib.sha256(json.dumps(basis, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:32] + '"'

    @admin_api.get("/price-comparison", dependencies=[Depends(admin)])
    async def get_price_comparison(response: Response):
        basis = price_basis()
        response.headers["ETag"] = price_basis_etag(basis)
        return basis

    @admin_api.put("/price-comparison", dependencies=[Depends(admin)])
    async def save_price_comparison(value: PriceBasis, request: Request, response: Response,
                                    if_match: str | None = Header(default=None, alias="If-Match")):
        limit(request, "price_basis.update", 20)
        async with mutations:
            current = price_basis()
            if if_match is not None and if_match.strip() != price_basis_etag(current):
                raise HTTPException(412, "价格比较基准已被其他管理员修改，请重新打开页面后重试")
            basis = value.model_dump(mode="json")
            # The same rate written 7.2 or 7.20 is the same value: keep the stored spelling and its day.
            for key in ("credits_per_cny", "cny_per_usd"):
                if basis[key] is not None and current[key] is not None and Decimal(basis[key]) == Decimal(current[key]):
                    basis[key] = current[key]
            effective_at = current["effective_at"]  # unchanged values keep the day they became effective
            if basis["credits_per_cny"] is None and basis["cny_per_usd"] is None:
                effective_at = None
            elif any(basis[key] != current[key] for key in ("credits_per_cny", "cny_per_usd")):
                effective_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            # Changing the basis converts nothing retroactively: usage is always converted with the
            # basis current at the time of reading, and the response shows that basis and its date.
            document = {**basis, "effective_at": effective_at}
            store.set_setting("price_basis", document)
            store.audit("price_basis.update", "pricing",
                        detail=f"credits_per_cny={basis['credits_per_cny']}, cny_per_usd={basis['cny_per_usd']}")
            response.headers["ETag"] = price_basis_etag(document)
            return document

    @admin_api.get("/menu-settings", dependencies=[Depends(admin)])
    async def menu_settings(request: Request):
        return await menu_settings_view(request)

    @admin_api.put("/menu-settings", dependencies=[Depends(admin)])
    async def save_menu_settings(value: MenuOrigin, request: Request):
        nonlocal config
        limit(request, "menu.origin", 20)
        async with mutations:
            try:
                origin = menu_origin(value.public_origin, request)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            # Read first: an unavailable upstream must not produce an apparent
            # failed save after local state was already changed.
            settings = await upstream.settings()
            store.set_setting("public_url", origin)
            config = replace(config, public_url=origin)
            store.audit("menus.origin", "public", detail="菜单公开根地址已保存，尚未自动同步上游")
            return await menu_settings_view(request, settings)

    @admin_api.post("/menu-settings/sync", dependencies=[Depends(admin)])
    async def resync_menu_settings(request: Request):
        limit(request, "menu.sync", 10)
        async with mutations:
            settings, changed = await sync_menu_modules(current_modules(), request)
            return {**await menu_settings_view(request, settings), "sync_status": "verified", "changed": changed}

    @admin_api.put("/modules", dependencies=[Depends(admin)])
    async def module_update(value: Modules, request: Request):
        async with mutations:
            submitted = value.model_dump(exclude_unset=True)
            previous = current_modules()
            stored = previous.model_dump()
            # Only this explicit local action may grant access. An old console can echo a
            # stale full settings object after another administrator has revoked access.
            if submitted.keys() == {"guide_public"}:
                if value.guide_public and not previous.guide_public:
                    key = handbook_scope(config.sub2api_url)
                    if not (previous.guide and previous.visibility.guide == "user" and key):
                        raise HTTPException(409, "请先启用「使用前必读」并将显示位置设为用户端")
                    # A second editor may have saved new screenshots during the confirmation prompt.
                    if request.headers.get("if-match") != handbook_revision(key, read_handbook(store, key), False):
                        raise HTTPException(409, "教程版本未确认或内容已更改，请检查最新图文后再公开")
                if previous.guide_public != value.guide_public:
                    stored["guide_public"] = value.guide_public
                    save_modules(stored)
                    store.audit("modules.update", "guide_public", detail=str(value.guide_public))
                return stored

            # The three original switches keep their contract: {} still takes all three
            # offline. A normal menu edit can revoke a grant but never create one.
            for key in ("benchmark", "pricing", "ranking"):
                stored[key] = submitted.get(key, False)
            for key in ("catalog", "catalog_prices", "ranking_admins", "operations", "guide", "polls"):
                if key in submitted:
                    stored[key] = submitted[key]
            stored["visibility"].update(submitted.get("visibility") or {})
            if not stored["guide"] or stored["visibility"]["guide"] != "user":
                stored["guide_public"] = False
            elif "guide_public" in submitted and value.guide_public != previous.guide_public:
                raise HTTPException(409, "请单独设置免登录访问，刷新后重试")
            merged = Modules(**stored)
            if previous.ranking_admins != merged.ranking_admins and previous.model_copy(update={"ranking_admins": merged.ranking_admins}) == merged:
                # A local eligibility switch must not rewrite even a drifted upstream menu.
                save_modules(stored)
                store.audit("modules.update", "ranking_admins", detail=str(merged.ranking_admins))
            else:
                await sync_menu_modules(merged, request)
            return merged.model_dump()

    install_audit_api(admin_api, store, admin, limit)

    async def check_automation(value, exclude=None):
        if not value.enabled:
            return
        for rule in store.list("automations"):
            if not rule.get("enabled") or str(rule["id"]) == str(exclude):
                continue
            if rule["type"] == value.type == "monthly_rewards":
                raise HTTPException(409, "一个实例同一时间只能启用一个月度奖励计划，避免重复结算")
            if rule["type"] == value.type == "balance_below_usage":
                raise HTTPException(409, "一个实例同一时间只能启用一个余额标色规则，避免同一用户出现两种颜色")

    def automation_data(value, old=None):
        data = value.model_dump(mode="json", include=set(AUTOMATION_FIELDS[value.type]))
        monthly_changed = False
        if old is not None and value.type == "monthly_rewards":
            # The schema default applies only on creation, not when older clients edit a legacy rule.
            if "economical_enabled" not in value.model_fields_set:
                data["economical_enabled"] = rule_economical_enabled(old)
            monthly_changed = (rule_economical_enabled(old) != rule_economical_enabled(data)
                               or any(old.get(field) != data.get(field) for field in ("timezone", "mode", "rewards")))
        if value.enabled and (not (old or {}).get("enabled") or monthly_changed):
            data["enabled_at"] = datetime.now(timezone.utc).isoformat()
        return data

    def existing_automation(item_id):
        # Legacy rows of the retired multiplier type stay in the database for the
        # audit trail but are unreachable: the engine no longer knows how to run
        # or deactivate them, so every management operation answers as missing.
        rule = existing("automations", item_id)
        if rule.get("type") not in AUTOMATION_FIELDS:
            raise HTTPException(404, "记录不存在")
        return rule

    @admin_api.get("/automations", dependencies=[Depends(admin)])
    async def automation_list():
        # Hide inert legacy rows of retired types; nothing can act on them.
        return [rule for rule in store.list("automations") if rule.get("type") in AUTOMATION_FIELDS]

    @admin_api.get("/settlements", dependencies=[Depends(admin)])
    async def settlement_history():
        # Retain visibility into uncertain payouts even after the month changes
        # or the originating rule has been removed.
        async with mutations:
            if not config.sub2api_url:
                return []
            engine.automation.expire_unclaimed_rewards()
            instance = hashlib.sha256(config.sub2api_url.rstrip("/").encode()).hexdigest()[:24]
            snapshots = store.ledger_list(f"automation:monthly_rewards:{instance}:")
        keys = ("month", "start_date", "end_date", "timezone", "rule_id", "settled_at", "claim_expires_at",
                "claim_ttl_days", "ranking_admins")
        fields = {"award_id", "award_type", "user_id", "rank", "amount", "actual_cost", "tokens", "unit_price",
                  "dual_honor", "choice_group", "month", "note", "status", "reason", "error", "attempted_at",
                  "completed_at", "claimed_at", "claim_expires_at", "expired_at", "forfeited_at"}
        rows = []
        for snapshot in snapshots.values():
            rows.append({**{k: snapshot.get(k) for k in keys},
                         "actions": [{k: v for k, v in action.items() if k in fields} for action in snapshot.get("actions", [])]})
        return sorted(rows, key=lambda row: row.get("month", ""), reverse=True)

    @admin_api.post("/automations", dependencies=[Depends(admin)])
    async def automation_create(value: Automation):
        async with mutations:
            await check_automation(value)
            result = store.create("automations", automation_data(value))
            store.audit("automation.create", str(result["id"]), detail=f"{value.type}: {value.name}")
            return result

    @admin_api.put("/automations/{item_id}", dependencies=[Depends(admin)])
    async def automation_update(item_id: str, value: Automation):
        async with mutations:
            old = existing_automation(item_id)
            if old["type"] != value.type:
                raise HTTPException(409, "规则类型不能更改，请新建规则")
            await check_automation(value, item_id)
            result = store.update("automations", item_id, automation_data(value, old))
            store.audit("automation.update", item_id, detail=value.name)
            return result

    @admin_api.delete("/automations/{item_id}", dependencies=[Depends(admin)])
    async def automation_delete(item_id: str):
        async with mutations:
            existing_automation(item_id)
            store.delete("automations", item_id)
            store.audit("automation.delete", item_id)
            return {"ok": True}

    @admin_api.post("/automations/{item_id}/preview", dependencies=[Depends(admin)])
    async def automation_preview(item_id: str, request: Request):
        limit(request, "automation.preview", 10)
        async with mutations:
            return await engine.automation.preview(existing_automation(item_id))

    @admin_api.post("/automations/{item_id}/run", dependencies=[Depends(admin)])
    async def automation_run(item_id: str, request: Request):
        limit(request, "automation.run", 5)
        async with mutations:
            rule = existing_automation(item_id)
            if not rule.get("enabled"):
                raise HTTPException(409, "请先启用规则；停用规则仅支持预览")
            result = await engine.automation.run(rule, manual=True)
            store.audit("automation.manual_run", item_id, detail=str(result.get("executed", 0)))
            return result

    def public_pricing_groups(rows):
        # /groups/available can include authorized exclusive and subscribed groups. Missing
        # DTO fields are not evidence that a group is public, even for an administrator.
        reserved, _ = probes.reserved()
        return [{key: row.get(key) for key in ("id", "name", "platform", "subscription_type")}
                for row in rows if isinstance(row, dict) and type(row.get("id")) is int and 0 < row["id"] < 2**63
                and row["id"] not in reserved and row.get("status") == "active" and row.get("subscription_type") == "standard"
                and row.get("is_exclusive") is False]

    def pricing_selection(groups, requested_id):
        if requested_id is not None and not any(group["id"] == requested_id for group in groups):
            raise HTTPException(403, "该分组不可用于价格统计")
        return groups, requested_id if requested_id is not None else (groups[0]["id"] if groups else None)

    def comparison_for(scope, available):
        return PriceComparison(price_catalog, costs.saved()["model_prices"], available, price_basis(), scope)

    async def group_estimate(group_id, payload, span, groups, *, member_check=None):
        if group_id is None or span != dates():
            return None
        # The viewer's directory authorizes the selection and supplies localized names.
        # Only the denominator may depend on groups outside that directory.
        if member_check is None:
            eligible_ids = {group['id'] for group in groups}
        else:
            eligible_ids = None
            if group_costs.has_overhead(span):
                try:
                    rows = await upstream.list_groups()
                except (UpstreamError, TimeoutError):
                    pass  # Keep verified fees and usage visible, but withhold the combined estimate.
                else:
                    eligible_ids = {group['id'] for group in public_pricing_groups(rows)}
                member_check()
        return group_costs.usage_summary(group_id, payload, span, groups, eligible_ids=eligible_ids)

    @admin_api.get("/analytics/models", dependencies=[Depends(admin)])
    async def models(start_date: str | None = None, end_date: str | None = None,
                     group_id: int | None = Query(default=None, gt=0),
                     x_locale: str | None = Header(default=None, alias="X-Locale")):
        generation = binding_generation[0]
        span = dates(start_date, end_date)
        rows = await upstream.list_groups()
        check_portal_binding(generation)
        locale = safe_locale(x_locale)
        groups, group_id = pricing_selection(public_pricing_groups(
            [{**row, 'name': localized_group_name(row, locale)} for row in rows if isinstance(row, dict)]), group_id)
        scope = "standard" if group_id is not None else "unknown"
        payload = (await upstream.models(*span, group_id=group_id, balance_only=True)
                   if group_id is not None else {"models": []})
        if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
            raise HTTPException(502, "上游用量统计响应不兼容，请稍后重试")
        available = await price_catalog.ensure()
        check_portal_binding(generation)
        body = console_analytics(payload, available, comparison_for(scope, available))
        return {**body, "groups": groups, "group_id": group_id, "start_date": span[0], "end_date": span[1],
                "group_estimate": await group_estimate(group_id, payload, span, groups)}

    @admin_api.get("/pricing-models", dependencies=[Depends(admin)])
    async def pricing_models():
        days = 366
        available = await price_catalog.ensure()
        saved = costs.saved()["model_prices"]
        # Match the case-insensitive settings keys, preserving their spelling for the editor.
        names = {name.lower(): name for name in saved}
        priced = set(names)
        used = set()
        notes = []
        if available:
            today = datetime.now(ZoneInfo(config.timezone)).date()
            try:
                usage = await upstream.models((today - timedelta(days=days - 1)).isoformat(), today.isoformat())
                # As on the portal, an explicit null is the upstream's empty usage list.
                if (not isinstance(usage, dict) or "models" not in usage
                        or (usage["models"] is not None and not isinstance(usage["models"], list))):
                    raise UpstreamError("上游用量统计响应不兼容")
                for row in usage["models"] or []:
                    name = row.get("model") if isinstance(row, dict) else None
                    if isinstance(name, str) and name.strip():
                        name = name.strip()
                        names.setdefault(name.lower(), name)
                        used.add(name.lower())
            except (UpstreamError, TimeoutError):
                notes.append("近 366 天的模型用量暂不可用")

            try:
                groups = await upstream.list_groups()
                reserved, _ = probes.reserved()
                groups = [g for g in groups if g.get('id') not in reserved]
                # Supplements matter only where they render: the catalog and the price
                # comparison never list a subscription group, so its lineup is not read here.
                active = [group for group in groups
                          if group.get("status") == "active" and group.get("subscription_type") != "subscription"]
                if len(groups) > MAX_GROUPS:
                    notes.append(f"分组数量超过 {MAX_GROUPS}，本次最多读取 {MAX_GROUPS} 个启用分组")
                listings = await model_catalog.listings(active[:MAX_GROUPS]) if active else {}
                for listing in listings.values():
                    if listing["stale"] or listing["status"] == "unavailable":
                        notes.append(listing["note"] or "部分分组的模型清单暂不可用")
                    if listing["status"] in ("ok", "empty"):
                        for model in listing["models"]:
                            name = model["name"]
                            names.setdefault(name.lower(), name)
            except (UpstreamError, TimeoutError):
                notes.append("暂时无法读取分组模型清单")

        items = []
        for key in sorted(names):
            missing = official_missing_fields(price_catalog, names[key]) if available else []
            if not available or missing or key in priced:
                items.append({"name": names[key], "used": key in used, "priced": key in priced, "missing": missing})
        return {"models": items,
                "incomplete": not available or bool(notes), "coverage": "ok" if available else "unavailable",
                "notes": list(dict.fromkeys(notes)), "days": days}

    @admin_api.get("/analytics/ranking", dependencies=[Depends(admin)])
    async def ranking(start_date: str | None = None, end_date: str | None = None):
        start, end = dates(start_date, end_date)
        data = await upstream.ranking(start, end)
        return {**(data if isinstance(data, dict) else {"ranking": data}),
                "start_date": start, "end_date": end, "timezone": config.timezone}

    async def do_benchmark(value, identity, group_id=None):
        if identity in benchmark_users or benchmark_slots.locked():
            raise HTTPException(429, "模型测试正在进行，请稍后再试")
        benchmark_users.add(identity)
        try:
            async with benchmark_slots:
                result = await run_benchmark(config, value)
                if type(group_id) is int and group_id > 0:
                    rows = result.get("results") if isinstance(result.get("results"), list) else []
                    total = int(result.get("total", len(rows)))
                    graded = sum(1 for row in rows if isinstance(row, dict) and row.get("scored"))
                    passed = sum(1 for row in rows if isinstance(row, dict) and row.get("passed"))
                    error_count = sum(1 for row in rows if isinstance(row, dict) and row.get("error"))
                    latencies = [int(row["latency_ms"]) for row in rows
                                 if isinstance(row, dict) and isinstance(row.get("latency_ms"), (int, float)) and row["latency_ms"] >= 0]
                    latency_ms = round(sum(latencies) / len(latencies)) if latencies else None
                    completed = int(result.get("completed", len(rows)))
                    if error_count > 0 or completed < total:
                        run_status = "failed"
                    elif graded == 0:
                        run_status = "ungraded"
                    else:
                        run_status = "ok"
                    store.record_benchmark_run(
                        group_id=group_id, model=value.model, api_format=value.api_format,
                        passed=passed, graded=graded, total=total, error_count=error_count,
                        latency_ms=latency_ms, status=run_status,
                    )
                store.audit("benchmark.run", str(identity), detail=f"model={value.model}, score={result['score']}/{result['total']}")
                return result
        finally:
            benchmark_users.discard(identity)

    @admin_api.post("/benchmark", dependencies=[Depends(admin)])
    async def benchmark(value: BenchmarkSelection, request: Request):
        limit(request, "benchmark", 3, 300)
        key = await upstream.benchmark_key(value.key_id, value.group_id)
        resolved = Benchmark(model=value.model, api_key=key, api_format=value.api_format)
        return await do_benchmark(resolved, "admin", group_id=value.group_id)

    @admin_api.get("/benchmark/options", dependencies=[Depends(admin)])
    async def benchmark_options():
        return {"keys": await upstream.benchmark_keys()}

    @portal_api.post("/session")
    async def portal_session(value: Session, request: Request):
        limit(request, "login", 20)
        profile, _ = await portal_profile(value.token, binding_generation[0])
        now = time.monotonic()
        for key in list(sessions):
            if sessions[key]["expires"] < now:
                del sessions[key]
        if len(sessions) >= 2048:
            raise HTTPException(503, "会话已满，请稍后再试")
        session = secrets.token_urlsafe(32)
        sessions[session] = {"token": value.token, "expires": now + 3600}
        return {"session": session, "username": profile.get("username"), "role": profile.get("role")}

    @portal_api.get("/modules")
    async def portal_modules(identity=Depends(portal)):
        # An admin-only page reads as offline to ordinary users, exactly like a disabled one.
        flags = Modules(**store.get_setting("modules", {}))
        is_admin = identity["profile"].get("role") == "admin"
        return {key: bool(getattr(flags, key)) and (is_admin or getattr(flags.visibility, key) == "user") for key in MODULE_NAMES}

    def month_window(timezone_name, now=None):
        # One shared instant keeps the window and the cutoff in the same month.
        today = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(timezone_name)).date()
        return today.replace(day=1), today

    def rewards_summary(now=None):
        rule = next((item for item in store.list("automations") if item.get("enabled") and item.get("type") == "monthly_rewards"), None)
        if not rule:
            return None
        zone = rule.get("timezone") or config.timezone
        now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(zone))
        boundary = (now.replace(day=1, hour=0, minute=0, second=0, microsecond=0) + timedelta(days=32)).replace(day=1)
        amounts = {int(item["rank"]): item["amount"] for item in rule.get("rewards", []) if "rank" in item}
        economical = rule_economical_enabled(rule)
        return {
            "rewards": [{"rank": rank, "amount": str(amounts.get(rank, 0))} for rank in (1, 2, 3)],
            "economical_enabled": economical,
            "economical_min_tokens": ECONOMICAL_MIN_TOKENS,
            "economical_amount": str(amounts.get(3, 0)) if economical else "0",
            "claim_ttl_days": CLAIM_TTL_DAYS,
            "timezone": zone,
            "mode": rule.get("mode", "automatic"),
            # This is the statistics cutoff shown to users (统计至月末 23:59:59). The engine still
            # settles the complete month on its first tick after the boundary (see
            # automation.settlement_period), so UI copy must not promise a payout at that exact second.
            "settlement_at": (boundary - timedelta(seconds=1)).isoformat(),
        }

    @portal_api.get("/models")
    async def portal_models(start_date: str | None = None, end_date: str | None = None,
                            group_id: int | None = Query(default=None, gt=0), identity=Depends(portal),
                            x_locale: str | None = Header(default=None, alias="X-Locale")):
        module_access("pricing", identity)
        start, end = dates(start_date, end_date)
        groups = public_pricing_groups(await named_groups(identity, x_locale, require_directory=True))

        def check_access():
            check_portal_binding(identity['generation'])
            module_access('pricing', identity)

        check_access()
        groups, group_id = pricing_selection(groups, group_id)
        scope = "standard" if group_id is not None else "unknown"
        # The viewer authorizes the group, not the usage. Never query across groups:
        # the admin endpoint would also include subscriptions and exclusive groups.
        try:
            result = (await upstream.models(start, end, token=None, group_id=group_id, balance_only=True)
                      if group_id is not None else {"models": []})
        except (UpstreamError, TimeoutError):
            raise HTTPException(502, "暂时无法读取分组用量统计，请稍后重试") from None
        # An explicit null is an empty list on older servers. Never let a missing
        # field turn into zero usage in the display projection.
        fields = {'model', 'requests', 'input_tokens', 'output_tokens', 'cache_creation_tokens',
                  'cache_read_tokens', 'total_tokens', 'cost', 'actual_cost'}
        if not isinstance(result, dict) or 'models' not in result:
            raise HTTPException(502, "上游用量统计响应不兼容，请稍后重试")
        stats = [] if result['models'] is None else result['models']
        if not isinstance(stats, list) or any(
            not isinstance(row, dict) or not fields.issubset(row)
            or not isinstance(row['model'], str) or not row['model'].strip() for row in stats
        ):
            raise HTTPException(502, "上游用量统计响应不兼容，请稍后重试")
        # A cut-off or shifted answer must not be presented as the requested period.
        payload = {**result, 'models': stats}
        if group_id is not None and not group_costs.complete(payload, (start, end)):
            raise HTTPException(502, "上游返回的分组用量统计不完整或日期不符，请稍后重试")
        has_catalog = await price_catalog.ensure()
        check_access()
        # Finish directory I/O before reading the pricing basis for both calculations.
        estimate = await group_estimate(group_id, payload, (start, end), groups,
                                        member_check=None if identity['profile'].get('role') == 'admin' else check_access)
        comparison = comparison_for(scope, has_catalog)
        models, summary = admin_models(stats, price_catalog, has_catalog, comparison)
        models.sort(key=lambda row: (row["actual_cost"] is None, -(row["actual_cost"] or 0), row["model"]))
        return {"start_date": start, "end_date": end, "group_id": group_id, "groups": groups, "catalog": has_catalog,
                "models": models, "summary": summary, "comparison": comparison.summary(),
                "group_estimate": estimate}

    @portal_api.get("/ranking")
    async def portal_ranking(identity=Depends(portal)):
        module_access("ranking", identity)
        now = datetime.now(timezone.utc)
        summary = rewards_summary(now)
        zone = summary["timezone"] if summary else config.timezone
        first, today = month_window(zone, now)
        result = await upstream.user_breakdown(first.isoformat(), today.isoformat(), timezone=zone)
        check_portal_binding(identity["generation"])
        truncated = len(result) >= USER_BREAKDOWN_LIMIT
        eco_enabled = bool(summary and summary["economical_enabled"])
        token_rows = []
        all_users = [user for user in await upstream.list_users() if isinstance(user, dict)]
        check_portal_binding(identity['generation'])
        adjusted = probes.groups_by_owner()
        if adjusted:
            # Rebuild the order BEFORE truncation: removing an admin's test traffic can
            # promote a user who did not appear anywhere in the original top 200.
            totals = await upstream.ranking_usage(first.isoformat(), today.isoformat(), zone, all_users)
            check_portal_binding(identity['generation'])
            breakdown = {row['user_id']: row for row in result}
            result = []
            for total in totals:
                split = breakdown.get(total['user_id'], {})
                # Never display a mixture of business totals and pre-adjustment token splits.
                same = (split.get('total_tokens') == total['total_tokens'] and split.get('requests') == total['requests'])
                fields = {k: split.get(k) if same else None for k in ('input_tokens', 'output_tokens', 'cache_tokens')}
                result.append(total | fields)
        elif eco_enabled and truncated:
            # A capped cost table can omit a high-volume, low-cost candidate.
            token_rows = await upstream.user_breakdown(first.isoformat(), today.isoformat(), timezone=zone,
                                                       sort_by="total_tokens")
            check_portal_binding(identity["generation"])
        me = identity["profile"].get("id")
        my_claims = []
        async with mutations:
            check_portal_binding(identity["generation"])
            if probes.groups_by_owner() != adjusted:
                raise HTTPException(409, '测试组发生变化，请刷新排行榜')
            include_admins = module_access("ranking", identity)["ranking_admins"]
            if config.sub2api_url and type(me) is int and me > 0:
                my_claims = engine.automation.pending_claims_for_user(me)
        roles = ("user", "admin") if include_admins else ("user",)
        users = {user["id"]: user for user in all_users if user.get("role") in roles and user.get("status") == "active"
                 and type(user.get("id")) is int}
        is_admin = identity["profile"].get("role") == "admin"
        complete = set() if is_admin else {value.strip().lower() for user in all_users
                                           for value in (user.get("email"), user.get("username"))
                                           if isinstance(value, str) and value.strip()}
        amounts = {item["rank"]: item["amount"] for item in summary["rewards"]} if summary else {}
        # The rank is fixed here in the settlement order (automation._reward_plan); the browser may
        # only re-sort the display. A capped upstream list can still hide eligible users: upstream cuts
        # after ORDER BY actual_cost DESC with no tie-break, so rows sharing the cut-off cost may have
        # omitted peers that the settlement ranks higher. Their reward cannot be promised yet.
        cut_cost = result[-1]["actual_cost"] if truncated and not adjusted else None
        ordered = sorted((item for item in result if item["user_id"] in users),
                         key=lambda item: (-item["actual_cost"], -item["total_tokens"], item["user_id"]))
        if adjusted:
            truncated = len(ordered) > USER_BREAKDOWN_LIMIT
        rows = []
        by_user = {}
        for rank, item in enumerate(ordered[:USER_BREAKDOWN_LIMIT], 1):
            user_id = item["user_id"]
            label = _ranking_label(users[user_id], rank, is_admin=is_admin, complete=complete)
            row = {"rank": rank, "label": label, "requests": item["requests"], "input_tokens": item["input_tokens"],
                   "output_tokens": item["output_tokens"], "cache_tokens": item["cache_tokens"], "total_tokens": item["total_tokens"],
                   "actual_cost": item["actual_cost"], "unit_price": _unit_price(item), "is_me": user_id == me}
            if is_admin:
                row["user_id"] = user_id
            # A provisional display value only: zero-spend rows and ranks without an amount are not settlement
            # candidates (the engine skips a zero-amount rank instead of crediting it).
            amount = Decimal(str(amounts.get(rank, 0)))
            determined = not truncated or item["actual_cost"] != cut_cost
            row["reward"] = reward_amount_text(amount) if item["actual_cost"] > 0 and amount > 0 and determined else None
            if not determined:
                # The page shows these ranks as provisional: no medal, reward 暂定.
                row["tentative"] = True
            rows.append(row)
            by_user[user_id] = row

        economical = {"enabled": eco_enabled, "min_tokens": ECONOMICAL_MIN_TOKENS, "amount": None,
                      "tentative": False, "leader": None, "me": None}
        if eco_enabled:
            eco_amount = Decimal(summary["economical_amount"])
            if eco_amount > 0:
                economical["amount"] = reward_amount_text(eco_amount)
            economical["tentative"] = (len(token_rows) >= USER_BREAKDOWN_LIMIT
                                       and token_rows[-1]["total_tokens"] >= ECONOMICAL_MIN_TOKENS)
            pool = {item["user_id"]: item for item in ordered}
            for item in token_rows:
                if item["user_id"] in users:
                    pool.setdefault(item["user_id"], item)
            winner = pick_economical_winner((Decimal(str(item["actual_cost"])), item["total_tokens"], uid)
                                            for uid, item in pool.items())
            economical["me"] = _economical_progress(pool.get(me), winner)
            if winner:
                cost, tokens, uid = winner
                row = by_user.get(uid)
                dual_honor = bool(row and row["reward"] and eco_amount > 0)
                if row:
                    row["is_economical"] = True
                    if dual_honor:
                        row["dual_honor"] = True
                label = row["label"] if row else _ranking_label(users[uid], None, is_admin=is_admin, complete=complete)
                leader = {"label": label, "rank": row["rank"] if row else None, "total_tokens": tokens,
                          "actual_cost": pool[uid]["actual_cost"], "unit_price": unit_price_text(cost, tokens),
                          "is_me": uid == me, "dual_honor": dual_honor}
                if is_admin:
                    leader["user_id"] = uid
                economical["leader"] = leader
        return {"start_date": first.isoformat(), "end_date": today.isoformat(), "timezone": zone,
                "ranking": rows, "rewards": summary, "truncated": truncated, "ranking_admins": include_admins,
                "claim_ttl_days": CLAIM_TTL_DAYS, "economical": economical, "my_claims": my_claims}

    async def claim_reward(identity, value, *, via_portal):
        async with mutations:
            check_portal_binding(identity["generation"])
            if via_portal:
                module_access("ranking", identity)
            try:
                return await engine.automation.claim_reward(identity["profile"]["id"], value.month, value.award_id)
            except ClaimError as exc:
                raise HTTPException(exc.status_code, exc.detail) from None

    @portal_api.post("/ranking/claim")
    async def portal_reward_claim(value: MonthlyRewardClaim, request: Request, identity=Depends(portal)):
        limit(request, "portal.reward_claim", 20)
        return await claim_reward(identity, value, via_portal=True)

    @app.get("/_helper/api/native/rewards/pending")
    async def native_pending_rewards(request: Request, identity=Depends(native_user)):
        limit(request, "native.rewards", 60)
        async with mutations:
            check_portal_binding(identity["generation"])
            claims = engine.automation.pending_claims_for_user(identity["profile"]["id"])
            return {"claims": claims, "claim_ttl_days": CLAIM_TTL_DAYS}

    @app.post("/_helper/api/native/rewards/claim")
    async def native_reward_claim(value: MonthlyRewardClaim, request: Request, identity=Depends(native_user)):
        limit(request, "native.reward_claim", 20)
        return await claim_reward(identity, value, via_portal=False)

    @portal_api.post("/benchmark")
    async def portal_benchmark(value: BenchmarkSelection, request: Request, identity=Depends(portal)):
        module_access("benchmark", identity)
        limit(request, "benchmark", 3, 300)
        key = await upstream.user_benchmark_key(identity["token"], value.key_id, value.group_id)
        resolved = Benchmark(model=value.model, api_key=key, api_format=value.api_format)
        return await do_benchmark(resolved, identity["profile"]["id"], group_id=value.group_id)

    @portal_api.get("/benchmark/options")
    async def portal_benchmark_options(identity=Depends(portal)):
        module_access("benchmark", identity)
        return {"keys": await upstream.user_benchmark_keys(identity["token"])}

    @portal_api.get("/catalog")
    async def portal_catalog(view: Literal["quick"] | None = None, identity=Depends(portal),
                             x_locale: str | None = Header(default=None, alias="X-Locale")):
        module_access("catalog", identity)
        is_admin = identity["profile"].get("role") == "admin"
        # Authorise first, then read: only the visitor's own active pay-as-you-go groups are
        # listed or refreshed — a subscription group's lineup is fixed by the plan, so the
        # page does not publish it at all, for members or administrators.
        groups = [{key: row.get(key) for key in ("id", "name", "platform")} for row in await named_groups(identity, x_locale)
                  if row.get("status") == "active" and row.get("subscription_type") != "subscription"]
        quick = view == "quick"

        def still_bound():
            check_portal_binding(identity["generation"])

        async def read_listings():
            return await model_catalog.listings(groups, quick=quick, check_binding=still_bound)

        prices = asyncio.create_task(price_catalog.ensure())
        try:
            listings = await read_listings()
            waited_for_prices = not prices.done()
            has_catalog = await prices
        except BaseException:
            prices.cancel()
            await asyncio.gather(prices, return_exceptions=True)
            raise
        still_bound()
        if waited_for_prices:
            # The directory or a listing may have changed while prices loaded. Hot reads do no I/O.
            module_access("catalog", identity)
            listings = await read_listings()
        include_price = module_access("catalog", identity)["catalog_prices"]
        # The administrator's entered prices and capabilities stand in where the public catalog
        # carries none; reference prices stay omitted when catalog_prices is switched off.
        custom = CustomPrices(costs.saved()["model_prices"])

        def catalog_group(group):
            listing = listings[group["id"]]
            # Named fields only: a future cache-internal field must not leak by being passed through.
            view = {"id": group["id"], "name": group["name"], "platform": group.get("platform"),
                    "status": listing["status"], "stale": listing["stale"], "updated_at": listing["updated_at"]}
            # Why a listing is missing is deployment detail for the administrator.
            if is_admin:
                view["note"] = listing["note"]
            view["models"] = [model_profile(price_catalog.entry_for(model["name"]), model, include_price, custom,
                                            lookup_price=price_catalog.lookup)
                              for model in listing["models"]]
            return view

        updated = [listing["updated_at"] for listing in listings.values() if listing["updated_at"]]
        visible = [catalog_group(group) for group in groups]
        # Read only the completed dashboard snapshot, never start or join a usage scan.
        snapshot = model_latency.catalog_snapshot({model['name'] for group in visible for model in group['models']})
        return {"groups": visible, **({"latency": snapshot} if snapshot else {}),
                **({"pending": any(row["status"] == "pending" for row in listings.values())} if quick else {}),
                "catalog": has_catalog, "prices": include_price,
                "catalog_verified_at": price_catalog.reference_at if has_catalog else None,
                "catalog_stale": has_catalog and price_catalog.stale,
                **({"catalog_bundled": True} if has_catalog and price_catalog.bundled else {}),
                "updated_at": max(updated) if updated else None}

    def skip_auto_update():
        key = site_setting_key('skip_auto_update')
        return bool(key and store.get_setting(key) is True)

    @admin_api.put('/compatibility/update-policy', dependencies=[Depends(admin)])
    async def update_policy(value: UpdatePolicy, request: Request):
        limit(request, 'compatibility.policy', 20)
        async with mutations:
            key = site_setting_key('skip_auto_update')
            if not key:
                raise HTTPException(409, '请先连接 sub2api')
            if value.skip_automatic != skip_auto_update():
                store.set_setting(key, value.skip_automatic)
                store.audit('compatibility.update_policy', 'automatic', detail='跳过' if value.skip_automatic else '检查')
            return {'skip_automatic': value.skip_automatic}

    @app.get('/_helper/internal/auto-update-policy')
    async def auto_update_policy(request: Request):
        # A one-bit ingress decision. Never authenticate, contact
        # the upstream or expose a configuration document on this route.
        if (request.url.query or any(h in request.headers for h in ('authorization', 'cookie', 'x-api-key'))
                or not skip_auto_update()):
            return Response(status_code=404)
        return Response(status_code=204, headers={'X-Helper-Skip-Auto-Update': '1'})

    async def check_compatibility(*, automatic=False):
        generation = binding_generation[0]
        checks = []
        paths = [("账号调度字段", "/api/v1/admin/accounts"), ("用户实际使用时间", "/api/v1/admin/users"),
                 ("自定义菜单设置", "/api/v1/admin/settings")]
        # Even /system/version calls CheckUpdate(false) in v0.2.29.
        skipped = automatic and skip_auto_update()
        if not skipped:
            paths.append(("上游版本", "/api/v1/admin/system/version"))
        for name, path in paths:
            check_portal_binding(generation)
            try:
                data = await upstream.request("GET", path, params={"page": 1, "page_size": 1, "lite": "true"})
                if "accounts" in path:
                    items = data.get("items", [])
                    ok = not items or {"id", "schedulable"} <= items[0].keys()
                elif "users" in path:
                    items = data.get("items", [])
                    ok = not items or {"id", "last_used_at", "role"} <= items[0].keys()
                elif path.endswith("settings"):
                    ok = isinstance(data.get("custom_menu_items"), list)
                    if data.get("session_binding_enabled"):
                        checks.append({"name": "内嵌用户身份验证", "ok": False, "detail": "上游会话绑定已启用，内嵌页面验证已阻止"})
                else:
                    ok = isinstance(data.get("version"), str)
                checks.append({"name": name, "ok": ok, "detail": "只读接口验证通过（不证明写权限）" if ok else "响应结构与基线不同"})
            except (UpstreamError, AttributeError, TypeError, KeyError):
                checks.append({"name": name, "ok": False, "detail": "接口不可用、权限不足或响应结构不兼容"})
        latest, latest_tag, latest_version = (None, None, None) if skipped else await latest_release(checks)
        check_portal_binding(generation)
        result = {"checked_at": datetime.now(timezone.utc).isoformat(), "upstream_commit": BASELINE,
                  "latest_commit": latest, "latest_tag": latest_tag, "latest_version": latest_version,
                  "update_available": (latest != BASELINE or latest_version != __version__) if latest else None,
                  "update_skipped": skipped, "checks": checks,
                  "notice": "基线是已审核的源码提交，不是当前部署 SHA。检测不会自动升级或证明新版本的写操作兼容。"}
        store.set_setting("compatibility", result)
        return result

    async def latest_release(checks):
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
                response = await client.get("https://api.github.com/repos/Wei-Shaw/sub2api/releases/latest",
                                            headers={"Accept": "application/vnd.github+json"})
                response.raise_for_status()
                release = response.json()
                tag = release["tag_name"]
                if release.get("draft") or release.get("prerelease") or not isinstance(tag, str) or not re.fullmatch(r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", tag):
                    raise ValueError("Unsupported release tag")
                commit = await client.get("https://api.github.com/repos/Wei-Shaw/sub2api/commits/" + tag,
                                          headers={"Accept": "application/vnd.github+json"})
                commit.raise_for_status()
                candidate = commit.json()["sha"]
                if isinstance(candidate, str) and len(candidate) == 40 and all(c in "0123456789abcdef" for c in candidate):
                    return candidate, tag, tag.removeprefix("v")
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass
        checks.append({"name": "上游更新查询", "ok": False, "detail": "GitHub 查询失败或被限流；未确认最新版本"})
        return None, None, None

    async def compatibility_loop():
        while True:
            try:
                if config.sub2api_url and config.sub2api_admin_key:
                    await check_compatibility(automatic=True)
            except Exception:
                store.audit("compatibility.check", "upstream", status="error", detail="检查失败，稍后重试")
            await asyncio.sleep(6 * 3600)

    @admin_api.get("/compatibility", dependencies=[Depends(admin)])
    async def compatibility():
        report = store.get_setting("compatibility", {"checks": [], "upstream_commit": BASELINE, "notice": "尚未检查"})
        return {**report, 'skip_automatic': skip_auto_update()}

    @admin_api.post("/compatibility/check", dependencies=[Depends(admin)])
    async def compatibility_check(request: Request):
        limit(request, "compatibility", 2)
        return await check_compatibility()

    install_fingerprints(app, probes, native_admin, limit)
    install_native_api(app, store, upstream, mailer, engine, lambda: config, native_admin, limit, wallet_directory)
    install_polls(app, admin_api, portal_api, store, upstream, lambda: config.sub2api_url,
                  native_admin, native_user, admin, portal, module_access, limit, lambda: binding_generation[0])
    guide_images = GuideImages(store)
    install_key_guide_api(app, store, upstream, lambda: config.sub2api_url, native_admin, native_user, limit,
                          images=guide_images, generation=lambda: binding_generation[0])
    install_onboarding_api(app, admin_api, portal_api, store, guide_images, upstream, lambda: config.sub2api_url,
                           menu_parent_origin, admin, portal, module_access, current_modules, limit, current_accent)

    rebinded = "上游连接已变更，请刷新后重试"

    @admin_api.get("/gallery/groups/{group_id}/models", dependencies=[Depends(admin)])
    async def gallery_group_models(request: Request, group_id: int = ApiPath(gt=0, lt=2**63),
                                   key_id: int = Query(gt=0, lt=2**63)):
        """Models a gallery configuration may use with one ordinary key in one group, with the
        thinking levels it may choose. Reading the list is a gateway request made with that key
        alone: it is not an inference request and books no usage."""
        limit(request, "gallery.models", 30)
        generation = binding_generation[0]
        try:
            # One deadline for the whole read: resolving the key is itself several management reads.
            async with asyncio.timeout(model_catalog.timeout):
                # Resolved again on every request: this administrator's active key, bound to exactly
                # this group. No other key or group is tried and nothing is remembered between requests.
                key = await upstream.benchmark_key(key_id, group_id)
                if generation != binding_generation[0]:
                    raise HTTPException(409, rebinded)
                # Awaited in this task, not in one of its own: the request is built from the binding
                # just checked, before the event loop can run a rebind in between.
                models = await upstream.list_models(key)
        except TimeoutError:
            raise HTTPException(504, "读取模型清单超时，请稍后重试") from None
        if generation != binding_generation[0]:
            # Read under the previous binding: dropped, never mixed into what the new one offers.
            raise HTTPException(409, rebinded)
        # Only what the app already holds of the public catalog: a cold one never holds up the names.
        return {"models": [{"name": model["name"], **effort_options(catalog_entry(price_catalog, model["name"]), model)}
                           for model in models]}

    install_gallery_api(admin_api, portal_api, gallery, upstream, lambda: config, admin, portal, module_access, limit,
                        named_groups, binding_generation=lambda: binding_generation[0], reserved=probes.reserved)
    book = install_operations_api(admin_api, portal_api, store, upstream, lambda: config, admin, portal, module_access, limit)
    costs = CostSettings(store, book, lambda: config.sub2api_url, price_basis)
    engine.costs = costs
    group_costs = GroupCosts(store, costs, lambda: config.sub2api_url)
    group_costs.install(admin_api, admin, upstream, public_pricing_groups, mutations, limit, lambda: binding_generation[0])
    install_group_ops(app, admin_api, engine, store, upstream, lambda: config, admin, native_user, limit,
                      lambda: binding_generation[0])
    install_subscription_exchange(app, admin_api, engine, store, upstream, lambda: config, admin, native_user, limit,
                                  lambda: binding_generation[0])
    model_latency = ModelLatency(
        upstream, lambda: ((config.sub2api_url or '').strip().rstrip('/'), binding_generation[0]), lambda: config.timezone)
    install_model_latency(admin_api, model_latency, admin)
    app.include_router(admin_api, prefix="/_helper/api/admin")
    app.include_router(portal_api, prefix="/_helper/api/portal")
    app.mount("/_helper/static", assets.AssetFiles(directory=STATIC), name="static")

    if config.legacy_routes:
        # Compatibility is deliberate and opt-in; fresh deployments reserve
        # only /_helper. Keep auth, payloads, and persisted menu links intact.
        app.include_router(admin_api, prefix="/api")
        app.include_router(portal_api, prefix="/api/portal")
        app.add_api_route("/healthz", health, methods=["GET"])
        app.add_api_route("/features/{module}", feature, methods=["GET"])
        app.mount("/static", assets.AssetFiles(directory=STATIC), name="legacy-static")

        @app.get("/")
        async def legacy_index(request: Request):
            if config.native_ui and config.sub2api_url and is_document_request(request, ""):
                return await native_proxy.forward_document(request, "")
            return await native_setup()

    @app.get("/{path:path}")
    async def native_document(request: Request, path: str):
        if (path == "_helper" or path.startswith("_helper/") or not config.native_ui
                or not config.sub2api_url or not is_document_request(request, path)):
            raise HTTPException(404)
        return await native_proxy.forward_document(request, path)

    @app.api_route("/{path:path}", methods=["HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT"])
    async def unmapped_request(path: str):
        # The ingress must send native APIs, assets, uploads, and all WebSockets
        # directly to sub2api. Unknown helper paths also stop here locally.
        raise HTTPException(404)
    return app

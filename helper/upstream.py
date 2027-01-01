"""Small, explicit adapter for the audited sub2api HTTP API.

Keep all upstream paths here so contract drift can be reviewed in one place.
The management credential is never attached to user or model gateway requests.
"""

from __future__ import annotations

import asyncio
from collections import Counter, deque
from contextlib import suppress
from datetime import date, datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
import json
import logging
import math
import re
from time import monotonic
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

_MONTHLY_PATHS = {"trend": "/api/v1/admin/dashboard/users-trend", "groups": "/api/v1/admin/dashboard/groups",
                  "stats": "/api/v1/admin/usage/stats", "logs": "/api/v1/admin/usage"}
# Upstream caps user-breakdown at this many rows; a capped list may be incomplete.
USER_BREAKDOWN_LIMIT = 200
USER_BREAKDOWN_COUNTS = ("requests", "input_tokens", "output_tokens", "cache_tokens", "total_tokens")
# Admin payment orders come at most 100 a page, newest first, and ignore date filters. One
# sync reads the whole list within these bounds. Only the fields the cash book needs are kept.
ORDER_PAGE_SIZE = 100
ORDER_MAX_PAGES = 200
ORDER_FIELDS = ("status", "order_type", "currency", "pay_amount", "paid_at", "refund_at", "payment_type", "provider_key", "user_name")
# Reasoning efforts in the order the public model catalog advertises them (LiteLLM's
# REASONING_EFFORT). The gallery accepts the same vocabulary.
REASONING_EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
MODEL_NAME_LIMIT = 200
# One interface language tag (zh-CN, en), the same shape upstream accepts for a group translation.
LOCALE_PATTERN = re.compile(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*")


class UpstreamError(RuntimeError):
    """An upstream failure whose detail is safe to show in the helper UI."""

    def __init__(self, detail: str, status: int = 502, *, retry_after: int | None = None):
        super().__init__(detail)
        self.detail = detail
        self.status = status
        self.status_code = status
        self.retry_after = retry_after


class UserKeyWriteRejected(UpstreamError):
    """A documented rejection before the personal key mutation, not a transport error."""


class UserKeyNotFound(UpstreamError):
    """Official missing-key reason, distinct from an opaque ownership/route 404."""

    def __init__(self):
        super().__init__('sub2api 接口或对象不存在，请检查版本兼容性', 404)


def _rate_limit(seconds: int) -> UpstreamError:
    return UpstreamError(f"sub2api 请求过于频繁，请在 {seconds} 秒后重试", 429, retry_after=seconds)


def _retry_seconds(header: str) -> int:
    # sub2api sends integer seconds. Proxies may use an HTTP-date instead.
    if re.fullmatch(r"[0-9]{1,9}", header):
        return max(1, int(header))
    try:
        return max(1, math.ceil((parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return 60  # upstream's panel rate-limit window; never echo untrusted headers


# Share only the log cooldown across the worker, including temporary connection checks.
_next_admin_429_log = 0.0


def _admin_category(path: str) -> str:
    resource = path.removeprefix('/api/v1/admin/').partition('/')[0]
    if resource == 'settings':
        return 'settings'
    if resource == 'accounts':
        return 'accounts'
    if resource in ('groups', 'api-keys') or (resource == 'users' and path.endswith('/api-keys')):
        return 'groups_keys'
    if resource in ('usage', 'dashboard'):
        return 'usage'
    return 'other'


def _setting(config: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        value = config.get(name) if isinstance(config, dict) else getattr(config, name, None)
        if value is not None:
            return value.get_secret_value() if hasattr(value, "get_secret_value") else value
    return default


def safe_locale(value: Any) -> str | None:
    """An interface language as supplied by a request, or None unless it is one plain tag.
    Sub2api uses it only to choose among the translations a group already has."""
    return value if isinstance(value, str) and LOCALE_PATTERN.fullmatch(value) else None


def canonical_locale(tag: str) -> str:
    """BCP 47's conventional casing, exactly as upstream's domain.CanonicalLocale writes it
    (zh-hant-tw -> zh-Hant-TW); it only adjusts case and validates nothing."""
    subtags, extension = tag.split("-"), False
    for index, subtag in enumerate(subtags):
        subtag = subtag.lower()
        if index and not extension:
            if len(subtag) == 1:
                extension = True
            elif len(subtag) == 2:
                subtag = subtag.upper()
            elif len(subtag) == 4:
                subtag = subtag[:1].upper() + subtag[1:]
        subtags[index] = subtag
    return "-".join(subtags)


def localized_group_name(row: dict[str, Any], locale: str | None) -> Any:
    """A group's name in one interface language, chosen exactly as upstream's GroupI18n.Lookup
    chooses it: the whole language first, then the primary language, ignoring case; a
    translation without a name keeps the group's own name. Sub2api localises names for its
    user API but returns them unlocalised with their translations to the admin API, so the
    helper does here what upstream does there."""
    translations = row.get("i18n")
    if not locale or not isinstance(translations, dict):
        return row.get("name")
    for candidate in (locale, locale.split("-")[0]):
        canonical = canonical_locale(candidate)
        entry = translations.get(canonical)
        if not isinstance(entry, dict):
            matched = sorted(key for key in translations if isinstance(key, str) and key.lower() == canonical.lower())
            entry = translations.get(matched[0]) if matched else None
        if isinstance(entry, dict):
            name = entry.get("name")
            return name if isinstance(name, str) and name else row.get("name")
    return row.get("name")


def _exact_json(text: str) -> Any:
    """JSON with every number kept exactly as written. A float would already have rounded
    an amount before the cash book could count it in fen."""
    return json.loads(text, parse_float=Decimal)


def _order_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not 20 <= len(value) <= 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


class Upstream:
    def __init__(self, config: Any, client: httpx.AsyncClient | None = None):
        self.base_url = str(_setting(config, "upstream_url", "sub2api_url", "base_url", default="")).rstrip("/")
        self.admin_key = str(_setting(config, "admin_key", "sub2api_admin_key", default=""))
        self.timezone = str(_setting(config, "timezone", default="Asia/Shanghai"))
        parsed = urlsplit(self.base_url)
        if self.base_url and (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("sub2api 地址必须是没有用户名、密码或查询参数的 HTTP(S) 地址")
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), follow_redirects=False)
        self.binding_generation = 0
        self.probe_groups = None
        self.probe_resources = None
        self.probe_owns = None
        self._read_limit = None
        self._admin_binding = None
        self._admin_sends: deque[tuple[int, Counter[str]]] = deque(maxlen=60)
        from .monthly_usage import MonthlyUsage
        self._monthly = MonthlyUsage(self)

    def _count_admin_send(self, binding: tuple[str, int], category: str) -> None:
        # One bucket per active second, not one entry per request or distinct path.
        if self._admin_binding != binding:
            self._admin_binding = binding
            self._admin_sends.clear()
        second = int(monotonic())
        if not self._admin_sends or self._admin_sends[-1][0] != second:
            self._admin_sends.append((second, Counter()))
        self._admin_sends[-1][1][category] += 1

    def _log_admin_429(self, category: str, seconds: int) -> None:
        global _next_admin_429_log
        now = monotonic()
        if now < _next_admin_429_log:
            return
        _next_admin_429_log = now + 60
        counts = Counter()
        for second, bucket in self._admin_sends:
            if second > int(now) - 60:
                counts.update(bucket)
        with suppress(Exception):  # A failing log handler must not replace the upstream error.
            logging.getLogger(__name__).warning(
                'sub2api admin 429 category=%s retry_after=%ds last_60s settings=%d accounts=%d groups_keys=%d usage=%d other=%d',
                category, seconds, counts['settings'], counts['accounts'], counts['groups_keys'], counts['usage'], counts['other'])

    def _check_usage_limit(self):
        # Back off aggregation only, not unrelated scheduling, claims or writes.
        if self._read_limit:
            site, generation, until = self._read_limit
            remaining = math.ceil(until - monotonic())
            if (site, generation) == (self.base_url, self.binding_generation) and remaining > 0:
                raise _rate_limit(remaining)

    async def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json: Any = None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        accept_language: str | None = None,
        exact: bool = False,
    ) -> Any:
        if accept_language is not None and safe_locale(accept_language) is None:
            raise ValueError("界面语言必须是单个语言代码")
        parsed = urlsplit(path)
        if not self.base_url:
            raise UpstreamError("请先在顶部连接 sub2api 服务", 503)
        if not path.startswith("/") or path.startswith("//") or parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or "\\" in path or "%" in path or ".." in path.split("/"):
            raise ValueError("上游请求必须使用固定的本地 API 路径")
        admin_request = path.startswith("/api/v1/admin/")
        binding = (self.base_url, self.binding_generation)
        if admin_request and token is not None:
            raise ValueError("管理员 API 与用户凭证不能混用")
        if admin_request and not self.admin_key:
            raise UpstreamError("尚未配置 sub2api 管理员 API Key", 503)
        if token is not None and not token.strip():
            raise UpstreamError("缺少用户凭证", 401)
        if headers:
            create_key = path == '/api/v1/keys' and method == 'POST' and token is not None
            if not (admin_request or create_key) or set(name.lower() for name in headers) != {"idempotency-key"} or len(headers) != 1:
                raise ValueError("仅允许管理请求或创建本人密钥时显式设置 Idempotency-Key")
            for value in headers.values():
                self._idempotency_key(value)
        try:
            # A supplied client may have default credentials/cookies. Strip them
            # from the built request rather than relying on header merging.
            request = self.client.build_request(method, self.base_url + path, params=params, json=json)
            for header in ("x-api-key", "authorization", "cookie", "x-goog-api-key", "proxy-authorization", "idempotency-key",
                           "accept-language"):
                request.headers.pop(header, None)
            if accept_language is not None:
                request.headers["accept-language"] = accept_language
            if admin_request:
                request.headers["x-api-key"] = self.admin_key
            elif token is not None:
                request.headers["authorization"] = "Bearer " + token
            if headers:
                request.headers.update(headers)
            request.headers["accept"] = "application/json"
            if admin_request:
                category = _admin_category(path)
                self._count_admin_send(binding, category)
            response = await self.client.send(request, auth=None, follow_redirects=False)
        except httpx.HTTPError:
            # Exception strings can contain URLs or credentials. Do not echo.
            raise UpstreamError("无法连接 sub2api，请检查服务地址、网络及证书") from None
        # Only the official key endpoints' explicit, pre-write refusals are safe
        # to distinguish from a proxy error or a failed post-write readback.
        if (token and response.status_code in (403, 404, 429) and len(response.content) <= 4096
                and (path == '/api/v1/keys' and method == 'POST' or
                     method in ('GET', 'PUT') and re.fullmatch(r'/api/v1/keys/[1-9][0-9]*', path))):
            try:
                error = response.json()
            except (ValueError, RecursionError):
                error = None
            if isinstance(error, dict):
                if method == 'GET':
                    # The opaque ownership 404 has no reason and cannot prove deletion.
                    if response.status_code == 404 and error.get('code') == 404 and error.get('reason') == 'API_KEY_NOT_FOUND':
                        raise UserKeyNotFound()
                elif response.status_code == 429 and error.get('code') == 'RATE_LIMITED':
                    delay = _retry_seconds(response.headers.get('Retry-After', '').strip())
                    raise UserKeyWriteRejected('原站请求过于频繁，未修改专用 Key', 429, retry_after=delay)
                elif response.status_code == 403 and error.get('code') == 403:
                    if error.get('reason') == 'GROUP_NOT_ALLOWED':
                        raise UserKeyWriteRejected('原站不允许绑定该测试组，未修改专用 Key', 403)
                    if error.get('reason') == 'API_KEY_COUNT_EXCEEDED':
                        raise UserKeyWriteRejected('原站 Key 数量已达上限，未补建专用 Key', 403)
        if response.status_code == 429:
            seconds = _retry_seconds(response.headers.get("Retry-After", "").strip())
            usage_read = (path in _MONTHLY_PATHS.values() or path == '/api/v1/admin/dashboard/user-breakdown'
                          or re.fullmatch(r"/api/v1/admin/users(?:/[0-9]+)?", path))
            if (usage_read and method == "GET"
                    and binding == (self.base_url, self.binding_generation)):
                until = monotonic() + seconds
                if self._read_limit and self._read_limit[:2] == binding:
                    until = max(until, self._read_limit[2])
                self._read_limit = (*binding, until)
            if admin_request and binding == (self.base_url, self.binding_generation):
                self._log_admin_429(category, seconds)
            raise _rate_limit(seconds)
        if not 200 <= response.status_code < 300:
            messages = {
                401: "sub2api 拒绝认证，请检查凭证是否有效",
                403: "sub2api API Key 权限不足，无法执行此操作",
                404: "sub2api 接口或对象不存在，请检查版本兼容性",
                423: "sub2api 管理员尚未完成部署与运营确认，请在上游管理界面完成确认",
            }
            raise UpstreamError(messages.get(response.status_code, f"sub2api 请求失败（HTTP {response.status_code}）"), response.status_code)
        try:
            payload = _exact_json(response.text) if exact else response.json()
        except ValueError:
            raise UpstreamError("sub2api 返回了非 JSON 响应，请检查反向代理与接口版本") from None
        if not isinstance(payload, dict):
            raise UpstreamError("sub2api 响应结构不兼容")
        if path.startswith("/api/v1/"):
            if type(payload.get("code")) is not int or payload["code"] != 0 or "data" not in payload:
                raise UpstreamError("sub2api 响应包络不兼容或操作未成功")
            return payload["data"]
        return payload

    async def _list(self, path: str, *, token: str | None = None, fields: tuple[str, ...] | None = None,
                    **filters: Any) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[int] = set()
        expected_total: int | None = None
        binding = self.base_url, self.binding_generation
        for page in range(1, 1001):
            payload = await self.request("GET", path, params={"page": page, "page_size": 100, **filters}, token=token)
            if binding != (self.base_url, self.binding_generation):
                raise UpstreamError('分页期间原站连接发生变化，请刷新后重试', 409)
            if not isinstance(payload, dict) or not isinstance(payload.get("items"), list) or type(payload.get("total")) is not int or payload["total"] < 0:
                raise UpstreamError("sub2api 分页响应不兼容，已停止操作以避免遗漏对象")
            if path == '/api/v1/keys' and payload.get('total_is_lower_bound', False) is not False:
                raise UpstreamError('原站密钥清单总数不确定，无法确认完整列表')
            if expected_total is None:
                expected_total = payload["total"]
            if expected_total != payload["total"]:
                raise UpstreamError("sub2api 列表在读取期间发生变化，请重试")
            if "page" in payload and payload["page"] != page:
                raise UpstreamError("sub2api 返回了错误的页码，已停止操作")
            batch = payload["items"]
            for item in batch:
                if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0 or item["id"] in seen:
                    raise UpstreamError("sub2api 列表对象缺少唯一 ID 或分页出现重复，请重试")
                seen.add(item["id"])
                items.append(item if fields is None else {k: item.get(k) for k in fields})
            if len(items) > expected_total:
                raise UpstreamError("sub2api 分页对象数与总数不一致，请重试")
            if len(items) == expected_total:
                return items
            if not batch:
                raise UpstreamError("sub2api 分页提前结束，已停止操作以避免遗漏对象")
        raise UpstreamError("sub2api 分页超过安全上限，未返回截断列表")

    async def list_accounts(self) -> list[dict[str, Any]]:
        return await self._list("/api/v1/admin/accounts", lite="true")

    async def account_model_ids(self, account_id: int) -> list[str]:
        """Request-side IDs from the native account test picker, not a group's gateway catalog."""
        rows = await self.request("GET", f"/api/v1/admin/accounts/{self._id(account_id)}/models")
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get('id'), str)
                                             for row in rows):
            raise UpstreamError('sub2api 账号模型列表响应不兼容')
        return list(dict.fromkeys(row['id'] for row in rows))

    async def list_users(self) -> list[dict[str, Any]]:
        return await self._list("/api/v1/admin/users", include_subscriptions="false")

    async def list_active_admins(self) -> list[dict[str, Any]]:
        return await self._list("/api/v1/admin/users", role="admin", status="active",
                                include_subscriptions="false", fields=("id", "role", "status", "email"))

    async def list_groups(self) -> list[dict[str, Any]]:
        return await self._list("/api/v1/admin/groups")

    async def get_group(self, group_id: int) -> dict[str, Any]:
        payload = await self.request("GET", f"/api/v1/admin/groups/{self._id(group_id)}")
        if not isinstance(payload, dict) or type(payload.get("id")) is not int or payload.get("id") != group_id:
            raise UpstreamError("sub2api 分组响应不兼容")
        return payload

    async def set_group_rate(self, group_id: int, rate: str) -> dict[str, Any]:
        # PUT accepts a partial update. Never send a group DTO back as a patch.
        return await self.request("PUT", f"/api/v1/admin/groups/{self._id(group_id)}",
                                  json={"rate_multiplier": float(rate)})

    async def set_group_pricing(self, group_id: int, model_pricing: list[dict[str, Any]] | None,
                                description: str | None = None) -> dict[str, Any]:
        if model_pricing == [] or (model_pricing is None and description is None):
            raise ValueError("不能用空价卡覆盖目标分组")
        fields = {} if model_pricing is None else {"model_pricing": model_pricing}
        if description is not None:
            fields["description"] = description
        return await self.request("PUT", f"/api/v1/admin/groups/{self._id(group_id)}", json=fields)

    async def server_timezone(self) -> str:
        """The users-usage endpoint fixes 'today' to this zone, not the caller's."""
        settings = await self.request("GET", "/api/v1/settings/public")
        zone = settings.get("server_timezone") if isinstance(settings, dict) else None
        try:
            if not isinstance(zone, str) or len(zone) > 128:
                raise ValueError
            ZoneInfo(zone)
        except (ValueError, ZoneInfoNotFoundError, OSError):
            raise UpstreamError("无法确认 sub2api 服务器时区，已停止用户标色统计") from None
        return zone

    async def users_today_usage(self, user_ids: list[int]) -> dict[int, Decimal]:
        """Read the same combined daily total as UsersView, including subscriptions."""
        if any(type(uid) is not int or not 0 < uid < 2**63 for uid in user_ids) or len(set(user_ids)) != len(user_ids):
            raise ValueError("用户 ID 无效或重复")

        async def batch(ids):
            payload = await self.request("POST", "/api/v1/admin/dashboard/users-usage", json={"user_ids": ids}, exact=True)
            stats = payload.get("stats") if isinstance(payload, dict) else None
            # The server supplies an explicit zero row even for users without usage.
            if not isinstance(stats, dict) or stats.keys() != {str(uid) for uid in ids}:
                raise UpstreamError("sub2api 用户今日用量列表不完整")
            totals = {}
            for uid in ids:
                row = stats[str(uid)]
                cost = row.get("today_actual_cost") if isinstance(row, dict) else None
                # Upstream serializes a float64. Refuse values that would underflow
                # to zero there, without rounding real amounts through a float.
                if (not self._finite_number(cost) or cost < 0 or (cost and float(cost) == 0)
                        or type(row.get("user_id")) is not int or row["user_id"] != uid):
                    raise UpstreamError("sub2api 用户今日用量响应不兼容")
                totals[uid] = Decimal(cost)
            return totals

        # Finish all in-flight reads before releasing the engine lock, even if a batch fails.
        result = {}
        # Even read-only POSTs use the admin key's heavy budget (default 60/min).
        # Keep 100 per batch on small sites; leave room for preview + run + a tick
        # without sleeping under the global lock. The endpoint accepts an ID list.
        size, concurrency = max(100, math.ceil(len(user_ids) / 20)), 4
        for start in range(0, len(user_ids), size * concurrency):
            wave = user_ids[start:start + size * concurrency]
            batches = (batch(wave[i:i + size]) for i in range(0, len(wave), size))
            for outcome in await asyncio.gather(*batches, return_exceptions=True):
                if isinstance(outcome, BaseException):
                    raise outcome
                result.update(outcome)
        return result

    async def _monthly_read(self, resource: str, params: dict[str, Any]) -> Any:
        self._check_usage_limit()
        try:
            return await self.request("GET", _MONTHLY_PATHS[resource], params=params, exact=True)
        except UpstreamError as exc:
            if exc.status == 403:
                permission = "dashboard.read" if resource in ("trend", "groups") else "usage.read"
                raise UpstreamError(f"无法核实月度用量，请检查 sub2api 管理员 Key 的 {permission} 权限", 403) from None
            if exc.status == 404:
                raise UpstreamError("当前 sub2api 版本不支持月度用量统计所需的接口，请检查版本兼容性", 404) from None
            raise

    async def monthly_spending(self, start_date: str, end_date: str, timezone: str, include_admins: bool = False) -> list[dict[str, Any]]:
        """Only the reconciled usage may be reused; eligibility is from a fresh directory."""
        self._check_usage_limit()
        binding = self.base_url, self.binding_generation
        users = await self.list_users()
        if binding != (self.base_url, self.binding_generation):
            raise UpstreamError("统计期间原站连接发生变化，请重新统计月度用量")
        if any(user.get("role") not in ("admin", "user") or user.get("status") not in ("active", "disabled") for user in users):
            raise UpstreamError("sub2api 用户资格字段缺失或不兼容，已停止月度结算")
        usage = await self._monthly.read(start_date, end_date, timezone, len(users), live=False)
        rows = []
        for user in users:
            total = usage.get(user["id"])
            if (total and total.cost > 0 and user["status"] == "active" and (user["role"] == "user" or include_admins)):
                rows.append({"user_id": user["id"], "role": user["role"], "status": user["status"],
                             "username": user.get("username", ""), "email": user.get("email", ""),
                             "actual_cost": total.cost, "requests": total.requests, "tokens": total.tokens})
        return rows

    async def ranking_usage(self, start_date: str, end_date: str, timezone: str,
                            users: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """All users with non-probe usage; portal applies its own eligibility and masking."""
        usage = await self._monthly.read(start_date, end_date, timezone, len(users), live=True)
        return [{"user_id": uid, "actual_cost": total.cost, "total_tokens": total.tokens, "requests": total.requests}
                for uid, total in usage.items() if total.requests]

    async def add_balance(self, user_id: int, amount: float, idempotency_key: str, note: str | None = None) -> Any:
        """Issue one credit attempt. Callers must persist an intent BEFORE use.

        sub2api's idempotency record and credit are separate transactions. This
        adapter must never retry an uncertain response, even with the same key.
        """
        value = self._positive_number(amount, "奖励金额")
        key = self._idempotency_key(idempotency_key)
        if note is None:
            note = "Helper monthly reward " + key  # Preserve the request fingerprint of legacy settlements.
        else:
            self._validate_note(note, "奖励备注")
        return await self.request("POST", f"/api/v1/admin/users/{self._id(user_id)}/balance", json={"balance": value, "operation": "add", "notes": note}, headers={"Idempotency-Key": key})

    async def subtract_balance(self, user_id: int, amount: float, idempotency_key: str, note: str) -> Any:
        """One debit attempt only. The upstream checks the available balance atomically."""
        value = self._positive_number(amount, "扣款金额")
        key = self._idempotency_key(idempotency_key)
        self._validate_note(note, "扣款备注")
        return await self.request("POST", f"/api/v1/admin/users/{self._id(user_id)}/balance",
                                  json={"balance": value, "operation": "subtract", "notes": note},
                                  headers={"Idempotency-Key": key})

    async def list_user_subscriptions(self, user_id: int) -> list[dict[str, Any]]:
        rows = await self.request("GET", f"/api/v1/admin/users/{self._id(user_id)}/subscriptions")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise UpstreamError("sub2api 用户订阅列表响应不兼容")
        fields = ("id", "user_id", "group_id", "status", "starts_at", "expires_at", "group")
        return [{key: row[key] for key in fields if key in row} for row in rows]

    async def revoke_subscription(self, subscription_id: int) -> Any:
        return await self.request("POST", f"/api/v1/admin/subscriptions/{self._id(subscription_id)}/revoke")

    async def restore_subscription(self, subscription_id: int) -> Any:
        return await self.request("POST", f"/api/v1/admin/subscriptions/{self._id(subscription_id)}/restore")

    async def create_and_redeem_subscription(self, *, user_id: int, group_id: int, validity_days: int,
                                             code: str, idempotency_key: str, note: str = "") -> Any:
        self._id(user_id)
        self._id(group_id)
        if type(validity_days) is not int or not 1 <= validity_days <= 36500:
            raise ValueError("订阅有效天数必须为 1 至 36500 的整数")
        if not isinstance(code, str) or not re.fullmatch(r"[!-~]{3,128}", code):
            raise ValueError("兑换码必须为 3 至 128 个可打印 ASCII 字符，且不含空格")
        key = self._idempotency_key(idempotency_key)
        self._validate_note(note, "兑换备注", minimum=0)
        return await self.request("POST", "/api/v1/admin/redeem-codes/create-and-redeem",
                                  json={"code": code, "type": "subscription", "value": validity_days,
                                        "user_id": user_id, "group_id": group_id, "validity_days": validity_days,
                                        "notes": note}, headers={"Idempotency-Key": key})

    @staticmethod
    def _validate_note(note: str, label: str, *, minimum: int = 1) -> None:
        if not isinstance(note, str) or not minimum <= len(note) <= 200 or re.search(r"[\x00-\x1f\x7f-\x9f]", note):
            raise ValueError(f"{label}必须为 {minimum} 至 200 个字符，且不含控制字符")

    @staticmethod
    def _idempotency_key(value: str) -> str:
        if not isinstance(value, str) or not value or len(value) > 128 or any(ord(character) < 33 or ord(character) > 126 for character in value):
            raise ValueError("Idempotency-Key 必须为 1 至 128 个可打印 ASCII 字符，且不含空格")
        return value

    @staticmethod
    def _finite_number(value: Any) -> bool:
        try:
            return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) and math.isfinite(value)
        except OverflowError:
            # An integer too large for a float (e.g. a JSON integer of hundreds of digits) is not a usable amount.
            return False

    @classmethod
    def _positive_number(cls, value: Any, label: str) -> float:
        if not cls._finite_number(value) or value <= 0:
            raise ValueError(f"{label}必须为有限正数")
        return float(value)

    async def get_user(self, user_id: int) -> dict[str, Any]:
        return await self.request("GET", f"/api/v1/admin/users/{self._id(user_id)}")

    async def set_schedulable(self, account_id: int, enabled: bool) -> dict[str, Any]:
        if type(enabled) is not bool:
            raise ValueError("schedulable 必须为布尔值")
        return await self.request("POST", f"/api/v1/admin/accounts/{self._id(account_id)}/schedulable", json={"schedulable": enabled})

    async def set_user_status(self, user_id: int, status: str) -> dict[str, Any]:
        if status not in {"active", "disabled"}:
            raise ValueError("用户状态必须是 active 或 disabled")
        return await self.request("PUT", f"/api/v1/admin/users/{self._id(user_id)}", json={"status": status})

    async def settings(self) -> dict[str, Any]:
        payload = await self.request("GET", "/api/v1/admin/settings")
        if not isinstance(payload, dict):
            raise UpstreamError("sub2api 设置响应不兼容")
        return payload

    async def update_menus(self, menu_items: list[dict[str, Any]]) -> Any:
        # The audited upstream supports omittedSettingKeys. Older servers must
        # not use this operation until their partial-settings semantics pass CI.
        return await self.request("PUT", "/api/v1/admin/settings", json={"custom_menu_items": menu_items})

    def _dates(self, start_date: str, end_date: str) -> dict[str, str]:
        if date.fromisoformat(start_date) > date.fromisoformat(end_date):
            raise ValueError("开始日期不得晚于结束日期")
        return {"start_date": start_date, "end_date": end_date, "timezone": self.timezone}

    async def models(self, start_date: str, end_date: str, token: str | None = None, group_id: int | None = None,
                     *, balance_only: bool = False) -> dict[str, Any]:
        path = "/api/v1/usage/dashboard/models" if token is not None else "/api/v1/admin/dashboard/models"
        params = self._dates(start_date, end_date)
        if group_id is not None:
            params["group_id"] = self._id(group_id)
        if balance_only:
            # Dashboard ignores an absent or overflowing group_id. Never widen a
            # balance-only price comparison to all groups, including private ones.
            if group_id is None or group_id >= 2**63:
                raise ValueError("按余额统计模型用量必须指定有效分组")
            # A group may have been a subscription group earlier in the selected period.
            params["billing_type"] = 0  # sub2api BillingTypeBalance, on the usage record itself
        return await self.request("GET", path, params=params, token=token)

    async def ranking(self, start_date: str, end_date: str, limit: int = 50) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("排名数量必须在 1 至 100 之间")
        return await self.request("GET", "/api/v1/admin/dashboard/users-ranking", params={**self._dates(start_date, end_date), "limit": limit})

    async def user_breakdown(self, start_date: str, end_date: str, timezone: str | None = None,
                             *, sort_by: str = "actual_cost") -> list[dict[str, Any]]:
        """Per-user usage with token splits for the portal ranking page.

        One request whose result upstream caps at USER_BREAKDOWN_LIMIT rows, so
        the caller must treat a capped list as possibly incomplete. Only
        whitelisted fields leave this adapter: never cost or account_cost.
        """
        self._check_usage_limit()
        if sort_by not in ("actual_cost", "total_tokens"):
            raise ValueError("用户用量排序字段无效")
        zone = timezone or self.timezone
        ZoneInfo(zone)
        params = {**self._dates(start_date, end_date), "timezone": zone, "sort_by": sort_by, "limit": USER_BREAKDOWN_LIMIT}
        payload = await self.request("GET", "/api/v1/admin/dashboard/user-breakdown", params=params)
        if not isinstance(payload, dict) or not isinstance(payload.get("users"), list):
            raise UpstreamError("sub2api 用户用量明细响应不兼容")
        rows = []
        for item in payload["users"]:
            # type() is exact on purpose: a bool is not a count, and NaN or inf is not a cost.
            # Upstream reports usage without a user as user_id 0 (COALESCE(ul.user_id, 0)); the
            # caller's eligibility filter drops it, so 0 is a valid row here and only negatives are not.
            if (not isinstance(item, dict) or type(item.get("user_id")) is not int or item["user_id"] < 0
                    or any(type(item.get(key)) is not int or item[key] < 0 for key in USER_BREAKDOWN_COUNTS)
                    or not self._finite_number(item.get("actual_cost")) or item["actual_cost"] < 0):
                raise UpstreamError("sub2api 用户用量明细响应不兼容")
            email = item.get("email")
            rows.append({"user_id": item["user_id"], "email": email if isinstance(email, str) else "",
                         **{key: item[key] for key in USER_BREAKDOWN_COUNTS}, "actual_cost": float(item["actual_cost"])})
        return rows

    async def profile(self, token: str) -> dict[str, Any]:
        return await self.request("GET", "/api/v1/user/profile", token=token)

    async def user_announcements(self, token: str) -> list[dict[str, Any]]:
        """Announcements the member behind this JWT can see right now, read with the
        member's own credentials and including ones already read. Upstream answers only
        active announcements inside their time window whose targeting matches this member,
        so a drafted, archived, expired or re-targeted announcement leaves the list; that
        membership is the whole eligibility signal polls verify against. Only the fields
        the caller re-matches leave this adapter."""
        rows = await self.request("GET", "/api/v1/announcements", token=token)
        if not isinstance(rows, list):
            raise UpstreamError("sub2api 公告列表响应不兼容")
        seen: set[int] = set()
        items: list[dict[str, Any]] = []
        for row in rows:
            if (not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0
                    or row["id"] in seen or not isinstance(row.get("content"), str)):
                raise UpstreamError("sub2api 公告列表响应不兼容")
            seen.add(row["id"])
            items.append({"id": row["id"], "content": row["content"]})
        return items

    async def search_announcements(self, search: str, max_pages: int = 5) -> list[dict[str, Any]]:
        """Every hit of the admin announcement list's title-or-content contains filter for
        one fixed marker text. The filter only narrows: a hit can match the title or any
        substring, so the caller must re-match the exact standalone marker line and the
        status itself. A result that cannot be read completely within ``max_pages`` proves
        nothing about uniqueness, so it fails with 409 rather than returning a truncated
        truth; transport and envelope failures keep their usual meaning."""
        if not isinstance(search, str) or not 1 <= len(search) <= 200:
            raise ValueError("公告搜索词必须为 1 至 200 个字符")
        if type(max_pages) is not int or not 1 <= max_pages <= 100:
            raise ValueError("公告搜索分页上限必须在 1 至 100 之间")
        rows: list[dict[str, Any]] = []
        seen: set[int] = set()
        expected_total: int | None = None
        for page in range(1, max_pages + 1):
            payload = await self.request("GET", "/api/v1/admin/announcements",
                                         params={"page": page, "page_size": 100, "search": search})
            if (not isinstance(payload, dict) or not isinstance(payload.get("items"), list)
                    or type(payload.get("total")) is not int or payload["total"] < 0 or len(payload["items"]) > 100):
                raise UpstreamError("sub2api 公告搜索响应不兼容")
            total = payload["total"]
            if total > max_pages * 100:
                raise UpstreamError("sub2api 公告搜索结果过多，无法确认唯一性", 409)
            if expected_total is None:
                expected_total = total
            if expected_total != total:
                raise UpstreamError("sub2api 公告搜索在读取期间发生变化，请重试")
            if "page" in payload and payload["page"] != page:
                raise UpstreamError("sub2api 公告搜索返回了错误的页码")
            for item in payload["items"]:
                if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0 or item["id"] in seen
                        or not isinstance(item.get("content"), str) or not isinstance(item.get("status"), str)):
                    raise UpstreamError("sub2api 公告搜索响应不兼容")
                seen.add(item["id"])
                rows.append({"id": item["id"], "status": item["status"], "content": item["content"]})
            if len(rows) > total:
                raise UpstreamError("sub2api 公告搜索分页对象数与总数不一致")
            if len(rows) == total:
                return rows
            if not payload["items"]:
                raise UpstreamError("sub2api 公告搜索分页提前结束")
        raise UpstreamError("sub2api 公告搜索分页不完整，无法确认唯一性", 409)

    async def standard_user_mode(self, token: str, owner_id: int) -> bool:
        """Only the current-user endpoint includes the sidebar's run_mode, not /user/profile."""
        data = await self.request("GET", "/api/v1/auth/me", token=token)
        return (isinstance(data, dict) and type(data.get("id")) is int and data["id"] == owner_id
                and data.get("run_mode") == "standard")

    async def user_key_group_ids(self, token: str, owner_id: int) -> set[int]:
        """Bindings from the viewer's API Keys page, not the names (or secrets) of the keys.
        Inactive keys can have billable history too. Never cache bindings or use a management key."""
        self._id(owner_id)
        rows = await self._list('/api/v1/keys', token=token, fields=('user_id', 'group_id'))
        groups = set()
        for row in rows:
            if type(row['user_id']) is not int or row['user_id'] != owner_id:
                raise UpstreamError('上游 API Key 归属响应不一致')
            gid = row['group_id']
            if gid is None:  # upstream allows unbound keys
                continue
            if type(gid) is not int or gid <= 0:
                raise UpstreamError('上游 API Key 分组响应不兼容')
            groups.add(gid)
        return groups

    async def user_key_group(self, token: str, key_id: int, owner_id: int) -> int | None:
        """The group one of the caller's API keys is bound to right now, or None for an
        unbound key. Read from the user-scoped key detail with the caller's own JWT; no
        management key is involved and nothing else of the response survives, least of all
        the key. ``owner_id`` is the identity just verified for this token: upstream answers
        another user's key with 404, and a response naming anybody else is not found here
        either. An unreadable or self-contradicting response stops the caller."""
        self._id(key_id)
        self._id(owner_id)
        row = await self.request("GET", f"/api/v1/keys/{key_id}", token=token)
        if not isinstance(row, dict):
            raise UpstreamError("sub2api 密钥详情响应不兼容，未读取分组")
        # type() is exact: a bool is not an ID, and an unbound key is a JSON null.
        if type(row.get("id")) is not int or row["id"] != key_id or type(row.get("user_id")) is not int or row["user_id"] <= 0:
            raise UpstreamError("sub2api 密钥详情响应不兼容，未读取分组")
        if row["user_id"] != owner_id:
            raise UpstreamError("sub2api 密钥不存在或不属于当前用户", 404)
        # The upstream DTO always sends group_id, explicitly null for an unbound key.
        if "group_id" not in row:
            raise UpstreamError("sub2api 密钥分组响应不完整，未读取分组")
        group_id = row["group_id"]
        if group_id is not None and (type(group_id) is not int or group_id <= 0):
            raise UpstreamError("sub2api 密钥分组响应不兼容，未读取分组")
        group = row.get("group")
        if group is not None and (not isinstance(group, dict) or type(group.get("id")) is not int or group["id"] != group_id):
            raise UpstreamError("sub2api 密钥分组响应不一致，未读取分组")
        return group_id

    async def available_group_rows(self, token: str, accept_language: str | None = None) -> list[dict[str, Any]]:
        # With an interface language sub2api answers with each group's name in that language,
        # as its own frontend asks for it.
        rows = await self.request("GET", "/api/v1/groups/available", token=token, accept_language=accept_language)
        if not isinstance(rows, list) or any(not isinstance(row, dict) or type(row.get("id")) is not int
                                             or row["id"] <= 0 for row in rows):
            raise UpstreamError("上游可用分组响应不兼容")
        fields = ("id", "name", "platform", "status", "rate_multiplier", "subscription_type")
        return [{key: row.get(key) for key in fields}
                | ({"is_exclusive": row["is_exclusive"]} if "is_exclusive" in row else {}) for row in rows]

    async def available_groups(self, token: str) -> set[int]:
        return {row["id"] for row in await self.available_group_rows(token) if row.get("status") == "active"}

    async def list_models(self, api_key: str) -> list[dict[str, Any]]:
        """Model ids the gateway advertises to one ordinary key, exactly as clients of that
        key's group see them (account mappings, group allowlist and platform defaults applied).

        GET /v1/models passes the gateway's usual key authentication, so upstream may refresh
        the key's last-used time, but it is not an inference request and books no usage. Only
        names are returned, plus reasoning efforts where the gateway itself states them.
        """
        if not isinstance(api_key, str) or not api_key.strip():
            raise UpstreamError("缺少分组模型 Key", 401)
        payload = await self.request("GET", "/v1/models", token=api_key)
        # An OpenAI-style list is {data: [{id}]}; a pinned Codex manifest is {models: [{slug}]}.
        rows = next((payload.get(key) for key in ("data", "models") if isinstance(payload.get(key), list)), None)
        if rows is None:
            raise UpstreamError("sub2api 模型清单响应不兼容")
        models: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            name = row.get("id") or row.get("slug") if isinstance(row, dict) else None
            if not isinstance(name, str) or not name.strip() or len(name) > MODEL_NAME_LIMIT:
                raise UpstreamError("sub2api 模型清单响应不兼容")
            name = name.strip()
            if name in seen:
                continue
            seen.add(name)
            models.append({"name": name, **self.listed_efforts(row)})
        return models

    @staticmethod
    def listed_efforts(row: dict[str, Any]) -> dict[str, Any]:
        """Reasoning efforts the gateway states for one listed model. Grok lists carry
        reasoningEfforts [{value, default}]; a Codex manifest carries supported_reasoning_levels
        [{effort}] with default_reasoning_level. Anything else states nothing."""
        levels: Any = row.get("supported_reasoning_efforts")
        default: Any = None
        for key, field in (("reasoningEfforts", "value"), ("supported_reasoning_levels", "effort")):
            options = row.get(key)
            if isinstance(options, list):
                levels = [item.get(field) if isinstance(item, dict) else item for item in options]
                default = next((item.get(field) for item in options if isinstance(item, dict) and item.get("default") is True), None)
                break
        manifest_default = row.get("default_reasoning_level")
        if default is None:
            if isinstance(manifest_default, dict):
                default = manifest_default.get("effort")
            elif isinstance(manifest_default, str):
                default = manifest_default  # Codex manifests also use a bare level, e.g. v0.2.29.
        if not isinstance(levels, list):
            return {}
        known = {level for level in levels if isinstance(level, str)}
        efforts = [level for level in REASONING_EFFORT_ORDER if level in known]
        if not efforts:
            return {}
        return {"efforts": efforts, **({"default": default} if default in efforts else {})}

    async def admin_model_keys(self) -> list[dict[str, Any]]:
        """Usable ordinary keys owned by the administrator, each bound to one group. For
        server-side use only: a caller must never send them to a browser."""
        return await self._benchmark_keys()

    async def benchmark_completion(self, api_key: str, model: str, prompt: str) -> dict[str, Any]:
        """One bounded OpenAI-compatible request, authenticated by a user key."""
        return await self.request("POST", "/v1/chat/completions", token=api_key, json={"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 256, "stream": False})

    async def model_key_owner(self, admin_user_id: int | None = None) -> int:
        binding = self.base_url, self.binding_generation
        # The compliance status belongs to the authenticated key's actual admin
        # actor. Do not guess an administrator from a user list or supplied ID.
        status = await self.request("GET", "/api/v1/admin/compliance")
        if not isinstance(status, dict) or status.get("required") is not False:
            raise UpstreamError("请先在 sub2api 管理界面完成部署与运营确认，再读取管理员的模型密钥", 423)
        acknowledgement = status.get("acknowledgement")
        owner_id = acknowledgement.get("admin_user_id") if isinstance(acknowledgement, dict) else None
        if type(owner_id) is not int or owner_id <= 0:
            raise UpstreamError("无法确认管理凭证对应的管理员身份，已停止模型检测")
        if admin_user_id is not None and admin_user_id != owner_id:
            raise UpstreamError("所选管理员与管理凭证对应身份不一致", 403)
        if binding != (self.base_url, self.binding_generation):
            raise UpstreamError('原站连接已变更，请重试', 409)
        owner = await self.get_user(owner_id)
        if binding != (self.base_url, self.binding_generation):
            raise UpstreamError('原站连接已变更，请重试', 409)
        if (not isinstance(owner, dict) or type(owner.get('id')) is not int or owner['id'] != owner_id
                or owner.get('role') != 'admin' or owner.get('status') != 'active'):
            raise UpstreamError("管理凭证对应用户不是有效管理员，已停止模型检测", 403)
        return owner_id

    def _business_keys(self, keys, owner_id):
        groups, reserved = self.probe_resources() if self.probe_resources else (set(), set())
        return [k for k in self._usable_benchmark_keys(keys, owner_id)
                if k['group_id'] not in groups and k['id'] not in reserved]

    async def _benchmark_keys(self, admin_user_id: int | None = None) -> list[dict[str, Any]]:
        owner_id = await self.model_key_owner(admin_user_id)
        keys = await self._list(f"/api/v1/admin/users/{owner_id}/api-keys")
        return self._business_keys(keys, owner_id)

    async def probe_key(self, key_id: int, group_id: int, owner_id: int) -> str:
        """Resolve only a registered group/key pair. Do not scan all of an admin's keys per probe."""
        self._id(key_id)
        self._id(group_id)
        self._id(owner_id)
        if not self.probe_owns or not self.probe_owns(owner_id, group_id, key_id):
            raise UpstreamError('指纹验证资源未登记或归属不符', 409)
        binding = self.base_url, self.binding_generation
        await self.model_key_owner(owner_id)
        page = await self.request('GET', f'/api/v1/admin/groups/{group_id}/api-keys',
                                  params={'page': 1, 'page_size': 2})
        if binding != (self.base_url, self.binding_generation) or not self.probe_owns(owner_id, group_id, key_id):
            raise UpstreamError('原站连接或测试资源已变更，请重试', 409)
        rows = page.get('items') if isinstance(page, dict) else None
        if (isinstance(rows, list) and len(rows) == 1 and type(page.get('total')) is int and page['total'] == 1
                and page.get('total_is_lower_bound', False) is False
                and self.usable_probe_key(rows[0], key_id, group_id, owner_id)):
            return rows[0]['key']
        raise UpstreamError('无法核实指纹验证专用 Key，请检查测试分组和密钥', 409)

    @classmethod
    def usable_probe_key(cls, row, key_id, group_id, owner_id):
        """Also usable for readback before registering a repaired key. Never returns the key."""
        return (isinstance(row, dict) and type(row.get('id')) is int and row['id'] == key_id
                and type(row.get('user_id')) is int and type(row.get('group_id')) is int
                and row['group_id'] == group_id and bool(cls._usable_benchmark_keys([row], owner_id))
                and '*' not in row['key'])

    @staticmethod
    def _usable_benchmark_keys(keys: list[dict[str, Any]], owner_id: int) -> list[dict[str, Any]]:
        usable = []
        now = datetime.now(timezone.utc)
        for key in keys:
            if key.get("user_id") != owner_id or key.get("status") != "active" or not isinstance(key.get("key"), str) or not key["key"].strip():
                continue
            group_id = key.get("group_id")
            if type(group_id) is not int or group_id <= 0:
                continue  # a caller must select the exact billed group
            group = key.get("group")
            if group is not None and (not isinstance(group, dict) or group.get("id") != group_id or group.get("status") not in {None, "active"}):
                continue
            if key.get("expires_at"):
                try:
                    expiry = datetime.fromisoformat(key["expires_at"].replace("Z", "+00:00"))
                    if expiry.tzinfo is None or expiry <= now:
                        continue
                except (ValueError, TypeError, AttributeError):
                    continue
            try:
                quota = float(key.get("quota", 0))
                quota_used = float(key.get("quota_used", 0))
                if quota > 0 and quota_used >= quota:
                    continue
            except (ValueError, TypeError):
                continue
            usable.append(key)
        return usable

    async def benchmark_keys(self, admin_user_id: int | None = None) -> list[dict[str, Any]]:
        """Return selectable key/group metadata. Never return raw credentials."""
        keys = await self._benchmark_keys(admin_user_id)
        return self._benchmark_options(keys)

    async def benchmark_key(self, key_id: int, group_id: int, admin_user_id: int | None = None) -> str:
        """Resolve a selected, owned, active ordinary key for server-side use."""
        self._id(key_id)
        self._id(group_id)
        keys = await self._benchmark_keys(admin_user_id)
        for key in keys:
            if key["id"] == key_id and key["group_id"] == group_id:
                return key["key"]
        raise UpstreamError("所选分组没有匹配的有效管理员模型密钥，请在 sub2api 创建或启用后重试", 404)

    async def _user_benchmark_keys(self, token: str) -> list[dict[str, Any]]:
        owner = await self.profile(token)
        owner_id = owner.get("id") if isinstance(owner, dict) else None
        if type(owner_id) is not int or owner_id <= 0 or owner.get("status") != "active":
            raise UpstreamError("当前用户身份无效或已被禁用，已停止模型检测", 401)
        keys = await self._list("/api/v1/keys", token=token)
        return self._business_keys(keys, owner_id)

    async def user_benchmark_keys(self, token: str) -> list[dict[str, Any]]:
        """Selectable ordinary keys belonging to the verified embedded user."""
        return self._benchmark_options(await self._user_benchmark_keys(token))

    async def user_benchmark_key(self, token: str, key_id: int, group_id: int) -> str:
        """Resolve only this user's exact selected key and billed group."""
        self._id(key_id)
        self._id(group_id)
        for key in await self._user_benchmark_keys(token):
            if key["id"] == key_id and key["group_id"] == group_id:
                return key["key"]
        raise UpstreamError("所选分组没有匹配的本人有效模型密钥，请在 sub2api 创建或启用后重试", 404)

    @staticmethod
    def _benchmark_options(keys: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"id": key["id"], "name": key.get("name", ""), "group_id": key["group_id"], "group_name": (key.get("group") or {}).get("name", "")} for key in keys]

    @staticmethod
    def _id(value: int) -> int:
        if type(value) is not int or value <= 0:
            raise ValueError("ID 必须是正整数")
        return value

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    async def payment_enabled(self) -> bool | None:
        """Whether sub2api's own settings say online payment is on. None when the field is
        missing or not a boolean: unknown is neither disabled nor zero income."""
        enabled = (await self.settings()).get("payment_enabled")
        return enabled if type(enabled) is bool else None

    async def payment_orders(self, max_pages: int = ORDER_MAX_PAGES) -> list[dict[str, Any]]:
        """Every payment order, newest first, from the read-only GET /api/v1/admin/payment/orders.

        Upstream returns at most 100 rows a page, sorts by creation time and ignores date
        filters, so the whole list is walked inside a page bound and refused when it changes,
        repeats or ends early. Amounts keep the exact decimal text of the response. Only the
        fields the cash book needs leave this method: no trade numbers, redeem codes, payment
        URLs or payer details. The caller maps paid_at to the site's calendar.
        A list that cannot be read completely is a conflict (409), telling it apart from an
        unreachable upstream, which request() reports with 502."""
        if type(max_pages) is not int or not 1 <= max_pages <= 1000:
            raise ValueError("订单分页上限必须在 1 至 1000 之间")
        orders: list[dict[str, Any]] = []
        seen: set[int] = set()
        expected_total: int | None = None
        previous: datetime | None = None
        for page in range(1, max_pages + 1):
            payload = await self.request("GET", "/api/v1/admin/payment/orders", params={"page": page, "page_size": ORDER_PAGE_SIZE}, exact=True)
            if (not isinstance(payload, dict) or not isinstance(payload.get("items"), list)
                    or type(payload.get("total")) is not int or payload["total"] < 0 or len(payload["items"]) > ORDER_PAGE_SIZE):
                raise UpstreamError("sub2api 订单分页响应不兼容，已停止同步", 409)
            if expected_total is None:
                expected_total = payload["total"]
            if expected_total != payload["total"]:
                raise UpstreamError("sub2api 订单列表在读取期间发生变化，请重试", 409)
            pages = max(1, (expected_total + ORDER_PAGE_SIZE - 1) // ORDER_PAGE_SIZE)
            if (type(payload.get("page")) is not int or payload["page"] != page
                    or type(payload.get("page_size")) is not int or payload["page_size"] != ORDER_PAGE_SIZE
                    or type(payload.get("pages")) is not int or payload["pages"] != pages or pages > max_pages
                    or len(payload["items"]) != min(ORDER_PAGE_SIZE, expected_total - len(orders))):
                raise UpstreamError("sub2api 订单分页不完整或超出上限，已停止同步", 409)
            for item in payload["items"]:
                if not isinstance(item, dict) or type(item.get("id")) is not int or not 0 < item["id"] < 2**63 or item["id"] in seen:
                    raise UpstreamError("sub2api 订单缺少唯一 ID 或分页出现重复，请重试", 409)
                seen.add(item["id"])
                # Newest first: a newer order after an older one means rows shifted under the scan.
                created = _order_time(item.get("created_at"))
                if created is not None:
                    if previous is not None and created > previous:
                        raise UpstreamError("sub2api 订单列表在读取期间发生变化，请重试", 409)
                    previous = created
                orders.append({"id": item["id"], **{field: item.get(field) for field in ORDER_FIELDS}})
            if len(orders) > expected_total:
                raise UpstreamError("sub2api 订单分页对象数与总数不一致，请重试", 409)
            if len(orders) == expected_total:
                return orders
            if not payload["items"]:
                raise UpstreamError("sub2api 订单分页提前结束，已停止同步", 409)
        raise UpstreamError("sub2api 订单数量超过安全上限，未返回完整列表", 409)

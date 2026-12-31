"""Whole-site usage for rewards and the live ranking. Never cache a partial read."""

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from time import monotonic
from zoneinfo import ZoneInfo

from .upstream import Upstream, UpstreamError

_INCOMPLETE = "sub2api 月度用量与汇总不一致或数据尚未同步，请在 30 秒后重试"
_INVALID = "sub2api 月度用量缺少有效金额或用量，已停止统计"
_DAY = timedelta(days=1)


def _integer(value, minimum=0):
    if type(value) is not int or not minimum <= value < 2**63:
        raise UpstreamError(_INVALID)
    return value


@dataclass(frozen=True)
class _Usage:
    requests: int = 0
    tokens: int = 0
    cost: Decimal = Decimal(0)

    @classmethod
    def parse(cls, requests, tokens, cost):
        if not Upstream._finite_number(cost) or cost < 0 or (cost and float(cost) == 0):
            raise UpstreamError(_INVALID)
        return cls(_integer(requests), _integer(tokens), Decimal(str(cost)))

    def __add__(self, other):
        return _Usage(self.requests + other.requests, self.tokens + other.tokens, self.cost + other.cost)

    def agrees(self, other):
        # SQL sums decimal(20,10), but each independently aggregated value is
        # serialized as float64. Tolerate only that conversion, never round ranks.
        return (self.requests == other.requests and self.tokens == other.tokens and
                abs(self.cost - other.cost) <= max(self.cost, other.cost) * Decimal('5e-16'))

    def precedes(self, other):
        if self.requests == other.requests:
            return self.agrees(other)
        return self.requests < other.requests and self.tokens <= other.tokens and self.cost <= other.cost


def _rows(payload, params, field):
    if (not isinstance(payload, dict) or not isinstance(payload.get(field), list)
            or any(payload.get(key) != params[key] for key in ('start_date', 'end_date'))
            or ('timezone' in payload and payload['timezone'] != params['timezone'])
            or any(not isinstance(item, dict) for item in payload[field])):
        raise UpstreamError("sub2api 月度用量响应不完整或日期不符")
    return payload[field]


def _trend(payload, params):
    rows = _rows(payload, params, 'trend')
    if payload.get('granularity') != 'month':
        raise UpstreamError("sub2api 月度用量统计粒度不兼容")
    # TO_CHAR uses the DB session zone, not necessarily the requested zone.
    # The half-open query can straddle adjacent calendar months in that zone.
    first = date.fromisoformat(params['start_date'])
    last = date.fromisoformat(params['end_date'])
    buckets = {(first - _DAY).isoformat()[:7], (last + _DAY).isoformat()[:7], params['start_date'][:7]}
    seen, totals = set(), {}
    for row in rows:
        uid, bucket = _integer(row.get('user_id'), 1), row.get('date')
        if not isinstance(bucket, str) or bucket not in buckets or (uid, bucket) in seen:
            raise UpstreamError("sub2api 用户月度用量分桶重复或日期不符")
        seen.add((uid, bucket))
        point = _Usage.parse(_integer(row.get('requests'), 1), row.get('tokens'), row.get('actual_cost'))
        totals[uid] = totals.get(uid, _Usage()) + point
    return totals


def _business(payload, params, expected, excluded):
    seen, total, kept = set(), _Usage(), _Usage()
    for row in _rows(payload, params, 'groups'):
        gid = _integer(row.get('group_id'))  # 0 denotes ungrouped usage
        if gid in seen:
            raise UpstreamError("sub2api 用户分组用量出现重复")
        seen.add(gid)
        group = _Usage.parse(_integer(row.get('requests'), 1), row.get('total_tokens'), row.get('actual_cost'))
        total += group
        if gid not in excluded:
            kept += group
    if not total.agrees(expected):
        raise UpstreamError(_INCOMPLETE)
    # Preserve the trend amount if there was no probe traffic; otherwise sum
    # business groups directly rather than subtracting two rounded amounts.
    return kept if seen & excluded else expected


class MonthlyUsage:
    def __init__(self, upstream: Upstream):
        self.upstream = upstream
        # Separate slots: a live read must never satisfy a settlement, even
        # with exactly the same date window on the last day of the month.
        self.cache = {}
        self.locks = {False: asyncio.Lock(), True: asyncio.Lock()}

    def _binding(self):
        return self.upstream.base_url, self.upstream.binding_generation

    def _groups(self):
        groups = self.upstream.probe_groups() if self.upstream.probe_groups else {}
        return {_integer(owner, 1): frozenset(_integer(gid, 1) for gid in ids)
                for owner, ids in groups.items() if ids}

    async def read(self, start_date, end_date, timezone, user_count, *, live):
        first, last = date.fromisoformat(start_date), date.fromisoformat(end_date)
        if first > last or first.replace(day=1) != last.replace(day=1):
            raise ValueError("月度用量必须在同一自然月内")
        zone = ZoneInfo(timezone)
        params = {'start_date': first.isoformat(), 'end_date': last.isoformat(), 'timezone': timezone}
        binding = self._binding()
        async with self.locks[live]:
            groups = self._groups()
            key = binding, params, groups
            if self._binding() != binding:
                raise UpstreamError("原站连接已变更，请重新统计月度用量")
            cached = self.cache.get(live)
            if cached and cached[0] == key and monotonic() < cached[1]:
                return cached[2]

            async def fetch(resource, query):
                result = await self.upstream._monthly_read(resource, query)
                if self._binding() != binding:
                    raise UpstreamError("原站连接已变更，请重新统计月度用量")
                return result

            with localcontext() as ctx:
                ctx.prec = 64  # exact sums of the upstream decimal columns, including multiple buckets
                totals = await self._aggregate(fetch, params, user_count, live, groups, last, zone)
            if self._groups() != groups:
                raise UpstreamError("验证分组已变更，请重新统计月度用量")
            self.cache[live] = key, monotonic() + 30, totals
            return totals

    async def _aggregate(self, fetch, params, user_count, live, groups, last, zone):
        # dashboard includes a fixed 24h on the last day; usage/stats and
        # usage use next local midnight. Isolate a 23/25-hour final day only.
        midnight = datetime.combine(last, datetime.min.time(), zone)
        window = params
        extra, business = {}, {}
        if midnight.utcoffset() != (midnight + _DAY).utcoffset():
            extra, business = await _last_day(fetch, params, groups, last, zone)
            window = dict(params, end_date=(last - _DAY).isoformat())

        async def trend(limit):
            if window['end_date'] < window['start_date']:
                return {}
            query = dict(window, granularity='month', limit=limit)
            result = _trend(await fetch('trend', query), window)
            if len(result) > limit:
                raise UpstreamError(_INCOMPLETE)
            return result

        async def stats():
            data = await fetch('stats', dict(params, nocache='true'))
            if not isinstance(data, dict):
                raise UpstreamError(_INVALID)
            return _Usage.parse(data.get('total_requests'), data.get('total_tokens'), data.get('total_actual_cost'))

        # LIMIT counts distinct users, not buckets. Deleted users can still
        # have usage logs, so allow slack and re-query once if the limit binds.
        limit = max(256, user_count + 64)
        usage = await trend(limit)
        if len(usage) == limit:
            limit = max(100_000, 2 * limit)
            usage = await trend(limit)
            if len(usage) == limit:
                raise UpstreamError(_INCOMPLETE)

        tail = sum(extra.values(), _Usage())
        total = sum(usage.values(), tail)
        site = await stats()
        if not total.agrees(site):
            if not live or not total.precedes(site):
                raise UpstreamError(_INCOMPLETE)
            # A live trend may be cached for 30s while new requests arrive.
            # Bracket one wider read with real-time totals instead of trusting
            # an arbitrary shortfall (which could also be silent truncation).
            limit *= 2
            usage = await trend(limit)
            total = sum(usage.values(), tail)
            if len(usage) == limit or not site.precedes(total) or not total.precedes(await stats()):
                raise UpstreamError(_INCOMPLETE)

        for uid, excluded in groups.items():
            if uid in usage:
                data = await fetch('groups', dict(window, user_id=uid))
                usage[uid] = _business(data, window, usage[uid], excluded)
        for uid, day in business.items():
            usage[uid] = usage.get(uid, _Usage()) + day
        return usage


async def _last_day(fetch, params, groups, last, zone):
    """DST exception only. Bound requests under the scheduler lock; fail closed on overflow."""
    totals, kept, seen = {}, {}, set()
    expected = None
    size, max_pages = 1000, 10
    for page in range(1, max_pages + 1):
        data = await fetch('logs', dict(params, start_date=params['end_date'], page=page, page_size=size,
                                        sort_by='created_at', sort_order='asc', exact_total='true'))
        if (not isinstance(data, dict) or not isinstance(data.get('items'), list)
                or data.get('page') != page or data.get('page_size') != size
                or data.get('total_is_lower_bound', False) is not False):
            raise UpstreamError(_INCOMPLETE)
        total = _integer(data.get('total'))
        if total > size * max_pages:
            raise UpstreamError("夏令时切换日用量明细超过安全读取上限，已停止月度统计")
        if expected is None:
            expected = total
        if expected != total or len(data['items']) != min(size, total - len(seen)):
            raise UpstreamError(_INCOMPLETE)
        for row in data['items']:
            if not isinstance(row, dict) or 'group_id' not in row:
                raise UpstreamError(_INVALID)
            ident, uid = _integer(row.get('id'), 1), _integer(row.get('user_id'), 1)
            gid = _integer(row['group_id']) if row['group_id'] is not None else 0
            try:
                at = datetime.fromisoformat(row.get('created_at'))
            except (TypeError, ValueError):
                raise UpstreamError(_INVALID) from None
            if ident in seen or at.tzinfo is None or at.astimezone(zone).date() != last:
                raise UpstreamError(_INCOMPLETE)
            seen.add(ident)
            tokens = sum(_integer(row.get(field)) for field in ('input_tokens', 'output_tokens',
                                                                 'cache_creation_tokens', 'cache_read_tokens'))
            point = _Usage.parse(1, tokens, row.get('actual_cost'))
            totals[uid] = totals.get(uid, _Usage()) + point
            if gid not in groups.get(uid, ()):
                kept[uid] = kept.get(uid, _Usage()) + point
        if len(seen) == total:
            return totals, kept
    raise UpstreamError(_INCOMPLETE)

"""Per-group monthly cost allocation and the break-even multiplier.

Administrators choose one cost basis per public pay-as-you-go group: recorded subscription
prices before discounts (rolling 30 days, or active annual purchases amortized over 12 months),
a fixed yuan amount or monthly subscription budgets.
Reading the estimate never writes to the ledger:

    break-even effective multiplier = monthly fee (yuan) x credits per yuan / sum(cost)
    actual effective multiplier     = sum(actual_cost) / sum(cost)

`cost` is upstream's charge before applying the group/user rate, not the public
catalog price. Use the same balance-only rows for both amounts, summed
as Decimal over every row — including models no reference price exists for.

Configuration is stored per bound site under its own settings key, so a legacy
whole-document pricing PUT can never overwrite it and a rebind never mixes sites. A
share whose cost item is deleted or stops being a valid monthly template is marked
broken inside the very transaction that invalidates it (CostSettings.save calls
invalidate_removed) and stays broken — excluded from every total, never silently
counting as zero — until the administrator explicitly re-associates or removes it.
Cost item ids are single-use upstream of this module, so a deleted item can never be
replaced by another one inheriting the association.
"""

import asyncio
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from fractions import Fraction
from time import monotonic
import hashlib
import json
import math

from fastapi import Depends, Header, HTTPException, Request, Response
from pydantic import Field, model_validator

from .operations import CashbookError
from .pricing_catalog import basis_decimals, comparable_amount, money_text
from .schemas import Input, SubscriptionPlatform
from .store import utcnow
from .subscription_platforms import SUBSCRIPTION_PLATFORMS
from .upstream import UpstreamError, localized_group_name, safe_locale

MAX_CNY = Decimal('1000000000')
CENT = Decimal('0.01')


def _decimal(value):
    """A finite non-negative Decimal of a stored JSON amount, else None. A bool is never one."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number < 0:
        return None
    return number


def _stat_amount(value):
    """One upstream stat operand. Reject bools, non-finite floats and negatives exactly."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number >= 0 else None


def _ratio_text(value: Decimal) -> str:
    # Never round a nonzero target to 0 or let very small usage overflow quantize.
    if 0 < value < Decimal('0.000001'):
        return _plain(value)
    text = format(value, '.6f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def _suggested_multiplier(exact: Fraction) -> str | None:
    # The upstream form takes steps of .001; groups.rate_multiplier is DECIMAL(10,4).
    # Ceiling the displayed six-digit estimate can still leave the fee uncovered.
    steps = max(1, math.ceil(exact * 1000))
    return _plain(Decimal(steps) / 1000) if steps < 1_000_000_000 else None


def _as_decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / value.denominator


def _coverage_text(coverage: Fraction) -> str:
    percent = _as_decimal(coverage * 100)
    rounded = format(percent, '.2f')
    if rounded != '100.00' or coverage == 1:
        return rounded
    # Show two significant digits of a tiny surplus or shortfall rather than
    # reporting 100.00% or printing a repeating decimal (¥299.99/¥300 → 99.9967%).
    gap = _as_decimal(abs(coverage - 1) * 100)
    return format(percent, f'.{1 - gap.adjusted()}f')


def _money(value: Decimal) -> str:
    return format(value.quantize(CENT, rounding=ROUND_HALF_UP), 'f')


def _cost_text(value):
    if value is None:
        return None
    if isinstance(value, Fraction):
        value = _as_decimal(value)
    return money_text(value)


def _plain(value: Decimal) -> str:
    """Canonical plain decimal text without exponent or trailing fraction zeros."""
    text = format(value, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class CostShare(Input):
    cost_id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,64}$')
    percent: Decimal = Field(gt=0, le=100, max_digits=7, decimal_places=2)


class PlatformShare(Input):
    platform: SubscriptionPlatform
    percent: Decimal = Field(gt=0, le=100, max_digits=7, decimal_places=2)
    # Omission by an old client inherits the platform's cycle, even when linking a new group.
    annual: bool = Field(default=False, strict=True)


class GroupCostWrite(Input):
    """A complete replacement of one group's allocation. No source means unlink."""
    group_id: int = Field(gt=0, lt=2**63, strict=True)
    fixed_cny: Decimal | None = Field(default=None, gt=0, le=MAX_CNY, decimal_places=2)
    shares: list[CostShare] = Field(default_factory=list, max_length=50)
    platforms: list[PlatformShare] = Field(default_factory=list, max_length=len(SUBSCRIPTION_PLATFORMS))
    # Kept for old consoles only. These values never determine coverage or publication.
    lower_multiplier: Decimal | None = Field(default=None, ge=0, le=10**9, decimal_places=6)
    upper_multiplier: Decimal | None = Field(default=None, gt=0, le=10**9, decimal_places=6)
    public_meter: bool = Field(default=False, strict=True)
    public_details: bool = Field(default=False, strict=True)

    @model_validator(mode='after')
    def distinct_costs(self):
        sources = sum((self.fixed_cny is not None, bool(self.shares), bool(self.platforms)))
        if sources > 1:
            raise ValueError('订阅原价、固定月费和订阅预算只能选择一种')
        if (len({s.cost_id for s in self.shares}) != len(self.shares)
                or len({s.platform for s in self.platforms}) != len(self.platforms)):
            raise ValueError('同一来源在一个分组内只能分摊一次')
        low, high = self.lower_multiplier, self.upper_multiplier
        if low is not None or high is not None:
            if not sources or low is None or high is None or low >= high:
                raise ValueError('请配置分组成本，并填写从小到大的倍率上下限')
        if self.public_meter and not sources:
            raise ValueError('请先配置分组成本再展示回本倍率')
        if self.public_details and not self.public_meter:
            raise ValueError('展示经营明细前须先开启回本倍率与状态')
        return self


class GroupCosts:
    def __init__(self, store, costs, site):
        self.store, self.costs = store, costs
        self.site = site
        # Only aggregate usage, never JWTs, permissions, rates or cost data, is shared.
        self._usage = {}
        self._flights = {}

    def _site(self):
        return (self.site() or '').strip().rstrip('/')

    @staticmethod
    def _key(site):
        # Keep the original site key so fixed and monthly subscription budgets survive upgrades.
        return 'group_costs:' + _digest(site)[:32]

    def _document(self, site):
        raw = self.store.get_setting(self._key(site))
        if not isinstance(raw, dict) or not isinstance(raw.get('allocations'), dict):
            return {'allocations': {}}
        return raw

    def _items(self, site):
        """Read the saved cost snapshots only: no per-item receipt or schedule lookups."""
        if site != self._site():
            return {}
        data = self.costs.saved()
        linkable = {}
        for row in data.get('cost_items', []):
            if (not isinstance(row, dict) or not row.get('cost_id') or row.get('period') != 'month'
                    or row.get('category') != 'subscription' or row.get('currency') not in ('CNY', 'USD')):
                continue
            amount = _decimal(row.get('cny_amount'))
            if amount is not None and 0 < amount <= MAX_CNY:
                linkable[row['cost_id']] = {'cost_id': row['cost_id'], 'name': str(row.get('name') or ''), 'cny_amount': amount}
        return linkable

    def _shares_of(self, entry):
        shares = entry.get('shares')
        return [share for share in shares if isinstance(share, dict)] if isinstance(shares, list) else []

    @classmethod
    def invalidate_removed(cls, store, site, removed_ids):
        """Part of CostSettings.save's transaction, never a side effect of viewing analytics.
        A month → year → month change between two reads must still require a new link."""
        if not removed_ids:
            return
        key = cls._key(site)
        document = store.get_setting(key, {})
        allocations = document.get('allocations') if isinstance(document, dict) else None
        if not isinstance(allocations, dict):
            return
        changed = False
        for entry in allocations.values():
            if not isinstance(entry, dict) or not isinstance(entry.get('shares'), list):
                continue
            for share in entry['shares']:
                if isinstance(share, dict) and share.get('cost_id') in removed_ids and not share.get('broken'):
                    share['broken'] = True
                    changed = True
        if changed:
            store._db.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(document, ensure_ascii=False), key))

    def _span(self):
        today = self.costs._today()
        return (today - timedelta(days=29)).isoformat(), today.isoformat()

    def _snapshot(self, site):
        start, end = self._span()
        paid = self.costs.book.subscription_payments(site, start, end, include_annual=True)
        subscriptions = []
        for key, name in SUBSCRIPTION_PLATFORMS.items():
            row = paid.get(key, {})
            subscriptions.append({'platform': key, 'name': name,
                                  'paid_cny': _money(row['paid_cny']) if row.get('entries') else None,
                                  'entries': row.get('entries', 0),
                                  'annual_paid_cny': _money(row['annual_paid_cny']) if row.get('annual_entries') else None,
                                  'annual_entries': row.get('annual_entries', 0)})
        return self._document(site), self._items(site), {
            'start_date': start, 'end_date': end, 'subscriptions': subscriptions,
            'annual_start_date': self.costs.book.annual_payment_start(end)}

    @staticmethod
    def _share_effective(share, linkable):
        return not share.get('broken') and share.get('cost_id') in linkable

    def _project(self, document, linkable, groups, payments):
        """The management API projection. Broken shares keep their configured percent and
        carry invalid: true so the console can offer re-association or removal; they enter
        no total. Allocations of groups upstream no longer lists stay visible: only the
        administrator unlinks them, never a cleanup pass."""
        annual = set(document.get('annual_platforms', []))
        allocations = []
        for key in sorted(document['allocations'], key=lambda text: (0, int(text)) if text.isdigit() else (1, 0)):
            entry = document['allocations'][key]
            if not isinstance(entry, dict) or not key.isdigit():
                continue
            fixed = _decimal(entry.get('fixed_cny'))
            shares = []
            for share in self._shares_of(entry):
                percent = _decimal(share.get('percent'))
                cost_id = share.get('cost_id')
                if percent is None or not isinstance(cost_id, str):
                    continue
                row = {'cost_id': cost_id, 'percent': _plain(percent)}
                if not self._share_effective(share, linkable):
                    row['invalid'] = True
                shares.append(row)
            allocations.append({'group_id': int(key),
                                'fixed_cny': _money(fixed) if fixed is not None else None,
                                'shares': shares, 'platforms': [dict(p, annual=True) if p['platform'] in annual else p
                                                              for p in entry.get('platforms', [])],
                                'lower_multiplier': entry.get('lower_multiplier'),
                                'upper_multiplier': entry.get('upper_multiplier'),
                                'public_meter': entry.get('public_meter') is True,
                                'public_details': entry.get('public_details') is True and entry.get('public_meter') is True})
        items = [{'cost_id': item['cost_id'], 'name': item['name'], 'cny_amount': _money(item['cny_amount'])}
                 for _, item in sorted(linkable.items())]
        return {**payments, 'groups': [{'id': group['id'], 'name': group.get('name')} for group in groups],
                'subscriptions': [dict(row, annual=row['platform'] in annual) for row in payments['subscriptions']],
                'items': items, 'allocations': allocations}

    def _etag(self, site, projection):
        # The digest covers everything the response was computed from — allocations, the
        # items' versions and the group list — so a write against any older state fails.
        return '"' + _digest([site, projection])[:32] + '"'

    def read(self, group_rows):
        """Project the full configuration plus its ETag for GET /group-costs."""
        site = self._site()
        if not site:
            raise CashbookError('请先连接 sub2api，再核对分组成本', 409)
        with self.store._lock:
            document, linkable, payments = self._snapshot(site)
            projection = self._project(document, linkable, group_rows, payments)
            return projection, self._etag(site, projection)

    def write(self, value, group_rows, valid_ids, expected):
        """Replace one group's allocation inside one transaction.

        The If-Match precondition is compared against the exact view the GET of this same
        group listing would have produced; cost items cannot change underneath because the
        caller holds the mutations lock every pricing writer also takes. A complete unlink
        is the one operation also allowed for a group that is no longer a public standard
        group, provided an allocation is actually stored for it."""
        site = self._site()
        if not site:
            raise CashbookError('请先连接 sub2api，再核对分组成本', 409)
        unlink = value.fixed_cny is None and not value.shares and not value.platforms
        with self.store._lock, self.store._db:
            self.store._db.execute('BEGIN IMMEDIATE')
            document, linkable, payments = self._snapshot(site)
            projection = self._project(document, linkable, group_rows, payments)
            if expected.strip() != self._etag(site, projection):
                raise CashbookError('分组配置、平台周期或订阅流水已变动，请重新读取后核对', 412)
            key = str(value.group_id)
            existing = document['allocations'].get(key)
            if existing:
                protected = existing.get('platforms') or existing.get('lower_multiplier') is not None or existing.get('public_meter')
                if protected and not {'platforms', 'lower_multiplier', 'upper_multiplier', 'public_meter'} & value.model_fields_set:
                    raise CashbookError('请刷新控制台后再编辑分组成本和展示设置', 409)
                if existing.get('public_details') and value.public_meter and 'public_details' not in value.model_fields_set:
                    raise CashbookError('请刷新控制台后再编辑已展示经营明细的分组', 409)
            if value.group_id not in valid_ids and not (unlink and isinstance(existing, dict)):
                raise CashbookError('该分组不是启用的公开按量分组，不能配置成本', 403)
            shares = []
            for share in value.shares:
                item = linkable.get(share.cost_id)
                if item is None:
                    raise CashbookError('成本项不存在或已不是有效的月费模板，请刷新后重新关联', 422)
                shares.append({'cost_id': share.cost_id, 'percent': _plain(share.percent)})
            platforms = [{'platform': part.platform, 'percent': _plain(part.percent)} for part in value.platforms]
            # A platform allocation remains reserved even when its last payment ages out.
            # Broken template links, by contrast, always require a fresh association.
            for field, ident, selected in [('shares', 'cost_id', shares), ('platforms', 'platform', platforms)]:
                if not selected:
                    continue
                totals = {part[ident]: Decimal(part['percent']) for part in selected}
                for other in projection['allocations']:
                    if other['group_id'] == value.group_id:
                        continue
                    for part in other[field]:
                        if not part.get('invalid') and part[ident] in totals:
                            totals[part[ident]] += Decimal(part['percent'])
                if any(total > 100 for total in totals.values()):
                    raise CashbookError('同一平台或成本项在各分组的分摊合计不能超过 100%', 409)
            allocations = dict(document['allocations'])
            if unlink:
                allocations.pop(key, None)
            else:
                entry = {'shares': shares, 'public_meter': value.public_meter, 'public_details': value.public_details}
                if platforms:
                    entry['platforms'] = platforms
                if value.lower_multiplier is not None:
                    entry.update(lower_multiplier=_plain(value.lower_multiplier), upper_multiplier=_plain(value.upper_multiplier))
                if value.fixed_cny is not None:
                    entry['fixed_cny'] = _money(value.fixed_cny)
                allocations[key] = entry
            # Store the cycle once per site/platform, never one copy per group. Editing
            # a percentage, unlinking a group or using an older UI must not reset it.
            previous = set(document.get('annual_platforms', []))
            annual = previous.copy()
            for part in value.platforms:
                if 'annual' in part.model_fields_set:
                    if part.annual:
                        annual.add(part.platform)
                    else:
                        annual.discard(part.platform)
            if allocations != document['allocations'] or annual != previous:
                document = {**document, 'allocations': allocations, 'annual_platforms': sorted(annual)}
                self.store._db.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                                       (self._key(site), json.dumps(document, ensure_ascii=False)))
                detail = 'cleared' if unlink else (f'platforms={len(platforms)}, shares={len(shares)}, '
                                                  f'public={value.public_meter}, details={value.public_details}')
                if annual != previous:
                    detail += f', cycles_changed={len(annual ^ previous)}'
                self.store._db.execute("INSERT INTO audit(at,action,target,status,detail) VALUES (?,'group_costs.update',?,'ok',?)",
                                       (utcnow(), key, detail))
                # Same rolling bound as every other audit writer: keep roughly ten thousand rows.
                self.store._db.execute('DELETE FROM audit WHERE id <= (SELECT COALESCE(MAX(id),0)-10000 FROM audit)')
            projection = self._project(document, linkable, group_rows, payments)
            return projection, self._etag(site, projection)

    def _paid_amount(self, site, document, group_id, platforms, span, groups, breakdown):
        """Keep thirds of a cent exact through the final ratio. Only the current group's
        shares enter its total. Other allocations are explanatory, not additional costs."""
        annual = set(document.get('annual_platforms', []))
        payments = self.costs.book.subscription_payments(
            site, *span, include_annual=any(p['platform'] in annual for p in platforms))
        total, missing = Fraction(0), []
        details = {}
        for part in platforms:
            key = part['platform']
            yearly = key in annual
            row = payments.get(key, {})
            paid = row.get('annual_paid_cny' if yearly else 'paid_cny')
            monthly = None if paid is None else Fraction(paid) / (12 if yearly else 1)
            if monthly is None:
                missing.append(SUBSCRIPTION_PLATFORMS[key] + ('（年付有效期内）' if yearly else '（近 30 天）'))
            else:
                total += monthly * Fraction(part['percent']) / 100
            if breakdown is not None:
                details[key] = monthly
                breakdown.append({'platform': key, 'name': SUBSCRIPTION_PLATFORMS[key], 'annual': yearly,
                                  'entries': row.get('annual_entries' if yearly else 'entries', 0),
                                  'paid_cny': _money(paid) if paid is not None else None,
                                  'monthly_cny': _cost_text(monthly), 'allocations': []})
        if breakdown is not None:
            names = {g['id']: g.get('name') for g in groups}
            by_platform = {item['platform']: item['allocations'] for item in breakdown}
            for ident, allocation in document['allocations'].items():
                if not ident.isdigit() or not isinstance(allocation, dict):
                    continue
                for part in allocation.get('platforms', []):
                    key = part['platform']
                    if key not in details:
                        continue
                    monthly = details[key]
                    share = None if monthly is None else monthly * Fraction(part['percent']) / 100
                    by_platform[key].append({'group_id': int(ident), 'group_name': names.get(int(ident)),
                                             'current': ident == str(group_id), 'percent': part['percent'],
                                             'amount_cny': _cost_text(share)})
        if missing:
            return None, 'paid', f'{"、".join(missing)}暂无有效的官方订阅付款记录，无法估算'
        return total, 'paid', ''

    def _amount(self, site, entry):
        if not entry:
            return None, None, '未配置该分组的月费'
        fixed = _decimal(entry.get('fixed_cny'))
        shares = self._shares_of(entry)
        if fixed is not None and fixed > 0 and not shares:
            return fixed, 'fixed', ''
        linkable = self._items(site)
        if (not shares or fixed is not None or any(not self._share_effective(s, linkable)
                or not _decimal(s.get('percent')) for s in shares)):
            return None, 'template', '存在已失效的成本关联，需重新关联后才能计算月费'
        total = sum(linkable[s['cost_id']]['cny_amount'] * Decimal(s['percent']) / 100 for s in shares)
        return total, 'template', ''

    @staticmethod
    def _totals(stats):
        if not isinstance(stats, list):
            return None
        standard, paid = Decimal(0), Decimal(0)
        for row in stats:
            if not isinstance(row, dict):
                return None
            cost, actual = _stat_amount(row.get('cost')), _stat_amount(row.get('actual_cost'))
            if cost is None or actual is None:
                return None
            standard += cost
            paid += actual
        return standard, paid

    def summary(self, group_id, stats, basis, groups=()):
        return self._estimate(group_id, self._totals(stats), basis, self._span(), groups=groups)

    def _estimate(self, group_id, totals, basis, span, *, member=False, groups=()):
        breakdown = None if member else []
        with self.store._lock:
            site = self._site()
            document = self._document(site)
            entry = document['allocations'].get(str(group_id), {})
            if member and entry.get('public_meter') is not True:
                return None
            if entry.get('platforms'):
                monthly, source, reason = self._paid_amount(
                    site, document, group_id, entry['platforms'], span, groups, breakdown)
            else:
                monthly, source, reason = self._amount(site, entry)
        credits = basis_decimals(basis).get('credits_per_cny')
        standard, actual = totals or (None, None)
        reasons = [reason] if reason else []
        if monthly is not None and monthly <= 0:
            reasons.append('本组月费为零，无法估算回本倍率')
        if monthly is not None and credits is None:
            reasons.append('未设置每元额度换算基准')
        if totals is None:
            reasons.append('用量统计数据异常或不完整')
        elif standard == 0:
            reasons.append('统计期间没有计费用量，无法计算倍率')

        break_even = suggestion = status = fee_comparison = difference = coverage = None
        if not reasons:
            fee = Fraction(monthly) * Fraction(credits)
            exact = fee / Fraction(standard)
            break_even = _ratio_text(_as_decimal(exact))
            suggestion = _suggested_multiplier(exact)
            # One day of the 30-day fee separates a small surplus from profit. This
            # never raises the suggested rate, and even a tiny deficit is a loss.
            delta = Fraction(actual) - fee
            fee_comparison = '>' if delta > 0 else '<' if delta < 0 else '='
            status = 'loss' if delta < 0 else 'balanced' if 30 * delta <= fee else 'profit'
            difference = comparable_amount(_as_decimal(delta / Fraction(credits)))
            coverage = _coverage_text(Fraction(actual) / fee)

        meter = {'break_even_multiplier': break_even, 'suggested_multiplier': suggestion, 'status': status}
        if member and not status:
            return None
        if member and entry.get('public_details') is not True:
            return meter
        # Keep both member projections explicit. Never pass through an administrator
        # summary: even diagnostics may contain platform names or reveal missing receipts.
        details = {'effective_multiplier': _ratio_text(actual / standard) if standard else None,
                   'monthly_cny': _cost_text(monthly), 'difference_cny': difference, 'coverage_percent': coverage}
        if member:
            return {**meter, **details}
        return {**meter, **details, 'source': source, 'fee_comparison': fee_comparison,
                'lower_multiplier': None, 'upper_multiplier': None,
                **({'cost_breakdown': breakdown} if breakdown else {}),
                'credits_per_cny': _plain(credits) if credits is not None else None,
                'standard_credits': comparable_amount(standard) if totals else None,
                'actual_credits': comparable_amount(actual) if totals else None,
                'actual_cny': comparable_amount(actual / credits) if totals and credits else None,
                'reason': '；'.join(reasons)}

    @staticmethod
    def complete(payload, span):
        return (isinstance(payload, dict) and isinstance(payload.get('models'), list)
                and not payload.get('truncated') and not payload.get('incomplete')
                and (payload.get('start_date', span[0]), payload.get('end_date', span[1])) == span)

    def _remember(self, key, totals):
        if key not in self._usage and len(self._usage) >= 256:
            self._usage.pop(next(iter(self._usage)))
        self._usage[key] = (monotonic() + (60 if totals else 10), totals)

    def admin_summary(self, group_id, payload, span, generation, groups):
        # A fresh administrator view can also warm the member meter's denominator.
        totals = self._totals(payload['models']) if self.complete(payload, span) else None
        self._remember((generation, self._site(), span, group_id), totals)
        if totals is None:
            return {'reason': '上游统计不完整或日期不符，无法估算回本倍率'}
        return self._estimate(group_id, totals, self.costs.basis(), span, groups=groups)

    async def member_summary(self, group_id, span, upstream, generation):
        """Use whole-group usage, not the caller's personal price table. Require current
        visibility both before and after any wait. Failure must not break personal pricing."""
        site = self._site()
        key = (generation(), site, span, group_id)
        def published():
            return (key[0] == generation() and self._site() == site
                    and self._document(site)['allocations'].get(str(group_id), {}).get('public_meter') is True)

        if not published():
            return None
        previous = self._usage.get(key)
        expires, totals = previous or (0, None)
        if expires <= monotonic():
            # Bound both latency and concurrent optional admin requests; no per-user loop.
            async def load():
                try:
                    if not published():
                        return None
                    async with asyncio.timeout(2):
                        data = await upstream.models(*span, group_id=group_id, balance_only=True)
                    result = self._totals(data['models']) if self.complete(data, span) else None
                except (UpstreamError, TimeoutError):
                    result = None
                finally:
                    self._flights.pop(key, None)
                # A newer admin read may have warmed the entry while this request
                # was blocked. An older answer (even a timeout) must not replace it.
                newer = self._usage.get(key)
                if newer is not None and newer is not previous:
                    return newer[1]
                if generation() == key[0]:
                    self._remember(key, result)
                return result

            flight = self._flights.get(key)
            if flight is None:
                if len(self._flights) >= 4:
                    return None
                flight = self._flights[key] = asyncio.create_task(load())
                flight.add_done_callback(lambda done: done.cancelled() or done.exception())
            totals = await asyncio.shield(flight)
        if not totals or key[0] != generation() or span != self._span():
            return None
        return self._estimate(group_id, totals, self.costs.basis(), span, member=True)

    def install(self, admin_api, admin, upstream, public_pricing_groups, mutations, limit, generation):
        """Register GET/PUT /group-costs on the admin router.

        The caller owns identity, binding-generation capture timing and serialization:
        both routes depend on the admin dependency, PUT writes inside the shared mutations
        lock, and the binding captured before each upstream read is checked again after it
        and inside the write lock, so a response never mixes two upstream instances."""

        def binding():
            return self._site(), generation()

        async def capture_binding():
            # Listed before the admin dependency everywhere, so the stamp is taken before
            # authentication itself awaits upstream: a rebind during any of those reads
            # invalidates the whole request, not just the parts after it.
            return binding()

        def check_binding(stamp):
            if stamp != binding():
                raise HTTPException(409, '上游连接已变更，请刷新后重试')

        async def group_rows(x_locale, stamp):
            if not stamp[0]:
                raise HTTPException(409, '请先连接 sub2api，再核对分组成本')
            check_binding(stamp)
            rows = await upstream.list_groups()
            check_binding(stamp)
            locale = safe_locale(x_locale)
            return public_pricing_groups(
                [{**row, 'name': localized_group_name(row, locale)} for row in rows if isinstance(row, dict)])

        @admin_api.get('/group-costs', dependencies=[Depends(capture_binding), Depends(admin)])
        async def get_group_costs(response: Response, stamp=Depends(capture_binding),
                                  x_locale: str | None = Header(default=None, alias='X-Locale')):
            groups = await group_rows(x_locale, stamp)
            try:
                projection, etag = self.read(groups)
            except CashbookError as exc:
                raise HTTPException(exc.status, exc.detail) from None
            response.headers['ETag'] = etag
            return projection

        @admin_api.put('/group-costs', dependencies=[Depends(capture_binding), Depends(admin)])
        async def put_group_costs(value: GroupCostWrite, request: Request, response: Response, stamp=Depends(capture_binding),
                                  if_match: str | None = Header(default=None, alias='If-Match'),
                                  x_locale: str | None = Header(default=None, alias='X-Locale')):
            limit(request, 'group_costs.update', 20)
            if if_match is None or not if_match.strip():
                raise HTTPException(428, '请先读取分组成本配置，并携带 If-Match 版本号保存')
            groups = await group_rows(x_locale, stamp)
            valid_ids = {group['id'] for group in groups}
            async with mutations:
                check_binding(stamp)
                try:
                    projection, etag = self.write(value, groups, valid_ids, if_match)
                except CashbookError as exc:
                    raise HTTPException(exc.status, exc.detail) from None
            response.headers['ETag'] = etag
            return projection

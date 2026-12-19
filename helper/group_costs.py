"""Per-group monthly cost allocation and the break-even multiplier.

Administrators attribute subscription-style monthly costs to each public pay-as-you-go
group: either a fixed yuan amount or shares of monthly cost templates from 运营流水.
Nothing here creates ledger entries or reads payment history;
the configured monthly fee is only an assumption for the break-even estimate:

    break-even effective multiplier = monthly fee (yuan) x credits per yuan / sum(cost)
    actual effective multiplier     = sum(actual_cost) / sum(cost)

`cost` is upstream's pre-multiplier standard billing of the same raw, unfiltered
models rows (already restricted to balance deductions by the caller's query), summed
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

from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
import hashlib
import json
import math

from fastapi import Depends, Header, HTTPException, Request, Response
from pydantic import Field, model_validator

from .operations import CashbookError
from .pricing_catalog import basis_decimals, comparable_amount, money_text
from .schemas import Input
from .store import utcnow
from .upstream import localized_group_name, safe_locale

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


def _money(value: Decimal) -> str:
    return format(value.quantize(CENT, rounding=ROUND_HALF_UP), 'f')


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


class GroupCostWrite(Input):
    """A complete replacement of one group's allocation. Both fields empty means unlink."""
    group_id: int = Field(gt=0, lt=2**63, strict=True)
    fixed_cny: Decimal | None = Field(default=None, gt=0, le=MAX_CNY, decimal_places=2)
    shares: list[CostShare] = Field(default_factory=list, max_length=50)

    @model_validator(mode='after')
    def distinct_costs(self):
        if self.fixed_cny is not None and self.shares:
            raise ValueError('固定月费和关联月费成本项只能选择一种')
        ids = [share.cost_id for share in self.shares]
        if len(set(ids)) != len(ids):
            raise ValueError('同一成本项在一个分组内只能分摊一次')
        return self


class GroupCosts:
    def __init__(self, store, costs, site):
        self.store, self.costs = store, costs
        self.site = site

    def _site(self):
        return (self.site() or '').strip().rstrip('/')

    @staticmethod
    def _key(site):
        # No legacy data exists for this feature: every site, the first one included,
        # uses its own digest key, and rebinding away and back finds the old rows intact.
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
                    or row.get('currency') not in ('CNY', 'USD')):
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

    def _snapshot(self, site):
        return self._document(site), self._items(site)

    @staticmethod
    def _share_effective(share, linkable):
        return not share.get('broken') and share.get('cost_id') in linkable

    def _project(self, document, linkable, groups):
        """The management API projection. Broken shares keep their configured percent and
        carry invalid: true so the console can offer re-association or removal; they enter
        no total. Allocations of groups upstream no longer lists stay visible: only the
        administrator unlinks them, never a cleanup pass."""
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
                                'shares': shares})
        items = [{'cost_id': item['cost_id'], 'name': item['name'], 'cny_amount': _money(item['cny_amount'])}
                 for _, item in sorted(linkable.items())]
        return {'groups': [{'id': group['id'], 'name': group.get('name')} for group in groups],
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
            document, linkable = self._snapshot(site)
            projection = self._project(document, linkable, group_rows)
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
        unlink = value.fixed_cny is None and not value.shares
        with self.store._lock, self.store._db:
            self.store._db.execute('BEGIN IMMEDIATE')
            document, linkable = self._snapshot(site)
            projection = self._project(document, linkable, group_rows)
            if expected.strip() != self._etag(site, projection):
                raise CashbookError('分组成本配置已被其他管理员修改，请重新打开页面后重试', 412)
            key = str(value.group_id)
            existing = document['allocations'].get(key)
            if value.group_id not in valid_ids and not (unlink and isinstance(existing, dict)):
                raise CashbookError('该分组不是启用的公开按量分组，不能配置成本', 403)
            shares = []
            for share in value.shares:
                item = linkable.get(share.cost_id)
                if item is None:
                    raise CashbookError('成本项不存在或已不是有效的月费模板，请刷新后重新关联', 422)
                shares.append({'cost_id': share.cost_id, 'percent': _plain(share.percent)})
            # The budget of one cost item is shared across groups. Only effective shares
            # count: a broken or invalid one contributes nothing to any fee, and a later
            # re-association is validated against the sums current at that time.
            for share in shares:
                total = Decimal(share['percent'])
                for other_key, entry in document['allocations'].items():
                    if other_key == key:
                        continue
                    for other in self._shares_of(entry):
                        if other.get('cost_id') == share['cost_id'] and self._share_effective(other, linkable):
                            amount = _decimal(other.get('percent'))
                            if amount is not None:
                                total += amount
                if total > 100:
                    raise CashbookError('同一成本项在各分组的分摊合计不能超过 100%', 409)
            allocations = dict(document['allocations'])
            if unlink:
                allocations.pop(key, None)
            else:
                entry = {'shares': shares}
                if value.fixed_cny is not None:
                    entry['fixed_cny'] = _money(value.fixed_cny)
                allocations[key] = entry
            if allocations != document['allocations']:
                document = {'allocations': allocations}
                self.store._db.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                                       (self._key(site), json.dumps(document, ensure_ascii=False)))
                detail = 'cleared' if unlink else f"fixed_cny={entry.get('fixed_cny')}, shares={len(shares)}"
                self.store._db.execute("INSERT INTO audit(at,action,target,status,detail) VALUES (?,'group_costs.update',?,'ok',?)",
                                       (utcnow(), key, detail))
                # Same rolling bound as every other audit writer: keep roughly ten thousand rows.
                self.store._db.execute('DELETE FROM audit WHERE id <= (SELECT COALESCE(MAX(id),0)-10000 FROM audit)')
            projection = self._project(document, linkable, group_rows)
            return projection, self._etag(site, projection)

    def monthly_cny(self, site, group_id):
        """(total, state) of one group's configured monthly fee in yuan.

        total is the exact Decimal only when every configured share is effective; state is
        one of 'none' (nothing configured), 'invalid' (at least one broken or invalid
        association — the total is unknown, never a partial sum) or 'ok'."""
        with self.store._lock:
            entry = self._document(site)['allocations'].get(str(group_id))
            if not isinstance(entry, dict):
                return None, 'none'
            fixed = _decimal(entry.get('fixed_cny'))
            shares = self._shares_of(entry)
            if not shares:
                return (fixed, 'ok') if fixed is not None and fixed > 0 else (None, 'invalid')
            if fixed is not None:
                return None, 'invalid'
            linkable = self._items(site)
        total = Decimal(0)
        for share in shares:
            if not self._share_effective(share, linkable):
                return None, 'invalid'
            percent = _decimal(share.get('percent'))
            if percent is None:
                return None, 'invalid'
            total += linkable[share['cost_id']]['cny_amount'] * percent / 100
        return total, 'ok'

    def summary(self, group_id, stats, basis):
        """Break-even and actual effective multipliers of one group's raw usage rows.

        stats is the unfiltered models row list of one balance-only upstream query, basis
        the raw price_basis() document. Every amount is a decimal string or None, and
        reason explains in Chinese what is missing — including when nothing is configured
        at all. Unknown is never zero: incomplete usage, a broken association or a missing
        rate nulls exactly the values that depend on it."""
        rows = stats if isinstance(stats, list) else []
        cost_total, actual_total, stats_invalid = Decimal(0), Decimal(0), False
        for row in rows:
            if not isinstance(row, dict):
                stats_invalid = True
                break
            cost, actual = _stat_amount(row.get('cost')), _stat_amount(row.get('actual_cost'))
            if cost is None or actual is None:
                stats_invalid = True
                break
            cost_total += cost
            actual_total += actual

        monthly, state = self.monthly_cny(self._site(), int(group_id))
        credits = basis_decimals(basis).get('credits_per_cny')

        standard_credits = None if stats_invalid else comparable_amount(cost_total)
        effective = None
        if not stats_invalid and cost_total > 0:
            effective = _ratio_text(actual_total / cost_total)

        break_even = None
        reasons = []
        if state == 'none':
            reasons.append('未配置该分组的月费')
        elif state == 'invalid':
            reasons.append('存在已失效的成本关联，需重新关联后才能计算月费')
        if state == 'ok' and credits is None:
            reasons.append('未设置每元额度换算基准')
        if stats_invalid:
            reasons.append('用量统计数据异常或不完整')
        elif cost_total == 0:
            reasons.append('统计期间没有计费用量，无法计算倍率')
        if state == 'ok' and credits is not None and not stats_invalid and cost_total > 0:
            break_even = _ratio_text(monthly * credits / cost_total)

        return {'monthly_cny': money_text(monthly) if state == 'ok' else None,
                'standard_credits': standard_credits,
                'effective_multiplier': effective,
                'break_even_multiplier': break_even,
                'reason': '；'.join(reasons)}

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

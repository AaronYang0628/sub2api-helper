"""Local cost templates, administrator-confirmed one-time receipts and opt-in planned expenses.

An old cost has site credits, not money; even a recorded date is not a receipt. Keep the
old API representation intact. Currency rows have a stable ID and a conversion snapshot.
Each scheduled occurrence is a separate transaction and never evidence of a provider charge.
"""

from calendar import monthrange
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from functools import cache
import hashlib
import json
from typing import Literal

from pydantic import Field, ValidationError

from .group_costs import GroupCosts
from .operations import CashbookError, UNCLASSIFIED
from .schemas import BillingDay, BillingMonth, CostCategoryId, CostItem, Input, PaidTime, PricingSettings, SubscriptionPlatform
from .store import utcnow

LEGACY = ('name', 'amount', 'period', 'payment_icon', 'payment_method', 'paid_at')
WRITABLE = ('name', 'period', 'payment_icon', 'payment_method', 'paid_at', 'currency', 'original_amount')
# Keep WRITABLE (and thus the original no-ID request key) stable across upgrades. An older
# editor can omit any of these fields, but must not guess between otherwise similar costs.
TEMPLATE_FIELDS = ('category', 'subscription_platform', 'recurring', 'billing_day', 'billing_month', 'paid_time')
NO_LINK = {'entry_id': None, 'entry_state': None}
MAX = Decimal('1000000000')


class CostEdit(Input):
    """Only submit fields changed. A legacy confirmation needs both real monetary inputs."""
    category: CostCategoryId | None = None
    subscription_platform: SubscriptionPlatform | None = None
    recurring: bool | None = Field(default=None, strict=True)
    billing_day: BillingDay | None = None
    billing_month: BillingMonth | None = None
    name: str | None = Field(default=None, min_length=1, max_length=100)
    period: Literal['day', 'month', 'year'] | None = None
    payment_icon: str | None = Field(default=None, max_length=20)
    payment_method: str | None = Field(default=None, max_length=40)
    paid_at: str | None = Field(default=None, max_length=10)
    paid_time: PaidTime = None
    currency: Literal['CNY', 'USD'] | None = None
    original_amount: Decimal | None = Field(default=None, gt=0, le=MAX, decimal_places=2)


class SkipPeriod(Input):
    next_due: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')


class SchedulePreview(Input):
    cost_id: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9_-]{1,64}$')
    billing_day: BillingDay
    billing_month: BillingMonth | None = None


def _due(period, day, billing_month):
    # Keep Feb 29 on the template; only this occurrence is clamped in a common year.
    month = billing_month or period.month
    if billing_month and day > monthrange(2000, month)[1]:
        raise CashbookError('续费月日无效，请选择实际存在的日期')
    return date(period.year, month, min(day, monthrange(period.year, month)[1]))


def _following(period, billing_month):
    if billing_month:
        return date(period.year + 1, 1, 1)
    return (period.replace(day=1) + timedelta(days=32)).replace(day=1)


def _period_key(day, billing_month):
    # Existing monthly claims (including voided/skipped occurrences) stay untouched.
    return day.isoformat()[:4 if billing_month else 7]


def _on_or_after(first, day, billing_month):
    due = _due(first, day, billing_month)
    return due if due >= first else _due(_following(first, billing_month), day, billing_month)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _original_key(row):
    return tuple(format(Decimal(row[k]), '.2f') if k == 'original_amount' else row.get(k) for k in WRITABLE)


def _snapshot(item, previous, basis):
    if previous and item.currency == previous.get('currency') and item.original_amount == Decimal(previous['original_amount']):
        return {k: previous[k] for k in ('amount', 'original_amount', 'cny_amount', 'credits_per_cny', 'cny_per_usd')}
    credits_rate = basis['credits_per_cny']
    usd_rate = basis['cny_per_usd'] if item.currency == 'USD' else None
    if not credits_rate or (item.currency == 'USD' and not usd_rate):
        raise CashbookError('请先在价格比较基准中设置每元对应的站点额度；美元成本还需要美元兑人民币汇率')
    yuan = (item.original_amount * Decimal(usd_rate or 1)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    if not Decimal('.01') <= yuan <= MAX:
        raise CashbookError('折算后的人民币金额需在 0.01 至 1000000000.00 元之间')
    credits = (yuan * Decimal(credits_rate)).quantize(Decimal('.000001'), rounding=ROUND_HALF_UP)
    if credits > MAX:
        raise CashbookError('折算后的站点额度超过上限')
    return {'amount': format(credits, 'f'), 'original_amount': format(item.original_amount, '.2f'), 'cny_amount': format(yuan, 'f'),
            'credits_per_cny': credits_rate, 'cny_per_usd': usd_rate}


class CostSettings:
    def __init__(self, store, book, site, basis, clock=None):
        self.store, self.db, self.book = store, store._db, book
        self.site, self.basis = site, basis
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        with store._lock, self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS pricing_cost_ids (cost_id TEXT PRIMARY KEY, scope TEXT NOT NULL)')
            # Keep the plan even after disabling/deleting the template: an old one-time
            # receipt is never again a writable projection of a converted template.
            self.db.execute('''CREATE TABLE IF NOT EXISTS cost_plans (
                scope TEXT NOT NULL, cost_id TEXT NOT NULL, billing_day INTEGER NOT NULL,
                next_due TEXT, note TEXT, PRIMARY KEY(scope,cost_id))''')
            # NULL identifies a monthly plan, including all rows written before annual plans existed.
            if 'billing_month' not in {r['name'] for r in self.db.execute('PRAGMA table_info(cost_plans)')}:
                self.db.execute('ALTER TABLE cost_plans ADD COLUMN billing_month INTEGER')
            self.db.execute('CREATE INDEX IF NOT EXISTS idx_cost_plans_due ON cost_plans(scope,next_due) WHERE next_due IS NOT NULL')
            self.db.execute('''CREATE TABLE IF NOT EXISTS cost_periods (
                scope TEXT NOT NULL, cost_id TEXT NOT NULL, month TEXT NOT NULL, entry_id INTEGER, snapshot TEXT,
                PRIMARY KEY(scope,cost_id,month))''')
            self._document_key(self._site())

    def _site(self):
        return (self.site() or '').strip().rstrip('/')

    def _document_key(self, site, *, bind=True):
        # On upgrade, the existing document belongs only to the instance the helper was bound
        # to. Keep its key (including older integrations), never adopt it on another site.
        home = self.store.get_setting('pricing_settings_scope')
        if home is None and site:
            if bind:
                self.db.execute('INSERT INTO settings(key,value) VALUES (?,?)', ('pricing_settings_scope', json.dumps(site)))
            home = site
        return 'pricing_settings' if (home or '') == site else 'pricing_settings:' + _digest(site)

    def _plan(self, site, cost_id):
        return self.db.execute('SELECT * FROM cost_plans WHERE scope=? AND cost_id=?', (site, cost_id)).fetchone()

    def _schedule_fields(self, site, cost_id):
        plan = self._plan(site, cost_id)
        return {'recurring': bool(plan and plan['next_due']), 'billing_day': plan['billing_day'] if plan else None,
                'billing_month': plan['billing_month'] if plan else None,
                'next_due': plan['next_due'] if plan else None, 'recurring_note': plan['note'] if plan else None}

    def _today(self, instant=None):
        return (instant or self.clock()).astimezone(self.book._zone()).date()

    def _first_due(self, site, cost_id, day, today, billing_month):
        due = _on_or_after(today, day, billing_month)
        _, receipt = self.book._cost_receipt(site, cost_id) if cost_id else (None, None)
        while cost_id:
            key = _period_key(due, billing_month)
            if not ((receipt and receipt['date'].startswith(key)) or self.db.execute(
                    'SELECT 1 FROM cost_periods WHERE scope=? AND cost_id=? AND month=?', (site, cost_id, key)).fetchone()):
                break
            due = _due(_following(due, billing_month), day, billing_month)
        return due.isoformat()

    def preview(self, value):
        with self.store._lock:
            site = self.book._site()
            if value.cost_id:
                if not any(r['cost_id'] == value.cost_id for r in self._rows(self._read(site, self._document_key(site, bind=False)), site)):
                    raise CashbookError('成本项不存在', 404)
                plan = self._plan(site, value.cost_id)
                if plan and bool(plan['billing_month']) != bool(value.billing_month):
                    raise CashbookError('已建立计划的频率不能直接更换，请停用原计划后新建成本项', 409)
                if plan and plan['next_due'] and (plan['billing_month'], plan['billing_day']) == (value.billing_month, value.billing_day):
                    return plan['next_due']
            return self._first_due(site, value.cost_id, value.billing_day, self._today(), value.billing_month)

    def _saved(self, key):
        try:
            value = PricingSettings.model_validate(self.store.get_setting(key, {}))
        except (ValidationError, json.JSONDecodeError):
            value = PricingSettings()
        return value.model_dump(mode='json')

    def saved(self):
        """Pricing and estimates need the saved document, not receipt/plan lookups for each cost."""
        with self.store._lock:
            return self._saved(self._document_key(self._site(), bind=False))

    def _read(self, site, key):
        return self._with_receipts(site, self._saved(key))

    def _with_receipts(self, site, data):
        for i, row in enumerate(data['cost_items']):
            if not row['currency']:
                data['cost_items'][i] = {k: row[k] for k in LEGACY}
            else:
                _, receipt = self.book._cost_receipt(site, row['cost_id'])
                row.update({'entry_id': receipt['id'], 'entry_state': receipt['state']} if receipt else NO_LINK)
                row.update(self._schedule_fields(site, row['cost_id']))
                # A receipt-only classification may have filled a previously unchosen label.
                # Before conversion, the template and its one-time payment are one cost.
                # After conversion, the receipt no longer determines the template's category.
                if receipt and not row['billing_day'] and receipt['category'] not in ('other_expense', UNCLASSIFIED):
                    row['category'] = receipt['category']
                    row['subscription_platform'] = receipt['subscription_platform'] if receipt['category'] == 'subscription' else None
        return data

    def read(self):
        with self.store._lock, self.db:
            site = self._site()
            return self._read(site, self._document_key(site))

    def _rows(self, data, site):
        # A legacy identifier is an editing handle for this exact old row. A pair of
        # identical old rows can each represent a payment; never hand out an ID that's
        # already been converted, even if the first row has since been deleted.
        counts = Counter()
        for index, row in enumerate(data['cost_items']):
            cost_id = row.get('cost_id')
            if not cost_id:
                digest = _digest([site, row])
                while True:
                    counts[digest] += 1
                    cost_id = 'legacy-' + _digest([digest, counts[digest]])[:40]
                    if not self.db.execute('SELECT 1 FROM pricing_cost_ids WHERE cost_id=?', (cost_id,)).fetchone():
                        break
            status = ('legacy' if not row.get('currency') else 'voided' if row.get('entry_state') == 'voided'
                      else 'booked' if row.get('entry_id') else 'budget')
            yield {**row, 'index': index, 'cost_id': cost_id, 'status': status}

    def list_items(self, data):
        if not self._site():
            raise CashbookError('请先连接 sub2api，再核对成本项', 409)
        with self.store._lock:
            return list(self._rows(data, self._site()))

    def _save_template(self, site, row, item, previous, supplied, payment_minute):
        cost_id = row['cost_id']
        plan = self._plan(site, cost_id)
        active = bool(plan and plan['next_due'])
        enabled = item.recurring if 'recurring' in supplied else active
        if previous and 'paid_time' not in supplied:
            row['paid_time'] = previous.get('paid_time')
        old_category = previous.get('category') if previous else None
        category = item.category if 'category' in supplied else old_category
        if not category and (old_category or not previous or not previous.get('currency')):
            raise CashbookError('请选择具体成本分类，不能清空已有分类')
        if category:
            self.book.check_cost_category(site, category, old_category)
        row['category'] = category
        old_platform = previous.get('subscription_platform') if previous and old_category == 'subscription' else None
        platform = item.subscription_platform if 'subscription_platform' in supplied else old_platform
        if category == 'subscription':
            # Old subscription rows have no platform; keep them payable without inventing one.
            if not platform and (old_category != 'subscription' or old_platform):
                raise CashbookError('官方订阅需要选择订阅平台（公开）')
            row['subscription_platform'] = platform
        else:
            row['subscription_platform'] = None
        # Once converted, no edit (including a legacy whole-document PUT after disabling)
        # can reinterpret the template's paid_at as a request to revise a historical receipt.
        if plan and not {'category', 'recurring', 'billing_day'}.intersection(supplied) and previous and any(
                row[k] != previous[k] for k in WRITABLE):
            raise CashbookError('此成本已转为定期模板，请用新版编辑器修改', 409)
        if enabled or plan:
            old_month = plan['billing_month'] if plan else None
            month = item.billing_month if 'billing_month' in supplied else old_month
            if old_month and not ('billing_month' in supplied and month is not None):
                # Legacy editors force a year template to recurring=false. Their unchanged
                # echoes may preserve it, but they cannot actually edit or turn it off.
                if (enabled != active or ('billing_day' in supplied and item.billing_day != plan['billing_day'])
                        or category != old_category or row['subscription_platform'] != old_platform
                        or any(row[k] != previous[k] for k in WRITABLE)):
                    raise CashbookError('此成本已有年度计划，请使用新版运营流水编辑器', 409)
                month = old_month
            if plan and (bool(old_month) != bool(month) or (previous and item.period != previous['period'])):
                raise CashbookError('已建立计划的频率不能直接更换，请停用原计划后新建成本项', 409)
            if old_month and not enabled and month != old_month:
                raise CashbookError('停用年费时请保留原续费月', 409)
            if enabled and (item.period != ('year' if month else 'month') or not category):
                raise CashbookError('请选择与成本周期一致的记账方式和具体分类；年费需要续费月份')
            if any(row[k] != (previous or {}).get(k) for k in ('paid_at', 'paid_time')):
                raise CashbookError('定期模板与单笔付款分开保存，不能修改历史支付日期和时分', 409)
            old_day = plan['billing_day'] if plan else None
            today = self._today()
            day = item.billing_day if 'billing_day' in supplied else old_day
            day = day or old_day or (int(item.paid_at[-2:]) if item.paid_at else today.day)
            changed = not active or day != old_day or month != old_month
            if active and enabled and plan['next_due'] <= today.isoformat() and previous and (
                    changed or category != old_category or row['subscription_platform'] != old_platform
                    or any(row[k] != previous[k] for k in WRITABLE)):
                raise CashbookError('已有到期账期，请先核对或停用旧计划，再修改未来的模板', 409)
            due = (self._first_due(site, cost_id, day, today, month) if changed else plan['next_due']) if enabled else None
            note = plan['note'] if active and enabled and not changed else None
            self.db.execute('''INSERT INTO cost_plans(scope,cost_id,billing_month,billing_day,next_due,note) VALUES (?,?,?,?,?,?)
                ON CONFLICT(scope,cost_id) DO UPDATE SET billing_month=excluded.billing_month,
                billing_day=excluded.billing_day,next_due=excluded.next_due,note=excluded.note''',
                            (site, cost_id, month, day, due, note))
            row.update(self.book.cost_item_link(site, cost_id) or NO_LINK)
        else:
            if item.billing_day or item.billing_month:
                raise CashbookError('请先启用自动记账，再选择记账日期')
            receipt = self.book.cost_item_link(site, cost_id)
            if receipt and not item.paid_at:
                raise CashbookError('已入账的成本不能移除支付日期；如未付款，请在运营流水作废该笔支出', 409)
            if item.paid_at:
                if not receipt and row['paid_time'] is None:
                    row['paid_time'] = payment_minute()
                row.update(self.book.apply_cost_item(site, row))
        row.update(self._schedule_fields(site, cost_id))

    def save(self, value, expected=None, *, edit=None):
        site = self._site()
        with self.store._lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            key = self._document_key(site)
            # Test eligibility against the persisted template, before a receipt-only
            # classification is projected onto the editor's copy by _with_receipts.
            def subscriptions(rows):
                return {r['cost_id'] for r in rows if r['period'] == 'month' and r.get('currency')
                        and r.get('category') == 'subscription'}
            old = self._saved(key)
            previous_subscriptions = subscriptions(old['cost_items'])
            self._with_receipts(site, old)
            if expected is not None and expected.strip() != self.etag(old):
                raise CashbookError('定价设置已被其他管理员修改，请重新打开页面后重试', 412)
            old_rows = list(self._rows(old, site))
            by_id = {row['cost_id']: row for row in old_rows}
            if edit:
                cost_id, patch = edit
                target = by_id.get(cost_id)
                if not target:
                    raise CashbookError('成本项不存在或已变更，请刷新后重试', 404)
                index = target['index']
                merged = old['cost_items'].copy()
                merged[index] = {**merged[index], **patch.model_dump(mode='json', exclude_unset=True), 'cost_id': cost_id}
                if not merged[index].get('paid_at') and 'paid_time' not in patch.model_fields_set:
                    merged[index].pop('paid_time', None)  # Let the booked-date removal guard handle this edit.
                if not merged[index].get('currency') or not merged[index].get('original_amount'):
                    raise CashbookError('请按实际付款或预算凭证确认原币金额和币种，旧额度不能作为实付金额')
                try:
                    value = PricingSettings.model_validate({**old, 'cost_items': merged})
                except ValidationError:
                    raise CashbookError('成本项无效，请核对金额、支付方式与日期（日成本必填日期）') from None
            doc = value.model_dump(mode='json')
            explicit = [r.cost_id for r in value.cost_items if r.cost_id]
            if len(set(explicit)) != len(explicit):
                raise CashbookError('成本项标识不能重复')
            used = set(explicit)
            implicit_counts = Counter()
            # If old payments disappear and new unidentified rows appear in the same PUT,
            # an older client may have edited those payments without preserving their IDs.
            # Do not guess by position (or turn a payment back into a pending budget).
            prior_legacy = Counter(tuple(r[k] for k in LEGACY) for r in old_rows if r['status'] == 'legacy')
            unidentified_change = False
            basis = self.basis()
            # One local minute for the entire save, only sampled if a new receipt needs it.
            @cache
            def payment_minute():
                return self.clock().astimezone(self.book._zone()).strftime('%H:%M')

            # Reserve explicit minutes before blanks so [null, 10:30] reuses the same IDs
            # in either order. Keep the submitted order in the document and on first insert.
            order = list(enumerate(value.cost_items))
            if any(r.get('paid_time') is not None for r in old_rows):
                order.sort(key=lambda pair: pair[1].paid_time is None)
            for n, item in order:
                row = doc['cost_items'][n]
                if item.currency is None:
                    if item.category or item.subscription_platform or item.recurring or item.billing_day or item.billing_month:
                        raise CashbookError('旧额度成本请先确认原币金额和币种')
                    row = {k: row[k] for k in LEGACY}
                    # An old editor may omit all fields added since it shipped. Preserve the
                    # full verified row when echoed unmodified; never downgrade it to credits.
                    candidates = [r for r in old_rows if r['status'] != 'legacy' and r['cost_id'] not in used
                                  and all(row[k] == r[k] for k in LEGACY)]
                    if len({tuple(r.get(k) for k in TEMPLATE_FIELDS) for r in candidates}) > 1:
                        raise CashbookError('存在相似成本，请刷新后保留成本项标识', 409)
                    match = next(iter(candidates), None)
                    if match:
                        if item.cost_id and item.cost_id != match['cost_id']:
                            raise CashbookError('成本项标识不匹配', 409)
                        used.add(match['cost_id'])
                        row = old['cost_items'][match['index']]
                    elif item.cost_id and by_id.get(item.cost_id, {}).get('currency'):
                        raise CashbookError('已有原币金额的成本项不能改回旧额度格式', 409)
                    elif item.period == 'day' and not item.paid_at and not any(
                            r['status'] == 'legacy' and all(row[k] == r[k] for k in LEGACY) for r in old_rows):
                        raise CashbookError('日成本必须填写支付日期')
                    if not row.get('cost_id'):
                        signature = tuple(row[k] for k in LEGACY)
                        prior_legacy[signature] -= 1
                        unidentified_change |= prior_legacy[signature] < 0
                    doc['cost_items'][n] = row
                    continue
                if not site:
                    raise CashbookError('请先连接 sub2api，再登记成本', 409)
                cost_id = item.cost_id
                supplied = patch.model_fields_set if edit and edit[0] == cost_id else item.model_fields_set
                # A retry of a create/first payment can still contain null. Clear only
                # on an identified correction: a current version, an echoed receipt, or
                # a single-item edit of the time alone (not a replay of the payment date).
                if 'paid_time' in supplied and item.paid_time is None:
                    if edit:
                        correction = 'paid_at' not in supplied
                    else:
                        correction = item.entry_id is not None and item.entry_id == by_id.get(cost_id, {}).get('entry_id')
                    if not cost_id or (expected is None and not correction):
                        supplied = supplied - {'paid_time'}
                if not cost_id:
                    # A replay of the same whole-document PUT (including duplicate-looking
                    # expenses) must reuse its first IDs, not book the same payments again.
                    original = _original_key(row)
                    candidates = [r for r in old_rows if r['cost_id'] not in used and r.get('currency')
                                  and original == _original_key(r) and all(
                                      key not in supplied or r.get(key) == row[key]
                                      for key in TEMPLATE_FIELDS)]
                    if len({tuple(r.get(k) for k in TEMPLATE_FIELDS) for r in candidates}) > 1:
                        raise CashbookError('存在相似成本，请刷新后保留成本项标识', 409)
                    # If the explicit minute equalled the generated one, these candidates
                    # are indistinguishable. Preserve their IDs on an unchanged replay.
                    match = next((r for r in candidates if r['index'] == n), candidates[0] if candidates else None)
                    if match:
                        cost_id = match['cost_id']
                    else:
                        unidentified_change = True
                        # The document may echo one existing ID and append a second payment
                        # with identical fields but no ID. The existing ID occupies its slot.
                        # A live ID rejected by the category/schedule match above is not
                        # available for allocation either. Never silently reclassify that row.
                        while not cost_id or cost_id in used or cost_id in by_id:
                            implicit_counts[original] += 1
                            cost_id = _digest([site, original, implicit_counts[original]])[:32]
                    used.add(cost_id)
                previous = by_id.get(cost_id)
                if not previous:
                    if self.db.execute('SELECT 1 FROM pricing_cost_ids WHERE cost_id=?', (cost_id,)).fetchone():
                        raise CashbookError('成本项标识已使用，请重新打开页面', 409)
                    if cost_id.startswith('legacy-'):
                        raise CashbookError('旧成本项已变更，请重新打开页面', 409)
                self.db.execute('INSERT OR IGNORE INTO pricing_cost_ids(cost_id,scope) VALUES (?,?)', (cost_id, site))
                row.update(cost_id=cost_id, **_snapshot(item, previous, basis), **NO_LINK)
                self._save_template(site, row, item, previous, supplied, payment_minute)
            removed = [r for r in old_rows if r['cost_id'] not in used]
            for r in removed:
                if self._plan(site, r['cost_id']):
                    if expected is None or unidentified_change:
                        raise CashbookError('删除定期成本前请重新读取成本项并保留版本号', 409)
                    self.db.execute('UPDATE cost_plans SET next_due=NULL,note=NULL WHERE scope=? AND cost_id=?', (site, r['cost_id']))
            if unidentified_change and any(r.get('entry_id') for r in removed):
                raise CashbookError('无法区分新增成本与已入账付款的更正，请刷新后保留成本项标识再保存', 409)
            # A non-subscription (including an old link to a site-wide expense) must not
            # silently turn into a valid allocation when recategorised as a subscription.
            GroupCosts.invalidate_removed(self.store, site, set(by_id) - (
                previous_subscriptions & subscriptions(doc['cost_items'])))
            # Do not call Store.set_setting or Cashbook's stand-alone writes here: their
            # connection context managers commit separately, breaking multi-row rollback.
            self.db.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                            (key, json.dumps(doc)))
            self.db.execute('INSERT INTO audit(at,action,target,status,detail) VALUES (?,\'pricing.update\',\'pricing\',\'ok\',?)',
                            (utcnow(), f'cost_items={len(value.cost_items)}, model_prices={len(value.model_prices)}'))
            self.db.execute('DELETE FROM audit WHERE id <= (SELECT COALESCE(MAX(id),0)-10000 FROM audit)')
            return doc

    def tick(self, now):
        """Process local templates only. A late tick within this month is allowed, but
        an older month needs manual review, never an estimate made with today's rate."""
        site = self._site()
        if not site:
            return
        with self.store._lock:
            today = self._today(now)
            due_plans = self.db.execute('SELECT * FROM cost_plans WHERE scope=? AND next_due<=? ORDER BY next_due,cost_id',
                                        (site, today.isoformat())).fetchall()
            if not due_plans:
                return
            templates = {r.get('cost_id'): r for r in self._read(site, self._document_key(site))['cost_items']}
            for plan in due_plans:
                cost_id, due = plan['cost_id'], date.fromisoformat(plan['next_due'])
                try:
                    with self.db:
                        self.db.execute('BEGIN IMMEDIATE')
                        row = templates.get(cost_id)
                        if not row or not row.get('currency'):
                            raise CashbookError('定期成本模板不可用，请先核对设置')
                        if due.replace(day=1) < today.replace(day=1):
                            raise CashbookError(f'{due:%Y-%m} 起有跨月漏期，未自动补记。请按凭证手工核对后跳过漏期，或停用再开启')
                        # Freeze an independent currency/rate snapshot for each occurrence.
                        # No ledger entry can be repriced by changing the template or rates.
                        snapshot = _snapshot(CostItem.model_validate(row), None, self.basis())
                        month = plan['billing_month']
                        key = _period_key(due, month)
                        if not self.db.execute('SELECT 1 FROM cost_periods WHERE scope=? AND cost_id=? AND month=?',
                                               (site, cost_id, key)).fetchone():
                            ident = self.book.post_recurring_cost(site, row, due.isoformat(), snapshot)
                            self.db.execute('INSERT INTO cost_periods(scope,cost_id,month,entry_id,snapshot) VALUES (?,?,?,?,?)',
                                            (site, cost_id, key, ident,
                                             json.dumps({**snapshot, 'currency': row['currency'], 'category': row['category'],
                                                         'subscription_platform': row['subscription_platform']})))
                        self._advance(site, plan, _following(due, month))
                except CashbookError as exc:
                    # Each blocked template rolls back independently. Keep the date, and
                    # avoid rewriting the same warning on every 30-second tick.
                    if plan['note'] != exc.detail:
                        with self.db:
                            self.db.execute('UPDATE cost_plans SET note=? WHERE scope=? AND cost_id=?', (exc.detail, site, cost_id))
                            self.book._audit('cashbook.recurring.blocked', cost_id, exc.detail, 'warning')

    def _advance(self, site, plan, first):
        due = self._first_due(site, plan['cost_id'], plan['billing_day'], first, plan['billing_month'])
        self.db.execute('UPDATE cost_plans SET next_due=?,note=NULL WHERE scope=? AND cost_id=?',
                        (due, site, plan['cost_id']))

    def skip(self, cost_id, expected_due):
        """Acknowledge a blocked occurrence (or gap), without creating a cash entry."""
        with self.store._lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            site = self.book._site()
            plan = self._plan(site, cost_id)
            if not plan or plan['next_due'] != expected_due or not plan['note']:
                raise CashbookError('待核对账期已变更，请刷新后重试', 409)
            due, today = date.fromisoformat(expected_due), self._today()
            # Claim each acknowledged billing period, never each month of an annual plan.
            # The first not-yet-due period remains available even after a multi-year outage.
            month, day = plan['billing_month'], plan['billing_day']
            resume = max(_following(due, month), today)
            stop = _on_or_after(resume, day, month)
            occurrence = due
            while occurrence < stop:
                self.db.execute('INSERT OR IGNORE INTO cost_periods(scope,cost_id,month,entry_id) VALUES (?,?,?,NULL)',
                                (site, cost_id, _period_key(occurrence, month)))
                occurrence = _due(_following(occurrence, month), day, month)
            self._advance(site, plan, resume)
            self.book._audit('cashbook.recurring.skip', cost_id, f'{expected_due} 至 {today.isoformat()} 核对后跳过，不补记')
            return self._schedule_fields(site, cost_id)

    def etag(self, data):
        return '"' + _digest([self._site(), data])[:32] + '"'

"""The pricing editor and cashbook edit the same costs. Only verified payments enter the book.

An old cost has site credits, not money; even a recorded date is not a receipt. Keep the
old API representation intact. Newly priced rows have a stable ID and a conversion snapshot.
One SQLite transaction commits that document, its actual payments and their revisions.
"""

from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from typing import Literal

from pydantic import Field, ValidationError

from .operations import CashbookError
from .schemas import CostItem, Input, PricingSettings
from .store import utcnow

LEGACY = ('name', 'amount', 'period', 'payment_icon', 'payment_method', 'paid_at')
WRITABLE = ('name', 'period', 'payment_icon', 'payment_method', 'paid_at', 'currency', 'original_amount')
NO_LINK = {'entry_id': None, 'entry_state': None}
MAX = Decimal('1000000000')


class CostEdit(Input):
    """Only submit fields changed. A legacy confirmation needs both real monetary inputs."""
    name: str | None = Field(default=None, min_length=1, max_length=100)
    period: Literal['day', 'month', 'year'] | None = None
    payment_icon: str | None = Field(default=None, max_length=20)
    payment_method: str | None = Field(default=None, max_length=40)
    paid_at: str | None = Field(default=None, max_length=10)
    currency: Literal['CNY', 'USD'] | None = None
    original_amount: Decimal | None = Field(default=None, gt=0, le=MAX, decimal_places=2)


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
    def __init__(self, store, book, site, basis):
        self.store, self.db, self.book = store, store._db, book
        self.site, self.basis = site, basis
        with store._lock, self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS pricing_cost_ids (cost_id TEXT PRIMARY KEY, scope TEXT NOT NULL)')
            self._document_key(self._site())

    def _site(self):
        return (self.site() or '').strip().rstrip('/')

    def _document_key(self, site):
        # On upgrade, the existing document belongs only to the instance the helper was bound
        # to. Keep its key (including older integrations), never adopt it on another site.
        home = self.store.get_setting('pricing_settings_scope')
        if home is None and site:
            self.db.execute('INSERT INTO settings(key,value) VALUES (?,?)', ('pricing_settings_scope', json.dumps(site)))
            home = site
        return 'pricing_settings' if (home or '') == site else 'pricing_settings:' + _digest(site)

    def _read(self, site, key):
        try:
            value = PricingSettings.model_validate(self.store.get_setting(key, {}))
        except (ValidationError, json.JSONDecodeError):
            value = PricingSettings()
        data = value.model_dump(mode='json')
        for i, row in enumerate(data['cost_items']):
            if not row['currency']:
                data['cost_items'][i] = {k: row[k] for k in LEGACY}
            else:
                row.update(self.book.cost_item_link(site, row['cost_id']) or NO_LINK)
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

    def save(self, value, expected=None, *, edit=None):
        site = self._site()
        with self.store._lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            key = self._document_key(site)
            old = self._read(site, key)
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
            for n, item in enumerate(value.cost_items):
                row = doc['cost_items'][n]
                if item.currency is None:
                    row = {k: row[k] for k in LEGACY}
                    # An old editor may omit all fields added since it shipped. Preserve the
                    # full verified row when echoed unmodified; never downgrade it to credits.
                    match = next((r for r in old_rows if r['status'] != 'legacy' and r['cost_id'] not in used
                                  and all(row[k] == r[k] for k in LEGACY)), None)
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
                if not cost_id:
                    # A replay of the same whole-document PUT (including duplicate-looking
                    # expenses) must reuse its first IDs, not book the same payments again.
                    original = _original_key(row)
                    match = next((r for r in old_rows if r['cost_id'] not in used and r.get('currency')
                                  and original == _original_key(r)), None)
                    if match:
                        cost_id = match['cost_id']
                    else:
                        unidentified_change = True
                        # The document may echo one existing ID and append a second payment
                        # with identical fields but no ID. The existing ID occupies its slot.
                        while not cost_id or cost_id in used:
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
                link = self.book.cost_item_link(site, cost_id)
                if link and not item.paid_at:
                    raise CashbookError('已入账的成本不能移除支付日期；如未付款，请在运营流水作废该笔支出', 409)
                if item.paid_at:
                    row.update(self.book.apply_cost_item(site, row))
            if unidentified_change and any(r.get('entry_id') and r['cost_id'] not in used for r in old_rows):
                raise CashbookError('无法区分新增成本与已入账付款的更正，请刷新后保留成本项标识再保存', 409)
            # Do not call Store.set_setting or Cashbook's stand-alone writes here: their
            # connection context managers commit separately, breaking multi-row rollback.
            self.db.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                            (key, json.dumps(doc)))
            self.db.execute('INSERT INTO audit(at,action,target,status,detail) VALUES (?,\'pricing.update\',\'pricing\',\'ok\',?)',
                            (utcnow(), f'cost_items={len(value.cost_items)}, model_prices={len(value.model_prices)}'))
            self.db.execute('DELETE FROM audit WHERE id <= (SELECT COALESCE(MAX(id),0)-10000 FROM audit)')
            return doc

    def etag(self, data):
        return '"' + _digest([self._site(), data])[:32] + '"'

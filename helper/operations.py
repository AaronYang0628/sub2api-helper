'''Operations cash book: yuan actually received and paid, kept apart from site credits.

The book never reads balances, recharge bonuses, redeem codes or usage billing. Money is
an integer number of fen in SQLite and a fixed two-decimal string in every response. A
correction is a new revision written in the same transaction as the change it describes,
so no edit overwrites history. Order sync is read-only, administrator-triggered, bounded
and commits only a complete scan.
'''

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import re
from typing import Literal
from unicodedata import category as char_category, normalize
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .schemas import PaidTime, PriceBasis, SubscriptionPlatform
from .store import utcnow
from .subscription_platforms import SUBSCRIPTION_PLATFORMS
from .upstream import UpstreamError

CURRENCY = 'CNY'
CENT = Decimal('0.01')
MAX_AMOUNT = Decimal('1000000000')
MIN_YEAR, MAX_YEAR = 2000, 9998
DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE = 20, 200
SYNC_TIMEOUT_SECONDS = 120
UNRESOLVED_LIMIT = 200
# Upstream order statuses whose receipt is verified for a balance order paid in CNY, and the
# statuses a paid order can move to afterwards. FAILED also occurs before any payment; the
# absence of paid_at tells the two apart.
CONFIRMED_STATUSES = frozenset({'PAID', 'RECHARGING', 'COMPLETED'})
REFUND_FINAL = frozenset({'PARTIALLY_REFUNDED', 'REFUNDED'})
REFUND_PENDING = frozenset({'REFUND_REQUESTED', 'REFUNDING', 'REFUND_PENDING'})
REFUND_FAILED = 'REFUND_FAILED'
PAID_STATUSES = CONFIRMED_STATUSES | REFUND_FINAL | REFUND_PENDING | {REFUND_FAILED, 'FAILED'}

INCOME_CATEGORIES = ('recharge', 'other_income')
EXPENSE_CATEGORIES = ('subscription', 'servers', 'network', 'electricity', 'maintenance', 'refund', 'fees', 'other_expense')
CATEGORIES = {'income': INCOME_CATEGORIES, 'expense': EXPENSE_CATEGORIES}
# Cost templates use concrete public expense labels, never private budget names.
COST_CATEGORIES = {'subscription': '官方订阅', 'servers': '服务器', 'network': '网络', 'electricity': '电费',
                   'maintenance': '运维', 'refund': '退款', 'fees': '手续费'}
UNCLASSIFIED = 'unclassified'
# The member preflight, the grouped total and the partial index must cover exactly the same rows.
OVERHEAD_FILTER = """state='valid' AND direction='expense' AND source IN ('manual','cost_item','import')
                     AND category IN ('servers','network','electricity','maintenance','fees')"""
# Old versions assigned other_expense to every linked receipt without asking. Interpret
# only those rows as unclassified when reading; don't rewrite receipts or their revisions.
VIEW_CATEGORY = f"CASE WHEN source='cost_item' AND category='other_expense' THEN '{UNCLASSIFIED}' ELSE category END"
CUSTOM_ID = re.compile(r'custom_[0-9a-f]{32}\Z')
# The current note (including a cost item's name) is public. The separate payer fields,
# vouchers and revision history stay with management.
PUBLIC_FIELDS = ('date', 'paid_time', 'direction', 'category', 'amount', 'note')
ADMIN_FIELDS = PUBLIC_FIELDS + ('person', 'public_person', 'id', 'revision', 'source', 'payment_icon', 'payment_method',
                                'reference', 'order_id', 'currency', 'original_amount', 'cny_per_usd', 'discounted_original_amount', 'actual_amount')
# The payment marks the public book may name: the id payment-icons.js draws and the label it prints.
# A public row carries both only when its stored icon is exactly one of these ids. The administrator's
# own wording for a method (`payment_method`) is never published, and neither is a stored icon the
# marks do not know (an old or corrupt row).
PAYMENT_METHODS = {
    'alipay': '支付宝', 'wechat': '微信支付', 'card': '银行卡/信用卡', 'stripe': 'Stripe', 'paypal': 'PayPal', 'visa': 'Visa',
    'mastercard': 'Mastercard', 'unionpay': '银联', 'usdt': 'USDT', 'bank': '银行转账', 'cash': '现金',
}
# What upstream last reported about an order. Kept so its hint can be recomputed after local edits.
FACTS = ('order_type', 'status', 'currency', 'amount', 'paid_at', 'paid_date', 'refund_at', 'payment_type', 'provider_key', 'user_name')
# Never expose or adopt records without an upstream scope.
VISIBLE = "scope=?"
# Only these reviewed v0.2.24 providers settle in CNY regardless of a missing snapshot.
# The list serializes missing/invalid snapshot currency as CNY even for multi-currency providers.
CNY_PROVIDERS = frozenset({"alipay", "wxpay", "easypay"})
UNKNOWN_ORDER = '订单尚未同步，无法关联；请先同步订单'

# Why an order waits in the review area. The administrator sees these fixed texts, never an upstream body.
REVIEW_REASONS = {
    'currency': '订单币种不是人民币或缺失，未自动入账',
    'currency_unverified': '上游返回人民币，但无法区分实际币种与默认回退；请核实实收后入账',
    'bill_conflict': '同日同额已有导入收入，请核实是否为同一笔；未重复计入',
    'amount': '订单实收金额或付款时间无法确认，未自动入账',
    'subscription': '订单不是余额充值（如订阅）或类型缺失，金额口径未经核对，未自动入账',
    'unconfirmed': '订单有付款时间但收款状态未确认，未自动入账',
    'refunded': '订单已发生退款，请按实际人民币金额登记退款支出',
    'refund_partial': '已登记部分退款，尚未达到该订单实收；请继续登记其余实际退款，或确认已核清',
    'refund_pending': '订单有退款请求或退款处理中，尚未确认退款，未扣减',
    'refund_failed': '订单退款失败或结果不明，请核对后登记实际退款',
    'changed': '订单金额或付款时间与已入账记录不一致，请核对',
    'voided': '该订单的入账记录已作废，请重新登记或确认无需入账',
}
SYNC_ERRORS = {
    'payments_off': 'sub2api 未启用在线支付，当前按手工口径记账',
    'forbidden': 'sub2api 拒绝读取订单，请检查管理员 Key 的权限',
    'missing': 'sub2api 没有订单接口，请检查上游版本',
    'timeout': '读取订单超时，已保留上次完整快照',
    'incomplete': '订单列表在读取期间发生变化或结构不兼容，已保留上次完整快照',
    'unavailable': 'sub2api 暂时无法读取订单，已保留上次完整快照',
}

SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS expense_categories (
        scope TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, normalized TEXT NOT NULL,
        active INTEGER NOT NULL, PRIMARY KEY(scope,id), UNIQUE(scope,normalized))''',
    '''CREATE TABLE IF NOT EXISTS cashbook_entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, date TEXT NOT NULL,
        direction TEXT NOT NULL, category TEXT NOT NULL, amount INTEGER NOT NULL,
        person_raw TEXT, payment_icon TEXT NOT NULL DEFAULT '',
        payment_method TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
        reference TEXT NOT NULL DEFAULT '', source TEXT NOT NULL, order_id INTEGER,
        state TEXT NOT NULL, revision INTEGER NOT NULL, request_key TEXT, fingerprint TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''',
    'CREATE UNIQUE INDEX IF NOT EXISTS idx_cashbook_entries_key ON cashbook_entries(request_key) WHERE request_key IS NOT NULL',
    'CREATE INDEX IF NOT EXISTS idx_cashbook_entries_order ON cashbook_entries(scope, order_id)',
    'CREATE INDEX IF NOT EXISTS idx_cashbook_entries_list ON cashbook_entries(scope, date, state)',
    '''CREATE TABLE IF NOT EXISTS cashbook_revisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id INTEGER NOT NULL, revision INTEGER NOT NULL,
        action TEXT NOT NULL, old_value TEXT, new_value TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL)''',
    'CREATE INDEX IF NOT EXISTS idx_cashbook_revisions_entry ON cashbook_revisions(entry_id, revision)',
    '''CREATE TABLE IF NOT EXISTS cashbook_orders (
        scope TEXT NOT NULL, order_id INTEGER NOT NULL, state TEXT NOT NULL, entry_id INTEGER,
        order_type TEXT, status TEXT, currency TEXT, amount INTEGER, paid_at TEXT, paid_date TEXT,
        refund_at TEXT, refund_covered TEXT, payment_type TEXT, provider_key TEXT, user_name TEXT,
        review TEXT NOT NULL DEFAULT '', acked TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
        PRIMARY KEY (scope, order_id))''',
    '''CREATE TABLE IF NOT EXISTS cashbook_sync (
        scope TEXT PRIMARY KEY, state TEXT NOT NULL, last_complete_at TEXT, last_attempt_at TEXT,
        error TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL)''',
)


class CashbookError(RuntimeError):
    '''A book-keeping failure whose detail is a fixed message, safe to show in the helper UI.'''

    def __init__(self, detail, status=422):
        super().__init__(detail)
        self.detail = detail
        self.status = status
        self.status_code = status


def money(cents):
    sign = '-' if cents < 0 else ''
    whole, fraction = divmod(abs(int(cents)), 100)
    return f'{sign}{whole}.{fraction:02d}'


def cents(value, *, allow_zero=False):
    '''Integer fen of an exact decimal amount with at most two decimal places, else None.
    A float never arrives here: order amounts are parsed as Decimal from the JSON text.
    `allow_zero` admits exactly 0.00 for a discounted expense; zero is still no booked amount.'''
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        return None
    try:
        amount = Decimal(value)
    except (InvalidOperation, ValueError, OverflowError):
        return None
    if not amount.is_finite() or amount < 0 or amount > MAX_AMOUNT or -amount.as_tuple().exponent > 2:
        return None
    if amount == 0 and not allow_zero:
        return None
    return int(amount.scaleb(2).to_integral_value())


MAX_CENTS = cents(MAX_AMOUNT)  # the largest amount the book accepts, in fen


def instant(value):
    '''A timezone-aware RFC 3339 timestamp as a normalized UTC ISO string, else None.'''
    if not isinstance(value, str) or not 20 <= len(value) <= 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        return None


def _local_payment(paid_at, zone):
    '''Derive both parts from the same aware instant, never from the entry creation date.'''
    try:
        local = datetime.fromisoformat(paid_at).astimezone(zone) if paid_at else None
    except OverflowError:
        local = None
    return (local.date().isoformat(), local.strftime('%H:%M')) if local else (None, None)


def payment_icon(payment_type):
    base = str(payment_type or '').lower()
    if base.startswith('alipay'):
        return 'alipay'
    if base.startswith('wxpay') or base.startswith('wechat'):
        return 'wechat'
    if base in ('stripe', 'card', 'link'):
        return 'stripe'
    return 'card' if base == 'airwallex' else ''


FALLBACK = '用户'


def masked_names(names):
    '''Masked public label per stored username: the first two characters and stars, as the
    ranking page masks a name. A name that is empty, an e-mail address or not printable, or a
    label that is itself a complete name among the orders, becomes the fallback.'''
    complete = {name.strip().lower() for name in names if isinstance(name, str)}
    labels = {}
    for raw in names:
        if (not isinstance(raw, str) or not raw.strip() or '@' in raw or not raw.isprintable()
                or any(char_category(char) == 'Cc' for char in raw)):
            labels[raw] = FALLBACK
            continue
        name = raw.strip()
        masked = (name[:2] if len(name) > 2 else name[:1]) + '***'
        labels[raw] = FALLBACK if masked == name or masked.lower() in complete else masked
    return labels


def problem(order):
    '''Why an order without a receipt cannot be booked automatically; None when it can.'''
    status = order['status']
    # FAILED precedes a payment too; only paid_at tells a paid order that failed apart.
    if order['paid_at'] is None and status not in PAID_STATUSES - {'FAILED'}:
        return 'ignore'
    if order['order_type'] != 'balance':
        return 'subscription'
    if order['currency'] != CURRENCY:
        return 'currency'
    if order['amount'] is None or order['paid_date'] is None:
        return 'amount'
    if status in CONFIRMED_STATUSES:
        return None if order['provider_key'] in CNY_PROVIDERS else 'currency_unverified'
    if status in REFUND_FINAL:
        return 'refunded'
    if status in REFUND_PENDING:
        return 'refund_pending'
    return 'refund_failed' if status == REFUND_FAILED else 'unconfirmed'


def _period(period):
    '''A year or month of the site's calendar as a half-open range of local dates.'''
    digits = period.replace('-', '') if isinstance(period, str) else ''
    if isinstance(period, str) and period.isascii() and digits.isdigit():
        if len(period) == 4:
            year = int(period)
            if MIN_YEAR <= year <= MAX_YEAR:
                return f'{year}-01-01', f'{year + 1}-01-01'
        if len(period) == 7 and period[4] == '-':
            year, month = int(period[:4]), int(period[5:])
            if MIN_YEAR <= year <= MAX_YEAR and 1 <= month <= 12:
                start = date(year, month, 1)
                return start.isoformat(), (start + timedelta(days=32)).replace(day=1).isoformat()
    raise CashbookError('统计期间格式必须为 YYYY 或 YYYY-MM', 422)


def _paging(page, page_size):
    if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise CashbookError('分页参数无效', 422)
    return page, page_size


def _entry_id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise CashbookError('记录 ID 无效', 422)
    return value


def _order_id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise CashbookError('订单 ID 无效', 422)
    return value


def _reason(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 200 or any(char_category(char) == 'Cc' for char in value):
        raise CashbookError('更正原因必须为 1 至 200 个字符，且不含控制字符')
    return value.strip()


def _entry_platform(category, platform, *, allow_missing=False):
    if category != 'subscription':
        return None
    if platform in SUBSCRIPTION_PLATFORMS or (platform is None and allow_missing):
        return platform
    raise CashbookError('官方订阅需要选择订阅平台（公开）')


def _request_key(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or any(not 33 <= ord(char) <= 126 for char in value):
        raise CashbookError('请求幂等键必须为 1 至 128 个可打印 ASCII 字符，且不含空格')
    return value


def _failure(exc):
    status = exc.status if type(getattr(exc, 'status', None)) is int else 0
    if status in (401, 403):
        return 'forbidden'
    if status == 404:
        return 'missing'
    return 'incomplete' if status == 409 else 'unavailable'


def _fingerprint(value):
    parts = [value.date, value.direction, value.category, str(value.amount.quantize(CENT)), value.person or '',
             value.payment_icon, value.payment_method, value.note or '', value.reference or '', value.order_id]
    # Preserve pre-currency CNY request keys. Hash what the caller entered, not today's exchange rate.
    if value.currency != CURRENCY:
        parts.append(value.currency)
    if value.category == 'subscription' and value.subscription_platform is not None:
        parts.append(value.subscription_platform)
    # A pre-discount request key stays unchanged; a recorded discount is tagged so neither a currency
    # nor a platform string can collide with it, and an explicit 0.00 differs from an omitted one.
    if value.discounted_amount is not None:
        normalized = value.discounted_amount.quantize(CENT)
        parts.append(('discounted_amount', '0.00' if normalized == 0 else str(normalized)))
    if value.paid_time is not None:  # old requests and explicit null still share the original key
        parts.append(('paid_time', value.paid_time))
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


class _Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


def _printable(value, label):
    if value is not None and any(char_category(char) == 'Cc' for char in value):
        raise ValueError(f'{label}不能包含控制字符')
    return value


def _calendar_date(value):
    parts = value.split('-')
    if len(value) != 10 or len(parts) != 3 or [len(part) for part in parts] != [4, 2, 2] or not value.replace('-', '').isascii() or not value.replace('-', '').isdigit():
        raise ValueError('日期格式必须为 YYYY-MM-DD')
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError('日期不是有效的公历日期') from None
    if not MIN_YEAR <= parsed.year <= MAX_YEAR:
        raise ValueError(f'年份需在 {MIN_YEAR} 至 {MAX_YEAR} 之间')


class Entry(_Input):
    '''One actual receipt or payment, with amount in the original currency. Manual entries never
    call a recharge or redeem endpoint; `order_id` only links to an order the book knows.'''
    date: str
    paid_time: PaidTime = None
    direction: Literal['income', 'expense']
    category: str
    subscription_platform: SubscriptionPlatform | None = None
    amount: Decimal = Field(gt=0, le=MAX_AMOUNT, max_digits=12, decimal_places=2)
    currency: Literal['CNY', 'USD'] = 'CNY'
    # Who paid or was paid, as the administrator knows them. Management only: the public projection
    # carries no name. Never an e-mail address.
    person: str | None = Field(default=None, max_length=40)
    payment_icon: Literal['', 'alipay', 'wechat', 'card', 'stripe', 'paypal', 'visa', 'mastercard', 'unionpay', 'usdt', 'bank', 'cash'] = ''
    payment_method: str = Field(default='', max_length=40)
    note: str | None = Field(default=None, max_length=500)
    # Private voucher number for reconciliation. Never shown to ordinary users.
    reference: str | None = Field(default=None, max_length=200)
    order_id: int | None = Field(default=None, ge=1, le=2**63 - 1, strict=True)
    # What was actually paid for an expense after a discount, in the original currency. Never
    # derived from the CNY booking: None means none was recorded, and 0.00 means exactly zero.
    discounted_amount: Decimal | None = Field(default=None, ge=0, le=MAX_AMOUNT, max_digits=12, decimal_places=2)

    @field_validator('amount')
    @classmethod
    def exact_fen(cls, value):
        # Pydantic's decimal_places ignores trailing zeros; the cashbook rejects extra precision.
        if cents(value) is None:
            raise ValueError('原币金额最多两位小数')
        return value

    @field_validator('discounted_amount', mode='before')
    @classmethod
    def empty_discount_is_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator('discounted_amount')
    @classmethod
    def exact_discounted_fen(cls, value):
        if value is not None and cents(value, allow_zero=True) is None:
            raise ValueError('折扣后金额最多两位小数')
        return value

    @field_validator('date')
    @classmethod
    def calendar_date(cls, value):
        _calendar_date(value)
        return value

    @field_validator('category')
    @classmethod
    def known_category(cls, value):
        if value not in INCOME_CATEGORIES + EXPENSE_CATEGORIES and not CUSTOM_ID.fullmatch(value):
            raise ValueError('收支分类无效')
        return value

    @field_validator('person')
    @classmethod
    def public_person(cls, value):
        if value is None or not value:
            return None
        if '@' in value or not value.isprintable():
            raise ValueError('公开名称不能包含邮箱或不可见字符')
        return _printable(value, '公开名称')

    @field_validator('payment_method')
    @classmethod
    def method(cls, value):
        return _printable(value, '支付方式')

    @field_validator('note')
    @classmethod
    def note_text(cls, value):
        return _printable(value, '备注')

    @field_validator('reference')
    @classmethod
    def reference_text(cls, value):
        if value and not value.isprintable():
            raise ValueError('凭证编号不能包含不可见字符')
        return value

    @model_validator(mode='after')
    def direction_matches_category(self):
        if self.category not in CATEGORIES[self.direction] and not (self.direction == 'expense' and CUSTOM_ID.fullmatch(self.category)):
            raise ValueError('收支方向与分类不匹配')
        if self.direction != 'expense' and self.discounted_amount is not None:
            raise ValueError('仅支出记录支持填写折扣后金额')
        return self


class EntryChange(Entry):
    '''A correction: the whole entry as it should read now, checked against the revision read.'''
    revision: int = Field(ge=1, strict=True)
    reason: str = Field(min_length=1, max_length=200)

    @field_validator('reason')
    @classmethod
    def reason_text(cls, value):
        return _printable(value, '更正原因')


class EntryVoid(_Input):
    revision: int = Field(ge=1, strict=True)
    reason: str = Field(min_length=1, max_length=200)

    @field_validator('reason')
    @classmethod
    def reason_text(cls, value):
        return _printable(value, '更正原因')


class Cashbook:
    '''One site's book. `scope()` names the bound sub2api instance and `timezone()` the site's
    zone; both are callables because either can change while the helper runs.'''

    def __init__(self, store, scope, timezone):
        self._store, self._db, self._lock = store, store._db, store._lock
        self._scope, self._timezone = scope, timezone
        self._sync_lock = asyncio.Lock()
        with self._lock, self._db:
            # Plain statements in one transaction: executescript would commit midway.
            self._db.execute('BEGIN IMMEDIATE')
            for statement in SCHEMA:
                self._db.execute(statement)
            # A legacy amount is already exact CNY fen. Read it in place without a table rewrite,
            # and never alter the revision JSON or request fingerprints that predate this migration.
            columns = {row['name'] for row in self._db.execute('PRAGMA table_info(cashbook_entries)')}
            for name, definition in [('currency', "TEXT NOT NULL DEFAULT 'CNY'"), ('original_amount', 'INTEGER'),
                                     ('cny_per_usd', 'TEXT'), ('subscription_platform', 'TEXT'),
                                     ('discounted_original_amount', 'INTEGER'), ('discounted_amount', 'INTEGER'),
                                     ('paid_time', 'TEXT')]:
                if name not in columns:
                    self._db.execute(f'ALTER TABLE cashbook_entries ADD COLUMN {name} {definition}')
            self._restore_order_times()
            # A busy ledger can contain far more top-ups than operating expenses.
            self._db.execute(f'CREATE INDEX IF NOT EXISTS idx_cashbook_overhead ON cashbook_entries(scope, date) WHERE {OVERHEAD_FILTER}')
            self._db.execute('''CREATE INDEX IF NOT EXISTS idx_cashbook_subscriptions
                ON cashbook_entries(scope, date) WHERE state='valid' AND direction='expense' AND category='subscription' ''')

    def _restore_order_times(self):
        '''Upgrade only this site's linked automatic receipts from its own order snapshot.
        A database may hold multiple sites with different time zones. Never rewrite history.'''
        try:
            site, zone = self._site(), self._zone()
        except CashbookError:  # an unbound instance has no authoritative local calendar
            return
        rows = self._db.execute('''
            SELECT e.id, e.date, o.paid_at FROM cashbook_entries e JOIN cashbook_orders o
              ON o.scope=e.scope AND o.order_id=e.order_id AND o.entry_id=e.id
            WHERE e.scope=? AND e.source='order' AND e.direction='income' AND e.state='valid'
              AND e.paid_time IS NULL AND e.currency='CNY' AND o.currency='CNY'
              AND o.state='booked' AND o.order_type='balance' AND o.amount=e.amount AND o.paid_date=e.date''', (site,))
        for row in rows:
            day, minute = _local_payment(instant(row['paid_at']), zone)
            if day == row['date'] and minute:
                self._db.execute('UPDATE cashbook_entries SET paid_time=? WHERE id=?', (minute, row['id']))

    @staticmethod
    def _original_cents(entry):
        return entry['original_amount'] if entry['original_amount'] is not None else entry['amount']

    @staticmethod
    def _public_usd(entry):
        '''The dollars an official subscription expense recorded, as the integer cents the book
        stored. None for any other category, direction or currency and for anything but a real
        positive amount within the book's range. Unlike `_original_cents`, a row without one is
        never read as its CNY amount: nothing is derived for the public projection.'''
        value = entry['original_amount']
        if (entry['direction'], entry['category'], entry['currency']) != ('expense', 'subscription', 'USD'):
            return None
        # SQLite returns a stored integer as int; text, real, blob and NULL are not stored cents.
        return value if type(value) is int and 0 < value <= MAX_CENTS else None

    def _booked_money(self, value, previous=None):
        '''Book integer fen and keep the exact rate used. Never reprice an unchanged original amount.
        A recorded discount is booked the same way at the same frozen rate; it never feeds the
        original booking, and an unchanged original amount never re-reads today's rate for it.'''
        original = cents(value.amount)
        base = None
        if previous is not None:
            same_original = value.currency == previous['currency'] and original == self._original_cents(previous)
            # An older console echoes the projected CNY amount and has no currency field.
            if same_original or ('currency' not in value.model_fields_set and original == previous['amount']):
                base = {field: previous[field] for field in ('amount', 'currency', 'original_amount', 'cny_per_usd')}
        if base is None:
            base = {'amount': original, 'currency': value.currency, 'original_amount': original, 'cny_per_usd': None}
            if value.currency != CURRENCY:
                rate = format(self._usd_rate(), 'f')
                base['cny_per_usd'] = rate
                base['amount'] = self._convert(value.amount, rate, '折算后的人民币金额需在 0.01 至 1000000000.00 元之间')
        discount = self._booked_discount(value, base, previous)
        return {**base, **discount}

    def _usd_rate(self):
        '''The rate today's conversion must use, or a refusal to book dollar money without one.'''
        try:
            basis = self._store.get_setting('price_basis', {})
            rate = PriceBasis(cny_per_usd=basis.get('cny_per_usd')).cny_per_usd if isinstance(basis, dict) else None
        except ValueError:  # malformed settings or invalid rate
            rate = None
        if rate is None:
            raise CashbookError('请先在价格比较基准中设置有效的美元兑人民币汇率，再登记美元流水')
        return rate

    @staticmethod
    def _convert(dollars, rate, error, *, allow_zero=False):
        '''Integer fen of a dollar amount at the exact stored or current rate, or a refusal.
        A discounted expense may convert to exactly zero; a booked amount never may. A stored rate
        that no longer reads as a valid rate refuses the conversion outright: never re-read as zero
        dollars and never silently replaced by today's rate.'''
        if not isinstance(rate, str) or not rate:
            raise CashbookError('请先在价格比较基准中设置有效的美元兑人民币汇率，再登记美元流水')
        try:
            valid = PriceBasis(cny_per_usd=rate).cny_per_usd
        except ValueError:
            valid = None
        if valid is None:
            raise CashbookError('该记录保存的汇率无效，无法重新折算')
        converted = (Decimal(dollars) * valid).quantize(CENT, rounding=ROUND_HALF_UP)
        amount = cents(converted, allow_zero=allow_zero)
        if amount is None:
            raise CashbookError(error)
        return amount

    def _booked_discount(self, value, base, previous):
        '''Integer fen of what was actually paid for an expense, frozen with its booking. Only an
        expense can have one; anything else and anything not recorded is NULL, never zero.'''
        empty = {'discounted_original_amount': None, 'discounted_amount': None}
        if value.direction != 'expense':
            return empty
        # An older client that never heard of discounts keeps a stored one as long as the money
        # it echoes still reads the same, and drops it when the currency itself changes.
        if previous is not None and 'discounted_amount' not in value.model_fields_set:
            if previous['direction'] != 'expense' or previous['discounted_original_amount'] is None:
                return empty
            same_money = base['currency'] == previous['currency'] and base['cny_per_usd'] == previous['cny_per_usd']
            if same_money and previous['discounted_amount'] is not None:
                return {'discounted_original_amount': previous['discounted_original_amount'],
                        'discounted_amount': previous['discounted_amount']}
            if base['currency'] != previous['currency']:
                return empty  # a changed currency must never read old dollars as yuan or vice versa
            if base['currency'] == CURRENCY:
                return {'discounted_original_amount': previous['discounted_original_amount'],
                        'discounted_amount': previous['discounted_original_amount']}
            converted = self._convert(Decimal(previous['discounted_original_amount']) / 100, base['cny_per_usd'],
                                      '折算后的实际支出人民币金额需在 0.00 至 1000000000.00 元之间', allow_zero=True)
            return {'discounted_original_amount': previous['discounted_original_amount'], 'discounted_amount': converted}
        # Omitted at creation or explicitly cleared by a correction: no discount is recorded.
        if value.discounted_amount is None:
            return empty
        disc_orig = cents(value.discounted_amount, allow_zero=True)
        if (previous is not None and base['currency'] == previous['currency'] and base['cny_per_usd'] == previous['cny_per_usd']
                and disc_orig == previous['discounted_original_amount'] and previous['discounted_amount'] is not None):
            return {'discounted_original_amount': previous['discounted_original_amount'],
                    'discounted_amount': previous['discounted_amount']}
        if base['currency'] == CURRENCY:
            return {'discounted_original_amount': disc_orig, 'discounted_amount': disc_orig}
        converted = self._convert(value.discounted_amount, base['cny_per_usd'], '折算后的实际支出人民币金额需在 0.00 至 1000000000.00 元之间', allow_zero=True)
        return {'discounted_original_amount': disc_orig, 'discounted_amount': converted}

    def _site(self):
        try:
            value = self._scope()
        except Exception:
            value = ''
        site = str(value or '').strip().rstrip('/')
        if not site:
            raise CashbookError('请先连接 sub2api，再查看或记账', 503)
        return site

    def _zone(self):
        try:
            return ZoneInfo(str(self._timezone() or 'UTC'))
        except (ZoneInfoNotFoundError, ValueError):
            raise CashbookError('站点时区无效', 500) from None

    def categories(self):
        site = self._site()
        with self._lock:
            return ([{'id': key, 'name': label, 'active': True} for key, label in COST_CATEGORIES.items()] +
                    [{'id': r['id'], 'name': r['name'], 'active': bool(r['active'])} for r in self._db.execute(
                        'SELECT id,name,active FROM expense_categories WHERE scope=? ORDER BY rowid', (site,))])

    def add_category(self, name):
        site = self._site()
        name = name.strip()
        if not 1 <= len(name) <= 40 or not name.isprintable():
            raise CashbookError('公开分类名称须为 1 至 40 个可见字符')
        normalize_name = lambda label: normalize('NFKC', label).casefold()
        key = normalize_name(name)
        with self._lock, self._db:
            if any(normalize_name(c['name']) == key for c in self.categories()) or key in {'未分类', '待选分类', '其他支出', '其他收入', '充值'}:
                raise CashbookError('分类名称已存在或为保留名称', 409)
            if self._db.execute('SELECT COUNT(*) FROM expense_categories WHERE scope=?', (site,)).fetchone()[0] >= 500:
                raise CashbookError('本站自定义分类已达上限', 409)
            ident = 'custom_' + uuid4().hex
            self._db.execute('INSERT INTO expense_categories(scope,id,name,normalized,active) VALUES (?,?,?,?,1)', (site, ident, name, key))
            self._audit('cashbook.category.create', ident)
            return {'id': ident, 'name': name, 'active': True}

    def deactivate_category(self, ident):
        site = self._site()
        with self._lock, self._db:
            if ident in COST_CATEGORIES:
                raise CashbookError('预设分类不能停用', 409)
            row = self._db.execute('SELECT name,active FROM expense_categories WHERE scope=? AND id=?', (site, ident)).fetchone()
            if not row:
                raise CashbookError('分类不存在', 404)
            if row['active']:
                self._db.execute('UPDATE expense_categories SET active=0 WHERE scope=? AND id=?', (site, ident))
                self._audit('cashbook.category.deactivate', ident)
            return {'id': ident, 'name': row['name'], 'active': False}

    def check_cost_category(self, site, ident, previous=None):
        if ident in COST_CATEGORIES:
            return
        row = self._db.execute('SELECT active FROM expense_categories WHERE scope=? AND id=?', (site, ident)).fetchone()
        if not row or (not row['active'] and ident != previous):
            raise CashbookError('请选择本站启用的具体成本分类')

    # Pricing settings and the linked outgoing payment must share the caller's transaction.
    def _cost_receipt(self, site, cost_id):
        key = 'cost:' + hashlib.sha256(f'{site}\0{cost_id}'.encode()).hexdigest()
        return key, self._db.execute("SELECT * FROM cashbook_entries WHERE scope=? AND request_key=? AND source='cost_item'", (site, key)).fetchone()

    def cost_item_link(self, site, cost_id):
        _, row = self._cost_receipt(site, cost_id)
        return {'entry_id': row['id'], 'entry_state': row['state']} if row is not None else None

    def apply_cost_item(self, site, item):
        """Upsert one verified payment per stable cost ID. Never resurrect a voided payment."""
        if not self._db.in_transaction or site != self._site():
            raise CashbookError('站点已变更，请重新打开成本项', 409)
        key, old = self._cost_receipt(site, item['cost_id'])
        if old is not None and old['state'] == 'voided':
            return {'entry_id': old['id'], 'entry_state': 'voided'}
        now = utcnow()
        fields = {'date': item['paid_at'], 'paid_time': item.get('paid_time', old['paid_time'] if old else None),
                  'amount': cents(Decimal(str(item['cny_amount']))),
                  'original_amount': cents(Decimal(str(item['original_amount']))), 'currency': item['currency'],
                  'cny_per_usd': str(item['cny_per_usd']) if item['currency'] == 'USD' else None,
                  'payment_icon': item.get('payment_icon') or '', 'payment_method': item.get('payment_method') or '',
                  'note': item['name']}
        if not fields['date'] or fields['amount'] is None or fields['original_amount'] is None:
            raise CashbookError('成本付款需要有效的原币金额、人民币金额和付款日期')
        if item.get('category'):
            category = fields['category'] = item['category']
            platform = item.get('subscription_platform')
            if category == 'subscription' and old is not None and old['category'] == category and platform is None:
                platform = old['subscription_platform']  # a receipt-only backfill survives an older template
            fields['subscription_platform'] = _entry_platform(category, platform, allow_missing=True)
        if old is None or (old['date'], old['amount']) != (fields['date'], fields['amount']):
            if self._db.execute("""SELECT 1 FROM cashbook_entries WHERE scope=? AND date=? AND amount=?
                                   AND direction='expense' AND source IN ('import','recurring_cost') AND state='valid' LIMIT 1""",
                                (site, fields['date'], fields['amount'])).fetchone():
                raise CashbookError('同日同额已有导入或定期支出，请先核对，未重复登记', 409)
        if old is None:
            values = dict({'category': UNCLASSIFIED}, **fields, direction='expense', person_raw=None,
                          reference='', source='cost_item', order_id=None)
            entry_id = self._insert(site, values, now, key)
            self._revise(self._entry(entry_id), 'create', None, now, '成本项付款')
            self._audit('cashbook.cost.create', entry_id, '成本项付款')
        else:
            entry_id = old['id']
            if any(old[k] != v for k, v in fields.items()):
                self._db.execute('UPDATE cashbook_entries SET '+','.join(f'{k}=?' for k in fields)+', revision=revision+1, updated_at=? WHERE id=?',
                                 (*fields.values(), now, entry_id))
                self._revise(self._entry(entry_id), 'update', old, now, '成本项付款更正')
                self._audit('cashbook.cost.update', entry_id, '成本项付款更正')
        return {'entry_id': entry_id, 'entry_state': 'valid'}

    def post_recurring_cost(self, site, row, due, snapshot):
        """One new, immutable-origin expense; caller claims the period and advances the plan
        in this same transaction. A matching receipt from elsewhere is not proof of identity."""
        if not self._db.in_transaction or site != self._site():
            raise CashbookError('站点已变更，请重新核对成本项', 409)
        amount = cents(Decimal(snapshot['cny_amount']))
        # Two distinct, explicitly scheduled costs can legitimately have the same price
        # and day. Period claims deduplicate those; only independent receipts need review.
        if self._db.execute("""SELECT 1 FROM cashbook_entries WHERE scope=? AND date=? AND amount=? AND direction='expense'
                               AND source<>'recurring_cost' AND state='valid' LIMIT 1""", (site, due, amount)).fetchone():
            raise CashbookError('同日同额已有支出，未重复登记。请核对原流水后跳过本期或停用计划', 409)
        self.check_cost_category(site, row['category'])
        now = utcnow()
        ident = self._insert(site, {'date': due, 'direction': 'expense', 'category': row['category'], 'amount': amount,
            'original_amount': cents(Decimal(snapshot['original_amount'])), 'currency': row['currency'],
            'cny_per_usd': snapshot['cny_per_usd'], 'source': 'recurring_cost', 'person_raw': None,
            'reference': '', 'order_id': None, 'payment_icon': row['payment_icon'], 'payment_method': row['payment_method'],
            'subscription_platform': _entry_platform(row['category'], row.get('subscription_platform'), allow_missing=True),
            'note': row['name']}, now, None)
        self._revise(self._entry(ident), 'create', None, now, '按计划登记，未核实实际扣款')
        self._audit('cashbook.recurring.create', ident, due)
        return ident

    # ---- reading ----

    @staticmethod
    def annual_payment_start(end):
        """Earliest local payment date still covered today, excluding the anniversary.
        A Feb 29 purchase expires on Feb 28 next year, like the annual reminder."""
        today = date.fromisoformat(end)
        if today.month == 2 and today.day >= 28:
            return date(today.year - 1, 3, 1).isoformat()
        return (today.replace(year=today.year - 1) + timedelta(days=1)).isoformat()

    def subscription_payments(self, site, start, end, *, include_annual):
        """Group estimates use the original price of recorded purchases, not cash spent.
        `amount` already includes the booking-time FX conversion, in integer CNY fen.
        Keep the paid_cny field names for compatibility; scheduled posts are not purchases."""
        first = self.annual_payment_start(end) if include_annual else start
        with self._lock:
            if site != self._site():
                raise CashbookError('站点已变更，请重新读取分组成本', 409)
            rows = self._db.execute('''
                SELECT subscription_platform,
                       SUM(CASE WHEN date>=? THEN amount END) AS paid,
                       COUNT(CASE WHEN date>=? THEN 1 END) AS entries,
                       SUM(amount) AS all_paid, COUNT(*) AS all_entries
                FROM cashbook_entries WHERE scope=? AND date BETWEEN ? AND ? AND state='valid'
                  AND direction='expense' AND category='subscription' AND source IN ('manual','cost_item','import')
                GROUP BY subscription_platform''', (start, start, site, first, end))
            return {row['subscription_platform']: {
                'paid_cny': Decimal(row['paid']) / 100 if row['entries'] else None, 'entries': row['entries'],
                'annual_paid_cny': Decimal(row['all_paid']) / 100 if include_annual else None,
                'annual_entries': row['all_entries'] if include_annual else 0,
            } for row in rows if row['subscription_platform'] in SUBSCRIPTION_PLATFORMS}

    def has_overhead(self, start, end):
        with self._lock:
            return self._db.execute(
                f'SELECT 1 FROM cashbook_entries WHERE scope=? AND date BETWEEN ? AND ? AND {OVERHEAD_FILTER} LIMIT 1',
                (self._site(), start, end)).fetchone() is not None

    def overhead_payments(self, site, start, end) -> list[dict]:
        """Original CNY bookings in the inclusive local window, not discounts or planned posts."""
        with self._lock:
            if site != self._site():
                raise CashbookError('站点已变更，请重新读取分组成本', 409)
            rows = self._db.execute(f'''
                SELECT category, COUNT(*) AS entries, SUM(amount) AS total
                FROM cashbook_entries WHERE scope=? AND date BETWEEN ? AND ? AND {OVERHEAD_FILTER}
                GROUP BY category''', (site, start, end))
            paid = {row['category']: row for row in rows}
            return [{'category': key, 'name': label, 'entries': paid[key]['entries'], 'amount_cny': money(paid[key]['total'])}
                    for key, label in COST_CATEGORIES.items() if key in paid]

    async def view(self, period, page=1, page_size=DEFAULT_PAGE_SIZE, *, public=False, include_voided=False):
        '''The whole range's totals and one page of entries, read on one snapshot.
        Unknown times sort after all known times (including midnight) on their local day.'''
        start, end = _period(period)
        page, page_size = _paging(page, page_size)
        include_voided = bool(include_voided) and not public
        site, zone = self._site(), self._zone()
        state = '1=1' if include_voided else "state='valid'"
        with self._lock:
            totals = {'income': {}, 'expense': {}}
            actual_totals = {}  # expense categories only: what was actually paid after any discount
            valid_count = 0
            for row in self._db.execute(
                    f'''SELECT direction, {VIEW_CATEGORY} AS category, SUM(amount) AS total,
                               SUM(COALESCE(discounted_amount, amount)) AS actual_total, COUNT(*) AS entries FROM cashbook_entries
                        WHERE {VISIBLE} AND date>=? AND date<? AND state='valid' GROUP BY direction, {VIEW_CATEGORY}''',
                    (site, start, end)):
                totals[row['direction']][row['category']] = row['total']
                if row['direction'] == 'expense':
                    actual_totals[row['category']] = row['actual_total']
                valid_count += row['entries']
            total = self._db.execute(f'SELECT COUNT(*) FROM cashbook_entries WHERE {VISIBLE} AND date>=? AND date<? AND {state}',
                                     (site, start, end)).fetchone()[0]
            rows = self._db.execute(
                f'''SELECT {VIEW_CATEGORY} AS view_category, * FROM cashbook_entries WHERE {VISIBLE} AND date>=? AND date<? AND {state}
                    ORDER BY date DESC, paid_time DESC, id DESC LIMIT ? OFFSET ?''',
                (site, start, end, page_size, (page - 1) * page_size)).fetchall()
            labels = None if public else self._labels(site)
            used = set(totals['expense']) | {r['view_category'] for r in rows if r['direction'] == 'expense'}
            category_labels = {c['id']: c['name'] for c in self.categories() if c['id'] in used and c['id'] not in COST_CATEGORIES}
            if UNCLASSIFIED in used:
                category_labels[UNCLASSIFIED] = '待选分类'
            income, expense = sum(totals['income'].values()), sum(totals['expense'].values())
            actual_expense = sum(actual_totals.values())
            year = period[:4]
            if period == year:
                annual_income, annual_expense, annual_actual, annual_count = income, expense, actual_expense, valid_count
            else:
                annual_income, annual_expense, annual_actual, annual_count = self._db.execute(
                    f'''SELECT COALESCE(SUM(CASE WHEN direction='income' THEN amount END),0),
                               COALESCE(SUM(CASE WHEN direction='expense' THEN amount END),0),
                               COALESCE(SUM(CASE WHEN direction='expense' THEN COALESCE(discounted_amount, amount) END),0), COUNT(*)
                        FROM cashbook_entries WHERE {VISIBLE} AND date>=? AND date<? AND state='valid' ''',
                    (site, *_period(year))).fetchone()
            sync = self._db.execute('SELECT * FROM cashbook_sync WHERE scope=?', (site,)).fetchone()
            review_count = self._db.execute("SELECT COUNT(*) FROM cashbook_orders WHERE scope=? AND review<>''", (site,)).fetchone()[0]
            result = {
                'period': period, 'timezone': zone.key, 'currency': CURRENCY, 'page': page, 'page_size': page_size, 'total': total,
                'summary': {'income': money(income), 'expense': money(expense), 'net': money(income - expense)},
                'annual_summary': {'year': int(year), 'income': money(annual_income), 'expense': money(annual_expense),
                                   'net': money(annual_income - annual_expense), 'count': annual_count},
                'categories': {direction: [{'category': name, 'amount': money(totals[direction][name])}
                                           for name in (*known, *sorted(totals[direction].keys() - set(known))) if totals[direction].get(name)]
                               for direction, known in CATEGORIES.items()},
                'items': [self._project(row, not public, labels, row['view_category']) for row in rows],
                'sync': {'state': sync['state'] if sync else 'never',
                         'last_complete_at': sync['last_complete_at'] if sync else None,
                         'review_count': review_count},
            }
            if category_labels:
                result['category_labels'] = category_labels
            if not public:
                # Actual expense is management arithmetic alone: the embedded page's totals, categories
                # and items stay byte-for-byte the book it always read.
                result['summary']['actual_expense'] = money(actual_expense)
                result['summary']['actual_net'] = money(income - actual_expense)
                result['annual_summary']['actual_expense'] = money(annual_actual)
                result['annual_summary']['actual_net'] = money(annual_income - annual_actual)
                for entry in result['categories']['expense']:
                    entry['actual_amount'] = money(actual_totals[entry['category']])
                error = sync['error'] if sync else ''
                result['sync'].update(error=error, error_text=SYNC_ERRORS.get(error, ''),
                                      last_attempt_at=sync['last_attempt_at'] if sync else None)
                result['unresolved'] = [self._order_view(row) for row in self._db.execute(
                    "SELECT * FROM cashbook_orders WHERE scope=? AND review<>'' ORDER BY updated_at DESC, order_id DESC LIMIT ?",
                    (site, UNRESOLVED_LIMIT))]
            return result

    async def history(self, entry_id):
        '''Every revision of one entry with the value before and after and the reason given.'''
        entry_id = _entry_id(entry_id)
        with self._lock:
            self._visible_entry(self._site(), entry_id)
            return [{'revision': row['revision'], 'action': row['action'], 'at': row['at'], 'reason': row['reason'],
                     'old': json.loads(row['old_value']) if row['old_value'] else None, 'new': json.loads(row['new_value'])}
                    for row in self._db.execute('SELECT * FROM cashbook_revisions WHERE entry_id=? ORDER BY revision, id', (entry_id,))]

    # ---- writing ----

    async def create(self, value: Entry, key: str) -> dict:
        '''Record a manual entry once per request key. The key, the entry and its first revision
        are written in one transaction, so a replay returns that entry or conflicts, never a duplicate.'''
        key = _request_key(key)
        site = self._site()
        fingerprint = _fingerprint(value)
        with self._lock, self._db:
            existing = self._db.execute('SELECT * FROM cashbook_entries WHERE request_key=?', (key,)).fetchone()
            if existing is not None:
                # A key names one request in this database. Only an entry this site may see is returned to it.
                if existing['fingerprint'] != fingerprint or not self._visible(site, existing):
                    raise CashbookError('该请求已创建过另一条记录，请刷新后确认', 409)
                return self._project(existing, True, self._labels(site))
            if CUSTOM_ID.fullmatch(value.category):
                self.check_cost_category(site, value.category)
            platform = _entry_platform(value.category, value.subscription_platform)
            # Default only the minute, after replay detection; the entered date remains authoritative.
            now = utcnow()
            paid_time = value.paid_time or _local_payment(now, self._zone())[1]
            entry = {**self._booked_money(value), 'date': value.date, 'paid_time': paid_time,
                     'direction': value.direction, 'category': value.category,
                     'subscription_platform': platform, 'person_raw': value.person, 'payment_icon': value.payment_icon,
                     'payment_method': value.payment_method, 'note': value.note or '', 'reference': value.reference or '',
                     'source': 'manual', 'order_id': value.order_id}
            row = None
            if value.order_id is not None:
                row = self._known_order(site, value.order_id)
                if value.direction == 'income':
                    self._require_unbooked(row)
                elif value.category == 'refund':
                    self._require_refund_reference(site, row['order_id'], value.reference)
                    self._require_within_cap(site, row, entry['amount'])
            entry_id = self._insert(site, entry, now, key, fingerprint)
            entry = self._entry(entry_id)
            self._revise(entry, 'create', None, now)
            if row is not None:
                self._bind(site, row, entry, now)
            self._audit('cashbook.create', entry_id, _describe(entry))
            return self._project(entry, True, self._labels(site))

    async def update(self, entry_id, value: EntryChange) -> dict:
        '''Correct an entry. The revision read must still be current; the previous value, the new
        value, the time and the reason are stored with the change. An order's automatic receipt
        keeps its amount, date and order: correct it by voiding and booking the actual amount.'''
        entry_id = _entry_id(entry_id)
        site, now = self._site(), utcnow()
        with self._lock, self._db:
            entry = self._visible_entry(site, entry_id)
            if entry['state'] == 'voided':
                raise CashbookError('已作废的记录不能修改', 409)
            if entry['source'] == 'cost_item':
                raise CashbookError('请从成本项编辑这笔付款，避免预算与流水不一致', 409)
            if entry['source'] == 'recurring_cost' and (value.direction != 'expense' or value.order_id is not None):
                raise CashbookError('定期支出不能改为收入或关联充值订单', 409)
            if value.revision != entry['revision']:
                raise CashbookError('记录已被其他操作修改，请刷新后重试', 409)
            person = value.person if 'person' in value.model_fields_set else entry['person_raw']
            paid_time = value.paid_time if 'paid_time' in value.model_fields_set else entry['paid_time']
            if entry['source'] == 'order':
                if (value.currency != CURRENCY or (value.date, paid_time, value.direction, cents(value.amount), value.order_id) !=
                        (entry['date'], entry['paid_time'], entry['direction'], entry['amount'], entry['order_id'])):
                    raise CashbookError('订单自动入账的金额、日期时间和关联订单不能直接修改；请作废后按实际金额重新登记', 409)
                person = entry['person_raw']
            if CUSTOM_ID.fullmatch(value.category):
                self.check_cost_category(site, value.category, entry['category'])
            same_subscription = entry['category'] == value.category == 'subscription'
            platform = value.subscription_platform
            if same_subscription and 'subscription_platform' not in value.model_fields_set:
                platform = entry['subscription_platform']
            platform = _entry_platform(value.category, platform, allow_missing=same_subscription and entry['subscription_platform'] is None)
            new = {**self._booked_money(value, entry), 'date': value.date, 'paid_time': paid_time,
                   'direction': value.direction, 'category': value.category,
                   'subscription_platform': platform, 'person_raw': person, 'payment_icon': value.payment_icon, 'payment_method': value.payment_method,
                   'note': value.note or '', 'reference': value.reference or '', 'order_id': value.order_id}
            old_row = self._order(site, entry['order_id']) if entry['order_id'] else None
            row = self._known_order(site, new['order_id']) if new['order_id'] is not None else None
            # This entry is the order's recorded receipt, and will go on being it after the correction.
            receipt = old_row is not None and entry['direction'] == 'income' and old_row['entry_id'] == entry_id
            kept = receipt and new['direction'] == 'income' and new['order_id'] == entry['order_id']
            if row is not None:
                if new['direction'] == 'income' and not kept:
                    self._require_unbooked(row)  # never a second receipt for one order
                if new['category'] == 'refund':
                    self._require_refund_reference(site, row['order_id'], value.reference, entry_id)
                    self._require_within_cap(site, row, new['amount'], entry_id)
            if receipt and not kept and self._refunds(site, entry['order_id'], entry_id) > 0:
                # Unlinking or reclassifying the receipt would strand refunds above it, as voiding it would.
                raise CashbookError('请先作废该订单关联的退款记录', 409)
            if kept and self._refunds(site, new['order_id'], entry_id) > new['amount']:
                raise CashbookError('已登记的退款超过修改后的实收金额', 409)
            self._db.execute(
                '''UPDATE cashbook_entries SET date=?,paid_time=?,direction=?,category=?,amount=?,person_raw=?,payment_icon=?,payment_method=?,
                   note=?,reference=?,order_id=?,currency=?,original_amount=?,cny_per_usd=?,subscription_platform=?,
                   discounted_original_amount=?,discounted_amount=?,revision=revision+1,updated_at=? WHERE id=?''',
                (new['date'], new['paid_time'], new['direction'], new['category'], new['amount'], new['person_raw'], new['payment_icon'],
                 new['payment_method'], new['note'], new['reference'], new['order_id'], new['currency'], new['original_amount'],
                 new['cny_per_usd'], new['subscription_platform'], new['discounted_original_amount'], new['discounted_amount'], now, entry_id))
            updated = self._entry(entry_id)
            self._revise(updated, 'update', entry, now, value.reason)
            # A link an entry no longer has is released, and so is a refund or receipt that stopped being one.
            if old_row is not None and (old_row['order_id'] != new['order_id']
                                        or (entry['category'] == 'refund' and new['category'] != 'refund')
                                        or (entry['direction'] == 'income' and new['direction'] != 'income')):
                self._release(site, old_row, entry, now)
            if row is not None:
                self._bind(site, self._order(site, new['order_id']), updated, now, entry)  # a release above may have changed the order
            self._audit('cashbook.update', entry_id, f'{_describe(updated)} reason={value.reason}')
            return self._project(updated, True, self._labels(site))

    async def classify_old_cost(self, entry_id, revision, category, subscription_platform=None):
        """Complete a receipt's classification without changing its template or money."""
        site, now = self._site(), utcnow()
        with self._lock, self._db:
            old = self._visible_entry(site, _entry_id(entry_id))
            unclassified = old['source'] == 'cost_item' and old['category'] in (UNCLASSIFIED, 'other_expense')
            missing_platform = old['category'] == category == 'subscription' and old['subscription_platform'] is None
            if not (unclassified or missing_platform) or old['state'] != 'valid' or old['revision'] != revision:
                raise CashbookError('仅可给尚未选择分类或订阅平台且未作废的付款补选，请刷新后核对', 409)
            self.check_cost_category(site, category)
            platform = _entry_platform(category, subscription_platform)
            self._db.execute('UPDATE cashbook_entries SET category=?,subscription_platform=?,revision=revision+1,updated_at=? WHERE id=?',
                             (category, platform, now, entry_id))
            updated = self._entry(entry_id)
            reason = '补选历史订阅平台' if missing_platform else '补选历史成本分类'
            self._revise(updated, 'update', old, now, reason)
            self._audit('cashbook.cost.classify', entry_id, reason)
            return self._project(updated, True, self._labels(site))

    async def void(self, entry_id, value: EntryVoid) -> dict:
        '''Void an entry with the revision read and a reason. Nothing is deleted: the entry
        leaves the totals and keeps its history. A receipt with recorded refunds must have
        those refunds voided first, so refunds never exceed a confirmed receipt.'''
        entry_id = _entry_id(entry_id)
        site, now = self._site(), utcnow()
        with self._lock, self._db:
            entry = self._visible_entry(site, entry_id)
            if entry['state'] == 'voided':
                raise CashbookError('记录已作废', 409)
            if value.revision != entry['revision']:
                raise CashbookError('记录已被其他操作修改，请刷新后重试', 409)
            row = self._order(site, entry['order_id']) if entry['order_id'] else None
            if row is not None and row['entry_id'] == entry_id and entry['direction'] == 'income' and self._refunds(site, entry['order_id']) > 0:
                raise CashbookError('请先作废该订单关联的退款记录', 409)
            self._db.execute("UPDATE cashbook_entries SET state='voided',revision=revision+1,updated_at=? WHERE id=?", (now, entry_id))
            voided = self._entry(entry_id)
            self._revise(voided, 'void', entry, now, value.reason)
            if row is not None:
                self._release(site, row, entry, now)
            self._audit('cashbook.void', entry_id, f'{_describe(voided)} reason={value.reason}')
            return self._project(voided, True, self._labels(site))

    async def acknowledge(self, order_id, reason: str) -> dict:
        '''Confirm a reviewed order needs no further action for now. The hint returns as soon as
        the order's situation changes, so one confirmation never hides a later refund.'''
        order_id, reason, now = _order_id(order_id), _reason(reason), utcnow()
        site = self._site()
        with self._lock, self._db:
            row = self._order(site, order_id)
            if row is None:
                raise CashbookError('订单不存在', 404)
            if not row['review']:
                raise CashbookError('该订单当前无需核对', 409)
            row = dict(row)
            code, row['review'], row['updated_at'] = row['review'], '', now
            if code in ('refunded', 'refund_partial'):
                # The confirmation belongs to this refund event alone; the next one raises its own hint.
                row['refund_covered'], row['acked'] = row['refund_at'] or '', ''
            else:
                row['acked'] = code
            self._save_order(site, row)
            self._audit('cashbook.acknowledge', order_id, f'review={code} reason={reason}')
            return self._order_view(row)

    # ---- order sync ----

    async def sync(self, upstream) -> dict:
        '''Book every verified receipt sub2api reports for this site. Read-only upstream: only the
        payment switch and the order list are read. One scan at a time, bounded in pages and
        time; any failure or a list that changes under the scan leaves the last complete
        snapshot and its totals untouched.'''
        site = self._site()
        if self._sync_lock.locked():
            raise CashbookError('订单同步正在进行，请稍后再试', 409)
        async with self._sync_lock:
            now = utcnow()
            try:
                async with asyncio.timeout(SYNC_TIMEOUT_SECONDS):
                    try:
                        enabled = await upstream.payment_enabled()
                    except UpstreamError:
                        enabled = None  # an unreadable switch is unknown: neither off nor zero income
                    if self._site() != site:
                        raise CashbookError('上游实例已切换，本次同步未入账', 409)
                    if enabled is False:
                        with self._lock, self._db:
                            self._record(site, 'disabled', now, 'payments_off')
                        raise CashbookError(SYNC_ERRORS['payments_off'], 409)
                    orders = await upstream.payment_orders()
                    if self._site() != site:
                        raise CashbookError('上游实例已切换，本次同步未入账', 409)
            except UpstreamError as exc:
                code = _failure(exc)
                with self._lock, self._db:
                    self._record(site, 'failed', now, code)
                    self._audit('cashbook.sync', 'operations', code, status='error')
                raise CashbookError(SYNC_ERRORS[code], 502) from None
            except TimeoutError:
                with self._lock, self._db:
                    self._record(site, 'failed', now, 'timeout')
                    self._audit('cashbook.sync', 'operations', 'timeout', status='error')
                raise CashbookError(SYNC_ERRORS['timeout'], 504) from None
            if not isinstance(orders, list) or any(not isinstance(order, dict) or type(order.get('id')) is not int or order['id'] <= 0 for order in orders):
                with self._lock, self._db:
                    self._record(site, 'failed', now, 'incomplete')
                raise CashbookError(SYNC_ERRORS['incomplete'], 502) from None
            zone = self._zone()
            with self._lock, self._db:
                booked = 0
                for order in orders:
                    row = self._order(site, order['id'])
                    booked += self._absorb(site, self._new_order(site, order['id']) if row is None else row, order, zone, now)
                self._record(site, 'ok', now, '')
                self._audit('cashbook.sync', 'operations', f'orders={len(orders)} booked={booked}')
            return {'state': 'ok', 'last_complete_at': now, 'orders': len(orders), 'booked': booked}

    def _absorb(self, site, row, order, zone, now):
        '''Bring one order's record up to date with what upstream reports. Books a receipt only
        for an order that has none yet; never changes a booked amount. Returns True when booking.'''
        new = not row['updated_at']
        row = dict(row)
        facts = self._facts(order, zone)
        # Acknowledging a time correction is not acknowledgement of a later change
        # to the amount or payment date. Ignore seconds, as the book stores minutes.
        if row['acked'] == 'changed' and (
                row['amount'] != facts['amount'] or row['paid_date'] != facts['paid_date']
                or _local_payment(instant(row['paid_at']), zone)[1] != facts['paid_time']):
            row['acked'] = ''
        row.update(facts)
        booked = False
        if row['state'] in ('booked', 'manual'):
            entry = self._receipt(row)
            if entry is None:
                row['state'], code = 'voided', 'voided'
            else:
                code = self._hint(site, row, entry)
                if (row['state'] == 'booked' and entry['source'] == 'order' and entry['paid_time'] is None
                        and row['order_type'] == 'balance' and row['currency'] == entry['currency'] == CURRENCY
                        and row['amount'] == entry['amount'] and row['paid_date'] == entry['date']):
                    self._db.execute('UPDATE cashbook_entries SET paid_time=? WHERE id=?', (row['paid_time'], entry['id']))
        elif row['state'] == 'voided':
            code = 'voided'
        else:
            code = problem(row)
            if code is None and self._db.execute(
                "SELECT 1 FROM cashbook_entries WHERE scope=? AND source='import' AND direction='income' AND state='valid' AND order_id IS NULL AND date=? AND amount=? LIMIT 1",
                (site, row['paid_date'], row['amount']),
            ).fetchone():
                code = 'bill_conflict'  # Unknown identity, never silently count a second receipt.
            if code == 'ignore':
                if new:
                    return False  # Never paid: not income, and nothing to remember.
                code = row['review']  # unchanged here: a recorded situation is not forgotten
            if code is None:
                method = row['payment_type'] or ''
                entry_id = self._insert(site, {
                    'date': row['paid_date'], 'paid_time': row['paid_time'],
                    'direction': 'income', 'category': 'recharge', 'amount': row['amount'],
                    'person_raw': row['user_name'], 'payment_icon': payment_icon(method),
                    'payment_method': method, 'note': '', 'reference': '', 'source': 'order', 'order_id': row['order_id'],
                }, now)
                self._revise(self._entry(entry_id), 'sync', None, now)
                row['state'], row['entry_id'], code, booked = 'booked', entry_id, '', True
            else:
                row['state'] = 'review'
        row['review'] = self._apply_ack(row, code)
        row['updated_at'] = now
        self._save_order(site, row)
        return booked

    @staticmethod
    def _facts(order, zone):
        '''What the book keeps about one upstream order: the minimum needed to book or review it.
        The credited `amount`, bonus and refund_amount are deliberately not among them.'''
        status, kind, currency = order.get('status'), order.get('order_type'), order.get('currency')
        method, name = order.get('payment_type'), order.get('user_name')
        provider = order.get('provider_key')
        paid_at = instant(order.get('paid_at'))
        paid_date, paid_time = _local_payment(paid_at, zone)
        pay_amount = order.get('pay_amount')
        if isinstance(pay_amount, str):
            # The adapter also preserves quoted amounts. No float, rounding or locale parsing.
            pay_amount = Decimal(pay_amount) if len(pay_amount) <= 64 and re.fullmatch(r'[0-9]+(?:\.[0-9]{1,2})?', pay_amount) else None
        return {
            'order_type': kind if isinstance(kind, str) and 0 < len(kind) <= 40 else None,
            'status': status if isinstance(status, str) and 0 < len(status) <= 40 else None,
            'currency': currency.strip().upper()[:8] if isinstance(currency, str) and currency.strip() else None,
            'amount': cents(pay_amount),
            'paid_at': paid_at,
            'paid_date': paid_date,
            'paid_time': paid_time,
            'refund_at': instant(order.get('refund_at')),
            'payment_type': method if isinstance(method, str) and 0 < len(method) <= 40 and method.isprintable() else None,
            'provider_key': provider if isinstance(provider, str) and provider in CNY_PROVIDERS else None,
            'user_name': name if isinstance(name, str) and 0 < len(name) <= 200 and name.isprintable()
            and not any(char_category(char) in ('Cc', 'Cf') for char in name) else None,
        }

    def _hint(self, site, row, entry):
        '''Review code for an order whose receipt is recorded.'''
        if row['state'] == 'booked' and (row['amount'] != entry['amount'] or row['paid_date'] != entry['date']):
            return 'changed'
        if row['status'] in REFUND_FINAL:
            if row['refund_covered'] == (row['refund_at'] or ''):
                return ''
            # A refund event is cleared by its amounts: the refunds linked to this order reach
            # its receipt. Anything less keeps the hint until the administrator confirms that what
            # was recorded is all that was actually refunded.
            recorded = self._refunds(site, row['order_id'])
            if recorded >= entry['amount']:
                row['refund_covered'] = row['refund_at'] or ''
                return ''
            return 'refunded' if recorded == 0 else 'refund_partial'
        if row['status'] in REFUND_PENDING:
            return 'refund_pending'
        if row['status'] == REFUND_FAILED:
            return 'refund_failed'
        # A minute-only change must never displace a refund review. After local edits use
        # the saved instant, not the transient time supplied by the last sync.
        if row['state'] == 'booked' and entry['paid_time'] is not None:
            minute = row['paid_time'] if 'paid_time' in row else _local_payment(instant(row['paid_at']), self._zone())[1]
            if minute != entry['paid_time']:
                return 'changed'
        return ''

    @staticmethod
    def _apply_ack(row, code):
        '''An acknowledged situation stays quiet while unchanged; any other outcome resets it.'''
        if not code:
            row['acked'] = ''
            return ''
        if code == row['acked']:
            return ''
        row['acked'] = ''
        return code

    def _refresh(self, site, row, now):
        '''Recompute an order's hint from its stored facts after a local change. Never books.'''
        row = dict(row)
        entry = self._receipt(row)
        if entry is not None:
            code = self._hint(site, row, entry)
        else:
            code = 'voided' if row['state'] == 'voided' else row['review']
        row['review'] = self._apply_ack(row, code)
        row['updated_at'] = now
        self._save_order(site, row)

    def _receipt(self, row):
        '''The order's valid recorded receipt: an income entry still linked to it.'''
        entry = self._entry(row['entry_id']) if row['entry_id'] else None
        if row['state'] not in ('booked', 'manual') or entry is None or entry['state'] != 'valid':
            return None
        return entry if (entry['scope'] == row['scope'] and entry['direction'] == 'income' and entry['order_id'] == row['order_id']) else None

    def _bind(self, site, row, entry, now, previous=None):
        '''Link an entry to its order; only a change to the reconciled amounts reopens a refund.'''
        row = dict(row)
        if entry['direction'] == 'income':
            row['state'] = 'booked' if entry['source'] == 'order' else 'manual'
            row['entry_id'] = entry['id']
        if entry['direction'] == 'income' or entry['category'] == 'refund':
            if previous is None or any(previous[k] != entry[k] for k in ('direction', 'order_id', 'amount')) or (
                    (previous['category'] == 'refund') != (entry['category'] == 'refund')):
                row['refund_covered'] = None
        self._refresh(site, row, now)

    def _release(self, site, row, entry, now):
        '''Forget a link an entry no longer has. An order whose receipt was voided or unlinked
        is never booked again by a sync; it waits in the review area instead.'''
        row = dict(row)
        if row['entry_id'] == entry['id'] and entry['direction'] == 'income':
            row['state'] = 'voided'
        elif entry['category'] == 'refund':
            row['refund_covered'] = None
        self._refresh(site, row, now)

    def _require_unbooked(self, row):
        if self._receipt(row) is not None:
            raise CashbookError('该订单已有有效的收款记录，不能重复登记', 409)

    def _require_refund_reference(self, site, order_id, reference, exclude=None):
        if not reference:
            raise CashbookError('关联订单的退款必须填写实际退款凭证编号')
        duplicate = self._db.execute(
            "SELECT 1 FROM cashbook_entries WHERE scope=? AND order_id=? AND category='refund' AND state='valid' AND reference=? AND id<>? LIMIT 1",
            (site, order_id, reference, exclude or 0)).fetchone()
        if duplicate:
            raise CashbookError('该订单下的退款凭证已登记', 409)

    def _require_within_cap(self, site, row, amount, exclude=None):
        '''A refund linked to an order may not exceed that order's confirmed receipt, together
        with the refunds already recorded for it.'''
        entry = self._receipt(row)
        if entry is None or entry['id'] == exclude:  # a receipt reclassified as a refund would no longer exist
            raise CashbookError('请先登记该订单的实收，再登记退款', 409)
        if self._refunds(site, row['order_id'], exclude) + amount > entry['amount']:
            raise CashbookError('退款金额超过该订单已确认实收', 409)

    def _refunds(self, site, order_id, exclude=None):
        return self._db.execute(
            "SELECT COALESCE(SUM(amount),0) FROM cashbook_entries WHERE scope=? AND order_id=? AND direction='expense' AND category='refund' AND state='valid' AND id<>?",
            (site, order_id, exclude or 0)).fetchone()[0]

    # ---- storage ----

    def _record(self, site, state, now, error):
        '''Write the sync state. Only a complete scan moves last_complete_at, which is also the
        cutoff of synced orders once payments are switched off.'''
        row = self._db.execute('SELECT last_complete_at FROM cashbook_sync WHERE scope=?', (site,)).fetchone()
        complete = now if state == 'ok' else row['last_complete_at'] if row else None
        self._db.execute(
            '''INSERT INTO cashbook_sync(scope,state,last_complete_at,last_attempt_at,error,updated_at) VALUES (?,?,?,?,?,?)
               ON CONFLICT(scope) DO UPDATE SET state=excluded.state,last_complete_at=excluded.last_complete_at,
                 last_attempt_at=excluded.last_attempt_at,error=excluded.error,updated_at=excluded.updated_at''',
            (site, state, complete, now, error, now))

    def _insert(self, site, entry, now, key=None, fingerprint=None):
        cur = self._db.execute(
            '''INSERT INTO cashbook_entries(
                 scope,date,direction,category,amount,person_raw,payment_icon,payment_method,note,reference,
                 source,order_id,state,revision,request_key,fingerprint,created_at,updated_at,currency,original_amount,cny_per_usd,subscription_platform,
                 discounted_original_amount,discounted_amount,paid_time)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'valid',1,?,?,?,?,?,?,?,?,?,?,?)''',
            (site, entry['date'], entry['direction'], entry['category'], entry['amount'], entry['person_raw'],
             entry['payment_icon'], entry['payment_method'], entry['note'], entry['reference'], entry['source'], entry['order_id'],
             key, fingerprint, now, now, entry.get('currency', CURRENCY), entry.get('original_amount', entry['amount']), entry.get('cny_per_usd'),
             entry.get('subscription_platform'), entry.get('discounted_original_amount'), entry.get('discounted_amount'), entry.get('paid_time')))
        return cur.lastrowid

    def _entry(self, entry_id):
        return self._db.execute('SELECT * FROM cashbook_entries WHERE id=?', (entry_id,)).fetchone()

    def _visible_entry(self, site, entry_id):
        row = self._db.execute(f'SELECT * FROM cashbook_entries WHERE id=? AND {VISIBLE}', (entry_id, site)).fetchone()
        if row is None:
            raise CashbookError('记录不存在', 404)
        return row

    def _order(self, site, order_id):
        return self._db.execute('SELECT * FROM cashbook_orders WHERE scope=? AND order_id=?', (site, order_id)).fetchone()

    def _known_order(self, site, order_id):
        row = self._order(site, order_id)
        if row is None:
            raise CashbookError(UNKNOWN_ORDER, 409)
        return row

    def _new_order(self, site, order_id):
        return {'scope': site, 'order_id': order_id, 'state': 'review', 'entry_id': None, **{name: None for name in FACTS},
                'refund_covered': None, 'review': '', 'acked': '', 'updated_at': ''}

    def _save_order(self, site, row):
        columns = ('state', 'entry_id') + FACTS + ('refund_covered', 'review', 'acked', 'updated_at')
        marks = ','.join('?' * (len(columns) + 2))
        changes = ','.join(column + '=excluded.' + column for column in columns)
        self._db.execute(
            f'''INSERT INTO cashbook_orders(scope,order_id,{','.join(columns)}) VALUES ({marks})
                ON CONFLICT(scope,order_id) DO UPDATE SET {changes}''',
            (site, row['order_id'], *(row[column] for column in columns)))

    def _revise(self, entry, action, old, now, reason=''):
        self._db.execute(
            'INSERT INTO cashbook_revisions(entry_id,revision,action,old_value,new_value,reason,at) VALUES (?,?,?,?,?,?,?)',
            (entry['id'], entry['revision'], action,
             json.dumps(self._project(old, True, None), ensure_ascii=False) if old else None,
             json.dumps(self._project(entry, True, None), ensure_ascii=False), reason, now))

    def _labels(self, site):
        return masked_names({row[0] for row in self._db.execute(
            f"SELECT DISTINCT person_raw FROM cashbook_entries WHERE {VISIBLE} AND person_raw IS NOT NULL AND state='valid'", (site,))})

    def _visible(self, site, row):
        """Whether an entry belongs to the site being served."""
        return row['scope'] == site

    def _project(self, row, admin, labels, category=None):
        '''The fields of one entry. `category` is the category a reader of the book is shown where
        it differs from the stored one (see VIEW_CATEGORY); write results and stored revisions
        read the stored one.'''
        category = row['category'] if category is None else category
        item = {'date': row['date'], 'paid_time': row['paid_time'], 'direction': row['direction'],
                'category': category, 'amount': money(row['amount']), 'note': row['note']}
        # Never disclose a raw or unrecognised value as a public label, including old/corrupt rows.
        platform = row['subscription_platform']
        if row['category'] == 'subscription' and platform in SUBSCRIPTION_PLATFORMS:
            item.update(subscription_platform=platform, subscription_platform_label=SUBSCRIPTION_PLATFORMS[platform])
        if not admin:
            # This branch reads neither who paid nor what the administrator wrote about the method.
            if row['source'] == 'recurring_cost':
                item['planned'] = True
            # Only an expense the reader is shown as an official subscription, and only the dollars
            # the book stored for it: never derived from the CNY amount, a total or today's rate.
            usd = self._public_usd(row) if category == 'subscription' else None
            if usd is not None:
                item['original_usd_amount'] = money(usd)
            icon = row['payment_icon']
            if isinstance(icon, str) and icon in PAYMENT_METHODS:
                item.update(payment_icon=icon, payment_label=PAYMENT_METHODS[icon])
            return item
        # Every name is masked by the server before it leaves, whoever entered it. Management sees
        # what it entered itself, never the upstream username behind an automatic receipt.
        raw = row['person_raw']
        shown = labels.get(raw, FALLBACK) if raw is not None and labels else None
        item.update(person=raw if row['source'] == 'manual' else None, public_person=shown or None)
        # What was actually paid, in the original currency and in booked fen. A missing discount reads
        # as the full amount for management alone; the embedded page never learns any of this.
        if row['direction'] == 'expense':
            disc_orig = row['discounted_original_amount']
            actual_cny = row['discounted_amount'] if row['discounted_amount'] is not None else row['amount']
            discounted_original, actual = (money(disc_orig) if disc_orig is not None else None), money(actual_cny)
        else:
            discounted_original, actual = None, None
        item.update(currency=row['currency'], original_amount=money(self._original_cents(row)), cny_per_usd=row['cny_per_usd'],
                    discounted_original_amount=discounted_original, actual_amount=actual,
                    id=row['id'], revision=row['revision'], source=row['source'], payment_icon=row['payment_icon'],
                    payment_method=row['payment_method'], reference=row['reference'], order_id=row['order_id'])
        if row['state'] != 'valid':
            item['voided'] = True
        return item

    @staticmethod
    def _order_view(row):
        return {'order_id': row['order_id'], 'status': row['status'], 'review': row['review'],
                'review_text': REVIEW_REASONS.get(row['review'], ''),
                'amount': money(row['amount']) if row['amount'] is not None else None, 'currency': row['currency'],
                'paid_date': row['paid_date'], 'entry_id': row['entry_id'], 'payment_type': row['payment_type'],
                'updated_at': row['updated_at']}

    def _audit(self, action, target, detail='', status='ok'):
        # The caller owns the transaction, so the record is committed with the change it describes.
        self._db.execute('INSERT INTO audit(at,action,target,status,detail) VALUES (?,?,?,?,?)',
                         (utcnow(), action, str(target), status, str(detail)[:2000]))


def _describe(entry):
    return f"{entry['direction']} {entry['category']} {money(entry['amount'])} order={entry['order_id']}"

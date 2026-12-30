"""Exchange a member's own balance for a subscription, never replaying a debit.

A quote is an immutable, site- and user-bound preview. Each upstream mutation has
an intent in the ledger first. A lost response or interrupted process is a case
for the operator, not a background retry (including when the API has a key).
"""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import secrets
from typing import NamedTuple
from unicodedata import category

from fastapi import Depends, Header, HTTPException, Request
from pydantic import Field, ValidationError

from .automation import reward_amount_text
from .engine import parse_time
from .schemas import (SubscriptionExchangeQuoteRequest, SubscriptionExchangeReconcileRequest,
                      SubscriptionExchangeRedeemRequest, SubscriptionExchangeSettings)
from .upstream import UpstreamError, localized_group_name, safe_locale


ROOT = '/subscription-exchange'
NATIVE = '/_helper/api/native' + ROOT
SETTINGS = 'subscription_exchange'
QUOTE = 'sub_exchange_quote:'
ORDER = 'sub_exchange_order:'
LIMITS = ('daily_limit_usd', 'weekly_limit_usd', 'monthly_limit_usd')
TERMS = ('group_id', 'price', 'validity_days')
CHANGED = '套餐配置已变动，请刷新后重新确认'
SUB_CHANGED = '您的订阅状态已变化，请刷新后重新确认'
SUSPENDED = '当前分组订阅已暂停，请联系管理员处理'
PENDING = '该笔兑换正在处理或待人工核对，请勿重复提交'
# The persisted status and failure message for each potentially irreversible write.
STEPS = {
    'deduct': ('deducting', '扣款结果不确定，已暂停发放并记录待人工核对，请勿重复提交'),
    'revoke': ('revoking', '余额已扣除，但重置旧订阅失败，已记录待管理员核对处理'),
    'grant': ('granting', '余额已扣除，但开通订阅未确认完成，已记录待管理员一键补发'),
    'restore': ('restoring', '恢复旧订阅的结果不确定，请在原站核对订阅和余额'),
}
IN_FLIGHT = tuple(status for status, _ in STEPS.values())


class RedeemRequest(SubscriptionExchangeRedeemRequest):
    confirm_reset: bool = Field(default=False, strict=True)


class ReconcileRequest(SubscriptionExchangeReconcileRequest):
    confirm_deducted: bool = Field(default=False, strict=True)


class _BindingChanged(HTTPException):
    def __init__(self):
        super().__init__(409, '上游连接已变更，请刷新后重试')


class _Binding(NamedTuple):
    site: str
    generation: int

    @property
    def instance(self):
        return hashlib.sha256(self.site.encode()).hexdigest()[:24]


class _Subscription(NamedTuple):
    # Only a live subscription may become the target of a revoke.
    active_id: int | None = None
    status: str = 'none'
    expires_at: str | None = None


def _now():
    return datetime.now(timezone.utc)


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _profile(row, user_id):
    if (not isinstance(row, dict) or not _valid_id(row.get('id')) or row['id'] != user_id
            or row.get('status') != 'active'):
        raise HTTPException(409, '无法确认用户状态，请重新登录')
    return row


def _balance(row):
    try:
        amount = Decimal(str(row.get('balance')))
    except InvalidOperation:
        return None
    # Upstream uses a float64. Bound the exponent before rendering plain decimal text.
    if not amount.is_finite() or amount < 0 or (amount and not -324 <= amount.adjusted() <= 308):
        return None
    return amount if amount else Decimal(0)


def _text(value):
    if not isinstance(value, str):
        return ''
    return ''.join(c for c in value if category(c) != 'Cc' and c not in '\u2028\u2029').strip()


def _group_name(group, locale=None):
    return _text(localized_group_name(group, locale)) or f"分组 #{group['id']}"


def _description(group, locale):
    # GroupI18n.Lookup selects one entry (not a field-by-field fallback chain).
    translations = group.get('i18n')
    if not locale or not isinstance(translations, dict):
        return _text(group.get('description'))
    names = {k: {'name': v.get('description')} for k, v in translations.items() if isinstance(v, dict)}
    return _text(localized_group_name({'name': group.get('description'), 'i18n': names}, locale))


def _directory(rows):
    return {row['id']: row for row in rows if isinstance(row, dict) and _valid_id(row.get('id'))}


def _live(group):
    return group.get('status') == 'active' and group.get('subscription_type') == 'subscription'


def _visible(group, profile):
    if not _live(group):
        return False
    if group.get('is_exclusive') is False:
        return True
    allowed = profile.get('allowed_groups')
    return (group.get('is_exclusive') is True and isinstance(allowed, list)
            and any(_valid_id(gid) and gid == group['id'] for gid in allowed))


def _metadata(group, locale=None):
    data = {'group_name': _group_name(group, locale), 'platform': _text(group.get('platform'))}
    for key in LIMITS:
        value = group.get(key)
        data[key] = value if type(value) in (int, float) and 0 <= value < math.inf else None
    return data


def _admin_group(group):
    return _metadata(group) | {
        'status': _text(group.get('status')), 'subscription_type': _text(group.get('subscription_type')),
        'is_exclusive': group['is_exclusive'] if type(group.get('is_exclusive')) is bool else None,
        'stale': not _live(group),
    }


def _subscription(rows, user_id, group_id, now):
    """Refuse ambiguous ownership or state rather than guessing what to revoke."""
    if not isinstance(rows, list):
        raise UpstreamError('无法核实订阅列表')
    current = None
    expired = _Subscription()
    latest = None
    for row in rows:
        if (not isinstance(row, dict) or not _valid_id(row.get('group_id'))
                or not _valid_id(row.get('user_id', user_id)) or row.get('user_id', user_id) != user_id):
            raise UpstreamError('无法核实订阅归属')
        if row['group_id'] != group_id:
            continue
        status, expiry = row.get('status'), row.get('expires_at')
        until = parse_time(expiry)
        if (not _valid_id(row.get('id')) or status not in ('active', 'expired', 'suspended')
                or not until and not (status == 'suspended' and expiry is None)):
            raise UpstreamError('无法核实订阅状态或到期时间')
        if status == 'expired' or (status == 'active' and until <= now):
            if latest is None or until > latest:
                expired, latest = _Subscription(None, 'expired', expiry), until
            continue
        if current:
            raise HTTPException(409, '分组存在多条生效或暂停的订阅，请联系管理员核对')
        current = _Subscription(row['id'] if status == 'active' else None, status, expiry)
    return current or expired


def _actions(order):
    if order['status'] != 'needs_review':
        return []
    stage = order['stage']
    actions = []
    if stage in ('grant_failed', 'revoked_grant_failed', 'deduct_uncertain'):
        actions.append('retry_grant')
    if order['old_sub_id'] and stage in ('revoke_failed', 'deduct_uncertain'):
        actions.append('retry_revoke_and_grant')
    if order['old_sub_id'] and stage == 'revoked_grant_failed':
        actions.append('restore_old')
    return actions + ['mark_resolved']


def _admin_order(order):
    fields = ('order_id', 'user_id', 'group_id', 'group_name', 'validity_days', 'price', 'old_sub_id',
              'will_reset', 'status', 'stage', 'error', 'created_at', 'completed_at', 'reconcile_note')
    return {k: order.get(k) for k in fields} | {'available_actions': _actions(order)}


def _result(order):
    fields = ('order_id', 'group_id', 'group_name', 'validity_days', 'price', 'new_expires_at', 'new_balance')
    return {k: order.get(k) for k in fields} | {'ok': True, 'reset': bool(order['old_sub_id'])}


class SubscriptionExchange:
    def __init__(self, store, upstream, site, generation):
        self.store = store
        self.upstream = upstream
        self._site = site
        self._generation = generation
        self._user_locks = {}
        # The application has one worker and installs the service once, before serving requests.
        # Recover even if we start unbound: a later connection may select a different site.
        for order in self._pending(ORDER, IN_FLIGHT):
            self._review(order, 'Interrupted')

    def site(self):
        return (self._site() or '').strip().rstrip('/')

    def binding(self):
        return _Binding(self.site(), self._generation())

    def check_binding(self, binding):
        if not binding.site or binding != self.binding():
            raise _BindingChanged()

    def _member(self, identity, generation):
        binding = _Binding(self.site(), generation)
        self.check_binding(binding)
        if identity.get('generation', generation) != generation:
            raise _BindingChanged()
        profile = identity['profile']
        _profile(profile, profile.get('id'))
        return binding, profile['id']

    async def _read(self, binding, method, *args):
        self.check_binding(binding)
        result = await method(*args)
        self.check_binding(binding)
        return result

    def settings(self):
        return self.store.get_setting(SETTINGS, {}).get(self.site(), {'enabled': False, 'offers': []})

    def admin_config(self, upstream_groups):
        groups = _directory(upstream_groups)
        settings = self.settings()
        offers = []
        for offer in settings['offers']:
            group = groups.get(offer['group_id'], {'id': offer['group_id'], 'status': 'missing'})
            offers.append(offer | _admin_group(group))
        choices = [{'id': gid, 'name': _group_name(row)} | _admin_group(row)
                   for gid, row in groups.items() if _live(row)]
        return {'enabled': settings['enabled'], 'offers': offers, 'groups': choices}

    def save_settings(self, payload, upstream_groups):
        site = self.site()
        if not site:
            raise HTTPException(409, '请先连接上游站点')
        try:
            value = SubscriptionExchangeSettings.model_validate(payload)
        except ValidationError:
            raise HTTPException(422, '请检查套餐配置、价格和有效期') from None
        groups = _directory(upstream_groups)
        offers = {}
        for offer in value.offers:
            if not _live(groups.get(offer.group_id, {})):
                raise HTTPException(422, '请选择启用中的订阅分组')
            ident = offer.id or 'offer-' + secrets.token_hex(6)
            if ident in offers:
                raise HTTPException(422, '套餐 ID 不能重复')
            offers[ident] = offer.model_dump() | {'id': ident, 'price': reward_amount_text(offer.price)}
        sites = self.store.get_setting(SETTINGS, {})
        sites[site] = {'enabled': value.enabled, 'offers': list(offers.values())}
        self.store.set_setting(SETTINGS, sites)
        self.store.audit('sub_exchange.settings', 'offers', detail=f'enabled={value.enabled}, count={len(offers)}')
        return self.admin_config(upstream_groups)

    async def list_member_offers(self, identity, locale=None):
        disabled = {'enabled': False, 'offers': []}
        if not self.site() or not self.settings()['enabled']:
            return disabled
        binding, uid = self._member(identity, identity.get('generation', self._generation()))
        if not await self._read(binding, self.upstream.standard_user_mode, identity['token'], uid):
            return disabled
        user = identity['profile']
        if _balance(user) is None:
            user = _profile(await self._read(binding, self.upstream.get_user, uid), uid)
        amount = _balance(user)
        if amount is None:
            raise UpstreamError('无法核实当前余额')
        groups = _directory(await self._read(binding, self.upstream.list_groups))
        rows = await self._read(binding, self.upstream.list_user_subscriptions, uid)
        settings = self.settings()
        if not settings['enabled']:
            return disabled
        locale, now = safe_locale(locale), _now()
        offers = []
        for offer in settings['offers']:
            group = groups.get(offer['group_id'], {})
            if not offer['enabled'] or not _visible(group, user):
                continue
            state = _subscription(rows, uid, group['id'], now)
            offers.append({k: offer[k] for k in ('id', 'group_id', 'title', 'validity_days', 'price')}
                          | _metadata(group, locale) | {
                              'description': offer['description'] or _description(group, locale),
                              'subscription_status': state.status, 'current_expires_at': state.expires_at,
                              'will_reset': bool(state.active_id),
                              'blocked_reason': SUSPENDED if state.status == 'suspended' else None,
                          })
        return {'enabled': True, 'offers': offers, 'balance': reward_amount_text(amount)}

    def _pending(self, prefix, statuses, uid=None):
        # Consult the entire ledger, not the capped admin history. GLOB here is a
        # literal internal prefix followed by '*'; the only variable part is hex.
        params = [prefix + '*', *statuses]
        sql = ("SELECT value FROM ledger WHERE key GLOB ? AND json_extract(value, '$.status') IN ("
               + ','.join('?' for _ in statuses) + ')')
        if uid is not None:
            sql += " AND json_extract(value, '$.user_id')=? LIMIT 1"
            params.append(uid)
        with self.store._lock:
            return [json.loads(row['value']) for row in self.store._db.execute(sql, params)]

    def _available(self, binding, uid):
        if self._pending(f'{ORDER}{binding.instance}:', (*IN_FLIGHT, 'needs_review'), uid):
            raise HTTPException(409, PENDING)

    def _offer(self, offer_id, quote):
        settings = self.settings()
        offer = next((o for o in settings['offers'] if o['id'] == offer_id and o['enabled']), None)
        if (not settings['enabled'] or not offer or quote and any(offer[k] != quote[k] for k in TERMS)):
            raise HTTPException(409, CHANGED)
        return offer

    async def _verify(self, binding, identity, offer_id, quote=None):
        uid = identity['profile']['id']
        self._available(binding, uid)
        offer = self._offer(offer_id, quote)
        if not await self._read(binding, self.upstream.standard_user_mode, identity['token'], uid):
            raise HTTPException(409, '仅标准模式支持余额兑换订阅')
        groups = _directory(await self._read(binding, self.upstream.list_groups))
        group = groups.get(offer['group_id'], {})
        if not _visible(group, identity['profile']):
            raise HTTPException(409, CHANGED)
        rows = await self._read(binding, self.upstream.list_user_subscriptions, uid)
        user = _profile(await self._read(binding, self.upstream.get_user, uid), uid)
        if not _visible(group, user) or offer != self._offer(offer_id, quote):
            raise HTTPException(409, CHANGED)
        state = _subscription(rows, uid, offer['group_id'], _now())
        if state.status == 'suspended':
            raise HTTPException(409, SUSPENDED)
        if quote and state != (quote['expected_sub_id'], quote['expected_sub_status'], quote['expected_expires_at']):
            raise HTTPException(409, SUB_CHANGED)
        amount = _balance(user)
        if amount is None:
            raise UpstreamError('无法核实当前余额')
        if amount < Decimal(offer['price']):
            raise HTTPException(400, '账户余额不足')
        return offer, group, state, amount

    def _lock(self, binding, uid):
        return self._user_locks.setdefault((binding.instance, uid), asyncio.Lock())

    async def create_quote(self, identity, offer_id, generation):
        binding, uid = self._member(identity, generation)
        async with self._lock(binding, uid):
            self.check_binding(binding)
            offer, group, state, amount = await self._verify(binding, identity, offer_id)
            now = _now()
            quote = {
                'order_id': secrets.token_hex(12), 'quote_token': secrets.token_hex(24),
                'site': binding.site, 'instance': binding.instance, 'generation': generation,
                'user_id': uid, 'offer_id': offer_id, 'group_id': group['id'],
                'group_name': _group_name(group, safe_locale(identity.get('locale'))), 'title': offer['title'],
                'price': offer['price'], 'validity_days': offer['validity_days'],
                'expected_sub_id': state.active_id, 'expected_sub_status': state.status,
                'expected_expires_at': state.expires_at, 'will_reset': bool(state.active_id),
                'created_at': now.isoformat(), 'expires_at': (now + timedelta(seconds=300)).isoformat(),
            }
            prefix = f'{QUOTE}{binding.instance}:'
            # Expired, unused quotes have no value. Keep the token -> order association
            # for consumed quotes so a lost successful response can still be retrieved.
            with self.store._lock, self.store._db:
                self.store._db.execute('''DELETE FROM ledger AS q WHERE q.key GLOB ?
                    AND json_extract(q.value,'$.expires_at') < ? AND NOT EXISTS
                    (SELECT 1 FROM ledger AS o WHERE o.key = ? || json_extract(q.value,'$.order_id'))''',
                    (prefix + '*', now.isoformat(), f'{ORDER}{binding.instance}:'))
            self.store.ledger_set(prefix + quote['quote_token'], quote)
            fields = ('quote_token', 'order_id', 'offer_id', 'group_id', 'group_name', 'validity_days',
                      'price', 'will_reset', 'expires_at')
            return {key: quote[key] for key in fields} | {
                'current_expires_at': state.expires_at, 'balance_before': reward_amount_text(amount),
                'balance_after': reward_amount_text(amount - Decimal(offer['price'])),
            }

    def _save(self, order, **changes):
        order.update(changes)
        self.store.ledger_set(f"{ORDER}{order['instance']}:{order['order_id']}", order)

    def _review(self, order, error):
        stage = order['stage'] + '_failed'
        if order['stage'] == 'deduct':
            stage = 'deduct_uncertain'
        elif order['stage'] == 'grant' and order['old_sub_id']:
            stage = 'revoked_grant_failed'
        self._save(order, status='needs_review', stage=stage, error=error)
        self.store.audit('sub_exchange.error', order['order_id'], 'error', f'{stage}: {error}')

    @contextmanager
    def _attempt(self, binding, order, stage):
        """The intent is committed before yielding. Never hold a SQLite lock across I/O."""
        self.check_binding(binding)
        status, message = STEPS[stage]
        self._save(order, status=status, stage=stage)
        try:
            yield
            self.check_binding(binding)
        except (Exception, asyncio.CancelledError) as exc:
            if (stage == 'deduct' and isinstance(exc, UpstreamError)
                    and exc.status_code in (400, 403, 404, 409, 422)):
                self._save(order, status='failed', stage='deduct_rejected', error=type(exc).__name__)
                self.store.audit('sub_exchange.error', order['order_id'], 'error', 'deduct_rejected')
                raise HTTPException(409 if exc.status_code == 409 else 400, '原站拒绝扣款，请重新确认余额及套餐') from None
            self._review(order, type(exc).__name__)
            if isinstance(exc, (_BindingChanged, asyncio.CancelledError)):
                raise
            raise HTTPException(502, message) from None

    async def _current(self, binding, order):
        rows = await self._read(binding, self.upstream.list_user_subscriptions, order['user_id'])
        return _subscription(rows, order['user_id'], order['group_id'], _now())

    async def _revoke(self, binding, order):
        with self._attempt(binding, order, 'revoke'):
            # A native-site renewal can change the same ID while the debit is in flight.
            before = await self._current(binding, order)
            if before != (order['old_sub_id'], 'active', order['expected_expires_at']):
                raise UpstreamError('旧订阅已变化，未执行重置')
            await self.upstream.revoke_subscription(order['old_sub_id'])
            state = await self._current(binding, order)
            if state.active_id or state.status == 'suspended':
                raise UpstreamError('无法确认旧订阅已重置')

    async def _grant(self, binding, order):
        with self._attempt(binding, order, 'grant'):
            # Re-check right before create-and-redeem even on first-time or expired orders:
            # upstream AssignOrExtendSubscription silently extends an active row or reactivates a suspended one.
            state = await self._current(binding, order)
            if state.active_id or state.status == 'suspended':
                raise UpstreamError('分组订阅状态已变化，未执行发放')
            await self.upstream.create_and_redeem_subscription(
                user_id=order['user_id'], group_id=order['group_id'], validity_days=order['validity_days'],
                code=order['redeem_code'], idempotency_key=order['grant_key'], note=order['grant_note'])
        # Do not turn an acknowledged grant into a retryable failure if the two
        # optional display reads time out or the client disconnects.
        self._save(order, status='done', stage='done', completed_at=_now().isoformat(), error=None,
                   new_expires_at=None, new_balance=None)
        self.store.audit('sub_exchange.redeem', order['order_id'], detail=f"group={order['group_id']}")
        try:
            state = await self._current(binding, order)
            if state.active_id:
                order['new_expires_at'] = state.expires_at
        except Exception:
            pass
        self.check_binding(binding)
        try:
            user = await self._read(binding, self.upstream.get_user, order['user_id'])
            balance = _balance(_profile(user, order['user_id']))
            if balance is not None:
                order['new_balance'] = reward_amount_text(balance)
        except Exception:
            pass
        self.check_binding(binding)
        self._save(order)

    async def redeem(self, identity, quote_token, confirm_reset, generation):
        binding, uid = self._member(identity, generation)
        async with self._lock(binding, uid):
            self.check_binding(binding)
            quote = self.store.ledger_get(f'{QUOTE}{binding.instance}:{quote_token}')
            if (not quote or quote['user_id'] != uid or quote['instance'] != binding.instance
                    or quote['site'] != binding.site):
                raise HTTPException(404, '兑换报价不存在')
            if quote['generation'] != generation:
                raise _BindingChanged()
            oid = quote['order_id']
            order = self.store.ledger_get(f'{ORDER}{binding.instance}:{oid}')
            if order:
                if order['status'] == 'done':
                    return _result(order)
                if order['status'] in (*IN_FLIGHT, 'needs_review'):
                    raise HTTPException(409, PENDING)
                raise HTTPException(409, '该兑换报价已失效，请重新发起兑换')
            expires = parse_time(quote['expires_at'])
            if not expires or _now() > expires:
                raise HTTPException(410, '报价已过期，请重新确认')
            await self._verify(binding, identity, quote['offer_id'], quote)
            if quote['will_reset'] and confirm_reset is not True:
                raise HTTPException(409, '当前分组已有生效中的订阅，重置将清零额度并重新计算天数，请先勾选确认')
            if _now() > expires:
                raise HTTPException(410, '报价已过期，请重新确认')
            order = {k: quote[k] for k in ('order_id', 'site', 'instance', 'user_id', 'offer_id', 'group_name',
                                           'will_reset', 'expected_expires_at', *TERMS)}
            order.update(old_sub_id=quote['expected_sub_id'], created_at=_now().isoformat(),
                         deduct_key=f'helper-subex-deduct-{oid}', redeem_code='HSUB-' + secrets.token_hex(12).upper(),
                         grant_key=f'helper-subex-grant-{oid}', grant_note=f'余额自助兑换订阅（order:{oid}）',
                         deduct_note=f"余额自助兑换订阅：{order['group_name'][:180]}（{order['validity_days']} 天）")
            with self._attempt(binding, order, 'deduct'):
                await self.upstream.subtract_balance(uid, float(order['price']), order['deduct_key'],
                                                     note=order['deduct_note'])
            if order['old_sub_id']:
                await self._revoke(binding, order)
            await self._grant(binding, order)
            return _result(order)

    def list_orders(self):
        binding = self.binding()
        self.check_binding(binding)
        with self.store._lock:
            rows = self.store._db.execute('''SELECT value FROM ledger WHERE key GLOB ?
                ORDER BY json_extract(value,'$.created_at') DESC, rowid DESC LIMIT 200''',
                (f'{ORDER}{binding.instance}:*',))
            return [_admin_order(json.loads(row['value'])) for row in rows]

    async def reconcile(self, order_id, action, note, *, confirm_deducted=False):
        """Caller holds engine._tick_lock. No reconciliation path writes a balance."""
        binding = self.binding()
        self.check_binding(binding)
        key = f'{ORDER}{binding.instance}:{order_id}'
        order = self.store.ledger_get(key)
        if not order or order['site'] != binding.site or order['instance'] != binding.instance:
            raise HTTPException(404, '兑换订单不存在')
        async with self._lock(binding, order['user_id']):
            self.check_binding(binding)
            order = self.store.ledger_get(key)
            if action not in _actions(order):
                raise HTTPException(409, '当前订单不支持此处理方式，请刷新后核对')
            if action != 'mark_resolved' and order['stage'] == 'deduct_uncertain' and confirm_deducted is not True:
                raise HTTPException(409, '请先在原站余额历史中核实该笔扣款，并明确确认已扣款')
            if action != 'mark_resolved':
                state = await self._current(binding, order)
                if state.status == 'suspended':
                    raise HTTPException(409, SUSPENDED)
                if state.active_id:
                    if state.active_id != order['old_sub_id'] or state.expires_at != order['expected_expires_at']:
                        raise HTTPException(409, '该分组已有新的或变更后的订阅，不能自动处理，请在原站核对')
                    if action != 'retry_revoke_and_grant':
                        raise HTTPException(409, '旧订阅仍生效，请先核对并选择重试重置并补发（retry_revoke_and_grant）')
            order['reconcile_note'] = note
            self.store.audit('sub_exchange.reconcile', order_id, detail=f"action={action}, stage={order['stage']}")
            if action == 'mark_resolved':
                self._save(order, status='resolved', completed_at=_now().isoformat())
            elif action == 'restore_old':
                with self._attempt(binding, order, 'restore'):
                    await self.upstream.restore_subscription(order['old_sub_id'])
                self._save(order, status='restored', completed_at=_now().isoformat(),
                           reconcile_note=(note + '；' if note else '') + '未自动退还余额，请在原站核对并手工调整余额')
            else:
                if state.active_id:
                    await self._revoke(binding, order)
                await self._grant(binding, order)
            return _admin_order(order)


def install_subscription_exchange(app, admin_api, engine, store, upstream, config, admin, native_user, limit, generation):
    exchange = SubscriptionExchange(store, upstream, lambda: config().sub2api_url, generation)

    async def stamp():
        return exchange.binding()

    @admin_api.get(ROOT)
    async def get_settings(binding=Depends(stamp), actor=Depends(admin)):
        groups = await exchange._read(binding, upstream.list_groups)
        return exchange.admin_config(groups)

    @admin_api.put(ROOT)
    async def put_settings(value: SubscriptionExchangeSettings, request: Request,
                           binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'sub_exchange.settings', 20)
        async with engine._tick_lock:
            groups = await exchange._read(binding, upstream.list_groups)
            return exchange.save_settings(value, groups)

    @admin_api.get(ROOT + '/orders')
    async def orders(binding=Depends(stamp), actor=Depends(admin)):
        exchange.check_binding(binding)
        return {'orders': exchange.list_orders()}

    @admin_api.post(ROOT + '/orders/{order_id}/reconcile')
    async def reconcile(order_id: str, value: ReconcileRequest, request: Request,
                        binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'sub_exchange.reconcile', 20)
        async with engine._tick_lock:
            exchange.check_binding(binding)
            return {'order': await exchange.reconcile(order_id, **value.model_dump())}

    @app.get(NATIVE + '/offers')
    async def offers(request: Request, identity=Depends(native_user), x_locale: str | None = Header(default=None)):
        limit(request, 'sub_exchange.offers', 90)
        return await exchange.list_member_offers(identity, x_locale)

    @app.post(NATIVE + '/quote')
    async def quote(value: SubscriptionExchangeQuoteRequest, request: Request,
                    identity=Depends(native_user), x_locale: str | None = Header(default=None)):
        limit(request, 'sub_exchange.quote', 30)
        return await exchange.create_quote(identity | {'locale': x_locale}, value.offer_id, identity['generation'])

    @app.post(NATIVE + '/redeem')
    async def redeem(value: RedeemRequest, request: Request, identity=Depends(native_user)):
        limit(request, 'sub_exchange.redeem', 20)
        async with engine._tick_lock:
            return await exchange.redeem(identity, value.quote_token, value.confirm_reset, identity['generation'])

    return exchange

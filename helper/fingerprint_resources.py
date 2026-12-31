"""Provision one private, ordinary gateway key per probe target. No credentials in the ledger."""

import asyncio
import hashlib
import json
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone

from .engine import parse_time
from .upstream import UpstreamError


_GROUPS = '/api/v1/admin/groups'
_ACCOUNTS = '/api/v1/admin/accounts'
_KEYS = '/api/v1/keys'
_USAGE = '/api/v1/admin/usage'
_BINDING_ERROR = '站点或管理凭证已变更，请重新预览指纹验证'
_GROUP_ERROR = '无法无损保留原分组和优先级，请在原站核对账号并手动绑定测试组'
_KEY_ERROR = '测试 Key 状态不确定，请立即在原站核对并停用未绑定的测试 Key，切勿重复创建'
_USAGE_ERROR = '未能确认本轮恰好三次请求均来自目标账号、测试分组、Key 和指定模型，未执行隔离'


def _id(value):
    return type(value) is int and 0 < value < 2**63


def _matches(value, expected):
    return _id(value) and value == expected


class ProbePaused(UpstreamError):
    """A confirmed, non-billable skip only when raised *before* dispatch."""

    def __init__(self, reason):
        super().__init__(f'{reason}，当前不可验证', 409)
        self.reason = reason


def check_dispatch(account, account_id, now):
    """Only trust explicit scheduling facts. Unknown/error is not a normal pause."""
    if (not isinstance(account, dict) or not _matches(account.get('id'), account_id)
            or type(account.get('schedulable')) is not bool):
        raise UpstreamError('无法确认目标账号的调度状态，请核对原站账号权限', 409)
    status = account.get('status')
    if status in ('inactive', 'disabled'):
        raise ProbePaused('账号已停用')
    if status != 'active':
        raise UpstreamError('账号状态异常，请在原站核对', 409)
    if not account['schedulable']:
        raise ProbePaused('账号未开启调度')
    for field, reason in (('temp_unschedulable_until', '账号暂不可调度'),
                          ('overload_until', '账号处于过载保护期'),
                          ('rate_limit_reset_at', '账号处于限流冷却期')):
        if account.get(field) is not None:
            until = parse_time(account[field])
            if until is None:
                raise UpstreamError('无法确认账号调度恢复时间，请在原站核对', 409)
            if now < until:
                raise ProbePaused(reason)
    # The full account DTO uses Unix seconds here, unlike the cooldown timestamps.
    if account.get('auto_pause_on_expired') is True and account.get('expires_at') is not None:
        if type(account['expires_at']) is not int:
            raise UpstreamError('无法确认账号到期时间，请在原站核对', 409)
        if account['expires_at'] <= now.timestamp():
            raise ProbePaused('账号到期自动暂停')


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _public(row):
    name = f"指纹测试-A{row['account_id']}"
    return {k: row[k] for k in ('account_id', 'owner_id', 'group_id', 'key_id', 'stage')} | {
        'group_name': name, 'key_name': name, 'ready': row['stage'] == 'ready'}


@dataclass(frozen=True, repr=False)
class _Evidence:
    binding: tuple
    row: dict
    model: str
    total: int
    last_id: int


class ProbeResources:
    def __init__(self, store, upstream, site, generation):
        self.store = store
        self.upstream = upstream
        self._site = site
        self._generation = generation
        self._preparing = set()

    def _binding(self):
        return (self._site() or '').strip().rstrip('/'), self._generation()

    def _check(self, binding):
        if not binding[0] or binding != self._binding():
            raise UpstreamError(_BINDING_ERROR, 409)

    async def _call(self, binding, method, *args, **kwargs):
        self._check(binding)
        try:
            return await method(*args, **kwargs)
        finally:
            self._check(binding)

    async def _request(self, binding, *args, **kwargs):
        return await self._call(binding, self.upstream.request, *args, **kwargs)

    @staticmethod
    def _prefix(binding):
        return 'fingerprint_resource:' + _digest(binding[0]) + ':'

    def inventory(self):
        binding = self._binding()
        if not binding[0]:
            return []
        return [_public(row) for row in self.store.ledger_list(self._prefix(binding)).values()]

    def owns(self, owner_id, group_id, key_id):
        return any(row['ready'] and (row['owner_id'], row['group_id'], row['key_id']) == (owner_id, group_id, key_id)
                   for row in self.inventory())

    def _load(self, binding, account_id):
        self._check(binding)
        if not _id(account_id):
            raise UpstreamError('指纹验证账号无效', 400)
        return self.store.ledger_get(self._prefix(binding) + str(account_id))

    def _save(self, binding, row, stage, **fields):
        self._check(binding)
        row.update(stage=stage, **fields)
        self.store.ledger_set(self._prefix(binding) + str(row['account_id']), row)

    async def _owner(self, binding, owner_id, token):
        if not _id(owner_id) or not await self._call(binding, self.upstream.standard_user_mode, token, owner_id):
            raise UpstreamError('仅标准模式下的当前管理员可准备指纹验证', 403)
        await self._call(binding, self.upstream.model_key_owner, owner_id)

    async def _account(self, binding, account_id, running=False):
        account = await self._request(binding, 'GET', f'{_ACCOUNTS}/{account_id}')
        if running:
            check_dispatch(account, account_id, datetime.now(timezone.utc))
        elif (not isinstance(account, dict) or not _matches(account.get('id'), account_id)
              or account.get('status') != 'active' or type(account.get('schedulable')) is not bool):
            raise UpstreamError('无法确认目标账号已启用或可调度，已停止指纹验证', 409)
        platform = account.get('platform')
        if not isinstance(platform, str) or not platform.strip() or platform.strip().lower() == 'composite':
            raise UpstreamError('指纹验证需要明确的非复合账号平台', 409)
        # v0.2.33 orders both fields by priority. BindGroups replaces ALL memberships,
        # numbering them from 1. Never infer an empty list from an omitted detail field.
        ids, links = account.get('group_ids'), account.get('account_groups')
        if 'group_ids' not in account and 'account_groups' not in account and not running:
            # Both lists are omitempty on a genuinely ungrouped account. A restricted
            # detail DTO can omit them too; demand independent evidence before a PUT.
            free = await self._call(binding, self.upstream._list, _ACCOUNTS, group='ungrouped', lite='true', fields=('id',))
            if any(item['id'] == account_id for item in free):
                return platform, []
        if (not isinstance(ids, list) or not isinstance(links, list) or len(ids) != len(links)
                or not all(map(_id, ids)) or len(set(ids)) != len(ids)):
            raise UpstreamError(_GROUP_ERROR, 409)
        for priority, (gid, link) in enumerate(zip(ids, links), 1):
            if (not isinstance(link, dict) or not _matches(link.get('account_id'), account_id)
                    or not _matches(link.get('group_id'), gid) or not _matches(link.get('priority'), priority)):
                raise UpstreamError(_GROUP_ERROR, 409)
        return platform, ids

    async def _page(self, binding, path, size, **params):
        page = await self._request(binding, 'GET', path, params={'page': 1, 'page_size': size, **params})
        if (not isinstance(page, dict) or not _matches(page.get('page', 1), 1)
                or not _matches(page.get('page_size', size), size) or page.get('total_is_lower_bound', False) is not False
                or type(page.get('total')) is not int or page['total'] < 0 or not isinstance(page.get('items'), list)
                or len(page['items']) != min(page['total'], size)
                or any(not isinstance(r, dict) or not _id(r.get('id')) for r in page['items'])):
            raise UpstreamError('指纹验证所需的原站列表不完整，已停止核对')
        return page['total'], page['items']

    async def _routing(self, binding, row, *, linked=True):
        gid, aid, kid = row['group_id'], row['account_id'], row['key_id']
        group = await self._call(binding, self.upstream.get_group, gid)
        # Composite routes exist only on platform=composite; querying that endpoint on
        # an ordinary group is itself an error. Both fallback fields are nullable, not optional.
        if (not isinstance(group, dict) or not _matches(group.get('id'), gid)
                or group.get('name') != _public(row)['group_name'] or group.get('platform') != row['platform']
                or group.get('status') != 'active' or group.get('subscription_type') != 'standard'
                or group.get('is_exclusive') is not True or type(group.get('rate_multiplier')) not in (int, float)
                or group['rate_multiplier'] != 1 or group.get('fallback_group_id', 0) is not None
                or group.get('fallback_group_id_on_invalid_request', 0) is not None
                or group.get('model_routing_enabled') is not False or group.get('model_routing') not in (None, {})
                or ('account_count' in group and (type(group['account_count']) is not int or group['account_count'] != int(linked)))):
            raise UpstreamError('测试分组的归属、倍率、专属性或路由已变更，请在原站核对', 409)
        total, accounts = await self._page(binding, _ACCOUNTS, 2, group=gid, lite='true')
        if total != int(linked) or (linked and accounts[0]['id'] != aid):
            raise UpstreamError('测试分组必须只绑定当前账号，请在原站核对', 409)
        total, keys = await self._page(binding, f'{_GROUPS}/{gid}/api-keys', 2)
        if total != int(kid is not None) or (kid and self._key_state(row, keys[0]) != (gid, 'active')):
            raise UpstreamError('测试分组存在其他 Key 或专用 Key 绑定异常，请在原站核对', 409)

    @staticmethod
    def _key_state(row, key):
        if (not isinstance(key, dict) or not _matches(key.get('id'), row['key_id'])
                or not _matches(key.get('user_id'), row['owner_id']) or key.get('name') != _public(row)['key_name']
                or 'group_id' not in key or (key['group_id'] is not None and not _matches(key['group_id'], row['group_id']))
                or (key.get('group') is not None and (not isinstance(key['group'], dict)
                                                      or not _matches(key['group'].get('id'), key['group_id'])))):
            raise UpstreamError(_KEY_ERROR, 409)
        return key['group_id'], key.get('status')

    async def _inspect(self, binding, account_id, owner_id, token):
        row = self._load(binding, account_id)
        await self._owner(binding, owner_id, token)
        platform, groups = await self._account(binding, account_id)
        if row is None:
            row = dict(account_id=account_id, owner_id=owner_id, platform=platform, original_groups=groups,
                       group_id=None, key_id=None, stage='new')
        if row['owner_id'] != owner_id or row['platform'] != platform:
            raise UpstreamError('测试资源归属或账号平台已变更，请在原站核对', 409)
        if row['stage'] == 'creating_group':
            raise UpstreamError('测试分组创建结果不明，请在原站核对，切勿重复创建', 409)
        if row['stage'] == 'creating_key':
            raise UpstreamError(_KEY_ERROR, 409)
        gid = row['group_id']
        linked = gid is not None and groups == row['original_groups'] + [gid]
        if not linked and (row['stage'] not in ('new', 'group_created') or groups != row['original_groups']):
            raise UpstreamError(_GROUP_ERROR, 409)
        if row['stage'] == 'ready':
            await self._routing(binding, row)
        elif not linked and groups and platform in ('anthropic', 'antigravity'):
            # The account PUT re-checks even existing groups. Never bypass a native
            # mixed-channel warning or create a resource that cannot be attached.
            check = await self._request(binding, 'POST', _ACCOUNTS + '/check-mixed-channel',
                                        json={'account_id': account_id, 'platform': platform, 'group_ids': groups})
            if not isinstance(check, dict) or check.get('has_risk') is not False:
                raise UpstreamError('原分组存在混合渠道或无法确认，请先在原站核对。未创建新的测试资源', 409)
        return row, linked, _digest([binding, row, groups])

    async def preview(self, account_id, owner_id, token):
        row, _, revision = await self._inspect(self._binding(), account_id, owner_id, token)
        return _public(row) | {'original_groups': row['original_groups'], 'revision': revision}

    async def prepare(self, account_id, owner_id, token, revision):
        # The caller also serializes against scheduler ticks and credential changes.
        binding = self._binding()
        if not _id(account_id) or (binding[0], account_id) in self._preparing:
            raise UpstreamError('账号无效或正在准备测试资源，请稍后重新预览', 409)
        target = (binding[0], account_id)
        self._preparing.add(target)
        try:
            row, linked, current = await self._inspect(binding, account_id, owner_id, token)
            if current != revision:
                raise UpstreamError('账号分组、绑定或测试资源已变更，请重新预览', 409)
            if row['stage'] != 'ready':
                await self._provision(binding, row, linked, token)
            # Even a freshly bound key may not be readable with the configured
            # management credential. Do not arm a job before resolving it.
            await self._resolve_key(binding, row)
            return _public(row)
        finally:
            self._preparing.remove(target)

    async def _provision(self, binding, row, linked, token):
        aid, name = row['account_id'], _public(row)['group_name']
        if row['group_id'] is None:
            before = await self._call(binding, self.upstream.list_groups)
            if any(g.get('name') == name for g in before):
                raise UpstreamError('原站已有同名分组，不能用作测试组，请先核对', 409)
            self._save(binding, row, 'creating_group')
            group = await self._request(binding, 'POST', _GROUPS, json={
                'name': name, 'platform': row['platform'], 'rate_multiplier': 1,
                'is_exclusive': True, 'subscription_type': 'standard'})
            if (not isinstance(group, dict) or not _id(group.get('id')) or group.get('name') != name
                    or group['id'] in row['original_groups'] or any(g['id'] == group['id'] for g in before)):
                raise UpstreamError('原站未返回可确认的新测试组，请人工核对，切勿重复创建', 409)
            self._save(binding, row, 'group_created', group_id=group['id'])
        expected = row['original_groups'] + [row['group_id']]
        if not linked:
            await self._routing(binding, row, linked=False)
            if await self._account(binding, aid) != (row['platform'], row['original_groups']):
                raise UpstreamError(_GROUP_ERROR, 409)
            self._save(binding, row, 'binding_account')
            await self._request(binding, 'PUT', f'{_ACCOUNTS}/{aid}', json={'group_ids': expected})
        if row['key_id'] is None:
            if await self._account(binding, aid) != (row['platform'], expected):
                raise UpstreamError(_GROUP_ERROR, 409)
            self._save(binding, row, 'account_bound')
            await self._routing(binding, row)
            await self._create_key(binding, row, token)
        # Includes interrupted binds: never issue a second create or rebind an existing key.
        await self._confirm_key(binding, row, token)
        await self._routing(binding, row)
        if await self._account(binding, aid) != (row['platform'], expected):
            raise UpstreamError(_GROUP_ERROR, 409)
        self._save(binding, row, 'ready')

    async def _create_key(self, binding, row, token):
        name = _public(row)['key_name']
        before = await self._call(binding, self.upstream._list, _KEYS, token=token, fields=('id', 'name', 'user_id'))
        if any(k.get('name') == name or not _matches(k.get('user_id'), row['owner_id']) for k in before):
            raise UpstreamError('已有同名 Key 或 Key 归属不一致，绝不改绑，请在原站核对', 409)
        self._save(binding, row, 'creating_key')
        try:
            key = await self._request(binding, 'POST', _KEYS, token=token, json={'name': name},
                                      headers={'Idempotency-Key': 'helper-fpd-' + _digest(
                                          [binding[0], row['account_id'], row['owner_id'], row['group_id']])})
        except UpstreamError:
            raise UpstreamError(_KEY_ERROR, 409) from None
        if (not isinstance(key, dict) or not _id(key.get('id')) or any(k['id'] == key['id'] for k in before)
                or self._key_state(row | {'key_id': key['id']}, key) != (None, 'active')):
            raise UpstreamError(_KEY_ERROR, 409)
        kid = key['id']
        self._save(binding, row, 'key_created', key_id=kid)
        try:
            fresh = await self._request(binding, 'GET', f'{_KEYS}/{kid}', token=token)
            if self._key_state(row, fresh) != (None, 'active'):
                raise UpstreamError(_KEY_ERROR, 409)
            self._save(binding, row, 'binding_key')
            await self._request(binding, 'PUT', f'/api/v1/admin/api-keys/{kid}', json={'group_id': row['group_id']})
        except asyncio.CancelledError:
            with suppress(UpstreamError):
                await self._confirm_key(binding, row, token)
            raise
        except UpstreamError:
            await self._confirm_key(binding, row, token)
            raise

    async def _confirm_key(self, binding, row, token):
        path = f"{_KEYS}/{row['key_id']}"
        try:
            state = self._key_state(row, await self._request(binding, 'GET', path, token=token))
            if state == (row['group_id'], 'active'):
                return
            if state == (None, 'active'):
                self._save(binding, row, 'disabling_key')
                await self._request(binding, 'PUT', path, token=token, json={'status': 'inactive'})
                state = self._key_state(row, await self._request(binding, 'GET', path, token=token))
            if state != (None, 'inactive'):
                raise UpstreamError(_KEY_ERROR, 409)
        except UpstreamError:
            self._save(binding, row, 'key_needs_review')
            raise UpstreamError(_KEY_ERROR, 409) from None
        self._save(binding, row, 'key_disabled')
        raise UpstreamError('测试 Key 未绑定，已停用；请在原站核对并手动绑定、启用后重新预览', 409)

    async def _live(self, binding, row):
        await self._routing(binding, row)
        await self._check_target(binding, row)
        return await self._resolve_key(binding, row)

    async def validate_resume(self, account_id, owner_id):
        """Check existing resources without provisioning or requiring an open time window."""
        binding = self._binding()
        row = self._load(binding, account_id)
        if not row or row['stage'] != 'ready' or not _matches(row['owner_id'], owner_id):
            raise UpstreamError('专用测试资源未就绪或管理员归属已变更，请在原站核对', 409)
        await self._check_target(binding, row, running=False)
        await self._routing(binding, row)
        await self._resolve_key(binding, row)

    async def _check_target(self, binding, row, *, running=True):
        if await self._account(binding, row['account_id'], running=running) != (
                row['platform'], row['original_groups'] + [row['group_id']]):
            raise UpstreamError(_GROUP_ERROR, 409)

    async def before_stop(self, evidence):
        # The worker may have been waiting for another mutation after the CLI completed.
        binding, row = evidence.binding, evidence.row
        if self._load(binding, row['account_id']) != row:
            raise UpstreamError(_BINDING_ERROR, 409)
        await self._check_target(binding, row)

    async def _resolve_key(self, binding, row):
        key = await self._call(binding, self.upstream.probe_key, row['key_id'], row['group_id'], row['owner_id'])
        if not isinstance(key, str) or not key.strip() or self._load(binding, row['account_id']) != row:
            raise UpstreamError('测试 Key 不可用或测试资源已变更', 409)
        return key

    async def _usage(self, binding, key_id):
        # Filter ONLY by key: filtering on the expected account/group/model would conceal mixed traffic.
        total, items = await self._page(binding, _USAGE, 4, api_key_id=key_id, exact_total='true',
                                        sort_by='id', sort_order='desc')
        ids = [r['id'] for r in items]
        if ids != sorted(set(ids), reverse=True) or any(not _matches(r.get('api_key_id'), key_id) for r in items):
            raise UpstreamError(_USAGE_ERROR, 409)
        return total, items

    async def begin(self, account_id, model):
        binding = self._binding()
        row = self._load(binding, account_id)
        if not row or row['stage'] != 'ready' or not isinstance(model, str) or not model.strip():
            raise UpstreamError('请先准备专用测试资源并指定请求模型', 409)
        key = await self._live(binding, row)
        total, items = await self._usage(binding, row['key_id'])
        return key, _Evidence(binding, row, model, total, items[0]['id'] if items else 0)

    async def verify(self, evidence):
        binding, row = evidence.binding, evidence.row
        if self._load(binding, row['account_id']) != row:
            raise UpstreamError(_BINDING_ERROR, 409)
        observed = set()
        for delay in (0, 0.25, 0.75, 1.5, 2.5):
            if delay:
                await self._call(binding, asyncio.sleep, delay)
            current = await self._new_usage(evidence)
            if not observed <= current:
                break  # A previously observed record disappeared or changed.
            observed = current
            if len(current) == 3:
                await self._live(binding, row)
                if await self._new_usage(evidence) == current:
                    return
                break
        raise UpstreamError(_USAGE_ERROR, 409)

    async def _new_usage(self, evidence):
        row = evidence.row
        total, items = await self._usage(evidence.binding, row['key_id'])
        delta = total - evidence.total
        # With descending ID, the fourth row is the pre-round watermark, even on a busy site.
        if (not 0 <= delta <= 3 or (evidence.total and items[delta]['id'] != evidence.last_id)):
            raise UpstreamError(_USAGE_ERROR, 409)
        requests = set()
        for item in items[:delta]:
            rid = item.get('request_id')
            if (not isinstance(rid, str) or not rid.strip() or rid.strip() in requests
                    or not _matches(item.get('user_id'), row['owner_id'])
                    or not _matches(item.get('account_id'), row['account_id'])
                    or not _matches(item.get('group_id'), row['group_id']) or item.get('model') != evidence.model):
                raise UpstreamError(_USAGE_ERROR, 409)
            requests.add(rid.strip())
        return {(item['id'], item['request_id']) for item in items[:delta]}

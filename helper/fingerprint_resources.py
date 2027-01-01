"""Provision one private, ordinary gateway key per probe target. No credentials in the ledger."""

import asyncio
import hashlib
import json
import math
import secrets
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone

from .engine import parse_time
from .fingerprint_dispatch import check_dispatch
from .upstream import UpstreamError, UserKeyNotFound, UserKeyWriteRejected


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


class ResourceIssue(UpstreamError):
    """A known conflict, not an ambiguous response to an upstream mutation."""

    def __init__(self, message):
        super().__init__(message, 409)


@dataclass(frozen=True)
class ResourceCheck:
    message: str
    action: str | None = None
    revision: str = ''
    existing_ids: frozenset[int] = frozenset()


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _public(row):
    name = f"指纹测试-A{row['account_id']}"
    return {k: row[k] for k in ('account_id', 'owner_id', 'group_id', 'key_id', 'stage', 'repair_key_id') if k in row} | {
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

    async def _account(self, binding, account_id, running=False, *, target=None):
        account = target if target is not None else await self._request(binding, 'GET', f'{_ACCOUNTS}/{account_id}')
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

    async def _route_keys(self, binding, row, *, linked=True):
        """Validate the group and target even when the registered key needs repair."""
        gid, aid = row['group_id'], row['account_id']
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
        if total > 1:
            raise ResourceIssue(f'测试组 #{gid} 中有 {total} 把 Key（含停用），必须仅保留登记的专用 Key。请在原站展开测试资源核对。')
        if keys and keys[0]['id'] != row['key_id']:
            raise ResourceIssue(f'测试组 #{gid} 中的 Key 不是登记的专用 Key，请在原站展开测试资源核对，不能接管其他 Key。')
        return keys[0] if keys else None

    @staticmethod
    def _check_limits(key):
        expires = key.get('expires_at')
        until = parse_time(expires)
        if expires is not None and not until:
            raise ResourceIssue('无法确认专用 Key 的到期时间，请在原站核对。')
        if key.get('status') == 'expired' or (until and until <= datetime.now(timezone.utc)):
            raise ResourceIssue('专用 Key 已过期，请在原站核对有效期。')
        quota, used = key.get('quota', 0), key.get('quota_used', 0)
        if any(type(n) not in (int, float) or not 0 <= n < math.inf for n in (quota, used)):
            raise ResourceIssue('无法确认专用 Key 的额度，请在原站核对。')
        if key.get('status') == 'quota_exhausted' or (quota and used >= quota):
            raise ResourceIssue('专用 Key 的额度已用尽，请在原站核对额度。')

    def _registered_state(self, row, key):
        if not isinstance(key, dict) or not _matches(key.get('id'), row['key_id']):
            raise ResourceIssue('无法核实登记的专用 Key 编号，请在原站核对。')
        if not _matches(key.get('user_id'), row['owner_id']):
            raise ResourceIssue('专用 Key 不属于登记的管理员，无法修复。')
        if key.get('name') != _public(row)['key_name']:
            raise ResourceIssue('登记的专用 Key 名称已变更，请在原站核对。')
        if _id(key.get('group_id')) and key['group_id'] != row['group_id']:
            raise ResourceIssue(f"专用 Key #{row['key_id']} 已改绑至其他组，不能自动改回。请在原站核对。")
        try:
            group_id, status = self._key_state(row, key)
        except UpstreamError:
            raise ResourceIssue('专用 Key 分组信息不完整或不一致，请在原站核对。') from None
        self._check_limits(key)
        if status not in ('active', 'inactive'):
            raise ResourceIssue('专用 Key 状态无法确认，请在原站核对。')
        return group_id, status

    async def _routing(self, binding, row, *, linked=True):
        key = await self._route_keys(binding, row, linked=linked)
        if row['key_id'] is None:  # During initial provisioning the group must still be empty.
            return
        if not key:
            raise ResourceIssue(f"测试组 #{row['group_id']} 中没有 Key，请检查测试资源，核对专用 Key #{row['key_id']}。")
        group_id, status = self._registered_state(row, key)
        if not group_id:
            raise ResourceIssue('专用 Key 未绑定测试组，请检查测试资源。')
        if status == 'inactive':
            raise ResourceIssue(f"专用 Key #{row['key_id']} 已停用，请检查测试资源。")
        return key

    def _checked_key(self, binding, row, member):
        """Use only the unique group member read under the verified owner in this phase."""
        uid, gid, kid = row['owner_id'], row['group_id'], row['key_id']
        if (self._load(binding, row['account_id']) != row or not self.upstream.probe_owns
                or not self.upstream.probe_owns(uid, gid, kid) or not member
                or not self.upstream.usable_probe_key(member, kid, gid, uid)):
            raise UpstreamError('无法核实指纹验证专用 Key，请检查测试分组和密钥', 409)
        return member['key']

    @staticmethod
    def _key_state(row, key):
        if (not isinstance(key, dict) or not _matches(key.get('id'), row['key_id'])
                or not _matches(key.get('user_id'), row['owner_id']) or key.get('name') != _public(row)['key_name']
                or 'group_id' not in key or (key['group_id'] is not None and not _matches(key['group_id'], row['group_id']))
                or (key.get('group') is not None and (not isinstance(key['group'], dict)
                                                      or not _matches(key['group'].get('id'), key['group_id'])))):
            raise UpstreamError(_KEY_ERROR, 409)
        return key['group_id'], key.get('status')

    async def _inspect(self, binding, account_id, owner_id, token, *, target=None, confirming=False):
        row = self._load(binding, account_id)
        await self._owner(binding, owner_id, token)
        # Only a ready trial can reuse its in-request dispatch check. A potentially
        # mutating preparation always takes its own fresh membership snapshot.
        if not row or row['stage'] != 'ready':
            target = None
        platform, groups = await self._account(binding, account_id, target=target)
        if row is None:
            row = dict(account_id=account_id, owner_id=owner_id, platform=platform, original_groups=groups,
                       group_id=None, key_id=None, stage='new')
        if row['owner_id'] != owner_id or row['platform'] != platform:
            raise UpstreamError('测试资源归属或账号平台已变更，请在原站核对', 409)
        if row['stage'] == 'creating_group':
            raise UpstreamError('测试分组创建结果不明，请在原站核对，切勿重复创建', 409)
        if row['stage'] == 'creating_key':
            raise UpstreamError(_KEY_ERROR, 409)
        if row['stage'] == 'repair_pending':
            raise ResourceIssue('上次修复结果待核对，请先检查测试资源，不要重复创建。')
        gid = row['group_id']
        linked = gid is not None and groups == row['original_groups'] + [gid]
        if not linked and (row['stage'] not in ('new', 'group_created') or groups != row['original_groups']):
            raise UpstreamError(_GROUP_ERROR, 409)
        if row['stage'] == 'ready':
            member = await self._routing(binding, row)
            if confirming and target is not None:
                self._checked_key(binding, row, member)
        elif not linked and groups and platform in ('anthropic', 'antigravity'):
            # The account PUT re-checks even existing groups. Never bypass a native
            # mixed-channel warning or create a resource that cannot be attached.
            check = await self._request(binding, 'POST', _ACCOUNTS + '/check-mixed-channel',
                                        json={'account_id': account_id, 'platform': platform, 'group_ids': groups})
            if not isinstance(check, dict) or check.get('has_risk') is not False:
                raise UpstreamError('原分组存在混合渠道或无法确认，请先在原站核对。未创建新的测试资源', 409)
        return row, linked, _digest([binding, row, groups])

    async def preview(self, account_id, owner_id, token, *, target=None):
        row, _, revision = await self._inspect(self._binding(), account_id, owner_id, token, target=target)
        return _public(row) | {'original_groups': row['original_groups'], 'revision': revision}

    async def prepare(self, account_id, owner_id, token, revision, *, target=None):
        # The caller also serializes against scheduler ticks and credential changes.
        binding = self._binding()
        if not _id(account_id) or (binding[0], account_id) in self._preparing:
            raise UpstreamError('账号无效或正在准备测试资源，请稍后重新预览', 409)
        slot = (binding[0], account_id)
        self._preparing.add(slot)
        try:
            row, linked, current = await self._inspect(binding, account_id, owner_id, token,
                                                       target=target, confirming=True)
            if current != revision:
                raise UpstreamError('账号分组、绑定或测试资源已变更，请重新预览', 409)
            if row['stage'] == 'ready' and target is not None:
                return _public(row)  # This read-only confirmation already checked the sole Key.
            provisioning = row['stage'] != 'ready'
            try:
                if provisioning:
                    await self._provision(binding, row, linked, token)
                # Provisioning and schedule activation always require independent readback.
                await self._resolve_key(binding, row)
            except UpstreamError as exc:
                if provisioning and row['stage'] != 'new' and exc.status == 429:
                    # 'new' precedes the first write intent (e.g. listing groups).
                    # Otherwise a write may have landed; never offer a timed resubmission.
                    raise UpstreamError('测试资源准备结果未确认，请核对原站，勿重复提交。') from None
                raise
            return _public(row)
        finally:
            self._preparing.remove(slot)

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

    async def _missing_key(self, binding, row, token):
        """A reason-coded not-found alone is not sufficient evidence to replace a key."""
        keys = await self._call(binding, self.upstream._list, _KEYS, token=token,
                                fields=('id', 'name', 'user_id', 'group_id'))
        for item in keys:
            if (not _matches(item.get('user_id'), row['owner_id']) or not isinstance(item.get('name'), str)
                    or item['id'] == row['key_id'] or item.get('group_id') == row['group_id']
                    or item['name'] == _public(row)['key_name']):
                raise ResourceIssue('本人密钥清单存在原 Key、同名 Key 或归属冲突，请在原站核对，不能补建。')
        return frozenset(item['id'] for item in keys)

    async def check(self, account_id, owner_id, token):
        """Read-only, including interrupted repairs. Never call the provisioning cleanup here."""
        binding = self._binding()
        row = self._load(binding, account_id)
        if (not row or not _matches(row.get('account_id'), account_id) or not _id(row.get('group_id'))
                or not _id(row.get('key_id')) or not _matches(row.get('owner_id'), owner_id)):
            raise ResourceIssue('未找到当前管理员已登记的测试组和专用 Key，请核对账号与管理员身份。')
        await self._owner(binding, owner_id, token)
        await self._check_target(binding, row, running=False)
        pending = row['stage'] == 'repair_pending'
        if pending and row['repair_action'] == 'replace' and not row.get('repair_key_id'):
            raise ResourceIssue('上次补建未返回可核实的新 Key 编号，请在原站人工核对。不会按名称接管或重复补建。')
        target = row | {'key_id': row.get('repair_key_id', row['key_id'])}
        kid, gid = target['key_id'], row['group_id']
        member = await self._route_keys(binding, target)
        if member:
            self._registered_state(target, member)
        try:
            key = await self._request(binding, 'GET', f'{_KEYS}/{kid}', token=token)
            if not isinstance(key, dict):
                raise ResourceIssue('本人 Key 详情不完整，无法核实归属，不能补建。')
        except UserKeyNotFound:
            if member or pending:
                raise ResourceIssue('专用 Key 与登记或上次修复结果不一致，请在原站核对，不能重复补建。') from None
            key = None
        except UpstreamError as exc:
            if exc.status == 404:
                raise ResourceIssue('无法确认专用 Key 是已删除还是无权访问，请在原站核对，不能补建。') from None
            raise
        existing = frozenset()
        if key is None:
            existing = await self._missing_key(binding, row, token)
            action = 'replace'
            message = f'原专用 Key #{kid} 已不存在，测试组 #{gid} 为空。可在原组补建一把专用 Key。'
        else:
            group_id, status = self._registered_state(target, key)
            if bool(group_id) != bool(member) or (member and member['status'] != status):
                raise ResourceIssue('本人 Key 详情和测试组清单不一致，请在原站核对绑定，暂不修复。')
            if pending and (not group_id or status != 'active'):
                raise ResourceIssue('上次修复结果仍未确认，请在原站核对原专用 Key 和绑定状态，不会重复写入。')
            if not group_id:
                inactive = status == 'inactive'
                action = 'bind_activate' if inactive else 'bind'
                message = (f'专用 Key #{kid} 未绑定分组' + ('且已停用' if inactive else '')
                           + f'，可绑回原测试组 #{gid}' + ('并启用。' if inactive else '。'))
            elif status == 'inactive':
                action = 'activate'
                message = f'原测试组 #{gid} 唯一的专用 Key #{kid} 已停用，可重新启用。'
            else:
                if not self.upstream.usable_probe_key(member, kid, gid, owner_id):
                    raise ResourceIssue('管理凭证无法读取可用的专用 Key，请在原站核对权限。')
                action = 'reconcile' if row['stage'] != 'ready' else None
                message = f'测试组 #{gid} 和专用 Key #{kid} 绑定正常。' + ('可确认更新本地登记，不写原站。' if action else '')
        if action and action != 'reconcile' and gid not in await self._call(binding, self.upstream.available_groups, token):
            raise ResourceIssue(f'当前管理员无测试组 #{gid} 的使用权限，请先在原站核对，不会自动授权。')
        if self._load(binding, account_id) != row:
            raise ResourceIssue('检查期间资源已更改，请重新检查。')
        # Version only the whitelisted metadata, never the key or the raw response.
        state = {k: key.get(k) for k in ('group_id', 'status', 'updated_at', 'expires_at', 'quota', 'quota_used')} if key else None
        revision = _digest([binding, row, action, state, sorted(existing)])
        return ResourceCheck(message, action, revision, existing)

    async def repair(self, account_id, owner_id, token, action, revision):
        """Called under the engine lock. Revalidate, record intent, write once and read back."""
        binding = self._binding()
        row = self._load(binding, account_id)
        check = await self.check(account_id, owner_id, token)
        if (not action or check.action != action or check.revision != revision
                or self._load(binding, account_id) != row):
            raise ResourceIssue('专用 Key 状态已变化，请重新检查并确认。')
        gid, kid = row['group_id'], row['key_id']
        if action != 'reconcile':
            # Final narrow read after potentially paginated ownership checks.
            member = await self._route_keys(binding, row)
            if action == 'activate':
                if not member or self._registered_state(row, member) != (gid, 'inactive'):
                    raise ResourceIssue('专用 Key 状态已变化，请重新检查。')
            elif member:
                raise ResourceIssue('测试组已有 Key，不能继续修复。')
            if action != 'replace':
                key = await self._request(binding, 'GET', f'{_KEYS}/{kid}', token=token)
                expected = (gid if action == 'activate' else None, 'active' if action == 'bind' else 'inactive')
                if self._registered_state(row, key) != expected:
                    raise ResourceIssue('专用 Key 已更改，请重新检查。')
            if self._load(binding, account_id) != row:
                raise ResourceIssue('资源登记已变化，请重新检查。')
            previous = row.copy()
            intent = secrets.token_hex(16)
            self._save(binding, row, 'repair_pending', repair_action=action, repair_intent=intent)
            try:
                if action == 'replace':
                    created = await self._request(binding, 'POST', _KEYS, token=token,
                        json={'name': _public(row)['key_name'], 'group_id': gid},
                        headers={'Idempotency-Key': 'helper-fpd-' + _digest([binding[0], account_id, gid, kid, intent])})
                    new_id = created.get('id') if isinstance(created, dict) else None
                    if (not _id(new_id) or new_id == kid or new_id in check.existing_ids
                            or self._registered_state(row | {'key_id': new_id}, created) != (gid, 'active')):
                        raise ResourceIssue('无法确认新 Key 编号')
                    self._save(binding, row, 'repair_pending', repair_key_id=new_id)
                else:
                    changes = {} if action == 'activate' else {'group_id': gid}
                    if action != 'bind':
                        changes['status'] = 'active'
                    await self._request(binding, 'PUT', f'{_KEYS}/{kid}', token=token, json=changes)
                verified = await self.check(account_id, owner_id, token)
                if verified.action != 'reconcile':
                    raise ResourceIssue('专用 Key 尚未就绪')
            except UserKeyWriteRejected:
                # Explicit pre-write rejection only. A 429 during GET readback is
                # still uncertain and must leave the intent in place.
                if self._load(binding, account_id) == row:
                    self._save(binding, previous, previous['stage'])
                raise
            except UpstreamError:
                raise UpstreamError('修复结果尚未确认，请重新检查测试资源并核对原站，切勿重复创建。') from None
        if self._load(binding, account_id) != row:
            raise ResourceIssue('资源登记已变化，请重新检查。')
        row['key_id'] = row.pop('repair_key_id', kid)
        row.pop('repair_action', None)
        row.pop('repair_intent', None)
        self._save(binding, row, 'ready', repaired=secrets.token_hex(12))

    async def _live(self, binding, row):
        # Run independently on both sides of the paid round. Read the unique Key
        # last so its ownership, availability and value come from the same response.
        await self._check_target(binding, row)
        await self._call(binding, self.upstream.model_key_owner, row['owner_id'])
        member = await self._routing(binding, row)
        return self._checked_key(binding, row, member)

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

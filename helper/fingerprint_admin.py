"""Manage existing fingerprint plans from a bound Helper administrator session."""

from collections import defaultdict
from contextlib import contextmanager
import hashlib
import hmac
import json
import secrets
import time
from typing import Literal

from fastapi import Depends, HTTPException, Path, Request
from pydantic import Field, ValidationError

from . import fingerprint_cli, fingerprints
from .fingerprint_dispatch import dispatch_block
from .schemas import Input
from .upstream import UpstreamError


ROOT = '/fingerprints'
SETTINGS = ('model', 'api', 'method', 'interval_minutes')
MESSAGES = {
    'disable': '停用该账号的定时指纹验证？将取消进行中的验证，已发出的请求仍可能计费。不会删除测试资源、改变调度或解除隔离。',
    'resume': '恢复原定时指纹验证计划？从下一周期开始，验证会消耗真实额度。本次不会立即验证或开启调度。',
    'release': '解除该账号的指纹隔离？将按当前启停时段恢复调度，无时段时恢复全天调度，账号可能立即接单。仍启用的有效验证计划将从下一周期继续。',
}
STALE = '账号或验证计划已变更，请刷新后重新确认'


class Preview(Input):
    action: Literal['disable', 'resume', 'release']
    version: str = Field(min_length=1, max_length=128)


def _fields(row, keys):
    # Project nested result/alert records too; never hand the browser a ledger or account DTO.
    return {k: row[k] for k in keys if k in row and type(row[k]) in (str, bool, int, float)}


def _last(row):
    if not row:
        return None
    item = _fields(row, ('at', 'status', 'manual', 'model', 'message', 'prediction', 'probability',
                         'api', 'method', 'round', 'elapsed_ms', 'strategy', 'threshold', 'streak'))
    if row.get('diagnostic'):
        item['diagnostic'] = _fields(row['diagnostic'], ('code', 'valid_samples', 'failed_sample'))
    return item


def _valid_plan(settings):
    # A same-name legacy plan is still valid; never turn a test or a malformed row into a plan.
    values = {'action': 'enable', **{k: v for k, v in settings.items() if k != 'expected'}}
    if values['action'] != 'enable' or type(values.get('interval_minutes')) is not int:
        return False
    try:
        return fingerprints.Selection.model_validate(values).model_dump(exclude_unset=True) == values
    except ValidationError:
        return False


def _actions(native, account, state, job, resource):
    actions = []
    if not native:
        return actions
    if state['enabled']:
        actions.append('disable')
    if account['status'] != 'active' or state['running']:
        return actions
    if state['isolated']:
        actions.append('release')
    elif (job.get('enabled') is False and not state['needs_reselection'] and not state['stop_unconfirmed']
          and resource.get('ready') is True and _valid_plan(job.get('settings', {}))):
        actions.append('resume')
    return actions


@contextmanager
def _checked(message):
    try:
        yield
    except HTTPException:
        raise
    except UpstreamError as exc:
        status = 403 if exc.status in (401, 403) else exc.status if exc.status in (409, 423, 429) else 502
        raise HTTPException(status, message) from None
    except Exception:
        raise HTTPException(502, message) from None


def install_fingerprint_admin(router, service, admin, limit, menu_parent_origin):
    previews = {}
    version_key = secrets.token_bytes(32)

    async def stamp(request: Request):
        session = request.headers.get('authorization') or request.cookies.get('helper_admin_session', '')
        return service.site(), service.generation(), hashlib.sha256(session.encode()).hexdigest()

    def check_binding(binding):
        if not binding[0] or binding[:2] != (service.site(), service.generation()):
            raise HTTPException(409, '请核对原站连接后刷新页面')

    async def directory(binding):
        check_binding(binding)
        with _checked('无法读取原站账号目录，请核对连接和权限'):
            rows = await service.upstream.list_accounts()
            check_binding(binding)
            now = fingerprints._now()
            accounts = {}
            for row in rows:
                uid = row['id']
                if type(uid) is not int or not 0 < uid < 2**53 or uid in accounts:
                    raise HTTPException(502, '原站账号目录不完整，请刷新后重试')
                account = {'account_id': uid, 'account_name': row.get('name') if isinstance(row.get('name'), str) else '',
                           'platform': row.get('platform') if isinstance(row.get('platform'), str) else '',
                           'status': row['status'] if row.get('status') in ('active', 'inactive', 'disabled', 'error') else '',
                           'schedulable': row.get('schedulable') if type(row.get('schedulable')) is bool else None}
                # A cooldown can expire mid-confirmation. Keep this display hint out of the plan version.
                accounts[uid] = account, dispatch_block(row, uid, now)
            return accounts

    def snapshot(binding, accounts, *, details=False):
        jobs = service.jobs()
        resources = {r['account_id']: r for r in service.resources.inventory()}
        alerts = service.alerts.summaries() if details else {}
        native = service.config().native_ui
        windows = defaultdict(list)
        # Release may open routing immediately. Bind it to the effective rules, not tick timestamps.
        for plan in service.store.list('schedules'):
            if plan.get('enabled'):
                window = [plan.get(k) for k in ('id', 'start', 'end', 'timezone', 'weekdays')]
                for uid in plan['account_ids']:
                    windows[uid].append(window)
        for uid, (account, block) in accounts.items():
            job = jobs.get(str(uid), {})
            state = service.state(uid, job)
            resource = resources.get(uid, {})
            # Auto-isolation, skip and readback can all change a job without changing its revision.
            data = [binding, native, account, state, job, resource, windows.get(uid) if state['isolated'] else None]
            version = hmac.digest(version_key, json.dumps(data, sort_keys=True).encode(), 'sha256').hex()
            item = {**account, **state, 'actions': _actions(native, account, state, job, resource), 'version': version}
            if details:
                if block:
                    item['dispatch_block'] = block
                skip = job.get('last_skip')
                alert = service.alert_summary(job, alerts)
                item.update(_fields(job.get('settings', {}), SETTINGS), last=_last(job.get('last')),
                            next_at=None if state['needs_reselection'] else job.get('next_at'),
                            resource=_fields(resource, ('ready', 'stage')) if resource else None,
                            last_skip=_fields(skip, ('at', 'message')) if skip else None,
                            alert=_fields(alert, ('status', 'sent', 'total', 'message')) if alert else None)
            yield item, job, resource

    @router.get(ROOT)
    async def read(binding=Depends(stamp), actor=Depends(admin)):
        accounts = await directory(binding)
        with _checked('无法读取指纹验证记录，请刷新后重试'):
            items = [item for item, _, _ in snapshot(binding, accounts, details=True)]
            return {'items': items, 'native_ui': service.config().native_ui, 'site_origin': menu_parent_origin()}

    async def authorize(binding, account_id, action, version, expected_owner=None):
        check_binding(binding)
        if not service.config().native_ui:
            raise HTTPException(409, '原生页面增强未启用，无法管理指纹验证')
        account = (await directory(binding)).get(account_id)
        if not account:
            raise HTTPException(404, '账号不存在或不可见')
        with _checked('无法核实原站管理员身份，请核对管理 Key 权限'):
            owner = await service.upstream.model_key_owner()
            check_binding(binding)
        if type(owner) is not int or owner <= 0 or (expected_owner is not None and expected_owner != owner):
            raise HTTPException(403, '原站管理员身份无效或已改变')
        with _checked('无法核对验证计划，请刷新后重试'):
            item, job, resource = next(snapshot(binding, {account_id: account}))
        if item['version'] != version or action not in item['actions']:
            raise HTTPException(409, STALE)
        if action == 'resume' and resource.get('owner_id') != owner:
            raise HTTPException(403, '专用测试资源不属于当前管理员，无法恢复原计划')
        return owner, job

    @router.post(ROOT + '/{account_id}/preview')
    async def preview(value: Preview, request: Request, account_id: int = Path(gt=0, lt=2**53),
                      binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'fingerprint.admin.preview', 30)
        owner, job = await authorize(binding, account_id, value.action, value.version)
        message = MESSAGES[value.action]
        if value.action == 'resume' or (value.action == 'release' and job.get('enabled') and not service._needs_reselection(job)):
            rule = fingerprints.policy(job['settings'])
            message += f" 模型不符或置信度低于 {rule['threshold']}% 算一次异常。"
            if rule['strategy'] == 'optimistic':
                message += '乐观策略：前两次异常各在 10 分钟后付费复测，连续 3 次异常才停止该账号在所有分组的新调度。'
            else:
                message += '悲观策略：一次异常即停止该账号在所有分组的新调度。'
        now = time.monotonic()
        while previews and (next(iter(previews.values()))[0] <= now or len(previews) >= 64):
            previews.pop(next(iter(previews)))
        token = secrets.token_urlsafe(32)
        previews[token] = (now + 300, binding, account_id, owner, value.action, value.version)
        return {'token': token, 'message': message}

    async def resume(binding, account_id, owner, job):
        settings = job['settings']
        model = settings['model']
        if not fingerprint_cli.available() or model not in fingerprint_cli.reference_ids():
            raise HTTPException(409, '指纹检测工具不可用或参考库已不支持该模型，请在原站重新配置')
        with _checked('无法核实原站模型或专用测试资源，请在原站核对后重试'):
            if model not in await service.models(account_id):
                raise HTTPException(409, '该账号已不支持原计划的模型，请在原站重新配置')
            await service.resources.validate_resume(account_id, owner)
            check_binding(binding)
        service._save(account_id, enabled=True, revision=secrets.token_hex(12), last_skip=None, streak=0,
                      next_at=service._next(fingerprints._now(), settings))
        service.store.audit('fingerprint.resume', account_id, detail=f'actor={owner}')

    @router.post(ROOT + '/{account_id}/confirm')
    async def confirm(value: fingerprints.Confirmation, request: Request, account_id: int = Path(gt=0, lt=2**53),
                      binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'fingerprint.admin.confirm', 15)
        async with service.engine._tick_lock:
            check_binding(binding)
            saved = previews.get(value.token)
            if not saved or saved[0] <= time.monotonic() or saved[1:3] != (binding, account_id):
                raise HTTPException(409, '预览已失效或已提交，请重新预览')
            _, _, _, owner, action, version = previews.pop(value.token)
            _, job = await authorize(binding, account_id, action, version, owner)
            with _checked('操作结果未确认，请先核对原站及指纹验证状态'):
                if action == 'disable':
                    service.disable(account_id, owner)
                elif action == 'release':
                    await service.release(account_id, owner)
                else:
                    await resume(binding, account_id, owner, job)
            return {'ok': True}

"""Account-scoped, opt-in lmfpd jobs. Only a verified scheduled result can stop routing.

All configuration, job reservations and routing writes use Engine._tick_lock. The
subprocess and its usage checks deliberately do not hold up unrelated schedules.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import math
import re
import secrets
import time
from typing import Literal

from fastapi import Depends, HTTPException, Path, Request
from pydantic import Field

from . import fingerprint_cli
from .engine import in_window, parse_time
from .fingerprint_resources import ProbeResources
from .schemas import Input
from .upstream import UpstreamError


MODEL = r'^[a-zA-Z0-9][a-zA-Z0-9_./:+-]{0,149}$'
THRESHOLD = 0.95
ROOT = '/_helper/api/accounts/{account_id}/fingerprint'
STOPPED = '账号已被指纹验证隔离，请先在「定时 → 定时指纹验证」中手动解除。'


class Selection(Input):
    model: str = Field(pattern=MODEL)
    api: Literal['responses', 'cc', 'message', 'gemini']
    method: Literal['text', 'image', 'double']
    interval_minutes: Literal[30, 60, 120, 360, 720, 1440]
    action: Literal['enable', 'test']


class Confirmation(Input):
    token: str = Field(pattern=r'^[a-zA-Z0-9_-]{32,64}$')


def _now():
    return datetime.now(timezone.utc)


class Fingerprints:
    def __init__(self, engine, config, generation):
        self.engine = engine
        self.store = engine.store
        self.upstream = engine.upstream
        self.config = config
        self.generation = generation
        self.resources = ProbeResources(self.store, self.upstream, self.site, generation)
        self.previews = {}
        self.worker = None
        self.running_id = None
        self.started_at = _now()

    def site(self):
        return (self.config().sub2api_url or '').rstrip('/')

    def _key(self):
        return 'fingerprint_jobs:' + hashlib.sha256(self.site().encode()).hexdigest()

    def jobs(self):
        return self.store.get_setting(self._key(), {})

    @staticmethod
    def _needs_reselection(job):
        # An old A → B rule must not silently become an A → A isolation rule.
        settings = job.get('settings', {})
        return 'expected' in settings and settings['expected'] != settings.get('model')

    def _save(self, account_id, **patch):
        jobs = self.jobs()
        item = jobs.setdefault(str(account_id), {})
        item.update(patch)
        self.store.set_setting(self._key(), jobs)
        return item

    def holds(self):
        return {int(uid): job for uid, job in self.jobs().items() if job.get('isolated')}

    def guard(self, account_id):
        if account_id in self.holds():
            raise HTTPException(409, STOPPED)

    def groups_by_owner(self):
        groups = {}
        for row in self.resources.inventory():
            if row.get('group_id') and row.get('owner_id'):
                groups.setdefault(row['owner_id'], set()).add(row['group_id'])
        return groups

    def reserved(self):
        rows = self.resources.inventory()
        return ({r['group_id'] for r in rows if r.get('group_id')},
                {r['key_id'] for r in rows if r.get('key_id')})

    def describe(self, account_id, *, summary=False):
        job = self.jobs().get(str(account_id), {})
        state = {'enabled': bool(job.get('enabled')), 'needs_reselection': self._needs_reselection(job),
                 'running': self.running_id == account_id, 'isolated': bool(job.get('isolated')),
                 'stop_unconfirmed': bool(job.get('stop_unconfirmed'))}
        last = job.get('last')
        if summary:
            # Flag failures on the collapsed panel without reading resources or fetching models.
            if not job and not state['running']:
                return None
            return {**state, 'last': {k: last.get(k) for k in ('status', 'manual')} if last else None}
        resource = next((r for r in self.resources.inventory() if r['account_id'] == account_id), None)
        settings = job.get('settings', {})
        return {**state, **{k: settings[k] for k in ('model', 'api', 'method', 'interval_minutes') if k in settings},
                'threshold': 95, 'last': last, 'next_at': None if state['needs_reselection'] else job.get('next_at'),
                'resource': {k: resource.get(k) for k in ('stage', 'ready', 'group_id', 'key_id',
                                                         'group_name', 'key_name')} if resource else None}

    async def _account(self, account_id):
        row = await self.upstream.request('GET', f'/api/v1/admin/accounts/{account_id}')
        if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] != account_id
                or type(row.get('schedulable')) is not bool):
            raise UpstreamError('无法确认账号调度状态，请核对原站账号权限')
        return row

    async def reconcile_stop(self, account_id, hold, schedulable):
        if schedulable is True:
            await self.stop_account(account_id)
        elif schedulable is False and hold.get('stop_unconfirmed'):
            self._save(account_id, stop_unconfirmed=False)
            self.store.audit('fingerprint.stop', account_id, detail='confirmed by readback')

    async def stop_account(self, account_id):
        """Persist the hold before the first call. An uncertain stop must never report success."""
        try:
            await self.upstream.set_schedulable(account_id, False)
            if (await self._account(account_id))['schedulable']:
                raise UpstreamError('调度仍开启')
        except Exception as exc:
            self.store.audit('fingerprint.stop', account_id, 'error', type(exc).__name__)
            self._save(account_id, stop_unconfirmed=True)
        else:
            self._save(account_id, stop_unconfirmed=False)
            self.store.audit('fingerprint.stop', account_id)

    async def release(self, account_id, actor_id):
        job = self.jobs().get(str(account_id), {})
        if not job.get('isolated'):
            raise HTTPException(409, '该账号未处于指纹隔离状态')
        account = await self._account(account_id)
        plans = [row for row in self.store.list('schedules') if row.get('enabled') and account_id in row['account_ids']]
        if len(plans) > 1 or account.get('status') != 'active':
            raise HTTPException(409, '账号未启用或启停时段存在冲突，请先核对')
        now = _now()
        desired = not plans or in_window(plans[0], now)
        if account['schedulable'] != desired:
            await self.upstream.set_schedulable(account_id, desired)
            if (await self._account(account_id))['schedulable'] != desired:
                raise HTTPException(502, '调度恢复未确认，仍保留指纹隔离，请核对原站')
        next_at = self._next(now, job['settings']) if job.get('enabled') and not self._needs_reselection(job) else None
        self._save(account_id, isolated=False, stop_unconfirmed=False, next_at=next_at, revision=secrets.token_hex(12))
        self.store.audit('fingerprint.release', account_id, detail=f'actor={actor_id} schedulable={desired}')

    @staticmethod
    def _next(now, settings):
        return (now + timedelta(minutes=settings['interval_minutes'])).isoformat()

    def disable(self, account_id, actor_id):
        if self.running_id == account_id:
            self.worker.cancel()
        self._save(account_id, enabled=False, next_at=None, revision=secrets.token_hex(12))
        self.store.audit('fingerprint.disable', account_id, detail=f'actor={actor_id}')

    async def models(self, account_id):
        binding = self.site(), self.generation()
        ids = await self.upstream.account_model_ids(account_id)
        if binding != (self.site(), self.generation()):
            raise UpstreamError('连接已变更，请重新打开账号', 409)
        return [model for model in ids if re.fullmatch(MODEL, model)]

    async def preview(self, account_id, actor_id, jwt, selection):
        self.guard(account_id)
        if not fingerprint_cli.available():
            raise HTTPException(503, '当前 Helper 未安装指纹检测工具，请使用包含 lmfpd 的镜像')
        if selection.model not in fingerprint_cli.reference_ids():
            raise HTTPException(422, '当前指纹库尚未收录该模型，请重新选择。')
        binding = self.site(), self.generation()
        revision = self.jobs().get(str(account_id), {}).get('revision')
        if selection.model not in await self.models(account_id):
            raise HTTPException(422, '该账号不支持所选模型，请重新打开账号选择。')
        info = await self.resources.preview(account_id, actor_id, jwt)
        now = time.monotonic()
        self.previews = {k: v for k, v in self.previews.items() if v[0] > now}
        if len(self.previews) >= 64:
            self.previews.pop(next(iter(self.previews)))
        token = secrets.token_urlsafe(32)
        self.previews[token] = (now + 300, binding, account_id, actor_id, revision, selection, info['revision'])
        return {k: info[k] for k in ('original_groups', 'group_name', 'key_name', 'ready')} | {
            'token': token, 'requests': 6 if selection.method == 'double' else 3}

    async def confirm(self, account_id, actor_id, jwt, token):
        saved = self.previews.pop(token, None)
        job = self.jobs().get(str(account_id), {})
        if (not saved or saved[0] <= time.monotonic() or saved[1] != (self.site(), self.generation())
                or saved[2:5] != (account_id, actor_id, job.get('revision'))):
            raise HTTPException(409, '指纹验证预览已失效，请重新预览')
        self.guard(account_id)
        selection, revision = saved[-2:]
        manual = selection.action == 'test'
        if self.running_id == account_id or (manual and self.worker is not None):
            raise HTTPException(409, '已有正在进行的指纹验证，请稍后再试')
        resource = await self.resources.prepare(account_id, actor_id, jwt, revision)
        if not resource.get('ready'):
            raise HTTPException(409, '测试资源未就绪，请在原站核对')
        settings = selection.model_dump(exclude={'action'})
        if manual:
            self._start(account_id, settings, job.get('revision'), manual=True)
        else:
            self._save(account_id, settings=settings, enabled=True, revision=secrets.token_hex(12),
                       next_at=self._next(_now(), settings))
        self.store.audit('fingerprint.' + selection.action, account_id, detail=f'actor={actor_id}')

    def tick(self, now):
        if not self.config().native_ui or not self.site() or self.worker is not None:
            return
        due = []
        for uid, job in self.jobs().items():
            at = parse_time(job.get('next_at'))
            if not job.get('enabled') or job.get('isolated') or self._needs_reselection(job) or not at or at > now:
                continue
            if at < self.started_at:
                # Missed during downtime: advance, don't replay a paid request.
                self._save(uid, next_at=self._next(now, job['settings']))
                continue
            due.append((at, int(uid), job))
        if due:
            # Oldest first, at most one slot per engine tick even if many accounts are due.
            _, account_id, job = min(due)
            self._save(account_id, next_at=self._next(now, job['settings']))
            self._start(account_id, job['settings'], job['revision'], manual=False)

    def _start(self, account_id, settings, revision, *, manual):
        binding = self.site(), self.generation()
        self.running_id = account_id
        self.worker = asyncio.create_task(self._run(account_id, settings, revision, manual, binding))
        self.worker.add_done_callback(self._finished)

    def _finished(self, task):
        if not task.cancelled() and task.exception():
            self.store.audit('fingerprint.worker', self.running_id, 'error', type(task.exception()).__name__)
        self.worker = self.running_id = None

    async def _run(self, account_id, settings, revision, manual, binding):
        def current():
            if binding != (self.site(), self.generation()):
                return False
            job = self.jobs().get(str(account_id), {})
            return job.get('revision') == revision and not job.get('isolated')

        probe = settings['method']
        try:
            if settings['model'] not in fingerprint_cli.reference_ids():
                raise UpstreamError('当前指纹库尚未收录该模型，请重新选择。')
            if settings['model'] not in await self.models(account_id):
                raise UpstreamError('该模型已不在账号的模型列表中，请重新选择。')
            for _ in range(2 if probe == 'double' else 1):
                if not current():
                    return
                key, evidence = await self.resources.begin(account_id, settings['model'])
                if not current():
                    return
                prediction, probability = await fingerprint_cli.run_probe(
                    binding[0], key, settings['model'], settings['api'], image=probe == 'image')
                if not current():
                    return
                if (not isinstance(prediction, str) or not re.fullmatch(MODEL, prediction)
                        or type(probability) not in (int, float) or not math.isfinite(probability)
                        or not 0 <= probability <= 1):
                    raise ValueError('unranked')
                await self.resources.verify(evidence)
                mismatch = prediction != settings['model']
                failed = mismatch or probability < THRESHOLD
                result = {'status': 'failed' if failed else 'passed', 'prediction': prediction,
                          'probability': probability, 'message': '模型指纹不符' if mismatch else
                          '置信度低于 95%' if failed else '指纹匹配'}
                if failed:
                    break
        except Exception as exc:
            # Neither process output nor a response from the supplier belongs in the ledger.
            message = exc.detail if isinstance(exc, UpstreamError) else '未取得完整可信的指纹结果，未改变调度'
            result = {'status': 'error', 'message': message}
        async with self.engine._tick_lock:
            if not current():
                return
            changes = {}
            if not manual and result['status'] == 'failed':
                try:
                    await self.resources.before_stop(evidence)
                except Exception:
                    result = {'status': 'error', 'message': '停调度前未能再次核实目标账号，未执行隔离'}
                else:
                    if not current():
                        return
                    changes.update(isolated=True, next_at=None, stop_unconfirmed=True)
            result.update(at=_now().isoformat(), manual=manual, model=settings['model'])
            self._save(account_id, last=result, **changes)
            self.store.audit('fingerprint.result', account_id, 'error' if result['status'] == 'error' else 'ok',
                             f"manual={manual} method={probe} result={result['status']}")
            if changes.get('isolated'):
                await self.stop_account(account_id)

    def invalidate(self):
        self.previews.clear()
        if self.worker:
            self.worker.cancel()

    async def close(self):
        self.invalidate()
        if self.worker:
            await asyncio.gather(self.worker, return_exceptions=True)


def install_fingerprints(app, service, native_admin, limit):
    async def identify(request: Request, actor=Depends(native_admin)):
        if request.method == 'POST' and request.headers.get('x-admin-ui-request') != '1':
            raise HTTPException(403, '缺少页内操作校验头，请刷新页面')
        return actor['id'], service.generation()

    @app.get('/_helper/api/native/fingerprint-resources')
    async def inventory(identity=Depends(identify)):
        return {'items': [{'account_id': row['account_id'], 'group_id': row.get('group_id'),
                           'group_name': row.get('group_name'),
                           'key_id': row.get('key_id') if identity[0] == row.get('owner_id') else None}
                          for row in service.resources.inventory() if row.get('ready')]}

    @app.get(ROOT)
    async def read(account_id: int = Path(gt=0, lt=2**53), identity=Depends(identify)):
        return service.describe(account_id)

    @app.get(ROOT + '/models')
    async def models(account_id: int = Path(gt=0, lt=2**53), identity=Depends(identify)):
        bank = fingerprint_cli.reference_ids()
        if not fingerprint_cli.available() or not bank:
            raise HTTPException(503, '当前 Helper 缺少指纹检测工具或参考库，请检查安装。')
        return {'items': [{'id': model, 'supported': model in bank} for model in await service.models(account_id)]}

    @app.post(ROOT + '/preview')
    async def preview(value: Selection, request: Request, account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        limit(request, 'fingerprint.preview', 20)
        return await service.preview(account_id, actor[0], request.headers['authorization'][7:], value)

    @app.post(ROOT + '/confirm')
    async def confirm(value: Confirmation, request: Request, account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        limit(request, 'fingerprint.confirm', 10)
        async with service.engine._tick_lock:
            if service.generation() != actor[1]:
                raise HTTPException(409, '连接已变更，请重新打开账号')
            await service.confirm(account_id, actor[0], request.headers['authorization'][7:], value.token)
            return service.describe(account_id)

    async def change(action, request, account_id, actor):
        limit(request, 'fingerprint.change', 20)
        async with service.engine._tick_lock:
            if service.generation() != actor[1]:
                raise HTTPException(409, '连接已变更，请重新打开账号')
            if action == 'release':
                await service.release(account_id, actor[0])
            else:
                if str(account_id) not in service.jobs() and service.running_id != account_id:
                    raise HTTPException(404, '该账号没有验证任务')
                service.disable(account_id, actor[0])
            return service.describe(account_id)

    @app.post(ROOT + '/disable')
    async def disable(request: Request, account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        return await change('disable', request, account_id, actor)

    @app.post(ROOT + '/release')
    async def release(request: Request, account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        return await change('release', request, account_id, actor)

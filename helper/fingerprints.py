"""Account-scoped, opt-in lmfpd jobs. Only a verified scheduled result can stop routing.

All configuration, job reservations and routing writes use Engine._tick_lock. The
subprocess and its usage checks deliberately do not hold up unrelated schedules.
"""

import asyncio
from contextlib import contextmanager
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
from .fingerprint_alerts import FingerprintAlerts
from .fingerprint_dispatch import ProbePaused, check_dispatch
from .fingerprint_resources import ProbeResources, ResourceIssue
from .schemas import Input
from .upstream import UpstreamError


MODEL = r'^[a-zA-Z0-9][a-zA-Z0-9_./:+-]{0,149}$'
DEFAULT_STRATEGY = 'pessimistic'
DEFAULT_THRESHOLD = 95
RECHECK_DELAY = timedelta(minutes=10)
FAILURE_LIMIT = 3
ROOT = '/_helper/api/accounts/{account_id}/fingerprint'
STOPPED = '账号已被指纹验证隔离，请先在「定时 → 定时指纹验证」中手动解除。'


class Selection(Input):
    model: str = Field(pattern=MODEL)
    api: Literal['responses', 'cc', 'message', 'gemini']
    method: Literal['text', 'image', 'double']
    interval_minutes: Literal[30, 60, 120, 360, 720, 1440]
    strategy: Literal['pessimistic', 'optimistic'] = DEFAULT_STRATEGY
    threshold: int = Field(default=DEFAULT_THRESHOLD, strict=True, ge=1, le=100)
    action: Literal['enable', 'test']


def policy(settings):
    """Older jobs did not store either field. Never infer a policy from a past trial."""
    return {'strategy': settings.get('strategy', DEFAULT_STRATEGY),
            'threshold': settings.get('threshold', DEFAULT_THRESHOLD)}


class Confirmation(Input):
    token: str = Field(pattern=r'^[a-zA-Z0-9_-]{32,64}$')


class Repair(Input):
    action: Literal['activate', 'bind', 'bind_activate', 'replace', 'reconcile']


def probe_rate_limit(stage, seconds):
    """Only for a known refusal before provisioning or dispatch, never for a status read."""
    label = {'settings': '核对站点设置', 'identity': '核对管理员身份',
             'preview': '验证预检', 'confirm': '确认前检查'}[stage]
    detail = {'code': 'probe_rate_limited', 'stage': stage,
              'message': f'原站面板限流（{label}），本次未发起模型请求。'}
    return HTTPException(429, detail, headers={'Retry-After': str(seconds)})


@contextmanager
def _probe_errors(stage=None):
    """Only report confirmed pre-dispatch rejections as such; unknown writes stay 502."""
    try:
        yield
    except ProbePaused as exc:
        raise HTTPException(409, {'code': 'dispatch_paused', 'message': exc.detail,
                                  'reason': exc.reason, 'until': exc.until}) from None
    except ResourceIssue as exc:
        raise HTTPException(409, {'code': 'resource_issue', 'message': exc.detail}) from None
    except UpstreamError as exc:
        if exc.status == 429 and exc.retry_after:
            if stage:
                raise probe_rate_limit(stage, exc.retry_after) from None
            raise HTTPException(429, exc.detail, headers={'Retry-After': str(exc.retry_after)}) from None
        if exc.status in (401, 403, 423):
            raise HTTPException(403, exc.detail) from None
        raise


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
        self.alerts = FingerprintAlerts(engine, self.site, generation)
        self.previews = {}
        self.worker = None
        self.running_id = None
        self.running_streak = 0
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
                {r[k] for r in rows for k in ('key_id', 'repair_key_id') if r.get(k)})

    def state(self, account_id, job):
        running = self.running_id == account_id
        rechecking = running and self.running_streak and job.get('enabled') and not job.get('isolated')
        return {**policy(job.get('settings', {})),
                'streak': self.running_streak if rechecking else job.get('streak', 0), 'rechecking': bool(rechecking),
                'enabled': job.get('enabled') is True, 'needs_reselection': self._needs_reselection(job),
                'running': running, 'isolated': bool(job.get('isolated')),
                'stop_unconfirmed': bool(job.get('stop_unconfirmed'))}

    def alert_summary(self, job, summaries=None):
        if job.get('alert_id'):
            return (self.alerts.summaries() if summaries is None else summaries).get(job['alert_id'])
        if 'alert_id' in job:  # Explicit null means enqueue failed, unlike a pre-upgrade hold.
            return {'status': 'failed', 'sent': 0, 'total': 0, 'message': '告警未能入队，请人工核对'}
        return None

    def describe(self, account_id, *, summary=False):
        job = self.jobs().get(str(account_id), {})
        state = self.state(account_id, job)
        last = job.get('last')
        if summary:
            # Flag failures on the collapsed panel without reading resources or fetching models.
            if not job and not state['running']:
                return None
            hint = {**state, 'last': {k: last.get(k) for k in ('status', 'manual')} if last else None}
            if job.get('last_skip'):
                hint['last_skip'] = {'at': job['last_skip']['at']}
                if last:
                    hint['last']['at'] = last.get('at')
            return hint
        resource = next((r for r in self.resources.inventory() if r['account_id'] == account_id), None)
        settings = job.get('settings', {})
        return {**state, **{k: settings[k] for k in ('model', 'api', 'method', 'interval_minutes') if k in settings},
                'last': last, 'last_skip': job.get('last_skip'),
                'alert': self.alert_summary(job),
                'next_at': None if state['needs_reselection'] else job.get('next_at'),
                'resource': {k: resource.get(k) for k in ('stage', 'ready', 'group_id', 'key_id',
                                                         'group_name', 'key_name')} if resource else None}

    async def _account(self, account_id):
        row = await self.upstream.request('GET', f'/api/v1/admin/accounts/{account_id}')
        if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] != account_id
                or type(row.get('schedulable')) is not bool):
            raise UpstreamError('无法确认账号调度状态，请核对原站账号权限')
        return row

    async def _dispatch_target(self, account_id):
        binding = self.site(), self.generation()
        account = await self._account(account_id)
        if binding != (self.site(), self.generation()):
            raise UpstreamError('连接已变更，请重新打开账号', 409)
        check_dispatch(account, account_id, _now())
        # Reuse membership data only within this preflight. Never pass an account DTO
        # (which may contain credentials) to a preview token or a worker.
        return {k: account[k] for k in ('id', 'status', 'schedulable', 'name', 'platform',
                                        'group_ids', 'account_groups') if k in account}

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
        self._save(account_id, isolated=False, stop_unconfirmed=False, next_at=next_at, streak=0, revision=secrets.token_hex(12))
        self.store.audit('fingerprint.release', account_id, detail=f'actor={actor_id} schedulable={desired}')

    @staticmethod
    def _next(now, settings):
        return (now + timedelta(minutes=settings['interval_minutes'])).isoformat()

    def disable(self, account_id, actor_id):
        if self.running_id == account_id:
            self.worker.cancel()
        self._save(account_id, enabled=False, next_at=None, streak=0, revision=secrets.token_hex(12))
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
        job = self.jobs().get(str(account_id), {})
        revision = job.get('revision')
        # A pre-upgrade tab cannot show (or confirm) a change to a custom policy.
        if selection.action == 'enable' and any(
                name not in selection.model_fields_set and getattr(selection, name) != value
                for name, value in policy(job.get('settings', {})).items()):
            raise HTTPException(409, '请刷新账号页，确认当前指纹策略和阈值后再保存。')
        target = await self._dispatch_target(account_id) if selection.action == 'test' else None
        if selection.model not in await self.models(account_id):
            raise HTTPException(422, '该账号不支持所选模型，请重新打开账号选择。')
        info = await self.resources.preview(account_id, actor_id, jwt, target=target)
        token = self._remember(binding, account_id, actor_id, revision, selection, info['revision'])
        return {k: info[k] for k in ('original_groups', 'group_name', 'key_name', 'ready')} | {
            'token': token, 'requests': 6 if selection.method == 'double' else 3}

    def _remember(self, binding, account_id, actor_id, revision, selection, resource_revision):
        now = time.monotonic()
        self.previews = {k: v for k, v in self.previews.items() if v[0] > now}
        if len(self.previews) >= 64:
            self.previews.pop(next(iter(self.previews)))
        token = secrets.token_urlsafe(32)
        self.previews[token] = (now + 300, binding, account_id, actor_id, revision, selection, resource_revision)
        return token

    def _consume(self, account_id, actor_id, token, kind):
        saved = self.previews.pop(token, None)
        job = self.jobs().get(str(account_id), {})
        if (not saved or saved[0] <= time.monotonic() or saved[1] != (self.site(), self.generation())
                or saved[2:5] != (account_id, actor_id, job.get('revision')) or not isinstance(saved[5], kind)):
            raise HTTPException(409, '指纹验证预览已失效，请重新预览')
        self.guard(account_id)
        return job, saved[5], saved[6]

    async def resource_check(self, account_id, actor_id, jwt, repair=None):
        binding = self.site(), self.generation()
        job = self.jobs().get(str(account_id), {})
        try:
            check = await self.resources.check(account_id, actor_id, jwt)
        except ResourceIssue as exc:
            if repair:
                raise
            return {'message': exc.detail, 'action': None, 'ok': False}
        if binding != (self.site(), self.generation()) or job != self.jobs().get(str(account_id), {}):
            raise HTTPException(409, '连接或验证状态已变化，请重新检查。')
        result = {'action': check.action, 'message': check.message}
        if not repair:
            result['ok'] = not check.action
            if check.action and (job.get('isolated') or self.running_id == account_id):
                result.update(action=None, message='账号隔离或验证期间不能修复专用 Key。' + check.message)
            return result
        self.guard(account_id)
        if self.running_id == account_id or repair.action != check.action:
            raise ResourceIssue('测试资源或验证状态已变化，请重新检查。')
        result['token'] = self._remember(binding, account_id, actor_id, job.get('revision'), repair, check.revision)
        result['message'] += ' 仅修复专用 Key，不修改账号调度或计划，不发起试测。'
        return result

    async def confirm_repair(self, account_id, actor_id, jwt, token):
        _, repair, revision = self._consume(account_id, actor_id, token, Repair)
        if self.running_id == account_id:
            raise ResourceIssue('账号正在验证，请在结束后重新检查。')
        detail = f'actor={actor_id} action={repair.action}'
        try:
            await self.resources.repair(account_id, actor_id, jwt, repair.action, revision)
        except (UpstreamError, asyncio.CancelledError):
            self.store.audit('fingerprint.repair', account_id, 'error', detail)
            raise
        self.store.audit('fingerprint.repair', account_id, detail=detail)

    async def confirm(self, account_id, actor_id, jwt, token):
        job, selection, revision = self._consume(account_id, actor_id, token, Selection)
        manual = selection.action == 'test'
        if self.running_id == account_id or (manual and self.worker is not None):
            raise HTTPException(409, '已有正在进行的指纹验证，请稍后再试')
        target = await self._dispatch_target(account_id) if manual else None
        resource = await self.resources.prepare(account_id, actor_id, jwt, revision, target=target)
        if not resource.get('ready'):
            raise HTTPException(409, '测试资源未就绪，请在原站核对')
        settings = selection.model_dump(exclude={'action'})
        if manual:
            self._start(account_id, settings, job.get('revision'), manual=True)
        else:
            self._save(account_id, settings=settings, enabled=True, revision=secrets.token_hex(12),
                       next_at=self._next(_now(), settings), last_skip=None, streak=0)
        self.store.audit('fingerprint.' + selection.action, account_id, detail=f'actor={actor_id}')

    @staticmethod
    def _skip(now, reason):
        return {'at': now.isoformat(), 'message': f'{reason}，已跳过本次验证'}

    def _due(self, jobs, now):
        for uid, job in jobs.items():
            at = parse_time(job.get('next_at'))
            if (job.get('enabled') is True and not job.get('isolated') and not self._needs_reselection(job)
                    and at and at <= now):
                yield at, int(uid), job

    def tick(self, now, accounts=None):
        if not self.site():
            return
        self.alerts.kick()  # Independent of the probe slot, including recovery after restart.
        if not self.config().native_ui or self.worker is not None:
            return
        jobs = self.jobs()
        due = list(self._due(jobs, now))
        if not due:
            return
        binding = self.site(), self.generation()
        if accounts is None and sum(at >= self.started_at for at, _, _ in due) > 1:
            # The schedule phase didn't need a directory. Fetch it outside the tick lock.
            self._spawn(self._select_batch(now, binding))
        else:
            selected = self._reserve(jobs, due, now, accounts)
            if selected:
                account_id, job, previous = selected
                self._start(account_id, job['settings'], job['revision'], manual=False, previous=previous)

    async def _select_batch(self, now, binding):
        try:
            accounts = {a['id']: a for a in await self.upstream.list_accounts()}
        except UpstreamError:
            # No trustworthy batch hints: the first due target still needs its own fresh check.
            accounts = None
        async with self.engine._tick_lock:
            if binding != (self.site(), self.generation()) or not self.config().native_ui:
                return
            jobs = self.jobs()  # A save/disable may have completed during pagination.
            selected = self._reserve(jobs, self._due(jobs, now), now, accounts)
            if not selected:
                return
            self.running_id, job, self.running_streak = selected
        await self._run(self.running_id, job['settings'], job['revision'], False, binding)

    def _reserve(self, jobs, due, now, accounts):
        # Batch-advance known pauses, not merely the first one. A directory can rule out
        # a dispatch, but can never authorize it. Unknowns require a target read in _run.
        selected = None
        changed = False
        for at, account_id, job in sorted(due):
            if at < self.started_at:
                job.update(next_at=self._next(now, job['settings']), streak=0, last_skip=self._skip(now, '错过原计划时间'))
                changed = True
                continue
            if accounts and account_id in accounts:
                try:
                    check_dispatch(accounts[account_id], account_id, now)
                except ProbePaused as exc:
                    job.update(next_at=self._next(now, job['settings']), streak=0, last_skip=self._skip(now, exc.reason))
                    changed = True
                    continue
                except UpstreamError:
                    pass
            if selected is None:
                # Consume the pending check durably before dispatch. Only this worker
                # may extend its streak. A crash, skip or inconclusive result leaves
                # a regular interval, not a replay or an old strike for the next run.
                previous = job.get('streak', 0)
                selected = account_id, job, previous if type(previous) is int and previous in (1, 2) else 0
                job.update(streak=0, next_at=self._next(now, job['settings']))
                changed = True
        if changed:
            self.store.set_setting(self._key(), jobs)
        return selected

    def _spawn(self, coroutine):
        self.worker = asyncio.create_task(coroutine)
        self.worker.add_done_callback(self._finished)

    def _start(self, account_id, settings, revision, *, manual, previous=0):
        binding = self.site(), self.generation()
        self.running_id, self.running_streak = account_id, previous
        self._spawn(self._run(account_id, settings, revision, manual, binding))

    def _finished(self, task):
        if not task.cancelled() and task.exception():
            self.store.audit('fingerprint.worker', self.running_id, 'error', type(task.exception()).__name__)
        self.worker = self.running_id = None
        self.running_streak = 0

    async def _run(self, account_id, settings, revision, manual, binding):
        previous = self.running_streak

        def current():
            if binding != (self.site(), self.generation()):
                return False
            job = self.jobs().get(str(account_id), {})
            return job.get('revision') == revision and not job.get('isolated')

        probe = settings['method']
        rule = policy(settings)
        threshold = rule['threshold']
        started = time.monotonic()
        round_no = 0
        dispatched = False
        try:
            if not current():
                return
            if (rule['strategy'] not in ('pessimistic', 'optimistic') or type(threshold) is not int
                    or not 1 <= threshold <= 100):
                raise UpstreamError('指纹验证策略或阈值无效，请重新保存计划。')
            await self._dispatch_target(account_id)
            if settings['model'] not in fingerprint_cli.reference_ids():
                raise UpstreamError('当前指纹库尚未收录该模型，请重新选择。')
            if settings['model'] not in await self.models(account_id):
                raise UpstreamError('该模型已不在账号的模型列表中，请重新选择。')
            for round_no in range(1, 3 if probe == 'double' else 2):
                if not current():
                    return
                dispatched = False
                if round_no > 1:
                    await self._dispatch_target(account_id)
                key, evidence = await self.resources.begin(account_id, settings['model'])
                if not current():
                    return
                # Routing, Key and usage reads take time. Recheck at the last await before billing.
                account_name = (await self._dispatch_target(account_id)).get('name')
                if not current():
                    return
                dispatched = True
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
                failed = mismatch or probability < threshold / 100
                result = {'status': 'failed' if failed else 'passed', 'prediction': prediction,
                          'probability': probability, 'message': '模型指纹不符' if mismatch else
                          f'置信度低于 {threshold}%' if failed else '指纹匹配'}
                if failed:
                    break
        except ProbePaused as exc:
            if not manual and not dispatched:
                async with self.engine._tick_lock:
                    if current():
                        reason = exc.reason if round_no < 2 else f'第 2 轮开始前{exc.reason}，第 1 轮已发出请求'
                        self._save(account_id, last_skip=self._skip(_now(), reason))
                return
            # A manual double check can be paused before the second round even though
            # the first has already incurred charges. Never describe it as a free skip.
            reason = (f'本轮请求发出后{exc.reason}，无法核实结果' if dispatched else
                      f'第 2 轮开始前{exc.reason}，第 1 轮已发出请求' if round_no == 2 else exc.detail)
            result = {'status': 'error', 'message': reason}
        except fingerprint_cli.ProbeError as exc:
            result = {'status': 'error', 'message': exc.message, 'diagnostic': exc.diagnostic}
        except UpstreamError as exc:
            result = {'status': 'error', 'message': exc.detail}
        except Exception:
            # Never forward an unexpected exception, process output or supplier response.
            result = {'status': 'error', 'message': '未取得完整可信的指纹结果，具体原因未知，未改变调度'}
        elapsed_ms = round((time.monotonic() - started) * 1000)
        async with self.engine._tick_lock:
            if not current():
                return
            changes = {}
            if not manual and result['status'] == 'failed':
                # Score one completed scheduled verification, not each CLI sample
                # or round. Mismatches and low confidence share the same streak.
                optimistic = rule['strategy'] == 'optimistic'
                streak = previous + 1 if optimistic else 1
                if optimistic and streak < FAILURE_LIMIT:
                    result['status'] = 'recheck'
                    changes['streak'] = streak
                else:
                    try:
                        await self.resources.before_stop(evidence)
                    except Exception:
                        result = {'status': 'error', 'message': '停调度前未能再次核实目标账号，未执行隔离'}
                    else:
                        changes.update(isolated=True, next_at=None, stop_unconfirmed=True, streak=streak)
                    if not current():
                        return
            completed = _now()
            if result['status'] == 'recheck':
                changes['next_at'] = (completed + RECHECK_DELAY).isoformat()
            if not manual:
                result['streak'] = changes.get('streak', 0)
            result.update(at=completed.isoformat(), manual=manual, model=settings['model'], api=settings['api'],
                          method=probe, elapsed_ms=elapsed_ms, **rule)
            if round_no:
                result['round'] = round_no
            if changes.get('isolated'):
                jobs = self.jobs()
                jobs[str(account_id)].update(last=result, **changes)
                try:
                    self.alerts.enqueue(account_id, account_name, result, self._key(), jobs)
                except Exception as exc:
                    # Even a broken alert queue must not prevent a verified stop. Never send
                    # without a durable event, or associate the previous incident's delivery.
                    self._save(account_id, last=result, alert_id=None, **changes)
                    self.store.audit('fingerprint.alert', account_id, 'error', type(exc).__name__)
                await self.stop_account(account_id)
                self.alerts.kick()
            else:
                self._save(account_id, last=result, **changes)
            detail = f"manual={manual} method={probe} result={result['status']} elapsed_ms={elapsed_ms}"
            if 'diagnostic' in result:
                detail += f" reason={result['diagnostic']['code']} round={round_no}"
            self.store.audit('fingerprint.result', account_id, 'error' if result['status'] == 'error' else 'ok', detail)

    def _cancel_probe(self):
        self.previews.clear()
        if self.worker:
            self.worker.cancel()

    def invalidate(self):
        self._cancel_probe()
        self.alerts.invalidate()

    async def close(self):
        self._cancel_probe()
        await self.alerts.close()
        if self.worker:
            await asyncio.gather(self.worker, return_exceptions=True)


def install_fingerprints(app, service, native_admin):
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

    @app.post(ROOT + '/resources/check')
    async def check_resources(request: Request, account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        with _probe_errors():
            return await service.resource_check(account_id, actor[0], request.headers['authorization'][7:])

    @app.post(ROOT + '/resources/preview')
    async def preview_repair(value: Repair, request: Request, account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        with _probe_errors():
            return await service.resource_check(account_id, actor[0], request.headers['authorization'][7:], value)

    @app.post(ROOT + '/resources/confirm')
    async def confirm_repair(value: Confirmation, request: Request, account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        async with service.engine._tick_lock:
            if service.generation() != actor[1]:
                raise HTTPException(409, '连接已变更，请重新预览')
            with _probe_errors():
                await service.confirm_repair(account_id, actor[0], request.headers['authorization'][7:], value.token)
            return service.describe(account_id)

    @app.post(ROOT + '/preview')
    async def preview(value: Selection, request: Request, account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        with _probe_errors('preview'):
            return await service.preview(account_id, actor[0], request.headers['authorization'][7:], value)

    @app.post(ROOT + '/confirm')
    async def confirm(value: Confirmation, request: Request, account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        async with service.engine._tick_lock:
            if service.generation() != actor[1]:
                raise HTTPException(409, '连接已变更，请重新打开账号')
            with _probe_errors('confirm'):
                await service.confirm(account_id, actor[0], request.headers['authorization'][7:], value.token)
            return service.describe(account_id)

    async def change(action, account_id, actor):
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
    async def disable(account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        return await change('disable', account_id, actor)

    @app.post(ROOT + '/release')
    async def release(account_id: int = Path(gt=0, lt=2**53), actor=Depends(identify)):
        return await change('release', account_id, actor)

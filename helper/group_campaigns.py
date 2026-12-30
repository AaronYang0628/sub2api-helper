"""Site-bound, reversible changes to a group's default rate.

The caller serializes confirm, stop, delete and tick on the engine lock. Persist the exact
pair of rates *before* each write: after interruption only a fresh admin GET can
establish which of them is live. Never subtract from a rate read during recovery.
"""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import secrets
from time import monotonic
from typing import Literal, get_args

from fastapi import HTTPException

from .upstream import UpstreamError


BannerTheme = Literal['violet', 'blue', 'teal', 'amber', 'rose']
DEFAULT_BANNER_THEME: BannerTheme = 'violet'
BannerTemplate = Literal['custom', 'drop', 'compare']
BANNER_LIMIT = 100

_OPEN = {'pending', 'applying', 'active', 'restoring'}
_ISSUES = {'skipped', 'conflict', 'failed'}
_UNAVAILABLE = object()
_CHANGED = object()
_MAX_PER_PASS = 100
_WORKERS = 4
_REQUEST_TIMEOUT = 3
_PASS_TIMEOUT = 10


def _rate(value):
    # Upstream stores decimal(10,4). Never round a value that we must later restore.
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if not number.is_finite() or not 0 <= number < 1_000_000 or number.as_tuple().exponent < -4:
        return None
    return number


def _text(value):
    return format(value.normalize(), 'f')


def _window(campaign):
    return datetime.fromisoformat(campaign['start_at']), datetime.fromisoformat(campaign['end_at'])


def _banner_theme(campaign):
    # Older records have no theme. Only known preset IDs cross the native UI boundary.
    theme = campaign.get('banner_theme')
    return theme if theme in get_args(BannerTheme) else DEFAULT_BANNER_THEME


def public_banner_name(row):
    # The strip is site-wide. A subscription or a missing exclusivity flag
    # isn't proof of public access, even if an administrator can list the group.
    name = row.get('name')
    if (row.get('status') == 'active' and row.get('subscription_type') == 'standard'
            and row.get('is_exclusive') is False and isinstance(name, str) and name.isprintable()
            and len(name) <= BANNER_LIMIT):
        return name.strip()
    return ''


def _template_copy(template, groups, names, reduction):
    suffix = f' · 倍率直降 {reduction}×'
    if all(names):
        title = '、'.join(names)
        if template == 'compare':
            pairs = [f"{g['original']}× → {g['discounted']}×" for g in groups]
            title = (f'{title} {pairs[0]}' if len(set(pairs)) == 1 else
                     '，'.join(f'{name} {pair}' for name, pair in zip(names, pairs)))
        if len(title + suffix) <= BANNER_LIMIT:
            return title + suffix, True
    # Never truncate a list, or imply that all groups share the first group's rate.
    return f'{len(groups)} 个分组{suffix}', False


def _notice(campaign):
    item = {'id': campaign['id'], 'text': campaign['banner_text'], 'end_at': campaign['end_at'],
            'banner_theme': _banner_theme(campaign)}
    if campaign.get('banner_template') in ('drop', 'compare'):
        item['banner_template'] = campaign['banner_template']
    return item


def _public(campaign):
    return {key: value for key, value in campaign.items() if not key.startswith('_')} | {
        'banner_theme': _banner_theme(campaign)}


def _live_rate(row, campaign, group):
    # Simple mode strips model_pricing and silently ignores rate writes. Older
    # full admin DTOs can have an explicit null rather than an empty price list.
    if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] != group['id']
            or row.get('platform') != campaign['platform'] or row.get('status') != 'active'
            or row.get('subscription_type') != group['subscription_type']
            or 'model_pricing' not in row or not (row['model_pricing'] is None or isinstance(row['model_pricing'], list))
            or type(row.get('rate_multiplier')) not in (int, float)):
        return None
    number = _rate(row['rate_multiplier'])
    return _text(number) if number is not None else None


class Campaigns:
    def __init__(self, store, upstream, site):
        self.store = store
        self.upstream = upstream
        self.site = site
        self._attempts = {}
        # A process restart must re-verify the advertised rates. Never poll the
        # management API once per viewer or use a stale verification indefinitely.
        self._verified = {}
        with store._lock, store._db:
            store._db.execute('''CREATE TABLE IF NOT EXISTS group_campaigns (
                scope TEXT NOT NULL, id TEXT NOT NULL, finished_at TEXT, value TEXT NOT NULL,
                PRIMARY KEY(scope, id))''')
            store._db.execute('''CREATE INDEX IF NOT EXISTS group_campaigns_open
                                 ON group_campaigns(scope, finished_at)''')

    def _scope(self):
        site = self.site()
        return hashlib.sha256(site.encode()).hexdigest() if site else ''

    def _open(self, scope):
        with self.store._lock:
            return [json.loads(row['value']) for row in self.store._db.execute(
                'SELECT value FROM group_campaigns WHERE scope=? AND finished_at IS NULL ORDER BY rowid DESC', (scope,))]

    def _get(self, scope, campaign_id):
        with self.store._lock:
            row = self.store._db.execute('SELECT value FROM group_campaigns WHERE scope=? AND id=?',
                                         (scope, campaign_id)).fetchone()
            return json.loads(row['value']) if row else None

    def list(self):
        scope = self._scope()
        with self.store._lock:
            return [_public(c) for c in self._open(scope)] + [_public(json.loads(row['value'])) for row in self.store._db.execute(
                '''SELECT value FROM group_campaigns WHERE scope=? AND finished_at IS NOT NULL
                   ORDER BY finished_at DESC, rowid DESC LIMIT 20''', (scope,))]

    @staticmethod
    def _advertised(campaign):
        return (campaign['status'] == 'running' and campaign.get('banner_text')
                and all(g['status'] == 'active' for g in campaign['groups']))

    def notices(self, now):
        scope = self._scope()
        return [_notice(c) for c in self._open(scope)
                if self._advertised(c) and self._verified.get((scope, c['id']), 0) > monotonic()
                and _window(c)[0] <= now < _window(c)[1]]

    async def verify_notices(self):
        """One batch read per engine pass, not one read per viewer or group."""
        scope = self._scope()
        ads = [c for c in self._open(scope) if self._advertised(c)]
        if not ads:
            self._verified.clear()
            return
        try:
            async with asyncio.timeout(5):
                rows = {row['id']: row for row in await self.upstream.list_groups()}
        except (UpstreamError, TimeoutError):
            self._verified.clear()
            return
        if scope != self._scope():
            return
        verified = {}
        for campaign in ads:
            matches = True
            for group in campaign['groups']:
                row = rows.get(group['id'])
                live = _live_rate(row, campaign, group)
                if live != group['discounted']:
                    matches = False
                    if live is not None:
                        self._mark(scope, campaign, group, 'conflict', '倍率已被另行修改，已停止展示，请人工核对')
                elif campaign.get('_banner_named') and public_banner_name(row) != group['name'].strip():
                    # A rename or visibility change hides the frozen copy, not
                    # the underlying discount (which must still be restored).
                    matches = False
            if matches:
                verified[scope, campaign['id']] = monotonic() + 90
        self._verified = verified

    def _save(self, scope, campaign):
        states = {g['status'] for g in campaign['groups']}
        finished = None
        if not states & _OPEN:
            finished = datetime.now(timezone.utc).isoformat()
            campaign['status'] = ('attention' if states & _ISSUES else
                                  'cancelled' if states == {'cancelled'} else 'ended')
        with self.store._lock, self.store._db:
            self.store._db.execute('''INSERT INTO group_campaigns(scope,id,finished_at,value) VALUES (?,?,?,?)
                ON CONFLICT(scope,id) DO UPDATE SET finished_at=excluded.finished_at,value=excluded.value''',
                (scope, campaign['id'], finished, json.dumps(campaign, ensure_ascii=False)))

        if not self._advertised(campaign):
            self._verified.pop((scope, campaign['id']), None)

    def _check_window(self, scope, campaign, now):
        start, end = _window(campaign)
        ids = {g['id'] for g in campaign['groups']}
        for other in self._open(scope):
            first, last = _window(other)
            for group in other['groups']:
                if group['id'] not in ids or group['status'] not in _OPEN:
                    continue
                if group['status'] == 'restoring' or (last <= now and group['status'] != 'pending'):
                    raise HTTPException(409, '所选分组有尚未确认恢复的倍率，请先核对原活动')
                if first < end and start < last:
                    raise HTTPException(409, '所选分组已有时间重叠的营销活动')

    def preview(self, groups, name, reduction, start_at, duration_minutes, now, *,
                banner_template: BannerTemplate = 'custom', banner_text='', banner_theme=DEFAULT_BANNER_THEME):
        """Freeze the copy with the rate pairs, including a predecessor's original rates."""
        scope = self._scope()
        if not scope:
            raise HTTPException(409, '请先连接上游站点')
        if not 1 <= len(groups) <= 100:
            raise HTTPException(422, '请选择 1 至 100 个分组')
        if type(duration_minutes) is not int or not 1 <= duration_minutes <= 525600:
            raise HTTPException(422, '活动持续时间须为 1 至 525600 分钟')
        if _rate(reduction) is None or reduction <= 0:
            raise HTTPException(422, '倍率减值须为正数且最多四位小数')
        if start_at is not None and (start_at.utcoffset() is None or start_at < now):
            raise HTTPException(422, '预约时间须包含时区且不能早于当前时间')
        try:
            start = (start_at or now).astimezone(timezone.utc)
            end = start + timedelta(minutes=duration_minutes)
        except OverflowError:
            raise HTTPException(422, '活动时间超出可用范围') from None
        platform = groups[0].get('platform')
        # A later offer must be based on the rate the preceding campaign will
        # restore, not today's temporary rate. Its start still checks that rate.
        predecessors = {g['id']: g for c in self._open(scope) if _window(c)[1] <= start
                        for g in c['groups'] if g['status'] in ('applying', 'active')}
        selected = {}
        for row in groups:
            gid = row.get('id')
            if (type(gid) is not int or gid <= 0 or gid in selected or not platform
                    or row.get('platform') != platform or row.get('status') != 'active'
                    or row.get('subscription_type') not in ('standard', 'subscription')):
                raise HTTPException(422, '请选择同一平台下已启用且不重复的分组')
            original = _rate(row.get('rate_multiplier'))
            previous = predecessors.get(gid)
            if previous:
                if previous['status'] != 'active' or original != _rate(previous['discounted']):
                    raise HTTPException(409, '上一场活动倍率待核实，请稍后再预约')
                original = _rate(previous['original'])
            if original is None or original <= reduction:
                raise HTTPException(422, '分组倍率无效或减后不为正数，请调整减值')
            selected[gid] = {'id': gid, 'name': row['name'], 'subscription_type': row['subscription_type'],
                             'original': _text(original),
                             'discounted': _text(original - reduction), 'status': 'pending', 'message': '等待生效'}
        campaign = {'id': secrets.token_hex(16), 'name': (name or '').strip() or f'{platform} 倍率优惠',
                    'platform': platform, 'start_at': start.isoformat(), 'end_at': end.isoformat(),
                    'reduction': _text(reduction), 'status': 'scheduled', 'groups': list(selected.values()),
                    'banner_template': banner_template, 'banner_text': banner_text, 'banner_theme': banner_theme,
                    '_scope': scope, '_immediate': start_at is None}
        self._check_window(scope, campaign, now)
        if banner_template != 'custom':
            campaign['banner_text'], campaign['_banner_named'] = _template_copy(
                banner_template, campaign['groups'], [public_banner_name(g) for g in groups], campaign['reduction'])
        return campaign

    async def confirm(self, preview, now):
        campaign = deepcopy(preview)
        scope = campaign.pop('_scope', None)
        if not scope or scope != self._scope():
            raise HTTPException(409, '站点已变更，请重新预览')
        if self._get(scope, campaign['id']):
            raise HTTPException(409, '活动已确认，请勿重复提交')
        start, end = _window(campaign)
        if campaign.pop('_immediate'):
            campaign.update(start_at=now.isoformat(), end_at=(now + (end - start)).isoformat())
        elif end <= now:
            raise HTTPException(409, '活动时间已过，请重新预览')
        self._check_window(scope, campaign, now)
        self._save(scope, campaign)
        for group in campaign['groups']:
            self._audit(campaign, group)
        await self.tick(now)
        # Engine ticks already do this batch check. Immediate confirmation also
        # needs it before publishing names: permissions may have changed during preview.
        if campaign.get('_banner_named') and start <= now and scope == self._scope():
            await self.verify_notices()
        return self._result(scope, campaign['id'])

    async def stop(self, id, now):
        scope = self._scope()
        campaign = self._get(scope, id)
        if not campaign:
            raise HTTPException(404, '活动不存在')
        if campaign['status'] in ('scheduled', 'running'):
            self._finish(scope, campaign, now, stopped=True)
        if campaign['status'] == 'restoring':
            await self.tick(now)
        return self._result(scope, id)

    def delete(self, campaign_id):
        scope = self._scope()
        with self.store._lock, self.store._db:
            campaign = self._get(scope, campaign_id)
            if not scope or not campaign:
                raise HTTPException(404, '活动不存在')
            # finished_at also marks cancellations and unresolved conflicts. Never
            # discard a recovery intent, even if the aggregate status is stale.
            groups = campaign.get('groups')
            if (campaign.get('status') != 'ended' or not isinstance(groups, list) or not groups
                    or not all(isinstance(g, dict) and g.get('status') in ('restored', 'cancelled') for g in groups)):
                raise HTTPException(409, '仅可删除已结束且各分组均已恢复或取消的活动')
            deleted = self.store._db.execute(
                'DELETE FROM group_campaigns WHERE scope=? AND id=? AND finished_at IS NOT NULL', (scope, campaign_id))
            if not deleted.rowcount:
                raise HTTPException(409, '活动尚未完成，无法删除')
            self.store.audit('group_campaign.delete', campaign_id)

    def _result(self, scope, campaign_id):
        if scope != self._scope():
            raise HTTPException(409, '站点已变更，请切回原站点核对活动')
        return _public(self._get(scope, campaign_id))

    def _audit(self, campaign, group, warning=False):
        status = 'warning' if warning or group['status'] in _ISSUES else 'ok'
        self.store.audit('group_campaign.' + group['status'], group['id'], status,
                         f"活动 {campaign['id']}，原倍率 {group['original']}，活动倍率 {group['discounted']}，{group['message']}")

    def _mark(self, scope, campaign, group, status, message, warning=False, *, persist_intent=False):
        if group['status'] == status and group['message'] == message:
            if persist_intent:
                self._save(scope, campaign)  # the retry's uncertainty deadline has changed
            return
        group.update(status=status, message=message)
        self._save(scope, campaign)
        self._audit(campaign, group, warning)

    def _finish(self, scope, campaign, now, *, stopped=False):
        # A single durable change disarms *all* pending starts before any network I/O.
        campaign['status'] = 'restoring'
        changed = []
        for group in campaign['groups']:
            if group['status'] == 'pending':
                group.update(status='cancelled' if stopped else 'skipped',
                             message='活动已取消' if stopped else '已错过活动时段，未修改倍率')
            elif group['status'] in ('applying', 'active'):
                if group['status'] == 'applying':
                    # A lost PUT can still land after the first stop-time GET.
                    # Do not relinquish ownership on a single early original-rate read.
                    campaign.setdefault('_settle', {})[str(group['id'])] = (now + timedelta(seconds=30)).isoformat()
                group.update(status='restoring', message='等待核对并恢复原倍率')
            else:
                continue
            changed.append(group)
        self._save(scope, campaign)
        for group in changed:
            self._audit(campaign, group)

    async def tick(self, now):
        scope = self._scope()
        if not scope:
            return
        jobs = []
        blocked = set()
        started = monotonic()
        for campaign in self._open(scope):
            start, end = _window(campaign)
            if campaign['status'] != 'restoring':
                if now < start:
                    continue
                if now >= end:
                    self._finish(scope, campaign, now)
                elif campaign['status'] == 'scheduled':
                    campaign['status'] = 'running'
                    self._save(scope, campaign)
            for group in campaign['groups']:
                if group['status'] == 'restoring':
                    blocked.add(group['id'])
                if group['status'] in ('restoring', 'pending', 'applying'):
                    jobs.append((campaign, group, started + (end - now).total_seconds()))
        if not jobs:
            return
        # The least recently attempted groups go first within each priority. A
        # persistent outage for the first few must not starve the rest of a batch.
        self._attempts = {(c['id'], g['id']): self._attempts.get((c['id'], g['id']), 0) for c, g, _ in jobs}
        jobs.sort(key=lambda job: self._attempts[job[0]['id'], job[1]['id']])
        restore = [job for job in jobs if job[1]['status'] == 'restoring']
        apply = [job for job in jobs if job[1]['status'] != 'restoring']

        async def worker(queue):
            for campaign, group, deadline in queue:
                if scope != self._scope():
                    return
                if group['status'] != 'restoring' and group['id'] in blocked:
                    continue
                self._attempts[campaign['id'], group['id']] = monotonic()
                await self._step(scope, campaign, group, deadline, now)
                if group['status'] == 'restored':
                    blocked.discard(group['id'])

        try:
            async with asyncio.timeout(_PASS_TIMEOUT):
                # Give recovery priority but reserve one of every four slots for
                # unrelated starts, even when a large recovery batch is offline.
                independent = [job for job in apply if job[1]['id'] not in blocked]
                successors = [job for job in apply if job[1]['id'] in blocked]
                first = []
                for i in range(0, len(restore), 3):
                    first.extend(restore[i:i + 3])
                    first.extend(independent[i // 3:i // 3 + 1])
                first.extend(independent[(len(restore) + 2) // 3:])
                # Wait for the prior rate to be verified before an adjacent start.
                budget = _MAX_PER_PASS
                for phase in (first, successors):
                    queue = iter(phase[:budget])
                    async with asyncio.TaskGroup() as tasks:
                        for _ in range(min(_WORKERS, len(phase), budget)):
                            tasks.create_task(worker(queue))
                    budget -= min(len(phase), budget)
        except TimeoutError:
            # Cancellation during PUT leaves an applying/restoring intent on disk.
            return

    async def _read(self, scope, campaign, group):
        if self._scope() != scope:
            return None
        try:
            async with asyncio.timeout(_REQUEST_TIMEOUT):
                row = await self.upstream.get_group(group['id'])
        except (UpstreamError, TimeoutError):
            return _UNAVAILABLE
        if scope != self._scope():
            return None
        if (isinstance(row, dict) and row.get('id') == group['id'] and row.get('platform')
                and row.get('subscription_type') and (row['platform'] != campaign['platform']
                or row['subscription_type'] != group['subscription_type'])):
            return _CHANGED
        return _live_rate(row, campaign, group)

    async def _step(self, scope, campaign, group, deadline, now):
        restoring = group['status'] == 'restoring'
        original, discounted = group['original'], group['discounted']
        value = await self._read(scope, campaign, group)
        if scope != self._scope():
            return
        if value is _CHANGED:
            self._mark(scope, campaign, group, 'skipped' if group['status'] == 'pending' else 'conflict',
                       '分组平台或计费类型已变化，未覆盖，请人工核对')
            return
        if value is None and group['status'] == 'pending':
            self._mark(scope, campaign, group, 'skipped', '分组不可用或信息不完整，未修改倍率')
            return
        if value is None or value is _UNAVAILABLE:
            self._mark(scope, campaign, group, group['status'], '暂无法核实分组状态或倍率，将重试', True)
            return
        if group['status'] == 'pending':
            # Even an exact match with discounted is not ours without a write intent.
            if value != original:
                self._mark(scope, campaign, group, 'skipped', '原倍率已变化，未修改倍率')
                return
            if monotonic() >= deadline:
                self._mark(scope, campaign, group, 'skipped', '已错过活动时段，未修改倍率')
                return
        gid = str(group['id'])
        if restoring:
            # An earlier restore PUT may still commit. Do not retry or release
            # the group to a successor within that uncertainty window.
            settle = campaign.get('_restore_until', {}).get(gid)
            if not settle and value == original:
                settle = campaign.get('_settle', {}).get(gid)
            if settle and now < datetime.fromisoformat(settle):
                self._mark(scope, campaign, group, 'restoring', '上次写入未确认，将再次核实原倍率', True)
                return
        if group['status'] == 'pending' or (restoring and value == discounted):
            target = original if restoring else discounted
            if restoring:
                campaign.setdefault('_restore_until', {})[gid] = (now + timedelta(seconds=30)).isoformat()
                self._mark(scope, campaign, group, 'restoring', '正在恢复原倍率', persist_intent=True)
            else:
                self._mark(scope, campaign, group, 'applying', '正在设置活动倍率')
            if scope != self._scope():
                return
            try:
                async with asyncio.timeout(_REQUEST_TIMEOUT):
                    response = await self.upstream.set_group_rate(group['id'], target)
                if _live_rate(response, campaign, group) != target:
                    self._mark(scope, campaign, group, group['status'], '写入响应与预期不符，将回读确认', True)
                elif restoring:
                    campaign['_restore_until'].pop(gid, None)
            except (UpstreamError, TimeoutError) as exc:
                if not restoring and isinstance(exc, UpstreamError) and exc.status in (400, 401, 403, 404, 422, 423):
                    # A rejected activation does not confer ownership of a later
                    # manual edit, even if the subsequent GET is unreachable.
                    self._mark(scope, campaign, group, 'failed', '上游拒绝修改，未取得活动倍率管理权')
                    await self._read(scope, campaign, group)
                    return
            value = await self._read(scope, campaign, group)
            if value is None or value is _UNAVAILABLE or (restoring and gid in campaign['_restore_until']):
                self._mark(scope, campaign, group, group['status'], '写入结果待核实，将回读确认', True)
                return
        if value == original:
            if restoring:
                self._mark(scope, campaign, group, 'restored', '已核实原倍率')
            else:
                # A timed-out PUT could still commit. Keep ownership until expiry;
                # never replay the discount, even if the current GET shows original.
                self._mark(scope, campaign, group, 'applying', '暂未核实活动倍率生效，仅回读不重复写入', True)
        elif value == discounted:
            if restoring:
                self._mark(scope, campaign, group, 'restoring', '原倍率尚未恢复，将重试', True)
            else:
                self._mark(scope, campaign, group, 'active', '已核实活动倍率')
                if self._advertised(campaign) and not campaign.get('_banner_named'):
                    self._verified[scope, campaign['id']] = monotonic() + 90
        else:
            self._mark(scope, campaign, group, 'conflict', '倍率已被另行修改，未覆盖，请人工核对')

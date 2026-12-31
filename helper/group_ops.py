"""Administrator-only group operations. A browser confirms a short-lived server preview,
never a price list or a set of replacement fields supplied by the client.
"""

import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import secrets
import time
from typing import Annotated, Literal

from fastapi import Depends, Header, HTTPException, Request
from pydantic import AwareDatetime, Field, field_validator, model_validator

from .group_campaigns import BANNER_LIMIT, BannerTemplate, BannerTheme, Campaigns, DEFAULT_BANNER_THEME
from .group_pricing_sync import plan_pricing, pricing_equal
from .schemas import Input
from .subscription_platforms import SUBSCRIPTION_PLATFORMS
from .upstream import UpstreamError


GroupID = Annotated[int, Field(strict=True, gt=0, lt=2**53)]
ROOT = '/group-ops'


class Selection(Input):
    platform: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,63}$')
    group_ids: list[GroupID] = Field(min_length=1, max_length=100)

    @field_validator('group_ids')
    @classmethod
    def distinct(cls, ids):
        if len(set(ids)) != len(ids):
            raise ValueError('请勿重复选择分组')
        return ids


class CampaignInput(Selection):
    name: str = Field(default='', max_length=80)
    banner_template: BannerTemplate = 'custom'
    banner_text: str = Field(default='', max_length=BANNER_LIMIT)
    banner_theme: BannerTheme = DEFAULT_BANNER_THEME
    reduction: Decimal = Field(gt=0, lt=1000000, decimal_places=4, allow_inf_nan=False)
    start_at: AwareDatetime | None = None
    duration_minutes: int = Field(strict=True, ge=1, le=525600)

    @model_validator(mode='after')
    def check_banner(self):
        if self.banner_template != 'custom' and self.banner_text:
            raise ValueError('使用横幅模板时不能指定自定义文案')
        return self

    @field_validator('name', 'banner_text')
    @classmethod
    def single_line(cls, value):
        if any(ord(c) < 32 or 127 <= ord(c) <= 159 or c in '\u2028\u2029' for c in value):
            raise ValueError('请填写单行文本')
        return value


class SyncInput(Selection):
    source_id: GroupID
    mode: Literal['merge', 'mirror'] = 'merge'
    include_description: bool = Field(default=False, strict=True)

    @model_validator(mode='after')
    def check_target(self):
        if self.source_id in self.group_ids:
            raise ValueError('来源分组不能同时作为目标')
        return self


class Confirmation(Input):
    token: str = Field(min_length=1, max_length=64)


class SyncConfirmation(Confirmation):
    confirm_removals: bool = Field(default=False, strict=True)


def _now():
    return datetime.now(timezone.utc)


def _group(row, group_id, platform=None):
    """The simple-mode and restricted-key DTOs cannot authorize a price write."""
    if (not isinstance(row, dict) or type(row.get('id')) is not int or not 0 < group_id < 2**53
            or row['id'] != group_id or not isinstance(row.get('name'), str)
            or not isinstance(row.get('platform'), str) or not row['platform']
            or row.get('subscription_type') not in ('standard', 'subscription')
            or 'model_pricing' not in row or (row['model_pricing'] is not None and not isinstance(row['model_pricing'], list))
            or type(row.get('rate_multiplier')) not in (int, float) or not 0 < row['rate_multiplier'] < 1000000):
        raise HTTPException(409, '分组配置不完整，请确认原站为标准模式并使用完整管理 Key')
    if platform is not None and (row['platform'] != platform or row.get('status') != 'active'):
        raise HTTPException(409, '仅可选择同平台的启用分组，请重新查看分组')
    return {'id': group_id, 'name': row['name'], 'platform': row['platform'], 'status': row.get('status'),
            'platform_name': SUBSCRIPTION_PLATFORMS.get(row['platform'], row['platform']),
            'subscription_type': row['subscription_type'], 'rate_multiplier': format(Decimal(str(row['rate_multiplier'])), 'f'),
            # Unknown visibility must not become an explicitly public group.
            'is_exclusive': row['is_exclusive'] if type(row.get('is_exclusive')) is bool else None,
            'model_count': len(row['model_pricing'] or [])}


def _snapshot(row):
    # Don't retain upstream DTOs in the preview cache. Include group identity, version
    # and independent settings relevant to the operator's decision, not live key counts.
    fields = ('id', 'platform', 'name', 'status', 'subscription_type', 'is_exclusive', 'updated_at',
              'rate_multiplier', 'description', 'long_context_pricing_enabled', 'model_pricing')
    data = {k: row[k] for k in fields if k in row}
    try:
        return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError):
        raise HTTPException(409, '分组配置格式异常，无法安全同步') from None


def _sync_plan(source, target, value):
    cards, diff = plan_pricing(source, target, value.mode)
    description = None
    if value.include_description:
        if any(not isinstance(row.get('description'), str) for row in (source, target)):
            raise ValueError('无法确认默认描述，请取消同步描述或先在原站核对。')
        if source['description'] != target['description']:
            description = {'before': target['description'], 'after': source['description']}
    diff['description_change'] = description
    return cards, diff


async def _sync_one(upstream, value, target_id, source_stamp, target_stamp):
    # Keep the last comparison as close to the write as possible. The upstream
    # endpoint has no If-Match and cannot exclude concurrent native-site edits.
    async with asyncio.timeout(10):
        source = await upstream.get_group(value.source_id)
        _group(source, value.source_id, value.platform)
        if _snapshot(source) != source_stamp:
            return 'conflict', '来源已变化，请重新预览'
        target = await upstream.get_group(target_id)
        _group(target, target_id, value.platform)
        if _snapshot(target) != target_stamp:
            return 'conflict', '目标已变化，未覆盖，请重新预览'
        cards, diff = _sync_plan(source, target, value)
    description = source['description'] if diff['description_change'] else None
    rejected = False
    try:
        async with asyncio.timeout(8):
            await upstream.set_group_pricing(target_id, cards if diff['changes'] else None, description)
    except (UpstreamError, TimeoutError) as exc:
        # A timeout may follow a committed update. Never replay the PUT.
        rejected = isinstance(exc, UpstreamError) and exc.status in (400, 401, 403, 404, 422, 423)
    try:
        async with asyncio.timeout(6):
            check = await upstream.get_group(target_id)
        _group(check, target_id, value.platform)
        if (pricing_equal(cards, check['model_pricing'])
                and check.get('description') == (description if description is not None else target.get('description'))
                and all(check.get(k) == target.get(k) for k in ('name', 'subscription_type', 'rate_multiplier',
                                                              'long_context_pricing_enabled', 'is_exclusive'))):
            return 'updated', '同步成功，已回读核对'
        if rejected and _snapshot(check) == target_stamp:
            return 'failed', '原站拒绝写入，请检查完整管理 Key 权限和定价配置'
    except (HTTPException, UpstreamError, TimeoutError, ValueError):
        pass
    return 'uncertain', '写入结果未确认，请先在原站核对'


def install_group_ops(app, router, engine, store, upstream, config, admin, native_user, limit, generation):
    def site():
        return (config().sub2api_url or '').strip().rstrip('/')

    campaigns = engine.campaigns = Campaigns(store, upstream, site)
    previews = OrderedDict()

    async def stamp(request: Request):
        session = request.headers.get('authorization') or request.cookies.get('helper_admin_session', '')
        return site(), generation(), hashlib.sha256(session.encode()).digest()

    def check_binding(binding):
        if not binding[0] or binding[:2] != (site(), generation()):
            raise HTTPException(409, '上游连接已变更，请重新预览')

    def remember(kind, binding, plan):
        check_binding(binding)
        now = time.monotonic()
        while previews and (next(iter(previews.values()))[0] <= now or len(previews) >= 64):
            previews.popitem(last=False)
        token = secrets.token_urlsafe(24)
        previews[token] = (now + 300, kind, binding, plan)
        return token

    def consume(kind, binding, token):
        check_binding(binding)
        saved = previews.get(token)
        if not saved or saved[0] <= time.monotonic() or saved[1:3] != (kind, binding):
            raise HTTPException(409, '预览已失效或已提交，请重新预览')
        return previews.pop(token)[3]

    async def directory(binding):
        check_binding(binding)
        rows = await upstream.list_groups()
        check_binding(binding)
        # The same directory gates both the choices and IDs submitted to either preview.
        reserved = engine.fingerprints.reserved()[0] if engine.fingerprints else set()
        return {row['id']: row for row in rows if row['id'] not in reserved}

    @router.get(ROOT)
    async def groups(binding=Depends(stamp), actor=Depends(admin)):
        rows = await directory(binding)
        available = []
        for ident, row in rows.items():
            try:
                available.append(_group(row, ident))
            except HTTPException:
                # One damaged or legacy group must not disable the others. A
                # submitted ID is always validated again, even if it was omitted.
                continue
        if rows and not available:
            raise HTTPException(409, '没有可操作的分组，请核对原站模式和管理 Key 权限')
        return {'groups': available, 'unavailable_count': len(rows) - len(available), 'timezone': config().timezone,
                'now': _now().isoformat(), 'native_ui': config().native_ui, 'campaigns': campaigns.list()}

    @router.get(ROOT + '/campaigns')
    async def history(binding=Depends(stamp), actor=Depends(admin)):
        check_binding(binding)
        return {'campaigns': campaigns.list()}

    @router.post(ROOT + '/campaigns/preview')
    async def preview_campaign(value: CampaignInput, request: Request, binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'group_campaign.preview', 30)
        rows = await directory(binding)
        selected = [_group(rows.get(i), i, value.platform) for i in value.group_ids]
        now = _now()
        if value.start_at is not None and not now < value.start_at <= now + timedelta(days=366):
            raise HTTPException(422, '预约时间须在未来一年内')
        start = value.start_at.astimezone(timezone.utc) if value.start_at else None
        preview = campaigns.preview(selected, value.name or f"{selected[0]['platform_name']} 限时优惠", value.reduction,
                                    start, value.duration_minutes, now, banner_template=value.banner_template,
                                    banner_text=value.banner_text, banner_theme=value.banner_theme)
        return {'token': remember('campaign', binding, preview),
                'preview': {k: v for k, v in preview.items() if not k.startswith('_')}}

    @router.post(ROOT + '/campaigns/confirm')
    async def confirm_campaign(value: Confirmation, request: Request, binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'group_campaign.confirm', 15)
        async with engine._tick_lock:
            preview = consume('campaign', binding, value.token)
            return {'campaign': await campaigns.confirm(preview, _now())}

    @router.post(ROOT + '/campaigns/{campaign_id}/stop')
    async def stop(campaign_id: str, request: Request, binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'group_campaign.stop', 30)
        async with engine._tick_lock:
            check_binding(binding)
            return {'campaign': await campaigns.stop(campaign_id, _now())}

    @router.delete(ROOT + '/campaigns/{campaign_id}')
    async def delete_campaign(campaign_id: str, request: Request, binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'group_campaign.delete', 30)
        async with engine._tick_lock:
            check_binding(binding)
            campaigns.delete(campaign_id)
            return {'ok': True}

    @router.post(ROOT + '/sync/preview')
    async def preview_sync(value: SyncInput, request: Request, binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'group_sync.preview', 30)
        rows = await directory(binding)
        source = rows.get(value.source_id)
        _group(source, value.source_id, value.platform)
        if not source['model_pricing']:
            raise HTTPException(409, '来源分组没有逐模型定价，不能用于同步')
        targets, plan = [], []
        for ident in value.group_ids:
            target = rows.get(ident)
            _group(target, ident, value.platform)
            item = {'id': ident, 'name': target['name'], 'status': 'blocked', 'message': '', 'description_change': None,
                    'added': [], 'updated': [], 'removed': [], 'changes': []}
            try:
                _, diff = _sync_plan(source, target, value)
                item.update(diff)
                item['status'] = 'ready' if diff['changes'] or diff['description_change'] else 'unchanged'
            except ValueError as exc:
                item['message'] = str(exc)
            targets.append(item)
            target_stamp = _snapshot(target) if item['status'] == 'ready' else None
            plan.append((ident, item['name'], item['status'], bool(item['removed']), target_stamp))
        token = remember('sync', binding, (value, _snapshot(source), plan))
        return {'token': token, 'source': {'id': value.source_id, 'name': source['name']}, 'targets': targets}

    @router.post(ROOT + '/sync/confirm')
    async def confirm_sync(value: SyncConfirmation, request: Request, binding=Depends(stamp), actor=Depends(admin)):
        limit(request, 'group_sync.confirm', 15)
        selection, source_stamp, plan = consume('sync', binding, value.token)
        if not value.confirm_removals and any(removes for _, _, _, removes, _ in plan):
            raise HTTPException(409, '完全一致会删除目标独有的定价，请重新预览并明确确认删除')
        results = []
        # Release the mutation lock between targets so expiry and other admin actions can run.
        for ident, name, status, _, target_stamp in plan:
            message = '无需修改' if status == 'unchanged' else '价卡不兼容，已跳过'
            if status == 'ready':
                async with engine._tick_lock:
                    check_binding(binding)
                    try:
                        status, message = await _sync_one(upstream, selection, ident, source_stamp, target_stamp)
                    except (HTTPException, ValueError):
                        status, message = 'conflict', '分组配置已变化，未写入'
                    except (UpstreamError, TimeoutError):
                        status, message = 'failed', '无法重新读取分组，未写入'
                    store.audit('group_pricing.sync', ident, 'ok' if status == 'updated' else 'error',
                                f'source={selection.source_id}, mode={selection.mode}, description={selection.include_description}, result={status}')
            results.append({'id': ident, 'name': name, 'status': status, 'message': message})
        return {'results': results}

    def notices():
        now = _now()
        return {'now': now.isoformat(), 'items': campaigns.notices(now)}

    @app.get('/_helper/api/native/campaigns')
    async def banners(request: Request, authorization: str = Header(default='')):
        if not config().native_ui:
            raise HTTPException(404, '未启用原生页面增强')
        if not authorization.startswith('Bearer ') or not authorization[7:].strip() or len(authorization) > 8199:
            raise HTTPException(401, '请先登录 sub2api')
        # Never check the upstream session for an empty strip; recheck local state
        # after authentication so an activity stopped during the wait stays hidden.
        data = notices()
        if not data['items']:
            return data
        await native_user(request, authorization)
        return notices()

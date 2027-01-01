"""Explain the upstream account's current dispatch decision, without evaluating usage rules."""

import json

from .engine import parse_time
from .upstream import UpstreamError


_WINDOWS = {'5h': '5 小时', '7d': '7 天', 'weekly': '每周', 'monthly': '每月', 'quota': '额度'}


class ProbePaused(UpstreamError):
    """Only use detail before the first request; reason is safe even after dispatch."""

    def __init__(self, reason, until=None):
        super().__init__(f'{reason}，本次未发起指纹检测。', 409)
        self.reason = reason
        self.until = until


def _temporary_reason(raw):
    # v0.2.33 stores a JSON string, sometimes containing sensitive error text.
    # Never infer a threshold from free text, usage snapshots or the configured override.
    fallback = '原站已临时停调该账号'
    if not isinstance(raw, str) or not raw or len(raw) > 4096:
        return fallback
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return fallback
    if not isinstance(payload, dict) or payload.get('source') != 'account_scheduling_threshold':
        return fallback
    percent = payload.get('threshold_percent')
    threshold = f' {percent}% ' if type(percent) is int and 1 <= percent <= 100 else ''
    window = payload.get('window')
    label = _WINDOWS.get(window) if isinstance(window, str) else None
    suffix = f'（{label}窗口）' if label else ''
    return f'账号用量已达到原站{threshold}自动停调阈值{suffix}'


def check_dispatch(account, account_id, now):
    """Only trust explicit scheduling facts. Unknown/error is not a normal pause."""
    if (not isinstance(account, dict) or type(account_id) is not int or not 0 < account_id < 2**63
            or type(account.get('id')) is not int or account['id'] != account_id
            or type(account.get('schedulable')) is not bool):
        raise UpstreamError('无法确认目标账号的调度状态，请核对原站账号权限', 409)
    status = account.get('status')
    if status in ('inactive', 'disabled'):
        raise ProbePaused('账号已停用')
    if status != 'active':
        raise UpstreamError('账号状态异常，无法确认调度状态，请在原站核对', 409)
    if not account['schedulable']:
        raise ProbePaused('账号未开启调度')
    for field, reason in (('temp_unschedulable_until', None),
                          ('overload_until', '账号处于过载保护期'),
                          ('rate_limit_reset_at', '账号处于限流冷却期')):
        if account.get(field) is not None:
            until = parse_time(account[field])
            if until is None:
                raise UpstreamError('无法确认账号调度恢复时间，请在原站核对', 409)
            if now < until:
                if reason is None:
                    reason = _temporary_reason(account.get('temp_unschedulable_reason'))
                raise ProbePaused(reason, until.isoformat())
    # Both full and lite account DTOs use Unix seconds here, unlike the cooldown timestamps.
    if 'auto_pause_on_expired' in account and type(account['auto_pause_on_expired']) is not bool:
        raise UpstreamError('无法确认账号到期自动暂停设置，请在原站核对', 409)
    if account.get('auto_pause_on_expired') is True and account.get('expires_at') is not None:
        if type(account['expires_at']) is not int:
            raise UpstreamError('无法确认账号到期时间，请在原站核对', 409)
        if account['expires_at'] <= now.timestamp():
            raise ProbePaused('账号到期自动暂停')


def dispatch_block(account, account_id, now):
    """A read-only hint, not permission to skip the live check before sending."""
    try:
        check_dispatch(account, account_id, now)
    except ProbePaused as exc:
        return {'reason': exc.reason, 'until': exc.until}
    except UpstreamError:
        return {'reason': '无法确认原站调度状态，请在原站核对', 'until': None}
    return None

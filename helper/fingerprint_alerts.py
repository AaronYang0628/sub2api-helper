"""Site-scoped outbox for verified, scheduled fingerprint isolations."""

import asyncio
from decimal import Decimal
import hashlib
import secrets
from urllib.parse import urlsplit

from .gallery_generation import _redact
from .mailer import MailDeliveryError, valid_test_recipient


HISTORY_LIMIT = 50
_REVIEW = '邮件投递结果不明，请人工核对，不会自动重发'


def _key(site):
    return 'fingerprint_alerts:' + hashlib.sha256(site.encode()).hexdigest()


def _admin(user):
    return (isinstance(user, dict) and type(user.get('id')) is int and 0 < user['id'] < 2**63
            and user.get('role') == 'admin' and user.get('status') == 'active')


def _address_id(email):
    return hashlib.sha256(email.casefold().encode()).hexdigest() if valid_test_recipient(email) else None


def _recipients(users):
    # Freeze membership, not contact details. Duplicate addresses have one delivery slot.
    slots = {}
    for user in users:
        if not _admin(user):
            continue
        address = _address_id(user.get('email'))
        if address:
            slots.setdefault(address, {'ids': [], 'status': 'queued'})['ids'].append(user['id'])
        else:
            slots[f"invalid:{user['id']}"] = {'status': 'failed', 'error': '管理员邮箱无效'}
    return slots


def _summary(event):
    if 'job_key' not in event:  # Completed events retain only the public projection.
        return event
    slots = event.get('recipients', {}).values()
    states = [slot['status'] for slot in slots]
    sent, total = states.count('sent'), len(states)
    errors = list(dict.fromkeys(slot['error'] for slot in slots if slot.get('error')))
    if 'recipients' not in event:
        status, message = 'queued', '等待通知管理员'
    elif 'queued' in states or 'sending' in states:
        status, message = 'sending', '正在通知管理员'
    elif 'needs_review' in states:
        status, message = 'needs_review', _REVIEW
    elif not total:
        status, message = 'failed', event.get('error', '未找到启用的管理员')
    elif sent == total:
        status, message = 'sent', '已通知管理员'
    else:
        status, message = 'partial' if sent else 'failed', '；'.join(errors)
    if event.get('archive_failed'):
        message += '；部分邮件未能完整归档'
    return {'status': status, 'sent': sent, 'total': total, 'message': message}


def _mail(event, stop):
    account_id = event['account_id']
    confidence = (Decimal(str(event['probability'])) * 100).normalize()
    return (f'指纹告警：账号 #{account_id} 触发隔离',
            f"账号：{event['name']}（#{account_id}）\n检测时间：{event['at']}\n"
            f"请求模型：{event['model']}\n识别模型：{event['prediction']}\n"
            f"置信度：{confidence:f}%\n隔离原因：{event['reason']}\n本次隔离的调度核对结果：{stop}\n\n"
            '请在 Helper 管理台「智商检测 → 指纹检测」核对账号和检测结果，确认安全后再手动解除隔离。')


class FingerprintAlerts:
    def __init__(self, engine, site, generation):
        self.engine = engine
        self.store = engine.store
        self.site = site
        self.generation = generation
        self.worker = None
        self._closed = False
        self._binding = site(), generation()

    def enqueue(self, account_id, account_name, result, job_key, jobs):
        """Called only on transition into isolation, under the scheduler lock."""
        site = self.site()
        key = _key(site)
        job = jobs[str(account_id)]
        if not job.get('isolated') or result.get('manual') is not False or result.get('status') != 'failed':
            return
        events = self.store.get_setting(key, {})
        previous = self.store.get_setting(job_key, {}).get(str(account_id), {})
        if previous.get('isolated'):
            # Never backfill a pre-upgrade isolation or duplicate an existing incident.
            job['alert_id'] = previous.get('alert_id')
            return
        alert_id = job['alert_id'] = secrets.token_hex(16)
        current = {item.get('alert_id') for item in jobs.values() if item.get('isolated')}
        history = [i for i, e in events.items() if i not in current and 'job_key' not in e]
        for old_id in history[:-HISTORY_LIMIT]:
            del events[old_id]

        def label(text):
            return _redact(text[:512], api_key='', host=urlsplit(site))[:150] if isinstance(text, str) else ''

        # Freeze the rule at isolation time. Do not interpolate the report's message
        # or consult a possibly updated schedule when the mail worker runs later.
        threshold = result.get('threshold', 95)
        if type(threshold) is not int or not 1 <= threshold <= 100:
            threshold = 95
        reason = '模型指纹不符' if result['model'] != result['prediction'] else f'置信度低于 {threshold}%'
        if result.get('strategy') == 'optimistic':
            rule = f'乐观策略（阈值 {threshold}%），连续 3 次异常，最后一次'
        else:
            rule = f'悲观策略（阈值 {threshold}%），首次异常'
        events[alert_id] = {
            'job_key': job_key, 'account_id': account_id, 'name': label(account_name) or '未命名账号',
            'at': result['at'], 'model': label(result['model']), 'prediction': label(result['prediction']),
            'probability': result['probability'], 'reason': f'{rule}：{reason}',
        }
        self.store.set_settings({job_key: jobs, key: events})

    def summaries(self):
        return {i: _summary(e) for i, e in self.store.get_setting(_key(self.site()), {}).items()}

    def _save(self, key, alert_id, event):
        # SMTP or a directory read may have yielded to another isolation. Merge only our event.
        events = self.store.get_setting(key, {})
        summary = _summary(event)
        done = summary['status'] not in ('queued', 'sending')
        events[alert_id] = summary if done else event
        self.store.set_setting(key, events)
        if done:
            status = 'ok' if summary['status'] == 'sent' else 'error'
            if status == 'ok' and event.get('archive_failed'):
                status = 'warning'
            self.store.audit('fingerprint.alert', event['account_id'], status,
                             f"{summary['sent']}/{summary['total']} {summary['message']}")

    def kick(self):
        if self._closed or not self.site():
            return
        binding = self.site(), self.generation()
        if binding != self._binding:
            self.invalidate()
            self._binding = binding
        if self.worker and not self.worker.done():
            if self.worker.cancelling():
                # A rebind and a new incident can arrive in the same event-loop turn.
                self.worker.add_done_callback(lambda _: self.kick())
            return
        key = _key(binding[0])
        if any('job_key' in event for event in self.store.get_setting(key, {}).values()):
            self.worker = asyncio.create_task(self._drain(binding, key))

    def _current(self, binding):
        return not self._closed and binding == self._binding == (self.site(), self.generation())

    async def _drain(self, binding, key):
        try:
            while self._current(binding):
                # This barrier applies to *each* event, even when the consumer was already
                # running at enqueue time. stop_account writes its readback under the same lock.
                async with self.engine._tick_lock:
                    if not self._current(binding):
                        return
                    events = self.store.get_setting(key, {})
                    alert_id = next((i for i, e in events.items() if 'job_key' in e), None)
                    if not alert_id:
                        return
                    event = events[alert_id]
                    job = self.store.get_setting(event['job_key'], {}).get(str(event['account_id']), {})
                    if job.get('alert_id') != alert_id or not job.get('isolated'):
                        stop = '此隔离已解除或已被新事件取代，请核对原站调度状态'
                    elif job.get('stop_unconfirmed') is False:
                        stop = '已停止新调度'
                    else:
                        stop = '已隔离，原站停调度待核对'
                await self._notify(binding, key, alert_id, event, stop)
        except Exception:
            # A storage failure must not turn an in-flight send back into an unattempted one.
            self.store.audit('fingerprint.alert', 'worker', 'error', '告警队列处理异常，请核对投递记录')

    async def _notify(self, binding, key, alert_id, event, stop):
        if 'recipients' not in event:
            try:
                event['recipients'] = _recipients(await self.engine.upstream.list_active_admins())
            except Exception:
                event.update(recipients={}, error='无法读取管理员列表，请核对原站权限')
            if not self._current(binding):
                return
        else:
            # A previous process stopped after reservation, possibly after SMTP accepted DATA.
            for slot in event['recipients'].values():
                if slot['status'] == 'sending':
                    slot.update(status='needs_review', error=_REVIEW)
        self._save(key, alert_id, event)
        subject, body = _mail(event, stop)
        for address, slot in event['recipients'].items():
            if slot['status'] != 'queued':
                continue
            for uid in slot['ids']:
                try:
                    user = await self.engine.upstream.get_user(uid)
                except Exception:
                    user = None
                if not self._current(binding):
                    return
                if _admin(user) and user['id'] == uid and _address_id(user.get('email')) == address:
                    break
            else:
                slot.update(status='failed', error='管理员身份或邮箱复核未通过')
                self._save(key, alert_id, event)
                continue
            slot['status'] = 'sending'
            self._save(key, alert_id, event)
            try:
                await self.engine.mailer.send(user['email'], subject, body)
            except MailDeliveryError as exc:
                if exc.retryable:
                    slot.update(status='failed', error='邮件未发送，请核对 SMTP 配置')
                else:
                    slot.update(status='needs_review', error=_REVIEW)
            except Exception:
                slot.update(status='needs_review', error=_REVIEW)
            else:
                if not self._current(binding):
                    return
                slot['status'] = 'sent'
                try:
                    history = self.store.record_mail(scope=binding[0], kind='fingerprint_alert', user_id=uid,
                                                     recipient=user['email'], username=user.get('username'),
                                                     subject=subject, body=body)
                    if not history['has_content']:
                        event['archive_failed'] = True
                except Exception:
                    event['archive_failed'] = True
            if not self._current(binding):
                return
            self._save(key, alert_id, event)

    def invalidate(self):
        """Changing the binding abandons unsent slots, even when reconnecting to the same URL."""
        if self.worker and not self.worker.done():
            self.worker.cancel()
        if not self._binding:
            return
        key = _key(self._binding[0])
        self._binding = None
        for alert_id, event in self.store.get_setting(key, {}).items():
            if 'job_key' not in event:
                continue
            event['error'] = '原站连接已变更，已取消未发送的告警'
            for slot in event.setdefault('recipients', {}).values():
                if slot['status'] == 'sending':
                    slot.update(status='needs_review', error=_REVIEW)
                elif slot['status'] == 'queued':
                    slot.update(status='failed', error=event['error'])
            self._save(key, alert_id, event)

    async def close(self):
        # On shutdown leave reservations intact: only never-attempted slots resume next time.
        self._closed = True
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)

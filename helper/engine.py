"""Restart-safe daily scheduling and conservative inactive-user maintenance."""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import math
from time import monotonic
from zoneinfo import ZoneInfo

from .mailer import MailNotSent, PROBLEM_TEXT


def in_window(schedule, now):
    """Opening day owns overnight hours; start included, end excluded.

    weekdays uses Python's Monday=0 convention. Friday 23:00-Saturday 09:00
    belongs to Friday even when Saturday is absent from weekdays.
    """
    if now.tzinfo is None:
        raise ValueError("A timezone-aware current time is required")
    local = now.astimezone(ZoneInfo(schedule.get("timezone", "Asia/Shanghai")))
    start = datetime.strptime(schedule["start"], "%H:%M").time()
    end = datetime.strptime(schedule["end"], "%H:%M").time()
    weekdays = set(schedule.get("weekdays", range(7)))
    clock = local.time().replace(tzinfo=None)
    if start == end:
        raise ValueError("Schedule start and end must differ")
    if start < end:
        return local.weekday() in weekdays and start <= clock < end
    if clock >= start:
        return local.weekday() in weekdays
    if clock < end:
        return (local - timedelta(days=1)).weekday() in weekdays
    return False


def parse_time(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


def eligible_user(user, rule, now):
    """Only confirmed model usage timestamps may trigger automatic maintenance.

    Null last_used_at is ambiguous upstream (never used OR usage lookup failed).
    Neither creation time nor panel-login activity safely establishes inactivity.
    """
    used = parse_time(user.get("last_used_at"))
    if user.get("status") != "active" or user.get("role") != "user" or used is None:
        return None
    days = int(rule.get("days", rule.get("inactivity_days", 30)))
    if days < 1 or used > now or now - used < timedelta(days=days):
        return None
    return used.isoformat()


def _balance_text(value):
    """Wallet balance as a two-decimal string, or empty when upstream gave no usable number.

    Upstream reports ``balance`` as a float64 in USD, separate from subscription quota.
    A missing, non-numeric or non-finite value never becomes a placeholder such as
    ``0.00``: a mail must not announce a balance nobody confirmed.
    """
    if isinstance(value, bool):
        return ""
    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        return ""
    if not math.isfinite(amount):
        return ""
    return "0.00" if amount == 0 else f"{amount:.2f}"  # also covers a negative zero


def render(template, user, rule):
    values = {
        "username": user.get("username") or user.get("email", ""),
        "email": user.get("email", ""),
        "days": str(rule.get("days", rule.get("inactivity_days", 30))),
        "last_used_at": user.get("last_used_at", ""),
        "balance": _balance_text(user.get("balance")),
    }
    for key, value in values.items():
        template = template.replace("{" + key + "}", str(value))
    return template


def reminder_mail(rule, user):
    return (render(rule.get("subject", "账号长期未使用提醒"), user, rule),
            render(rule.get("body", "您好 {username}，您的账号已超过 {days} 天未使用，请联系管理员。"), user, rule))


class Engine:
    def __init__(self, store, upstream, mailer, interval=30, *, site=None):
        from .automation import AutomationEngine
        self.store = store
        self.upstream = upstream
        self.mailer = mailer
        self.automation = AutomationEngine(store, upstream)
        self.interval = interval
        self._site = site
        self.costs = None  # injected by the app; the local cost phase needs no Upstream
        self.campaigns = None
        self.fingerprints = None
        self._rule_mail_cache = None
        self._stop = asyncio.Event()
        self._tick_lock = asyncio.Lock()
        self.status = {"running": False, "last_tick_at": None, "last_error": None}

    def _mail_scope(self):
        if self._site is not None:
            return self._site() or ""
        return getattr(self.upstream, "base_url", "") or getattr(self.upstream, "url", "") or ""

    async def mail_status(self):
        try:
            if hasattr(self.mailer, "status"):
                status = await self.mailer.status()
                ready, source, problem = status["configured"], status["source"], status["problem"]
                # Project only the public contract, never forward raw adapter fields or errors.
                if (type(ready) is not bool or source not in {None, "upstream", "legacy"}
                        or (ready and (source is None or problem is not None))
                        or (not ready and problem not in PROBLEM_TEXT)):
                    raise ValueError
            else:
                ready = bool(self.mailer.configured)  # Older injected mailers.
                problem = None if ready else "not_configured"
                source = "legacy" if ready else None
        except Exception:
            ready, source, problem = False, None, "settings_unavailable"
        return {"configured": ready, "source": source, "problem": problem, "problem_text": PROBLEM_TEXT.get(problem)}

    def invalidate_mail_status(self):
        self._rule_mail_cache = None
        if hasattr(self.mailer, "invalidate_status"):
            self.mailer.invalidate_status()

    def stop(self):
        self._stop.set()

    async def run(self):
        self.status["running"] = True
        try:
            while not self._stop.is_set():
                try:
                    await self.tick()
                except Exception as exc:
                    self.status["last_error"] = type(exc).__name__
                    self.store.audit("engine", "tick", "error", type(exc).__name__)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
                except TimeoutError:
                    pass
        finally:
            self.status["running"] = False

    async def tick(self, now=None):
        if now is not None and now.tzinfo is None:
            raise ValueError("A timezone-aware current time is required")
        async with self._tick_lock:
            fixed_time = now
            now = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
            self.status["last_error"] = None
            # Recover expiring discounts before slower account and mail work. The
            # campaign ledger is independent of the retired per-user multiplier rule.
            if self.campaigns is not None:
                try:
                    await self.campaigns.tick(now)
                    await self.campaigns.verify_notices()
                except Exception as exc:
                    self.status['last_error'] = type(exc).__name__
                    self.store.audit('group_campaign', 'tick', 'error', type(exc).__name__)
            if self.costs is not None:
                try:
                    self.costs.tick(now)
                except Exception as exc:
                    self.status['last_error'] = type(exc).__name__
                    self.store.audit('recurring_cost', 'local', 'error', type(exc).__name__)
            # Previously settled rewards expire even if the rule was disabled or deleted.
            try:
                self.automation.expire_unclaimed_rewards(now)
            except Exception as exc:
                self.status["last_error"] = type(exc).__name__
                self.store.audit("automation.reward.expire", "tick", "error", type(exc).__name__)
            # Rewards keep the tick's settlement time. The native user list's 'today'
            # is live, so a slow mail phase must not backdate a balance scan.
            accounts = None
            for phase, args in ((self._schedules, (now,)), (self._rules, (now,)), (self._automations, (now, fixed_time))):
                try:
                    snapshot = await phase(*args)
                    if phase == self._schedules:
                        accounts = snapshot
                except Exception as exc:
                    self.status["last_error"] = type(exc).__name__
                    self.store.audit(phase.__name__.strip("_"), "upstream", "error", type(exc).__name__)
            if self.fingerprints is not None:
                # Reserve one due test; the actual CLI work runs outside the mutation lock.
                self.fingerprints.tick(fixed_time or datetime.now(timezone.utc), accounts)
            self.status["last_tick_at"] = now.isoformat()
        return self.status.copy()

    async def _automations(self, now, fixed_time):
        reports = await self.automation.tick(fixed_time, settlement_time=now)
        if any(report.get("errors") for report in reports):
            self.status["last_error"] = "AutomationError: 请查看自动化规则执行记录"

    def _error(self, kind, item, now, error):
        detail = str(error) if isinstance(error, str) else type(error).__name__
        self.status["last_error"] = detail
        self.store.update(kind, item["id"], {"last_error": detail, "last_run_at": now.isoformat()})
        self.store.audit(kind, item["id"], "error", detail)

    async def _schedules(self, now):
        schedules = [s for s in self.store.list("schedules") if s.get("enabled", False)]
        isolated = self.fingerprints.holds() if self.fingerprints else {}
        if not schedules and not isolated:
            return
        accounts = {int(a["id"]): a for a in await self.upstream.list_accounts()}
        # A fingerprint stop outlives the time window and even disabling the probe. Reconcile
        # against a fresh read, including after a restart between the intent and the POST.
        for account_id, hold in isolated.items():
            await self.fingerprints.reconcile_stop(account_id, hold, accounts.get(account_id, {}).get('schedulable'))
        # API enforces one enabled schedule per account; fail closed on corrupt data.
        owners = {}
        conflicts = set()
        for schedule in schedules:
            for account_id in schedule.get("account_ids", []):
                if account_id in owners:
                    conflicts.add(account_id)
                owners[account_id] = schedule["id"]
        for schedule in schedules:
            errors = []
            try:
                desired = in_window(schedule, now)
            except Exception as exc:
                self._error("schedules", schedule, now, exc)
                continue
            for account_id in schedule.get("account_ids", []):
                if account_id in isolated:
                    continue
                try:
                    if account_id in conflicts:
                        raise ValueError("Account has conflicting schedules")
                    account = accounts.get(account_id)
                    if account is None:
                        raise ValueError("Scheduled account was not returned by upstream")
                    if type(account.get("schedulable")) is not bool:
                        raise ValueError("Upstream schedulable field is missing or invalid")
                    if account["schedulable"] != desired:
                        await self.upstream.set_schedulable(account_id, desired)
                        accounts[account_id]["schedulable"] = desired
                        self.store.audit("schedule.set_schedulable", account_id, "ok", f"schedule={schedule['id']} schedulable={desired}")
                except Exception as exc:
                    errors.append(f"account {account_id}: {type(exc).__name__}")
            if errors:
                self._error("schedules", schedule, now, "; ".join(errors))
            else:
                self.store.update("schedules", schedule["id"], {"last_run_at": now.isoformat(), "last_error": None})
        return accounts  # Reuse confirmed closures; probes still re-read before dispatch.

    async def _rules(self, now):
        rules = [r for r in self.store.list("rules") if r.get("enabled", False)]
        if not rules:
            return
        users = await self.upstream.list_users()
        pending = []
        for rule in rules:
            pairs, failures = [], []
            for user in users:
                # One unreadable row must not mute the rule for every other user.
                try:
                    activity = eligible_user(user, rule, now)
                except Exception as exc:
                    try:
                        who = user["id"]
                    except Exception:
                        who = "?"
                    failures.append(f"user {who}: {type(exc).__name__}")
                    self.store.audit("rule.user", who, "error", f"rule={rule['id']} {type(exc).__name__}")
                    continue
                if activity is not None:
                    pairs.append((user, activity))
            if pairs:
                pending.append((rule, pairs, failures))
            elif failures:
                self._error("rules", rule, now, "; ".join(failures))
            else:
                self.store.update("rules", rule["id"], {"last_run_at": now.isoformat(), "last_error": None})
        if not pending:
            return
        # Only ticks use this longer cache. Delivery always resolves fresh credentials.
        if self._rule_mail_cache is None or monotonic() >= self._rule_mail_cache[0]:
            mail = await self.mail_status()
            self._rule_mail_cache = (monotonic() + 300, mail)
        else:
            mail = self._rule_mail_cache[1]
        if not mail["configured"]:
            # Unreadable rows found for the same rule stay visible next to the mail problem.
            for rule, _, failures in pending:
                self._error("rules", rule, now, "; ".join([mail["problem_text"] or mail["problem"], *failures]))
            return
        for rule, pairs, failures in pending:
            errors = list(failures)
            for user, activity in pairs:
                try:
                    await self._maintain_user(rule, user, activity, now)
                except Exception as exc:
                    errors.append(f"user {user.get('id', '?')}: {type(exc).__name__}")
                    self.store.audit("rule.user", user.get("id", "?"), "error", f"rule={rule['id']} {type(exc).__name__}")
            if errors:
                self._error("rules", rule, now, "; ".join(errors))
            else:
                self.store.update("rules", rule["id"], {"last_run_at": now.isoformat(), "last_error": None})

    async def _maintain_user(self, rule, user, activity, now):
        user_id = int(user["id"])
        activity_hash = hashlib.sha256(activity.encode()).hexdigest()[:24]
        key = f"rule:{rule['id']}:user:{user_id}:usage:{activity_hash}"
        state = self.store.ledger_get(key) or {}
        if state.get("status") == "done":
            return
        if state.get("status") in ("sending", "needs_review"):
            # A process crash during SMTP is ambiguous, so neither resend nor disable.
            self.store.audit("rule.mail_review", user_id, "warning", f"rule={rule['id']} delivery needs manual review; no user change")
            raise RuntimeError("Prior mail delivery needs manual review")
        next_attempt = parse_time(state.get("next_attempt_at"))
        if next_attempt and now < next_attempt:
            return
        # Fresh upstream check protects against users active since the list snapshot.
        fresh = await self.upstream.get_user(user_id)
        if eligible_user(fresh, rule, now) != activity:
            return
        if not state.get("email_sent"):
            recipient = fresh.get("email", "")
            if not recipient:
                raise ValueError("User has no email address")
            subject, body = reminder_mail(rule, fresh)
            self.store.ledger_set(key, {"status": "sending", "at": now.isoformat()})
            try:
                await self.mailer.send(recipient, subject, body)
            except Exception as exc:
                retryable = getattr(exc, "retryable", False)
                self.store.ledger_set(key, {
                    "status": "mail_failed" if retryable else "needs_review",
                    "at": now.isoformat(),
                    "next_attempt_at": (now + timedelta(minutes=15)).isoformat() if retryable else None,
                    **({"reason": "configuration"} if isinstance(exc, MailNotSent) else {}),
                })
                raise
            sent_at = now.isoformat()
            state = {"status": "sent", "email_sent": True, "at": sent_at}
            self.store.ledger_set(key, state)
            self.store.record_mail(
                scope=self._mail_scope(),
                kind="idle_reminder",
                user_id=user_id,
                recipient=recipient,
                username=str(fresh.get("username") or ""),
                rule_id=rule.get("id"),
                rule_name=str(rule.get("name") or ""),
                subject=subject,
                body=body,
                at=sent_at,
            )
            self.store.audit("rule.email", user_id, "ok", f"rule={rule['id']}")
        if rule.get("disable_after_email", False):
            # Sending may take time. Re-read immediately before the destructive step.
            fresh = await self.upstream.get_user(user_id)
            if eligible_user(fresh, rule, now) != activity:
                self.store.ledger_set(key, state | {"status": "done", "disable_skipped": "usage or user status changed"})
                self.store.audit("rule.disable_skipped", user_id, "ok", f"rule={rule['id']} usage or status changed")
                return
            await self.upstream.set_user_status(user_id, "disabled")
            self.store.audit("rule.disable", user_id, "ok", f"rule={rule['id']}")
        self.store.ledger_set(key, state | {"status": "done", "finished_at": now.isoformat()})

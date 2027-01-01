"""Small row actions for the upstream admin UI.

The upstream JWT is validated by the application's ``native_admin`` dependency.
Only the server's bound management credential reaches the upstream admin API.
"""

from datetime import datetime, timezone
import math
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Path, Query, Request
from pydantic import Field, ValidationError, field_validator, model_validator

from .balance_marks import BalanceFlagDismiss, WalletDirectory, project_user
from .email_templates import builtin_templates, resolve_template, template_color
from .engine import in_window, parse_time
from .fingerprint_dispatch import dispatch_block
from .mailer import SEND_FAILED
from .schemas import Email, Input, Schedule
from .upstream import UpstreamError


MAX_SAFE_INTEGER = 2 ** 53 - 1

# ``GET /accounts/schedule-summaries`` takes repeated ``account_id`` values: positive integers that
# JavaScript still represents exactly. The cap counts the raw values, before duplicates are merged.
ScheduleSummaryBatch = Annotated[
    list[Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER)]], Query(min_length=1, max_length=100)]
UserSummaryBatch = Annotated[
    list[Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER)]], Query(min_length=1, max_length=100)]

# Everything a saved plan carries besides its name and switch; a row marker is built from these only.
SCHEDULE_WINDOW = ("account_ids", "start", "end", "timezone", "weekdays")


def _wallet_balance(value):
    """Upstream ``balance`` only when it is a plain finite number (bools are not amounts), else None."""
    if type(value) not in (int, float):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        # An integer too large for a float is not a usable amount either.
        return None


class NativeSchedule(Input):
    mode: Literal["all_day", "window", "rule"]
    name: str | None = Field(default=None, min_length=1, max_length=100)
    schedule_id: int | None = Field(default=None, gt=0)
    remove_from_schedule_id: int | None = Field(default=None, gt=0)
    start: str = "23:00"
    end: str = "09:00"
    timezone: str = "Asia/Shanghai"
    weekdays: list[int] = Field(default_factory=lambda: list(range(7)), min_length=1, max_length=7)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value):
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @field_validator("start", "end")
    @classmethod
    def valid_time(cls, value):
        return Schedule.valid_time(value)

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        return Schedule.valid_zone(value)

    @model_validator(mode="after")
    def valid_window(self):
        # Reuse the scheduler's exact weekday and overnight-window validation.
        # all_day and rule have no inline time window, so equal start/end values are harmless.
        if self.mode == "window":
            if self.schedule_id is not None or self.remove_from_schedule_id is not None:
                raise ValueError("自定义时段模式不能指定规则 ID")
            Schedule(name=self.name or "native", account_ids=[1], enabled=True,
                     start=self.start, end=self.end, timezone=self.timezone, weekdays=self.weekdays)
        elif self.mode == "rule":
            if self.schedule_id is None:
                raise ValueError("请选择要应用的时段规则")
            if self.remove_from_schedule_id is not None:
                raise ValueError("应用规则模式不能同时指定移出规则 ID")
        else:
            if self.schedule_id is not None:
                raise ValueError("全天模式不能指定应用规则 ID")
            if any(day < 0 or day > 6 for day in self.weekdays) or len(set(self.weekdays)) != len(self.weekdays):
                raise ValueError("星期取值为 0 至 6，不能重复")
        return self


def install_native_api(app, store, upstream, mailer, engine, config_provider, native_admin, limit, wallets=None):
    """Install authenticated native row actions without creating default rules."""
    prefix = "/_helper/api"

    async def account(account_id):
        matches = [row for row in await upstream.list_accounts()
                   if isinstance(row, dict) and type(row.get("id")) is int and row["id"] == account_id]
        if not matches:
            raise HTTPException(404, "账号不存在或管理员 Key 无权访问")
        if len(matches) != 1 or type(matches[0].get("schedulable")) is not bool:
            raise HTTPException(502, "上游账号状态不完整，已停止操作")
        return matches[0]

    def ownership(account_id, plans=None):
        owned, shared, conflicts = [], [], []
        # A caller judging several accounts passes one snapshot of the plans, so every account is
        # read against the same set; the editing actions keep reading the store under the tick lock.
        for plan in store.list("schedules") if plans is None else plans:
            ids = plan.get("account_ids")
            touches = isinstance(ids, list) and account_id in ids
            claims = plan.get("owner") == "native-account" and plan.get("native_account_id") == account_id
            if not touches and not claims:
                continue
            valid = (plan.get("owner") == "native-account"
                     and type(plan.get("native_account_id")) is int
                     and plan["native_account_id"] == account_id and ids == [account_id]
                     and type(ids[0]) is int)
            if valid:
                owned.append(plan)
            elif claims or (touches and plan.get("owner") == "native-account"):
                conflicts.append("账号的原生定时计划数据异常，请先在高级设置中检查")
            elif plan.get("enabled"):
                shared.append(plan)
        if len(owned) > 1:
            conflicts.append("该账号存在多个原生定时计划，请先在高级设置中检查")
        if shared and (owned or conflicts or len(shared) > 1):
            conflicts.append("该账号已由多个定时计划管理，请先在规则页中检查")
            return owned[0] if len(owned) == 1 else None, next(iter(conflicts), None), None
        if len(shared) == 1:
            plan = shared[0]
            return None, f"该账号已由定时规则「{plan.get('name') or plan['id']}」管理，请先移出或在规则页调整", plan
        return owned[0] if len(owned) == 1 else None, next(iter(conflicts), None), None

    def available_schedules(account_id, now):
        items = []
        for plan in store.list("schedules"):
            if plan.get("owner") == "native-account":
                continue
            ids = plan.get("account_ids") if isinstance(plan.get("account_ids"), list) else []
            items.append({
                "id": plan["id"],
                "name": plan.get("name") or f"规则 #{plan['id']}",
                "start": plan.get("start", "23:00"),
                "end": plan.get("end", "09:00"),
                "timezone": plan.get("timezone", config_provider().timezone),
                "weekdays": list(plan.get("weekdays", list(range(7)))),
                "account_count": len(ids),
                "enabled": bool(plan.get("enabled")),
                "includes_account": account_id in ids,
                "in_window_now": in_window(plan, now),
            })
        return items

    def describe(row, plan, conflict, shared_plan=None, now=None):
        config = config_provider()
        now = now or datetime.now(timezone.utc)
        shared_info = None
        if shared_plan:
            ids = shared_plan.get("account_ids") if isinstance(shared_plan.get("account_ids"), list) else []
            shared_info = {
                "id": shared_plan["id"],
                "name": shared_plan.get("name") or f"规则 #{shared_plan['id']}",
                "start": shared_plan.get("start", "23:00"),
                "end": shared_plan.get("end", "09:00"),
                "timezone": shared_plan.get("timezone", config.timezone),
                "weekdays": list(shared_plan.get("weekdays", list(range(7)))),
                "account_count": len(ids),
                "in_window_now": in_window(shared_plan, now),
                "other_account_count": max(0, len([i for i in ids if i != row["id"]])),
            }
        active_plan = plan or shared_plan
        return {
            "account_id": row["id"], "account_name": row.get("name", ""),
            "schedulable": row["schedulable"],
            "mode": "rule" if shared_plan else ("window" if plan and plan.get("enabled") else "all_day"),
            "managed": active_plan is not None, "read_only": bool(conflict), "conflict": conflict,
            "name": (active_plan or {}).get("name") or f"账号 #{row['id']} 定时调度",
            "start": (active_plan or {}).get("start", "23:00"), "end": (active_plan or {}).get("end", "09:00"),
            "timezone": (active_plan or {}).get("timezone", config.timezone),
            "weekdays": (active_plan or {}).get("weekdays", list(range(7))),
            "last_error": (active_plan or {}).get("last_error"),
            "shared_schedule": shared_info,
            "available_schedules": available_schedules(row["id"], now),
        }

    def summary(account_id, plan, mode):
        """One valid plan that is switched on, for the native row marker; None for anything else.

        This says such a plan exists for the account, not that the account is schedulable at this
        moment: neither the clock nor ``schedulable`` is consulted.
        """
        # Only the saved boolean counts as switched on. The scheduler acts on any truthy value, so a
        # stored "false" still toggles the account; that is corrupt data the marker cannot vouch for.
        if plan.get("enabled") is not True:
            return None
        # Only a complete plan, as the application saves it, is reported: the scheduler cannot run
        # one without its start or end, and no window is invented here for a missing field.
        if any(field not in plan for field in SCHEDULE_WINDOW):
            return None
        try:
            # Strict, so a stored True or 1.0 never passes for the account ID 1 that ownership()
            # matched by equality.
            checked = Schedule.model_validate(
                {field: plan[field] for field in SCHEDULE_WINDOW} | {"name": "summary"}, strict=True)
        except ValidationError:
            return None
        name = plan.get("name")
        return {
            "account_id": account_id, "mode": mode,
            # The name never decides whether a plan is switched on, and the browser always gets text.
            "name": name if isinstance(name, str) and name.strip() else (
                f"规则 #{plan['id']}" if mode == "rule" else f"账号 #{account_id} 定时调度"),
            "start": checked.start, "end": checked.end, "timezone": checked.timezone,
            "weekdays": list(checked.weekdays),
        }

    def fingerprint_marker(account_id, job):
        # Never project a job (or even a failure message) to the list. Isolation remains
        # visible with the plan switched off; a trial or a paused legacy plan alone does not.
        state = engine.fingerprints.state(account_id, job)
        enabled = state['enabled'] and not state['needs_reselection']
        if not (enabled or state['isolated']):
            return None
        skip = parse_time((job.get('last_skip') or {}).get('at'))
        last = parse_time((job.get('last') or {}).get('at'))
        skipped = bool(skip and (not job.get('last') or last and skip > last)
                       and enabled and not state['running'] and not state['isolated'])
        return {'enabled': enabled, 'isolated': state['isolated'], 'stop_unconfirmed': state['stop_unconfirmed'],
                'running': state['running'], 'skipped': skipped}

    async def user(user_id):
        row = await upstream.get_user(user_id)
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] != user_id:
            raise HTTPException(502, "上游用户身份响应不完整，已停止操作")
        return row

    @app.get(prefix + "/status")
    async def native_status(include_mail: bool = True, actor=Depends(native_admin)):
        # The account list needs only the default timezone; resolving mail readiness can read the
        # upstream SMTP settings, so the accounts page opts out and only the users page pays for it.
        if not include_mail:
            return {"timezone": config_provider().timezone}
        mail = await engine.mail_status()
        return {"timezone": config_provider().timezone, "mail_configured": mail["configured"],
                "mail_problem_text": mail["problem_text"]}

    @app.get(prefix + "/accounts/schedule-summaries")
    async def get_schedule_summaries(account_id: ScheduleSummaryBatch, actor=Depends(native_admin)):
        # No tick lock: this only reads and must not queue behind an engine tick that is itself
        # talking to upstream.
        probes = engine.fingerprints

        def valid_summaries(plans):
            # One local snapshot per pass, never describe() (which also reads test resources).
            jobs = probes.jobs() if probes else {}
            items = []
            for each in dict.fromkeys(account_id):
                plan, conflict, shared_plan = ownership(each, plans)
                # A lone shared rule comes back with a hint in ``conflict``; only the returned rule decides.
                # Ownership is settled for every stored plan first; the switch is checked inside summary().
                if shared_plan is not None:
                    item = summary(each, shared_plan, "rule")
                elif plan is not None and not conflict:
                    item = summary(each, plan, "window")
                else:
                    item = None
                job = jobs.get(str(each))
                if job and (marker := fingerprint_marker(each, job)):
                    item = item or {'account_id': each}
                    item['fingerprint'] = marker
                if item is not None:
                    items.append(item)
            return items

        # The local plans decide first: when nothing in this batch could ever produce a marker, no
        # account listing is paged at all. Only with candidates is visibility one current listing
        # under the bound management credential. A failure of that listing is an error, never an
        # empty answer: the caller must not treat "could not read" as "no plan".
        if not valid_summaries(store.list("schedules")):
            return {"items": []}
        visible = {row["id"] for row in await upstream.list_accounts()
                   if isinstance(row, dict) and type(row.get("id")) is int}
        # The snapshot above is stale by now; plans edited while the listing was in flight are read
        # again, so the answer matches what is saved at this point, not what the first pass saw.
        return {"items": [item for item in valid_summaries(store.list("schedules")) if item["account_id"] in visible]}

    @app.get(prefix + "/accounts/{account_id}/schedule")
    async def get_schedule(account_id: int = Path(gt=0), actor=Depends(native_admin)):
        async with engine._tick_lock:
            row = await account(account_id)
            plan, conflict, shared_plan = ownership(account_id)
            now = datetime.now(timezone.utc)
            result = describe(row, plan, conflict, shared_plan, now)
            if block := dispatch_block(row, account_id, now):
                result['dispatch_block'] = block
            if engine.fingerprints:
                summary = engine.fingerprints.describe(account_id, summary=True)
                if summary:
                    result['fingerprint'] = summary
            return result

    @app.put(prefix + "/accounts/{account_id}/schedule")
    async def put_schedule(value: NativeSchedule, account_id: int = Path(gt=0), actor=Depends(native_admin)):
        async with engine._tick_lock:
            if engine.fingerprints:
                engine.fingerprints.guard(account_id)
            row = await account(account_id)
            plan, conflict, shared_plan = ownership(account_id)
            now = datetime.now(timezone.utc)
            if value.mode == "all_day" and value.remove_from_schedule_id is not None:
                if not shared_plan or shared_plan["id"] != value.remove_from_schedule_id:
                    raise HTTPException(409, conflict or "当前账号不属于指定的定时规则，已取消操作")
                try:
                    if not row["schedulable"]:
                        await upstream.set_schedulable(account_id, True)
                    row = await account(account_id)
                    if not row["schedulable"]:
                        raise ValueError("schedulable readback differs")
                except Exception:
                    store.audit("native.schedule", account_id, "error", f"actor={actor['id']} remove-from-rule state unconfirmed")
                    raise HTTPException(502, "全天调度状态未确认，原规则未修改；请刷新检查") from None
                remaining = [i for i in shared_plan["account_ids"] if i != account_id]
                if remaining:
                    store.update("schedules", shared_plan["id"], {"account_ids": remaining})
                else:
                    store.update("schedules", shared_plan["id"], {"account_ids": [], "enabled": False})
                store.audit("native.schedule", account_id, detail=f"actor={actor['id']} mode=all_day removed_from={shared_plan['id']}")
                return describe(row, None, None, None, now)
            if conflict:
                raise HTTPException(409, conflict)
            if value.mode == "rule":
                target = store.get("schedules", value.schedule_id)
                if not target or target.get("owner") == "native-account":
                    raise HTTPException(404, "找不到所选的时段规则")
                if not target.get("enabled"):
                    raise HTTPException(409, "所选规则当前未启用，请先在规则页确认并启用该规则")
                ids = list(target.get("account_ids") or [])
                if account_id not in ids:
                    ids.append(account_id)
                    target = store.update("schedules", target["id"], {"account_ids": ids})
                if plan:
                    store.delete("schedules", plan["id"])
                    plan = None
                desired = in_window(target, now)
                try:
                    if row["schedulable"] != desired:
                        await upstream.set_schedulable(account_id, desired)
                    row = await account(account_id)
                    if row["schedulable"] != desired:
                        raise ValueError("schedulable readback differs")
                except Exception as exc:
                    store.update("schedules", target["id"], {"last_error": type(exc).__name__, "last_run_at": now.isoformat()})
                    store.audit("native.schedule", account_id, "error", f"actor={actor['id']} rule immediate reconciliation failed")
                    raise HTTPException(502, "账号已加入所选定时规则，但即时调度状态未确认；请刷新检查执行结果") from None
                target = store.update("schedules", target["id"], {"last_error": None, "last_run_at": now.isoformat()})
                store.audit("native.schedule", account_id, detail=f"actor={actor['id']} mode=rule schedule={target['id']}")
                plan, conflict, shared_plan = ownership(account_id)
                return describe(row, plan, conflict, shared_plan, now)
            if value.mode == "window":
                resolved_name = value.name or (plan or {}).get("name") or f"账号 #{account_id} 定时调度"
                data = {
                    "start": value.start, "end": value.end, "timezone": value.timezone,
                    "weekdays": list(value.weekdays), "name": resolved_name,
                    "account_ids": [account_id], "owner": "native-account",
                    "native_account_id": account_id, "enabled": True,
                }
                plan = store.update("schedules", plan["id"], data) if plan else store.create("schedules", data)
                desired = in_window(plan, now)
                try:
                    if row["schedulable"] != desired:
                        await upstream.set_schedulable(account_id, desired)
                    row = await account(account_id)
                    if row["schedulable"] != desired:
                        raise ValueError("schedulable readback differs")
                except Exception as exc:
                    store.update("schedules", plan["id"], {"last_error": type(exc).__name__, "last_run_at": now.isoformat()})
                    store.audit("native.schedule", account_id, "error", f"actor={actor['id']} immediate reconciliation failed")
                    raise HTTPException(502, "定时计划已保存，但即时调度状态未确认；请刷新检查执行结果") from None
                plan = store.update("schedules", plan["id"], {"last_error": None, "last_run_at": now.isoformat()})
            else:
                # Reading an unmanaged account never enables it. Only this explicit
                # save can enable scheduling once and relinquish our own plan.
                try:
                    if not row["schedulable"]:
                        await upstream.set_schedulable(account_id, True)
                    row = await account(account_id)
                    if not row["schedulable"]:
                        raise ValueError("schedulable readback differs")
                except Exception:
                    store.audit("native.schedule", account_id, "error", f"actor={actor['id']} all-day state unconfirmed; ownership retained")
                    raise HTTPException(502, "全天调度状态未确认，原有定时计划已保留；请刷新检查") from None
                if plan:
                    store.delete("schedules", plan["id"])
                plan = None
            store.audit("native.schedule", account_id, detail=f"actor={actor['id']} mode={value.mode}")
            return describe(row, plan, None, None, now)

    def mail_scope():
        return (getattr(config_provider(), "sub2api_url", "")
                or getattr(upstream, "base_url", "")
                or getattr(upstream, "url", "")
                or "")

    directory = wallets or WalletDirectory(upstream, lambda: mail_scope())

    @app.get(prefix + "/users/mail-summaries")
    async def get_user_mail_summaries(user_id: UserSummaryBatch, refresh: bool = False, actor=Depends(native_admin)):
        # No tick lock: read-only batch summary for visible users. Zero writes, zero audits. Visibility and the
        # live wallet check come from one shared, seconds-old user listing; ``refresh`` (one user only, right after
        # a balance form) drops it and reads that user fresh instead.
        ids = list(dict.fromkeys(user_id))
        if refresh:
            if len(ids) != 1:
                raise HTTPException(422, "refresh 仅支持单个用户")
            directory.invalidate()
            try:
                row = await upstream.get_user(ids[0])
            except UpstreamError as exc:
                if exc.status == 404:
                    return {"items": []}
                raise
            projected = project_user(row)
            if projected is None or row["id"] != ids[0]:
                return {"items": []}
            live = {ids[0]: projected}
        else:
            live = await directory.snapshot()
        requested = [uid for uid in ids if uid in live]
        if not requested:
            return {"items": []}
        summaries = store.row_states(scope=mail_scope(), user_ids=requested, wallets=live)
        items = []
        for uid in requested:
            info = summaries.get(uid)
            if info is None:
                continue
            item = {
                "user_id": uid,
                "reminded": info["reminded"],
                "kind": info["last_kind"],
                "idle_reminder": info["idle_reminder"],
                "reminder_test": info["reminder_test"],
                "at": info["last_at"],
                "count": info["count"],
                "tone": info["tone"],
                "tone_label": info["tone_label"],
                "tone_at": info["tone_at"],
                "source": info["source"],
                "has_mail": info["has_mail"],
            }
            if info["source"] == "balance":
                item["balance_expires_at"] = info["balance_expires_at"]
                item["balance_flag_id"] = info["balance_flag_id"]
            items.append(item)
        return {"items": items}

    @app.post(prefix + "/users/{user_id}/balance-flag/dismiss")
    async def dismiss_balance_flag(value: BalanceFlagDismiss, request: Request, user_id: int = Path(gt=0), actor=Depends(native_admin)):
        # Local only: no upstream write, no balance, rule, mail mark or ledger change.
        limit(request, "native.balance_flag_dismiss", 60)
        row = await user(user_id)
        async with engine._tick_lock:
            done = store.dismiss_balance_flag(scope=mail_scope(), user_id=user_id, balance_flag_id=value.balance_flag_id,
                                              wallet=project_user(row))
        if not done:
            raise HTTPException(409, "余额标记已变化或已解除，请刷新后重试")
        store.audit("native.user.balance_flag_dismiss", user_id, detail=f"actor={actor['id']}")
        return {"ok": True}

    @app.post(prefix + "/users/{user_id}/mail-marks/clear")
    async def clear_mail_marks(request: Request, user_id: int = Path(gt=0), actor=Depends(native_admin)):
        # Only the Helper's own mail marks change: no upstream write, no ledger delete, history kept.
        limit(request, "native.mail_marks_clear", 60)
        await user(user_id)
        result = store.clear_mail_marks(scope=mail_scope(), user_id=user_id)
        store.audit("native.user.mail_marks_clear", user_id,
                    detail=f"actor={actor['id']} reminded={result['reminded']} count={result['count']}")
        return {"ok": True, **result}

    @app.get(prefix + "/users/{user_id}")
    async def get_user(user_id: int = Path(gt=0), actor=Depends(native_admin)):
        row = await user(user_id)
        saved = [
            {"id": str(item["id"]), "name": item["name"], "subject": item["subject"],
             "body": item["body"], "builtin": False, "color": template_color(item.get("color"))}
            for item in store.list("email_templates")
        ]
        result = {key: row.get(key) for key in ("id", "username", "email", "status", "role", "last_used_at")}
        # The wallet balance feeds the {balance} template variable in the mail dialog. Anything that is
        # not a plain finite number is omitted, so the preview shows an empty value rather than a guess.
        balance = _wallet_balance(row.get("balance"))
        if balance is not None:
            result["balance"] = balance
        result["templates"] = saved + builtin_templates(store, mail_scope())
        return result

    @app.post(prefix + "/users/{user_id}/email")
    async def send_email(value: Email, request: Request, user_id: int = Path(gt=0), actor=Depends(native_admin)):
        limit(request, "native.email", 10)
        mail = await engine.mail_status()
        if not mail["configured"]:
            raise HTTPException(409, mail["problem_text"])
        row = await user(user_id)
        if not isinstance(row.get("email"), str) or not row["email"]:
            raise HTTPException(409, "该用户尚未设置邮箱")
        scope = mail_scope()
        tone, tone_label = resolve_template(store, value.template_id, scope)
        try:
            await mailer.send(row["email"], value.subject, value.body)
        except Exception:
            store.audit("native.user.email", user_id, "error", f"actor={actor['id']} SMTP delivery failed")
            raise HTTPException(502, SEND_FAILED) from None
        store.record_mail(
            scope=scope,
            kind="manual_native",
            user_id=user_id,
            recipient=row["email"],
            username=str(row.get("username") or ""),
            subject=value.subject,
            body=value.body,
            actor_id=actor.get("id"),
            tone=tone,
            tone_label=tone_label,
        )
        store.audit("native.user.email", user_id, detail=f"actor={actor['id']}")
        return {"ok": True}

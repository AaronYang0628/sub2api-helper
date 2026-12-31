"""Conservative, previewable monthly balance rewards.

The parent scheduler serializes this engine with configuration changes. Balance
credits deliberately use an intent-before-write ledger and never replay an
uncertain operation, even when the upstream advertises an Idempotency-Key.

Automation types that were retired (the near-expiry subscription multiplier)
are intentionally unknown to this engine: stored legacy rows stay inert, are
hidden from the console, and never execute upstream writes or deactivations.
Values a legacy rule already applied upstream are not touched either way.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from functools import cmp_to_key
import hashlib
import re
from zoneinfo import ZoneInfo

from .balance_marks import exact as _exact, money as _money
from .engine import parse_time
from .store import BALANCE_RULE_TYPE, BALANCE_USAGE_BASIS
from .upstream import UpstreamError

BALANCE_REFRESH_SECONDS = 300
ECONOMICAL_MIN_TOKENS = 1_000_000_000
CLAIM_TTL_DAYS = 7
_MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
_INELIGIBLE = "Winner is no longer an active eligible user; no replacement"
_CHOICE_TAKEN = "双料获奖仅可二选一，您已领取另一项奖励"


class ClaimError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _now(value=None):
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        raise ValueError("A timezone-aware current time is required")
    return value.astimezone(timezone.utc)


def _number(value, *, minimum=Decimal("0"), positive=False):
    if isinstance(value, bool):
        raise ValueError("Invalid numeric value")
    try:
        number = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise ValueError("Invalid numeric value") from None
    if not number.is_finite() or number < minimum or (positive and number <= 0):
        raise ValueError("Invalid numeric value")
    return number


def _id(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Invalid object ID")
    return value


def _reward_eligible(user, user_id, include_admins):
    return (isinstance(user, dict) and type(user.get("id")) is int and type(user_id) is int and user["id"] == user_id
            and user.get("status") == "active"
            and (user.get("role") == "user" or (include_admins and user.get("role") == "admin")))


def reward_amount_text(amount):
    # Keep the rule's full precision (up to six decimals) but always show cents.
    whole, _, fraction = format(_number(amount).normalize(), "f").partition(".")
    return f"{whole}.{fraction.ljust(2, '0')}"


def reward_note(month, rank, amount):
    year, number = month.split("-")
    return f"{year}年{int(number)}月 月度消耗第 {rank} 名，奖励 ${reward_amount_text(amount)}"


def rule_economical_enabled(rule):
    # A schema default is for new plans only. Never expand a stored plan's budget on upgrade.
    return rule.get("economical_enabled") is True


def unit_price_per_million(actual_cost, total_tokens) -> Decimal:
    return _number(actual_cost) * 1_000_000 / _number(total_tokens, positive=True)


def unit_price_text(actual_cost, total_tokens):
    price = unit_price_per_million(actual_cost, total_tokens)
    return f"{price:.6f}" if 0 < price < Decimal("0.0001") else f"{price:.4f}"


def pick_economical_winner(candidates):
    """Return the cheapest (Decimal cost, token count, user ID), without rounding ratios."""
    def compare(a, b):
        cost_a, tokens_a, uid_a = a
        cost_b, tokens_b, uid_b = b
        # Both products must be exact even if the inputs exceed the default 28 digits.
        with localcontext() as ctx:
            ctx.prec = max(len(cost_a.as_tuple().digits) + len(str(tokens_b)),
                           len(cost_b.as_tuple().digits) + len(str(tokens_a)))
            left, right = cost_a * tokens_b, cost_b * tokens_a
        if left != right:
            return -1 if left < right else 1
        if tokens_a != tokens_b:
            return tokens_b - tokens_a
        return uid_a - uid_b

    eligible = ((_number(cost), tokens, uid) for cost, tokens, uid in candidates
                if tokens >= ECONOMICAL_MIN_TOKENS and cost > 0)
    return min(eligible, key=cmp_to_key(compare), default=None)


def economical_reward_note(month, tokens, actual_cost, amount):
    if not _MONTH.fullmatch(month):
        raise ValueError("Invalid reward month")
    year, number = month.split("-")
    note = (f"{year}年{int(number)}月 最省用户奖励（单价 ${unit_price_text(actual_cost, tokens)}/1M），"
            f"奖励 ${reward_amount_text(amount)}")
    if len(note) > 200:
        raise ValueError("Reward note is too long")
    return note


def settlement_period(now, timezone_name="Asia/Shanghai"):
    local = _now(now).astimezone(ZoneInfo(timezone_name))
    boundary = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last = boundary.date() - timedelta(days=1)
    first = last.replace(day=1)
    return first.strftime("%Y-%m"), first.isoformat(), last.isoformat(), boundary.astimezone(timezone.utc)


class AutomationEngine:
    def __init__(self, store, upstream):
        self.store = store
        self.upstream = upstream

    def _instance(self):
        address = self._site()
        if not address:
            raise ValueError("No upstream instance is configured")
        return hashlib.sha256(address.encode()).hexdigest()[:24]

    async def tick(self, now=None, *, settlement_time=None):
        settlement_time = _now(settlement_time or now)
        results = []
        for rule in self.store.list("automations"):
            # Legacy rows of retired types (subscription_multiplier) stay inert:
            # they are neither executed nor deactivated, whatever their flags.
            if rule.get("type") not in ("monthly_rewards", BALANCE_RULE_TYPE):
                continue
            balance_rule = rule["type"] == BALANCE_RULE_TYPE
            started = _now(now) if balance_rule else settlement_time
            if balance_rule and not self._balance_due(rule, started):
                continue
            attempt = {"last_run_at": started.isoformat()}
            if balance_rule:
                # Upgrade immediately, but throttle unsuccessful attempts too.
                attempt["last_usage_basis"] = BALANCE_USAGE_BASIS
            try:
                result = await self.run(rule, now if balance_rule else settlement_time)
                errors = result.get("errors", [])
                self.store.update("automations", rule["id"], attempt | {"last_error": "; ".join(errors) or None})
                results.append(result)
            except Exception as exc:
                detail = exc.detail if not balance_rule and isinstance(exc, UpstreamError) else type(exc).__name__
                self.store.update("automations", rule["id"], attempt | {"last_error": detail})
                self.store.audit("automation.tick", rule["id"], "error", detail)
                results.append({"rule_id": rule["id"], "errors": [detail], "executed": 0})
        return results

    async def preview(self, rule, now=None):
        if rule.get("type") == "monthly_rewards":
            return await self._reward_plan(rule, _now(now))
        if rule.get("type") == BALANCE_RULE_TYPE:
            return await self._balance_scan(rule, now, persist=False)
        raise ValueError("Unsupported automation type")

    def _site(self):
        return str(getattr(self.upstream, "base_url", "") or "").strip().rstrip("/")

    def _balance_due(self, rule, now):
        if not rule.get("enabled"):
            return False
        last = parse_time(rule.get("last_run_at"))
        return (rule.get("last_usage_basis") != BALANCE_USAGE_BASIS or last is None
                or (now - last).total_seconds() >= BALANCE_REFRESH_SECONDS)

    async def _balance_scan(self, rule, now, *, persist):
        """Compare wallet balances to UsersView's total, not just its wallet component."""
        started = _now(now)
        site = self._site()
        zone = ZoneInfo(await self.upstream.server_timezone())
        day = started.astimezone(zone).date()
        wallets = {}
        for user in await self.upstream.list_users():
            if user.get("role") not in ("user", "admin") or user.get("status") not in ("active", "disabled"):
                raise UpstreamError("无法确认用户角色或状态，已停止用户标色统计")
            if user["role"] != "user" or user["status"] != "active":
                continue
            balance = _money(user.get("balance"))
            if balance is None:
                raise UpstreamError("无法确认用户余额，请核对 sub2api 用户余额读取权限")
            wallets[user["id"]] = (user, balance)

        # This aggregate includes subscriptions already and does not accept a
        # date parameter. Never join batches from opposite sides of midnight.
        totals = await self.upstream.users_today_usage(list(wallets))
        if _now(now).astimezone(zone).date() != day or self._site() != site:
            raise UpstreamError("统计期间原站或日期发生变化，请重新统计今日用量")
        flagged, cleared = [], set()
        for uid, (user, balance) in wallets.items():
            spent = totals[uid]
            if spent > 0 and spent > balance:
                flagged.append({"user_id": uid, "email": str(user.get("email") or ""),
                                "balance": _exact(balance), "spent": _exact(spent)})
            else:
                cleared.add(uid)
        report = {"type": BALANCE_RULE_TYPE, "rule_id": rule.get("id"), "actions": flagged,
                  "skipped": [], "errors": [], "truncated": False}
        if persist:
            self.store.record_balance_scan(rule_id=rule["id"], site=site, zone=zone.key, day=day.isoformat(),
                                           now=started, flagged=flagged, cleared=cleared, truncated=False)
            report["executed"] = len(flagged)
        return report

    async def run(self, rule, now=None, manual=False):
        if rule.get("type") not in ("monthly_rewards", BALANCE_RULE_TYPE):
            raise ValueError("Unsupported automation type")
        if not rule.get("enabled", False):
            return {"type": rule.get("type"), "rule_id": rule.get("id"), "actions": [], "errors": [], "executed": 0, "skipped": [{"reason": "Rule is disabled"}]}
        _id(rule.get("id"))
        if rule["type"] == BALANCE_RULE_TYPE:
            return await self._balance_scan(rule, now, persist=True)
        now = _now(now)
        _, _, _, boundary = settlement_period(now, rule.get("timezone", "Asia/Shanghai"))
        activated = parse_time(rule.get("enabled_at"))
        if not manual and (rule.get("mode", "automatic") != "automatic" or activated is None or activated > boundary):
            return {"type": rule["type"], "rule_id": rule["id"], "actions": [], "errors": [], "executed": 0, "skipped": [{"reason": "Automatic settlement requires activation before the month boundary; approval mode requires an explicit manual run"}]}
        return await self._run_rewards(rule, now)

    def _reward_key(self, month):
        return f"automation:monthly_rewards:{self._instance()}:{month}"

    async def _reward_plan(self, rule, now):
        month, start, end, boundary = settlement_period(now, rule.get("timezone", "Asia/Shanghai"))
        key = self._reward_key(month)
        snapshot = self.store.ledger_get(key)
        frozen = snapshot is not None
        if not frozen:
            rewards = rule.get("rewards", [{"rank": 1, "amount": 0}, {"rank": 2, "amount": 0}, {"rank": 3, "amount": 0}])
            amounts = {_id(item.get("rank")): _number(item.get("amount")) for item in rewards}
            if len(rewards) != 3 or set(amounts) != {1, 2, 3}:
                raise ValueError("Reward ranks must be exactly one, two and three")
            include = self.store.get_setting("modules", {}).get("ranking_admins", True) is True
            rows = await self.upstream.monthly_spending(start, end, rule.get("timezone", "Asia/Shanghai"), include_admins=include)
            if not isinstance(rows, list):
                raise ValueError("Monthly spending list is incomplete")
            eligible, seen = [], set()
            directory = None
            for row in rows:
                user_id = _id(row.get("user_id"))
                if user_id in seen:
                    raise ValueError("Monthly spending contains duplicate users")
                seen.add(user_id)
                spending = _number(row.get("actual_cost"))
                if spending <= 0:
                    continue
                if "role" in row and "status" in row:
                    user = {"id": user_id, "role": row["role"], "status": row["status"]}
                else:
                    # Older adapters return usage only. Recheck the directory
                    # once, never issue a detail read for each candidate.
                    if directory is None:
                        directory = {u["id"]: u for u in await self.upstream.list_users()}
                    user = directory.get(user_id)
                if _reward_eligible(user, user_id, include):
                    tokens = row.get("tokens", 0)
                    if type(tokens) is not int or tokens < 0:
                        raise ValueError("Invalid monthly token count")
                    eligible.append((spending, tokens, user_id))
            eligible.sort(key=lambda item: (item[0].copy_negate(), -item[1], item[2]))
            winners = []
            for rank, (spending, tokens, user_id) in enumerate(eligible[:3], 1):
                winners.append({"action": "credit_balance", "user_id": user_id, "award_id": f"rank-{rank}",
                                "award_type": "rank", "rank": rank, "amount": str(amounts[rank]), "tokens": tokens,
                                "note": reward_note(month, rank, amounts[rank]),
                                "actual_cost": str(spending), "month": month, "status": "ready" if amounts[rank] else "skipped",
                                "idempotency_key": "helper-monthly-" + hashlib.sha256(f"{key}:{user_id}".encode()).hexdigest()})
            if rule_economical_enabled(rule) and amounts[3] > 0:
                winner = pick_economical_winner(eligible)
                if winner is not None:
                    spending, tokens, user_id = winner
                    award = {"action": "credit_balance", "user_id": user_id, "award_id": "economical",
                             "award_type": "economical", "rank": None, "amount": str(amounts[3]),
                             "actual_cost": str(spending), "tokens": tokens, "unit_price": unit_price_text(spending, tokens),
                             "note": economical_reward_note(month, tokens, spending, amounts[3]),
                             "month": month, "status": "ready",
                             "idempotency_key": "helper-monthly-" + hashlib.sha256(f"{key}:economical:{user_id}".encode()).hexdigest()}
                    for other in winners:
                        if other["user_id"] == user_id and other["status"] == "ready":
                            for choice in (other, award):
                                choice.update(dual_honor=True, choice_group=f"{month}:{user_id}")
                    winners.append(award)
            snapshot = {"month": month, "start_date": start, "end_date": end, "timezone": rule.get("timezone", "Asia/Shanghai"),
                        "settlement_at": boundary.isoformat(), "rule_id": rule.get("id"), "ranking_admins": include, "actions": winners}
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("actions"), list):
            raise ValueError("Settlement snapshot is invalid")
        return {"type": "monthly_rewards", "rule_id": rule.get("id"), "month": month,
                "start_date": snapshot["start_date"], "end_date": snapshot["end_date"], "actions": [dict(a) for a in snapshot["actions"]],
                "snapshot": snapshot, "ledger_key": key, "frozen": frozen, "skipped": [], "errors": []}

    async def _run_rewards(self, rule, now):
        plan = await self._reward_plan(rule, now)
        snapshot = plan["snapshot"]
        plan["executed"] = 0
        if not plan["frozen"]:
            if not any(_number(a["amount"]) > 0 for a in snapshot["actions"]):
                plan["skipped"].append({"reason": "No positive reward is payable; no settlement snapshot was consumed"})
                return plan
            await self._settle_claims(plan, now)
        else:
            if "claim_expires_at" in snapshot:
                self.expire_unclaimed_rewards(now)
                snapshot = plan["snapshot"] = self.store.ledger_get(plan["ledger_key"])
            for award in snapshot["actions"]:
                if award["status"] in {"pending", "needs_review"}:
                    plan["errors"].append(f"Reward for user {award['user_id']} requires manual balance-history review; it will not be replayed")
            if "claim_expires_at" not in snapshot:
                await self._resume_legacy_rewards(plan, now)
        plan["actions"] = [dict(a) for a in snapshot["actions"]]
        return plan

    async def _settle_claims(self, plan, now):
        snapshot = plan["snapshot"]
        # Read all winners first. A failed lookup must not consume the month's snapshot,
        # nor can two awards for the same user see different eligibility decisions.
        eligible = {}
        for award in snapshot["actions"]:
            uid = award["user_id"]
            if award["status"] == "ready" and uid not in eligible:
                try:
                    user = await self.upstream.get_user(uid)
                except Exception as exc:
                    if isinstance(exc, UpstreamError) and exc.status == 429:
                        raise  # No intent yet. Surface Retry-After and defer settlement.
                    plan["errors"].append(f"Reward eligibility {uid}: {type(exc).__name__}")
                    return
                eligible[uid] = _reward_eligible(user, uid, snapshot.get("ranking_admins") is True)

        expires = (now + timedelta(days=CLAIM_TTL_DAYS)).isoformat()
        snapshot.update(settled_at=now.isoformat(), claim_expires_at=expires, claim_ttl_days=CLAIM_TTL_DAYS)
        for award in snapshot["actions"]:
            if award["status"] != "ready":
                continue
            if not eligible[award["user_id"]]:
                award.update(status="skipped", reason=_INELIGIBLE)
                continue
            award.update(status="unclaimed", claim_expires_at=expires)
            plan["executed"] += 1  # Settlement counts claimable awards, not transfers.
        self.store.ledger_set(plan["ledger_key"], snapshot)
        self.store.audit("automation.reward.settled", plan["month"], detail=f"unclaimed={plan['executed']}")

    async def _resume_legacy_rewards(self, plan, now):
        # Only pre-upgrade, already-frozen direct payments may finish automatically.
        snapshot = plan["snapshot"]
        for award in snapshot["actions"]:
            if award["status"] != "ready":
                continue
            try:
                user = await self.upstream.get_user(award["user_id"])
                if not _reward_eligible(user, award["user_id"], snapshot.get("ranking_admins") is True):
                    award.update(status="skipped", reason=_INELIGIBLE)
                    self.store.ledger_set(plan["ledger_key"], snapshot)
                    continue
            except Exception as exc:
                plan["errors"].append(f"Reward eligibility {award['user_id']}: {type(exc).__name__}")
                continue  # No financial intent yet; eligibility reads may be retried.
            award.update(status="pending", attempted_at=now.isoformat())
            self.store.ledger_set(plan["ledger_key"], snapshot)
            try:
                await self.upstream.add_balance(award["user_id"], float(_number(award["amount"], positive=True)),
                                                award["idempotency_key"], note=award.get("note"))
            except Exception as exc:
                # Even an HTTP error may follow a committed upstream increment.
                award.update(status="needs_review", error=type(exc).__name__)
                self.store.ledger_set(plan["ledger_key"], snapshot)
                self.store.audit("automation.reward", award["user_id"], "error", f"month={plan['month']} outcome requires review; no automatic retry")
                plan["errors"].append(f"Reward for user {award['user_id']} requires manual balance-history review")
                continue
            award.update(status="done", completed_at=now.isoformat())
            self.store.ledger_set(plan["ledger_key"], snapshot)
            self.store.audit("automation.reward", award["user_id"], detail=f"month={plan['month']} rank={award['rank']} amount={award['amount']}")
            plan["executed"] += 1

    def _reward_snapshots(self):
        if not self._site():
            return {}
        return self.store.ledger_list(self._reward_key(""))

    def expire_unclaimed_rewards(self, now=None) -> int:
        now = _now(now)
        count = 0
        for key, snapshot in self._reward_snapshots().items():
            expires = parse_time(snapshot.get("claim_expires_at"))
            if expires is None or now < expires:
                continue
            expired = [a for a in snapshot.get("actions", []) if a.get("status") == "unclaimed"]
            if not expired:
                continue
            for award in expired:
                award.update(status="expired", expired_at=now.isoformat())
            self.store.ledger_set(key, snapshot)
            count += len(expired)
            for award in expired:
                self.store.audit("automation.reward.expired", str(award["user_id"]),
                                 detail=f"month={snapshot['month']} award={award['award_id']}")
        return count

    def pending_claims_for_user(self, user_id: int, now=None) -> list[dict]:
        """Owner-only projection. Like claims and ticks, run under the scheduler lock."""
        self.expire_unclaimed_rewards(now)
        claims = []
        for snapshot in self._reward_snapshots().values():
            if parse_time(snapshot.get("claim_expires_at")) is None:
                continue
            for award in snapshot.get("actions", []):
                if award.get("user_id") != user_id or award.get("status") != "unclaimed":
                    continue
                claims.append({"month": snapshot["month"], "award_id": award["award_id"],
                               "award_type": award["award_type"], "rank": award.get("rank"),
                               "amount": reward_amount_text(award["amount"]), "actual_cost": award.get("actual_cost"),
                               "tokens": award.get("tokens"), "unit_price": award.get("unit_price"),
                               "dual_honor": bool(award.get("dual_honor")),
                               "choice_group": f"month:{snapshot['month']}" if award.get("choice_group") else None,
                               "settled_at": snapshot.get("settled_at"), "claim_expires_at": snapshot["claim_expires_at"],
                               "note": award.get("note")})
        return sorted(claims, key=lambda a: (a["month"], -(a["rank"] or 4)), reverse=True)

    async def claim_reward(self, user_id: int, month: str, award_id: str, now=None) -> dict:
        """The caller must hold Engine._tick_lock across the eligibility and credit requests."""
        now = _now(now)
        self.expire_unclaimed_rewards(now)
        if not isinstance(month, str) or not _MONTH.fullmatch(month):
            raise ClaimError(422, "月份格式应为 YYYY-MM")
        if not self._site():
            raise ClaimError(404, "未找到可领取的奖励记录")
        key = self._reward_key(month)
        snapshot = self.store.ledger_get(key) or {}
        actions = snapshot.get("actions", [])
        target = next((a for a in actions if a.get("award_id") == award_id and a.get("user_id") == user_id), None)
        if target is None:
            raise ClaimError(404, "未找到可领取的奖励记录")
        status = target.get("status")
        if status == "expired":
            raise ClaimError(410, "该月度奖励已超过 7 天领取期限并失效")
        if status == "done":
            raise ClaimError(409, "该奖励已领取，无需重复操作")
        if status == "forfeited":
            raise ClaimError(409, _CHOICE_TAKEN)
        if status in {"pending", "needs_review"}:
            raise ClaimError(409, "该奖励正在核对中，请勿重复领取")
        if status != "unclaimed" or parse_time(snapshot.get("claim_expires_at")) is None:
            raise ClaimError(409, "该奖励当前不可领取")

        group = target.get("choice_group")
        siblings = [a for a in actions if group and a.get("choice_group") == group and a is not target]
        if any(a.get("status") in {"pending", "done", "needs_review"} for a in siblings):
            raise ClaimError(409, _CHOICE_TAKEN)
        try:
            user = await self.upstream.get_user(user_id)
        except Exception:
            raise ClaimError(502, "暂时无法核实领奖资格，请稍后重试") from None
        if not _reward_eligible(user, user_id, snapshot.get("ranking_admins") is True):
            for award in (target, *siblings):
                if award.get("status") == "unclaimed":
                    award.update(status="skipped", reason=_INELIGIBLE)
            self.store.ledger_set(key, snapshot)
            raise ClaimError(403, "当前账号已不满足领奖资格")

        # A single durable intent also closes the other choice. Even a cancellation
        # or an ambiguous upstream failure must leave both awards non-replayable.
        target.update(status="pending", attempted_at=now.isoformat())
        forfeited = None
        for sibling in siblings:
            if sibling.get("status") == "unclaimed":
                sibling.update(status="forfeited", forfeited_at=now.isoformat(), reason="双料获奖二选一，用户已选择领取另一项奖励")
                forfeited = sibling["award_id"]
        self.store.ledger_set(key, snapshot)
        detail = f"month={month} award={award_id} amount={target['amount']}"
        try:
            await self.upstream.add_balance(user_id, float(_number(target["amount"], positive=True)),
                                            target["idempotency_key"], note=target.get("note"))
        except Exception as exc:
            target.update(status="needs_review", error=type(exc).__name__)
            self.store.ledger_set(key, snapshot)
            self.store.audit("automation.reward.claim", str(user_id), "error", detail + " outcome requires review")
            raise ClaimError(502, "奖励入账结果不确定，已转为待人工核对，请勿重复点击") from None
        target.update(status="done", claimed_at=now.isoformat(), completed_at=now.isoformat())
        self.store.ledger_set(key, snapshot)
        self.store.audit("automation.reward.claim", str(user_id), detail=detail)
        return {"ok": True, "month": month, "award_id": award_id, "award_type": target["award_type"],
                "rank": target.get("rank"), "amount": reward_amount_text(target["amount"]),
                "claimed_at": target["claimed_at"], "dual_honor": bool(target.get("dual_honor")),
                "forfeited_award_id": forfeited}

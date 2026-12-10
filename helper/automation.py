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
from decimal import Decimal, InvalidOperation
import hashlib
from zoneinfo import ZoneInfo

from .engine import parse_time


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
        address = getattr(self.upstream, "base_url", "").rstrip("/")
        if not address:
            raise ValueError("No upstream instance is configured")
        return hashlib.sha256(address.encode()).hexdigest()[:24]

    async def tick(self, now=None):
        now = _now(now)
        results = []
        for rule in self.store.list("automations"):
            # Legacy rows of retired types (subscription_multiplier) stay inert:
            # they are neither executed nor deactivated, whatever their flags.
            if rule.get("type") != "monthly_rewards":
                continue
            try:
                result = await self.run(rule, now)
                errors = result.get("errors", [])
                self.store.update("automations", rule["id"], {"last_run_at": now.isoformat(), "last_error": "; ".join(errors) or None})
                results.append(result)
            except Exception as exc:
                detail = type(exc).__name__
                self.store.update("automations", rule["id"], {"last_run_at": now.isoformat(), "last_error": detail})
                self.store.audit("automation.tick", rule["id"], "error", detail)
                results.append({"rule_id": rule["id"], "errors": [detail], "executed": 0})
        return results

    async def preview(self, rule, now=None):
        now = _now(now)
        if rule.get("type") == "monthly_rewards":
            return await self._reward_plan(rule, now)
        raise ValueError("Unsupported automation type")

    async def run(self, rule, now=None, manual=False):
        now = _now(now)
        if rule.get("type") != "monthly_rewards":
            raise ValueError("Unsupported automation type")
        if not rule.get("enabled", False):
            return {"type": rule.get("type"), "rule_id": rule.get("id"), "actions": [], "errors": [], "executed": 0, "skipped": [{"reason": "Rule is disabled"}]}
        _id(rule.get("id"))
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
        if snapshot is None:
            rewards = rule.get("rewards", [{"rank": 1, "amount": 0}, {"rank": 2, "amount": 0}, {"rank": 3, "amount": 0}])
            amounts = {_id(item.get("rank")): _number(item.get("amount")) for item in rewards}
            if len(rewards) != 3 or set(amounts) != {1, 2, 3}:
                raise ValueError("Reward ranks must be exactly one, two and three")
            include = self.store.get_setting("modules", {}).get("ranking_admins", True) is True
            rows = await self.upstream.monthly_spending(start, end, rule.get("timezone", "Asia/Shanghai"), include_admins=include)
            if not isinstance(rows, list):
                raise ValueError("Monthly spending list is incomplete")
            eligible, seen = [], set()
            for row in rows:
                user_id = _id(row.get("user_id"))
                if user_id in seen:
                    raise ValueError("Monthly spending contains duplicate users")
                seen.add(user_id)
                spending = _number(row.get("actual_cost"))
                if spending <= 0:
                    continue
                user = await self.upstream.get_user(user_id)
                if _reward_eligible(user, user_id, include):
                    eligible.append((spending, _number(row.get("tokens", 0)), user_id))
            eligible.sort(key=lambda item: (-item[0], -item[1], item[2]))
            winners = []
            for rank, (spending, _, user_id) in enumerate(eligible[:3], 1):
                winners.append({"action": "credit_balance", "user_id": user_id, "rank": rank, "amount": str(amounts[rank]),
                                "note": reward_note(month, rank, amounts[rank]),
                                "actual_cost": str(spending), "month": month, "status": "ready" if amounts[rank] else "skipped",
                                "idempotency_key": "helper-monthly-" + hashlib.sha256(f"{key}:{user_id}".encode()).hexdigest()})
            snapshot = {"month": month, "start_date": start, "end_date": end, "timezone": rule.get("timezone", "Asia/Shanghai"),
                        "settlement_at": boundary.isoformat(), "rule_id": rule.get("id"), "ranking_admins": include, "actions": winners}
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("actions"), list):
            raise ValueError("Settlement snapshot is invalid")
        return {"type": "monthly_rewards", "rule_id": rule.get("id"), "month": month,
                "start_date": snapshot["start_date"], "end_date": snapshot["end_date"], "actions": [dict(a) for a in snapshot["actions"]],
                "snapshot": snapshot, "ledger_key": key, "frozen": self.store.ledger_get(key) is not None, "skipped": [], "errors": []}

    async def _run_rewards(self, rule, now):
        plan = await self._reward_plan(rule, now)
        snapshot = plan["snapshot"]
        if not plan["frozen"] and not any(_number(a["amount"]) > 0 for a in snapshot["actions"]):
            plan["executed"] = 0
            plan["skipped"].append({"reason": "No positive reward is payable; no settlement snapshot was consumed"})
            return plan
        # The winners and amounts become immutable before the first financial call.
        if not plan["frozen"]:
            self.store.ledger_set(plan["ledger_key"], snapshot)
        plan["executed"] = 0
        for index, award in enumerate(snapshot["actions"]):
            if award["status"] in {"done", "skipped"}:
                continue
            if award["status"] in {"pending", "needs_review"}:
                plan["errors"].append(f"Reward for user {award['user_id']} requires manual balance-history review; it will not be replayed")
                continue
            try:
                user = await self.upstream.get_user(award["user_id"])
                if not _reward_eligible(user, award["user_id"], snapshot.get("ranking_admins") is True):
                    award.update(status="skipped", reason="Winner is no longer an active eligible user; no replacement")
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
        plan["actions"] = [dict(a) for a in snapshot["actions"]]
        return plan

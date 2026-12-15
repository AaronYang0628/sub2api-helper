"""Backend pieces of the balance-below-usage row colour that are not tied to one route.

Everything here is read-only towards the upstream: a short-lived projection of the user list
(role, status, wallet balance) shared by concurrent batched reads, plus the body model of the
"dismiss this balance mark" action. No colour and no amount ever comes from a browser.
"""

import asyncio
from decimal import Decimal, InvalidOperation
import hashlib
import time

from pydantic import Field

from .schemas import Input

DIRECTORY_TTL_SECONDS = 5.0


class BalanceFlagDismiss(Input):
    balance_flag_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


def money(value):
    """A wallet amount as Decimal, None when upstream did not send a plain finite number."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def exact(number):
    """Full-precision text of an amount; rounding is for display only."""
    number = Decimal(number)
    return "0" if number == 0 else format(number.normalize(), "f")


def project_user(row):
    """The few fields the live balance check needs; None when the row has no usable id."""
    if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0:
        return None
    return {"role": row.get("role"), "status": row.get("status"), "balance": money(row.get("balance"))}


def project_users(rows):
    result = {}
    for row in rows if isinstance(rows, list) else []:
        projected = project_user(row)
        if projected is not None:
            result[row["id"]] = projected
    return result


class WalletDirectory:
    """Single-flight, seconds-long snapshot of the user list keyed on site and binding.

    No identity is cached here (callers authenticate every request); ``invalidate`` drops the
    snapshot and detaches any read in flight so the next reader starts from a fresh listing.
    """

    def __init__(self, upstream, site=None, *, ttl=DIRECTORY_TTL_SECONDS, clock=time.monotonic):
        self.upstream = upstream
        self._site = site
        self.ttl = ttl
        self._clock = clock
        self._epoch = 0
        self._cached = None
        self._flight = None

    def _key(self):
        site = self._site() if callable(self._site) else getattr(self.upstream, "base_url", "")
        secret = str(getattr(self.upstream, "admin_key", "") or "")
        return str(site or ""), hashlib.sha256(secret.encode()).hexdigest()[:16]

    def invalidate(self):
        self._epoch += 1
        self._cached = None
        self._flight = None

    async def snapshot(self):
        key, loop = self._key(), asyncio.get_running_loop()
        cached = self._cached
        if cached and cached[0] == key and self._clock() - cached[1] < self.ttl:
            return cached[2]
        flight = self._flight
        if flight and flight[0] == key and flight[1] == self._epoch and flight[2].get_loop() is loop:
            return await asyncio.shield(flight[2])
        task = loop.create_task(self._load(key, self._epoch))
        task.add_done_callback(lambda done: done.cancelled() or done.exception())
        self._flight = (key, self._epoch, task)
        return await asyncio.shield(task)

    async def _load(self, key, epoch):
        try:
            data = project_users(await self.upstream.list_users())
            if key == self._key() and epoch == self._epoch:
                self._cached = (key, self._clock(), data)
            return data
        finally:
            if self._flight and self._flight[2] is asyncio.current_task():
                self._flight = None

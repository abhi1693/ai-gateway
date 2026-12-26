"""Quota decisions use server observations only. No prompts or credentials are stored."""

import asyncio
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from api import console
from concurrency.async_work import decode, file_io
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

import catalog

if TYPE_CHECKING:
    from identity.token_policy import Meter
    from observability.connection_usage import Quota
    from providers.transport import FactMap
    from storage.database import ResetLedger

CONSUME = "account/rateLimitResetCredit/consume"
READ = "account/rateLimits/read"


@dataclass(frozen=True)
class Limits:
    exhausted: bool
    reset: int | None = None
    credits: int = 0

    @classmethod
    def parse(cls, result: dict[str, Any]) -> "Limits":
        bucket = (result.get("rateLimitsByLimitId") or {}).get("codex") or result[
            "rateLimits"
        ]
        windows = [
            bucket[k] for k in ("primary", "secondary") if bucket.get(k) is not None
        ]
        if not windows or any(
            type(w.get("usedPercent")) is not int or w["usedPercent"] < 0
            for w in windows
        ):
            raise ValueError("Missing usage")
        blocked = [w.get("resetsAt") for w in windows if w["usedPercent"] >= 100]
        if not blocked and bucket.get("rateLimitReachedType"):
            raise ValueError("Unknown limit")
        count = (result.get("rateLimitResetCredits") or {}).get("availableCount")
        return cls(
            bool(blocked),
            min(blocked) if blocked and all(type(t) is int for t in blocked) else None,
            count if type(count) is int else 0,
        )


def quota_delay(caps: dict[str, int], report: dict[str, Any] | None) -> int | None:
    """Seconds until all capped windows permit a turn. Unknown usage fails closed."""
    if not caps:
        return None
    now = int(time.time())
    if (
        not report
        or report.get("source") != "subscription"
        or now - report["checked_at"] > 30
    ):
        return 20
    missing = set(caps)
    delay = 0
    for window in report["windows"]:
        key = str(window.get("minutes"))
        wait = _window_delay(window, caps.get(key, 100), now)
        if wait is None:
            if key in caps:
                delay = max(delay, 20)
            continue
        missing.discard(key)
        delay = max(delay, wait)
    if missing or report.get("ordinary_usage_allowed") is False:
        delay = max(delay, 20)
    return delay or None


def _window_delay(window: dict[str, Any], cap: int, now: int) -> int | None:
    """Return None for unknown usage, zero for capacity or a positive wait."""
    used = window.get("used_percent")
    reset = window.get("resets_at")
    if used is None or (reset is not None and reset <= now):
        return None
    if used >= cap:
        return reset - now if reset else 20
    return 0


class ModelMissing(Exception):
    pass


@dataclass(eq=False)
class Account:
    name: str
    url: str
    api: bool = False
    home: Path | None = None
    active: int = 0
    last: float = 0
    limits: Limits | None = None
    checked: float = 0

    refresh_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    usage_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    usage_until: float = 0
    usage_report: "Quota | None" = None
    cache: catalog.Cache = field(default_factory=catalog.Cache)

    efforts: dict[str, tuple[str, ...]] = field(default_factory=dict)

    input_modes: dict[str, tuple[str, ...]] = field(default_factory=dict)

    async def load_catalog(self) -> catalog.Listing:
        facts: FactMap = {}
        models = await catalog.codex_models(self, facts)
        self.input_modes = {
            name: tuple(
                mode for mode in ("text", "image") if facts[name].get("input_" + mode)
            )
            for name in facts
            if "input_image" in facts[name]
        }
        self.efforts = {
            m: tuple(levels)
            for m, info in facts.items()
            if isinstance(levels := info.get("reasoning_efforts"), list)
        }
        return models

    async def visible_models(self, *, model: str | None = None) -> set[str] | None:
        return await self.cache.get(self.load_catalog, model=model)

    async def supports(self, model: str) -> bool | None:
        models = await self.visible_models(model=model)
        return model in models if models is not None else None

    def budget_id(self) -> str | None:
        # Bind the budget to the signed-in subscription even if it has multiple aliases.
        if self.api or self.home is None:
            return None
        try:
            identity = json.loads((self.home / "auth.json").read_bytes())["tokens"][
                "account_id"
            ]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not isinstance(identity, str) or not identity.strip():
            return None
        return hashlib.sha256(identity.encode()).hexdigest()

    async def rpc(
        self, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        async with (
            asyncio.timeout(8),
            connect(self.url, proxy=None, close_timeout=1) as ws,
        ):

            async def call(i: int, name: str, data: dict[str, Any] | None) -> object:
                await ws.send(json.dumps({"id": i, "method": name, "params": data}))
                async for frame in ws:
                    msg = await decode(frame)
                    if msg.get("id") == i and "method" not in msg:
                        return msg["result"]
                raise OSError("Connection closed")

            await call(
                1,
                "initialize",
                {"clientInfo": {"name": "codex-router", "version": "1"}},
            )
            await ws.send('{"method":"initialized","params":{}}')
            result = await call(2, method, params)
            if not isinstance(result, dict):
                raise OSError("Expected an object from the worker")
            return result

    async def budget_delay(self, caps: dict[str, int]) -> int | None:
        await self.refresh()
        if not self.limits or not self.usage_report:
            return 20
        return quota_delay(caps, self.usage_report.model_dump())

    async def refresh(self, force: bool = False) -> None:
        async with self.refresh_lock:
            if (
                not force
                and self.checked
                and time.monotonic() - self.checked < (20 if self.limits else 2)
            ):
                return
            with console.phase("quota_refresh"):
                await self._refresh()

    async def _refresh(self) -> None:
        try:
            if self.api:
                result = await self.rpc("account/read", {"refreshToken": False})
                self.limits = (
                    Limits(False)
                    if (result.get("account") or {}).get("type") == "apiKey"
                    else None
                )
            else:
                from observability.connection_usage import (
                    cache_quota,
                    subscription_quota,
                )

                result = await self.rpc(READ)
                self.limits = Limits.parse(result)
                cache_quota(self, subscription_quota(result))
        except (
            OSError,
            WebSocketException,
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
        ):
            self.limits = None
            self.usage_report = None
        self.checked = time.monotonic()


def matches(name: str, pin: str | frozenset[str] | None) -> bool:
    if isinstance(pin, frozenset):
        return name in pin
    return pin is None or name == pin


class Pool:
    def __init__(
        self, accounts: list[Account], ledger: "ResetLedger", auto_reset: bool
    ) -> None:
        self.accounts: list[Account] = accounts
        self.reset_lock = asyncio.Lock()
        self.ledger = ledger
        self.auto_reset = auto_reset

    def configure_catalog(self, minutes: int) -> None:
        # Subscription workers survive workspace router rebuilds.
        for account in self.accounts:
            if account.cache.minutes != minutes:
                account.cache = catalog.Cache(minutes)

    def _eligible(self, pin: str | frozenset[str] | None) -> list[Account]:
        return [account for account in self.accounts if matches(account.name, pin)]

    def can_reset(self, eligible: list[Account]) -> bool:
        now = time.time()
        return (
            self.auto_reset
            and bool(eligible)
            and all(
                not a.api
                and a.limits
                and a.limits.exhausted
                and (a.limits.reset or 0) > now + 3600
                for a in eligible
            )
        )

    async def candidates(self, eligible: list[Account]) -> dict[Account, str]:
        if not self.can_reset(eligible):
            return {}
        recent, identities = await asyncio.gather(
            self.ledger.recent(),
            asyncio.gather(*(file_io(a.budget_id) for a in eligible)),
        )
        if not self.can_reset(eligible):
            return {}
        return {
            a: identity
            for a, identity in zip(eligible, identities, strict=True)
            if a.limits
            and a.limits.credits >= 2
            and identity
            and identity not in recent
        }

    async def visible_models(
        self, pin: str | frozenset[str] | None, *, model: str | None = None
    ) -> set[str] | None:
        catalogs = await asyncio.gather(
            *(a.visible_models(model=model) for a in self._eligible(pin))
        )
        available = [models for models in catalogs if models is not None]
        return set().union(*available) if available else None

    async def budget_delay(self, name: str, caps: dict[str, int]) -> int | None:
        account = next((a for a in self.accounts if a.name == name), None)
        return await account.budget_delay(caps) if account else 20

    async def acquire_direct(
        self, pin: str | frozenset[str] | None, model: str
    ) -> Account | None:
        # One named subscription has no alternatives to rank. Codex enforces
        # its own quota. Keep API identity checks and reset decisions intact.
        if self.auto_reset or not isinstance(pin, str):
            return await self.acquire(pin, model)
        account = next((a for a in self.accounts if a.name == pin), None)
        if account is None:
            return None
        if account.api or (account.limits and account.limits.exhausted):
            return await self.acquire(pin, model)
        supported = await account.supports(model)
        if supported is False:
            raise ModelMissing
        if not supported or account not in self.accounts:
            return None
        return self._reserve(account)

    async def acquire(
        self, pin: str | frozenset[str] | None, model: str | None = None
    ) -> Account | None:
        with console.phase("pool_selection"):
            return await self._acquire(pin, model)

    async def _acquire(
        self, pin: str | frozenset[str] | None, model: str | None
    ) -> Account | None:
        eligible = self._eligible(pin)
        if model is not None:
            supported = await asyncio.gather(*(a.supports(model) for a in eligible))
            if not any(supported):
                if None in supported:
                    return None
                raise ModelMissing
            eligible = [a for a, ok in zip(eligible, supported, strict=True) if ok]
        # Each account coalesces its own refresh. No pool-wide lock spans I/O.
        await asyncio.gather(*(a.refresh() for a in eligible))
        resettable = await self.candidates(eligible)
        # Recheck membership after I/O and reserve without suspending.
        current = set(self._eligible(pin))

        def priority(account: Account) -> tuple[bool, bool, int, float]:
            assert account.limits is not None
            exhausted = account.limits.exhausted
            return (
                exhausted,
                exhausted and account not in resettable,
                account.active,
                account.last,
            )

        account = min(
            (a for a in eligible if a in current and a.limits is not None),
            key=priority,
            default=None,
        )
        if account is None:
            return None
        return self._reserve(account)

    @staticmethod
    def _reserve(account: Account) -> Account:
        account.active += 1
        account.last = time.monotonic()
        return account

    async def before_turn(
        self,
        account: Account,
        pin: str | frozenset[str] | None,
        *,
        meter: "Meter | None" = None,
    ) -> None:
        if account.api or not self.auto_reset:
            return
        await account.refresh()
        if not account.limits or not account.limits.exhausted:
            return
        # Only credit decisions must be serialized. Healthy accounts never
        # queue behind a credit consumption or a forced quota refresh.
        async with self.reset_lock:
            key = await self._reserve_reset(account, pin, meter)
            if key:
                await self._consume_reset(account, key)

    async def _reserve_reset(
        self, account: Account, pin: str | frozenset[str] | None, meter: "Meter | None"
    ) -> str | None:
        eligible = self._eligible(pin)
        await asyncio.gather(*(a.refresh(True) for a in eligible))
        candidates = await self.candidates(eligible)
        identity = candidates.get(account)
        if (
            not identity
            or await file_io(account.budget_id) != identity
            or not self.can_reset(eligible)
            or account.limits is None
            or account.limits.credits < 2
            or eligible != self._eligible(pin)
        ):
            console.signal("reset", "gate_denied")
            return None
        # Commit before the RPC. An ambiguous timeout consumes the day's budget.
        key = str(uuid.uuid4())
        reset_at = min(
            a.limits.reset for a in eligible if a.limits and a.limits.reset is not None
        )
        if not await self.ledger.reserve(identity, key, meter=meter, reset_at=reset_at):
            console.signal("reset", "reservation_denied")
            return None
        return key

    async def _consume_reset(self, account: Account, key: str) -> None:
        outcome = "unknown"
        try:
            reply = await account.rpc(CONSUME, {"idempotencyKey": key})
            if reply.get("outcome") in (
                "reset",
                "alreadyRedeemed",
                "noCredit",
                "nothingToReset",
            ):
                outcome = reply["outcome"]
        except (OSError, WebSocketException, ValueError, KeyError, AttributeError):
            pass
        await self.ledger.finish(key, outcome)
        console.signal("reset", outcome)
        logging.getLogger(__name__).info("Earned reset outcome %s", outcome)
        await account.refresh(True)

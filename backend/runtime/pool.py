"""Quota decisions use server observations only. No prompts or credentials are stored."""

import asyncio
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import console
from async_work import decode, file_io
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

import catalog

CONSUME = "account/rateLimitResetCredit/consume"
READ = "account/rateLimits/read"


@dataclass(frozen=True)
class Limits:
    exhausted: bool
    reset: int | None = None
    credits: int = 0

    @classmethod
    def parse(cls, result):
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
    usage_report: object | None = None
    cache: catalog.Cache = field(default_factory=catalog.Cache)

    efforts: dict[str, tuple[str, ...]] = field(default_factory=dict)

    input_modes: dict[str, tuple[str, ...]] = field(default_factory=dict)

    async def load_catalog(self):
        facts = {}
        models = await catalog.codex_models(self, facts)
        self.input_modes = {
            name: tuple(
                mode for mode in ("text", "image") if facts[name].get("input_" + mode)
            )
            for name in facts
            if "input_image" in facts[name]
        }
        self.efforts = {
            m: tuple(info["reasoning_efforts"])
            for m, info in facts.items()
            if "reasoning_efforts" in info
        }
        return models

    async def visible_models(self):
        return await self.cache.get(self.load_catalog)

    async def supports(self, model):
        models = await self.visible_models()
        return model in models if models is not None else None

    def budget_id(self):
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

    async def rpc(self, method, params=None):
        async with (
            asyncio.timeout(8),
            connect(self.url, proxy=None, close_timeout=1) as ws,
        ):

            async def call(i, name, data):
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
            return await call(2, method, params)

    async def refresh(self, force=False):
        async with self.refresh_lock:
            if (
                not force
                and self.checked
                and time.monotonic() - self.checked < (20 if self.limits else 2)
            ):
                return
            with console.phase("quota_refresh"):
                await self._refresh()

    async def _refresh(self):
        try:
            if self.api:
                result = await self.rpc("account/read", {"refreshToken": False})
                self.limits = (
                    Limits(False)
                    if (result.get("account") or {}).get("type") == "apiKey"
                    else None
                )
            else:
                from connection_usage import cache_quota, subscription_quota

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
        self.checked = time.monotonic()


def matches(name, pin):
    if isinstance(pin, frozenset):
        return name in pin
    return pin is None or name == pin


class Pool:
    def __init__(self, accounts, ledger, auto_reset):
        self.accounts = accounts
        self.reset_lock = asyncio.Lock()
        self.ledger = ledger
        self.auto_reset = auto_reset

    def can_reset(self, eligible):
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

    async def candidates(self, eligible):
        if not self.can_reset(eligible):
            return {}
        recent, *identities = await asyncio.gather(
            self.ledger.recent(),
            *(file_io(a.budget_id) for a in eligible),
        )
        if not self.can_reset(eligible):
            return {}
        return {
            a: identity
            for a, identity in zip(eligible, identities)
            if a.limits.credits >= 2 and identity and identity not in recent
        }

    async def visible_models(self, pin):
        catalogs = await asyncio.gather(
            *(a.visible_models() for a in self.accounts if matches(a.name, pin))
        )
        available = [models for models in catalogs if models is not None]
        return set().union(*available) if available else None

    async def acquire(self, pin, model=None):
        with console.phase("pool_selection"):
            return await self._acquire(pin, model)

    async def _acquire(self, pin, model):
        eligible = [a for a in self.accounts if matches(a.name, pin)]
        if model is not None:
            supported = await asyncio.gather(*(a.supports(model) for a in eligible))
            if not any(supported):
                if None in supported:
                    return None
                raise ModelMissing
            eligible = [a for a, ok in zip(eligible, supported) if ok]
        # Each account coalesces its own refresh. No pool-wide lock spans I/O.
        await asyncio.gather(*(a.refresh() for a in eligible))
        resettable = await self.candidates(eligible)
        # From this check through reservation there is no suspension point.
        current = [
            a
            for a in eligible
            if a in self.accounts and matches(a.name, pin) and a.limits
        ]
        choices = (
            [a for a in current if not a.limits.exhausted]
            or [a for a in current if a in resettable]
            or current
        )
        if not choices:
            return None
        account = min(choices, key=lambda a: (a.active, a.last))
        account.active += 1
        account.last = time.monotonic()
        return account

    async def before_turn(self, account, pin, *, meter=None):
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

    async def _reserve_reset(self, account, pin, meter):
        eligible = [a for a in self.accounts if matches(a.name, pin)]
        await asyncio.gather(*(a.refresh(True) for a in eligible))
        candidates = await self.candidates(eligible)
        identity = candidates.get(account)
        if (
            not identity
            or await file_io(account.budget_id) != identity
            or not self.can_reset(eligible)
            or account.limits.credits < 2
            or eligible != [a for a in self.accounts if matches(a.name, pin)]
        ):
            console.signal("reset", "gate_denied")
            return None
        # Commit before the RPC. An ambiguous timeout consumes the day's budget.
        key = str(uuid.uuid4())
        reset_at = min(a.limits.reset for a in eligible)
        if not await self.ledger.reserve(identity, key, meter=meter, reset_at=reset_at):
            console.signal("reset", "reservation_denied")
            return None
        return key

    async def _consume_reset(self, account, key):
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

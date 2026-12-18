"""Quota decisions use server observations only. No prompts or credentials are stored."""

import asyncio
import hashlib
import json
import logging
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import catalog
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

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

    usage_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    usage_until: float = 0
    usage_report: object | None = None
    cache: catalog.Cache = field(default_factory=catalog.Cache)

    async def visible_models(self):
        return await self.cache.get(catalog.codex_models, self)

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
                    msg = json.loads(frame)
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
        if not force and self.limits and time.monotonic() - self.checked < 20:
            return
        try:
            if self.api:
                result = await self.rpc("account/read", {"refreshToken": False})
                self.limits = (
                    Limits(False)
                    if (result.get("account") or {}).get("type") == "apiKey"
                    else None
                )
            else:
                self.limits = Limits.parse(await self.rpc(READ))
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
        self.lock = asyncio.Lock()
        self.ledger = ledger
        self.auto_reset = auto_reset
        with closing(sqlite3.connect(ledger)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts(account TEXT, at INTEGER, key TEXT PRIMARY KEY, outcome TEXT)"
            )

    def candidates(self, eligible):
        now = time.time()
        if not self.auto_reset or not all(
            not a.api
            and a.limits
            and a.limits.exhausted
            and (a.limits.reset or 0) > now + 3600
            for a in eligible
        ):
            return []
        with closing(sqlite3.connect(self.ledger)) as db:
            recent = {
                row[0]
                for row in db.execute(
                    "SELECT account FROM attempts WHERE at > ?", (now - 86400,)
                )
            }
        return [
            a
            for a in eligible
            if a.limits.credits >= 2
            and (identity := a.budget_id())
            and identity not in recent
        ]

    async def visible_models(self, pin):
        catalogs = await asyncio.gather(
            *(a.visible_models() for a in self.accounts if matches(a.name, pin))
        )
        available = [models for models in catalogs if models is not None]
        return set().union(*available) if available else None

    async def acquire(self, pin, model=None):
        eligible = [a for a in self.accounts if matches(a.name, pin)]
        if model is not None:
            supported = await asyncio.gather(*(a.supports(model) for a in eligible))
            if not any(supported):
                if None in supported:
                    return None
                raise ModelMissing
            eligible = [a for a, ok in zip(eligible, supported) if ok]
        async with self.lock:
            await asyncio.gather(*(a.refresh() for a in eligible))
            available = [a for a in eligible if a.limits and not a.limits.exhausted]
            choices = (
                available
                or self.candidates(eligible)
                or [a for a in eligible if a.limits]
            )
            if not choices:
                return None
            account = min(choices, key=lambda a: (a.active, a.last))
            account.active += 1
            account.last = time.monotonic()
            return account

    async def before_turn(self, account, pin):
        if account.api or not self.auto_reset:
            return
        async with self.lock:
            await account.refresh()
            if not account.limits or not account.limits.exhausted:
                return
            eligible = [a for a in self.accounts if matches(a.name, pin)]
            await asyncio.gather(*(a.refresh(True) for a in eligible))
            if account not in self.candidates(eligible):
                return
            # Commit before the RPC. An ambiguous timeout consumes the day's budget.
            identity = account.budget_id()
            if not identity:
                return
            key = str(uuid.uuid4())
            with closing(sqlite3.connect(self.ledger)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                now = int(time.time())
                if db.execute(
                    "SELECT 1 FROM attempts WHERE account=? AND at>?",
                    (identity, now - 86400),
                ).fetchone():
                    return
                db.execute(
                    "INSERT INTO attempts VALUES (?,?,?,?)",
                    (identity, now, key, "pending"),
                )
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
            with closing(sqlite3.connect(self.ledger)) as db, db:
                db.execute("UPDATE attempts SET outcome=? WHERE key=?", (outcome, key))
            logging.getLogger(__name__).info(
                "Account %s earned reset outcome %s", account.name, outcome
            )
            await account.refresh(True)

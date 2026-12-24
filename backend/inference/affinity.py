"""Keep a successful fallback only within the authorized conversation."""

import hashlib
import hmac
import json
import time
from typing import TYPE_CHECKING

from concurrency.async_work import compute
from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import col
from sqlmodel import select as model_select
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.datastructures import Headers
from storage import database as db

if TYPE_CHECKING:
    from config.settings import Alias, Settings
    from identity.token_policy import Meter
    from inference.execution import Execution
    from inference.routing import Candidate

TTL = 6 * 3600
HEADER = "x-ai-session"


def session(headers: Headers) -> str | None:
    values = headers.getlist(HEADER)
    if not values:
        return None
    value = values[0]
    if (
        len(values) != 1
        or not 1 <= len(value) <= 128
        or not value.isascii()
        or not value.isprintable()
        or value.strip() != value
    ):
        raise HTTPException(400, "invalid_session")
    return value


def digest(
    meter: "Meter",
    alias: str,
    task: str | None,
    chat_id: str | None,
    session_id: str | None,
) -> str | None:
    if not chat_id and not session_id:
        return None
    payload = [
        meter.owner,
        meter.identifier,
        meter.revision,
        meter.project,
        meter.policy,
        alias,
        task,
        "playground" if chat_id else "api",
        chat_id or session_id,
    ]
    return hmac.digest(
        meter.digest.encode(), json.dumps(payload, sort_keys=True).encode(), "sha256"
    ).hex()


def target(choice: "Candidate") -> str:
    data = [choice.alias_path, choice.connection, choice.model, choice.reasoning_effort]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


async def load(run: "Execution") -> None:
    if not run.pin_key:
        return
    async with AsyncSession(run.meter.engine) as s:
        pin = await s.get(db.SessionPin, run.pin_key)
        if pin and pin.expires > time.time():
            run.pinned = pin.target


def match(rows: "list[Candidate]", pinned: str) -> "Candidate|None":
    return next(
        (c for c in rows if c.status != "excluded" and target(c) == pinned), None
    )


async def select(run: "Execution", rows: "list[Candidate]") -> "Candidate|None":
    if run.pinned and not run.attempted:
        return await compute(match, rows, run.pinned)
    return None


def record(
    run: "Execution",
    choice: "Candidate",
    root: "Alias",
    cfg: "Settings",
    settings: "Alias",
) -> None:
    """Do not make a quality escalation or ordinary load balancing sticky."""
    prior = run.report["attempts"]
    nodes = [root, *(cfg.aliases[n] for n in choice.alias_path[1:])]
    backup = any(
        n.strategy == "failover" and i > 0
        for n, i in zip(nodes, choice.positions, strict=True)
    )
    run.pin_target = (
        target(choice)
        if run.pin_key and settings.session_affinity and settings.failover_enabled
        else None
    )
    hit = bool(run.pin_target and run.pinned == run.pin_target)
    switched = bool(prior and prior[-1].get("retry_reason"))
    run.fallback = switched or (not prior and (backup or hit))
    # A returning primary is already preferred. Pin only a lower priority
    # entry or a replacement selected within a balancing strategy.
    if not backup and all(node.strategy == "failover" for node in nodes):
        run.pin_target = None
    run.pin_hit = hit
    if not run.fallback:
        run.skip_reason = None


async def save(s: "AsyncSession", run: "Execution") -> None:
    """Called only on final settlement, after output validation and stream completion."""
    if not run.pin_key or run.report["outcome"] != "completed":
        return
    if run.fallback and run.pin_target:
        # A revoked token must never leave a new orphan pin. The SELECT also
        # covers buffered answers finalized outside the call's transaction.
        if not (
            await s.exec(
                model_select(db.ApiToken.id)
                .where(
                    col(db.ApiToken.id) == run.meter.identifier,
                    col(db.ApiToken.digest) == run.meter.digest,
                )
                .with_for_update(read=True)
            )
        ).first():
            return
        values = {"target": run.pin_target, "expires": time.time() + TTL}
        await s.exec(
            insert(db.SessionPin)
            .values(digest=run.pin_key, token_id=run.meter.identifier, **values)
            .on_conflict_do_update(index_elements=["digest"], set_=values)
        )
    elif run.pinned:
        await s.exec(
            delete(db.SessionPin).where(
                col(db.SessionPin.digest) == run.pin_key,
                col(db.SessionPin.target) == run.pinned,
            )
        )

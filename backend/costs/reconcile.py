"""Explicit, previewed corrections and unallocated comparisons against provider statements."""

from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, Literal, Self, overload

from config.settings import Strict
from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import audit
from storage import database as db

from . import budgets, ledger, totals
from .controls import USD, subjects
from .corrections import PrivateRates, ProviderEvidence
from .models import CostAdjustment, CostCall, CostStatement
from .pricing import ZERO, Receipt, money


class Evidence(Strict):
    call_id: totals.Id
    revision: int = Field(ge=1)
    usd: USD | None = None
    reference: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{1,200}$")


class Correction(Strict):
    reason: Literal["provider_evidence", "confirmed_no_charge", "apply_private_rates"]
    entries: list[Evidence] = Field(min_length=1, max_length=250)
    confirm: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len({e.call_id for e in self.entries}) != len(self.entries):
            raise ValueError("Duplicate calls.")
        refs = [e.reference for e in self.entries if e.reference]
        if len(set(refs)) != len(refs):
            raise ValueError("Duplicate generation.")
        for e in self.entries:
            if (e.usd is not None) != (self.reason == "provider_evidence"):
                raise ValueError("A charge requires provider evidence.")
        return self


class ProposedCharge(Strict):
    id: str
    previous: str | None
    updated: str | None
    state: str
    delta: str
    released: str
    reason: str | None


class Proposal(Strict):
    calls: list[ProposedCharge]
    delta: str
    confirm: str
    applied: bool


class Adjustment(Strict):
    revision: int
    created: int
    reason: str
    previous: str | None
    updated: str | None


class Statement(Strict):
    provider: totals.Label
    connection_id: totals.Label | None = None
    start: int = Field(ge=0, le=10**11)
    end: int = Field(ge=0, le=10**11)
    usd: USD


class Comparison(Statement):
    id: str
    known: str
    difference: str
    unresolved: int
    incomplete: bool


async def workspace(
    s: AsyncSession, who: str, owner: str, *, lock: bool = False
) -> db.Workspace:
    q = select(db.Workspace).where(
        db.Workspace.id == owner,
        db.Workspace.identity == who,
        col(db.Workspace.registered_at).is_not(None),
    )
    row = (await s.exec(q.with_for_update() if lock else q)).first()
    if not row:
        raise HTTPException(404, "Workspace not found.")
    return row


def snap(call: CostCall) -> dict[str, Any]:
    return {
        "usd": money(call.usd),
        "reserved": money(call.reserved),
        "state": call.state,
        "details": call.details,
        "savings": money(call.savings),
    }


def _legacy_cost(record: dict[str, Any]) -> dict[str, Any]:
    """Older traces stored only a numeric estimate and a subscription flag."""
    value = record.get("usage_estimate_usd")
    state = "estimated" if value is not None else "unknown"
    return {
        "usd": str(value) if value is not None else None,
        "state": "subscription" if record.get("subscription") else state,
    }


def _sync_receipts(data: dict[str, Any], items: list[CostCall]) -> None:
    for item in items:
        # Standalone simulation classifiers were recorded as attempts.
        attempt = item.role == "answer" or item.source == "simulation"
        records = data.get("attempts" if attempt else "auxiliary", [])
        if 0 <= item.ordinal < len(records):
            bill = Receipt(item.state, item.usd, item.details)
            ledger.record_cost(records[item.ordinal], bill.summary())

    calls = [
        record
        for group in ("attempts", "auxiliary")
        for record in data.get(group, [])
        if record.get("dispatched")
    ]
    for record in calls:
        if "cost" not in record:
            record["cost"] = _legacy_cost(record)
    ledger.record_cost(data, ledger.summary(calls))


async def update_journal(
    s: AsyncSession, owner: str, by_trace: dict[str, list[CostCall]]
) -> None:
    for trace, items in by_trace.items():
        log = await s.get(db.RequestLog, trace, with_for_update=True)
        if log and log.owner == owner:
            _sync_receipts(log.data, items)
            flag_modified(log, "data")


def _preview(row: CostCall, bill: Receipt) -> ProposedCharge:
    if bill.amount is None:
        raise HTTPException(409, "A correction requires a known charge.")
    return ProposedCharge(
        id=row.id,
        previous=money(row.usd),
        updated=money(bill.amount),
        state=bill.state,
        delta=money(bill.amount - (row.usd or ZERO)),
        released=money(row.reserved),
        reason=bill.details.get("reason"),
    )


def _proposal(
    owner: str, body: Correction, changes: Sequence[tuple[CostCall, Receipt]]
) -> Proposal:
    previews = [_preview(row, bill) for row, bill in changes]
    key = hashlib.sha256(
        json.dumps(
            [
                owner,
                body.model_dump(exclude={"confirm"}),
                [x.model_dump() for x in previews],
                [bill.details for _, bill in changes],
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return Proposal(
        calls=previews,
        delta=money(sum((Decimal(x.delta) for x in previews), ZERO)),
        confirm=key,
        applied=False,
    )


async def _apply(
    s: AsyncSession,
    who: str,
    owner: str,
    reason: str,
    changes: Sequence[tuple[CostCall, Receipt]],
    now: int,
    actor: str,
) -> None:
    updated = defaultdict(list)
    for row, bill in changes:
        previous = snap(row)
        await budgets.change(s, who, row, amount=bill.amount, state=bill.state)
        row.details = bill.details
        row.savings = bill.savings
        row.revision += 1
        s.add(
            CostAdjustment(
                call_id=row.id,
                revision=row.revision,
                created=now,
                actor=actor,
                reason=reason,
                previous=previous,
                updated=snap(row),
            )
        )
        updated[row.trace_id].append(row)
    await update_journal(s, owner, updated)


async def correct(
    engine: AsyncEngine,
    who: str,
    owner: str,
    body: Correction,
    *,
    actor: str | None = None,
) -> Proposal:
    async with AsyncSession(engine) as s, s.begin():
        modifying = bool(body.confirm)
        w = await workspace(s, who, owner, lock=modifying)
        requests = {e.call_id: e for e in body.entries}
        q = (
            select(CostCall)
            .where(CostCall.owner == owner, col(CostCall.id).in_(requests))
            .order_by(CostCall.id)
        )
        rows = (await s.exec(q.with_for_update() if modifying else q)).all()
        if len(rows) != len(requests):
            raise HTTPException(404, "Call not found.")
        policy = (
            await PrivateRates.load(s, w, rows)
            if body.reason == "apply_private_rates"
            else ProviderEvidence()
        )
        now = int(time.time())
        changes = [(row, policy.propose(row, requests[row.id], now)) for row in rows]
        proposal = _proposal(owner, body, changes)
        if not modifying:
            return proposal
        if proposal.confirm != body.confirm:
            raise HTTPException(409, "Proposal changed. Preview it again.")
        if actor:
            member = await audit.writer(s, who, actor)
            audit.record(
                s, member, "charges_corrected", owner, w.name, workspace_id=owner
            )
        await _apply(s, who, owner, body.reason, changes, now, actor or who)
        proposal.applied = True
        return proposal


async def history(
    engine: AsyncEngine, who: str, owner: str, key: str
) -> list[Adjustment]:
    async with AsyncSession(engine) as s:
        q = (
            select(CostAdjustment)
            .join(CostCall)
            .where(
                CostCall.owner == owner,
                col(CostCall.owner).in_(db.owned_workspaces(who)),
                CostCall.id == key,
            )
            .order_by(col(CostAdjustment.revision))
        )
        return [
            Adjustment(
                revision=a.revision,
                created=a.created,
                reason=a.reason,
                previous=a.previous["usd"],
                updated=a.updated["usd"],
            )
            for a in await s.exec(q)
        ]


async def compare(
    s: AsyncSession, owner: str, statement: CostStatement, now: int
) -> Comparison:
    f = totals.CostFilters(
        provider=statement.provider, connection=statement.connection_id, channel="api"
    )
    rows = await totals.read(s, [owner], f, statement.start, statement.end)
    c, _, _ = totals.summarize(rows)
    since = await s.scalar(
        select(db.Workspace.registered_at).where(db.Workspace.id == owner)
    )
    from sqlalchemy import text

    horizon = await s.scalar(text("SELECT applied FROM costhistory"))
    incomplete = statement.start < max(
        since or 0, horizon - 30 * totals.DAY, totals.calendar_floor(now)
    )
    return Comparison(
        provider=statement.provider,
        connection_id=statement.connection_id,
        start=statement.start,
        end=statement.end,
        usd=money(statement.usd),
        id=statement.id,
        known=money(c["known"]),
        difference=money(statement.usd - c["known"]),
        unresolved=int(c["unresolved"] + c["pending"]),
        incomplete=incomplete,
    )


async def _validate_statement(
    s: AsyncSession, who: str, owner: str, body: Statement, now: int
) -> None:
    if (
        body.start % totals.DAY
        or body.end % totals.DAY
        or body.start >= body.end
        or body.end > now
        or body.start < totals.calendar_floor(now)
    ):
        raise HTTPException(422, "Choose complete UTC days in the retained history.")
    options = await subjects(s, who, owner)
    if body.provider not in options["provider"]:
        raise HTTPException(422, "Choose a recognized provider.")
    if (
        body.connection_id
        and options["service"].get(body.connection_id) != body.provider
    ):
        raise HTTPException(
            422, "Choose an account for this provider in the current workspace."
        )


@overload
async def statements(engine: AsyncEngine, who: str, owner: str) -> list[Comparison]: ...
@overload
async def statements(
    engine: AsyncEngine,
    who: str,
    owner: str,
    body: Statement,
    *,
    actor: str | None = None,
) -> Comparison: ...
@overload
async def statements(
    engine: AsyncEngine, who: str, owner: str, *, key: str, actor: str | None = None
) -> None: ...
async def statements(
    engine: AsyncEngine,
    who: str,
    owner: str,
    body: Statement | None = None,
    key: str | None = None,
    *,
    actor: str | None = None,
) -> Comparison | list[Comparison] | None:
    now = int(time.time())
    async with AsyncSession(engine) as s, s.begin():
        if not body and not key:
            await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        await workspace(s, who, owner, lock=bool(body or key))
        if key:
            item = await s.get(CostStatement, key)
            if not item or item.owner != owner:
                raise HTTPException(404, "Statement not found.")
            if actor:
                member = await audit.writer(s, who, actor)
                audit.record(
                    s,
                    member,
                    "statement_deleted",
                    item.id,
                    item.provider,
                    workspace_id=owner,
                )
            await s.delete(item)
            return None
        if body:
            await _validate_statement(s, who, owner, body, now)
            item = CostStatement(
                owner=owner,
                provider=body.provider,
                connection_id=body.connection_id,
                start=body.start,
                end=body.end,
                created=now,
                usd=Decimal(body.usd),
            )
            s.add(item)
            if actor:
                member = await audit.writer(s, who, actor)
                audit.record(
                    s,
                    member,
                    "statement_added",
                    item.id,
                    item.provider,
                    workspace_id=owner,
                )
            return await compare(s, owner, item, now)
        items = await s.exec(
            select(CostStatement)
            .where(CostStatement.owner == owner)
            .order_by(col(CostStatement.created).desc())
            .limit(24)
        )
        return [await compare(s, owner, x, now) for x in items]

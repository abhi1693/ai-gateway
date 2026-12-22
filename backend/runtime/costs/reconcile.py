"""Explicit, previewed corrections and unallocated comparisons against provider statements."""

import hashlib
import json
import time
from collections import defaultdict
from decimal import Decimal
from typing import Literal

import database as db
from fastapi import HTTPException
from pydantic import Field, model_validator
from settings import Strict
from sqlmodel import select

from . import budgets, ledger, totals
from .controls import USD, subjects
from .corrections import PrivateRates, ProviderEvidence
from .models import CostAdjustment, CostCall, CostStatement
from .pricing import ZERO, Receipt, decimal, money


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
    def distinct(self):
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


async def workspace(s, who, owner, *, lock=False):
    q = select(db.Workspace).where(
        db.Workspace.id == owner,
        db.Workspace.identity == who,
        db.Workspace.registered_at.is_not(None),
    )
    row = (await s.exec(q.with_for_update() if lock else q)).first()
    if not row:
        raise HTTPException(404, "Workspace not found.")
    return row


def snap(call):
    return {
        "usd": money(call.usd),
        "reserved": money(call.reserved),
        "state": call.state,
        "details": call.details,
        "savings": money(call.savings),
    }


async def update_journal(s, owner, by_trace):
    for trace, items in by_trace.items():
        log = await s.get(db.RequestLog, trace, with_for_update=True)
        if not log or log.owner != owner:
            continue
        data = log.data
        for item in items:
            # Historical standalone classifiers were recorded as attempts.
            group = (
                "attempts"
                if item.role == "answer" or item.source == "simulation"
                else "auxiliary"
            )
            if item.ordinal >= len(data.get(group, [])):
                continue
            record = data[group][item.ordinal]
            record["usage_estimate_usd"] = (
                float(item.usd) if item.usd is not None else None
            )
            record["cost"] = Receipt(item.state, item.usd, item.details).summary()
        all_calls = [
            c
            for c in data.get("attempts", []) + data.get("auxiliary", [])
            if c.get("dispatched")
        ]
        for c in all_calls:
            if "cost" not in c:
                value = c.get("usage_estimate_usd")
                c["cost"] = {
                    "usd": str(value) if value is not None else None,
                    "state": "subscription"
                    if c.get("subscription")
                    else "estimated"
                    if value is not None
                    else "unknown",
                }
        costs = ledger.summary(all_calls)
        new = costs.get("usd")
        log.data = {
            **data,
            "cost": costs,
            "usage_estimate_usd": float(new) if new is not None else None,
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(log, "data")


def _preview(row, bill):
    return ProposedCharge(
        id=row.id,
        previous=money(row.usd),
        updated=money(bill.amount),
        state=bill.state,
        delta=money(bill.amount - (row.usd or ZERO)),
        released=money(row.reserved),
        reason=bill.details.get("reason"),
    )


def _proposal(owner, body, changes):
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
        delta=money(sum(Decimal(x.delta) for x in previews)),
        confirm=key,
        applied=False,
    )


async def _apply(s, who, owner, reason, changes, now):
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
                actor=who,
                reason=reason,
                previous=previous,
                updated=snap(row),
            )
        )
        updated[row.trace_id].append(row)
    await update_journal(s, owner, updated)


async def correct(engine, who, owner, body):
    async with db.AsyncSession(engine) as s, s.begin():
        modifying = bool(body.confirm)
        w = await workspace(s, who, owner, lock=modifying)
        requests = {e.call_id: e for e in body.entries}
        q = (
            select(CostCall)
            .where(CostCall.owner == owner, CostCall.id.in_(requests))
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
        await _apply(s, who, owner, body.reason, changes, now)
        proposal.applied = True
        return proposal


async def history(engine, who, owner, key):
    async with db.AsyncSession(engine) as s:
        q = (
            select(CostAdjustment)
            .join(CostCall)
            .where(
                CostCall.owner == owner,
                CostCall.owner.in_(db.owned_workspaces(who)),
                CostCall.id == key,
            )
            .order_by(CostAdjustment.revision)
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


async def compare(s, owner, statement, now):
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


async def statements(engine, who, owner, body=None, key=None):
    now = int(time.time())
    async with db.AsyncSession(engine) as s, s.begin():
        if not body and not key:
            await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        await workspace(s, who, owner, lock=bool(body or key))
        if key:
            item = await s.get(CostStatement, key)
            if not item or item.owner != owner:
                raise HTTPException(404, "Statement not found.")
            await s.delete(item)
            return
        if body:
            if (
                body.start % totals.DAY
                or body.end % totals.DAY
                or body.start >= body.end
                or body.end > now
                or body.start < totals.calendar_floor(now)
            ):
                raise HTTPException(
                    422, "Choose complete UTC days in the retained history."
                )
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
            item = CostStatement(
                owner=owner,
                provider=body.provider,
                connection_id=body.connection_id,
                start=body.start,
                end=body.end,
                created=now,
                usd=decimal(body.usd),
            )
            s.add(item)
            return await compare(s, owner, item, now)
        items = await s.exec(
            select(CostStatement)
            .where(CostStatement.owner == owner)
            .order_by(CostStatement.created.desc())
            .limit(24)
        )
        return [await compare(s, owner, x, now) for x in items]

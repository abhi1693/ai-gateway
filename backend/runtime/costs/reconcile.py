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
from .models import CostAdjustment, CostCall, CostStatement
from .pricing import (
    NON_METERED,
    ZERO,
    Pricing,
    Receipt,
    day_at,
    decimal,
    money,
    price_book,
)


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


def proposal(row, reason, evidence, overrides):
    old = row.details
    if row.state == "pending" or row.channel in NON_METERED:
        raise HTTPException(409, "Only settled API calls can be reconciled.")
    if evidence.reference and evidence.reference != old.get("reference"):
        raise HTTPException(
            409, "Generation reference does not match the recorded call."
        )
    if reason != "apply_private_rates":
        charge = decimal(evidence.usd or "0")
        if charge is None:
            raise HTTPException(422, "Provide a valid USD charge.")
        details = {
            k: v for k, v in old.items() if k not in ("reason", "lines", "basis")
        }
        return Receipt(
            "reported" if charge else "free",
            charge,
            {**details, "basis": "Provider evidence", "lines": []},
        )
    if row.state == "reported" or old.get("basis") in (
        "OpenRouter credits",
        "xAI usage",
        "Provider evidence",
    ):
        raise HTTPException(409, "Repricing cannot replace a reported charge.")
    override = overrides.get((row.connection_id, row.model))
    if not override or not old.get("units") or row.reserved:
        raise HTTPException(
            409,
            "Requires private rates, recorded quantities and a settled reservation.",
        )
    info = {
        "values": override,
        "sources": dict.fromkeys(override, "Override"),
        "overrides": override,
    }
    replacements = price_book(None, info, row.created)
    if old.get("options", {}).get("tier") == "batch":
        replacements = [r for r in replacements if r.get("tier") == "batch"]
    if not replacements:
        raise HTTPException(409, "Set a private rate first.")
    rates = [
        r for r in old.get("rates", []) if r.get("source") != "Override"
    ] + replacements
    price = Pricing(
        row.channel,
        row.provider,
        row.operation,
        rates,
        old.get("options", {}),
        day_at(row.created),
    )
    result = price.calculate(old["units"])
    if result.state in budgets.INCOMPLETE or not any(
        line["source"] == "Override" for line in result.details["lines"]
    ):
        raise HTTPException(409, "The private rates do not fully cover this call.")
    result.details = {
        **{k: v for k, v in old.items() if k != "reason"},
        **result.details,
    }
    return result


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
        overrides = {}
        if body.reason == "apply_private_rates":
            for o in await s.exec(
                select(db.ModelOverride).where(
                    db.ModelOverride.owner == owner,
                    db.ModelOverride.model.in_([r.model for r in rows]),
                )
            ):
                if key := w.connection_ids.get(o.name):
                    overrides[key, o.model] = o.data
        now = int(time.time())
        previews = []
        changes = []
        for row in rows:
            evidence = requests[row.id]
            if row.revision != evidence.revision:
                raise HTTPException(
                    409, "Charge changed. Preview the correction again."
                )
            if row.created < (now // totals.DAY - totals.RAW_DAYS) * totals.DAY:
                raise HTTPException(409, "This call has passed the correction window.")
            bill = proposal(row, body.reason, evidence, overrides)
            previews.append(
                ProposedCharge(
                    id=row.id,
                    previous=money(row.usd),
                    updated=money(bill.amount),
                    state=bill.state,
                    delta=money(bill.amount - (row.usd or ZERO)),
                    released=money(row.reserved),
                    reason=bill.details.get("reason"),
                )
            )
            changes.append((row, bill))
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
        if modifying:
            if key != body.confirm:
                raise HTTPException(409, "Proposal changed. Preview it again.")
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
                        reason=body.reason,
                        previous=previous,
                        updated=snap(row),
                    )
                )
                updated[row.trace_id].append(row)
            await update_journal(s, owner, updated)
        return Proposal(
            calls=previews,
            delta=money(sum(Decimal(x.delta) for x in previews)),
            confirm=key,
            applied=modifying,
        )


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

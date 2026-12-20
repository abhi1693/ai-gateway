"""Spend caps. The ledger mutation and every matching balance share one transaction."""

import time
from datetime import UTC, datetime

import database as db
from sqlalchemy import func, or_, text, tuple_
from sqlmodel import select

from .messages import Blocked
from .models import CostBudget, CostCall, CostPeriod
from .pricing import NON_METERED, ZERO

SCOPES = {
    "account": None,
    "workspace": "owner",
    "provider": "provider",
    "connection": "connection_id",
    "model": "model",
    "alias": "alias",
    "token": "token_id",
}
INCOMPLETE = ("partial", "unknown")


def interval(period, at, count=1):
    """Fixed UTC windows. Monday origin aligns seven days with calendar weeks."""
    if period in ("hour", "day"):
        span = (3600 if period == "hour" else 86400) * count
        origin = 4 * 86400  # Monday, 5 January 1970
        start = origin + (int(at) - origin) // span * span
        return start, start + span

    def boundary(index):
        year, month = divmod(index, 12)
        return int(datetime(year + 1970, month + 1, 1, tzinfo=UTC).timestamp())

    now = datetime.fromtimestamp(at, UTC)
    index = (now.year - 1970) * 12 + now.month - 1
    first = index - index % count
    return boundary(first), boundary(first + count)


def window(b, at):
    return interval(b.period, at, b.period_count)


async def policy_lock(s, who, *, editing=False):
    # Allow concurrent admissions. Serialize policy edits (including new rows)
    # with all affected dispatches, so backfill cannot miss an in-flight call.
    fn = "pg_advisory_xact_lock" if editing else "pg_advisory_xact_lock_shared"
    await s.exec(
        text(f"SELECT {fn}(hashtextextended(:who, 246862))"), params={"who": who}
    )


def applicable(who, owner):
    return (
        select(CostBudget)
        .where(
            CostBudget.identity == who,
            or_(CostBudget.owner == None, CostBudget.owner == owner),
        )
        .order_by(CostBudget.id)
    )


def matches(b, call):
    field = SCOPES[b.scope]
    return (
        (b.owner is None or call.owner == b.owner)
        and (not b.provider or call.provider == b.provider)
        and (
            field is None
            or getattr(call, field) == b.subject
            or field == "alias"
            and b.subject in call.alias_path
        )
    )


async def balance(s, b, at):
    """Called with policy row lock. Also seeds new caps from the current calendar period."""
    start, end = window(b, at)
    p = await s.get(CostPeriod, (b.id, start))
    if not p:
        q = select(
            func.coalesce(func.sum(CostCall.usd), 0),
            func.coalesce(func.sum(CostCall.reserved), 0),
            func.count().filter(CostCall.state.in_(INCOMPLETE)),
        ).where(
            CostCall.owner.in_(db.owned_workspaces(b.identity)),
            CostCall.created >= start,
            CostCall.created < end,
            CostCall.channel.not_in(NON_METERED),
        )
        if b.owner:
            q = q.where(CostCall.owner == b.owner)
        if b.scope == "alias":
            q = q.where(CostCall.alias_path.contains([b.subject]))
        elif field := SCOPES[b.scope]:
            q = q.where(getattr(CostCall, field) == b.subject)
        if b.provider:
            q = q.where(CostCall.provider == b.provider)
        from . import totals

        if end - start > totals.RAW_DAYS * totals.DAY:
            # Older complete days are retained in private summaries. Include
            # them when creating or retiming multi-month budgets.
            owners = (
                [b.owner]
                if b.owner
                else list(await s.exec(db.owned_workspaces(b.identity)))
            )
            filters = {"channel": "api"}
            if b.scope not in ("workspace", "account"):
                filters[b.scope] = b.subject
            if b.provider:
                filters["provider"] = b.provider
            rows = await totals.read(
                s, owners, totals.CostFilters(**filters), start, end
            )
            spent = sum((r["known"] for r in rows), ZERO)
            reserved = sum((r["reserved"] for r in rows), ZERO)
            unresolved = sum(int(r["unresolved"]) for r in rows)
        else:
            spent, reserved, unresolved = (await s.exec(q)).one()
        p = CostPeriod(
            budget_id=b.id,
            start=start,
            spent=spent,
            reserved=reserved,
            unresolved=unresolved,
        )
        s.add(p)
    return p


async def locked(s, who, call):
    if call.channel in NON_METERED:
        return []
    await policy_lock(s, who)
    rows = await s.exec(applicable(who, call.owner).with_for_update())
    return [(b, await balance(s, b, call.created)) for b in rows if matches(b, call)]


def denial(b, p, quote, at, issue=None):
    if b.mode != "enforce" or quote == 0:
        return None
    if p.spent >= b.limit_usd:
        reason = "limit_reached"
    elif p.spent + p.reserved >= b.limit_usd:
        reason = "funds_reserved"
    elif quote is None:
        return Blocked(issue)
    elif p.spent + p.reserved + quote <= b.limit_usd:
        return None
    elif quote > b.limit_usd:
        reason = "request_too_large"
    elif p.spent + quote <= b.limit_usd:
        reason = "funds_reserved"
    else:
        reason = "insufficient_budget"
    return Blocked(reason, window(b, at)[1])


def binding_limit(blocks):
    # A call has to clear every applicable cap. Show the last reset it needs.
    return max((b for b in blocks if b), key=lambda b: b.reset_at or 0, default=None)


async def hold(s, meter, call, quote):
    pairs = await locked(s, meter.identity, call)
    meter.cost_denial = binding_limit(
        denial(b, p, quote, call.created, call.details.get("quote_issue"))
        for b, p in pairs
    )
    if meter.cost_denial:
        if meter.cost_denial.reset_at:
            meter.retry_after = max(1, meter.cost_denial.reset_at - int(time.time()))
        return meter.cost_denial.detail
    call.reserved = quote or ZERO
    for _, p in pairs:
        p.reserved += call.reserved
    s.add(call)
    return None


async def change(s, who, call, *, amount, state, reserved=ZERO):
    """Lock before mutating. A budget created mid-flight already includes the hold."""
    for b, p in await locked(s, who, call):
        p.spent += (amount or ZERO) - (call.usd or ZERO)
        p.reserved += reserved - call.reserved
        p.unresolved += int(state in INCOMPLETE) - int(call.state in INCOMPLETE)
    call.state = state
    call.usd = amount
    call.reserved = reserved


def describe(b, p, now):
    start, end = window(b, now)
    spent = p.spent if p else ZERO
    held = p.reserved if p else ZERO
    return {
        "id": b.id,
        "scope": b.scope,
        "subject": b.subject,
        "period": b.period,
        "period_count": b.period_count,
        "provider": b.provider,
        "revision": b.revision,
        "mode": b.mode,
        "limit_usd": format(b.limit_usd, ".12f"),
        "start": start,
        "reset": end,
        "spent": format(spent, ".12f"),
        "reserved": format(held, ".12f"),
        "available": format(max(ZERO, b.limit_usd - spent - held), ".12f"),
        "unresolved": p.unresolved if p else 0,
    }


def managed(who, owner):
    # An account can manage the shared workspace cap, never an individual
    # workspace's token, provider, alias or model policies by ID.
    target = CostBudget.owner == owner
    if owner is None:
        target = or_(
            target,
            (CostBudget.scope == "workspace")
            & CostBudget.owner.in_(db.owned_workspaces(who)),
        )
    return select(CostBudget).where(CostBudget.identity == who, target)


async def current(s, who, owner, now, *, visible=False):
    if visible:
        q = managed(who, owner).order_by(
            CostBudget.scope, CostBudget.subject, CostBudget.period
        )
    else:
        q = applicable(who, owner).where(CostBudget.mode == "enforce")
    rows = (await s.exec(q)).all()
    if not rows:
        return []
    periods = await s.exec(
        select(CostPeriod).where(
            tuple_(CostPeriod.budget_id, CostPeriod.start).in_(
                [(b.id, window(b, now)[0]) for b in rows]
            ),
        )
    )
    index = {(p.budget_id, p.start): p for p in periods}
    return [
        (
            b,
            index.get(
                (b.id, window(b, now)[0]),
                CostPeriod(
                    budget_id=b.id,
                    start=window(b, now)[0],
                    spent=ZERO,
                    reserved=ZERO,
                    unresolved=0,
                ),
            ),
        )
        for b in rows
    ]


async def restrictions(meter):
    async with db.AsyncSession(meter.engine) as s:
        return await current(s, meter.identity, meter.owner, time.time())

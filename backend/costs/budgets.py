"""Spend caps. The ledger mutation and every matching balance share one transaction."""

from __future__ import annotations

import time
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, text, tuple_
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar
from storage import database as db

from .balances import INCOMPLETE, SCOPES, CallBalance, RetainedBalance
from .messages import Blocked
from .models import CostBudget, CostCall, CostPeriod
from .pricing import NON_METERED, ZERO, money

if TYPE_CHECKING:
    from identity.token_policy import Meter


def interval(period: str, at: float, count: int = 1) -> tuple[int, int]:
    """Fixed UTC windows. Monday origin aligns seven days with calendar weeks."""
    if period in ("hour", "day"):
        span = (3600 if period == "hour" else 86400) * count
        origin = 4 * 86400  # Monday, 5 January 1970
        start = origin + (int(at) - origin) // span * span
        return start, start + span

    def boundary(index: int) -> int:
        year, month = divmod(index, 12)
        return int(datetime(year + 1970, month + 1, 1, tzinfo=UTC).timestamp())

    now = datetime.fromtimestamp(at, UTC)
    index = (now.year - 1970) * 12 + now.month - 1
    first = index - index % count
    return boundary(first), boundary(first + count)


def window(b: CostBudget, at: float) -> tuple[int, int]:
    return interval(b.period, at, b.period_count)


async def policy_lock(s: AsyncSession, who: str, *, editing: bool = False) -> None:
    # Allow concurrent admissions. Serialize policy edits (including new rows)
    # with all affected dispatches, so backfill cannot miss an in-flight call.
    fn = "pg_advisory_xact_lock" if editing else "pg_advisory_xact_lock_shared"
    await s.scalar(
        text(f"SELECT {fn}(hashtextextended(:who, 246862))"), params={"who": who}
    )


def applicable(who: str, owner: str | None) -> SelectOfScalar[CostBudget]:
    return (
        select(CostBudget)
        .where(
            CostBudget.identity == who,
            or_(col(CostBudget.owner).is_(None), col(CostBudget.owner) == owner),
        )
        .order_by(CostBudget.id)
    )


def matches(b: CostBudget, call: CostCall | SimpleNamespace) -> bool:
    field = SCOPES[b.scope]
    return (
        (b.owner is None or call.owner == b.owner)
        and (not b.provider or call.provider == b.provider)
        and (
            field is None
            or getattr(call, field) == b.subject
            or (field == "alias" and b.subject in call.alias_path)
        )
    )


async def balance(s: AsyncSession, b: CostBudget, at: float) -> CostPeriod:
    """Seed missing balances under the policy row lock."""
    start, end = window(b, at)
    period = await s.get(CostPeriod, (b.id, start))
    if period is not None:
        return period

    from . import totals

    source = (
        RetainedBalance if end - start > totals.RAW_DAYS * totals.DAY else CallBalance
    )
    period = await source().load(s, b, start, end)
    s.add(period)
    return period


async def locked(
    s: AsyncSession, who: str | None, call: CostCall
) -> list[tuple[CostBudget, CostPeriod]]:
    if who is None or call.channel in NON_METERED:
        return []
    await policy_lock(s, who)
    rows = await s.exec(applicable(who, call.owner).with_for_update())
    return [(b, await balance(s, b, call.created)) for b in rows if matches(b, call)]


def denial(
    b: CostBudget,
    p: CostPeriod,
    quote: Decimal | None,
    at: float,
    issue: str | None = None,
) -> Blocked | None:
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


def binding_limit(blocks: Iterable[Blocked | None]) -> Blocked | None:
    # A call has to clear every applicable cap. Show the last reset it needs.
    return max((b for b in blocks if b), key=lambda b: b.reset_at or 0, default=None)


def count_margin(
    pairs: list[tuple[CostBudget, CostPeriod]], quote: Decimal
) -> int | None:
    """One count per attempt. Use the largest requested safety margin."""
    margins = []
    for b, p in pairs:
        if b.mode != "enforce":
            continue
        remaining = b.limit_usd - p.spent - p.reserved
        if remaining <= 0:
            return None
        if b.token_counting == "accurate" or (
            b.token_counting == "adaptive" and quote > remaining
        ):
            margins.append(b.safety_margin_pct)
    return max(margins, default=None)


def counted_quote(
    meter: Meter, call: CostCall, quote: Decimal, margin: int
) -> Decimal | None:
    tokens = meter.provider_input_tokens
    if not tokens:
        call.details["count_fallback"] = True
        return quote
    # Round up the padded input. Preserve the full output limit and all rates.
    inputs = (tokens * (100 + margin) + 99) // 100
    adjusted: Decimal | None = meter.pricing.quote(inputs, meter.output_bound)
    if adjusted is None:
        call.details["quote_issue"] = meter.pricing.issue
        return None
    call.details.update(
        provider_input_tokens=tokens,
        input_bound=inputs,
        safety_margin_pct=margin,
        quote=money(adjusted),
    )
    meter.call["estimated_usd"] = float(adjusted)
    return adjusted


async def hold(
    s: AsyncSession, meter: Meter, call: CostCall, quote: Decimal | None
) -> str | None:
    pairs = await locked(s, meter.identity, call)
    if quote and getattr(meter, "can_count_input", False):
        margin = count_margin(pairs, quote)
        if margin is not None:
            if meter.provider_input_tokens is None:
                return "count_input"
            quote = counted_quote(meter, call, quote, margin)
    denied = binding_limit(
        denial(b, p, quote, call.created, call.details.get("quote_issue"))
        for b, p in pairs
    )
    meter.cost_denial = denied
    if denied:
        if denied.reset_at:
            meter.retry_after = max(1, denied.reset_at - int(time.time()))
        return denied.detail
    call.reserved = quote or ZERO
    for _, p in pairs:
        p.reserved += call.reserved
    s.add(call)
    return None


async def change(
    s: AsyncSession,
    who: str | None,
    call: CostCall,
    *,
    amount: Decimal | None,
    state: str,
    reserved: Decimal = ZERO,
) -> None:
    """Lock before mutating. A budget created mid-flight already includes the hold."""
    for _, p in await locked(s, who, call):
        p.spent += (amount or ZERO) - (call.usd or ZERO)
        p.reserved += reserved - call.reserved
        p.unresolved += int(state in INCOMPLETE) - int(call.state in INCOMPLETE)
    call.state = state
    call.usd = amount
    call.reserved = reserved


def describe(b: CostBudget, p: CostPeriod | None, now: float) -> dict[str, Any]:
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
        "token_counting": b.token_counting,
        "safety_margin_pct": b.safety_margin_pct,
        "limit_usd": format(b.limit_usd, ".12f"),
        "start": start,
        "reset": end,
        "spent": format(spent, ".12f"),
        "reserved": format(held, ".12f"),
        "available": format(max(ZERO, b.limit_usd - spent - held), ".12f"),
        "unresolved": p.unresolved if p else 0,
    }


def managed(who: str, owner: str | None) -> SelectOfScalar[CostBudget]:
    # An account can manage the shared workspace cap, never an individual
    # workspace's token, provider, alias or model policies by ID.
    target = col(CostBudget.owner) == owner
    if owner is None:
        target = or_(
            target,
            (col(CostBudget.scope) == "workspace")
            & col(CostBudget.owner).in_(db.owned_workspaces(who)),
        )
    return select(CostBudget).where(CostBudget.identity == who, target)


async def current(
    s: AsyncSession, who: str, owner: str | None, now: float, *, visible: bool = False
) -> list[tuple[CostBudget, CostPeriod]]:
    if visible:
        q = managed(who, owner).order_by(
            CostBudget.scope, CostBudget.subject, CostBudget.period
        )
    else:
        q = applicable(who, owner).where(CostBudget.mode == "enforce")
    rows = (await s.exec(q)).all()
    if not rows:
        return []
    active = {(b.id, window(b, now)[0]): b for b in rows}
    periods = await s.exec(
        select(CostPeriod).where(
            tuple_(CostPeriod.budget_id, CostPeriod.start).in_(list(active))
        )
    )
    index = {(p.budget_id, p.start): p for p in periods}
    return [
        (
            budget,
            index.get(key)
            or CostPeriod(
                budget_id=budget.id,
                start=key[1],
                spent=ZERO,
                reserved=ZERO,
                unresolved=0,
            ),
        )
        for key, budget in active.items()
    ]


async def restrictions(meter: Meter) -> list[tuple[CostBudget, CostPeriod]]:
    async with AsyncSession(meter.engine) as s:
        return await current(s, meter.identity, meter.owner, time.time())

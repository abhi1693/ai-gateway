"""Private cost rollups. A closed interval has exactly one source in each snapshot."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from config.settings import Strict
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Row, RowMapping, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

from . import budgets, retention
from .pricing import ZERO, money, usd
from .queries import (
    BY_DIM,
    COUNTS,
    DIM_SELECT,
    EXACT,
    METRIC_SELECT,
    METRICS,
    MISSING,
    DetailQuery,
    RollupQuery,
)

DAY = 86400
HOUR = 3600
RAW_DAYS = 35
Group = Literal[
    "workspace",
    "provider",
    "connection",
    "model",
    "alias",
    "token",
    "operation",
    "source",
    "role",
    "version",
    "channel",
    "state",
    "traffic",
    "offering",
    "canonical",
    "payer",
    "creator",
    "host",
]
Label = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[^\x00-\x1f]+$")]
Id = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class CostFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: Literal["today", "7d", "30d", "month", "custom"] = "month"
    start: int | None = Field(default=None, ge=0, le=10**11)
    end: int | None = Field(default=None, ge=0, le=10**11)
    group: Group = "provider"
    workspace_id: Label | None = None
    provider: Label | None = None
    connection: Label | None = None
    model: Label | None = None
    alias: Label | None = None
    token: Label | None = None
    operation: Label | None = None
    source: Label | None = None
    role: Label | None = None
    version: Label | None = None
    channel: Label | None = None
    state: Label | None = None
    traffic: Literal["all", "live", "evaluation"] = "all"
    offering: Label | None = None
    canonical: Label | None = None
    payer: Label | None = None
    creator: Label | None = None
    host: Label | None = None
    trace_id: Id | None = None
    job_id: Id | None = None
    chat_id: Label | None = None
    turn_id: Label | None = None

    def dates(self, now: int) -> tuple[int, int]:
        today = now // DAY * DAY
        if self.period == "custom":
            if (
                self.start is None
                or self.end is None
                or self.start >= self.end
                or self.end - self.start > 400 * DAY
            ):
                raise HTTPException(422, "Choose a date range up to 400 days.")
            return self.start, self.end
        if self.period == "month":
            return budgets.interval("month", now)[0], now + 1
        n = {"today": 1, "7d": 7, "30d": 30}[self.period]
        return today - (n - 1) * DAY, now + 1

    def detail(self) -> bool:
        return any(getattr(self, key) for key in EXACT)


class CallFilters(CostFilters):
    page: int = Field(1, ge=1, le=1000000)
    sort: Literal["recent", "cost"] = "recent"


class Spend(Strict):
    calls: int
    metered: int
    priced: int
    unresolved: int
    pending: int
    local: int
    subscription: int
    api_tokens: int
    local_tokens: int
    subscription_tokens: int
    known: str
    reported: str
    estimated: str
    reserved: str
    evaluation: str
    savings: str | None
    internal: str | None
    internal_samples: int
    failed: str
    classifiers: str
    retries: str
    evaluators: str
    completed: int
    recovered: int
    rated: int
    accepted: int
    mean_ms: int | None
    per_completed: str | None
    per_accepted: str | None


class SpendingGroup(Strict):
    id: str
    name: str
    current: Spend
    previous: Spend | None


class DailySpend(Strict):
    start: int
    known: str
    reported: str
    estimated: str
    unresolved: int
    calls: int


class CostReport(Strict):
    as_of: int
    start: int
    end: int
    detail_since: int
    history_since: int
    incomplete: bool
    current: Spend
    previous: Spend | None
    groups: list[SpendingGroup]
    retained_workspaces: dict[str, str] = Field(default_factory=dict)
    days: list[DailySpend]


async def read(
    s: AsyncSession, owners: list[str], f: CostFilters, start: int, end: int
) -> Sequence[RowMapping]:
    if not owners or start >= end:
        return []
    query = DetailQuery if f.detail() else RollupQuery
    return await query(f, owners, start, end).execute(s)


type Metrics = defaultdict[str, Decimal | int]


def spend(c: Metrics, *, whole: bool = True) -> Spend:
    result: dict[str, Any] = {
        key: int(c[key])
        for key in (*COUNTS, "api_tokens", "subscription_tokens", "local_tokens")
        if key in Spend.model_fields
    }
    for key in (
        "known",
        "reported",
        "reserved",
        "evaluation",
        "classifiers",
        "evaluators",
        "retries",
        "failed",
    ):
        result[key] = money(c[key])
    result["estimated"] = money(c["known"] - c["reported"])
    result["internal"] = money(c["internal"]) if c["internal_samples"] else None
    result["savings"] = money(c["savings"]) if c["cache_samples"] else None
    complete = (
        whole and c["known"] >= 0 and c["priced"] == c["calls"] and c["completed"] > 0
    )
    result.update(
        mean_ms=round(c["duration"] / c["samples"]) if c["samples"] else None,
        per_completed=(
            money(usd(Decimal(c["known"]) / c["completed"])) if complete else None
        ),
        per_accepted=(
            money(usd(Decimal(c["known"]) / c["accepted"]))
            if complete and c["accepted"] and c["rated"] == c["completed"]
            else None
        ),
    )
    return Spend(**result)


def summarize(
    rows: Sequence[RowMapping],
) -> tuple[
    Metrics,
    dict[int, Metrics],
    dict[str, Metrics],
]:
    by_day: defaultdict[int, Metrics] = defaultdict(lambda: defaultdict(int))
    groups: defaultdict[str, Metrics] = defaultdict(lambda: defaultdict(int))
    total: Metrics = defaultdict(int)
    for row in rows:
        day = by_day[row["day"]]
        group = groups[row["label"] or MISSING]
        for key in METRICS:
            value = row[key] or ZERO
            total[key] += value
            day[key] += value
            group[key] += value
    return total, by_day, groups


def calendar_floor(now: int) -> int:
    at = datetime.fromtimestamp(now, UTC)
    yr, month = divmod(at.year * 12 + at.month - 1 - 13, 12)
    return int(datetime(yr, month + 1, 1, tzinfo=UTC).timestamp())


def build(
    f: CostFilters,
    now: int,
    start: int,
    end: int,
    labels: dict[str, str],
    current: Sequence[RowMapping],
    previous: Sequence[RowMapping] | None,
    history: int,
    raw_since: int,
    missing_detail: bool = False,
    retained_workspaces: dict[str, str] | None = None,
) -> CostReport:
    total, days, groups = summarize(current)
    prev, _, prior = summarize(previous or [])
    incomplete = (
        missing_detail
        or start < history
        or end > now + DAY
        or (
            start < raw_since
            and (f.detail() or start % DAY != 0 or (end < raw_since and end % DAY != 0))
        )
    )
    whole = not incomplete and not any(
        getattr(f, k)
        for k in (
            "connection",
            "model",
            "provider",
            "state",
            "channel",
            "role",
            "canonical",
            "offering",
            "operation",
            "creator",
            "host",
        )
    )
    rows = []
    for key in set(groups) | set(prior):
        name = "Unattributed" if key == MISSING else labels.get(key, key)
        full = whole and f.group in (
            "workspace",
            "alias",
            "source",
            "token",
            "traffic",
            "version",
            "payer",
        )
        rows.append(
            SpendingGroup(
                id=key,
                name=name,
                current=spend(groups[key], whole=full),
                previous=(
                    spend(prior[key], whole=full) if previous is not None else None
                ),
            )
        )
    rows.sort(key=lambda g: (-Decimal(g.current.known), -g.current.calls, g.name, g.id))
    points = []
    for day in range(start // DAY * DAY, min(end, now + 1), DAY):
        n = days[day]
        points.append(
            DailySpend(
                start=day,
                known=money(n["known"]),
                reported=money(n["reported"]),
                estimated=money(n["known"] - n["reported"]),
                calls=int(n["calls"]),
                unresolved=int(n["unresolved"]),
            )
        )
    return CostReport(
        as_of=now,
        start=start,
        end=end,
        detail_since=raw_since,
        history_since=history,
        incomplete=incomplete,
        retained_workspaces=retained_workspaces or {},
        current=spend(total, whole=whole),
        previous=spend(prev, whole=whole) if previous is not None else None,
        groups=rows,
        days=points,
    )


async def owned(
    s: AsyncSession, who: str, owner: str | None, f: CostFilters
) -> tuple[Sequence[Row[Any]], dict[str, str]]:
    """Live workspaces and the selected archive, even for an empty date range."""
    if owner and (
        f.group == "workspace" or (f.workspace_id and f.workspace_id != owner)
    ):
        raise HTTPException(403, "Workspace scope required.")
    q = select(
        db.Workspace.id,
        db.Workspace.name,
        db.Workspace.connection_ids,
        db.Workspace.registered_at,
    ).where(col(db.Workspace.id).in_(db.owned_workspaces(who)))
    if key := owner or f.workspace_id:
        q = q.where(db.Workspace.id == key)
    connection = await s.connection()
    rows = (await connection.execute(q)).all()
    if not rows and key:
        if not owner and (
            name := await s.scalar(
                select(db.RetainedCost.workspace_name)
                .where(
                    db.RetainedCost.organization == who,
                    db.RetainedCost.workspace_id == key,
                )
                .limit(1)
            )
        ):
            return [], {key: name + " (deleted)"}
        raise HTTPException(404, "Workspace not found.")
    return rows, {}


async def _period(
    s: AsyncSession,
    owners: list[str],
    organization: str | None,
    f: CostFilters,
    start: int,
    end: int,
) -> tuple[Sequence[RowMapping], retention.Archive]:
    current = await read(s, owners, f, start, end)
    if organization is None:
        return current, retention.Archive({}, False)
    archived = await retention.coverage(s, organization, f, start, end)
    if archived.names:
        current = [*current, *await retention.read(s, organization, f, start, end)]
    return current, archived


async def _labels(
    s: AsyncSession, rows: Sequence[Row[Any]], group: Group
) -> dict[str, str]:
    if group == "workspace":
        return {r.id: r.name for r in rows}
    if group == "connection":
        return {v: k for r in rows for k, v in r.connection_ids.items()}
    if group == "token":
        return dict(
            (
                await s.exec(
                    select(db.ApiToken.id, db.ApiToken.label).where(
                        col(db.ApiToken.owner).in_([r.id for r in rows])
                    )
                )
            ).all()
        )
    if group == "provider":
        from providers import BUILTINS

        return {p.id: p.name for p in BUILTINS} | {"custom": "Custom endpoint"}
    if group in ("canonical", "offering"):
        connection = await s.connection()
        lookup = (
            "SELECT id,canonical_id FROM catalogmodel"
            if group == "canonical"
            else "SELECT id,provider || ' / ' || upstream_id || ' · ' || channel FROM catalogoffering"
        )
        return dict(
            (
                await connection.execute(
                    text(lookup + " WHERE revision=(SELECT revision FROM catalogstate)")
                )
            ).all()
        )
    if group == "role":
        return {
            "classifier": "Classifier",
            "answer": "First answer",
            "retry": "Retry",
            "evaluator": "Evaluator",
        }
    return {}


async def report(
    engine: AsyncEngine,
    who: str,
    owner: str | None,
    f: CostFilters,
    *,
    now: int | None = None,
) -> CostReport:
    from concurrency.async_work import compute

    now = int(now or time.time())
    start, end = f.dates(now)
    async with AsyncSession(engine) as s, s.begin():
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        rows, retained = await owned(s, who, owner, f)
        owners = [r.id for r in rows]
        labels = await _labels(s, rows, f.group)
        # Only retained traces were importable when this installation upgraded.
        first = await s.scalar(text("SELECT min(applied) FROM costhistory"))
        # No traffic was possible before registration. Only older workspaces
        # may have lost history to log expiry before the ledger was installed.
        history = calendar_floor(now)
        if first and any((r.registered_at or 0) < first - 30 * DAY for r in rows):
            history = max(history, first - 30 * DAY)
        raw_since = now // DAY * DAY - RAW_DAYS * DAY
        organization = who if owner is None else None
        current, archived = await _period(s, owners, organization, f, start, end)
        retained.update(archived.names)
        missing_detail = archived.partial or (bool(archived.names) and f.detail())
        previous = None
        prior = start - (min(end, now + 1) - start)
        if (
            not f.detail()
            and prior >= history
            and (prior >= raw_since or not prior % DAY)
            and prior < start
        ):
            prior_rows, earlier = await _period(
                s, owners, organization, f, prior, start
            )
            if not earlier.partial:
                previous = prior_rows
                retained.update(earlier.names)
        if f.group == "workspace":
            labels.update(retained)
    return await compute(
        build,
        f,
        now,
        start,
        end,
        labels,
        current,
        previous,
        history,
        raw_since,
        missing_detail,
        retained,
    )


async def refresh(engine: AsyncEngine, now: int | None = None, limit: int = 128) -> int:
    now = int(now or time.time())
    async with engine.begin() as connection:
        await connection.execute(
            text("""DELETE FROM costbucket WHERE
            (span=3600 AND bucket<:raw) OR (span=86400 AND bucket<:cutoff)"""),
            parameters={
                "raw": now // DAY * DAY - RAW_DAYS * DAY,
                "cutoff": calendar_floor(now),
            },
        )
        await connection.execute(
            text(
                "DELETE FROM retainedcost WHERE (span=3600 AND bucket<:raw) OR bucket<:cutoff"
            ),
            parameters={
                "raw": now // DAY * DAY - RAW_DAYS * DAY,
                "cutoff": calendar_floor(now),
            },
        )
        await connection.execute(
            text("DELETE FROM costperiod WHERE start<:cutoff"),
            parameters={"cutoff": calendar_floor(now)},
        )
        await connection.execute(
            text('DELETE FROM coststatement WHERE "end"<:cutoff'),
            parameters={"cutoff": calendar_floor(now)},
        )
        work = (
            await connection.execute(
                text("""SELECT owner,span,bucket FROM costbucket WHERE data IS NULL
              AND bucket+span<=:at ORDER BY bucket,span DESC LIMIT :limit"""),
                parameters={"at": now, "limit": limit},
            )
        ).all()
    for owner, span, bucket in work:
        async with engine.begin() as connection:
            # Lock the marker before reading. An overlapping write invalidates it again.
            params = {
                "owner": owner,
                "span": span,
                "start": bucket,
                "end": bucket + span,
            }
            if not await connection.scalar(
                text("""SELECT 1 FROM costbucket WHERE owner=:owner AND span=:span
                 AND bucket=:start AND data IS NULL FOR UPDATE SKIP LOCKED"""),
                params,
            ):
                continue
            await connection.execute(
                text(f"""
                WITH rows AS (SELECT {DIM_SELECT},{METRIC_SELECT} FROM costcall
                 WHERE owner=:owner AND created>=:start AND created<:end GROUP BY {BY_DIM})
                UPDATE costbucket SET data=(SELECT coalesce(jsonb_agg(r),'[]'::jsonb) FROM rows r)
                WHERE owner=:owner AND span=:span AND bucket=:start AND NOT EXISTS (
                   SELECT 1 FROM rows WHERE pending>0)
            """),
                parameters=params,
            )
    async with engine.begin() as connection:
        # Keep whole raw days until their final summary is durable.
        await connection.execute(
            text(
                """DELETE FROM costcall c WHERE c.created<:raw AND (
           c.created<:cutoff OR EXISTS(SELECT 1 FROM costbucket b WHERE b.owner=c.owner
             AND b.span=86400 AND b.bucket=floor(c.created/86400)::bigint*86400 AND b.data IS NOT NULL))"""
            ),
            parameters={
                "raw": now // DAY * DAY - RAW_DAYS * DAY,
                "cutoff": calendar_floor(now),
            },
        )
    return len(work)


async def answered(engine: AsyncEngine, owner: str) -> bool:
    """Whether a provider has ever completed a request in this workspace.

    Calls expire after RAW_DAYS. Daily totals don't record success, so an older
    total counts as an established workspace.
    """
    async with AsyncSession(engine) as s:
        found = await s.scalar(
            text("""SELECT EXISTS(SELECT 1 FROM costcall
                WHERE owner=:owner AND success)
                OR EXISTS(SELECT 1 FROM costbucket
                WHERE owner=:owner AND span=:day AND bucket<:raw)"""),
            {
                "owner": owner,
                "day": DAY,
                "raw": (int(time.time()) // DAY - RAW_DAYS) * DAY,
            },
        )
    return bool(found)

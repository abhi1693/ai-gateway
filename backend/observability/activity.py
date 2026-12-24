"""One read model for an account or one of its workspaces."""

import time
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from typing import Literal

from config.settings import Strict
from fastapi import HTTPException
from observability import rollups
from observability.aggregates import ActivityData, Breakdown, Totals
from sqlalchemy import BigInteger, NotNullable, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlmodel import col
from storage import database as db

Measure = Literal["tokens", "requests", "estimated_usd"]


class Usage(Strict):
    requests: int
    completed: int
    calls: int
    tokens: int
    reported: int
    estimated_usd: float | None
    priced: int
    subscriptions: int
    local: int = 0
    partial: int = 0
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cache_input: int
    decision_hits: int
    lookups: int
    retries: int


class UsagePoint(Usage):
    start: int


class ActivityGroup(Usage):
    name: str
    id: str | None
    workspace_id: str | None


class ModelPoint(Strict):
    requests: int
    tokens: int
    estimated_usd: float | None


class ModelActivity(ActivityGroup):
    trend: list[ModelPoint]


class ModelTotal(ModelPoint):
    name: str
    completed: int
    calls: int
    reported: int
    priced: int
    subscriptions: int = 0
    local: int = 0


class ActivityReport(Strict):
    as_of: float
    start: float
    current: Usage
    previous: Usage | None
    trend: list[UsagePoint]
    models: list[ModelActivity]
    model_totals: list[ModelTotal]
    tokens: list[ActivityGroup]
    workspaces: list[ActivityGroup]


def usage_model[T: Strict](model: type[T], counts: Totals, **fields: object) -> T:
    fields["estimated_usd"] = (
        counts["cost"] if counts["priced"] or counts["partial"] else None
    )
    for key in model.model_fields:
        if key not in fields:
            fields[key] = counts[key]
    return model.model_validate(fields)


def rank[K: (str, tuple[str, str])](
    groups: Mapping[K, Totals], measure: Measure
) -> list[K]:
    def key(name: K) -> tuple[float, float, K]:
        values = groups[name]
        if measure == "estimated_usd":
            value = values["cost"] if values["priced"] or values["partial"] else -1
        elif measure == "tokens" and not values["reported"]:
            value = -1
        else:
            value = values[measure]
        return (-value, -values["requests"], name)

    return sorted(groups, key=key)


type Series = defaultdict[int, Totals]


class Activity:
    def __init__(self, start: float, now: float, step: int) -> None:
        self.start = start
        self.step = step
        self.buckets = range(int(start) // step * step, int(now - 1e-6) + 1, step)
        self.current = Totals()
        self.previous = Totals()
        self.trend: Series = defaultdict(Totals)
        self.models: defaultdict[str, Totals] = defaultdict(Totals)
        self.series: defaultdict[str, Series] = defaultdict(lambda: defaultdict(Totals))
        self.tokens: defaultdict[tuple[str, str], Totals] = defaultdict(Totals)
        self.workspaces: defaultdict[str, Totals] = defaultdict(Totals)

    def merge(self, owner: str, at: float, usage: ActivityData) -> None:
        if at < self.start:
            self.previous.add(usage["total"])
            return
        bucket = int(at) // self.step * self.step
        self.current.add(usage["total"])
        self.trend[bucket].add(usage["total"])
        self.workspaces[owner].add(usage["total"])
        for name, c in usage["models"].items():
            self.models[name].add(c)
            self.series[name][bucket].add(c)
        for token, c in usage["tokens"].items():
            self.tokens[(owner, token)].add(c)

    def model_groups(self, keys: Sequence[str]) -> Iterator[ModelActivity]:
        # Retain all usage in the chart while bounding the number of series.
        visible: list[tuple[str | None, Totals, Series]] = [
            (key, self.models[key], self.series[key]) for key in keys[:8]
        ]
        if len(keys) > 8:
            remainder = Totals()
            trend: Series = defaultdict(Totals)
            for key in keys[8:]:
                remainder.add(self.models[key])
                for bucket, c in self.series[key].items():
                    trend[bucket].add(c)
            visible.append((None, remainder, trend))
        for name, counts, series in visible:
            yield usage_model(
                ModelActivity,
                counts,
                name=name or "Other models",
                id=name,
                workspace_id=None,
                trend=[usage_model(ModelPoint, series[b]) for b in self.buckets],
            )


async def collect(
    session: AsyncSession,
    owners: list[str],
    start: float,
    end: float,
    mode: str,
    result: Activity,
) -> None:
    # Raw rows at both ends, on either side of the comparison boundary,
    # and for invalidated or unfinished hours. A single snapshot prevents
    # a concurrent rollup from counting a row twice or losing it entirely.
    hour = db.MonitorHour
    row = db.RequestLog
    raw = select(
        col(row.owner),
        col(row.created),
        col(row.data),
        col(row.delivery),
        col(row.token_id),
    ).where(
        col(row.owner).in_(owners),
        col(row.created) >= start,
        col(row.created) < end,
        func.coalesce(col(row.data)["benchmark"].as_boolean(), False)
        == (mode == "evaluation"),
    )
    if result.step >= rollups.HOUR:
        complete = (
            col(hour.data)[mode]["activity"].is_not(None),
            col(hour.bucket) >= start,
            col(hour.bucket) + rollups.HOUR <= end,
            (col(hour.bucket) >= result.start)
            | (col(hour.bucket) + rollups.HOUR <= result.start),
        )
        stored = select(
            col(hour.owner), col(hour.bucket), col(hour.data)[mode]["activity"]
        ).where(col(hour.owner).in_(owners), *complete)
        async for owner, hour_start, usage in await session.stream(
            stored.execution_options(yield_per=64)
        ):
            result.merge(owner, hour_start, usage)
        bucket = (
            func.floor(col(row.created) / rollups.HOUR).cast(BigInteger) * rollups.HOUR
        )
        raw = raw.where(
            ~select(1)
            .where(
                col(hour.owner) == col(row.owner), col(hour.bucket) == bucket, *complete
            )
            .exists()
        )
    async for owner, at, data, delivery, token in await session.stream(
        raw.execution_options(yield_per=128)
    ):
        counts = Breakdown()
        counts.add(token, data, delivery)
        result.merge(owner, at, counts.dump())


async def report(
    engine: AsyncEngine,
    identity: str,
    workspace_id: str | None,
    period: str,
    mode: str,
    measure: Measure = "tokens",
) -> ActivityReport:
    now = time.time()
    duration = rollups.WINDOWS[period]
    start = now - duration
    result = Activity(start, now, rollups.STEPS[period])
    workspace = db.Workspace
    query = select(
        col(workspace.id),
        col(workspace.name),
        NotNullable(col(workspace.registered_at)),
    ).where(
        col(workspace.identity) == identity, col(workspace.registered_at).is_not(None)
    )
    if workspace_id is not None:
        query = query.where(col(workspace.id) == workspace_id)
    async with AsyncSession(engine) as s:
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        owned = (await s.execute(query)).all()
        if not owned:
            raise HTTPException(404, "Workspace not found")
        owners = {key: name for key, name, _ in owned}
        compare = (
            2 * duration <= rollups.RETENTION
            and min(registered for _, _, registered in owned) <= start - duration
        )
        await collect(
            s, list(owners), start - duration if compare else start, now, mode, result
        )
        top = rank(result.tokens, measure)[:10]
        token = db.ApiToken
        labels = (
            {
                (owner, tid): label
                for owner, tid, label in await s.execute(
                    select(col(token.owner), col(token.id), col(token.label)).where(
                        col(token.owner).in_(owners.keys()),
                        col(token.id).in_([tid for _, tid in top]),
                    )
                )
            }
            if top
            else {}
        )
    models = rank(result.models, measure)
    return ActivityReport(
        as_of=now,
        start=start,
        current=usage_model(Usage, result.current),
        previous=(
            usage_model(Usage, result.previous) if result.previous["requests"] else None
        ),
        trend=[
            usage_model(UsagePoint, result.trend[b], start=b) for b in result.buckets
        ],
        models=list(result.model_groups(models)),
        # A low-volume model can disappear into the chart's remainder. Keep
        # its exact totals available without sending a time series per model.
        model_totals=[
            usage_model(ModelTotal, result.models[name], name=name) for name in models
        ],
        tokens=[
            usage_model(
                ActivityGroup,
                result.tokens[key],
                name=labels[key],
                workspace_id=key[0],
                id=key[1],
            )
            for key in top
            if key in labels
        ],
        workspaces=[
            usage_model(
                ActivityGroup,
                result.workspaces[key],
                name=owners[key],
                workspace_id=key,
                id=key,
            )
            for key in rank(result.workspaces, measure)
        ],
    )

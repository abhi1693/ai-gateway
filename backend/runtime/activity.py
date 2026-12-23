"""One read model for an account or one of its workspaces."""

import time
from collections import Counter, defaultdict
from typing import Literal

import database as db
import rollups
from aggregates import Breakdown
from fastapi import HTTPException
from settings import Strict
from sqlalchemy import BigInteger, func, select
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col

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


def numbers(c):
    return {
        **{k: c[k] for k in Usage.model_fields if k != "estimated_usd"},
        "estimated_usd": c["cost"] if c["priced"] or c["partial"] else None,
    }


def rank(groups, measure):
    def key(name):
        values = groups[name]
        if measure == "estimated_usd":
            value = values["cost"] if values["priced"] or values["partial"] else -1
        elif measure == "tokens" and not values["reported"]:
            value = -1
        else:
            value = values[measure]
        return (-value, -values["requests"], name)

    return sorted(groups, key=key)


class Activity:
    def __init__(self, start, now, step):
        self.start = start
        self.step = step
        self.buckets = range(int(start) // step * step, int(now - 1e-6) + 1, step)
        self.current = Counter()
        self.previous = Counter()
        self.trend = defaultdict(Counter)
        self.models = defaultdict(Counter)
        self.series = defaultdict(lambda: defaultdict(Counter))
        self.tokens = defaultdict(Counter)
        self.workspaces = defaultdict(Counter)

    def merge(self, owner, at, usage):
        if at < self.start:
            self.previous.update(usage["total"])
            return
        bucket = int(at) // self.step * self.step
        self.current.update(usage["total"])
        self.trend[bucket].update(usage["total"])
        self.workspaces[owner].update(usage["total"])
        for name, c in usage["models"].items():
            self.models[name].update(c)
            self.series[name][bucket].update(c)
        for token, c in usage["tokens"].items():
            self.tokens[(owner, token)].update(c)

    def model_groups(self, keys):
        # Retain all usage in the chart while bounding the number of series.
        visible = [(key, self.models[key], self.series[key]) for key in keys[:8]]
        if len(keys) > 8:
            remainder = Counter()
            trend = defaultdict(Counter)
            for key in keys[8:]:
                remainder.update(self.models[key])
                for bucket, c in self.series[key].items():
                    trend[bucket].update(c)
            visible.append((None, remainder, trend))
        for key, counts, series in visible:
            yield ModelActivity(
                name=key or "Other models",
                id=key,
                workspace_id=None,
                **numbers(counts),
                trend=[
                    ModelPoint(
                        requests=c["requests"],
                        tokens=c["tokens"],
                        estimated_usd=c["cost"]
                        if c["priced"] or c["partial"]
                        else None,
                    )
                    for c in (series[b] for b in self.buckets)
                ],
            )


async def collect(session, owners, start, end, mode, result):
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
        row.owner.in_(owners),
        row.created >= start,
        row.created < end,
        func.coalesce(row.data["benchmark"].as_boolean(), False)
        == (mode == "evaluation"),
    )
    if result.step >= rollups.HOUR:
        complete = (
            col(hour.data)[mode]["activity"].is_not(None),
            hour.bucket >= start,
            hour.bucket + rollups.HOUR <= end,
            (hour.bucket >= result.start)
            | (hour.bucket + rollups.HOUR <= result.start),
        )
        stored = select(
            col(hour.owner), col(hour.bucket), col(hour.data)[mode]["activity"]
        ).where(col(hour.owner).in_(owners), *complete)
        async for owner, at, usage in await session.stream(
            stored.execution_options(yield_per=64)
        ):
            result.merge(owner, at, usage)
        bucket = func.floor(row.created / rollups.HOUR).cast(BigInteger) * rollups.HOUR
        raw = raw.where(
            ~select(1)
            .where(hour.owner == row.owner, hour.bucket == bucket, *complete)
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
    query = select(workspace.id, workspace.name, workspace.registered_at).where(
        workspace.identity == identity, workspace.registered_at.is_not(None)
    )
    if workspace_id is not None:
        query = query.where(workspace.id == workspace_id)
    async with db.AsyncSession(engine) as s:
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        owned = (await s.exec(query)).all()
        if not owned:
            raise HTTPException(404, "Workspace not found")
        owners = {key: name for key, name, _ in owned}
        compare = (
            2 * duration <= rollups.RETENTION
            and min(r.registered_at for r in owned) <= start - duration
        )
        await collect(
            s, list(owners), start - duration if compare else start, now, mode, result
        )
        top = rank(result.tokens, measure)[:10]
        token = db.ApiToken
        labels = (
            {
                (owner, tid): label
                for owner, tid, label in await s.exec(
                    select(token.owner, token.id, token.label).where(
                        token.owner.in_(owners.keys()),
                        token.id.in_([tid for _, tid in top]),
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
        current=Usage(**numbers(result.current)),
        previous=Usage(**numbers(result.previous))
        if result.previous["requests"]
        else None,
        trend=[UsagePoint(start=b, **numbers(result.trend[b])) for b in result.buckets],
        models=list(result.model_groups(models)),
        # A low-volume model can disappear into the chart's remainder. Keep
        # its exact totals available without sending a time series per model.
        model_totals=[
            ModelTotal(
                name=name,
                requests=c["requests"],
                completed=c["completed"],
                calls=c["calls"],
                reported=c["reported"],
                tokens=c["tokens"],
                priced=c["priced"],
                subscriptions=c["subscriptions"],
                local=c["local"],
                estimated_usd=c["cost"] if c["priced"] or c["partial"] else None,
            )
            for name in models
            for c in (result.models[name],)
        ],
        tokens=[
            ActivityGroup(
                name=labels[key],
                workspace_id=key[0],
                id=key[1],
                **numbers(result.tokens[key]),
            )
            for key in top
            if key in labels
        ],
        workspaces=[
            ActivityGroup(
                name=owners[key],
                workspace_id=key,
                id=key,
                **numbers(result.workspaces[key]),
            )
            for key in rank(result.workspaces, measure)
        ],
    )

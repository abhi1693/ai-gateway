"""Fast workspace summaries with raw journal fallbacks at window boundaries."""

from collections import defaultdict

import database as db
from aggregates import Aggregate, Breakdown, last_connection
from model_registry.measurements import Calls, consolidate
from sqlalchemy import and_, delete, literal, or_, select, text
from sqlmodel import col
from sqlmodel.ext.asyncio.session import AsyncSession

HOUR = 3600
RETENTION = 30 * 86400
STEPS = {"1h": 300, "24h": HOUR, "7d": 86400, "30d": 86400}
WINDOWS = {"1h": HOUR, "24h": 24 * HOUR, "7d": 7 * 86400, "30d": RETENTION}


def group_name(requested: str) -> str:
    account, slash, _ = requested.partition("/")
    return account + slash


class Groups:
    def __init__(self):
        self.total = Aggregate()
        self.targets = defaultdict(Aggregate)
        self.connections = defaultdict(Aggregate)

    def add(self, target, data, monitor, delivery):
        self.total.add(data, monitor, delivery)
        self.targets[group_name(target)].add(data, monitor, delivery)
        if name := last_connection(monitor):
            self.connections[name].add(data, monitor, delivery)

    def dump(self):
        return {
            "total": self.total.dump(),
            "targets": {name: v.dump() for name, v in self.targets.items()},
            "connections": {name: v.dump() for name, v in self.connections.items()},
        }

    def merge(self, row):
        self.total.merge(row["total"])
        for name, value in row["targets"].items():
            self.targets[name].merge(value)
        for name, value in row["connections"].items():
            self.connections[name].merge(value)


def activity(owner, start, end):
    table = db.RequestLog
    return (
        select(
            col(table.created),
            col(table.requested),
            col(table.data),
            col(table.monitor),
            col(table.delivery),
            col(table.token_id),
        )
        .where(table.owner == owner, table.created >= start, table.created < end)
        .execution_options(yield_per=250)
    )


async def refresh(engine, now, interrupted=0, *, limit=120):
    """Lock markers, not the live request rows. Process each hour atomically."""
    table = db.MonitorHour
    cutoff = now - RETENTION
    async with db.AsyncSession(engine) as session, session.begin():
        await session.exec(
            text("""
            INSERT INTO workerstatus(name, heartbeat, cleanup, interrupted)
            VALUES ('metadata',:now,:now,:n)
            ON CONFLICT (name) DO UPDATE SET heartbeat=excluded.heartbeat,
                cleanup=excluded.cleanup, interrupted=workerstatus.interrupted+excluded.interrupted
        """),
            params={"now": now, "n": interrupted},
        )
        await session.exec(delete(table).where(table.bucket < cutoff))
        keys = (
            await session.exec(
                select(table.owner, table.bucket)
                .where(col(table.data).is_(None), table.bucket + HOUR <= now)
                .order_by(table.bucket.desc(), table.owner)
                .limit(limit)
            )
        ).all()
    for owner, bucket in keys:
        async with db.AsyncSession(engine) as session, session.begin():
            marker = (
                await session.exec(
                    db.select(table)
                    .where(
                        table.owner == owner,
                        table.bucket == bucket,
                        col(table.data).is_(None),
                    )
                    .with_for_update(skip_locked=True)
                )
            ).first()
            if marker is None:
                continue
            registered = Calls()
            groups = {mode: (Groups(), Breakdown()) for mode in ("live", "evaluation")}
            async for (
                _,
                requested,
                data,
                monitor,
                delivery,
                token_id,
            ) in await session.stream(activity(owner, bucket, bucket + HOUR)):
                if data["outcome"] == "pending":
                    break
                group, usage = groups["evaluation" if data.get("benchmark") else "live"]
                usage.add(token_id, data, delivery)
                group.add(requested, data, monitor, delivery)
                if not data.get("benchmark"):
                    registered.add(data, monitor)
            else:
                marker.data = {
                    mode: {**group.dump(), "activity": usage.dump()}
                    for mode, (group, usage) in groups.items()
                }
                marker.data["live"]["offerings"] = registered.dump()
                marker.refreshed = now
    await consolidate(engine, now, cutoff, limit)


async def window(
    session: AsyncSession, owner: str, start: float, end: float, mode: str, step: int
) -> tuple[Groups, dict[int, Aggregate], int | None, int]:
    # The caller uses a repeatable-read snapshot. Each instant belongs to
    # exactly one source, even if feedback invalidates a bucket mid-read.
    table = db.MonitorHour
    totals = Groups()
    series = defaultdict(Aggregate)
    full_hours = []
    latest = None
    async for bucket, data, refreshed in await session.stream(
        select(col(table.bucket), col(table.data), col(table.refreshed))
        .where(
            literal(step >= HOUR),
            col(table.owner) == owner,
            col(table.bucket) >= start,
            col(table.bucket) + HOUR <= end,
            col(table.data).is_not(None),
        )
        .execution_options(yield_per=32)
    ):
        if data is None or refreshed is None:
            continue
        full_hours.append(bucket)
        latest = max(latest or 0, refreshed)
        totals.merge(data[mode])
        series[bucket // step * step].merge(data[mode]["total"])
    # Restrict the index scan to the raw gaps. Avoid applying a function to
    # every retained timestamp when just the two boundary hours are missing.
    gaps: list[tuple[float, float]] = []
    since = start
    for hour in sorted(full_hours):
        if since < hour:
            gaps.append((since, hour))
        since = hour + HOUR
    if since < end:
        gaps.append((since, end))
    if not gaps:
        return totals, series, latest, len(full_hours)
    query = activity(owner, gaps[0][0], gaps[-1][1])
    if len(gaps) > 1:
        created_at = col(db.RequestLog.created)
        query = query.where(
            or_(*(and_(created_at >= lo, created_at < hi) for lo, hi in gaps))
        )
    async for created, requested, data, monitor, delivery, _ in await session.stream(
        query
    ):
        if bool(data.get("benchmark")) != (mode == "evaluation"):
            continue
        totals.add(requested, data, monitor, delivery)
        series[int(created) // step * step].add(data, monitor, delivery)
    return totals, series, latest, len(full_hours)

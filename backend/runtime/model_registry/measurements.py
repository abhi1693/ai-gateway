"""Closed-hour provider measurements. Private events never leave the workspace."""

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Mapping, Sequence
from math import ceil
from typing import Any, TypedDict

from settings import Strict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession


class CounterRow(TypedDict):
    provider: str
    model_id: str
    offering: str
    operation: str
    role: str
    calls: int
    successes: int
    duration_ms: int
    histogram: list[int]


# Fixed per-bin upper bounds in milliseconds. The last bin is unbounded.
BOUNDS = (
    100,
    250,
    500,
    1000,
    2000,
    3000,
    5000,
    7500,
    10000,
    15000,
    30000,
    60000,
    120000,
    300000,
    600000,
)


class Activity(Strict):
    offering_id: str
    operation: str
    role: str
    calls: int
    successes: int
    average_ms: int
    p95_upper_ms: int | None
    through: int


class Calls:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str, str, str], CounterRow] = {}

    def add(self, data: Mapping[str, Any], monitor: Mapping[str, Any] | None) -> None:
        links = {(r["role"], r["index"]): r for r in (monitor or {}).get("calls", ())}
        for group in ("attempts", "auxiliary"):
            for i, call in enumerate(data.get(group, ())):
                role = call.get("role", "answer")
                link = links.get((role, i))
                if (
                    not call.get("dispatched")
                    or not link
                    or not link.get("offering_id")
                ):
                    continue
                if role not in ("answer", "classifier", "evaluator"):
                    continue
                # No lookup against today's workspace names. An unbound or old
                # trace can only contribute to existing workspace aggregates.
                key = (
                    link["provider_id"],
                    link["model_id"],
                    link["offering_id"],
                    link["operation"],
                    role,
                )
                if key not in self.rows:
                    self.rows[key] = {
                        "provider": key[0],
                        "model_id": key[1],
                        "offering": key[2],
                        "operation": key[3],
                        "role": role,
                        "calls": 0,
                        "successes": 0,
                        "duration_ms": 0,
                        "histogram": [0] * (len(BOUNDS) + 1),
                    }
                row = self.rows[key]
                elapsed = max(0, call["latency_ms"] - call.get("dispatch_ms", 0))
                row["calls"] += 1
                row["successes"] += int(call.get("success") is True)
                row["duration_ms"] += elapsed
                row["histogram"][bisect_left(BOUNDS, elapsed)] += 1

    def dump(self) -> list[CounterRow]:
        return list(self.rows.values())


# Both the private UI and the installation worker sum the same allowlisted
# counters. No joins to logs, jobs, account identifiers, costs or credentials.
def summed_counters() -> str:
    bins = ",".join(f"SUM(v.histogram[{i}])::bigint" for i in range(1, len(BOUNDS) + 2))
    return f"""sum(v.calls)::bigint AS calls,sum(v.successes)::bigint AS successes,
               sum(v.duration_ms)::bigint AS duration_ms,ARRAY[{bins}] AS histogram"""


def grouped(where: str) -> str:
    return f"""
        SELECT v.provider,v.model_id,v.offering,v.operation,v.role,{summed_counters()},max(h.bucket)+3600 AS through
        FROM monitorhour h CROSS JOIN LATERAL jsonb_to_recordset(h.data->'live'->'offerings')
            AS v(provider text,model_id text,offering text,operation text,role text,
                  calls bigint,successes bigint,duration_ms bigint,histogram bigint[])
        WHERE h.data IS NOT NULL AND {where}
        GROUP BY v.provider,v.model_id,v.offering,v.operation,v.role
    """


async def consolidate(engine: AsyncEngine, now: int, cutoff: int, limit: int) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM cataloghour WHERE bucket<:cutoff"), {"cutoff": cutoff}
        )
        await conn.execute(
            text("DELETE FROM catalogpending WHERE bucket<:cutoff"), {"cutoff": cutoff}
        )
        hours = (
            (
                await conn.execute(
                    text("""
            SELECT bucket FROM catalogpending WHERE bucket+3600<=:now
            ORDER BY bucket LIMIT :limit FOR UPDATE SKIP LOCKED
        """),
                    {"now": now, "limit": limit},
                )
            )
            .scalars()
            .all()
        )
        for hour in hours:
            params = {"hour": hour, "now": now}
            await conn.execute(
                text("DELETE FROM cataloghour WHERE bucket=:hour"), params
            )
            await conn.execute(
                text(
                    """
                INSERT INTO cataloghour
                SELECT :hour,provider,model_id,offering,operation,role,
                       calls,successes,duration_ms,histogram,:now
                FROM ("""
                    + grouped("h.bucket=:hour")
                    + ") AS combined"
                ),
                params,
            )
            await conn.execute(
                text("DELETE FROM catalogpending WHERE bucket=:hour"), params
            )


def upper_bound(histogram: Sequence[int]) -> int | None:
    left = ceil(sum(histogram) * 0.95)
    for upper, n in zip(BOUNDS, histogram):
        left -= n
        if left <= 0:
            return upper
    return None


async def workspace_activity(
    session: AsyncSession, owner: str, now: int
) -> dict[str, list[Activity]]:
    end = now // 3600 * 3600
    # A provider may repoint an alias. Do not attribute older calls under that
    # alias to the new release. The original tuple is retained in cataloghour.
    current = """
        h.owner=:owner AND h.bucket>=:start AND h.bucket<:end
        AND EXISTS (
            SELECT 1 FROM catalogoffering o
            WHERE o.revision=(SELECT revision FROM catalogstate)
                AND o.id=v.offering AND o.model_id=v.model_id AND o.provider=v.provider
        )
    """
    conn = await session.connection()
    rows = await conn.execute(
        text(grouped(current)),
        parameters={"owner": owner, "start": end - 7 * 86400, "end": end},
    )
    metrics: defaultdict[str, list[Activity]] = defaultdict(list)
    for row in rows:
        metrics[row.offering].append(
            Activity(
                offering_id=row.offering,
                operation=row.operation,
                role=row.role,
                calls=row.calls,
                successes=row.successes,
                average_ms=round(row.duration_ms / row.calls),
                p95_upper_ms=upper_bound(row.histogram),
                through=row.through,
            )
        )
    return metrics

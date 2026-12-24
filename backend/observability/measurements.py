"""Private, minute-bucketed inference counters. No payloads or IDs from replies."""

import time
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

from protocols import contracts
from sqlalchemy import func, inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession as SQLAlchemySession
from storage import database as db

if TYPE_CHECKING:
    from identity.token_policy import Meter
    from sqlmodel.ext.asyncio.session import AsyncSession

WINDOWS = {"5m": 300, "1h": 3600, "24h": 86400, "7d": 604800, "30d": 2592000}


def validate(content: object, schema: object) -> bool | None:
    return contracts.validate(content, schema)


class Observation:
    def __init__(self) -> None:
        self.start = time.monotonic()
        self.model: str | None = None
        self.reported_model: str | None = None
        self.dispatched: float | None = None
        self.first: float | None = None
        self.status = 0
        self.provider_status: int | None = None
        self.failure: str | None = None
        self.images = 0
        self.success = False
        self.structured = False
        self.valid: bool | None = None
        self.schema: object | None = None
        self.content: str | None = None
        self.fragments: list[str] = []
        self.length = 0
        self.finished: float | None = None

    def dispatch(self) -> None:
        self.dispatched = time.monotonic()

    def token(self) -> None:
        if self.first is None:
            self.first = time.monotonic()

    def fragment(self, content: object) -> None:
        if self.structured and isinstance(content, str):
            self.length += len(content)
            if self.length <= contracts.MAX_OUTPUT:
                self.fragments.append(content)
            else:
                self.fragments.clear()

    def completed(self, content: str | None = None) -> None:
        if content is None and self.fragments:
            content = "".join(self.fragments)
        self.fragments.clear()
        self.success = True
        self.finished = time.monotonic()
        if (
            self.structured
            and isinstance(content, str)
            and len(content) <= contracts.MAX_OUTPUT
        ):
            self.content = content

    def check_output(self) -> None:
        if self.content is not None:
            if self.valid is None:
                self.valid = validate(self.content, self.schema)
            self.content = None
            self.schema = None


def increment_sql(source: str = "") -> str:
    # PostgreSQL dialect INSERT ... ON CONFLICT statements don't participate
    # in SQLAlchemy's compilation cache. Compile a fixed shape once. Only
    # column names from our own mapped table appear in this SQL.
    table = inspect(db.ModelMinute).local_table
    columns = [c.name for c in table.columns]
    keys = [c.name for c in table.primary_key]
    totals = [f"{c} = modelminute.{c} + excluded.{c}" for c in columns if c not in keys]
    return (
        f"INSERT INTO modelminute ({', '.join(columns)}) "
        f"SELECT {', '.join(':sample_' + c for c in columns)} {source} "
        f"ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {', '.join(totals)}"
    )


INCREMENT = text(increment_sql())


def sample(meter: "Meter") -> dict[str, Any] | None:
    # Batch queue time must not influence live model rankings.
    if getattr(getattr(meter, "run", None), "batch", False):
        return None
    obs = meter.observation
    if not obs.model or obs.dispatched is None:
        return None
    stats = meter.stats
    inputs = stats.get("prompt_tokens", stats.get("input_tokens"))
    outputs = stats.get("completion_tokens", stats.get("output_tokens"))
    reported = all(type(v) is int and 0 <= v <= 10**10 for v in (inputs, outputs))
    values: dict[str, Any] = {
        "requests": 1,
        "success": int(obs.success),
        "timeouts": int(obs.status in (408, 504)),
        "limited": int(obs.status == 429),
        "duration": int(1000 * ((obs.finished or time.monotonic()) - obs.start)),
        "first_ms": int(1000 * (obs.first - obs.start)) if obs.first else 0,
        "first_count": int(obs.first is not None),
        "input_tokens": inputs if reported else 0,
        "output_tokens": outputs if reported else 0,
        "samples": int(reported),
        "queue_ms": int(1000 * (obs.dispatched - obs.start)),
        "structured": int(obs.structured),
        "valid": int(bool(obs.valid)),
        "checked_schema": int(obs.valid is not None),
    }
    values.update(
        owner=meter.owner,
        name=meter.connection,
        model=obs.model,
        minute=int(time.time()) // 60 * 60,
    )
    return {"sample_" + key: value for key, value in values.items()}


async def record(session: "AsyncSession", meter: "Meter") -> None:
    if values := sample(meter):
        await SQLAlchemySession.execute(session, INCREMENT, params=values)


async def summary(
    session: "AsyncSession",
    owner: str,
    now: int,
    *,
    targets: Collection[str] | None = None,
) -> dict[tuple[str, str], dict[str, dict[str, int | float]]]:
    periods = WINDOWS if targets is None else {"24h": WINDOWS["24h"]}
    table = inspect(db.ModelMinute).local_table
    cols = table.c
    totals = [
        func.sum(c).filter(cols.minute > now - seconds).label(c.name + "_" + window)
        for window, seconds in periods.items()
        for c in table.columns
        if not c.primary_key
    ]
    results = {}
    query = (
        select(cols.name, cols.model, *totals)
        .where(cols.owner == owner, cols.minute > now - max(periods.values()))
        .group_by(cols.name, cols.model)
    )
    if targets is not None:
        query = query.where(cols.name.in_(targets))
    for row in (await SQLAlchemySession.execute(session, query)).mappings():
        windows = {}
        for window in periods:
            values = {
                c.name: int(row[c.name + "_" + window] or 0)
                for c in table.columns
                if not c.primary_key
            }
            n = values["requests"]
            if not n:
                continue
            duration = values["duration"]
            samples = values["samples"]
            item: dict[str, int | float] = {
                "requests": n,
                "success_pct": 100 * values["success"] / n,
                "timeouts": values["timeouts"],
                "limited": values["limited"],
                "duration_ms": duration / n,
                "dispatch_ms": values["queue_ms"] / n,
                "samples": samples,
                "structured": values["structured"],
                "checked": values["checked_schema"],
                "unchecked": values["structured"] - values["checked_schema"],
                "invalid": values["checked_schema"] - values["valid"],
            }
            if values["first_count"]:
                item["first_ms"] = values["first_ms"] / values["first_count"]
            if values["checked_schema"]:
                item["structured_valid_pct"] = (
                    100 * values["valid"] / values["checked_schema"]
                )
            if samples:
                item.update(
                    input_tokens=values["input_tokens"],
                    output_tokens=values["output_tokens"],
                )
                if samples == n and duration:
                    item["output_per_second"] = (
                        1000 * values["output_tokens"] / duration
                    )
            windows[window] = item
        results[row["name"], row["model"]] = windows
    return results

"""Owner-only summaries for the alias detail page. No conversation data."""

import math
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from config.settings import Alias, Strict
from fastapi import HTTPException
from inference.execution import policy_id
from observability.aggregates import Aggregate, Metrics, terminal
from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

LIMIT = 2000


class Version(Strict):
    revision: int
    policy_id: str
    created: int | None
    alias: Alias


class Sample(Strict):
    requested: str
    trace_id: str
    created: int
    policy_id: str
    outcome: str
    model: str | None
    effort: str | None
    latency_ms: int
    tokens: int | None
    attempts: int
    accepted: bool | None
    variant: str | None = None
    benchmark: bool = False


class Report(Strict):
    policy_id: str
    days: int
    truncated: bool
    metrics: Metrics
    models: dict[str, Metrics]
    variants: dict[str, Metrics]
    versions: list[Version]
    recent: list[Sample]
    recommendations: list[str]


def interval(success: int, n: int) -> tuple[float, float]:
    # Wilson interval for a binary acceptance rate. Used only for review hints.
    z = 1.96
    mean = success / n
    centre = mean + z * z / (2 * n)
    width = z * math.sqrt((mean * (1 - mean) + z * z / (4 * n)) / n)
    return ((centre - width) / (1 + z * z / n), (centre + width) / (1 + z * z / n))


def regression(rows: Iterable[Mapping[str, Any]]) -> bool:
    """Use only the newest rated first attempts from the same experiment."""
    samples: dict[str, list[bool]] = {"control": [], "candidate": []}
    for row in rows:
        variant = row.get("variant")
        if (
            variant not in samples
            or len(samples[variant]) == 20
            or row.get("benchmark")
            or row.get("cache", {}).get("status") in {"HIT", "COALESCED"}
            or not row.get("attempts")
            or row["attempts"][0].get("step") != 0
        ):
            continue
        if row.get("retries") or row.get("outcome") == "failed":
            samples[variant].append(False)
        elif row.get("outcome") == "completed" and row.get("feedback"):
            samples[variant].append(row["feedback"]["accepted"])
    control, candidate = samples.values()
    return (
        len(control) == len(candidate) == 20
        and interval(sum(candidate), 20)[1] < interval(sum(control), 20)[0]
    )


def repeated_task(rows: list[dict[str, Any]]) -> bool:
    tasks: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if (
            row.get("task_id")
            and row.get("feedback")
            and row.get("decision_model")
            and row.get("attempts")
        ):
            tasks[row["task_id"]].append(row)
    for group in tasks.values():
        if (
            len(group) >= 20
            and len({row["attempts"][-1]["model"] for row in group}) == 1
            and interval(sum(row["feedback"]["accepted"] for row in group), len(group))[
                0
            ]
            > 0.8
        ):
            return True
    return False


def recommendations(rows: list[dict[str, Any]], alias: Alias) -> list[str]:
    rows = [
        row
        for row in rows
        if row.get("cache", {}).get("status") not in {"HIT", "COALESCED"}
    ]
    notes = []
    if alias.strategy == "canary":
        if any(r.get("variant") == "held" for r in rows):
            notes.append(
                "The router held back candidate traffic after a drop in acceptance. Inspect both groups before increasing traffic."
            )
        if not alias.trial_percent:
            notes.append("Candidate traffic is paused.")
    rated = [
        r["feedback"]["accepted"]
        for r in rows
        if r.get("feedback") and r["outcome"] == "completed"
    ]
    if len(rated) < 20:
        notes.append(
            "Collect at least 20 application ratings for this policy before comparing acceptance."
        )
    elif len(rated) >= 40:
        recent, previous = rated[:20], rated[20:40]
        if interval(sum(recent), 20)[1] < interval(sum(previous), 20)[0]:
            notes.append(
                "Acceptance fell across two groups of 20 ratings. Compare the latest failures against a previous version."
            )
    if alias.decision and repeated_task(rows):
        notes.append(
            "A repeated task consistently selected the same model. Benchmark an exact task rule to save classification calls."
        )
    if any(
        a.get("structured") and a.get("schema_valid") is None
        for r in rows
        for a in r["attempts"]
    ):
        notes.append(
            "Some structured responses could not be checked. Preflight the schema to see which constraints are supported."
        )
    return notes


def sample(row: dict[str, Any]) -> Sample:
    last = row["attempts"][-1] if row["attempts"] else {}
    return Sample(
        requested=row["requested"],
        trace_id=row["trace_id"],
        created=row["created"],
        policy_id=row.get("policy_id", "unversioned"),
        outcome=row["outcome"],
        model=last.get("model"),
        effort=last.get("effort"),
        latency_ms=row["elapsed_ms"],
        tokens=row.get("total_tokens"),
        attempts=sum(bool(a.get("dispatched", True)) for a in row["attempts"]),
        accepted=row.get("feedback", {}).get("accepted"),
        variant=row.get("variant"),
        benchmark=bool(row.get("benchmark")),
    )


def add_cohort(
    row: dict[str, Any],
    monitor: dict[str, Any] | None,
    delivery: dict[str, Any] | None,
    outcome: str,
    totals: Aggregate,
    models: defaultdict[str, Aggregate],
    variants: defaultdict[str, Aggregate],
    suggestions: list[dict[str, Any]],
) -> None:
    totals.add(row, monitor, delivery)
    if row.get("cache", {}).get("status") in {"HIT", "COALESCED"}:
        return
    if row["attempts"]:
        models[row["attempts"][-1]["model"]].add(row, monitor, delivery)
    if row.get("variant") in ("control", "candidate", "held"):
        variants[row["variant"]].add(row, monitor, delivery)
    if len(suggestions) < LIMIT:
        suggestions.append({**row, "outcome": outcome})


async def report(engine: AsyncEngine, owner: str, name: str, days: int) -> Report:
    async with AsyncSession(engine) as s:
        workspace = await db.require_workspace(s, owner)
        graph = db.configuration(workspace).aliases
        alias = graph.get(name)
        if not alias:
            raise HTTPException(404, "Unknown alias")
        fingerprint = policy_id(alias, graph)
        versions = []
        for row in await s.exec(
            select(db.AliasVersion)
            .where(db.AliasVersion.owner == owner, db.AliasVersion.name == name)
            .order_by(col(db.AliasVersion.revision).desc())
            .limit(20)
        ):
            previous = Alias.model_validate(row.data)
            versions.append(
                Version(
                    revision=row.revision,
                    policy_id=policy_id(previous, graph),
                    created=row.created,
                    alias=previous,
                )
            )
        if not versions or versions[0].policy_id != fingerprint:
            versions.insert(
                0,
                Version(
                    revision=workspace.revision,
                    policy_id=fingerprint,
                    created=None,
                    alias=alias,
                ),
            )
        # Stream the complete window. Keep only a bounded sample for qualitative
        # suggestions, separate from the overall counts and latency distributions.
        totals = Aggregate()
        models: defaultdict[str, Aggregate] = defaultdict(Aggregate)
        variants: defaultdict[str, Aggregate] = defaultdict(Aggregate)
        suggestions: list[dict[str, Any]] = []
        recent: list[Sample] = []
        record = db.RequestLog
        # Show parent executions in the recent activity of internal aliases.
        # Keep the historical policy and quality cohort tied to the entry
        # alias. Never charge a delegated request to two quality cohorts.
        delegated = (
            select(record.trace_id)
            .where(
                record.owner == owner,
                record.created >= time.time() - days * 86400,
                record.requested != name,
                col(record.monitor)["calls"].contains([{"alias_path": [name]}]),
            )
            .order_by(col(record.created).desc(), col(record.trace_id).desc())
            .limit(30)
        )
        query = (
            select(record.requested, record.data, record.monitor, record.delivery)
            .where(
                record.owner == owner,
                or_(col(record.requested) == name, col(record.trace_id).in_(delegated)),
                record.created >= time.time() - days * 86400,
            )
            .order_by(col(record.created).desc(), col(record.trace_id).desc())
            .execution_options(yield_per=250)
        )
        async for requested, row, monitor, delivery in await s.stream(query):
            outcome = terminal(row, delivery)
            if len(recent) < 30:
                recent.append(
                    sample(
                        {
                            **row,
                            "requested": requested,
                            "outcome": outcome,
                            "elapsed_ms": (delivery or {}).get(
                                "elapsed_ms", row["elapsed_ms"]
                            ),
                        }
                    )
                )
            if (
                requested != name
                or row.get("policy_id") != fingerprint
                or outcome == "pending"
                or row.get("benchmark")
            ):
                continue
            add_cohort(
                row, monitor, delivery, outcome, totals, models, variants, suggestions
            )
    return Report(
        policy_id=fingerprint,
        days=days,
        truncated=False,
        metrics=totals.metrics(),
        models={model: value.metrics() for model, value in models.items()},
        versions=versions,
        variants={name: value.metrics() for name, value in variants.items()},
        recent=recent,
        recommendations=recommendations(suggestions, alias),
    )

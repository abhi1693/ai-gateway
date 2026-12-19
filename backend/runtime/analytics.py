"""Owner-only summaries for the route detail page. No conversation data."""

import math
import time
from collections import defaultdict

import database as db
from execution import policy_id
from fastapi import HTTPException
from settings import Route, Strict

LIMIT = 2000


class Version(Strict):
    revision: int
    policy_id: str
    created: int | None
    route: Route


class Metrics(Strict):
    requests: int
    completed: int
    retries: int
    recovered: int
    timed_out: int
    cancelled: int
    checked: int
    invalid: int
    unchecked: int
    rated: int
    accepted: int
    p50_ms: int | None
    p95_ms: int | None
    p99_ms: int | None
    p95_router_ms: int | None
    decision_hits: int
    unknown_usage: int
    tokens: int
    cached_input_tokens: int
    reasoning_tokens: int
    classifier_tokens: int
    evaluator_tokens: int
    web_operations: int
    searches: int
    usage_estimate_usd: float | None
    tokens_per_accepted: float | None
    usd_per_accepted: float | None


class Sample(Strict):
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


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values) * fraction) - 1] if values else None


def metrics(rows):
    finished = [r for r in rows if r["outcome"] == "completed"]
    answered = [r for r in finished if r.get("feedback")]
    accepted = sum(r["feedback"]["accepted"] for r in answered)
    times = [r["elapsed_ms"] for r in finished]
    overhead = []
    attempts = [a for r in rows for a in r["attempts"] if a.get("dispatched")]
    auxiliary = [a for r in rows for a in r["auxiliary"] if a.get("dispatched")]
    calls = attempts + auxiliary
    for r in finished:
        upstream = sum(
            max(0, c["latency_ms"] - c["dispatch_ms"])
            for c in r["attempts"] + r["auxiliary"]
            if "dispatch_ms" in c
        )
        overhead.append(max(0, r["elapsed_ms"] - upstream))
    checked = [a for a in attempts if a.get("schema_valid") is not None]
    tokens = sum(a.get("tokens") or 0 for a in calls)
    unknown = sum(r.get("total_tokens") is None for r in rows)
    cost = (
        sum(r["usage_estimate_usd"] for r in rows)
        if rows and all(r.get("usage_estimate_usd") is not None for r in rows)
        else None
    )
    # A sparse opt-in sample cannot establish a denominator for the whole route.
    complete_feedback = accepted and len(answered) == len(finished)
    return Metrics(
        requests=len(rows),
        completed=len(finished),
        retries=sum(r.get("retries", 0) for r in rows),
        recovered=sum(bool(r.get("retries")) for r in finished),
        timed_out=sum(r.get("status") == 504 for r in rows),
        cancelled=sum(r["outcome"] == "cancelled" for r in rows),
        checked=len(checked),
        invalid=sum(not a["schema_valid"] for a in checked),
        unchecked=sum(bool(a.get("structured")) for a in attempts) - len(checked),
        rated=len(answered),
        accepted=accepted,
        p50_ms=percentile(times, 0.5),
        p95_ms=percentile(times, 0.95),
        p99_ms=percentile(times, 0.99),
        p95_router_ms=percentile(overhead, 0.95),
        decision_hits=sum(r.get("decision_cache") == "hit" for r in rows),
        unknown_usage=unknown,
        tokens=tokens,
        cached_input_tokens=sum(
            a["usage"].get("prompt_tokens_details", {}).get("cached_tokens", 0)
            for a in calls
        ),
        reasoning_tokens=sum(
            a["usage"].get("completion_tokens_details", {}).get("reasoning_tokens", 0)
            for a in calls
        ),
        classifier_tokens=sum(
            a.get("tokens") or 0 for a in auxiliary if a["role"] == "classifier"
        ),
        evaluator_tokens=sum(
            a.get("tokens") or 0 for a in auxiliary if a["role"] == "evaluator"
        ),
        web_operations=sum(a["web_operations"] for a in attempts),
        searches=sum(a["searches"] for a in attempts),
        usage_estimate_usd=cost,
        tokens_per_accepted=tokens / accepted
        if complete_feedback and not unknown
        else None,
        usd_per_accepted=cost / accepted
        if complete_feedback and cost is not None
        else None,
    )


def interval(success, n):
    # Wilson interval for a binary acceptance rate. Used only for review hints.
    z = 1.96
    mean = success / n
    centre = mean + z * z / (2 * n)
    width = z * math.sqrt((mean * (1 - mean) + z * z / (4 * n)) / n)
    return ((centre - width) / (1 + z * z / n), (centre + width) / (1 + z * z / n))


def regression(rows):
    """Use only the newest rated first attempts from the same experiment."""
    samples = {"control": [], "candidate": []}
    for row in rows:
        variant = row.get("variant")
        if (
            variant not in samples
            or len(samples[variant]) == 20
            or row.get("benchmark")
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


def recommendations(rows, route):
    notes = []
    if route.strategy == "canary":
        if any(r.get("variant") == "held" for r in rows):
            notes.append(
                "The router held back candidate traffic after a drop in acceptance. Inspect both groups before increasing traffic."
            )
        if not route.trial_percent:
            notes.append(
                "Candidate traffic is paused. Simulate both paths before raising the percentage."
            )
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
    if route.decision:
        tasks = defaultdict(list)
        for r in rows:
            if (
                r.get("task_id")
                and r.get("feedback")
                and r.get("decision_model")
                and r.get("attempts")
            ):
                tasks[r["task_id"]].append(r)
        for group in tasks.values():
            if (
                len(group) >= 20
                and len({r["attempts"][-1]["model"] for r in group}) == 1
                and interval(sum(r["feedback"]["accepted"] for r in group), len(group))[
                    0
                ]
                > 0.8
            ):
                notes.append(
                    "A repeated task consistently selected the same model. Benchmark an exact task rule to save classification calls."
                )
                break
    if any(
        a.get("structured") and a.get("schema_valid") is None
        for r in rows
        for a in r["attempts"]
    ):
        notes.append(
            "Some structured responses could not be checked. Preflight the schema to see which constraints are supported."
        )
    return notes


def sample(row):
    last = row["attempts"][-1] if row["attempts"] else {}
    return Sample(
        trace_id=row["trace_id"],
        created=row["created"],
        policy_id=row["policy_id"],
        outcome=row["outcome"],
        model=last.get("model"),
        effort=last.get("effort"),
        latency_ms=row["elapsed_ms"],
        tokens=row.get("total_tokens"),
        attempts=len(row["attempts"]),
        accepted=row.get("feedback", {}).get("accepted"),
        variant=row.get("variant"),
        benchmark=bool(row.get("benchmark")),
    )


def report(engine, owner, name, days):
    with db.Session(engine) as s:
        workspace = s.get(db.Workspace, owner)
        route = db.configuration(workspace).routes.get(name)
        if not route:
            raise HTTPException(404, "Unknown route")
        fingerprint = policy_id(route)
        versions = []
        for row in s.exec(
            db.select(db.RouteVersion)
            .where(db.RouteVersion.owner == owner, db.RouteVersion.name == name)
            .order_by(db.RouteVersion.revision.desc())
            .limit(20)
        ):
            previous = Route.model_validate(row.data)
            versions.append(
                Version(
                    revision=row.revision,
                    policy_id=policy_id(previous),
                    created=row.created,
                    route=previous,
                )
            )
        if not versions or versions[0].policy_id != fingerprint:
            versions.insert(
                0,
                Version(
                    revision=workspace.revision,
                    policy_id=fingerprint,
                    created=None,
                    route=route,
                ),
            )
        items = list(
            s.exec(
                db.select(db.RequestLog.data)
                .where(
                    db.RequestLog.owner == owner,
                    db.RequestLog.requested == "route/" + name,
                    db.RequestLog.created >= time.time() - days * 86400,
                )
                .order_by(db.RequestLog.created.desc())
                .limit(LIMIT + 1)
            )
        )
    rows = [
        r
        for r in items[:LIMIT]
        if r["policy_id"] == fingerprint
        and r["outcome"] != "pending"
        and not r.get("benchmark")
    ]
    groups = defaultdict(list)
    for r in rows:
        if r["attempts"]:
            groups[r["attempts"][-1]["model"]].append(r)
    return Report(
        policy_id=fingerprint,
        days=days,
        truncated=len(items) > LIMIT,
        metrics=metrics(rows),
        models={model: metrics(group) for model, group in groups.items()},
        versions=versions,
        variants={
            v: metrics([r for r in rows if r.get("variant") == v])
            for v in ("control", "candidate", "held")
            if any(r.get("variant") == v for r in rows)
        },
        recent=[sample(r) for r in items[:30]],
        recommendations=recommendations(rows, route),
    )

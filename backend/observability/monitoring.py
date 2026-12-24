"""Account and workspace monitoring. Restrict ownership in SQL before decoding any records."""

import time
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from api.errors import error_response
from config.settings import Name, Strict
from fastapi import FastAPI, HTTPException, Query, Response, params
from inference.failover import FailoverSummary
from inference.pool import Pool
from model_registry.choices import model_choices
from observability import activity, rollups
from observability.aggregates import (
    Aggregate,
    Latencies,
    MonitoringTotals,
    last_connection,
    terminal,
)
from observability.analytics import interval
from observability.connection_usage import Quota
from observability.telemetry import PHASES
from observability.timeline import recorded_steps
from protocols.chat_protocol import provider_hint
from providers.provider_errors import ProviderError
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import ColumnElement, and_, case, cast, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import Mapped, aliased
from sqlmodel import col
from sqlmodel import select as select_rows
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import Select, SelectOfScalar
from storage import database as db
from storage import job_store

type Scope = str | SelectOfScalar[str]
type LogQuery = Select[db.RequestLog, str]
Window = Literal["1h", "24h", "7d", "30d"]
Traffic = Literal["live", "evaluation"]
TraceId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Outcome = Literal[
    "pending",
    "completed",
    "recovered",
    "failed",
    "deadline",
    "cancelled",
    "interrupted",
]


class Change(Strict):
    name: str
    current: MonitoringTotals
    previous: MonitoringTotals | None
    warnings: list[str]


class Point(Strict):
    start: int
    requests: int
    completed: int
    failed: int
    p95_ms: int | None


class Capacity(Strict):
    name: str
    active: int
    limit: int | None
    quota: Quota | None
    exhausted: bool | None


class Reset(Strict):
    at: int
    outcome: str


class QueueStatus(Strict):
    queued: int
    running: int
    cancelling: int
    oldest_seconds: int
    overdue: int


class Overview(Strict):
    as_of: float
    start: float
    period: Window
    mode: Traffic
    summarized_hours: int
    last_rollup: int | None
    available_since: int | None
    latency: dict[str, Latencies]
    current: MonitoringTotals
    previous: MonitoringTotals | None
    trend: list[Point]
    targets: list[Change]
    connections: list[Change]
    capacity: list[Capacity]
    resets: list[Reset]
    projects: dict[str, int]
    project_limits: dict[str, int]
    queue: QueueStatus


class LogChoices(Strict):
    targets: list[str]
    connections: list[str]
    models: list[str]


async def log_choices(
    engine: AsyncEngine, who: str, owner: str | None, period: Window, mode: Traffic
) -> LogChoices:
    # The catalog covers providers without recent calls. Retained log IDs
    # stay searchable after an account is renamed or a model is delisted.
    owners = db.owned_workspaces(who)
    if owner:
        owners = owners.where(col(db.Workspace.id) == owner)
    async with AsyncSession(engine) as s, s.begin():
        configs = (
            await s.exec(
                select_rows(col(db.Workspace.id), col(db.Workspace.config)).where(
                    col(db.Workspace.id).in_(owners)
                )
            )
        ).all()
        if owner and not configs:
            raise HTTPException(404, "Workspace not found")
        catalog = await model_choices(s, who, owner, configs=configs)
        models = {m for entries in catalog.values() for m in entries}
        connections = set()
        targets = set()
        for _, cfg in configs:
            connections.update(cfg.get("providers", {}))
            connections.update(cfg.get("accounts", {}))
            targets.update(cfg.get("aliases", {}))

        row = db.RequestLog
        window = (
            col(row.owner).in_(owners),
            col(row.created) >= time.time() - rollups.WINDOWS[period],
            func.coalesce(col(row.data)["benchmark"].as_boolean(), False)
            == (mode == "evaluation"),
        )
        data = cast(col(row.data), JSONB)
        # Extract only bounded filter fields in PostgreSQL, never entire traces.
        calls = (
            select(
                func.jsonb_array_elements(
                    func.coalesce(data["attempts"], cast([], JSONB), type_=JSONB)
                    + func.coalesce(data["auxiliary"], cast([], JSONB), type_=JSONB),
                    type_=JSONB,
                ).label("item")
            )
            .where(*window)
            .subquery()
            .c.item
        )
        for model, reported in await s.exec(
            select_rows(
                calls["model"].as_string(), calls["reported_model"].as_string()
            ).distinct()
        ):
            models.update(v for v in (model, reported) if v and len(v) <= 256)
        links = (
            select(
                col(row.requested),
                func.jsonb_array_elements(
                    col(row.monitor)["calls"],
                    type_=JSONB,
                ).label("item"),
            )
            .where(*window)
            .subquery()
            .c
        )
        for requested, connection in await s.exec(
            select_rows(
                links.requested,
                links.item["connection"].as_string(),
            ).distinct()
        ):
            if connection:
                connections.add(connection)
            targets.add(rollups.group_name(requested))
    targets.update(k + "/" for k in connections)
    return LogChoices(
        targets=sorted(targets),
        connections=sorted(connections),
        models=sorted(models),
    )


class QueryFields(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    period: Window = "24h"
    mode: Traffic = "live"
    target: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,48}/?$")
    connection: Name | None = None
    model: str | None = Field(None, min_length=1, max_length=256)
    token_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,80}$")
    request_id: str | None = Field(None, pattern=r"^[a-f0-9]{16}$")
    trace_id: TraceId | None = None
    policy_id: str | None = Field(None, pattern=r"^[a-f0-9]{1,64}$")
    revision: int | None = Field(None, ge=0, le=2**53)
    variant: Literal["control", "candidate", "held"] | None = None
    outcome: Outcome | None = None
    feedback: Literal["accepted", "rejected", "unrated"] | None = None
    validation: Literal["invalid", "valid", "unchecked"] | None = None
    reason: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    stream: bool | None = None
    min_ms: int | None = Field(None, ge=0, le=86400000)
    cursor: TraceId | None = None
    limit: int = Field(25, ge=1, le=100)


class AccountLogFields(QueryFields):
    workspace_id: TraceId | None = None


class Job(Strict):
    cache_status: str | None = None
    cache_reason: str | None = None
    failover: FailoverSummary | None = None
    workspace_id: str
    input_tokens: int | None
    output_tokens: int | None
    trace_id: str
    request_id: str | None
    created: float
    requested: str
    token_id: str
    token_label: str
    policy_id: str | None
    revision: int | None
    variant: str | None
    evaluation: bool
    outcome: str
    status: int | None
    http_status: int | None
    provider_status: int | None
    provider_error: ProviderError | None = None
    sent: bool | None
    streaming: bool | None
    queue_wait_ms: int | None
    model: str | None
    connection: str | None
    effort: str | None
    duration_ms: int | None
    tokens: int | None
    estimated_usd: float | None
    attempts: int
    retries: int
    validation: str | None
    accepted: bool | None
    reason: str | None
    error: str | None


class Span(Strict):
    name: str
    start_ms: int
    duration_ms: int


class Call(Strict):
    fallback: bool = False
    session_affinity: bool = False
    failure: str | None = None
    circuit: str | None = None
    cooldown_seconds: int | None = None
    slow: bool = False
    provider_id: str | None = None
    model_id: str | None = None
    offering_id: str | None = None
    operation: str | None = None
    catalog_revision: str | None = None
    role: str
    model: str
    reported_model: str | None
    connection: str | None
    target: str | None
    alias_path: list[str]
    start_ms: int | None
    duration_ms: int | None
    first_token_ms: int | None
    dispatched: bool
    success: bool | None
    status: int | None
    provider_status: int | None
    effort: str | None
    validation: str | None
    schema_valid: bool | None
    tokens: int | None
    estimated_usd: float | None
    searches: int
    web_operations: int
    generated_images: int | None
    input_tokens: int | None
    output_tokens: int | None
    reasoning_tokens: int | None
    cached_tokens: int | None


class LogEntry(Job):
    calls: list[Call]


class Jobs(Strict):
    items: list[LogEntry]
    next_cursor: str | None
    as_of: float


class Detail(Strict):
    job: Job
    phases: list[Span]
    calls: list[Call]
    decision_cache: str | None
    strategy: str | None
    task_rule: bool
    first_output_ms: int | None
    recommendation: str
    reset_decisions: list[str]


def warnings(now: MonitoringTotals, before: MonitoringTotals | None) -> list[str]:
    notes = []
    if before:
        if (
            all(m.rated >= 20 and m.rated >= m.completed * 0.8 for m in (now, before))
            and interval(now.accepted, now.rated)[1]
            < interval(before.accepted, before.rated)[0]
        ):
            notes.append(
                "Application acceptance fell. Compare rejection reasons and policy versions."
            )
        if (
            min(now.checked, before.checked) >= 20
            and interval(now.invalid, now.checked)[0]
            > interval(before.invalid, before.checked)[1]
        ):
            notes.append(
                "More schema checks failed. Review invalid attempts and escalation."
            )
    return notes


def changes(
    current: Mapping[str, Aggregate], previous: Mapping[str, Aggregate]
) -> list[Change]:
    items = []
    for name, value in current.items():
        now = value.totals()
        before = previous[name].totals() if name in previous else None
        items.append(
            Change(
                name=name, current=now, previous=before, warnings=warnings(now, before)
            )
        )

    def increase(item: Change) -> float:
        before, after = item.previous, item.current
        if not before or not before.requests or not after.requests:
            return -2
        return before.completed / before.requests - after.completed / after.requests

    return sorted(
        items,
        key=lambda x: (
            not x.warnings,
            -increase(x),
            -(x.current.requests - x.current.completed),
            -x.current.requests,
            x.name,
        ),
    )


def is_exhausted(quota: Quota | None, now: float) -> bool | None:
    if not quota or now - quota.checked_at >= 300:
        return None
    windows = [w for w in quota.windows if w.resets_at is None or w.resets_at > now]
    if quota.ordinary_usage_allowed is False:
        return True
    if any(
        (w.used_percent is not None and w.used_percent >= 100) or w.remaining == 0
        for w in windows
    ):
        return True
    if any(w.used_percent is not None or w.remaining is not None for w in windows):
        return False
    return None


async def capacity(
    s: AsyncSession, owner: str, pool: Pool | None, now: float
) -> tuple[list[Capacity], dict[str, int], dict[str, int]]:
    config = db.configuration(await db.require_workspace(s, owner))
    table = db.AdmissionLease

    async def count(
        column: Mapped[str | None],
    ) -> dict[str, int]:
        counts = (
            await s.exec(
                select_rows(column, func.count())
                .where(
                    col(table.owner) == owner,
                    col(table.expires) > now,
                    column.is_not(None),
                )
                .group_by(column)
            )
        ).all()
        return {name: total for name, total in counts if name is not None}

    active = await count(col(table.connection))
    usage = {
        u.name: u.activity.get("quota")
        for u in await s.exec(
            select_rows(db.ConnectionUsage).where(
                col(db.ConnectionUsage.owner) == owner
            )
        )
    }
    accounts = {a.name: a for a in pool.accounts} if pool else {}
    rows = []
    for name in sorted(set(config.providers) | set(config.accounts)):
        account = accounts.get(name)
        saved = account.usage_report if account else usage.get(name)
        quota = Quota.model_validate(saved) if saved else None
        rows.append(
            Capacity(
                name=name,
                active=max(active.get(name, 0), account.active if account else 0),
                limit=(
                    config.providers[name].concurrency
                    if name in config.providers
                    else None
                ),
                quota=quota,
                exhausted=is_exhausted(quota, now),
            )
        )
    return (
        rows,
        await count(col(table.project)),
        {name: project.concurrency for name, project in config.projects.items()},
    )


async def overview(
    engine: AsyncEngine,
    owner: str,
    period: Window = "24h",
    mode: Traffic = "live",
    pool: Pool | None = None,
    *,
    now: float | None = None,
) -> Overview:
    now = now if now is not None else time.time()
    duration = rollups.WINDOWS[period]
    step = rollups.STEPS[period]
    start = now - duration
    async with AsyncSession(engine) as s:
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        current, series, latest, hours = await rollups.window(
            s, owner, start, now, mode, step
        )
        previous = None
        registered = (await db.require_workspace(s, owner)).registered_at
        if 2 * duration <= rollups.RETENTION and (
            not registered or registered <= start - duration
        ):
            previous = (
                await rollups.window(s, owner, start - duration, start, mode, step)
            )[0]
        rows, projects, project_limits = await capacity(s, owner, pool, now)
        queue = await job_store.stats(await s.connection(), now, owner=owner)
        resets = [
            Reset(at=at, outcome=outcome)
            for at, outcome in await s.exec(
                select_rows(col(db.ResetAttempt.at), col(db.ResetAttempt.outcome))
                .where(
                    col(db.ResetAttempt.owner) == owner,
                    col(db.ResetAttempt.at) >= start,
                )
                .order_by(col(db.ResetAttempt.at).desc())
                .limit(10)
            )
        ]
    trend = []
    for timestamp in range(int(start) // step * step, int(now - 1e-6) + 1, step):
        m = series[timestamp].totals()
        trend.append(
            Point(
                start=timestamp,
                requests=m.requests,
                completed=m.completed,
                failed=m.requests - m.completed,
                p95_ms=m.p95_ms,
            )
        )
    return Overview(
        as_of=now,
        start=start,
        period=period,
        mode=mode,
        summarized_hours=hours,
        last_rollup=latest,
        available_since=registered,
        latency=current.total.latencies(),
        current=current.total.totals(),
        previous=(
            previous.total.totals()
            if previous and previous.total.counts["requests"]
            else None
        ),
        trend=trend,
        targets=changes(current.targets, previous.targets if previous else {}),
        connections=changes(
            current.connections, previous.connections if previous else {}
        ),
        capacity=rows,
        queue=QueueStatus(**queue),
        resets=resets,
        projects=projects,
        project_limits=project_limits,
    )


def entry(log: db.RequestLog, label: str) -> Job:
    data = log.data
    delivery = log.delivery or {}
    monitor = log.monitor or {}
    answers = data.get("attempts", [])
    last = answers[-1] if answers else {}
    rating = data.get("feedback", {})
    outcome = terminal(data, delivery)
    error = delivery.get("error") or monitor.get("error")
    validation = last.get("validation")
    if not validation and last.get("schema_valid") is not None:
        validation = "passed" if last["schema_valid"] else "schema_mismatch"
    usage = [
        x.get("usage") or {}
        for x in answers + data.get("auxiliary", [])
        if x.get("dispatched")
    ]

    cache = data.get("cache", {})

    def total(key: str, alternate: str) -> int | None:
        if cache.get("status") in {"HIT", "COALESCED"}:
            return 0
        if not usage:
            return None
        result = 0
        for item in usage:
            value = item.get(key, item.get(alternate))
            if value is None:
                return None
            result += value
        return result

    return Job(
        cache_status=cache.get("status"),
        cache_reason=cache.get("reason"),
        failover=data.get("failover"),
        workspace_id=log.owner,
        input_tokens=total("prompt_tokens", "input_tokens"),
        output_tokens=total("completion_tokens", "output_tokens"),
        trace_id=log.trace_id,
        request_id=monitor.get("request_id"),
        created=log.created,
        requested=log.requested,
        token_id=log.token_id,
        token_label=label,
        policy_id=data.get("policy_id"),
        revision=data.get("policy_revision"),
        variant=data.get("variant"),
        evaluation=bool(data.get("benchmark")),
        outcome=outcome,
        status=data.get("status"),
        http_status=delivery.get("status"),
        provider_status=monitor.get("provider_status") if outcome == "failed" else None,
        provider_error=monitor.get("provider_error") if outcome == "failed" else None,
        sent=delivery.get("sent"),
        streaming=monitor.get("streaming"),
        queue_wait_ms=monitor.get("queue_wait_ms"),
        model=last.get("reported_model") or last.get("model"),
        connection=last_connection(monitor),
        effort=last.get("effort"),
        duration_ms=(
            delivery.get("elapsed_ms", data.get("elapsed_ms"))
            if outcome != "pending"
            else None
        ),
        tokens=data.get("total_tokens"),
        estimated_usd=data.get("usage_estimate_usd"),
        attempts=sum(bool(call.get("dispatched")) for call in answers),
        retries=data.get("retries", 0),
        validation=validation,
        accepted=rating.get("accepted"),
        reason=rating.get("reason"),
        error=error if outcome not in ("completed", "pending") else None,
    )


def call_details(row: db.RequestLog) -> list[Call]:
    monitor = row.monitor or {}
    answers = row.data.get("attempts", [])
    auxiliary = row.data.get("auxiliary", [])
    links = {(item["role"], item["index"]): item for item in monitor.get("calls", [])}
    calls = []
    for group in (answers, auxiliary):
        for index, item in enumerate(group):
            role = item.get("role", "answer")
            link = links.get((role, index), {})
            usage = item.get("usage") or {}
            start = link.get("start_ms")
            offset = item.get("dispatch_ms", 0)
            duration = item.get("latency_ms")
            calls.append(
                Call(
                    fallback=item.get("fallback", False),
                    session_affinity=item.get("session_affinity", False),
                    failure=item.get("failure") or item.get("error"),
                    circuit=item.get("circuit"),
                    cooldown_seconds=item.get("cooldown_seconds"),
                    slow=item.get("slow", False),
                    role=role,
                    model=item["model"],
                    reported_model=item.get("reported_model"),
                    connection=link.get("connection"),
                    provider_id=link.get("provider_id"),
                    model_id=link.get("model_id"),
                    offering_id=link.get("offering_id"),
                    operation=link.get("operation"),
                    catalog_revision=link.get("catalog_revision"),
                    target=link.get("target"),
                    alias_path=link.get("alias_path", item.get("alias_path", [])),
                    start_ms=start + offset if start is not None else None,
                    duration_ms=(
                        max(0, duration - offset) if duration is not None else None
                    ),
                    first_token_ms=(
                        max(0, item["first_ms"] - offset)
                        if "first_ms" in item
                        else None
                    ),
                    dispatched=bool(item.get("dispatched")),
                    success=item.get("success"),
                    status=item.get("status"),
                    provider_status=item.get("provider_status"),
                    effort=item.get("effort"),
                    validation=item.get("validation"),
                    schema_valid=item.get("schema_valid"),
                    tokens=item.get("tokens"),
                    estimated_usd=item.get("usage_estimate_usd"),
                    searches=item.get("searches", 0),
                    web_operations=item.get("web_operations", 0),
                    generated_images=item.get("generated_images"),
                    input_tokens=usage.get("prompt_tokens", usage.get("input_tokens")),
                    output_tokens=usage.get(
                        "completion_tokens", usage.get("output_tokens")
                    ),
                    cached_tokens=(usage.get("prompt_tokens_details") or {}).get(
                        "cached_tokens"
                    ),
                    reasoning_tokens=(usage.get("completion_tokens_details") or {}).get(
                        "reasoning_tokens"
                    ),
                )
            )
    return sorted(
        calls, key=lambda c: c.start_ms if c.start_ms is not None else float("inf")
    )


def recommend(job: Job) -> str:
    if job.outcome == "pending":
        return "The request is still open. Check its deadline before submitting another job."
    if job.outcome == "interrupted":
        return "Check router restarts and database readiness. Confirm upstream usage before retrying."
    if job.outcome == "cancelled":
        return "Check the client's timeout and network. An upstream call may already have incurred usage."
    if job.provider_status is not None:
        return provider_hint(
            job.provider_status,
            job.provider_error.model_dump() if job.provider_error else None,
        )
    if job.error == "codex_image_unavailable":
        return "Check image generation access and the output size. Confirm usage before retrying."
    if job.outcome == "deadline" or job.status == 504:
        return "Compare the slowest phase with the alias deadline and the client's timeout."
    if job.accepted is False:
        return "Review the caller's rejection reason and its application checks before changing the alias."
    if job.status == 429:
        return "Check token limits, active requests, provider quota and reset times."
    if job.error == "output_validation_failed" or job.validation not in (
        "passed",
        None,
    ):
        return "Inspect the failed check on each attempt and preflight the same output schema."
    if job.outcome == "failed":
        return (
            "Check the failed call and connection status. Verify usage before retrying."
        )
    if job.retries:
        return "A later attempt recovered this request. Compare its usage and quality with the first attempt."
    if job.accepted is None:
        return "The application has not rated this result. Submit feedback after application validation."
    return "The application accepted this result."


def in_scope(column: Mapped[str], scope: Scope) -> ColumnElement[bool]:
    # A workspace is a verified ID. An account is a SQL subquery restricted
    # to its registered workspaces, including on cursor and detail lookups.
    return column == scope if isinstance(scope, str) else column.in_(scope)


def query(owner: Scope, row: type[db.RequestLog] = db.RequestLog) -> LogQuery:
    token = db.ApiToken
    return (
        select_rows(row, col(token.label))
        .join(
            token,
            and_(
                col(token.id) == col(row.token_id), col(token.owner) == col(row.owner)
            ),
        )
        .where(in_scope(col(row.owner), owner))
    )


async def details(engine: AsyncEngine, owner: Scope, trace_id: str) -> Detail:
    async with AsyncSession(engine) as s:
        result = (
            await s.exec(
                query(owner).where(
                    col(db.RequestLog.trace_id) == trace_id,
                    col(db.RequestLog.created) >= time.time() - rollups.RETENTION,
                )
            )
        ).first()
        if not result:
            raise HTTPException(404, "Execution not found")
        row, label = result
        job = entry(row, label)
        delivery = row.delivery or {}
        spans = recorded_steps(row.monitor, delivery)
        return Detail(
            job=job,
            phases=[
                Span(**x)
                for x in sorted(spans, key=lambda x: x["start_ms"])
                if x["name"] in PHASES
            ],
            calls=call_details(row),
            decision_cache=row.data.get("decision_cache"),
            strategy=row.data.get("strategy"),
            task_rule=bool(row.data.get("task_rule")),
            first_output_ms=delivery.get("first_ms"),
            recommendation=recommend(job),
            reset_decisions=(row.monitor or {}).get("reset_decisions", []),
        )


def page_query(
    owner: Scope, f: QueryFields, now: float, position: float | None = None
) -> LogQuery:
    row = db.RequestLog
    data = cast(col(row.data), JSONB)
    statement = select(row).where(
        in_scope(col(row.owner), owner),
        col(row.created) >= now - rollups.WINDOWS[f.period],
        func.coalesce(col(row.data)["benchmark"].as_boolean(), False)
        == (f.mode == "evaluation"),
    )
    if f.target:
        statement = statement.where(
            or_(
                col(row.requested) == f.target,
                col(row.monitor)["calls"].contains([{"alias_path": [f.target]}]),
            )
            if "/" not in f.target
            else col(row.requested).startswith(f.target, autoescape=True)
        )
    if f.connection and f.model:
        # Match both dimensions on the same call. A classifier can use a
        # different connection than the selected answer or a discarded retry.
        links = func.jsonb_array_elements(col(row.monitor)["calls"]).table_valued(
            "value"
        )
        link = cast(links.c.value, JSONB)
        calls = case(
            (link["role"].as_string() == "answer", data["attempts"]),
            else_=data["auxiliary"],
        )
        call = func.jsonb_extract_path(calls, link["index"].as_string(), type_=JSONB)
        statement = statement.where(
            select(1)
            .select_from(links)
            .where(
                link["connection"].as_string() == f.connection,
                or_(
                    call["model"].as_string() == f.model,
                    call["reported_model"].as_string() == f.model,
                ),
            )
            .correlate(row)
            .exists()
        )
    elif f.connection:
        statement = statement.where(
            col(row.monitor)["calls"].contains([{"connection": f.connection}])
        )
    if f.model and not f.connection:
        statement = statement.where(
            or_(
                *[
                    data[part].contains([{key: f.model}])
                    for part in ("attempts", "auxiliary")
                    for key in ("model", "reported_model")
                ]
            )
        )
    for field, value in (
        (col(row.trace_id), f.trace_id),
        (col(row.token_id), f.token_id),
        (col(row.monitor)["request_id"].as_string(), f.request_id),
        (data["policy_id"].as_string(), f.policy_id),
        (
            data["policy_revision"].as_string(),
            str(f.revision) if f.revision is not None else None,
        ),
        (data["variant"].as_string(), f.variant),
        (col(row.monitor)["streaming"].as_boolean(), f.stream),
        (
            case(
                (
                    data["outcome"].as_string() == "completed",
                    func.coalesce(
                        col(row.delivery)["outcome"].as_string(),
                        data["outcome"].as_string(),
                    ),
                ),
                else_=data["outcome"].as_string(),
            ),
            "completed" if f.outcome == "recovered" else f.outcome,
        ),
    ):
        if value is not None:
            statement = statement.where(field == value)
    if f.outcome == "recovered":
        statement = statement.where(data["retries"].as_integer() > 0)
    if f.feedback:
        accepted = data["feedback"]["accepted"].as_boolean()
        statement = statement.where(
            accepted.is_(None if f.feedback == "unrated" else f.feedback == "accepted")
        )
    if f.validation:
        sample = {
            "dispatched": True,
            "schema_valid": {"valid": True, "invalid": False, "unchecked": None}[
                f.validation
            ],
        }
        if f.validation == "unchecked":
            sample["structured"] = True
        statement = statement.where(data["attempts"].contains([sample]))
    if f.reason:
        statement = statement.where(
            or_(
                col(row.delivery)["error"].as_string() == f.reason,
                col(row.monitor)["error"].as_string() == f.reason,
                data["feedback"]["reason"].as_string() == f.reason,
                data["attempts"].contains([{"validation": f.reason}]),
            )
        )
    if f.min_ms is not None:
        statement = statement.where(
            func.coalesce(
                col(row.delivery)["elapsed_ms"].as_float(),
                data["elapsed_ms"].as_float(),
            )
            >= f.min_ms
        )
    if f.cursor:
        if position is None:
            raise HTTPException(400, "Page has expired. Refresh the request list.")
        statement = statement.where(
            tuple_(col(row.created), col(row.trace_id)) < (position, f.cursor)
        )
    # Limit the indexed owner/time scan before joining labels. Without
    # this boundary a token-first plan can sort the whole journal.
    page = aliased(
        row,
        statement.order_by(col(row.created).desc(), col(row.trace_id).desc())
        .limit(f.limit + 1)
        .subquery(),
    )
    return query(owner, page).order_by(
        col(page.created).desc(), col(page.trace_id).desc()
    )


async def requests(engine: AsyncEngine, owner: Scope, f: QueryFields) -> Jobs:
    now = time.time()
    row = db.RequestLog
    async with AsyncSession(engine) as s:
        position = None
        if f.cursor:
            position = (
                await s.exec(
                    select_rows(col(row.created)).where(
                        in_scope(col(row.owner), owner),
                        col(row.trace_id) == f.cursor,
                        col(row.created) >= now - rollups.RETENTION,
                    )
                )
            ).first()
        rows = (await s.exec(page_query(owner, f, now, position))).all()
        items = [
            LogEntry(**entry(record, label).model_dump(), calls=call_details(record))
            for record, label in rows[: f.limit]
        ]
    return Jobs(
        items=items,
        next_cursor=items[-1].trace_id if len(rows) > f.limit else None,
        as_of=now,
    )


def install(
    api: FastAPI,
    session: params.Depends,
    account_session: params.Depends,
    engine: AsyncEngine,
    pools: Mapping[str, Pool] | None,
) -> None:
    missing_workspace = error_response("Workspace not found.")

    @api.get(
        "/api/account/activity",
        operation_id="getAccountActivity",
    )
    async def account_activity(
        user: Annotated[dict[str, Any], account_session],
        response: Response,
        period: Window = "24h",
        mode: Traffic = "live",
        measure: activity.Measure = "tokens",
        workspace_id: TraceId | None = None,
    ) -> activity.ActivityReport:
        response.headers["Cache-Control"] = "no-store"
        return await activity.report(
            engine, user["identity"], workspace_id, period, mode, measure
        )

    @api.get(
        "/api/workspace/activity",
        operation_id="getWorkspaceActivity",
    )
    async def workspace_activity(
        user: Annotated[dict[str, Any], session],
        response: Response,
        period: Window = "24h",
        mode: Traffic = "live",
        measure: activity.Measure = "tokens",
    ) -> activity.ActivityReport:
        response.headers["Cache-Control"] = "no-store"
        return await activity.report(
            engine, user["identity"], user["owner"], period, mode, measure
        )

    @api.get(
        "/api/account/logs/choices",
        operation_id="getAccountLogChoices",
        responses={
            404: missing_workspace,
        },
    )
    async def account_choices(
        user: Annotated[dict[str, Any], account_session],
        response: Response,
        workspace_id: TraceId | None = None,
        period: Window = "24h",
        mode: Traffic = "live",
    ) -> LogChoices:
        response.headers["Cache-Control"] = "no-store"
        return await log_choices(engine, user["identity"], workspace_id, period, mode)

    @api.get(
        "/api/workspace/logs/choices",
        operation_id="getWorkspaceLogChoices",
        responses={
            404: missing_workspace,
        },
    )
    async def workspace_choices(
        user: Annotated[dict[str, Any], session],
        response: Response,
        period: Window = "24h",
        mode: Traffic = "live",
    ) -> LogChoices:
        response.headers["Cache-Control"] = "no-store"
        return await log_choices(engine, user["identity"], user["owner"], period, mode)

    @api.get(
        "/api/account/logs",
        operation_id="listAccountLogs",
        responses={
            400: error_response("The page expired. Refresh the request list."),
            404: missing_workspace,
        },
    )
    async def account_logs(
        user: Annotated[dict[str, Any], account_session],
        response: Response,
        filters: Annotated[AccountLogFields, Query()],
    ) -> Jobs:
        response.headers["Cache-Control"] = "no-store"
        owners = db.owned_workspaces(user["identity"])
        if filters.workspace_id:
            owners = owners.where(col(db.Workspace.id) == filters.workspace_id)
            async with AsyncSession(engine) as s:
                if not await s.scalar(owners):
                    raise HTTPException(404, "Workspace not found")
        return await requests(engine, owners, filters)

    @api.get(
        "/api/account/logs/{trace_id}",
        operation_id="getAccountLog",
        responses={
            404: error_response("Execution not found."),
        },
    )
    async def account_log(
        user: Annotated[dict[str, Any], account_session],
        trace_id: TraceId,
        response: Response,
        workspace_id: TraceId | None = None,
    ) -> Detail:
        response.headers["Cache-Control"] = "no-store"
        owners = db.owned_workspaces(user["identity"])
        if workspace_id:
            owners = owners.where(col(db.Workspace.id) == workspace_id)
        return await details(engine, owners, trace_id)

    @api.get(
        "/api/workspace/monitoring",
        operation_id="getMonitoring",
    )
    async def summary(
        user: Annotated[dict[str, Any], session],
        response: Response,
        period: Window = "24h",
        mode: Traffic = "live",
    ) -> Overview:
        response.headers["Cache-Control"] = "no-store"
        owner = user["owner"]
        return await overview(engine, owner, period, mode, (pools or {}).get(owner))

    @api.get(
        "/api/workspace/logs",
        operation_id="listWorkspaceLogs",
        responses={
            400: error_response("The page expired. Refresh the request list."),
            404: missing_workspace,
        },
    )
    async def listing(
        user: Annotated[dict[str, Any], session],
        response: Response,
        filters: Annotated[QueryFields, Query()],
    ) -> Jobs:
        response.headers["Cache-Control"] = "no-store"
        return await requests(engine, user["owner"], filters)

    @api.get(
        "/api/workspace/logs/{trace_id}",
        operation_id="getWorkspaceLog",
        responses={
            404: error_response("Execution not found."),
        },
    )
    async def execution(
        user: Annotated[dict[str, Any], session], trace_id: TraceId, response: Response
    ) -> Detail:
        response.headers["Cache-Control"] = "no-store"
        return await details(engine, user["owner"], trace_id)

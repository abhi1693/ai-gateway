"""Account and workspace monitoring. Restrict ownership in SQL before decoding any records."""

import time
from typing import Annotated, Literal

import activity
import database as db
import job_store
import rollups
from aggregates import Latencies, MonitoringTotals, last_connection, terminal
from analytics import interval
from chat_protocol import provider_hint
from connection_usage import Quota
from fastapi import HTTPException, Query, Response
from model_registry.choices import model_choices
from provider_errors import ProviderError
from pydantic import BaseModel, ConfigDict, Field
from settings import Name, Strict
from sqlalchemy import and_, case, cast, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased
from telemetry import PHASES
from timeline import recorded_steps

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
    pool: str | None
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
    exhausted_pools: list[str]
    resets: list[Reset]
    projects: dict[str, int]
    project_limits: dict[str, int]
    queue: QueueStatus


class LogChoices(Strict):
    targets: list[str]
    connections: list[str]
    pools: list[str]
    models: list[str]


async def log_choices(engine, who, owner, period, mode):
    # The catalog covers providers without recent calls. Retained log IDs
    # stay searchable after an account is renamed or a model is delisted.
    owners = db.owned_workspaces(who)
    if owner:
        owners = owners.where(db.Workspace.id == owner)
    async with db.AsyncSession(engine) as s, s.begin():
        configs = (
            await s.exec(
                select(db.Workspace.id, db.Workspace.config).where(
                    db.Workspace.id.in_(owners)
                )
            )
        ).all()
        if owner and not configs:
            raise HTTPException(404, "Workspace not found")
        catalog = await model_choices(s, who, owner, configs=configs)
        models = {m for entries in catalog.values() for m in entries}
        pools = set()
        connections = set()
        targets = set()
        for _, cfg in configs:
            pools.update(cfg.get("pools", {}))
            connections.update(cfg.get("providers", {}))
            connections.update(cfg.get("accounts", {}))
            targets.update("route/" + key for key in cfg.get("routes", {}))

        row = db.RequestLog
        window = (
            row.owner.in_(owners),
            row.created >= time.time() - rollups.WINDOWS[period],
            func.coalesce(row.data["benchmark"].as_boolean(), False)
            == (mode == "evaluation"),
        )
        data = cast(row.data, JSONB)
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
            select(
                calls["model"].as_string(), calls["reported_model"].as_string()
            ).distinct()
        ):
            models.update(v for v in (model, reported) if v and len(v) <= 256)
        links = (
            select(
                row.requested,
                func.jsonb_array_elements(
                    row.monitor["calls"],
                    type_=JSONB,
                ).label("item"),
            )
            .where(*window)
            .subquery()
            .c
        )
        for requested, connection, path in await s.exec(
            select(
                links.requested,
                links.item["connection"].as_string(),
                links.item["target"].as_string(),
            ).distinct()
        ):
            if connection:
                connections.add(connection)
            for target in (requested, path):
                if not target:
                    continue
                kind, _, key = target.partition("/")
                key = key.split("/", 1)[0]
                if key and kind in ("provider", "pool", "route"):
                    targets.add(kind + "/" + key)
                    if kind == "pool":
                        pools.add(key)
    targets.update("pool/" + k for k in pools)
    targets.update("provider/" + k for k in connections)
    return LogChoices(
        targets=sorted(targets),
        connections=sorted(connections),
        pools=sorted(pools),
        models=sorted(models),
    )


class QueryFields(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    period: Window = "24h"
    mode: Traffic = "live"
    target: str | None = Field(
        None, pattern=r"^(route|pool|provider)/[A-Za-z0-9_-]{1,48}$"
    )
    pool: Name | None = None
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


def warnings(now, before):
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


def changes(current, previous):
    items = []
    for name, value in current.items():
        now = value.totals()
        before = previous[name].totals() if name in previous else None
        items.append(
            Change(
                name=name, current=now, previous=before, warnings=warnings(now, before)
            )
        )

    def increase(item):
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


def is_exhausted(quota, now):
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


async def capacity(s, owner, pool, now):
    config = db.configuration(await s.get(db.Workspace, owner))
    table = db.AdmissionLease

    async def count(col):
        return dict(
            (
                await s.exec(
                    select(col, func.count())
                    .where(table.owner == owner, table.expires > now, col.is_not(None))
                    .group_by(col)
                )
            ).all()
        )

    active = await count(table.connection)
    usage = {
        u.name: u.activity.get("quota")
        for u in await s.exec(
            db.select(db.ConnectionUsage).where(db.ConnectionUsage.owner == owner)
        )
    }
    accounts = {a.name: a for a in pool.accounts} if pool else {}
    memberships = {name: k for k, names in config.pools.items() for name in names}
    rows = []
    for name in sorted(set(config.providers) | set(config.accounts)):
        account = accounts.get(name)
        saved = account.usage_report if account else usage.get(name)
        quota = Quota.model_validate(saved) if saved else None
        rows.append(
            Capacity(
                name=name,
                pool=memberships.get(name),
                active=max(active.get(name, 0), account.active if account else 0),
                limit=config.providers[name].concurrency
                if name in config.providers
                else None,
                quota=quota,
                exhausted=is_exhausted(quota, now),
            )
        )
    # A header for one model cannot establish that its entire pool is spent.
    exhausted = {r.name for r in rows if r.exhausted and r.quota and not r.quota.model}
    return (
        rows,
        [
            name
            for name, members in config.pools.items()
            if members and set(members) <= exhausted
        ],
        await count(table.project),
        {name: project.concurrency for name, project in config.projects.items()},
    )


async def overview(engine, owner, period="24h", mode="live", pool=None, *, now=None):
    now = now if now is not None else time.time()
    duration = rollups.WINDOWS[period]
    step = rollups.STEPS[period]
    start = now - duration
    async with db.AsyncSession(engine) as s:
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        current, series, latest, hours = await rollups.window(
            s, owner, start, now, mode, step
        )
        previous = None
        registered = (await s.get(db.Workspace, owner)).registered_at
        if 2 * duration <= rollups.RETENTION and (
            not registered or registered <= start - duration
        ):
            previous = (
                await rollups.window(s, owner, start - duration, start, mode, step)
            )[0]
        rows, exhausted, projects, project_limits = await capacity(s, owner, pool, now)
        queue = await job_store.stats(await s.connection(), now, owner=owner)
        resets = [
            Reset(at=at, outcome=outcome)
            for at, outcome in await s.exec(
                select(db.ResetAttempt.at, db.ResetAttempt.outcome)
                .where(db.ResetAttempt.owner == owner, db.ResetAttempt.at >= start)
                .order_by(db.ResetAttempt.at.desc())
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
        previous=previous.total.totals()
        if previous and previous.total.counts["requests"]
        else None,
        trend=trend,
        targets=changes(current.targets, previous.targets if previous else {}),
        connections=changes(
            current.connections, previous.connections if previous else {}
        ),
        capacity=rows,
        queue=QueueStatus(**queue),
        exhausted_pools=exhausted,
        resets=resets,
        projects=projects,
        project_limits=project_limits,
    )


def entry(log, label):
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

    def total(key, alternate):
        values = [item.get(key, item.get(alternate)) for item in usage]
        return sum(values) if values and None not in values else None

    return Job(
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
        duration_ms=delivery.get("elapsed_ms", data.get("elapsed_ms"))
        if outcome != "pending"
        else None,
        tokens=data.get("total_tokens"),
        estimated_usd=data.get("usage_estimate_usd"),
        attempts=sum(bool(call.get("dispatched")) for call in answers),
        retries=data.get("retries", 0),
        validation=validation,
        accepted=rating.get("accepted"),
        reason=rating.get("reason"),
        error=error if outcome not in ("completed", "pending") else None,
    )


def call_details(row):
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
                    start_ms=start + offset if start is not None else None,
                    duration_ms=max(0, duration - offset)
                    if duration is not None
                    else None,
                    first_token_ms=max(0, item["first_ms"] - offset)
                    if "first_ms" in item
                    else None,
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


def recommend(job):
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
        return "Compare the slowest phase with the route deadline and the client's timeout."
    if job.accepted is False:
        return "Review the caller's rejection reason and its application checks before changing the route."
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


def in_scope(column, scope):
    # A workspace is a verified ID. An account is a SQL subquery restricted
    # to its registered workspaces, including on cursor and detail lookups.
    return column == scope if isinstance(scope, str) else column.in_(scope)


def query(owner, row=db.RequestLog):
    token = db.ApiToken
    return (
        select(row, token.label)
        .join(token, and_(token.id == row.token_id, token.owner == row.owner))
        .where(in_scope(row.owner, owner))
    )


async def details(engine, owner, trace_id):
    async with db.AsyncSession(engine) as s:
        result = (
            await s.exec(
                query(owner).where(
                    db.RequestLog.trace_id == trace_id,
                    db.RequestLog.created >= time.time() - rollups.RETENTION,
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


def page_query(owner, f, now, position=None):
    row = db.RequestLog
    data = cast(row.data, JSONB)
    statement = select(row).where(
        in_scope(row.owner, owner),
        row.created >= now - rollups.WINDOWS[f.period],
        func.coalesce(row.data["benchmark"].as_boolean(), False)
        == (f.mode == "evaluation"),
    )
    if f.target:
        statement = statement.where(
            row.requested == f.target
            if f.target.startswith("route/")
            else row.requested.startswith(f.target + "/", autoescape=True)
        )
    if f.connection and f.model:
        # Match both dimensions on the same call. A classifier can use a
        # different connection than the selected answer or a discarded retry.
        links = func.jsonb_array_elements(row.monitor["calls"]).table_valued("value")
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
            row.monitor["calls"].contains([{"connection": f.connection}])
        )
    if f.pool:
        target = "pool/" + f.pool
        statement = statement.where(
            or_(
                row.requested.startswith(target + "/", autoescape=True),
                row.monitor["calls"].contains([{"target": target}]),
            )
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
        (row.trace_id, f.trace_id),
        (row.token_id, f.token_id),
        (row.monitor["request_id"].as_string(), f.request_id),
        (data["policy_id"].as_string(), f.policy_id),
        (
            data["policy_revision"].as_string(),
            str(f.revision) if f.revision is not None else None,
        ),
        (data["variant"].as_string(), f.variant),
        (row.monitor["streaming"].as_boolean(), f.stream),
        (
            case(
                (
                    data["outcome"].as_string() == "completed",
                    func.coalesce(
                        row.delivery["outcome"].as_string(), data["outcome"].as_string()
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
                row.delivery["error"].as_string() == f.reason,
                row.monitor["error"].as_string() == f.reason,
                data["feedback"]["reason"].as_string() == f.reason,
                data["attempts"].contains([{"validation": f.reason}]),
            )
        )
    if f.min_ms is not None:
        statement = statement.where(
            func.coalesce(
                row.delivery["elapsed_ms"].as_float(), data["elapsed_ms"].as_float()
            )
            >= f.min_ms
        )
    if f.cursor:
        if position is None:
            raise HTTPException(400, "Page has expired. Refresh the request list.")
        statement = statement.where(
            tuple_(row.created, row.trace_id) < (position, f.cursor)
        )
    # Limit the indexed owner/time scan before joining labels. Without
    # this boundary a token-first plan can sort the whole journal.
    page = aliased(
        row,
        statement.order_by(row.created.desc(), row.trace_id.desc())
        .limit(f.limit + 1)
        .subquery(),
    )
    return query(owner, page).order_by(page.created.desc(), page.trace_id.desc())


async def requests(engine, owner, f):
    now = time.time()
    row = db.RequestLog
    async with db.AsyncSession(engine) as s:
        position = None
        if f.cursor:
            position = await s.scalar(
                select(row.created).where(
                    in_scope(row.owner, owner),
                    row.trace_id == f.cursor,
                    row.created >= now - rollups.RETENTION,
                )
            )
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


def install(api, session, account_session, engine, pools):
    @api.get(
        "/api/account/activity",
        operation_id="getAccountActivity",
        response_model=activity.ActivityReport,
    )
    async def account_activity(
        response: Response,
        period: Window = "24h",
        mode: Traffic = "live",
        measure: activity.Measure = "tokens",
        workspace_id: TraceId | None = None,
        user=account_session,
    ):
        response.headers["Cache-Control"] = "no-store"
        return await activity.report(
            engine, user["identity"], workspace_id, period, mode, measure
        )

    @api.get(
        "/api/workspace/activity",
        operation_id="getWorkspaceActivity",
        response_model=activity.ActivityReport,
    )
    async def workspace_activity(
        response: Response,
        period: Window = "24h",
        mode: Traffic = "live",
        measure: activity.Measure = "tokens",
        user=session,
    ):
        response.headers["Cache-Control"] = "no-store"
        return await activity.report(
            engine, user["identity"], user["owner"], period, mode, measure
        )

    @api.get(
        "/api/account/logs/choices",
        operation_id="getAccountLogChoices",
        response_model=LogChoices,
    )
    async def account_choices(
        response: Response,
        workspace_id: TraceId | None = None,
        period: Window = "24h",
        mode: Traffic = "live",
        user=account_session,
    ):
        response.headers["Cache-Control"] = "no-store"
        return await log_choices(engine, user["identity"], workspace_id, period, mode)

    @api.get(
        "/api/workspace/logs/choices",
        operation_id="getWorkspaceLogChoices",
        response_model=LogChoices,
    )
    async def workspace_choices(
        response: Response,
        period: Window = "24h",
        mode: Traffic = "live",
        user=session,
    ):
        response.headers["Cache-Control"] = "no-store"
        return await log_choices(engine, user["identity"], user["owner"], period, mode)

    @api.get("/api/account/logs", operation_id="listAccountLogs", response_model=Jobs)
    async def account_logs(
        response: Response,
        filters: Annotated[AccountLogFields, Query()],
        user=account_session,
    ):
        response.headers["Cache-Control"] = "no-store"
        owners = db.owned_workspaces(user["identity"])
        if filters.workspace_id:
            owners = owners.where(db.Workspace.id == filters.workspace_id)
            async with db.AsyncSession(engine) as s:
                if not await s.scalar(owners):
                    raise HTTPException(404, "Workspace not found")
        return await requests(engine, owners, filters)

    @api.get(
        "/api/account/logs/{trace_id}",
        operation_id="getAccountLog",
        response_model=Detail,
    )
    async def account_log(
        trace_id: TraceId,
        response: Response,
        workspace_id: TraceId | None = None,
        user=account_session,
    ):
        response.headers["Cache-Control"] = "no-store"
        owners = db.owned_workspaces(user["identity"])
        if workspace_id:
            owners = owners.where(db.Workspace.id == workspace_id)
        return await details(engine, owners, trace_id)

    @api.get(
        "/api/workspace/monitoring",
        operation_id="getMonitoring",
        response_model=Overview,
    )
    async def summary(
        response: Response, period: Window = "24h", mode: Traffic = "live", user=session
    ):
        response.headers["Cache-Control"] = "no-store"
        owner = user["owner"]
        return await overview(engine, owner, period, mode, (pools or {}).get(owner))

    @api.get(
        "/api/workspace/logs",
        operation_id="listWorkspaceLogs",
        response_model=Jobs,
    )
    async def listing(
        response: Response, filters: Annotated[QueryFields, Query()], user=session
    ):
        response.headers["Cache-Control"] = "no-store"
        return await requests(engine, user["owner"], filters)

    @api.get(
        "/api/workspace/logs/{trace_id}",
        operation_id="getWorkspaceLog",
        response_model=Detail,
    )
    async def execution(trace_id: TraceId, response: Response, user=session):
        response.headers["Cache-Control"] = "no-store"
        return await details(engine, user["owner"], trace_id)

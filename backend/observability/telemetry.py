"""Process-local signals, bounded post-delivery writes and opt-in OTLP/HTTP export."""

import asyncio
import contextlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Literal, NotRequired, TypedDict

import httpx
from api import console
from catalog_sync import public_models
from catalog_sync.model_facts import SyncSettings
from concurrency.async_work import TLS, compute, limits
from config.settings import MonitoringSettings
from fastapi import FastAPI, Request, Response
from observability.timeline import CallLink, Step, Timeline
from price_feeds import FEEDS
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import Scope
from storage import database as db
from storage import job_store

LOG = logging.getLogger("telemetry")
BUCKETS = (
    0.001,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1,
    2.5,
    5,
    10,
    30,
    60,
    120,
    300,
    900,
)
PHASES = frozenset(
    {
        "authorization",
        "database_checkout",
        "authorization_query",
        "token_counting",
        "oauth_refresh",
        "quota_refresh",
        "pool_selection",
        "admission",
        "discovery",
        "metadata",
        "classification",
        "ranking",
        "validation",
        "evaluation",
        "settlement_query",
        "settlement",
        "delivery",
    }
)
ROLES = frozenset({"classifier", "answer", "evaluator"})


class MetricOptions(TypedDict):
    registry: CollectorRegistry
    namespace: str


class DeliveryInfo(TypedDict):
    sent: bool
    status: int
    elapsed_ms: int
    first_ms: int | None
    outcome: str
    trailing_steps: list[Step]
    error: NotRequired[str]


class Delivery(TypedDict):
    owner: str
    trace_id: str
    info: DeliveryInfo


class SpanAttribute(TypedDict):
    key: str
    value: dict[str, str]


class Span(TypedDict):
    traceId: str
    spanId: str
    name: str
    kind: int
    startTimeUnixNano: str
    endTimeUnixNano: str
    status: dict[str, int]
    parentSpanId: NotRequired[str]
    attributes: NotRequired[list[SpanAttribute]]


def error_family(status: int, error: str | None) -> str:
    if error == "configuration_unavailable":
        return "database"
    if error == "duplicate_request":
        return "duplicate"
    if error in ("provider_busy", "alias_busy", "project_limit"):
        return "capacity"
    if status in (401, 403):
        return "authorization"
    if status == 429:
        return "limit"
    if status in (408, 504):
        return "timeout"
    if status == 499:
        return "cancelled"
    if error == "output_validation_failed":
        return "validation"
    if status >= 500:
        return "service"
    return "request"


class Signals:
    """All label values come from bounded enums, never customer identifiers."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        kw: MetricOptions = {"registry": self.registry, "namespace": "ai_gateway"}
        self.requests = Counter(
            "http_requests",
            "Completed HTTP exchanges",
            ["operation", "status_class"],
            **kw,
        )
        self.rejected = Counter(
            "rejections", "Pre-admission HTTP failures", ["family"], **kw
        )
        self.db_errors = Counter(
            "database_errors", "Database failures during requests", **kw
        )
        self.disconnects = Counter(
            "client_disconnects", "Observed HTTP client disconnects", ["stage"], **kw
        )
        self.upstream_limits = Counter(
            "upstream_limits", "Dispatched calls returning 429", ["role"], **kw
        )
        self.jobs = Counter("jobs", "Observed terminal jobs", ["outcome", "mode"], **kw)
        self.calls = Counter(
            "calls", "Dispatched provider calls", ["role", "result"], **kw
        )
        self.tokens = Counter("tokens", "Reported provider tokens", ["role"], **kw)
        self.unknown = Counter(
            "unknown_usage", "Dispatched calls missing total usage", ["role"], **kw
        )
        self.retries = Counter("retries", "Extra dispatched answer attempts", **kw)
        self.response_cache = Counter(
            "response_cache",
            "Gateway response reuse by terminal status",
            ["status"],
            **kw,
        )
        self.decisions = Counter(
            "decision_cache", "Classifier cache lookups", ["result"], **kw
        )
        self.duration = Histogram(
            "job_duration_seconds",
            "End-to-end request time",
            ["outcome"],
            buckets=BUCKETS,
            **kw,
        )
        self.phase = Histogram(
            "phase_duration_seconds",
            "Overlapping phase durations",
            ["phase"],
            buckets=BUCKETS,
            **kw,
        )
        self.first = Histogram(
            "first_output_seconds",
            "First observed output",
            ["side"],
            buckets=BUCKETS,
            **kw,
        )
        self.active = Gauge("active_requests", "In-flight requests", ["protocol"], **kw)
        self.loop_lag = Histogram(
            "event_loop_lag_seconds",
            "Delay of a 100 ms event loop probe",
            buckets=(
                0.0001,
                0.00025,
                0.0005,
                0.001,
                0.0025,
                0.005,
                0.01,
                0.025,
                0.05,
                0.1,
                0.25,
                0.5,
                1,
                5,
            ),
            **kw,
        )
        self.offload = Gauge(
            "offload_tasks", "Bounded CPU, JSON and file work", ["kind", "state"], **kw
        )
        self.queue_depth = Gauge(
            "queue_jobs", "Pending inference jobs in PostgreSQL", ["state"], **kw
        )
        self.queue_age = Gauge(
            "queue_oldest_seconds", "Age of the oldest waiting inference job", **kw
        )
        self.queue_progress = Gauge(
            "queue_poll_timestamp_seconds", "Last successful inference queue poll", **kw
        )
        self.queue_events = Counter(
            "queue_events", "Local inference queue transitions", ["event"], **kw
        )
        self.queue_wait = Histogram(
            "queue_wait_seconds",
            "Time from submission to a claim including admission retries",
            buckets=BUCKETS,
            **kw,
        )
        self.queue_slots = Gauge(
            "queue_slots", "Local inference queue worker slots", ["state"], **kw
        )
        self.background_errors = Counter(
            "background_errors", "Background operations that failed", ["task"], **kw
        )
        self.background_db = Gauge(
            "background_database_connections",
            "Background pool connections",
            ["state"],
            **kw,
        )
        self.sessions = Gauge(
            "websocket_sessions", "Accepted native WebSocket sessions", **kw
        )
        self.socket = Counter(
            "websocket_events", "Native WebSocket lifecycle", ["event"], **kw
        )
        self.resets = Counter(
            "reset_decisions", "Reset gate outcomes", ["outcome"], **kw
        )
        self.dropped = Counter(
            "telemetry_dropped", "Samples not delivered", ["sink"], **kw
        )
        self.rejected_spans = Counter(
            "otlp_rejected_spans", "Spans refused by the collector", **kw
        )
        self.ready = Gauge("ready", "Last readiness result", **kw)
        self.database = Gauge("database_up", "Last background database probe", **kw)
        self.busy = Gauge("database_connections", "Pool connections", ["state"], **kw)
        self.leases = Gauge("leases", "Shared reservations", ["state"], **kw)
        self.worker = Gauge(
            "worker_timestamp_seconds", "Latest worker progress", ["task"], **kw
        )
        self.catalog_offerings = Gauge(
            "catalog_offerings", "Published model offerings", **kw
        )
        self.catalog_failed = Gauge(
            "catalog_refresh_failed", "Latest catalog refresh failed validation", **kw
        )
        self.feeds = Gauge(
            "feed_age_ratio",
            "Feed age over its configured refresh interval",
            ["feed"],
            **kw,
        )
        self.recovered = Gauge(
            "interrupted_jobs", "Cumulative abandoned jobs retired by the worker", **kw
        )
        # Seed error series used by increase() so the first event is visible.
        for task in ("queue", "job", "settlement", "inventory", "quota", "sampler"):
            self.background_errors.labels(task)
        for event in (
            "submitted",
            "replayed",
            "full",
            "started",
            "requeued",
            "cancelled",
            "failed",
            "interrupted",
            "succeeded",
            "claim_lost",
        ):
            self.queue_events.labels(event)
        for sink in ("observer", "delivery", "otlp", "console"):
            self.dropped.labels(sink)
        for result in ("unknown", "noCredit"):
            self.resets.labels(result)
        for op in ("chat", "decision"):
            self.requests.labels(op, "5xx")

    def record(
        self,
        outcome: str,
        elapsed: float,
        stream: bool,
        report: dict[str, Any],
        steps: list[Step],
        first: int | None,
    ) -> None:
        self.jobs.labels(outcome, "stream" if stream else "json").inc()
        self.duration.labels(outcome).observe(elapsed)
        if first is not None:
            self.first.labels("client").observe(first / 1000)
        self.retries.inc(report.get("retries", 0))
        status = report.get("cache", {}).get("status")
        if status in {"HIT", "MISS", "BYPASS", "REFRESH", "COALESCED"}:
            self.response_cache.labels(status).inc()
        if report.get("decision_cache") in ("hit", "miss"):
            self.decisions.labels(report["decision_cache"]).inc()
        for step in steps:
            if step["name"] in PHASES:
                self.phase.labels(step["name"]).observe(step["duration_ms"] / 1000)
        for call in report["attempts"] + report["auxiliary"]:
            self._record_call(call)

    def _record_call(self, call: dict[str, Any]) -> None:
        role = call.get("role", "answer")
        if role not in ROLES or not call.get("dispatched"):
            return
        self.calls.labels(role, "success" if call.get("success") else "failed").inc()
        if call.get("status") == 429:
            self.upstream_limits.labels(role).inc()
        if call.get("tokens") is None:
            self.unknown.labels(role).inc()
        else:
            self.tokens.labels(role).inc(call["tokens"])
        delay = call.get("dispatch_ms", 0)
        if "first_ms" in call:
            self.first.labels("provider").observe(
                max(0, call["first_ms"] - delay) / 1000
            )
        self.phase.labels(role).observe(max(0, call["latency_ms"] - delay) / 1000)


# An unsuccessful delivery observation can never undo accounting or resurrect a
# deleted credential. Each batch is one statement, off the response path.
DELIVERIES = text("""
    UPDATE requestlog AS r SET delivery = d.info
    FROM jsonb_to_recordset(CAST(:batch AS jsonb))
        AS d(owner text, trace_id text, info jsonb)
    WHERE r.owner = d.owner AND r.trace_id = d.trace_id AND r.delivery IS NULL
""")


async def save_deliveries(engine: AsyncEngine, batch: list[Delivery]) -> None:
    payload = await compute(json.dumps, batch, allow_nan=False)
    async with engine.begin() as conn:
        await conn.execute(DELIVERIES, {"batch": payload})


def otlp_span(
    timeline: Timeline,
    trace: str,
    root: str,
    name: str,
    start: int,
    duration: int,
    *,
    client: bool = False,
    failed: bool = False,
    parent: bool = True,
) -> Span:
    # OpenTelemetry span kinds: client, internal child, or server root.
    if client:
        span_kind = 3
    else:
        span_kind = 1 if parent else 2
    value: Span = {
        "traceId": trace,
        "spanId": secrets.token_hex(8) if parent else root,
        "name": name,
        "kind": span_kind,
        "startTimeUnixNano": str(timeline.unix_ns + start * 1_000_000),
        "endTimeUnixNano": str(timeline.unix_ns + (start + duration) * 1_000_000),
        "status": {"code": 2 if failed else 0},
    }
    if parent:
        value["parentSpanId"] = root
    return value


def otlp_call_span(
    timeline: Timeline,
    report: dict[str, Any],
    link: CallLink,
    trace: str,
    root: str,
) -> Span | None:
    role = link["role"]
    if role not in ROLES:
        return None
    call = report["attempts" if role == "answer" else "auxiliary"][link["index"]]
    if not call.get("dispatched"):
        return None
    offset = call.get("dispatch_ms", 0)
    item = otlp_span(
        timeline,
        trace,
        root,
        "chat",
        link["start_ms"] + offset,
        max(0, call["latency_ms"] - offset),
        client=True,
        failed=not call.get("success"),
    )
    item["attributes"] = [
        {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
        {"key": "ai_gateway.role", "value": {"stringValue": role}},
    ]
    for key, aliases in (
        ("input", ("input_tokens", "prompt_tokens")),
        ("output", ("output_tokens", "completion_tokens")),
    ):
        usage = call.get("usage", {})
        count = usage.get(aliases[0], usage.get(aliases[1]))
        if type(count) is int:
            item["attributes"].append(
                {
                    "key": "gen_ai.usage." + key + "_tokens",
                    "value": {"intValue": str(count)},
                }
            )
    return item


def otlp_spans_v1(
    timeline: Timeline, report: dict[str, Any], elapsed: int, outcome: str
) -> list[Span]:
    """OTLP/HTTP JSON. Serialize only router-generated IDs and known span fields."""
    trace = report["trace_id"]
    root = secrets.token_hex(8)

    spans = [
        otlp_span(
            timeline,
            trace,
            root,
            "ai_gateway.request",
            0,
            elapsed,
            failed=outcome != "completed",
            parent=False,
        )
    ]
    for row in timeline.steps:
        if row["name"] in PHASES:
            spans.append(
                otlp_span(
                    timeline,
                    trace,
                    root,
                    "ai_gateway." + row["name"],
                    row["start_ms"],
                    row["duration_ms"],
                )
            )
    for link in timeline.calls:
        if item := otlp_call_span(timeline, report, link, trace, root):
            spans.append(item)
    return spans


def operation_name(scope: Scope) -> str:
    operation = {
        "/v1/messages/count_tokens": "token_count",
        "/v1/responses/input_tokens": "token_count",
        "/v1/messages": "chat",
        "/v1/responses": "chat",
        "/v1/responses/compact": "compaction",
        "/v1/chat/completions": "chat",
        "/v1/chat/completions/validate": "preflight",
        "/v1/models": "models",
        "/v1/rerank": "rerank",
        "/v1/moderations": "moderation",
        "/v1/embeddings": "embedding",
        "/v1/audio/transcriptions": "transcription",
        "/v1/audio/translations": "translation",
        "/v1/audio/speech": "speech",
        "/v1/images/generations": "image",
        "/v1/images/edits": "image",
        "/v1/images/variations": "image",
        "/v1/videos": "video",
        "/v1/systemone": "decision",
        "/v1/feedback": "feedback",
        "/v1/traces": "traces",
    }.get(scope["path"], "workspace")
    if scope.get("job_claim"):
        operation = "job_execution"
    elif (scope["path"] == "/v1/chat/completions" and scope.get("method") == "GET") or (
        scope["path"].startswith("/v1/chat/completions/")
        and scope["path"] != "/v1/chat/completions/validate"
    ):
        operation = "stored_chat"
    elif scope["path"].startswith("/v1/responses/") and scope["path"] not in (
        "/v1/responses/input_tokens",
        "/v1/responses/compact",
    ):
        operation = "stored_response"
    elif (scope["path"] + "/").startswith("/v1/conversations/"):
        operation = "conversation"
    elif scope["path"].startswith("/v1/videos/"):
        operation = "video"
    elif scope["path"].startswith("/v1/traces/"):
        operation = "traces"
    elif scope["path"].startswith("/v1/models/"):
        operation = "models"
    elif (scope["path"] + "/").startswith(
        (
            "/v1/jobs/",
            "/v1/batches/",
            "/v1/files/",
            "/v1/uploads/",
            "/v1/messages/batches/",
        )
    ):
        operation = "queue"
    return operation


def _delivery_outcome(outcome: str, status: int, sent: bool, error: str | None) -> str:
    if outcome == "pending":
        return "failed"
    if outcome == "completed" and (not sent or status != 200):
        return "failed" if error or status != 200 else "cancelled"
    return outcome


class Observer:
    def __init__(
        self,
        engine: AsyncEngine | None,
        settings: MonitoringSettings | None = None,
        *,
        background_engine: AsyncEngine | None = None,
    ) -> None:
        self.background_engine = (
            background_engine if background_engine is not None else engine
        )
        self.engine = engine
        self.settings = settings or MonitoringSettings()
        self.started = time.time()
        self.signals = Signals()
        self.running = False
        self.logged_drops = 0
        self._queues()

    def _queues(self) -> None:
        self.deliveries: asyncio.Queue[Delivery] = asyncio.Queue(maxsize=1024)
        self.traces: asyncio.Queue[list[Span]] = asyncio.Queue(maxsize=128)

    def finish(
        self,
        scope: Scope,
        status: int,
        sent: bool,
        first: int | None,
        error: str | None,
    ) -> None:
        job = scope.get("execution")
        operation = operation_name(scope)
        self.signals.requests.labels(operation, f"{status // 100}xx").inc()
        if error == "configuration_unavailable":
            self.signals.db_errors.inc()
        if not job or not job.registered:
            if status >= 400 and operation in ("chat", "decision", "job_execution"):
                self.signals.rejected.labels(error_family(status, error)).inc()
            return
        clock: Timeline = job.timeline
        elapsed = clock.offset()
        report = job.report
        outcome = _delivery_outcome(report["outcome"], status, sent, error)
        output = first if status == 200 else None
        self.signals.record(
            outcome, elapsed / 1000, clock.streaming, report, clock.steps, output
        )
        if not self.running:
            return
        info: DeliveryInfo = {
            "sent": sent,
            "status": status,
            "elapsed_ms": elapsed,
            "first_ms": output,
            "outcome": outcome,
            "trailing_steps": clock.steps[clock.saved_steps :],
        }
        if error and outcome != "completed":
            info["error"] = error
        self._enqueue_observations(
            job.meter.owner, clock, report, elapsed, outcome, info
        )

    def _enqueue_observations(
        self,
        owner: str,
        clock: Timeline,
        report: dict[str, Any],
        elapsed: int,
        outcome: str,
        info: DeliveryInfo,
    ) -> None:
        try:
            self.deliveries.put_nowait(
                {"owner": owner, "trace_id": report["trace_id"], "info": info}
            )
        except asyncio.QueueFull:
            self.signals.dropped.labels("delivery").inc()
        if (
            self.settings.otel_exporter_otlp_traces_endpoint
            and int(report["trace_id"][:16], 16)
            < self.settings.otel_traces_sampler_arg * 2**64
        ):
            try:
                self.traces.put_nowait(otlp_spans_v1(clock, report, elapsed, outcome))
            except asyncio.QueueFull:
                self.signals.dropped.labels("otlp").inc()

    async def _drain[T](
        self,
        queue: asyncio.Queue[T],
        sink: Literal["delivery", "otlp"],
        send: Callable[[list[T]], Awaitable[None]],
    ) -> None:
        last_log = -float("inf")
        while True:
            batch = [await queue.get()]
            try:
                # Amortize connection checkout and JSON encoding at low
                # volume, but drain immediately while a backlog exists.
                if queue.qsize() < 63:
                    await asyncio.sleep(0.2)
                while len(batch) < 64 and not queue.empty():
                    batch.append(queue.get_nowait())
                await send(batch)
            except Exception as exc:  # noqa: BLE001 - sink boundary
                # Keep draining after malformed collector responses. CancelledError
                # is a BaseException and still terminates the task on shutdown.
                self.signals.dropped.labels(sink).inc(len(batch))
                if time.monotonic() - last_log >= 60:
                    LOG.warning(
                        "Monitoring batch dropped (%s, %s)", sink, type(exc).__name__
                    )
                    last_log = time.monotonic()
            finally:
                for _ in batch:
                    queue.task_done()

    async def _save(self, batch: list[Delivery]) -> None:
        if self.background_engine is None:
            raise RuntimeError("Delivery requires a database engine")
        await save_deliveries(self.background_engine, batch)

    async def _export(self, batch: list[list[Span]]) -> None:
        payload = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {
                                "key": "service.name",
                                "value": {"stringValue": "ai-gateway"},
                            }
                        ]
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "ai-gateway", "version": "1"},
                            "spans": [span for job in batch for span in job],
                        }
                    ],
                }
            ]
        }
        async with (
            asyncio.timeout(3),
            self.client.stream(
                "POST",
                self.settings.otel_exporter_otlp_traces_endpoint,
                content=await compute(json.dumps, payload, allow_nan=False),
                headers={
                    "Accept-Encoding": "identity",
                    "Content-Type": "application/json",
                },
            ) as response,
        ):
            response.raise_for_status()
            # A collector may report dropped spans in a successful response.
            body = bytearray()
            async for piece in response.aiter_raw():
                if len(body) + len(piece) > 8192:
                    raise ValueError("oversized acknowledgement")
                body.extend(piece)
            if body:
                partial = json.loads(body).get("partialSuccess") or {}
                count = int(partial.get("rejectedSpans", 0))
                if count > 0:
                    self.signals.rejected_spans.inc(count)

    @contextlib.asynccontextmanager
    async def lifespan(self, app: FastAPI) -> AsyncIterator[None]:
        if self.engine is None:
            yield
            return
        self._queues()
        self.running = True
        tasks = [
            asyncio.create_task(self._drain(self.deliveries, "delivery", self._save))
        ]
        if self.settings.otel_exporter_otlp_traces_endpoint:
            self.client = httpx.AsyncClient(
                trust_env=False, verify=TLS, follow_redirects=False, timeout=2
            )
            tasks.append(
                asyncio.create_task(self._drain(self.traces, "otlp", self._export))
            )
        if self.settings.metrics_token.get_secret_value():
            tasks.append(asyncio.create_task(self._sample()))
            tasks.append(asyncio.create_task(self._loop_probe()))
        try:
            yield
        finally:
            self.running = False
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(self.deliveries.join(), self.traces.join()), 2
                )
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self.settings.otel_exporter_otlp_traces_endpoint:
                await self.client.aclose()

    async def _loop_probe(self) -> None:
        # No database work on this cadence. Even an unavailable database
        # should leave loop and executor saturation visible to operators.
        loop = asyncio.get_running_loop()
        while True:
            expected = loop.time() + 0.1
            await asyncio.sleep(0.1)
            self.signals.loop_lag.observe(max(0, loop.time() - expected))
            for kind, limiter in limits().items():
                stats = limiter.statistics()
                self.signals.offload.labels(kind, "in_use").set(stats.borrowed_tokens)
                self.signals.offload.labels(kind, "waiting").set(stats.tasks_waiting)
                self.signals.offload.labels(kind, "limit").set(stats.total_tokens)
            if console.LogQueue.dropped > self.logged_drops:
                total = console.LogQueue.dropped
                self.signals.dropped.labels("console").inc(total - self.logged_drops)
                self.logged_drops = total

    async def sample(self, config: SyncSettings) -> None:
        if self.engine is None or self.background_engine is None:
            return
        now = time.time()
        signals = self.signals
        pool = self.engine.pool
        if hasattr(pool, "checkedout") and hasattr(pool, "checkedin"):
            signals.busy.labels("in_use").set(pool.checkedout())
            signals.busy.labels("idle").set(pool.checkedin())
            signals.busy.labels("limit").set(db.POOL_SIZE + db.POOL_OVERFLOW)
        background = self.background_engine.pool
        if (
            background is not pool
            and hasattr(background, "checkedout")
            and hasattr(background, "checkedin")
        ):
            signals.background_db.labels("in_use").set(background.checkedout())
            signals.background_db.labels("idle").set(background.checkedin())
            signals.background_db.labels("limit").set(db.BACKGROUND_CONNECTIONS)
        async with self.background_engine.connect() as conn:
            pending = await job_store.stats(conn, now)
            for state in ("queued", "running", "cancelling", "overdue"):
                signals.queue_depth.labels(state).set(pending[state])
            signals.queue_age.set(pending["oldest_seconds"])
            stats = (
                await conn.execute(
                    text("""
                SELECT count(*) FILTER (WHERE expires > :now),
                       count(*) FILTER (WHERE expires > 0 AND expires < :expired)
                FROM admissionlease
            """),
                    {"now": now, "expired": now - 60},
                )
            ).one()
            signals.leases.labels("active").set(stats[0])
            signals.leases.labels("overdue").set(stats[1])
            worker = (
                await conn.execute(
                    text(
                        "SELECT heartbeat, cleanup, interrupted FROM workerstatus WHERE name='metadata'"
                    )
                )
            ).first()
            signals.worker.labels("heartbeat").set(worker[0] if worker else 0)
            signals.worker.labels("cleanup").set(worker[1] if worker else 0)
            signals.recovered.set(worker[2] if worker else 0)
            registry = (await conn.execute(text("""
                SELECT s.checked, s.failed IS NOT NULL, r.offering_count
                FROM catalogstate s JOIN catalogrevision r ON r.id=s.revision
            """))).one()
            signals.worker.labels("catalog").set(registry[0])
            signals.catalog_failed.set(int(registry[1]))
            signals.catalog_offerings.set(registry[2])
            if config.metadata_public_sync:
                intervals = {
                    "openrouter": config.metadata_catalog_seconds,
                    **dict.fromkeys(FEEDS, config.metadata_price_seconds),
                }
                if config.model_catalog_url:
                    intervals[public_models.SOURCE] = config.metadata_catalog_seconds
                checked: dict[str, float] = dict(
                    (
                        await conn.execute(
                            text(
                                "SELECT key, checked FROM publicfeed WHERE key=ANY(:keys)"
                            ),
                            {"keys": list(intervals)},
                        )
                    ).all()
                )
                for key, interval in intervals.items():
                    signals.feeds.labels(key).set(
                        max(0, now - checked.get(key, self.started)) / interval
                    )
            else:
                signals.feeds.clear()
        signals.database.set(1)

    async def _sample(self) -> None:
        config = SyncSettings()
        while True:
            try:
                await self.sample(config)
            except (SQLAlchemyError, OSError):
                self.signals.database.set(0)
                self.signals.background_errors.labels("sampler").inc()
            await asyncio.sleep(15)

    def mount(self, api: FastAPI) -> None:
        secret = self.settings.metrics_token.get_secret_value()
        if not secret:
            return

        @api.get("/metrics", include_in_schema=False)
        async def metrics(request: Request) -> Response:
            auth = request.headers.getlist("authorization")
            headers = {"Cache-Control": "no-store"}
            if len(auth) != 1 or not hmac.compare_digest(
                auth[0].encode(), ("Bearer " + secret).encode()
            ):
                return Response(
                    status_code=401, headers={**headers, "WWW-Authenticate": "Bearer"}
                )
            return Response(
                await compute(generate_latest, self.signals.registry),
                headers={**headers, "Content-Type": CONTENT_TYPE_LATEST},
            )

"""Bounded async consumers for the PostgreSQL queue, sharing the live router."""

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from api import console
from concurrency.async_work import complete, compute
from config.settings import JobSettings
from costs import journal
from identity.token_policy import Meter, Policy
from sqlalchemy import Row
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import Message, Receive, Scope, Send
from storage import job_store as store

if TYPE_CHECKING:
    from inference.service import ResolvedToken, WorkspaceVersion
    from observability.telemetry import Observer
    from storage.database import InferenceJob

BUSY = frozenset(
    {
        "project_limit",
        "provider_busy",
        "alias_busy",
        "token_rate_limit",
        "token_budget_pending",
    }
)


class LostClaim(Exception):
    """Do not publish an answer after cancellation or loss of ownership."""


class JobRunner:
    def __init__(
        self,
        engine: AsyncEngine,
        dispatch: "Callable[[Scope, Receive, Send, Row[Any], WorkspaceVersion], Awaitable[None]]",
        resolve: "Callable[[AsyncEngine, InferenceJob], Awaitable[ResolvedToken | None]]",
    ) -> None:
        self.engine = engine
        self.dispatch = dispatch
        self.resolve = resolve
        self.settings = JobSettings()
        self.observer: Observer | None = None
        self.wake = asyncio.Event()
        self.stopping = False
        self.active: dict[str, tuple[asyncio.Task[None], asyncio.Event]] = {}
        self.batch_active: set[str] = set()

    def record(self, event: str) -> None:
        if self.observer:
            self.observer.signals.queue_events.labels(event).inc()

    def failure(self, task: str) -> None:
        if self.observer:
            self.observer.signals.background_errors.labels(task).inc()

    def cancel(self, identifier: str) -> None:
        current = self.active.get(identifier)
        if current:
            current[1].set()

    def stop(self) -> None:
        self.stopping = True
        self.wake.set()

    @asynccontextmanager
    async def lifespan(self, observer: "Observer | None") -> AsyncIterator[None]:
        self.observer = observer
        self.wake = asyncio.Event()
        self.stopping = False
        if observer:
            observer.signals.queue_slots.labels("limit").set(
                self.settings.jobs_concurrency + self.settings.jobs_batch_concurrency
            )
            observer.signals.queue_slots.labels("in_use").set(0)
        consumer = asyncio.create_task(self.consume(), name="inference-queue")
        try:
            yield
        finally:
            self.stop()
            await consumer
            self.observer = None

    def _start(self, job: "InferenceJob") -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(self.work(job, stop), name="inference-job")
        self.active[job.id] = task, stop
        if job.batch:
            self.batch_active.add(job.id)
        self.record("started")
        if self.observer:
            self.observer.signals.queue_slots.labels("in_use").set(len(self.active))
            # execute() rejects incomplete claims. A missing timestamp must not
            # take down the queue or count as a zero-duration wait.
            if job.started is not None:
                self.observer.signals.queue_wait.observe(
                    max(0, job.started - job.created)
                )

    async def _fill_slots(self) -> None:
        while not self.stopping:
            standard = len(self.active) - len(self.batch_active)
            can_standard = standard < self.settings.jobs_concurrency
            can_batch = len(self.batch_active) < self.settings.jobs_batch_concurrency
            if not (can_standard or can_batch):
                break
            job = await store.claim(
                self.engine,
                batch=None if can_standard and can_batch else can_batch,
            )
            if job is None:
                break
            self._start(job)
        if self.observer:
            self.observer.signals.queue_progress.set_to_current_time()

    async def consume(self) -> None:
        cleanup_at = 0.0
        try:
            while not self.stopping:
                self.wake.clear()
                try:
                    if time.monotonic() >= cleanup_at:
                        await store.cleanup(self.engine)
                        cleanup_at = time.monotonic() + 10
                    await self._fill_slots()
                except (SQLAlchemyError, OSError) as exc:
                    self.failure("queue")
                    # An unavailable database must not crash the API or cause a tight loop.
                    console.log.warning(
                        "Job queue unavailable (%s)", type(exc).__name__
                    )
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=2)
                except TimeoutError:
                    pass
        finally:
            if self.active:
                tasks = [task for task, _ in self.active.values()]
                _, pending = await asyncio.wait(tasks, timeout=4)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def supervise(self, job: "InferenceJob", stop: asyncio.Event) -> None:
        while True:
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
                return
            except TimeoutError:
                if not await store.heartbeat(self.engine, job):
                    return
                resolved = await self.resolve(self.engine, job)
                if not resolved:
                    return
                token, row = resolved
                if (
                    journal.scope(Meter(self.engine, token, row.revision)) != job.scope
                    or not Policy.model_validate(token.policy).active()
                ):
                    return

    async def work(self, job: "InferenceJob", stop: asyncio.Event) -> None:
        started = time.monotonic()
        work = asyncio.create_task(self.execute(job))
        watch = asyncio.create_task(self.supervise(job, stop))
        state: str | None = None
        try:
            done, _ = await asyncio.wait(
                (work, watch), return_when=asyncio.FIRST_COMPLETED
            )
            if work in done:
                state = await work
            else:
                await watch
        except LostClaim:
            pass
        # isolate a failed job from the consumer
        except Exception as exc:  # noqa: BLE001
            self.failure("job")
            console.log.warning("Job execution stopped (%s)", type(exc).__name__)
        finally:
            try:
                watch.cancel()
                if not work.done():
                    work.cancel()
                await asyncio.gather(work, watch, return_exceptions=True)
                if not state:
                    state = await complete(
                        store.finish(
                            self.engine,
                            job,
                            status="interrupted",
                            error="job_interrupted",
                            code=503,
                        )
                    )
            except (SQLAlchemyError, OSError) as exc:
                self.failure("settlement")
                console.log.warning(
                    "Job settlement unavailable (%s)", type(exc).__name__
                )
            finally:
                self.active.pop(job.id, None)
                self.batch_active.discard(job.id)
                self.record("requeued" if state == "queued" else state or "claim_lost")
                if self.observer:
                    self.observer.signals.queue_slots.labels("in_use").set(
                        len(self.active)
                    )
                self.wake.set()
                console.event(
                    logging.INFO,
                    event="job",
                    outcome=state or "claim_lost",
                    duration_ms=round((time.monotonic() - started) * 1000),
                )

    async def execute(self, job: "InferenceJob") -> str | None:
        if self.stopping:
            # SIGTERM arrived while the claim was committing. No dispatch
            # was attempted, so the next supervisor can safely resume it.
            return await store.finish(
                self.engine,
                job,
                status="expired",
                error="job_queue_timeout",
                code=410,
                retry=True,
            )
        resolved = await self.resolve(self.engine, job)
        if not resolved:
            return await store.finish(
                self.engine, job, status="failed", error="invalid_api_key", code=401
            )
        token, row = resolved
        started = job.started
        if job.ticket is None or started is None:
            raise LostClaim
        claim = store.Claim(job.id, job.ticket)
        meter = Meter(self.engine, token, row.revision, claim=claim)
        if (
            journal.scope(meter) != job.scope
            or not Policy.model_validate(token.policy).active()
        ):
            return await store.finish(
                self.engine, job, status="failed", error="workspace_changed", code=409
            )
        headers, body = await compute(store.unpack, job)
        background = headers.pop("__responses", False)
        previous_id = headers.pop("__previous_id", None)
        if background != store.is_response(job):
            raise LostClaim
        # Never downgrade a Batch request if the queue metadata disagrees.
        if (headers.pop("x-ai-processing", None) == "batch") != job.batch:
            raise LostClaim
        state: str | None = None

        async def invoke(scope: Scope, receive: Receive, send: Send) -> None:
            nonlocal state
            # This scope is created locally. No user-supplied credential is replayed.
            scope["timeline"].queue_wait_ms = max(
                0, round((started - job.created) * 1000)
            )
            scope["job_claim"] = claim
            if previous_id:
                scope["job_previous_id"] = previous_id
            scope["batch_job"] = job.batch
            scope["job_dedupe"] = job.dedupe
            delivery = _JobDelivery(
                job, meter, scope, send, self.settings.jobs_result_ttl_seconds
            )
            await self.dispatch(scope, receive, delivery, token, row)
            state = delivery.state

        transport = httpx.ASGITransport(app=console.RequestLog(invoke, self.observer))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://internal"
        ) as client:
            await client.post(
                "/v1/responses" if background else "/v1/chat/completions",
                content=body,
                headers={**headers, "content-type": "application/json"},
            )
        return state


@dataclass(slots=True)
class _JobDelivery:
    """Commit an authorized queue result before recording a successful delivery."""

    job: "InferenceJob"
    meter: Meter
    scope: Scope
    send: Send
    ttl: int
    status: int = 500
    delay: int = 1
    state: str | None = None

    async def __call__(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            wait = dict(message["headers"]).get(b"retry-after", b"1")
            if wait.isdigit() and len(wait) <= 10:
                self.delay = max(1, int(wait))
        elif message["type"] == "http.response.body":
            if message.get("more_body", False):
                raise LostClaim
            if self.status == 200:
                await self._succeed(message["body"])
            else:
                await self._fail()
        await self.send(message)

    async def _succeed(self, body: bytes) -> None:
        sealed = await compute(store.encrypt, self.job, "response", body)
        self.state = await complete(
            store.finish(
                self.meter.engine,
                self.job,
                status="succeeded",
                meter=self.meter,
                response=sealed,
                ttl=self.ttl,
            )
        )
        if self.state != "succeeded":
            raise LostClaim

    async def _fail(self) -> None:
        scope = self.scope
        timeline = scope["timeline"]
        error = timeline.error or ""
        if not re.fullmatch("[a-z][a-z0-9_]{0,95}", error):
            error = "job_failed"
        self.state = await complete(
            store.finish(
                self.meter.engine,
                self.job,
                status="failed",
                meter=self.meter,
                error=error,
                code=self.status,
                provider_status=timeline.provider_status,
                provider_error=timeline.provider_error,
                cost_reason=timeline.cost_reason,
                retry=self.status == 429 and error in BUSY,
                delay=self.delay,
            )
        )
        if self.state == "queued" and "execution_start" in scope:
            scope["admission"].refund_job(
                scope["router_project"], scope["execution_start"]
            )

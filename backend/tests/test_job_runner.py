"""Hold the queue to its authorization and delivery guarantees during failures."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from identity.token_policy import Policy
from inference.completions import Admission
from inference.service import Router
from jobs.job_runner import LostClaim
from storage import database as db
from storage import job_store as store
from test_rate_window import meter_for
from test_routing import DATA, seed


@pytest.fixture
async def queue(storage):
    await seed(storage, Policy())
    runner = Router(storage).jobs
    runner.dispatch = AsyncMock()
    return runner


async def enqueue(queue, headers=None):
    meter = await meter_for(queue.engine)
    job = store.prepare(meter, DATA, headers or {}, None, 300, "test")
    await store.enqueue(meter, job, 20)
    return job.id


async def claimed(queue):
    await enqueue(queue)
    return await store.claim(queue.engine)


async def saved(queue, job):
    async with db.AsyncSession(queue.engine) as session:
        return await session.get(db.InferenceJob, job.id)


@pytest.mark.parametrize(
    "cause, expected, error",
    [
        ("shutdown", "queued", None),
        ("revoked", "failed", "invalid_api_key"),
        ("revision", "failed", "workspace_changed"),
    ],
)
async def test_claim_rechecked_before_dispatch(queue, cause, expected, error):
    job = await claimed(queue)
    if cause == "shutdown":
        queue.stop()
    elif cause == "revoked":
        queue.resolve = AsyncMock(return_value=None)
    else:
        async with db.AsyncSession(queue.engine) as session, session.begin():
            row = await session.get(db.Workspace, job.owner)
            row.revision += 1
    assert await queue.execute(job) == expected
    row = await saved(queue, job)
    assert row.status == expected
    assert row.error_code == error
    assert row.ticket is None
    queue.dispatch.assert_not_awaited()


@pytest.mark.parametrize("flag", ["batch", "response"])
async def test_protocol_must_match_encrypted_job_metadata(queue, flag):
    job = await claimed(queue)
    if flag == "batch":
        job.batch = True
    else:
        job.group_id = "resp_bg_" + job.id
    with pytest.raises(LostClaim):
        await queue.execute(job)
    queue.dispatch.assert_not_awaited()


@pytest.mark.parametrize("loss", ["lease", "token", "scope", "none"])
async def test_supervisor_revalidates_owner_after_renewing_lease(queue, loss):
    job = await claimed(queue)
    if loss == "lease":
        job.ticket = None
    elif loss == "token":
        queue.resolve = AsyncMock(return_value=None)
    elif loss == "scope":
        job.scope = "stale"
    stop = SimpleNamespace(wait=AsyncMock(side_effect=[TimeoutError, None]))
    await queue.supervise(job, stop)
    assert stop.wait.await_count == (2 if loss == "none" else 1)


@pytest.mark.parametrize("cause", ["partial", "lease"])
async def test_incomplete_or_late_success_cannot_publish_content(queue, cause):
    job = await claimed(queue)

    async def dispatch(scope, receive, send, *_):
        if cause == "lease":
            async with db.AsyncSession(queue.engine) as session, session.begin():
                row = await session.get(db.InferenceJob, job.id)
                row.lease_until = time.time() - 1
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send(
            {
                "type": "http.response.body",
                "body": b"private",
                "more_body": cause == "partial",
            }
        )

    queue.dispatch = dispatch
    with pytest.raises(LostClaim):
        await queue.execute(job)
    row = await saved(queue, job)
    assert row.response is None
    assert row.status == ("running" if cause == "partial" else "interrupted")


@pytest.mark.parametrize("retry", [False, True])
async def test_capacity_retry_refunds_the_request_without_exposing_provider_errors(
    queue, retry
):
    job = await claimed(queue)
    admission = Admission()
    started = time.monotonic()
    admission.calls["app"].append(started)

    async def dispatch(scope, receive, send, *_):
        scope.update(admission=admission, execution_start=started, router_project="app")
        scope["timeline"].error = "provider_busy" if retry else "private debug details"
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [(b"retry-after", b"12")],
            }
        )
        await send({"type": "http.response.body", "body": b"{}"})

    queue.dispatch = dispatch
    stamp = time.time()
    assert await queue.execute(job) == ("queued" if retry else "failed")
    row = await saved(queue, job)
    if retry:
        assert not admission.calls["app"]
        assert row.available >= stamp + 12
        assert row.error_code is None
    else:
        assert list(admission.calls["app"]) == [started]
        assert row.error_code == "job_failed"


async def test_incomplete_claim_does_not_stop_an_observed_queue(queue, monkeypatch):
    await enqueue(queue)
    claim = store.claim
    seen = []

    async def incomplete(engine, **options):
        job = await claim(engine, **options)
        if job:
            job.started = None
            seen.append(job)
        else:
            queue.stop()
        return job

    monkeypatch.setattr(store, "claim", incomplete)
    queue.observer = Mock()
    async with asyncio.timeout(6):
        await queue.consume()
    assert (await saved(queue, seen[0])).status == "interrupted"
    queue.observer.signals.queue_wait.observe.assert_not_called()
    queue.dispatch.assert_not_awaited()
    assert not queue.active


@pytest.mark.parametrize("failure", ["queue", "job", "settlement"])
async def test_service_failure_releases_local_capacity_and_reports_stage(
    queue, failure, monkeypatch
):
    queue.observer = Mock()
    if failure == "queue":

        async def unavailable(*args):
            queue.stop()
            raise OSError

        monkeypatch.setattr(store, "cleanup", unavailable)
        await queue.consume()
    else:
        job = await claimed(queue)
        if failure == "settlement":
            queue.execute = AsyncMock(side_effect=LostClaim)
            monkeypatch.setattr(store, "finish", AsyncMock(side_effect=OSError))
        else:
            queue.dispatch = AsyncMock(side_effect=OSError)
        await queue.work(job, asyncio.Event())
        assert (await saved(queue, job)).status == (
            "interrupted" if failure == "job" else "running"
        )
    queue.observer.signals.background_errors.labels.assert_called_once_with(failure)
    assert not queue.active
    assert not queue.batch_active
    assert queue.wake.is_set()


async def test_shutdown_cancels_stalled_jobs_in_both_pools(queue):
    queue.settings.jobs_concurrency = 1
    queue.settings.jobs_batch_concurrency = 1
    await enqueue(queue)
    await enqueue(queue, {"x-ai-processing": "batch"})
    await enqueue(queue)
    started = set()

    async def stall(scope, *_):
        started.add(scope["batch_job"])
        if len(started) == 2:
            queue.stop()
        await asyncio.Event().wait()

    queue.dispatch = stall
    async with asyncio.timeout(12):
        await queue.consume()
    assert started == {False, True}
    assert not queue.active
    assert not queue.batch_active
    assert await store.claim(queue.engine) is not None


async def test_idle_observed_queue_repolls_and_delivers_cancellation(queue):
    idle = asyncio.Event()
    running = asyncio.Event()
    stopped = asyncio.Event()
    observer = Mock()
    observer.signals.queue_progress.set_to_current_time.side_effect = idle.set

    async def wait_for_cancellation(*args):
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    queue.dispatch = wait_for_cancellation
    async with asyncio.timeout(10), queue.lifespan(observer):
        await idle.wait()
        # Another replica can enqueue work without signaling this consumer.
        key = await enqueue(queue)
        await running.wait()
        task, _ = queue.active[key]
        async with db.AsyncSession(queue.engine) as session, session.begin():
            row = await session.get(db.InferenceJob, key)
            row.status = "cancelling"
        queue.cancel(key)
        await task
        assert stopped.is_set()
        observer.signals.queue_wait.observe.assert_called_once()
        assert observer.signals.queue_wait.observe.call_args.args[0] >= 0
        assert not queue.active
    assert queue.observer is None
    async with db.AsyncSession(queue.engine) as session:
        job = await session.get(db.InferenceJob, key)
        assert job.status == "cancelled"
        assert job.response is None

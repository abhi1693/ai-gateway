"""Queue ownership and settlement across worker lease transitions."""

import time
from types import SimpleNamespace

import httpx
import pytest
from api import workspace_jobs
from fastapi import Depends, FastAPI, HTTPException, Request
from identity.token_policy import Policy
from inference.service import Router
from jobs.job_runner import LostClaim
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from storage import job_store
from test_routing import seed


@pytest.fixture
async def queued(storage):
    await seed(storage, Policy())
    now = time.time()
    job = db.InferenceJob(
        id="a" * 32,
        owner="local",
        token_id="test",
        scope="chat",
        status="queued",
        request=b"synthetic",
        dedupe="synthetic",
        fingerprint="synthetic",
        created=now,
        available=now,
        deadline=now + 120,
    )
    async with (
        AsyncSession(storage, expire_on_commit=False) as session,
        session.begin(),
    ):
        session.add(job)
    return job


@pytest.mark.parametrize("missing", ["ticket", "started"])
async def test_runner_rejects_incomplete_claim(storage, queued, missing):
    claim = await job_store.claim(storage)
    assert claim.id == queued.id
    setattr(claim, missing, None)
    jobs = Router(storage).jobs
    with pytest.raises(LostClaim):
        await jobs.execute(claim)


async def test_only_current_claim_can_renew_or_finish(storage, queued):
    assert await job_store.finish(storage, queued, status="failed") is None
    first = await job_store.claim(storage)
    assert await job_store.heartbeat(storage, first) == queued.id
    assert (
        await job_store.finish(storage, first, status="failed", retry=True) == "queued"
    )
    second = await job_store.claim(storage)
    assert first.ticket != second.ticket
    assert await job_store.heartbeat(storage, first) is None
    assert await job_store.finish(storage, first, status="failed") is None
    assert (
        await job_store.finish(
            storage, second, status="succeeded", response=b"result", ttl=60
        )
        == "succeeded"
    )
    assert await job_store.finish(storage, queued, status="failed") is None


@pytest.mark.parametrize("cleanup", [False, True])
@pytest.mark.parametrize(
    "status, expected", [("running", "interrupted"), ("cancelling", "cancelled")]
)
async def test_expired_lease_never_accepts_late_output(
    storage, queued, cleanup, status, expected
):
    claim = await job_store.claim(storage)
    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.InferenceJob, queued.id)
        row.status = status
        row.lease_until = time.time() - 1
    assert await job_store.heartbeat(storage, claim) is None
    if cleanup:
        await job_store.cleanup(storage)
    result = await job_store.finish(
        storage, claim, status="succeeded", response=b"late", ttl=60
    )
    assert result == (None if cleanup else expected)
    async with AsyncSession(storage) as session:
        row = await session.get(db.InferenceJob, queued.id)
        assert row.status == expected
        assert row.response is None
        assert row.ticket is None
        assert row.finished is not None


async def test_workspace_job_without_expiry_is_unavailable(storage, queued):
    async with AsyncSession(storage) as session, session.begin():
        job = await session.get(db.InferenceJob, queued.id)
        job.status = "succeeded"
        job.finished = time.time()
        job.response = b"unavailable"
        job.expires = None

    async def authenticated(request: Request):
        return {"owner": queued.owner}

    api = FastAPI()
    workspace_jobs.install(api, Depends(authenticated), storage, None, authenticated)
    path = "/api/workspace/jobs"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="https://router.test"
    ) as client:
        listing = await client.get(path, params={"status": "expired", "q": queued.id})
        assert listing.status_code == 200
        assert listing.json()["counts"] == {"expired": 1}
        (item,) = listing.json()["items"]
        assert item["id"] == queued.id
        assert item["status"] == "expired"
        detail = await client.get(f"{path}/{queued.id}")
        assert detail.json()["status"] == "expired"
        result = await client.get(f"{path}/{queued.id}/result")
        assert result.status_code == 410


async def test_queue_timeout_takes_precedence_over_stale_error(queued):
    queued.deadline = time.time() - 1
    queued.error_code = "provider_unavailable"
    queued.http_status = 503
    view = job_store.describe(queued)
    assert view["status"] == "expired"
    assert view["error"] == {"code": "job_queue_timeout", "status": 410}


@pytest.mark.parametrize("action", ["cancel", "remove"])
async def test_mutating_lookup_rechecks_workspace_under_write_lock(storage, action):
    async def authorized(_session, *, read):
        return None, None if read else "workspace_changed"

    meter = SimpleNamespace(
        engine=storage,
        owner="local",
        identifier="test",
        revision=1,
        project=None,
        policy={},
        digest="test",
        authorized=authorized,
    )
    with pytest.raises(HTTPException) as exc:
        await job_store.lookup(meter, "missing", **{action: True})
    assert exc.value.status_code == 409
    assert exc.value.detail == "workspace_changed"


async def test_missing_result_retention_cannot_end_a_live_claim(storage, queued):
    claim = await job_store.claim(storage)
    ticket, lease = claim.ticket, claim.lease_until
    now = time.time()
    with pytest.raises(ValueError, match="retention"):
        job_store.end(claim, "succeeded", now, response=b"result")
    assert claim.status == "running"
    assert claim.ticket == ticket
    assert claim.lease_until == lease
    assert claim.finished is None
    assert claim.response is None
    assert await job_store.heartbeat(storage, claim) == queued.id

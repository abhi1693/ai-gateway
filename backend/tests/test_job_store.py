"""Queue ownership and settlement across worker lease transitions."""

import time

import database as db
import job_store
import pytest
from sqlmodel.ext.asyncio.session import AsyncSession
from test_routing import seed
from token_policy import Policy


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

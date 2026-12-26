"""Retention and access boundaries for queued work and batch uploads."""

import json
import time

import pytest
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from identity.token_policy import Policy
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import batch_store as batch
from storage import database as db
from storage import job_store as jobs
from test_rate_window import meter_for
from test_routing import DATA, seed


@pytest.fixture
async def access(storage):
    await seed(storage, Policy())
    return await meter_for(storage)


def request(access, **options):
    return jobs.prepare(access, {**DATA, **options}, {}, None, 300, "test")


def reply(job, text="Hello"):
    data = {"choices": [{"message": {"role": "assistant", "content": text}}]}
    return jobs.encrypt(job, "response", json.dumps(data).encode())


async def test_follow_up_uses_new_search_terms_and_preserves_original_prompt(access):
    options = {"provider": "searxng", "query": "previous terms"}
    job = request(access, web_search_options=options)
    encrypted = reply(job)
    with pytest.raises(HTTPException) as stale:
        jobs.follow_up(job, encrypted, "Next")
    assert stale.value.detail == "search_query_required"
    headers, data = jobs.follow_up(job, encrypted, "Next", "new terms")
    assert headers["x-ai-session"] == job.id
    body = json.loads(data)
    assert body["web_search_options"] == {"provider": "searxng", "query": "new terms"}
    assert body["messages"] == [
        *DATA["messages"],
        {"role": "assistant", "content": "Hello"},
        {"role": "user", "content": "Next"},
    ]
    _, original = jobs.unpack(job)
    assert json.loads(original)["web_search_options"] == options


async def test_follow_up_requires_a_reply_and_reuses_only_existing_search_access(
    access,
):
    job = request(access)
    empty = reply(job, "   ")
    with pytest.raises(HTTPException) as missing:
        jobs.follow_up(job, empty, "Next")
    assert missing.value.detail == "job_reply_unavailable"
    answer = reply(job)
    with pytest.raises(HTTPException) as invalid:
        jobs.follow_up(job, answer, "Next", "new query")
    assert invalid.value.detail == "invalid_request"


async def test_stored_input_and_result_are_bound_to_their_own_job(access):
    first, second = request(access), request(access)
    other = reply(second, "unrelated answer")
    with pytest.raises(InvalidToken):
        jobs.result_bytes(first, other)
    own = reply(first)
    first.request = second.request
    with pytest.raises(InvalidToken):
        jobs.unpack(first)
    # Losing the ability to restart does not invalidate an intact result.
    answer = json.loads(jobs.result_bytes(first, own))
    assert answer == {
        "choices": [{"message": {"role": "assistant", "content": "Hello"}}]
    }


@pytest.mark.parametrize(
    "background,code,detail",
    [(False, 410, "job_input_unavailable"), (True, 400, "unsupported_job_operation")],
)
async def test_retained_results_without_restartable_input(
    access, storage, background, code, detail
):
    job = request(access)
    if background:
        job.group_id = "resp_bg_" + job.id
    else:
        job.request = None
        with pytest.raises(InvalidToken):
            jobs.unpack(job)
    encrypted = reply(job)
    jobs.end(job, "succeeded", time.time(), response=encrypted, ttl=30)
    async with (
        AsyncSession(storage, expire_on_commit=False) as session,
        session.begin(),
    ):
        session.add(job)
    with pytest.raises(HTTPException) as error:
        await jobs.restart_source(access, job.id)
    assert error.value.status_code == code
    assert error.value.detail == detail
    with pytest.raises(HTTPException) as follow:
        jobs.follow_up(job, encrypted, "Next")
    assert follow.value.detail == detail
    assert "input_messages" not in json.loads(jobs.result_bytes(job, encrypted))


async def test_missing_and_active_jobs_are_not_restartable(access, storage):
    job = request(access)
    with pytest.raises(HTTPException) as missing:
        await jobs.restart_source(access, job.id)
    assert missing.value.status_code == 404
    await jobs.enqueue(access, job, 1)
    assert await jobs.heartbeat(storage, job) is None
    with pytest.raises(HTTPException) as active:
        await jobs.restart_source(access, job.id)
    assert active.value.status_code == 409
    assert active.value.detail == "job_active"


async def test_revocation_cancels_only_pending_work_and_keeps_queue_deadline(
    access, storage
):
    active, overdue = request(access), request(access)
    await jobs.enqueue_many(access, [active, overdue], 2)
    async with (
        AsyncSession(storage, expire_on_commit=False) as session,
        session.begin(),
    ):
        row = await session.get(db.InferenceJob, overdue.id)
        row.deadline = time.time() - 1
        await session.flush()
        await jobs.cancel_pending(session, access.owner, access.identifier)
    async with AsyncSession(storage) as session:
        assert (await session.get(db.InferenceJob, active.id)).status == "cancelled"
        expired = await session.get(db.InferenceJob, overdue.id)
        assert expired.status == "expired"
        assert expired.error_code == "job_queue_timeout"
        assert expired.http_status == 410


async def test_changed_workspace_prevents_publishing_a_late_result(storage, access):
    job = request(access)
    await jobs.enqueue(access, job, 1)
    claim = await jobs.claim(storage)
    async with (
        AsyncSession(storage, expire_on_commit=False) as session,
        session.begin(),
    ):
        workspace = await session.get(db.Workspace, access.owner)
        workspace.revision += 1
    status = await jobs.finish(
        storage, claim, meter=access, status="succeeded", response=reply(job), ttl=30
    )
    assert status == "failed"
    async with AsyncSession(storage) as session:
        row = await session.get(db.InferenceJob, job.id)
        assert row.response is None
        assert row.error_code == "workspace_changed"
        assert row.http_status == 409


def group(access):
    items = [(label, DATA, "test", {}) for label in ("one", "two")]
    return batch.prepare(access, items, "repeat", 120, None)


async def test_batch_replay_cannot_repeat_a_subset_of_completed_work(access, storage):
    first, _ = group(access)
    jobs.end(first, "failed", time.time(), error="invalid_request", code=400)
    async with (
        AsyncSession(storage, expire_on_commit=False) as session,
        session.begin(),
    ):
        session.add(first)
    repeated = group(access)
    with pytest.raises(HTTPException) as conflict:
        await jobs.enqueue_many(access, repeated, 2)
    assert conflict.value.detail == "idempotency_conflict"
    assert await jobs.claim(storage) is None
    assert batch.describe([first])["status"] == "expired"


async def test_batch_key_becomes_reusable_only_after_retention(access, storage):
    old = group(access)
    now = time.time()
    async with (
        AsyncSession(storage, expire_on_commit=False) as session,
        session.begin(),
    ):
        for job in old:
            jobs.end(job, "cancelled", now - jobs.RETENTION_SECONDS - 60)
            session.add(job)
    fresh = group(access)
    rows, created = await jobs.enqueue_many(access, fresh, 2)
    assert created
    assert [item.id for item in rows] == [item.id for item in fresh]
    async with AsyncSession(storage) as session:
        for item in old:
            assert await session.get(db.InferenceJob, item.id) is None
    claim = await jobs.claim(storage)
    cancelled = await batch.groups(access, fresh[0].group_id, cancel=True)
    assert batch.describe(cancelled)["status"] == "cancelling"
    assert await jobs.finish(storage, claim, status="failed") == "cancelled"
    assert (
        batch.describe(await batch.groups(access, fresh[0].group_id))["status"]
        == "cancelled"
    )


async def test_batch_identifiers_and_unknown_pagination_cursor_are_rejected(access):
    with pytest.raises(HTTPException) as bad:
        await batch.groups(access, "batch_invalid")
    assert bad.value.detail == "batch_not_found"
    cursor = "batch_" + "0" * 32
    with pytest.raises(HTTPException) as missing:
        await batch.page(access, "batch", 10, cursor, False)
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as file:
        await batch.input_file(access, "not-a-file")
    assert file.value.detail == "file_not_found"


async def test_upload_limit_frees_capacity_after_removal(access):
    uploads = [await batch.save_file(access, b"{}") for _ in range(20)]
    with pytest.raises(HTTPException) as full:
        await batch.save_file(access, b"overflow")
    assert full.value.status_code == 429
    assert full.value.detail == "batch_file_limit"
    await batch.input_file(access, uploads[0].id, remove=True)
    current = await batch.save_file(access, b"replacement")
    assert await batch.input_file(access, current.id) == b"replacement"


@pytest.mark.parametrize("corrupt", [False, True])
async def test_upload_rejects_corrupt_or_mismatched_file_data(storage, access, corrupt):
    first = await batch.save_file(access, b"first")
    second = await batch.save_file(access, b"private")
    async with (
        AsyncSession(storage, expire_on_commit=False) as session,
        session.begin(),
    ):
        row = await session.get(db.BatchInput, first.id)
        row.payload = b"bad" if corrupt else second.payload
    with pytest.raises(HTTPException) as error:
        await batch.input_file(access, first.id)
    assert error.value.status_code == 503
    assert error.value.detail == "batch_file_unavailable"

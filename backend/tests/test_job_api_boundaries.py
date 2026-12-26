"""Job access, settlement races and status streams through the public API."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException, Request
from identity.token_policy import Policy
from inference.service import Router
from jobs import background_responses, job_submission, jobs
from media import content_files
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers
from storage import database as db
from storage import job_store
from test_background_responses import BODY
from test_native_api import OPENAI, output, setup_native
from test_rate_window import meter_for
from test_retained_jobs import reply
from test_routing import AUTH, DATA, config, seed, seed_intent

PATH = "/v1/jobs"
FOLLOW = {"content": "next"}


def connect(storage):
    upstream = httpx.MockTransport(
        lambda _: pytest.fail("queue management cannot dispatch inference")
    )
    router = Router(storage, transport=upstream)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    )
    return router, client


def rejected(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert response.headers["cache-control"] == "no-store"


async def submit(client):
    response = await client.post(PATH, json=DATA)
    assert response.status_code == 202, response.text
    return PATH + "/" + response.json()["id"]


async def finish_job(storage, client, payload=None):
    path = await submit(client)
    job = await job_store.claim(storage)
    encrypted = (
        reply(job)
        if payload is None
        else job_store.encrypt(job, "response", json.dumps(payload).encode())
    )
    assert (
        await job_store.finish(
            storage, job, status="succeeded", response=encrypted, ttl=300
        )
        == "succeeded"
    )
    return path, job


@pytest.mark.parametrize(
    "payload",
    [
        {"choices": []},
        {"other": "private"},
        [],
        {"choices": [None]},
        {"choices": [{"message": False}]},
        {"choices": [{"message": {"audio": "private"}}]},
    ],
)
async def test_unusable_reply_never_starts_follow_up_or_returns_provider_details(
    storage, payload
):
    await seed(storage, Policy())
    _, client = connect(storage)
    async with client:
        path, _ = await finish_job(storage, client, payload)
        response = await client.post(path + "/continue", json=FOLLOW)
        rejected(response, 503, "job_input_unavailable")
        assert "private" not in response.text
        assert await job_store.claim(storage) is None


async def test_status_capabilities_and_events_are_private_and_end_at_cancellation(
    storage,
):
    await seed(storage, Policy())
    _, client = connect(storage)
    async with client:
        options = await client.options(PATH)
        assert options.status_code == 200
        assert options.headers["allow"] == "GET, OPTIONS, POST"
        assert options.json()["events"] == "status"
        assert options.json()["restart"]
        rejected(await client.get(PATH + "/not-an-id"), 404, "job_not_found")
        path = await submit(client)
        rejected(await client.get(path + "/result"), 409, "job_pending")
        rejected(await client.post(path + "/continue", json=FOLLOW), 409, "job_active")
        deleted = await client.delete(path)
        assert deleted.status_code == 200
        assert deleted.json()["status"] == "cancelled"
        rejected(await client.get(path + "/result"), 409, "job_cancelled")
        rejected(
            await client.post(path + "/continue", json=FOLLOW),
            410,
            "job_reply_unavailable",
        )
        events = await client.get(path + "/events")
        assert events.headers["content-type"].startswith("text/event-stream")
        assert events.headers["x-accel-buffering"] == "no"
        assert events.headers["cache-control"] == "no-store"
        name, data = events.text.strip().splitlines()
        assert name == "event: status"
        assert json.loads(data.removeprefix("data: ")) == deleted.json()


async def test_job_endpoints_require_queue_credentials():
    request = Request({"type": "http", "method": "GET"})
    handler = AsyncMock()
    guarded = jobs.endpoint(handler)
    response = await guarded(request)
    assert response.status_code == 401
    assert json.loads(response.body)["error"]["code"] == "invalid_api_key"
    handler.assert_not_awaited()


async def test_running_cancellation_signals_worker_and_result_error_preserves_status(
    storage,
):
    await seed(storage, Policy())
    router, client = connect(storage)
    async with client:
        path = await submit(client)
        claim = await job_store.claim(storage)
        stopped = asyncio.Event()
        router.jobs.active[claim.id] = (asyncio.current_task(), stopped)
        try:
            cancelled = await client.delete(path)
            assert cancelled.status_code == 202
            assert cancelled.json()["status"] == "cancelling"
            assert stopped.is_set()
        finally:
            router.jobs.active.pop(claim.id)
        assert await job_store.finish(storage, claim, status="succeeded") == "cancelled"
        path = await submit(client)
        claim = await job_store.claim(storage)
        assert (
            await job_store.finish(
                storage,
                claim,
                status="failed",
                error="provider_timeout",
                code=504,
                provider_status=503,
            )
            == "failed"
        )
        failed = await client.get(path + "/result")
        rejected(failed, 504, "provider_timeout")
        assert failed.json()["error"]["provider_status"] == 503


@pytest.mark.parametrize(
    "cause", [HTTPException(401, "revoked"), SQLAlchemyError("private")]
)
async def test_event_heartbeat_does_not_repeat_status_or_leak_revoked_job(
    monkeypatch, cause
):
    initial = {"id": "id", "status": "running"}
    lookup = AsyncMock(side_effect=[(dict(initial), None, None), cause])
    monkeypatch.setattr(jobs.store, "lookup", lookup)
    clock = iter([0, 16, 16, 17])
    monkeypatch.setattr(jobs, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setattr(jobs, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    events = [
        value
        async for value in jobs.changes(None, initial, SimpleNamespace(stopping=False))
    ]
    assert len(events) == 2
    assert events[0].startswith("event: status")
    assert events[1] == ": keep-alive\n\n"
    assert lookup.await_count == 2


@pytest.mark.parametrize(
    "action", ["delete", "expire", "corrupt", "remove-before-continue"]
)
async def test_unavailable_result_is_never_returned_or_reused(
    storage, monkeypatch, action
):
    await seed(storage, Policy())
    _, client = connect(storage)
    async with client:
        path, job = await finish_job(storage, client)
        original = jobs.compute

        async def read(fn, *args, **kwargs):
            data = await original(fn, *args, **kwargs)
            if fn in (job_store.result_bytes, job_store.follow_up):
                deleted = await client.delete(path)
                assert deleted.status_code == 200
            return data

        if action == "corrupt":
            await change_saved(storage, job, response=b"unreadable")
            rejected(await client.get(path + "/result"), 503, "job_result_unavailable")
            rejected(
                await client.post(path + "/continue", json=FOLLOW),
                503,
                "job_input_unavailable",
            )
        elif action == "remove-before-continue":
            monkeypatch.setattr(job_submission, "compute", read)
            rejected(
                await client.post(path + "/continue", json=FOLLOW), 410, "job_expired"
            )
        else:
            if action == "delete":
                monkeypatch.setattr(jobs, "compute", read)
            else:
                monkeypatch.setattr(
                    jobs, "time", SimpleNamespace(time=lambda: time.time() + 600)
                )
            rejected(await client.get(path + "/result"), 410, "job_expired")
        assert await job_store.claim(storage) is None


async def test_queue_stopping_and_full_do_not_accept_new_calls(storage, monkeypatch):
    await seed(storage, Policy())
    monkeypatch.setenv("JOBS_MAX_PENDING", "1")
    router, client = connect(storage)
    async with client:
        path = await submit(client)
        record = Mock(wraps=router.jobs.record)
        monkeypatch.setattr(router.jobs, "record", record)
        rejected(await client.post(PATH, json=DATA), 429, "job_queue_full")
        record.assert_called_once_with("full")
        router.jobs.stop()
        for endpoint in (PATH, path + "/continue", path + "/restart"):
            rejected(await client.post(endpoint, json=DATA), 503, "job_queue_stopping")
        assert len((await client.get(PATH)).json()["data"]) == 1


async def test_job_selection_rejects_unauthorized_and_ambiguous_targets(storage):
    await seed(storage, Policy(models=["m"]))
    _, client = connect(storage)
    async with client:
        for model, headers, status, code in [
            ("missing", {}, 404, "alias_not_found"),
            (
                "test",
                {"X-AI-Provider": "a"},
                400,
                "invalid_or_conflicting_routing_target",
            ),
            (
                "a/m",
                {"X-AI-Provider": "b"},
                400,
                "invalid_or_conflicting_routing_target",
            ),
            ("a/missing", {}, 404, "model_not_found"),
            (
                "test",
                [("X-AI-Trace", "yes"), ("X-AI-Trace", "no")],
                400,
                "invalid_request",
            ),
        ]:
            rejected(
                await client.post(PATH, json={**DATA, "model": model}, headers=headers),
                status,
                code,
            )
        rejected(
            await client.post(
                PATH,
                json={**DATA, "web_search_options": {}},
                headers={"x-ai-processing": "batch"},
            ),
            400,
            "batch_unsupported",
        )
        assert await job_store.claim(storage) is None


async def test_alias_only_token_cannot_target_another_alias_or_direct_model(storage):
    await seed(storage, Policy(aliases=[]))
    _, client = connect(storage)
    async with client:
        for model in ("test", "a/m"):
            rejected(
                await client.post(PATH, json={**DATA, "model": model}),
                403,
                "alias_required",
            )
        assert await job_store.claim(storage) is None


@pytest.mark.parametrize("permitted", [False, True])
async def test_intent_jobs_require_classifier_access_and_cannot_use_batch(
    storage, permitted
):
    await seed_intent(storage, Policy() if permitted else Policy(models=["m"]))
    _, client = connect(storage)
    async with client:
        result = await client.post(
            PATH, json=DATA, headers={"X-AI-Processing": "batch"}
        )
        if permitted:
            rejected(result, 400, "batch_unsupported")
        else:
            rejected(result, 403, "decision_model_not_granted")
        assert await job_store.claim(storage) is None


def test_direct_job_requires_an_explicit_provider_before_selection():
    cfg = config()
    selector = Mock()
    submission = job_submission.JobSubmission(cfg, selector, {})
    headers = Headers()
    policy = Policy()
    with pytest.raises(HTTPException) as denial:
        submission.direct_target(cfg.projects["app"], policy, headers, DATA)
    assert denial.value.detail == "provider_or_alias_required"
    selector.assert_not_called()


async def test_replays_reject_changed_routing_inputs_and_oversized_bodies(
    storage, monkeypatch
):
    await seed(storage, Policy())
    _, client = connect(storage)
    trace = {"X-AI-Trace": "yes"}
    async with client:
        path, _ = await finish_job(storage, client)
        restart = path + "/restart"
        follow = path + "/continue"
        rejected(await client.post(restart, headers=trace), 400, "invalid_request")
        rejected(await client.post(restart, content=b"{}"), 400, "invalid_request")
        rejected(
            await client.post(follow, headers=trace, json=FOLLOW),
            400,
            "invalid_request",
        )
        rejected(await client.post(follow, content=b"{}"), 415, "expected_json")
        monkeypatch.setattr(content_files, "TEXT_LIMIT", 8)
        rejected(await client.post(follow, json=FOLLOW), 413, "request_too_large")
        monkeypatch.setattr(content_files, "WIRE_LIMIT", 1)
        rejected(await client.post(restart), 413, "request_too_large")
        assert await job_store.claim(storage) is None


async def test_restart_abandons_stalled_body_without_reading_saved_input():
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "headers": [],
            "job_queue": SimpleNamespace(stopping=False),
        },
        receive=AsyncMock(side_effect=TimeoutError),
    )
    submission = job_submission.JobSubmission(config(), Mock(), {})
    response = await submission.restart(request, "unknown")
    assert response.status_code == 400
    assert json.loads(response.body)["error"]["code"] == "invalid_request"


async def change_saved(storage, claim, **changes):
    async with db.AsyncSession(storage) as session, session.begin():
        row = await session.get(db.InferenceJob, claim.id)
        for field, value in changes.items():
            setattr(row, field, value)


async def test_replays_revalidate_stored_files_and_encryption(storage):
    await seed(storage, Policy())
    _, client = connect(storage)
    async with client:
        path, job = await finish_job(storage, client)
        payload = {**DATA, "output_file": {"format": "txt", "filename": "a.pdf"}}
        raw = json.dumps([{}, payload]).encode()
        await change_saved(storage, job, request=job_store.encrypt(job, "request", raw))
        rejected(await client.post(path + "/restart"), 400, "unsupported_file_type")
        rejected(
            await client.post(path + "/continue", json=FOLLOW),
            400,
            "unsupported_file_type",
        )
        await change_saved(storage, job, request=b"unreadable")
        rejected(await client.post(path + "/restart"), 503, "job_input_unavailable")
        assert await job_store.claim(storage) is None


async def background_job(storage, client):
    response = await client.post(OPENAI, json=BODY)
    assert response.status_code == 200, response.text
    claim = await job_store.claim(storage, batch=False)
    return response.headers["location"], claim


async def test_background_job_errors_and_options(storage):
    await setup_native(storage)
    router, client = connect(storage)
    async with client:
        rejected(
            await client.post(OPENAI + "?extra=1", json=BODY),
            400,
            "unsupported_response_options",
        )
        path, job = await background_job(storage, client)
        rejected(
            await client.get(path + "?extra=1"), 400, "unsupported_response_options"
        )
        assert (
            await job_store.finish(
                storage, job, status="failed", error="provider_timeout", code=504
            )
            == "failed"
        )
        failed = await client.get(path)
        assert failed.status_code == 200
        assert failed.json()["status"] == "failed"
        assert failed.json()["error"] == {
            "code": "server_error",
            "message": "provider_timeout",
        }
        router.jobs.stop()
        rejected(await client.post(OPENAI, json=BODY), 503, "job_queue_stopping")
        assert await job_store.claim(storage) is None


@pytest.mark.parametrize("reuse", [False, True])
@pytest.mark.parametrize(
    "state", ["expired", "expires_during_read", "wrong_shape", "unreadable"]
)
async def test_invalid_or_expired_background_result_cannot_be_read_or_reused(
    storage, monkeypatch, state, reuse
):
    await setup_native(storage)
    meter = await meter_for(storage)
    _, client = connect(storage)
    async with client:
        path, claim = await background_job(storage, client)
        cleartext = (
            b'["private"]'
            if state == "wrong_shape"
            else json.dumps(output(False)).encode()
        )
        data = job_store.encrypt(claim, "response", cleartext)
        if state == "unreadable":
            data = b"unreadable"
        assert (
            await job_store.finish(
                storage, claim, status="succeeded", response=data, ttl=300
            )
            == "succeeded"
        )
        if state == "expired":
            await change_saved(storage, claim, expires=time.time() - 1)
        elif state == "expires_during_read":
            original = background_responses.compute

            async def expire_after_decode(fn, *args):
                decoded = await original(fn, *args)
                await change_saved(storage, claim, expires=time.time() - 1)
                return decoded

            monkeypatch.setattr(background_responses, "compute", expire_after_decode)
        status, code = (
            (404, "response_not_found")
            if state.startswith("expire")
            else (503, "response_unavailable")
        )
        if reuse:
            with pytest.raises(HTTPException) as denied:
                await background_responses.previous(meter, claim.group_id)
            assert denied.value.status_code == status
            assert denied.value.detail == code
        else:
            response = await client.get(path)
            rejected(response, status, code)
            assert "private" not in response.text

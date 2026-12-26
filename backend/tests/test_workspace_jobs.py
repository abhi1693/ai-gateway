"""Browser job access is scoped to the session on every read and mutation."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from api import workspace_jobs
from fastapi import Depends, FastAPI, Request
from identity.token_policy import Policy
from storage import job_store
from test_job_api_boundaries import change_saved, connect, finish_job, submit
from test_routing import seed

PATH = "/api/workspace/jobs"


@pytest.fixture
async def workspace(storage):
    revision = await seed(storage, Policy())
    router, tokens = connect(storage)
    user = {"owner": "local", "identity": "owner"}

    async def authenticated(request: Request):
        return dict(user)

    app = FastAPI()
    workspace_jobs.install(app, Depends(authenticated), storage, router, authenticated)
    async with (
        tokens,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://router.test"
        ) as client,
    ):
        yield SimpleNamespace(
            client=client, router=router, api=tokens, user=user, revision=revision
        )


def unavailable(response, status, detail):
    assert response.status_code == status, response.text
    assert response.json() == {"detail": detail}
    assert response.headers["cache-control"] == "no-store"


async def test_session_filters_scope_both_results_and_counts(storage, workspace):
    _, job = await finish_job(storage, workspace.api)
    await submit(workspace.api)
    client = workspace.client
    active = await client.get(
        PATH, params={"token_id": "test", "status": "active", "q": "TEST", "limit": 1}
    )
    assert active.json()["counts"] == {"succeeded": 1, "queued": 1}
    assert [item["status"] for item in active.json()["items"]] == ["queued"]
    hidden = await client.get(PATH, params={"token_id": "another"})
    assert hidden.json() == {"counts": {}, "items": []}
    workspace.user["owner"] = "another"
    assert (await client.get(PATH)).json() == {"counts": {}, "items": []}
    path = PATH + "/" + job.id
    for response in (
        await client.get(path),
        await client.get(path + "/result"),
        await client.delete(path + "/result"),
        await client.post(path + "/cancel"),
    ):
        unavailable(response, 404, "Job not found")


async def test_workspace_restart_requires_current_grants_and_revision_and_is_idempotent(
    storage, workspace
):
    _, job = await finish_job(storage, workspace.api)
    request = {
        "revision": workspace.revision,
        "token_id": "test",
        "idempotency_key": "a" * 32,
        "batch": False,
    }
    path = PATH + "/" + job.id + "/restart"
    client = workspace.client
    stale = await client.post(
        path, json={**request, "revision": workspace.revision + 1}
    )
    assert stale.status_code == 409
    assert "Workspace changed" in stale.json()["detail"]
    denied = await client.post(path, json={**request, "token_id": "unavailable"})
    assert denied.status_code == 403
    assert await job_store.claim(storage) is None
    accepted = await client.post(path, json=request)
    assert accepted.status_code == 202, accepted.text
    replay = await client.post(path, json=request)
    assert replay.json() == accepted.json()
    child = await job_store.claim(storage)
    assert child.id == accepted.json()["id"]
    assert child.restart_of == job.id
    assert child.token_id == "test"
    assert child.batch is False
    assert await job_store.claim(storage) is None


async def test_stale_cancellation_does_not_erase_result_and_running_cancellation_signals_worker(
    storage, workspace
):
    _, job = await finish_job(storage, workspace.api)
    path = PATH + "/" + job.id
    client = workspace.client
    unavailable(
        await client.post(path + "/cancel"),
        409,
        "Job status changed. Refresh and try again.",
    )
    assert (await client.get(path + "/result")).json()["job_id"] == job.id
    erased = await client.delete(path + "/result")
    assert erased.json()["status"] == "expired"
    unavailable(await client.get(path + "/result"), 410, "No result is available.")
    await submit(workspace.api)
    claim = await job_store.claim(storage)
    path = PATH + "/" + claim.id
    unavailable(
        await client.delete(path + "/result"),
        409,
        "Job status changed. Refresh and try again.",
    )
    unavailable(await client.get(path + "/result"), 409, "No result is available.")
    stopped = asyncio.Event()
    workspace.router.jobs.active[claim.id] = (asyncio.current_task(), stopped)
    try:
        cancelled = await client.post(path + "/cancel")
        assert cancelled.json()["status"] == "cancelling"
        assert stopped.is_set()
    finally:
        workspace.router.jobs.active.pop(claim.id)


@pytest.mark.parametrize(
    "state", ["deleted", "revoked", "corrupt", "invalid_json", "wrong_shape"]
)
async def test_workspace_result_remains_private_across_decryption(
    storage, workspace, state, monkeypatch
):
    _, job = await finish_job(storage, workspace.api)
    client = workspace.client
    path = PATH + "/" + job.id + "/result"
    original = workspace_jobs.compute

    async def during_read(fn, *args):
        value = await original(fn, *args)
        if state == "deleted":
            assert (await client.delete(path)).status_code == 200
        else:
            workspace.user["owner"] = "another"
        return value

    if state in ("deleted", "revoked"):
        monkeypatch.setattr(workspace_jobs, "compute", during_read)
        response = await client.get(path)
        if state == "deleted":
            unavailable(response, 410, "The result has expired.")
        else:
            unavailable(response, 404, "Job not found")
    else:
        value = b"unreadable"
        if state != "corrupt":
            raw = b'["private"]' if state == "wrong_shape" else b'{"private"'
            value = job_store.encrypt(job, "response", raw)
        await change_saved(storage, job, response=value)
        response = await client.get(path)
        unavailable(response, 503, "Job result unavailable.")
    assert "Hello" not in response.text
    assert "private" not in response.text


@pytest.mark.parametrize("saved_input", [None, b"unreadable"])
async def test_results_without_restart_input_still_require_valid_json_objects(
    storage, workspace, saved_input
):
    path, job = await finish_job(storage, workspace.api, ["private"])
    await change_saved(storage, job, request=saved_input)
    result = await workspace.client.get(PATH + "/" + job.id + "/result")
    unavailable(result, 503, "Job result unavailable.")
    token_result = await workspace.api.get(path + "/result")
    assert token_result.status_code == 503
    assert token_result.json()["error"]["code"] == "job_result_unavailable"
    assert "private" not in token_result.text

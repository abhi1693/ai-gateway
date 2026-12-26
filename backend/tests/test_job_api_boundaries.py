"""Job access, settlement races and status streams through the public API."""

import json

import httpx
import pytest
from identity.token_policy import Policy
from inference.service import Router
from storage import job_store
from test_retained_jobs import reply
from test_routing import AUTH, DATA, seed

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

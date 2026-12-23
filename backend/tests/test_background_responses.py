import json

import httpx
import job_store
import pytest
from service import Router
from test_alias_execution import AUTH
from test_embedding_providers import configure
from test_native_api import OPENAI, RESP, output, setup_native, upstream

BODY = {**RESP, "background": True}


@pytest.mark.parametrize(
    "service",
    [
        "openai",
        "openrouter",
        "xai",
        "groq",
        "mistral",
        "deepseek",
        "fireworks",
        "together",
        "vllm",
        "lmstudio",
        "ollama",
        "custom",
    ],
)
async def test_worker(storage, service):
    base = await configure(storage, service)

    def send(request):
        if request.method == "GET":
            return upstream(request)
        assert str(request.url) == base.rstrip("/") + "/responses"
        data = json.loads(request.content)
        assert data["store"] is False and "background" not in data
        return httpx.Response(200, json=output(False))

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        made = await c.post(OPENAI, json=BODY)
        assert made.status_code == 200, made.text
        assert made.json()["status"] == "queued"
        path = made.headers["location"]
        job = await job_store.claim(storage, batch=False)
        assert (await c.get(path)).json()["status"] == "in_progress"
        assert await router.jobs.execute(job) == "succeeded"
        result = (await c.get(path)).json()
        assert result["id"] == made.json()["id"] and result["status"] == "completed"
        assert (await c.post(path + "/cancel")).json() == result
        assert (await c.get(path + "/input_items")).json()["data"][0]["content"][0][
            "text"
        ] == "hi"
        assert (await c.delete(path)).json()["deleted"]
        assert (await c.get(path)).status_code == 404


async def test_cancel(storage):
    await setup_native(storage)
    router = Router(storage, transport=httpx.MockTransport(upstream))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        for bad in [
            {"store": False},
            {"stream": True},
            {"model": "b/m"},
            {"background": 1},
        ]:
            assert (await c.post(OPENAI, json={**BODY, **bad})).status_code == 400
        path = (await c.post(OPENAI, json=BODY)).headers["location"]
        assert (await c.delete(path)).status_code == 409
        for _ in range(2):
            assert (await c.post(path + "/cancel")).json()["status"] == "cancelled"
        assert (await c.get(path)).json()["status"] == "cancelled"
        assert await job_store.claim(storage) is None


async def test_sdk_cancel_running(storage):
    import database as db
    from openai import AsyncOpenAI

    await setup_native(storage)
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(
            db.ApiToken(
                owner="local",
                project="app",
                issued_to="owner",
                digest=db.digest("air_other"),
                label="other",
            )
        )
    router = Router(storage, transport=httpx.MockTransport(upstream))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test"
    ) as c:
        client = AsyncOpenAI(
            api_key="air_test", base_url="http://test/v1", http_client=c, max_retries=0
        )
        headers = {"Idempotency-Key": "background-test"}
        response = await client.responses.create(**BODY, extra_headers=headers)
        assert (
            await client.responses.create(**BODY, extra_headers=headers)
        ).id == response.id
        job = await job_store.claim(storage, batch=False)
        other = {"Authorization": "Bearer air_other"}
        path = OPENAI + "/" + response.id
        for method, suffix in [
            ("GET", ""),
            ("GET", "/input_items"),
            ("POST", "/cancel"),
            ("DELETE", ""),
        ]:
            assert (
                await c.request(method, path + suffix, headers=other)
            ).status_code == 404
        assert (await client.responses.cancel(response.id)).status == "in_progress"
        assert (
            await job_store.finish(
                storage, job, status="succeeded", response=b"late", ttl=60
            )
            == "cancelled"
        )
        final = await client.responses.retrieve(response.id)
        assert final.status == "cancelled" and not final.output
        assert await job_store.claim(storage) is None


async def test_continue_background(storage):
    await setup_native(storage)
    sent = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        assert "__previous_id" not in req.headers
        sent.append(json.loads(req.content))
        return httpx.Response(200, json=output(False))

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        first = (await c.post(OPENAI, json=BODY)).json()["id"]
        follow = {**BODY, "previous_response_id": first}
        assert (await c.post(OPENAI, json=follow)).status_code == 409
        assert await router.jobs.execute(await job_store.claim(storage)) == "succeeded"
        second = (await c.post(OPENAI, json=follow)).json()["id"]
        assert (await c.delete(OPENAI + "/" + first)).status_code == 200
        assert await router.jobs.execute(await job_store.claim(storage)) == "succeeded"
        assert (await c.get(OPENAI + "/" + second)).json()[
            "previous_response_id"
        ] == first
        assert len(sent[-1]["input"]) == 3 and "previous_response_id" not in sent[-1]
        third = await c.post(OPENAI, json={**RESP, "previous_response_id": second})
        assert third.status_code == 200 and len(sent[-1]["input"]) == 5

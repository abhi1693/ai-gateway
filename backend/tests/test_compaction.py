import json

import httpx
import pytest
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from test_alias_execution import AUTH, CHAT, make, provider
from test_native_api import output
from test_routing import seed

PATH = "/v1/responses/compact"
INPUT = [
    {"role": "user", "content": "plan a trip"},
    {"role": "assistant", "content": "A detailed travel plan."},
]
SUMMARY = "Destination Lisbon. Two days."


@pytest.mark.parametrize("model", ["a/m", "test"])
async def test_compact(storage, model):
    await seed(storage, Policy())
    calls = []

    def send(req):
        if req.url.path == "/v1/responses":
            assert json.loads(req.content)["input"][1]["content"] == SUMMARY
            return httpx.Response(200, json=output(False))
        return provider(calls, SUMMARY, "done")(req)

    with TestClient(make(storage, send), headers=AUTH) as c:
        res = c.post(PATH, json={"model": model, "input": INPUT})
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["object"] == "response.compaction"
        assert data["usage"]["total_tokens"] == 10
        assert SUMMARY not in res.text
        items = data["output"]
        assert items[0]["content"][0]["text"] == "plan a trip"
        assert items[1]["type"] == "compaction"
        follow = items + [{"role": "user", "content": "next"}]
        result = c.post(CHAT, json={"model": "b/m", "messages": follow})
        assert result.status_code == 200, result.text
        assert calls[-1]["messages"][1]["content"] == SUMMARY
        assert (
            c.post("/v1/responses", json={"model": "a/m", "input": follow}).status_code
            == 200
        )
        items[-1]["encrypted_content"] = "bad"
        assert c.post(PATH, json={"model": model, "input": items}).status_code == 400
        assert len(calls) == 2


async def test_sdk(storage):
    import httpx2
    import openai

    await seed(storage, Policy())
    calls = []
    with TestClient(make(storage, provider(calls, SUMMARY))) as c:

        def send(req):
            res = c.request(
                req.method, req.url.path, headers=dict(req.headers), content=req.content
            )
            assert res.status_code == 200, res.text
            return httpx2.Response(200, headers=dict(res.headers), content=res.content)

        sdk = openai.OpenAI(
            base_url="https://gw.test/v1",
            api_key="air_test",
            http_client=httpx2.Client(transport=httpx2.MockTransport(send)),
        )
        compact = sdk.responses.compact(model="a/m", input=INPUT)
        assert compact.output[-1].type == "compaction"
        again = sdk.responses.compact(model="b/m", input=compact.output)
        assert again.output[-1].id != compact.output[-1].id
        assert SUMMARY in calls[-1]["messages"][-1]["content"]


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
        "anthropic",
        "gemini",
    ],
)
async def test_providers(storage, service):
    from storage import database as db
    from test_embedding_providers import configure

    await configure(storage, service)
    async with db.AsyncSession(storage) as session, session.begin():
        token = await session.get(db.ApiToken, db.digest("air_test"))
        token.policy = Policy(connections=["provider/a", "provider/b"]).model_dump()
    calls = []

    def send(req):
        if req.url.path.endswith("/responses"):
            return httpx.Response(200, json=output(False))
        if req.method == "POST":
            assert "previous_response_id" not in json.loads(req.content)
        if req.url.path.endswith("/messages"):
            calls.append("anthropic")
            return httpx.Response(200, json=output(True))
        return provider(calls, SUMMARY)(req)

    with TestClient(make(storage, send), headers=AUTH) as c:
        key = c.post("/v1/conversations", json={"items": INPUT}).json()["id"]
        result = c.post(PATH, json={"model": "a/m", "conversation": key})
        assert result.status_code == 200, result.text
        assert len(calls) == 1
        assert result.json()["output"][-1]["type"] == "compaction"
        assert len(c.get(f"/v1/conversations/{key}/items").json()["data"]) == 2
        saved = c.post(
            "/v1/responses", json={"model": "b/m", "input": "hi", "store": True}
        )
        assert saved.status_code == 200, saved.text
        compacted = c.post(
            PATH, json={"model": "a/m", "previous_response_id": saved.json()["id"]}
        )
        assert compacted.status_code == 200, compacted.text
        assert compacted.json()["output"][0]["content"][0]["text"] == "hi"
        assert len(calls) == 2


async def test_scope(storage):
    from storage import database as db

    await seed(storage, Policy())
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
    calls = []
    with TestClient(make(storage, provider(calls, SUMMARY)), headers=AUTH) as c:
        saved = c.post(PATH, json={"model": "a/m", "input": INPUT}).json()["output"]
        other = {"Authorization": "Bearer air_other"}
        assert (
            c.post(
                PATH, json={"model": "a/m", "input": saved}, headers=other
            ).status_code
            == 400
        )
        assert (
            c.post(
                CHAT, json={"model": "a/m", "messages": saved}, headers=other
            ).status_code
            == 400
        )
        for fields in (
            {"stream": True},
            {"previous_response_id": "r"},
            {"input": []},
            {"conversation": "bad"},
        ):
            assert (
                c.post(
                    PATH, json={"model": "a/m", "input": INPUT, **fields}
                ).status_code
                == 400
            )
        assert len(calls) == 1


@pytest.mark.parametrize("restricted", [True, False])
async def test_compaction_admission(storage, restricted):
    from test_native_api import setup_native, upstream

    await setup_native(
        storage, Policy(aliases=["test"]) if restricted else Policy(), limit="0.000001"
    )

    def send(req):
        assert req.method == "GET"
        return upstream(req)

    with TestClient(make(storage, send), headers=AUTH) as c:
        res = c.post(PATH, json={"model": "a/m", "input": INPUT})
        assert res.status_code == (403 if restricted else 429), res.text


async def test_compacted_preflight(storage):
    from test_native_api import setup_native

    await setup_native(storage)
    calls = []

    def send(req):
        if req.url.path == "/v1/responses/input_tokens":
            assert json.loads(req.content)["input"][1]["content"] == SUMMARY
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 11}
            )
        return provider(calls, SUMMARY)(req)

    with TestClient(make(storage, send), headers=AUTH) as c:
        res = c.post(PATH, json={"model": "a/m", "input": INPUT})
        assert res.status_code == 200, res.text
        items = res.json()["output"] + [{"role": "user", "content": "next"}]
        count = c.post(
            "/v1/responses/input_tokens", json={"model": "a/m", "input": items}
        )
        assert count.json()["input_tokens"] == 11
        check = c.post(CHAT + "/validate", json={"model": "a/m", "messages": items})
        assert check.status_code == 200, check.text
        assert len(calls) == 1


async def test_compact_saved_alias(storage):
    import openai
    from inference.service import Router

    await seed(storage, Policy())
    calls = []

    def send(req):
        if req.url.path.endswith("/responses"):
            return httpx.Response(200, json=output(False))
        return provider(calls, SUMMARY)(req)

    app = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        api = openai.AsyncOpenAI(
            api_key="air_test", base_url="http://test/v1", http_client=c, max_retries=0
        ).responses
        saved = await api.create(
            model="a/m", input="hello", instructions="old instructions", store=True
        )
        result = await api.compact(
            model="test",
            previous_response_id=saved.id,
            input="next",
            instructions="keep names",
        )
        assert result.output[-1].type == "compaction"
        assert [x.content[0].text for x in result.output[:-1]] == ["hello", "next"]
        system, transcript = calls[-1]["messages"]
        assert "keep names" in system["content"]
        assert "old instructions" not in str(calls)
        assert [x["content"][0]["text"] for x in json.loads(transcript["content"])] == [
            "hello",
            "Hi",
            "next",
        ]
        assert (await api.retrieve(saved.id)).output_text == "Hi"
        await api.delete(saved.id)
        assert (
            await c.post(
                PATH,
                json={"model": "test", "previous_response_id": saved.id},
                headers=AUTH,
            )
        ).status_code == 404
        assert len(calls) == 1


async def test_compact_background_scope(storage):
    from inference.service import Router
    from storage import database as db
    from storage import job_store
    from test_native_api import OPENAI, RESP

    await seed(storage, Policy())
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
    calls = []

    def send(req):
        if req.url.path.endswith("/responses"):
            return httpx.Response(200, json=output(False))
        return provider(calls, SUMMARY)(req)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        queued = await c.post(OPENAI, json={**RESP, "background": True})
        body = {"model": "b/m", "previous_response_id": queued.json()["id"]}
        assert (await c.post(PATH, json=body)).status_code == 409
        assert await router.jobs.execute(await job_store.claim(storage)) == "succeeded"
        other = {"Authorization": "Bearer air_other"}
        assert (await c.post(PATH, json=body, headers=other)).status_code == 404
        assert (
            await c.post(PATH, json={**body, "conversation": "conv_bad"})
        ).status_code == 400
        assert not calls
        reply = await c.post(PATH, json=body)
        assert reply.status_code == 200, reply.text
        assert len(calls) == 1
        assert "Hi" in calls[0]["messages"][-1]["content"]

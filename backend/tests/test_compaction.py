import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_alias_execution import AUTH, CHAT, make, provider
from test_native_api import output
from test_routing import seed
from token_policy import Policy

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
    from test_embedding_providers import configure

    await configure(storage, service)
    calls = []

    def send(req):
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


async def test_scope(storage):
    import database as db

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

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from test_alias_execution import AUTH, CHAT, make, provider
from test_compaction import SUMMARY
from test_embedding_providers import configure
from test_native_api import OPENAI, output
from test_routing import seed

HISTORY = [
    {"role": "system", "content": "Be concise."},
    {"role": "user", "content": "plan a trip"},
    {"role": "assistant", "content": "Detailed plan. " * 100},
    {"role": "user", "content": "next"},
]
CONFIG = [{"type": "compaction", "compact_threshold": 500}]
CHAT_BODY = {"model": "a/m", "messages": HISTORY, "context_management": CONFIG}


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
    await configure(storage, service)
    calls = []

    def send(req):
        if req.method == "GET":
            return provider([])(req)
        calls.append(json.loads(req.content))
        assert "context_management" not in calls[-1]
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json=output(True))
        return provider([], SUMMARY)(req)

    with TestClient(make(storage, send), headers=AUTH) as c:
        reply = c.post(CHAT, json=CHAT_BODY)
        assert reply.status_code == 200, reply.text
        assert reply.headers["x-ai-compaction"] == "applied"
        assert len(calls) == 2
        assert "Detailed plan" in str(calls[0])
        assert "next" not in str(calls[0])
        assert "Detailed plan" not in str(calls[1])
        assert "next" in str(calls[1])


async def test_alias(storage):
    await seed(storage, Policy())
    calls = []
    with TestClient(make(storage, provider(calls, SUMMARY, "done")), headers=AUTH) as c:
        data = {**CHAT_BODY, "model": "test"}
        assert c.post(CHAT + "/validate", json=data).status_code == 200
        assert c.post(CHAT, json={**data, "max_calls": 1}).status_code == 400
        assert not calls
        reply = c.post(CHAT, json=data)
        assert reply.status_code == 200, reply.text
        assert len(calls) == 2
        assert calls[-1]["messages"] == [
            HISTORY[0],
            HISTORY[1],
            {"role": "assistant", "content": SUMMARY},
            HISTORY[3],
        ]


async def test_responses(storage):
    await seed(storage, Policy())
    calls = []

    def send(req):
        if req.url.path.endswith("/responses"):
            calls.append(json.loads(req.content))
            return httpx.Response(200, json=output(False))
        return provider(calls, SUMMARY)(req)

    with TestClient(make(storage, send), headers=AUTH) as c:
        data = {
            "model": "a/m",
            "instructions": "Only concise",
            "input": HISTORY[1:],
            "context_management": CONFIG,
            "store": True,
        }
        reply = c.post(OPENAI, json=data)
        assert reply.status_code == 200, reply.text
        assert len(calls) == 2
        assert "context_management" not in calls[-1]
        assert calls[-1]["instructions"] == "Only concise"
        assert calls[-1]["input"] == [
            HISTORY[1],
            {"role": "assistant", "content": SUMMARY},
            HISTORY[3],
        ]
        items = c.get(OPENAI + "/" + reply.json()["id"] + "/input_items")
        assert SUMMARY in items.text
        assert "Detailed plan" not in items.text


async def test_skips_and_validation(storage):
    await seed(storage, Policy())
    calls = []
    with TestClient(make(storage, provider(calls, "ok")), headers=AUTH) as c:
        for config in (
            [],
            CONFIG * 2,
            [{"type": "compaction", "compact_threshold": True}],
            [{"type": "compaction", "compact_threshold": 0}],
        ):
            assert (
                c.post(
                    CHAT, json={**CHAT_BODY, "context_management": config}
                ).status_code
                == 400
            )
        assert not calls
        for fields in (
            {"messages": [HISTORY[-1]]},
            {
                "context_management": [
                    {"type": "compaction", "compact_threshold": 100000}
                ]
            },
        ):
            result = c.post(CHAT, json={**CHAT_BODY, **fields})
            assert result.status_code == 200, result.text
            assert result.headers["x-ai-compaction"] == "skipped"
        assert len(calls) == 2


async def test_summary_failure_stops_answer(storage):
    await seed(storage, Policy())
    calls = []
    with TestClient(
        make(
            storage,
            provider(calls, httpx.Response(400, json={"error": {"message": "bad"}})),
        ),
        headers=AUTH,
    ) as c:
        result = c.post(CHAT, json=CHAT_BODY)
        assert result.status_code >= 400, result.text
        assert result.headers["x-ai-compaction"] == "failed"
        assert len(calls) == 1


async def test_background(storage):
    from inference.service import Router
    from storage import job_store

    await seed(storage, Policy())
    calls = []

    def send(req):
        if req.url.path.endswith("/responses"):
            calls.append(json.loads(req.content))
            return httpx.Response(200, json=output(False))
        return provider(calls, SUMMARY)(req)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), headers=AUTH, base_url="http://test"
    ) as c:
        queued = await c.post(
            OPENAI,
            json={
                "model": "a/m",
                "background": True,
                "input": HISTORY,
                "context_management": CONFIG,
            },
        )
        assert queued.status_code == 200
        assert not calls
        assert await router.jobs.execute(await job_store.claim(storage)) == "succeeded"
        assert len(calls) == 2
        assert "Detailed plan" not in str(calls[-1])
        assert (await c.get(queued.headers["location"])).json()["status"] == "completed"


async def test_sdk_continuation(storage):
    import openai
    from inference.service import Router

    await seed(storage, Policy())
    calls = []

    def send(req):
        if req.url.path.endswith("/responses"):
            calls.append(json.loads(req.content))
            answer = output(False)
            if len(calls) == 1:
                answer["output"][0]["content"][0]["text"] = HISTORY[2]["content"]
            return httpx.Response(200, json=answer)
        return provider(calls, SUMMARY)(req)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test"
    ) as c:
        api = openai.AsyncOpenAI(
            api_key="air_test", base_url="http://test/v1", http_client=c, max_retries=0
        ).responses
        first = await api.create(model="a/m", input="hi", store=True)
        second = await api.create(
            model="a/m",
            input="more",
            previous_response_id=first.id,
            context_management=CONFIG,
        )
        assert second.previous_response_id == first.id
        assert len(calls) == 3
        assert SUMMARY in str(calls[-1])
        assert "Detailed plan" not in str(calls[-1])


async def test_stream_duplicate(storage):
    from test_response_cache import stream_reply

    await seed(storage, Policy())
    calls = []
    headers = {"Idempotency-Key": "compact-once"}
    with TestClient(
        make(storage, provider(calls, SUMMARY, stream_reply())), headers=AUTH
    ) as c:
        body = {**CHAT_BODY, "stream": True}
        reply = c.post(CHAT, json=body, headers=headers)
        assert reply.status_code == 200, reply.text
        assert reply.headers["x-ai-compaction-tokens"] == "10"
        assert reply.text.endswith("data: [DONE]\n\n")
        assert c.post(CHAT, json=body, headers=headers).status_code == 409
        assert len(calls) == 2


async def test_nonshrinking_summary(storage):
    await seed(storage, Policy())
    calls = []
    with TestClient(
        make(storage, provider(calls, "too long " * 500, "answer")), headers=AUTH
    ) as c:
        result = c.post(CHAT, json=CHAT_BODY)
        assert result.headers["x-ai-compaction"] == "unchanged"
        assert calls[-1]["messages"] == HISTORY

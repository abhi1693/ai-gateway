"""Direct Responses routing through non-native transports."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from openai.types.responses import Response
from test_alias_execution import AUTH, make
from test_embedding_providers import configure
from test_native_api import OPENAI, OPENAI_COUNT, RESP, output, setup_native, upstream


@pytest.mark.parametrize("service", ["anthropic", "gemini"])
@pytest.mark.parametrize("tool", [False, True])
async def test_translated(storage, service, tool):
    base = await configure(storage, service)
    requests = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        requests.append(req)
        body = json.loads(req.content)
        content = [{"type": "text", "text": "hi"}] if service == "anthropic" else "hi"
        assert body["model"] == "m"
        assert body["messages"] == [{"role": "user", "content": content}]
        assert not {"input", "store", "metadata", "max_output_tokens"} & body.keys()
        assert "air_test" not in str(req.headers)
        if tool:
            assert len(body["tools"]) == 1
            assert body["tool_choice"] == (
                {"type": "auto"} if service == "anthropic" else "auto"
            )
        if service == "anthropic":
            assert str(req.url) == base + "/messages"
            assert req.headers["anthropic-version"] != "bad"
            result = output(True)
            if tool:
                assert body["tools"][0]["name"] == "lookup"
                result.update(
                    stop_reason="tool_use",
                    content=[
                        {"type": "tool_use", "id": "c1", "name": "lookup", "input": {}}
                    ],
                )
        else:
            assert str(req.url) == base + "/chat/completions"
            message = {"role": "assistant", "content": "Hi"}
            if tool:
                assert body["tools"][0]["function"]["name"] == "lookup"
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "lookup", "arguments": "{}"},
                            "private": "secret",
                        }
                    ],
                }
            result = {
                "choices": [
                    {
                        "message": message,
                        "finish_reason": "tool_calls" if tool else "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            }
        return httpx.Response(200, json=result)

    payload = {**RESP, "store": True, "metadata": {"test": "yes"}}
    if tool:
        payload.update(
            tools=[
                {
                    "type": "function",
                    "name": "lookup",
                    "parameters": {"type": "object"},
                    "strict": False,
                },
                {"type": "function", "name": "other", "parameters": {"type": "object"}},
            ],
            tool_choice={
                "type": "allowed_tools",
                "mode": "auto",
                "tools": [{"type": "function", "name": "lookup"}],
            },
        )
    with TestClient(make(storage, send), headers=AUTH) as client:
        assert OPENAI in client.get("/v1/models/a/m").json()["supported_endpoints"]
        reply = client.post(OPENAI, json=payload, headers={"anthropic-version": "bad"})
        assert reply.status_code == 200, reply.text
        assert len(requests) == 1
        assert "secret" not in reply.text
        answer = Response.model_validate_json(reply.content)
        assert answer.usage.total_tokens == 5
        assert answer.store
        if tool:
            assert answer.output[0].call_id == "c1"
        else:
            assert answer.output_text == "Hi"
        assert client.get(OPENAI + "/" + answer.id).json() == reply.json()


async def test_no_implicit_downgrade(storage):
    await setup_native(storage)

    def send(req):
        assert req.method == "GET"
        return upstream(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        for extra in (
            {"reasoning": {"summary": "auto"}},
            {"text": {"verbosity": "low"}},
            {"temperature": 0.2},
        ):
            reply = client.post(OPENAI, json={**RESP, "model": "b/m", **extra})
            assert reply.status_code == 400, reply.text
        assert (
            client.post(OPENAI_COUNT, json={"model": "b/m", "input": "hi"}).status_code
            == 400
        )


async def test_direct_account(storage, monkeypatch):
    import time

    from config.settings import Settings
    from inference.pool import Account, Limits, Pool
    from protocols import codex_chat
    from test_completions import metered

    account = Account("a", "ws://test", limits=Limits(False), checked=time.monotonic())
    account.cache.models = {"m"}
    account.cache.until = time.monotonic() + 60
    pool = Pool([account], None, False)
    cfg = Settings(accounts={"a": {}}, projects={"p": {"providers": ["codex"]}})

    async def generate(pool, pin, thread, turn, usage, *args, **kwargs):
        assert pin == "a"
        assert thread["model"] == "m"
        usage.update(input_tokens=3, output_tokens=2)
        yield "Hi"

    monkeypatch.setattr(codex_chat, "generate", generate)
    with await metered(storage, cfg, pool=pool) as client:
        assert OPENAI in client.get("/v1/models/a/m").json()["supported_endpoints"]
        reply = client.post(
            OPENAI, json={"model": "m", "input": "hi"}, headers={"X-AI-Provider": "a"}
        )
        assert reply.status_code == 200, reply.text
        assert Response.model_validate_json(reply.content).output_text == "Hi"
        streamed = client.post(
            OPENAI, json={"model": "a/m", "input": "hi", "stream": True}
        )
        assert "event: response.completed" in streamed.text, streamed.text
        assert account.active == 0


async def test_undeclared_tool_rejected(storage):
    await configure(storage, "gemini")

    def send(req):
        if req.method == "GET":
            return upstream(req)
        call = {
            "type": "function",
            "id": "c",
            "function": {"name": "private", "arguments": "{}"},
        }
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "tool_calls": [call]},
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        reply = client.post(OPENAI, json=RESP)
        assert reply.status_code == 502
        assert "private" not in reply.text


def test_subscription_response_options():
    from protocols.responses import Responses

    data = {"messages": [{"role": "user", "content": "hi"}]}
    assert Responses.translation_error(RESP, "responses", data) is None
    for protocol in ("responses", "codex"):
        assert (
            Responses.translation_error(
                RESP, protocol, {"messages": [{"role": "tool", "content": "ok"}]}
            )
            == "unsupported_tools"
        )

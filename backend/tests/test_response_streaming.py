"""Public Responses streams through native and translated providers."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from openai.types.responses import Response, ResponseStreamEvent
from pydantic import TypeAdapter
from test_alias_execution import AUTH, make
from test_aliases import A, B
from test_native_api import OPENAI, RESP, events, output, setup_native, upstream
from test_routing import update_alias

BODY = {**RESP, "model": "test", "stream": True, "store": True}


def sse(items):
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text="".join("data: " + json.dumps(item) + "\n\n" for item in items),
    )


def frames(reply):
    assert reply.status_code == 200, reply.text
    assert "[DONE]" not in reply.text
    return [
        json.loads(line[6:])
        for line in reply.text.splitlines()
        if line.startswith("data: ")
    ]


@pytest.mark.parametrize("model", ["b/m", "test"])
async def test_translated(storage, model):
    await setup_native(storage)
    await update_alias(storage, strategy="failover", targets=[B, A], streaming=True)

    def send(req):
        if req.method == "GET":
            return upstream(req)
        assert json.loads(req.content)["stream"]
        return sse(events(True))

    with TestClient(make(storage, send), headers=AUTH) as client:
        items = frames(client.post(OPENAI, json={**BODY, "model": model}))
        assert items[-1]["type"] == "response.completed", items
        sdk = TypeAdapter(ResponseStreamEvent)
        for i, item in enumerate(items):
            assert sdk.validate_python(item).sequence_number == i
        assert [
            e["delta"] for e in items if e["type"] == "response.output_text.delta"
        ] == ["Hi"]
        body = items[-1]["response"]
        assert body["id"] == items[0]["response"]["id"]
        assert (
            Response.model_validate(body).output_text == "Hi"
            and body["usage"]["total_tokens"] == 5
        )
        assert client.get(OPENAI + "/" + body["id"]).json() == body


@pytest.mark.parametrize("claude", [True, False])
@pytest.mark.parametrize("partial", [True, False])
async def test_retry_boundary(storage, claude, partial):
    await setup_native(storage)
    await update_alias(
        storage,
        strategy="failover",
        targets=[B, A] if claude else [A, B],
        streaming=True,
    )
    sent = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        sent.append(req.url.path)
        if len(sent) > 1:
            return sse(events(not claude))
        pre = events(claude)[: (3 if claude else 2) if partial else 1]
        return sse(
            [*pre, {"type": "error", "error": {"status": 503, "message": "private"}}]
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        reply = client.post(OPENAI, json=BODY)
        items = frames(reply)
        assert "private" not in reply.text
        assert len(sent) == (1 if partial else 2), reply.text
        assert items[-1]["type"] == ("error" if partial else "response.completed"), (
            reply.text
        )
        ids = {e["response"]["id"] for e in items if "response" in e}
        assert len(ids) == 1
        assert all(e["response"]["model"] == "test" for e in items if "response" in e)
        assert client.get(OPENAI + "/" + ids.pop()).status_code == (
            404 if partial else 200
        )


async def test_buffered_validation(storage):
    await setup_native(storage)
    await update_alias(
        storage,
        strategy="failover",
        targets=[A, B],
        streaming=True,
        validate_output=True,
    )

    def send(req):
        if req.method == "GET":
            return upstream(req)
        assert not json.loads(req.content).get("stream")
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send), headers=AUTH) as client:
        items = frames(client.post(OPENAI, json=BODY))
        assert items[-1]["type"] == "response.completed"
        assert items[-1]["response"]["model"] == "test"
        assert items[0]["response"]["id"] == items[-1]["response"]["id"]


@pytest.mark.parametrize("tool", [False, True])
async def test_chat_stream(storage, tool):
    from test_embedding_providers import configure

    await configure(storage, "gemini")

    def chunk(delta, finish=None):
        return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

    def send(req):
        if req.method == "GET":
            return upstream(req)
        assert req.url.path.endswith("/chat/completions")
        if tool:
            pieces = [
                chunk(
                    {
                        "tool_calls": [
                            {
                                "type": "function",
                                "id": "call1",
                                "index": 0,
                                "function": {"name": "lookup", "arguments": "{"},
                            }
                        ]
                    }
                ),
                chunk({"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]}),
                chunk({}, "tool_calls"),
            ]
        else:
            pieces = [
                chunk({"content": "one"}),
                chunk({"content": " two"}),
                chunk({}, "length"),
            ]
        pieces.append(
            {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 3}}
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="".join("data: " + json.dumps(c) + "\n\n" for c in pieces)
            + "data: [DONE]\n\n",
        )

    body = {**BODY, "model": "a/m"}
    if tool:
        body["tools"] = [
            {
                "type": "function",
                "name": "lookup",
                "parameters": {"type": "object"},
                "strict": False,
            }
        ]
    with TestClient(make(storage, send), headers=AUTH) as client:
        items = frames(client.post(OPENAI, json=body))
        assert items[-1]["type"] == (
            "response.completed" if tool else "response.incomplete"
        ), items
        sdk = TypeAdapter(ResponseStreamEvent)
        for event in items:
            sdk.validate_python(event)
        result = Response.model_validate(items[-1]["response"])
        assert result.usage.total_tokens == 5
        if tool:
            assert (
                result.output[0].call_id == "call1"
                and result.output[0].arguments == "{}"
            )
        else:
            assert (
                result.output_text == "one two"
                and result.incomplete_details.reason == "max_output_tokens"
            )


async def test_no_buffering_before_delta():
    from contextlib import AsyncExitStack

    from protocols.registry import parse
    from protocols.streaming import translated_stream

    sent = False

    async def source():
        nonlocal sent
        yield 'data: {"choices":[{"index":0,"delta":{"content":"first"}}]}\n\n'
        sent = True
        yield 'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
        yield "data: [DONE]\n\n"

    native, _ = parse({**RESP, "stream": True}, "responses", None)
    async with AsyncExitStack() as stack:
        stream = translated_stream(source(), stack, native, None, "m")
        async for raw in stream.body_iterator:
            if raw.startswith(b"event: response.output_text.delta"):
                assert not sent
                break
        else:
            pytest.fail("expected a text delta")
        await stream.body_iterator.aclose()


async def test_alias_stream_permission(storage):
    await setup_native(storage)
    with TestClient(
        make(storage, lambda _: pytest.fail("disabled stream was dispatched")),
        headers=AUTH,
    ) as client:
        reply = client.post(OPENAI, json=BODY)
        assert (
            reply.status_code == 403
            and reply.json()["error"]["code"] == "streaming_disabled"
        )


async def test_messages_tool_stream(storage):
    await setup_native(storage)

    def send(req):
        if req.method == "GET":
            return upstream(req)
        data = json.loads(req.content)
        assert [t["name"] for t in data["tools"]] == ["lookup"]
        assert data["tool_choice"] == {"type": "any", "disable_parallel_tool_use": True}
        parts = events(True)
        parts[1]["content_block"] = {
            "type": "tool_use",
            "id": "call1",
            "name": "lookup",
            "input": {},
        }
        parts[2]["delta"] = {"type": "input_json_delta", "partial_json": "{}"}
        parts[4]["delta"]["stop_reason"] = "tool_use"
        return sse(parts)

    tool = {
        "type": "function",
        "name": "lookup",
        "parameters": {"type": "object"},
        "strict": False,
    }
    with TestClient(make(storage, send), headers=AUTH) as client:
        items = frames(
            client.post(
                OPENAI,
                json={
                    **BODY,
                    "model": "b/m",
                    "tools": [tool, {**tool, "name": "other"}],
                    "tool_choice": {
                        "type": "allowed_tools",
                        "mode": "required",
                        "tools": [{"type": "function", "name": "lookup"}],
                    },
                    "parallel_tool_calls": False,
                },
            )
        )
        assert items[-1]["type"] == "response.completed", items
        call = items[-1]["response"]["output"][0]
        assert (
            call["name"] == "lookup"
            and call["arguments"] == "{}"
            and call["call_id"] == "call1"
        )

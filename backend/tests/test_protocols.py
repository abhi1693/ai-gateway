import pytest
from config.settings import ANTHROPIC_BASE, OPENAI_BASE, Provider
from protocols.output import OUTPUTS
from protocols.registry import ADAPTERS, Native, parse, paths


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (OPENAI_BASE, ["responses", "responses/input_tokens"]),
        (ANTHROPIC_BASE, ["messages", "messages/count_tokens"]),
        ("https://custom.example/v1", ["responses"]),
    ],
)
def test_discovery_and_execution_agree(url, expected):
    provider = Provider(base_url=url)
    assert list(paths(provider)) == expected
    assert set(ADAPTERS) == set(OUTPUTS)
    for name in ADAPTERS:
        for count in (True, False):
            request = Native(name, {}, None, count)
            assert request.matches(provider) == (request.path in expected)


@pytest.mark.parametrize(
    "path", ["responses/count_tokens", "messages/input_tokens", "unknown", "responses/"]
)
def test_unknown_path(path):
    with pytest.raises(ValueError):
        parse({}, path, None)


def test_attempts_do_not_change_client_request():
    request, view = parse(
        {"input": "hi", "model": "original", "store": True}, "responses", None
    )
    for limit in (2, 8):
        assert request.outbound("target", limit) == {
            "model": "target",
            "input": "hi",
            "max_output_tokens": limit,
            "store": False,
        }
    assert request.body["store"]
    assert request.body["model"] == view["model"] == "original"


def test_interleaved_streams_have_independent_state():
    first, second = OUTPUTS["messages"](), OUTPUTS["messages"]()
    first.event({"type": "message_start", "message": {}}, None)
    with pytest.raises(ValueError):
        second.event({"type": "message_stop"}, None)
    assert first.event({"type": "message_stop"}, None)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("messages", {"messages": "hi", "max_tokens": 2}),
        ("responses/input_tokens", {"input": "hi", "store": False}),
        (
            "messages/count_tokens",
            {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 2},
        ),
        ("responses", {"input": "hi", "thinking": {"type": "adaptive"}}),
    ],
)
def test_rejects_options_outside_protocol(path, body):
    with pytest.raises(ValueError):
        parse({"model": "m", **body}, path, None)


def test_responses_normalizes_parallel_tools_for_another_adapter():
    from copy import deepcopy

    from protocols import claude_messages
    from protocols.chat_protocol import _native_payload

    schema = {"type": "object", "properties": {}}
    tool = {"type": "function", "name": "lookup", "strict": True, "parameters": schema}
    calls = [
        {"type": "function_call", "call_id": key, "arguments": "{}", "name": "lookup"}
        for key in ("one", "two")
    ]
    results = [
        {"type": "function_call_output", "call_id": key, "output": key}
        for key in ("two", "one")
    ]
    body = {
        "model": "m",
        "instructions": "help",
        "input": [{"role": "user", "content": "hi"}, *calls, *results],
        "tools": [tool],
        "tool_choice": {"type": "function", "name": "lookup"},
        "parallel_tool_calls": False,
        "max_output_tokens": 80,
        "text": {"format": {"type": "json_schema", "name": "answer", "schema": schema}},
    }
    original = deepcopy(body)
    native, view = _native_payload(body, "responses", None, None, 1000, None)
    assert view["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "answer", "schema": schema},
    }
    translated = claude_messages.translate(view, "max_tokens")
    assert translated["system"] == [{"type": "text", "text": "help"}]
    assert translated["tools"] == [
        {"name": "lookup", "input_schema": schema, "strict": True}
    ]
    assert translated["tool_choice"] == {
        "type": "tool",
        "name": "lookup",
        "disable_parallel_tool_use": True,
    }
    assert [c["id"] for c in translated["messages"][1]["content"]] == ["one", "two"]
    assert [r["tool_use_id"] for r in translated["messages"][2]["content"]] == [
        "two",
        "one",
    ]
    assert native.outbound("m", 80) == {**original, "store": False}
    assert body == original


def test_responses_history_without_new_tools():
    from protocols.chat_protocol import _native_payload, validate_payload

    body = {
        "model": "m",
        "input": [
            {
                "type": "function_call",
                "call_id": "c",
                "name": "test",
                "arguments": "{}",
            },
            {"type": "function_call_output", "call_id": "c", "output": "done"},
        ],
    }
    _, view = _native_payload(body, "responses", None, None, 200, None)
    assert view["messages"][0]["tool_calls"] == [
        {"type": "function", "id": "c", "function": {"name": "test", "arguments": "{}"}}
    ]
    assert view["messages"][1] == {
        "role": "tool",
        "tool_call_id": "c",
        "content": "done",
    }
    with pytest.raises(ValueError):
        validate_payload(view, 200, False, True)


@pytest.mark.parametrize(
    "invalid",
    [
        {"input": [{"type": "function_call_output", "call_id": "", "output": "hi"}]},
        {
            "input": [
                {"type": "function_call", "call_id": "x", "name": "", "arguments": "{}"}
            ]
        },
        {"tools": [{"type": "function", "name": False}]},
        {"parallel_tool_calls": 1},
    ],
)
def test_responses_invalid_tools(invalid):
    with pytest.raises((ValueError, TypeError)):
        parse({"model": "m", "input": "hi", **invalid}, "responses", None)


def test_count_request_preserves_flat_tools_and_no_generation_controls():
    tool = {"type": "function", "name": "lookup"}
    body = {"model": "m", "input": "hi", "tools": [tool], "tool_choice": tool}
    native, view = parse(body, "responses/input_tokens", None)
    assert (
        view["tool_choice"]
        == view["tools"][0]
        == {"type": "function", "function": {"name": "lookup"}}
    )
    assert native.outbound("target", 100) == {**body, "model": "target"}


def test_parallel_calls_cannot_bypass_message_limit():
    from protocols.base import MAX_MESSAGES

    call = {
        "type": "function_call",
        "name": "lookup",
        "call_id": "x",
        "arguments": "{}",
    }
    with pytest.raises(ValueError):
        parse({"model": "m", "input": [call] * (MAX_MESSAGES + 1)}, "responses", None)


@pytest.mark.parametrize("length,offloaded", [(2, False), (65536, True)])
async def test_responses_json_scheduling(monkeypatch, length, offloaded):
    import json

    from concurrency import async_work
    from fastapi import Request
    from protocols import chat_protocol
    from protocols.output import deliver

    calls = []
    worker = async_work.compute

    async def observe(fn, *args, **kwargs):
        calls.append(fn.__name__)
        return await worker(fn, *args, **kwargs)

    monkeypatch.setattr(async_work, "compute", observe)
    text = "x" * length
    body = json.dumps({"model": "a/m", "input": text}).encode()

    async def read():
        return {"type": "http.request", "body": body}

    request = Request(
        {"type": "http", "headers": [], "native_protocol": "responses"}, read
    )
    view = await chat_protocol.payload(request)
    assert view["messages"] == [{"role": "user", "content": text}]
    answer = await deliver(
        {"output": text},
        len(body),
        request.scope["native_request"],
        None,
        stored_id=None,
    )
    assert json.loads(answer.body) == {"output": text}
    assert calls == (
        ["decode_input", "_native_payload", "Document"] if offloaded else []
    )


@pytest.mark.parametrize("kind", ["response.completed", "response.incomplete"])
async def test_protocol_rejects_missing_terminal_response(kind):
    import json

    import httpx
    from protocols import grok_responses

    event = json.dumps({"type": kind})
    upstream = httpx.Response(200, content=f"data: {event}\n\n")
    with pytest.raises(ValueError):
        await grok_responses.collect(upstream, "m", None)


async def test_protocol_empty_routed_response_without_meter():
    from contextlib import AsyncExitStack

    import httpx
    from protocols.output import receive

    native = Native("responses", {"model": "m"}, None)
    body = {"object": "response", "status": "completed", "output": []}
    async with AsyncExitStack() as stack:
        with pytest.raises(ValueError):
            await receive(
                httpx.Response(200, json=body),
                "application/json",
                {},
                native,
                None,
                stack,
                routed=True,
            )


async def test_protocol_empty_routed_stream_without_meter():
    import json
    from contextlib import AsyncExitStack

    import httpx
    from protocols.output import receive

    native = Native("responses", {"model": "m"}, None)
    event = json.dumps({"type": "response.completed", "response": {"output": []}})
    async with AsyncExitStack() as stack:
        response = await receive(
            httpx.Response(200, content=f"data: {event}\n\n"),
            "text/event-stream",
            {"stream": True},
            native,
            None,
            stack,
            routed=True,
        )
        frames = [frame async for frame in response.body_iterator]
    assert len(frames) == 1
    assert frames[0].startswith(b"event: error\n")
    assert b"provider_stream_interrupted" in frames[0]

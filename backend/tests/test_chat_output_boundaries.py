"""Fail closed on invalid adapter output and preserve a terminal stream error."""

import asyncio
import json
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from observability.measurements import Observation
from protocols import chat_output as chat
from protocols import claude_output as claude
from protocols import grok_responses
from sqlalchemy.exc import SQLAlchemyError

CHOICE = {"message": {"content": "answer"}, "finish_reason": "stop"}
REQUEST = {"tool_choice": {"type": "auto"}, "tools": [{"name": "lookup"}]}
CALL = {"type": "tool_use", "id": "call", "name": "lookup", "input": {}}


@pytest.mark.parametrize(
    "payload,exception",
    [
        ({"choices": [CHOICE], "created": True}, ValueError),
        ({"choices": [CHOICE], "created": 2**53}, ValueError),
        ({"choices": [CHOICE], "id": "unsafe\n"}, ValueError),
        ({"choices": [CHOICE], "service_tier": "x" * 513}, ValueError),
        (
            {
                "choices": [
                    {"finish_reason": "tool_calls", "message": {"tool_calls": []}}
                ]
            },
            ValueError,
        ),
        ({"choices": [None]}, TypeError),
        ({"choices": [{**CHOICE, "finish_reason": "unexpected"}]}, ValueError),
        ({"choices": {}}, ValueError),
    ],
)
def test_public_chat_result_rejects_ambiguous_metadata_and_choices(payload, exception):
    with pytest.raises(exception):
        chat.public_result(payload, "m", translated=True)


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"error": {}},
        {"error": {"code": "overloaded"}, "usage": {"total_tokens": 2}},
    ],
)
async def test_inconclusive_rejection_does_not_waive_a_charge(body):
    pricing = SimpleNamespace(capture=lambda _: None, rejected=True)
    from observability.usage import Usage

    meter = SimpleNamespace(pricing=pricing, stats=Usage(), observation=Observation())
    await chat.error_details(httpx.Response(429, json=body), meter, openai=True)
    assert not pricing.rejected


class BrokenStream(httpx.AsyncByteStream):
    def __init__(self, error):
        self.error = error

    async def __aiter__(self):
        yield b": connected\n\n"
        raise self.error


@pytest.mark.parametrize(
    "adapter,exception,code",
    [
        ("messages", httpx.ReadTimeout("private"), "provider_timeout"),
        ("chat", httpx.ReadError("private"), "upstream_error"),
    ],
)
async def test_provider_stream_transport_errors_are_sanitized(adapter, exception, code):
    response = httpx.Response(200, stream=BrokenStream(exception))
    meter = SimpleNamespace(priming=False, run=None, observation=Observation())
    if adapter == "chat":
        iterator = chat.events(response, "m", meter)
    else:
        iterator = claude.stream(response, REQUEST, "m", meter, False)
    frames = [frame async for frame in iterator]
    assert len(frames) == 1
    assert json.loads(frames[0][6:])["error"]["code"] == code
    assert "private" not in frames[0]
    assert meter.observation.failure == (
        "interrupted" if adapter == "chat" else "timeout"
    )
    assert not meter.observation.success


async def test_deadline_emits_one_terminal_error_even_if_settlement_also_fails():
    stopped = asyncio.Event()

    async def content():
        try:
            yield "data: initial\n\n"
            await asyncio.Event().wait()
        finally:
            stopped.set()

    stack = AsyncExitStack()
    settle = AsyncMock(side_effect=SQLAlchemyError("private detail"))
    stack.push_async_callback(settle)
    stream = chat.Stream(content(), stack)
    received = []

    async def send(message):
        received.append(message)

    await stream(
        {"execution_deadline": asyncio.get_running_loop().time() + 0.05},
        asyncio.Queue().get,
        send,
    )
    assert stopped.is_set()
    settle.assert_awaited_once()
    terminal = [m for m in received if m.get("more_body") is False]
    assert len(terminal) == 1
    error = terminal[0]["body"]
    assert json.loads(error[6:])["error"]["code"] == "alias_deadline_exceeded"
    assert b"private" not in error


@pytest.mark.parametrize(
    "usage",
    [
        {"input_tokens": 1, "cache_read_input_tokens": -1},
        {"output_tokens": True},
    ],
)
def test_malformed_native_counters_are_not_recorded(usage):
    with pytest.raises(ValueError):
        claude.capture_native_usage(usage, None)


@pytest.mark.parametrize(
    "extra",
    [
        {"role": "user"},
        {"stop_reason": "end_turn"},
        {"content": [{**CALL, "name": "undeclared"}]},
        {"content": [{**CALL, "input": []}]},
        {"content": [{"type": "unknown"}]},
        {
            "content": [{"type": "thinking", "thinking": "private"}],
            "stop_reason": "end_turn",
        },
    ],
)
def test_message_result_requires_public_assistant_content_and_valid_tools(extra):
    response = {
        "type": "message",
        "role": "assistant",
        "content": [CALL],
        "stop_reason": "tool_use",
    }
    with pytest.raises(ValueError):
        claude.result({**response, **extra}, REQUEST, None)


@pytest.mark.parametrize(
    "block,expected",
    [
        ({"type": "text", "text": False}, TypeError),
        ({"type": "server_tool_use"}, ValueError),
    ],
)
def test_invalid_message_block_cannot_start_a_public_stream(block, expected):
    stream = claude.MessagesStream(REQUEST, "m", None)
    with pytest.raises(expected):
        stream.start_block(block)


@pytest.mark.parametrize(
    "delta",
    [
        {"type": "input_json_delta", "partial_json": []},
        {"type": "text_delta", "text": "private"},
    ],
)
def test_message_delta_must_match_the_open_tool_block(delta):
    stream = claude.MessagesStream(REQUEST, "m", None)
    stream.start_block(CALL)
    with pytest.raises(ValueError):
        stream.delta(delta)


def test_omitted_tool_input_is_an_empty_object_and_array_input_is_invalid():
    stream = claude.MessagesStream(REQUEST, "m", None)
    stream.start_block(CALL)
    result = stream.end_block()
    call = result["choices"][0]["delta"]["tool_calls"][0]
    assert call["function"]["arguments"] == "{}"
    stream.start_block({**CALL, "id": "second"})
    stream.delta({"type": "input_json_delta", "partial_json": "[]"})
    with pytest.raises(ValueError):
        stream.end_block()


def test_multimodal_request_preserves_image_details_and_rejects_other_media():
    text = {"type": "text", "text": "what is shown?"}
    image = {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,AAAA", "detail": "low"},
    }
    message = {"role": "user", "content": [text, image]}
    request = {"model": "m", "messages": [message], "max_tokens": 20}
    result = grok_responses.translate(request, "max_tokens")
    assert result["input"][0]["content"] == [
        {"type": "input_text", "text": "what is shown?"},
        {
            "type": "input_image",
            "image_url": image["image_url"]["url"],
            "detail": "low",
        },
    ]
    message["content"].append({"type": "input_audio"})
    with pytest.raises(ValueError):
        grok_responses.translate(request, "max_tokens")


@pytest.mark.parametrize("partial", [False, True])
async def test_missing_terminal_response_records_whether_output_started(partial):
    body = (
        'data: {"type":"response.output_text.delta","delta":"hi"}\n\n'
        if partial
        else ""
    )
    response = httpx.Response(200, content=body)
    meter = SimpleNamespace(observation=Observation())
    with pytest.raises(ValueError):
        await grok_responses.collect(response, "m", meter)
    assert meter.observation.failure == ("interrupted" if partial else "empty_response")


async def test_response_timeout_never_ends_with_a_success_marker():
    response = httpx.Response(200, stream=BrokenStream(httpx.ReadTimeout("provider")))
    frames = [
        frame async for frame in grok_responses.stream(response, "m", None, False)
    ]
    assert json.loads(frames[-1][6:])["error"]["code"] == "provider_timeout"
    assert "[DONE]" not in "".join(frames)


def test_malformed_terminal_response_is_a_provider_error():
    with pytest.raises(ValueError):
        grok_responses.result({"status": "completed", "output": [{}]}, "m")


async def test_collection_ends_with_the_first_terminal_response():
    text = {"type": "output_text", "text": "done"}
    message = {"type": "message", "content": [text]}
    terminal = {
        "type": "response.completed",
        "response": {"status": "completed", "output": [message]},
    }
    delta = {"type": "response.output_text.delta", "delta": "d"}
    body = "".join(
        f"data: {json.dumps(event)}\n\n"
        for event in [delta, terminal, {"type": "error"}]
    )
    result = await grok_responses.collect(httpx.Response(200, content=body), "m", None)
    choice = result["choices"][0]
    assert choice["message"] == {"role": "assistant", "content": "done"}
    assert choice["finish_reason"] == "stop"

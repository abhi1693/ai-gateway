"""Responses SSE must deliver one coherent terminal outcome, including storage failures."""

import json
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from protocols import streaming
from protocols.completion import from_chat
from protocols.registry import Native
from storage import response_store

TOOLS = [{"type": "function", "name": "lookup", "parameters": {"type": "object"}}]
CALL = {
    "id": "call_1",
    "type": "function",
    "index": 0,
    "function": {"name": "lookup", "arguments": "{"},
}
BODY = {"input": "hello", "tools": TOOLS, "stream": True}


def chunk(delta, *, index=0, finish=None):
    choice = {"index": index, "delta": delta, "finish_reason": finish}
    return "data: " + json.dumps({"choices": [choice]}) + "\n\n"


async def source(parts):
    for part in parts:
        yield part
    yield "data: [DONE]\n\n"


async def frames(parts, native=None):
    async with AsyncExitStack() as stack:
        stream = streaming.translated_stream(
            source(parts), stack, native or Native("responses", BODY, None), None, "m"
        )
        return [
            json.loads(raw.split(b"data: ", 1)[1]) async for raw in stream.body_iterator
        ]


@pytest.mark.parametrize(
    "parts",
    [
        [chunk({"content": "invalid"}, index=1, finish="stop")],
        [chunk({"content": "invalid"}, index=False, finish="stop")],
        [chunk({"content": {"secret": "invalid"}}, finish="stop")],
        [chunk({"content": "one"}, finish="stop"), chunk({"content": "invalid"})],
        [chunk({}, finish="stop")],
        [chunk({"tool_calls": [{**CALL, "index": -1}]}, finish="tool_calls")],
        [chunk({"tool_calls": [{**CALL, "index": 2}]}, finish="tool_calls")],
        [
            chunk({"tool_calls": [CALL]}),
            chunk({"tool_calls": [{**CALL, "id": "different"}]}, finish="tool_calls"),
        ],
        [
            chunk(
                {
                    "tool_calls": [
                        {
                            **CALL,
                            "function": {"name": "lookup", "arguments": ["invalid"]},
                        }
                    ]
                },
                finish="tool_calls",
            )
        ],
        [
            chunk(
                {
                    "tool_calls": [
                        {**CALL, "function": {"name": "lookup", "arguments": []}}
                    ]
                },
                finish="tool_calls",
            )
        ],
    ],
)
async def test_malformed_deltas_never_publish_invalid_content_or_success(parts):
    received = await frames(parts)
    assert received[-1]["type"] == "error"
    assert received[-1]["code"] == "provider_stream_interrupted"
    assert "invalid" not in json.dumps(received)
    assert not any(event["type"] == "response.completed" for event in received)


async def test_continuations_emit_their_conversation_and_previous_response(monkeypatch):
    conversation = SimpleNamespace(row=SimpleNamespace(id="conv_first"))
    native = Native(
        "responses", BODY, None, previous_id="resp_one", conversation=conversation
    )
    save = AsyncMock(return_value=None)
    monkeypatch.setattr(response_store, "save", save)
    received = await frames([chunk({"content": "answer"}, finish="stop")], native)
    result = received[-1]["response"]
    assert result["status"] == "completed"
    assert result["previous_response_id"] == "resp_one"
    assert result["conversation"] == {"id": "conv_first"}
    assert result["output"][0]["content"][0]["text"] == "answer"
    assert [x["sequence_number"] for x in received] == list(range(len(received)))
    save.assert_awaited_once_with(None, result, None, conversation, None)


@pytest.mark.parametrize("verified", [True, False])
async def test_failed_storage_cannot_claim_a_completed_stream(monkeypatch, verified):
    native = Native("responses", {**BODY, "store": True}, None)
    save = AsyncMock(return_value="not saved")
    monkeypatch.setattr(response_store, "save", save)
    if verified:
        message = {"role": "assistant", "content": "answer"}
        response = from_chat(
            {"choices": [{"message": message, "finish_reason": "stop"}]},
            native.body,
            "m",
        )
        received = [
            json.loads(raw.split(b"data: ", 1)[1])
            async for raw in streaming.verified_events(response, native, None)
        ]
    else:
        received = await frames([chunk({"content": "answer"}, finish="stop")], native)
    assert received[-1]["type"] == "error"
    assert received[-1]["code"] == (
        "response_storage_failed" if verified else "provider_stream_interrupted"
    )
    assert not any(event["type"] == "response.completed" for event in received)
    save.assert_awaited_once()


async def test_stream_preparation_accepts_text_frames_and_propagates_a_public_failure():
    ready = streaming.ResponsesStream.ready
    assert await ready('event: response.output_text.delta\ndata: {"delta":"ok"}\n\n')
    failed = streaming.ResponsesStream.failure("project_limit", 429, "Please retry.")
    assert await ready(failed) is None
    error = json.loads(failed.split(b"data: ", 1)[1])
    assert error["type"] == "error"
    assert error["code"] == "project_limit"
    assert error["message"] == "Please retry."

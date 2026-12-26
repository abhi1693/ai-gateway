"""The Playground commits one terminal state before acknowledging a stream."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from api import playground
from storage import playground_store as store
from test_playground import submission


def frame(data):
    return b"data: " + json.dumps(data).encode() + b"\n\n"


async def test_multiple_choices_preserve_order_refusals_and_annotations():
    completion = playground.Completion()
    note = {"type": "url_citation", "url": "https://example.org"}
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,YQ=="}}
    first = {
        "object": "chat.completion.chunk",
        "id": "feed",
        "choices": [
            {"index": 1, "delta": {"refusal": "No", "annotations": [note]}},
            {"index": 0, "delta": {"content": "yes", "images": [image]}},
        ],
    }
    assert await completion.event(frame(first))
    assert await completion.event(
        frame(
            {
                "choices": [
                    {
                        "index": 1,
                        "delta": {"refusal": " thanks"},
                        "finish_reason": "stop",
                    },
                    {"index": 0, "delta": {"content": ""}, "finish_reason": "length"},
                ]
            }
        )
    )
    assert not await completion.event(
        frame({"choices": [], "usage": {"total_tokens": 4}})
    )
    assert not await completion.event(b"data: [DONE]\n\n")
    result = completion.result()
    assert result["object"] == "chat.completion"
    assert result["id"] == "feed"
    assert result["usage"] == {"total_tokens": 4}
    refusal, accepted = result["choices"]
    assert refusal == {
        "index": 1,
        "finish_reason": "stop",
        "message": {"role": "assistant", "annotations": [note], "refusal": "No thanks"},
    }
    assert accepted == {
        "index": 0,
        "finish_reason": "length",
        "message": {"role": "assistant", "images": [image], "content": "yes"},
    }


async def test_chat_limit_applies_across_frames_and_response_limit_per_event(
    monkeypatch,
):
    empty = frame({"choices": []})
    monkeypatch.setattr(playground, "LIMIT", len(empty))
    completion = playground.Completion()
    assert not await completion.event(empty)
    with pytest.raises(OverflowError):
        await completion.event(empty)
    responses = playground.ResponseEvents()
    event = frame({"type": "ping"})
    monkeypatch.setattr(playground, "LIMIT", len(event))
    assert not await responses.event(event)
    assert not await responses.event(event)
    large = frame({"type": "response.completed", "response": {"id": "too-large"}})
    with pytest.raises(OverflowError):
        await responses.event(large)
    assert responses.result() is None
    assert not responses.done


@pytest.mark.parametrize(
    ("event", "message"),
    [
        (
            {"type": "response.failed", "response": {"error": {"message": "nested"}}},
            "nested",
        ),
        ({"type": "error", "error": {"message": "direct"}}, "direct"),
        ({"type": "error", "message": "fallback"}, "fallback"),
    ],
)
async def test_responses_preserve_terminal_error_envelopes(event, message):
    events = playground.ResponseEvents()
    assert not await events.event(b"event: error\n" + frame(event))
    assert events.result() == {"error": {"message": message}}
    assert not events.done


@pytest.mark.parametrize("disconnect", [OSError, asyncio.CancelledError])
async def test_disconnect_persists_partial_text_and_releases_cache(storage, disconnect):
    turn = store.SendChat.model_validate(
        submission({"revision": 1, "token_id": "test"}, stream=True)
    )
    wire = playground.wire_request(turn.request)
    released = AsyncMock()
    chunk = frame({"choices": [{"index": 0, "delta": {"content": "partial"}}]})

    async def dispatch(child, read, forward, token, workspace):
        child["reuse"] = SimpleNamespace(finish=released)
        assert (await read())["body"] == wire
        assert (await read())["type"] == "http.disconnect"
        assert child["query_string"] == b""
        assert b"cookie" not in dict(child["headers"])
        await forward(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await forward({"type": "http.response.body", "body": chunk})

    async def fail_send(message):
        if message["type"] == "http.response.body":
            raise disconnect()

    scope = {
        "type": "http",
        "timeline": SimpleNamespace(id="request-id"),
        "headers": [(b"cookie", b"private")],
    }
    receive = AsyncMock(return_value={"type": "http.disconnect"})
    response = playground.GatewayResponse(
        storage,
        SimpleNamespace(dispatch=dispatch),
        (None, SimpleNamespace(id="local")),
        turn,
        wire,
    )
    with pytest.raises(disconnect):
        await response(scope, receive, fail_send)
    released.assert_awaited_once_with(False)
    saved = json.loads(await store.detail(storage, "local", turn.turn_id))
    assert saved["status"] == "cancelled"
    assert saved["response"]["choices"][0]["message"]["content"] == "partial"
    assert saved["first_token_ms"] is not None


@pytest.mark.parametrize("stream_started", [True, False])
async def test_incomplete_dispatch_never_signals_a_committed_answer(
    storage, stream_started
):
    body = store.SendChat.model_validate(
        submission({"revision": 1, "token_id": "test"}, stream=True)
    )
    flow = SimpleNamespace(finish=AsyncMock())

    async def dispatch(child, read, forward, token, workspace):
        child["reuse"] = flow
        if stream_started:
            await forward(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")],
                }
            )
            await forward(
                {"type": "http.response.body", "body": frame({"choices": []})}
            )

    scope = {
        "type": "http",
        "timeline": SimpleNamespace(id="request-id"),
        "headers": [],
    }
    response = playground.GatewayResponse(
        storage,
        SimpleNamespace(dispatch=dispatch),
        (None, SimpleNamespace(id="local")),
        body,
        playground.wire_request(body.request),
    )
    send = AsyncMock()
    await response(scope, AsyncMock(), send)
    flow.finish.assert_awaited_once_with(False)
    messages = [call.args[0] for call in send.await_args_list]
    saved = json.loads(await store.detail(storage, "local", body.turn_id))
    if stream_started:
        assert saved["status"] == "cancelled"
        assert messages[0]["status"] == 200
        assert messages[-1] == {"type": "http.response.body", "body": b""}
        assert all(b"[DONE]" not in part.get("body", b"") for part in messages)
    else:
        assert saved["status"] == "interrupted"
        assert messages[0]["status"] == 502
        assert json.loads(messages[-1]["body"])["error"]["code"] == "invalid_response"

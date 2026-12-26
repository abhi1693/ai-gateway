"""Only valid provider envelopes and committed response IDs reach a client."""

import json
from contextlib import AsyncExitStack
from types import SimpleNamespace

import httpx
import pytest
from fastapi.responses import JSONResponse
from observability.measurements import Observation
from observability.usage import Usage
from protocols import output
from protocols.registry import Native
from test_native_api import output as envelope


@pytest.mark.parametrize(
    "protocol,body,expected",
    [
        ("messages", [], TypeError),
        ("messages", {"error": {"message": "private"}}, ValueError),
        ("messages", {"type": "message", "role": "user"}, ValueError),
        (
            "messages",
            {"type": "message", "role": "assistant", "content": {}},
            TypeError,
        ),
        ("responses", {"object": "response", "status": "failed"}, ValueError),
        ("responses", {"object": "response", "status": "completed"}, ValueError),
    ],
)
async def test_invalid_envelopes_are_never_forwarded(protocol, body, expected):
    upstream = httpx.Response(200, json=body)
    native = Native(protocol, {}, None)
    async with AsyncExitStack() as stack:
        with pytest.raises(expected):
            await output.receive(upstream, "application/json", {}, native, None, stack)


@pytest.mark.parametrize("stream", [False, True])
async def test_mime_type_must_match_the_requested_delivery_mode(stream):
    native = Native("responses", {}, None)
    upstream = httpx.Response(200, content=b"not a response")
    async with AsyncExitStack() as stack:
        with pytest.raises(ValueError):
            await output.receive(
                upstream, "text/plain", {"stream": stream}, native, None, stack
            )


async def test_status_in_a_success_envelope_is_available_for_failover():
    native = Native("responses", {}, None)
    upstream = httpx.Response(200, json={"error": {"code": "insufficient_quota"}})
    meter = SimpleNamespace(observation=Observation(), stats=Usage(), run=None)
    async with AsyncExitStack() as stack:
        with pytest.raises(ValueError):
            await output.receive(
                upstream, "application/json", {}, native, meter, stack, routed=True
            )
    assert meter.observation.status == 429
    assert meter.observation.failure


def test_count_requests_cannot_be_rewritten_as_generations():
    native = Native("responses", {}, None, count_only=True)
    with pytest.raises(ValueError):
        output.translate({}, native, "m")
    assert output.validation_view({"status": "unknown"}, "m") == {}


async def stream(events, *, routed=False, store=False, meter=None):
    content = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    upstream = httpx.Response(200, content=content)
    native = Native(
        "responses", {"model": "alias", "input": "question", "store": store}, None
    )
    async with AsyncExitStack() as stack:
        response = await output.receive(
            upstream,
            "text/event-stream",
            {"stream": True},
            native,
            meter,
            stack,
            routed=routed,
        )
        return [
            json.loads(raw.split(b"data: ", 1)[1])
            async for raw in response.body_iterator
        ]


@pytest.mark.parametrize(
    "event",
    [
        {"type": "response.failed", "response": {"error": {"message": "private"}}},
        {"type": "message_start", "message": {"text": "private"}},
    ],
)
async def test_failed_or_foreign_frames_return_one_generic_error(event):
    frames = await stream([event])
    assert len(frames) == 1
    assert frames[0]["code"] == "provider_stream_interrupted"
    assert "private" not in json.dumps(frames)


async def test_routed_empty_stream_is_recorded_before_abort():
    meter = SimpleNamespace(observation=Observation(), stats=Usage(), run=None)
    terminal = {
        "type": "response.completed",
        "response": {**envelope(False), "output": []},
    }
    frames = await stream([terminal], routed=True, meter=meter)
    assert frames[0]["code"] == "provider_stream_interrupted"
    assert meter.observation.failure == "empty_response"
    assert not meter.observation.success


async def test_routed_stream_uses_one_public_identifier_for_all_frames():
    frames = await stream(
        [
            {
                "type": "response.output_text.delta",
                "response_id": "upstream",
                "delta": "Hi",
            },
            {"type": "response.completed", "response": envelope(False)},
        ],
        routed=True,
    )
    terminal = frames[-1]["response"]
    assert frames[0]["response_id"] == terminal["id"]
    assert terminal["id"] not in {"upstream", "resp_1"}
    assert terminal["model"] == "alias"
    assert not terminal["store"]


async def test_uncommitted_response_never_publishes_a_success_frame():
    frames = await stream(
        [{"type": "response.completed", "response": envelope(False)}], store=True
    )
    assert len(frames) == 1
    assert frames[0]["code"] == "provider_stream_interrupted"
    assert "response" not in frames[0]


async def test_verified_alias_stream_preserves_the_client_previous_id():
    native = Native("responses", {"stream": True}, None, previous_id="resp_previous")
    response = JSONResponse(envelope(False))
    async with AsyncExitStack() as stack:
        sent = await output.finish_alias(response, native, "alias", None, stack)
        frames = [
            json.loads(raw.split(b"data: ", 1)[1]) async for raw in sent.body_iterator
        ]
    terminal = frames[-1]["response"]
    assert terminal["previous_response_id"] == "resp_previous"
    assert terminal["model"] == "alias"
    assert not terminal["store"]


async def test_empty_buffered_output_preserves_usage_for_accounting():
    native = Native("responses", {}, None)
    upstream = httpx.Response(200, json={**envelope(False), "output": []})
    meter = SimpleNamespace(observation=Observation(), stats=Usage(), run=None)
    async with AsyncExitStack() as stack:
        with pytest.raises(ValueError):
            await output.receive(
                upstream, "application/json", {}, native, meter, stack, routed=True
            )
    assert meter.observation.failure == "empty_response"
    assert meter.stats.chat()["total_tokens"] == 5


def test_filtered_answer_is_distinct_from_a_malformed_answer():
    raw = {"status": "incomplete", "incomplete_details": {"reason": "content_filter"}}
    result = output.validation_view(raw, "m")
    assert result["choices"][0]["finish_reason"] == "content_filter"

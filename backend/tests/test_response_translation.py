"""Exercise the delivery boundary without enabling new provider routes."""

import json
from contextlib import AsyncExitStack
from copy import deepcopy

import httpx
import pytest
from openai import AsyncOpenAI
from openai.types.responses import Response
from protocols import claude_output, grok_responses
from protocols.chat_output import public_result
from protocols.completion import from_chat
from protocols.registry import parse
from providers.upstream import ProviderCall


def chat(content="hi", finish="stop", **extra):
    return {
        "created": 123,
        "model": "private",
        "id": "private",
        "choices": [
            {
                "message": {"role": "assistant", "content": content, **extra},
                "finish_reason": finish,
            }
        ],
    }


async def test_sdk_translation():
    payload = {"model": "public", "input": "hi", "metadata": {"test": "yes"}}
    native, _ = parse(payload, "responses", None, previous_id="resp_old")
    raw = chat(reasoning_content="private")
    stats = {
        "prompt_tokens": 5,
        "completion_tokens": 3,
        "prompt_tokens_details": {"cached_tokens": 2},
        "completion_tokens_details": {"reasoning_tokens": 1},
    }
    completion = public_result(raw, "private", usage=stats)
    async with AsyncExitStack() as stack:
        call = ProviderCall("public", None, None, stack, native=native)
        reply = await call.result(completion)
    assert reply.headers["cache-control"] == "no-store"
    assert b"private" not in reply.body

    def send(req):
        assert req.url.path == "/v1/responses"
        return httpx.Response(200, json=json.loads(reply.body))

    async with AsyncOpenAI(
        api_key="test",
        base_url="https://gateway.example/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(send)),
    ) as client:
        answer = await client.responses.create(**payload)
    assert answer.output_text == "hi"
    assert answer.id.startswith("resp_")
    assert answer.output[0].id.startswith("msg_")
    assert answer.model == "public"
    assert answer.metadata == payload["metadata"]
    assert answer.previous_response_id == "resp_old"
    assert answer.usage.total_tokens == 8
    assert answer.usage.input_tokens_details.cached_tokens == 2
    assert answer.usage.output_tokens_details.reasoning_tokens == 1
    Response.model_validate_json(reply.body)


@pytest.mark.parametrize(
    ("finish", "reason"),
    [("length", "max_output_tokens"), ("content_filter", "content_filter")],
)
@pytest.mark.parametrize("content", [None, "partial"])
def test_incomplete(finish, reason, content):
    result = Response.model_validate(from_chat(chat(content, finish), {}, "model"))
    assert result.status == "incomplete"
    assert result.incomplete_details.reason == reason
    assert result.usage is None
    if content:
        assert result.output[0].status == "incomplete"
    else:
        assert result.output == []


@pytest.mark.parametrize(
    "event", [{}, {"type": "response.output_text.delta", "delta": 1}]
)
async def test_responses_rejects_malformed_events(event):
    finish = {
        "type": "response.incomplete",
        "response": {"status": "incomplete", "output": []},
    }
    wire = "".join(f"data: {json.dumps(item)}\n\n" for item in (event, finish))
    upstream = httpx.Response(200, content=wire)
    frames = [
        frame async for frame in grok_responses.stream(upstream, "m", None, False)
    ]
    assert json.loads(frames[-1][6:])["error"]["code"] == "upstream_error"
    assert "[DONE]" not in "".join(frames)


async def test_responses_events_stop_at_first_terminal_response():
    events = [
        {"type": "response.created"},
        {
            "type": "response.incomplete",
            "response": {"status": "incomplete", "output": []},
        },
        {"type": "response.output_text.delta", "delta": "late"},
    ]
    wire = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    upstream = httpx.Response(200, content=wire)
    (result,) = [item async for item in grok_responses.events(upstream, "m", None)]
    assert result["choices"][0]["finish_reason"] == "length"


@pytest.mark.parametrize("final", ["hello", "different"])
async def test_responses_stream_reconciles_final_text(final):
    events = [
        {"type": "response.output_text.delta", "delta": "hel"},
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": final}],
                    }
                ],
            },
        },
    ]
    wire = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    upstream = httpx.Response(200, content=wire)
    frames = [
        frame async for frame in grok_responses.stream(upstream, "m", None, False)
    ]
    assert json.loads(frames[1][6:])["choices"][0]["delta"] == {"content": "hel"}
    if final == "hello":
        assert json.loads(frames[2][6:])["choices"][0]["delta"] == {"content": "lo"}
        assert frames[-1] == "data: [DONE]\n\n"
    else:
        assert json.loads(frames[-1][6:])["error"]["code"] == "upstream_error"
        assert "[DONE]" not in "".join(frames)


def test_responses_translation_rejects_function_call_after_text():
    output = [
        {"type": "message", "content": [{"type": "output_text", "text": "partial"}]},
        {"type": "function_call", "name": "lookup"},
    ]
    with pytest.raises(ValueError):
        grok_responses.result({"status": "completed", "output": output}, "m")


def test_refusal():
    result = Response.model_validate(from_chat(chat(None, refusal="declined"), {}, "m"))
    assert result.output[0].content[0].refusal == "declined"
    assert result.status == "completed"


def test_messages_tool_translation():
    blocks = [
        {"type": "tool_use", "id": key, "name": "lookup", "input": {"key": key}}
        for key in ("one", "two")
    ]
    source = {
        "model": "m",
        "type": "message",
        "role": "assistant",
        "stop_reason": "tool_use",
        "content": [{"type": "thinking", "thinking": "secret"}, *blocks],
        "usage": {
            "input_tokens": 5,
            "cache_read_input_tokens": 2,
            "cache_creation_input_tokens": 4,
            "output_tokens": 3,
        },
    }
    completion = claude_output.result(
        source, {"tools": [{"name": "lookup"}], "tool_choice": {"type": "auto"}}, None
    )
    request = {
        "tools": [
            {
                "type": "function",
                "name": "lookup",
                "parameters": {"type": "object"},
                "strict": False,
            }
        ]
    }
    original = deepcopy(completion)
    body = from_chat(completion, request, "m")
    assert completion == original
    assert "secret" not in json.dumps(body)
    result = Response.model_validate(body)
    assert result.usage.input_tokens == 11
    assert result.usage.total_tokens == 14
    assert result.usage.input_tokens_details.cached_tokens == 2
    assert result.usage.input_tokens_details.cache_write_tokens == 4
    assert [item.call_id for item in result.output] == ["one", "two"]
    assert [json.loads(item.arguments)["key"] for item in result.output] == [
        "one",
        "two",
    ]
    for override in (
        {"parallel_tool_calls": False},
        {"tool_choice": "none"},
        {"tools": []},
    ):
        with pytest.raises(ValueError):
            from_chat(completion, {**request, **override}, "m")


@pytest.mark.parametrize(
    "body",
    [
        chat(""),
        chat(None),
        chat("hi", "unexpected"),
        chat("hi", "tool_calls"),
        chat("hi", images=["x"]),
        {"choices": []},
        {"choices": chat()["choices"] * 2},
        {**chat(), "error": {"message": "private"}},
    ],
)
def test_invalid_completion(body):
    with pytest.raises(ValueError):
        from_chat(body, {}, "m")


async def test_invalid_output_is_not_recorded_as_success():
    from unittest.mock import Mock

    native, _ = parse({"model": "m", "input": "hi"}, "responses", None)
    meter = Mock(searxng=False)
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", meter, None, stack, native=native)
        incomplete = chat(None, "tool_calls", tool_calls=[{"id": "x"}])
        with pytest.raises(ValueError):
            await call.result(incomplete)
    meter.observation.completed.assert_not_called()


def test_structured_output():
    fmt = {
        "type": "json_schema",
        "name": "answer",
        "strict": True,
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    request = {
        "text": {"format": fmt},
        "reasoning": {"effort": "low"},
        "max_output_tokens": 64,
    }
    result = Response.model_validate(from_chat(chat("{}"), request, "m"))
    assert result.text.format.name == "answer"
    assert result.text.format.strict
    assert result.output_text == "{}"
    assert result.reasoning.effort == "low"
    assert result.max_output_tokens == 64

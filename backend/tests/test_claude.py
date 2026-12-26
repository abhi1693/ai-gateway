"""Gateway contracts for native Messages. No provider network access."""

import json
from types import SimpleNamespace

import httpx
import pytest
from config.settings import Settings
from fastapi.testclient import TestClient
from observability.measurements import Observation
from protocols.claude_messages import translate
from protocols.claude_output import MessagesStream
from test_completions import AUTH, CHAT, gateway

MODEL = "claude-test"
REQUEST = {"model": "work/" + MODEL, "messages": [{"role": "user", "content": "hi"}]}
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]
USAGE = {
    "input_tokens": 3,
    "cache_creation_input_tokens": 7,
    "cache_read_input_tokens": 10,
    "output_tokens": 2,
}
TEXT = {"type": "text", "text": "Hello"}
TOOL = {
    "type": "tool_use",
    "id": "toolu_1",
    "name": "lookup",
    "input": {"city": "Oslo"},
}
MESSAGE = {
    "role": "assistant",
    "type": "message",
    "model": MODEL,
    "usage": USAGE,
    "content": [TEXT],
    "stop_reason": "end_turn",
}


def client_for(reply, calls, model=MODEL):
    def send(request):
        assert request.headers["authorization"] == "Bearer workspace-key"
        assert request.headers["anthropic-version"] == "2026-10-21"
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": model,
                            "capabilities": {
                                "thinking": {
                                    "types": {"adaptive": {"supported": True}}
                                },
                                "effort": {
                                    "supported": True,
                                    "high": {"supported": True},
                                },
                                "structured_outputs": {"supported": True},
                            },
                        }
                    ]
                },
            )
        assert str(request.url) == "https://api.anthropic.com/v1/messages"
        calls.append(json.loads(request.content))
        return reply

    cfg = Settings(
        providers={
            "work": {
                "base_url": "https://api.anthropic.com/v1",
                "provider_id": "anthropic",
            }
        },
        projects={"app": {"providers": ["work"]}},
    )
    return TestClient(
        gateway(
            cfg,
            {AUTH["Authorization"]: "app"},
            transport=httpx.MockTransport(send),
            keys={"work": "workspace-key"},
        ),
        headers=AUTH,
    )


def test_native_chat():
    calls = []
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    reply = {
        **MESSAGE,
        "content": [
            {"type": "thinking", "thinking": "secret", "signature": "private"},
            TEXT,
        ],
    }
    with client_for(httpx.Response(200, json=reply), calls) as client:
        r = client.post(
            CHAT,
            json={
                **REQUEST,
                "messages": [
                    {"role": "developer", "content": "rules"},
                    *REQUEST["messages"],
                ],
                "stop": "END",
                "max_completion_tokens": 52,
                "reasoning_effort": "high",
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "example", "schema": schema},
                },
            },
        )
        assert r.status_code == 200, r.text
        assert calls == [
            {
                "model": MODEL,
                "messages": [
                    {"role": "user", "content": [{"type": "text", "text": "hi"}]}
                ],
                "system": [{"type": "text", "text": "rules"}],
                "stop_sequences": ["END"],
                "max_tokens": 52,
                "thinking": {"type": "adaptive"},
                "output_config": {
                    "effort": "high",
                    "format": {"type": "json_schema", "schema": schema},
                },
            }
        ]
        assert r.json()["choices"][0]["message"] == {
            "role": "assistant",
            "content": "Hello",
        }
        assert "secret" not in r.text
        assert r.json()["usage"] == {
            "prompt_tokens": 20,
            "completion_tokens": 2,
            "total_tokens": 22,
            "prompt_tokens_details": {"cached_tokens": 10, "cache_write_tokens": 7},
        }


def test_image():
    body = translate(
        {
            "model": MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/png;base64,YWJj"},
                        }
                    ],
                }
            ],
            "max_tokens": 2,
        },
        "max_tokens",
    )
    assert body["messages"][0]["content"] == [
        {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": "YWJj"},
        }
    ]


@pytest.mark.parametrize(
    "extra",
    [
        {"tools": TOOLS * 2},
        {
            "tools": [
                {
                    "type": "function",
                    "function": {"name": "lookup", "parameters": {"type": "array"}},
                }
            ]
        },
        {"tools": [{"type": "function", "function": {"name": "lookup", "strict": 1}}]},
        {"tool_choice": {"type": "function", "function": {"name": "unknown"}}},
        {"parallel_tool_calls": 1},
    ],
)
def test_claude_rejects_invalid_tool_settings(extra):
    data = {**REQUEST, "max_tokens": 32, "tools": TOOLS, **extra}
    with pytest.raises(ValueError):
        translate(data, "max_tokens")


@pytest.mark.parametrize(
    "message",
    [
        {"role": "developer", "content": "late instruction"},
        {"role": "user", "name": "guest", "content": "hi"},
    ],
)
def test_claude_rejects_unrepresentable_history(message):
    data = {**REQUEST, "messages": [*REQUEST["messages"], message], "max_tokens": 32}
    with pytest.raises(ValueError):
        translate(data, "max_tokens")


def test_claude_requires_object_arguments_for_tool_calls():
    call = {
        "type": "function",
        "id": "one",
        "function": {"name": "lookup", "arguments": "[]"},
    }
    assistant = {"role": "assistant", "content": "", "tool_calls": [call]}
    result = {"role": "tool", "tool_call_id": "one", "content": "sunny"}
    history = [*REQUEST["messages"], assistant, result]
    data = {**REQUEST, "messages": history, "tools": TOOLS, "max_tokens": 32}
    with pytest.raises(TypeError):
        translate(data, "max_tokens")


@pytest.mark.parametrize("ids", [("one",), ("one", "one")])
def test_claude_rejects_unanswered_or_duplicate_tool_calls(ids):
    calls = [
        {
            "type": "function",
            "id": key,
            "function": {"name": "lookup", "arguments": "{}"},
        }
        for key in ids
    ]
    assistant = {"role": "assistant", "content": "", "tool_calls": calls}
    result = {"role": "tool", "tool_call_id": "one", "content": "sunny"}
    history = [*REQUEST["messages"], assistant]
    if len(ids) > 1:
        history.append(result)
    data = {**REQUEST, "messages": history, "tools": TOOLS, "max_tokens": 32}
    with pytest.raises(ValueError):
        translate(data, "max_tokens")


def test_function_call_round_trip():
    calls = []
    reply = {**MESSAGE, "content": [TOOL], "stop_reason": "tool_use"}
    with client_for(httpx.Response(200, json=reply), calls) as client:
        r = client.post(
            CHAT,
            json={
                **REQUEST,
                "tools": TOOLS,
                "tool_choice": "required",
                "parallel_tool_calls": False,
            },
        )
        assert r.status_code == 200, r.text
        assert (
            calls[0]["tools"][0]["input_schema"] == TOOLS[0]["function"]["parameters"]
        )
        assert calls[0]["tool_choice"] == {
            "type": "any",
            "disable_parallel_tool_use": True,
        }
        choice = r.json()["choices"][0]
        assert choice["finish_reason"] == "tool_calls"
        message = choice["message"]
        assert (
            json.loads(message["tool_calls"][0]["function"]["arguments"])
            == TOOL["input"]
        )
    with client_for(httpx.Response(200, json=MESSAGE), calls) as client:
        r = client.post(
            CHAT,
            json={
                **REQUEST,
                "tools": TOOLS,
                "messages": [
                    *REQUEST["messages"],
                    message,
                    {"role": "tool", "tool_call_id": "toolu_1", "content": "sunny"},
                ],
            },
        )
        assert r.status_code == 200, r.text
        assert calls[-1]["messages"][-2:] == [
            {"role": "assistant", "content": [TOOL]},
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": "sunny",
                    }
                ],
            },
        ]


@pytest.mark.parametrize(
    "extra",
    [
        {"seed": 1},
        {"reasoning_effort": "low"},
        {"tools": [{"type": "web_search"}]},
        {"temperature": 0.2},
        {"response_format": {"type": "json_object"}},
    ],
)
def test_unsupported_before_dispatch(extra):
    calls = []
    with client_for(None, calls) as client:
        assert client.post(CHAT, json={**REQUEST, **extra}).status_code == 400
        assert not calls


@pytest.mark.parametrize(
    "tool,include,interrupted",
    [
        (False, True, False),
        (False, False, False),
        (True, True, False),
        (False, True, True),
    ],
)
def test_messages_stream(tool, include, interrupted):
    events = [
        {
            "type": "message_start",
            "message": {
                **MESSAGE,
                "content": [],
                "usage": {**USAGE, "output_tokens": 0},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "secret"},
        },
        {"type": "content_block_stop", "index": 0},
        {"type": "ping"},
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": (
                {**TOOL, "input": {}} if tool else {"type": "text", "text": ""}
            ),
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": (
                {"type": "input_json_delta", "partial_json": "{}"}
                if tool
                else {"type": "text_delta", "text": "hello"}
            ),
        },
        {"type": "content_block_stop", "index": 1},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use" if tool else "end_turn"},
            "usage": {"output_tokens": 5},
        },
    ]
    if not interrupted:
        events.append({"type": "message_stop"})
    wire = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    calls = []
    with client_for(
        httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=wire
        ),
        calls,
    ) as client:
        body = {**REQUEST, "stream": True, "stream_options": {"include_usage": include}}
        if tool:
            body["tools"] = TOOLS
        r = client.post(CHAT, json=body)
        assert r.status_code == 200, r.text
        assert "stream_options" not in calls[0]
        assert calls[0]["stream"]
        assert "secret" not in r.text
        if interrupted:
            assert "upstream_error" in r.text
            assert "[DONE]" not in r.text
            return
        assert r.text.endswith("data: [DONE]\n\n")
        chunks = [
            json.loads(line[6:])
            for line in r.text.splitlines()
            if line.startswith("data: {")
        ]
        if include:
            assert chunks.pop()["usage"]["total_tokens"] == 25
        assert all("usage" not in chunk for chunk in chunks)
        if tool:
            assert chunks[1]["choices"][0]["delta"]["tool_calls"][0]["id"] == "toolu_1"
            assert (
                chunks[2]["choices"][0]["delta"]["tool_calls"][0]["function"][
                    "arguments"
                ]
                == "{}"
            )
        else:
            assert chunks[1]["choices"][0]["delta"]["content"] == "hello"


@pytest.mark.parametrize(
    "event",
    [
        {"type": "message_stop"},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_start", "message": MESSAGE},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
    ],
)
def test_out_of_order_messages_stream_fails_without_done(event):
    start = {"type": "message_start", "message": {**MESSAGE, "content": []}}
    finish = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}
    events = [start, event, finish, {"type": "message_stop"}]
    wire = "".join(f"data: {json.dumps(item)}\n\n" for item in events)
    reply = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=wire
    )
    with client_for(reply, []) as client:
        response = client.post(CHAT, json={**REQUEST, "stream": True})
    assert "upstream_error" in response.text
    assert "[DONE]" not in response.text


def test_claude_stream_records_provider_model_and_waits_for_stop():
    meter = SimpleNamespace(observation=Observation())
    stream = MessagesStream(REQUEST, MODEL, meter)
    message = {"role": "assistant", "model": "provider-model", "content": []}
    stream.accept({"type": "message_start", "message": message})
    assert meter.observation.reported_model == "provider-model"
    stream.accept({"type": "content_block_start", "index": 0, "content_block": TEXT})
    stream.accept({"type": "content_block_stop", "index": 0})
    stream.accept({"type": "message_delta", "delta": {"stop_reason": "end_turn"}})
    assert not meter.observation.success
    stream.stop_message(include_usage=False)
    assert meter.observation.success


def test_claude_stream_rejects_non_assistant_start():
    stream = MessagesStream(REQUEST, MODEL, None)
    with pytest.raises(ValueError):
        stream.accept({"type": "message_start", "message": {"role": "user"}})


@pytest.mark.parametrize("index", [False, 0.0, "0", 1])
def test_stream_rejects_invalid_block_index(index):
    stream = MessagesStream(REQUEST, MODEL, None)
    stream.accept({"type": "message_start", "message": {**MESSAGE, "content": []}})
    with pytest.raises(ValueError):
        stream.accept(
            {"type": "content_block_start", "index": index, "content_block": TEXT}
        )
    assert stream.block is None


def test_discovery_and_preflight_use_native_options():
    calls = []
    with client_for(None, calls) as client:
        options = client.options(CHAT, params={"model": REQUEST["model"]}).json()
        assert "tool" in options["message_roles"]
        assert "tools" in options["common_parameters"]
        assert "temperature" not in options["common_parameters"]
        for extra, valid in [
            ({"tools": TOOLS}, True),
            ({"temperature": 0}, False),
            ({"tools": [{}]}, False),
        ]:
            preview = client.post(CHAT + "/validate", json={**REQUEST, **extra}).json()
            assert preview["valid"] is valid, preview
        assert not calls


@pytest.mark.parametrize(
    "reason,finish",
    [
        ("max_tokens", "length"),
        ("refusal", "content_filter"),
        ("stop_sequence", "stop"),
    ],
)
def test_stop_reasons(reason, finish):
    with client_for(
        httpx.Response(200, json={**MESSAGE, "stop_reason": reason}), []
    ) as client:
        result = client.post(CHAT, json=REQUEST).json()
        assert result["choices"][0]["finish_reason"] == finish


def test_unrequested_tool_rejected():
    reply = {**MESSAGE, "content": [TOOL], "stop_reason": "tool_use"}
    with client_for(httpx.Response(200, json=reply), []) as client:
        result = client.post(CHAT, json=REQUEST)
        assert result.status_code == 502
        assert "Oslo" not in result.text


def test_native_rejection_explains_billing_without_echoing_provider():
    reply = httpx.Response(
        400,
        json={
            "error": {
                "type": "invalid_request_error",
                "message": "Your credit balance is too low to access the Anthropic API. private",
            }
        },
    )
    with client_for(reply, []) as client:
        response = client.post(CHAT, json=REQUEST)
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["provider_error"] == {"code": "insufficient_quota"}
    assert "credits" in error["message"]
    assert "private" not in response.text


@pytest.mark.parametrize(
    "model",
    ["claude-fable-5-2", "claude-mythos-5-1", "claude-opus-5-6", "claude-sonnet-5-5"],
)
def test_forced_tool_restrictions(model):
    calls = []
    data = {**REQUEST, "tools": TOOLS, "model": "work/" + model}
    with client_for(
        httpx.Response(200, json={**MESSAGE, "model": model}), calls, model
    ) as client:
        for choice in (
            "required",
            {"type": "function", "function": {"name": "lookup"}},
        ):
            payload = {**data, "tool_choice": choice}
            assert (
                client.post(CHAT + "/validate", json=payload).json()["valid"] is False
            )
            response = client.post(CHAT, json=payload)
            assert response.status_code == 400
            assert (
                response.json()["error"]["code"] == "forced_tool_choice_not_supported"
            )
            assert "auto" in response.json()["error"]["message"]
        assert not calls
        assert client.post(CHAT, json=data).is_success
        assert calls[0]["tool_choice"] == {"type": "auto"}

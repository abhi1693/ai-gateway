"""Reject ambiguous routing and malformed requests before provider dispatch."""

import json
from unittest.mock import AsyncMock

import pytest
from fastapi import Request
from protocols import chat_protocol as chat
from starlette.datastructures import Headers
from test_routing import DATA


def test_multiple_provider_selectors_cannot_override_a_grant():
    request = {"model": "m", "provider": "a"}
    headers = Headers({"x-ai-provider": "b"})
    with pytest.raises(ValueError):
        chat.chat_target(request, headers)
    assert chat.chat_target({"model": "m"}, Headers()) is None


@pytest.mark.parametrize(
    "change",
    [
        {"model": None},
        {"answers": {}},
        {"answers": {"safety": {"type": "choice"}}},
        {"usage": {"output_tokens": 1}},
        {"usage": {"input_tokens": 1, "output_tokens": True}},
    ],
)
def test_malformed_decision_cannot_be_charged_as_a_completed_call(change):
    questions = {"safety": {"type": "score"}}
    response = {
        "model": "m",
        "answers": {"safety": {"type": "score", "score": 1}},
        "usage": {"input_tokens": 2, "output_tokens": 1},
        **change,
    }
    with pytest.raises(ValueError):
        chat.decision_result(response, questions)


@pytest.mark.parametrize(
    "options",
    [
        {"routing_task": "   "},
        {"web_search_options": {"provider": "undisclosed"}},
        {"reasoning_effort": "MiXeD"},
        {"top_p": True},
        {"seed": 1.5},
        {"stop": []},
        {"stop": ["end", 1]},
        {"stream": "false"},
        {"messages": []},
        {"messages": [{"role": "assistant", "content": None, "tool_calls": []}]},
        {"messages": [{"role": "tool", "content": "result", "tool_call_id": 0}]},
        {"messages": [{"role": "assistant", "content": "", "tool_calls": []}]},
        {"messages": [{"role": "assistant", "content": "hi", "name": 0}]},
    ],
)
def test_invalid_sampling_or_history_is_rejected(options):
    data = {**DATA, **options}
    with pytest.raises(ValueError):
        chat.validate_payload(
            data, 100, decision=False, allow_tools=False, tool_history=True
        )


def test_decision_input_has_a_hard_limit_even_for_rich_content(monkeypatch):
    monkeypatch.setattr(chat, "INPUT_LIMIT", 32)
    raw = json.dumps({"state": "x" * 64})
    with pytest.raises(OverflowError):
        chat.parse(raw, decision=True)


def test_chat_storage_requires_a_request_scope():
    body = json.dumps({**DATA, "store": True})
    meter = object()
    with pytest.raises(ValueError):
        chat.parse(body, meter=meter)


def request(data, **scope):
    content = json.dumps(data).encode()
    read = AsyncMock(return_value={"type": "http.request", "body": content})
    return Request({"type": "http", "headers": [], **scope}, read)


async def test_native_image_rejection_preserves_the_attachment_error():
    content = [{"type": "input_image", "image_url": "https://external.invalid/private"}]
    data = {"model": "a/m", "input": [{"role": "user", "content": content}]}
    source = request(data, native_protocol="responses")
    response = await chat.payload(source)
    assert response.status_code == 400
    assert json.loads(response.body)["error"]["code"] == "invalid_attachment"
    assert "native_request" not in source.scope
    assert b"external.invalid" not in response.body


async def test_malformed_upload_decoder_result_cannot_reach_the_provider(monkeypatch):
    decoder = AsyncMock(return_value=(object(), None))
    monkeypatch.setattr(chat.uploads, "multipart", decoder)
    response = await chat.payload(request({}, transcription_request="transcription"))
    assert response.status_code == 400
    assert json.loads(response.body)["error"]["code"] == "invalid_request"


def test_only_decoded_objects_can_be_extended_with_conversation_history():
    with pytest.raises(ValueError):
        chat._native_payload(b"[]", "responses", None, True, 2, None)


def test_decision_does_not_accept_an_unspecified_question_type():
    data = {"model": "m", "state": "hello", "questions": {"q": {}}}
    with pytest.raises(ValueError):
        chat.validate_payload(data, 50, decision=True, allow_tools=False)

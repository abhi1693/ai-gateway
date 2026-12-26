"""Native requests preserve supported provider semantics and reject ambiguous history."""

import pytest
from fastapi import HTTPException
from protocols import claude_messages, completion, history
from protocols.messages import Messages
from protocols.responses import Responses

USER = {"role": "user", "content": "hello"}
FUNCTION = {"type": "function", "name": "lookup"}


@pytest.mark.parametrize(
    "payload,error",
    [
        ({"input": [{**USER, "account": "a"}]}, ValueError),
        ({"input": [{"role": "user", "content": []}]}, ValueError),
        ({"instructions": []}, ValueError),
        ({"tools": FUNCTION}, TypeError),
        ({"tools": [FUNCTION, FUNCTION]}, ValueError),
        ({"tool_choice": "required"}, ValueError),
        (
            {"tools": [FUNCTION], "tool_choice": {"type": "function", "name": "other"}},
            ValueError,
        ),
        ({"tools": [FUNCTION], "tool_choice": {"type": "computer"}}, ValueError),
        ({"text": "json"}, TypeError),
        (
            {
                "input": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_image", "image_url": "data:", "extra": True}
                        ],
                    }
                ]
            },
            ValueError,
        ),
        (
            {"input": [{"type": "function_call_output", "call_id": "1", "output": []}]},
            ValueError,
        ),
    ],
)
def test_responses_rejects_ambiguous_requests(payload, error):
    with pytest.raises(error):
        Responses().view({"model": "m", "input": "hi", **payload}, None, False)


def test_unknown_output_format_has_a_public_validation_error():
    with pytest.raises(HTTPException) as failure:
        Responses().view(
            {"model": "m", "input": "hi", "text": {"format": {"type": "xml"}}},
            None,
            False,
        )
    assert failure.value.status_code == 400
    assert failure.value.detail == "invalid_response_format"


@pytest.mark.parametrize(
    "protocol,extra,issue",
    [
        ("embeddings", {}, "unsupported_responses_model"),
        (
            "chat",
            {"tools": [{**FUNCTION, "scope": "external"}]},
            "unsupported_responses_options",
        ),
        (
            "chat",
            {"text": {"format": {"type": "text", "style": "detailed"}}},
            "unsupported_responses_options",
        ),
    ],
)
def test_translation_never_drops_an_unsupported_option(protocol, extra, issue):
    assert Responses.translation_error(extra, protocol, {"messages": [USER]}) == issue


def test_trailing_calls_are_retained_for_history_validation():
    calls = [
        {"type": "function_call", "name": "lookup", "arguments": "{}", "call_id": key}
        for key in ("a", "b")
    ]
    messages = list(Responses().messages([USER, *calls]))
    assert messages[-1]["role"] == "assistant"
    assert [call["id"] for call in messages[-1]["tool_calls"]] == ["a", "b"]
    with pytest.raises(HTTPException) as failure:
        history.validate_tool_history([*messages, USER])
    assert failure.value.detail == "invalid_tool_history"


@pytest.mark.parametrize("ids", [["a", "a"], ["   "]])
def test_every_tool_call_requires_a_unique_nonblank_id(ids):
    calls = [{"id": key} for key in ids]
    with pytest.raises(HTTPException) as failure:
        history.validate_tool_history([{"role": "assistant", "tool_calls": calls}])
    assert failure.value.detail == "invalid_tool_history"


@pytest.mark.parametrize(
    "bad", [[], {"role": "user", "content": []}, {"role": "user", "content": ["plain"]}]
)
def test_saved_conversations_require_typed_nonempty_items(bad):
    with pytest.raises(HTTPException) as failure:
        history.normalize(bad)
    assert failure.value.detail == "invalid_conversation_request"


def test_message_tool_results_and_stop_sequences_remain_visible_to_policy():
    block = {
        "type": "tool_result",
        "tool_use_id": "call",
        "content": [{"type": "text", "text": "42"}],
    }
    native = {
        "model": "m",
        "max_tokens": 20,
        "messages": [{"role": "user", "content": [block]}],
        "tools": [{"name": "lookup", "input_schema": {"type": "object"}}],
        "tool_choice": {"type": "any"},
        "stop_sequences": ["end"],
    }
    view = Messages().view(native, None, False)
    assert view["tool_choice"] == "required"
    assert view["stop"] == ["end"]
    assert "42" in view["messages"][0]["content"]


@pytest.mark.parametrize(
    "extra",
    [
        {"thinking": {"type": "other"}},
        {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "image", "source": {"type": "url"}}],
                }
            ]
        },
        {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "tool_result", "cache_control": {}}],
                }
            ]
        },
    ],
)
def test_unsupported_native_thinking_image_and_cache_options(extra):
    with pytest.raises(ValueError):
        Messages().view(
            {"model": "m", "max_tokens": 20, "messages": [USER], **extra}, None, False
        )


@pytest.mark.parametrize(
    "extra",
    [
        {"tools": [{"type": "function", "function": {"name": "untrusted name"}}]},
        {
            "tools": [{"type": "function", "function": {"name": "lookup"}}],
            "tool_choice": "maybe",
        },
        {"messages": [{"role": "user", "content": [{"type": "input_audio"}]}]},
        {"messages": [{"role": "assistant", "content": ""}]},
    ],
)
def test_messages_translation_rejects_unusable_content_or_tools(extra):
    with pytest.raises(ValueError):
        claude_messages.translate(
            {"model": "m", "max_tokens": 10, "messages": [USER], **extra}, "max_tokens"
        )


def test_completion_requires_text_and_never_invents_missing_usage():
    assert completion.response_usage({"total_tokens": 20}) is None
    malformed = {"message": {"content": ["not text"]}, "finish_reason": "stop"}
    with pytest.raises(TypeError):
        completion.from_chat({"choices": [malformed]}, {}, "m")

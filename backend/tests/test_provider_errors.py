"""Only safe explanations can reach a client, trace or job."""

import httpx
import pytest
from protocols.chat_output import error_details, event_data
from protocols.chat_protocol import provider_hint
from providers.provider_errors import diagnostic


@pytest.mark.parametrize(
    "body,expected,hint",
    [
        (
            {
                "error": {
                    "message": "This model does not support the parameter temperature",
                    "code": "unsupported_parameter",
                }
            },
            {"code": "unsupported_parameter", "param": "temperature"},
            "Remove",
        ),
        (
            {"error": "prompt is too long: private"},
            {"code": "context_length_exceeded"},
            "context window",
        ),
        (
            {"error": {"message": "max_tokens: 90000 exceeds maximum allowed"}},
            {"param": "max_tokens", "reason": "token_limit"},
            "Lower",
        ),
        (
            {
                "error": {
                    "message": "unexpected tool_use_id found in tool_result blocks"
                }
            },
            {"reason": "tool_results"},
            "call ID",
        ),
        (
            {
                "error": {
                    "details": [
                        {
                            "fieldViolations": [
                                {"field": "top_p", "description": "Field required"}
                            ]
                        }
                    ]
                }
            },
            {"code": "missing_required_parameter", "param": "top_p"},
            "requires top_p",
        ),
        (
            {"detail": [{"loc": ["body", "messages", 0], "msg": "private"}]},
            {"param": "messages"},
            "messages",
        ),
        (
            {"error": {"message": "temperature: Extra inputs are not permitted"}},
            {"code": "unsupported_parameter", "param": "temperature"},
            "Remove",
        ),
        (
            {
                "error": {
                    "message": "private model input rejected",
                    "code": {},
                    "param": ["private"],
                }
            },
            None,
            "Check the model",
        ),
        (
            {"error": {"message": "private", "code": "private", "param": "private"}},
            None,
            "Check the model",
        ),
    ],
)
async def test_safe_diagnostics(body, expected, hint):
    response = httpx.Response(
        400, json=body, headers={"x-request-id": "req_" + "a" * 32}
    )
    detail = await error_details(response, None, openai=False)
    assert detail == expected
    assert hint in provider_hint(400, detail)


async def test_plain_text_error():
    response = httpx.Response(422, text="Invalid schema for response_format: private")
    detail = await error_details(response, None, openai=False)
    assert detail == {"reason": "schema", "param": "response_format"}
    assert "JSON schema" in provider_hint(422, detail)


@pytest.mark.parametrize(
    "status,message,expected",
    [
        (403, "Organization verification required for this model", "verification"),
        (503, "The server is overloaded right now", "capacity"),
    ],
)
def test_safe_provider_reason_phrases(status, message, expected):
    assert diagnostic({}, {"error": {"message": message}}, status, openai=False) == {
        "reason": expected
    }


@pytest.mark.parametrize("size", [65536, 65537])
async def test_error_body_limit(size):
    body = b'{"error":"prompt is too long: private"}'.ljust(size)
    response = httpx.Response(
        400, content=body, headers={"content-type": "application/json"}
    )
    detail = await error_details(response, None, openai=False)
    assert detail == ({"code": "context_length_exceeded"} if size == 65536 else None)


async def test_event_lines_across_chunks():
    async def chunks():
        yield b": keepalive\r\nevent: message\nid: 1\nretry: 100\n\nda"
        yield b"ta: \r\ndata: hel"
        yield b"lo\ndata: final"

    response = httpx.Response(200, content=chunks())
    assert [data async for data in event_data(response)] == [b"", b"hello", b"final"]


async def test_unknown_stream_line_is_rejected():
    with pytest.raises(ValueError):
        await anext(event_data(httpx.Response(200, content=b"unknown: 1\n")))


@pytest.mark.parametrize(
    ("status", "error", "part"),
    [
        (404, {"message": "Model does not exist"}, {"code": "model_not_found"}),
        (400, {"message": "Invalid anthropic-version"}, {"reason": "version"}),
        (400, {"message": "Roles must alternate"}, {"reason": "roles"}),
        (
            400,
            {"message": "Field input is required"},
            {"code": "missing_required_parameter", "param": "input"},
        ),
        (503, {"code": "server_is_overloaded"}, {"reason": "capacity"}),
        (
            403,
            {"code": "organization_verification_required"},
            {"reason": "verification"},
        ),
    ],
)
def test_only_stable_provider_fields_are_exposed(status, error, part):
    error["message"] = error.get("message", "") + " private"
    result = diagnostic({}, {"error": error}, status, openai=False)
    assert part.items() <= result.items()
    assert "private" not in str(result)


@pytest.mark.parametrize(
    ("detail", "hint"),
    [
        ({"code": "content_policy_violation"}, "declined this content"),
        ({"code": "invalid_type", "param": "temperature"}, "type of temperature"),
        ({"code": "invalid_value", "param": "images[1].image_url"}, "input image 2."),
        ({"code": "invalid_value", "param": "images"}, "input image."),
    ],
)
def test_safe_hints_use_user_facing_image_numbers_and_no_raw_details(detail, hint):
    result = provider_hint(400, {**detail, "message": "private"})
    assert hint in result
    assert "private" not in result

"""Only safe explanations can reach a client, trace or job."""

import httpx
import pytest
from chat_output import error_details
from chat_protocol import provider_hint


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

"""An allowlist for diagnostics. No provider-defined messages reach users or logs."""

import re
from collections.abc import Mapping
from typing import Any, Literal, get_args

from config.settings import Strict
from inference.failover import error_fields
from pydantic import Field

Code = Literal[
    "context_length_exceeded",
    "missing_required_parameter",
    "invalid_api_key",
    "invalid_value",
    "invalid_type",
    "unsupported_value",
    "unsupported_parameter",
    "unknown_parameter",
    "model_not_found",
    "insufficient_quota",
    "rate_limit_exceeded",
    "billing_hard_limit_reached",
    "content_policy_violation",
    "moderation_blocked",
    "server_is_overloaded",
    "organization_verification_required",
]
Param = Literal[
    "temperature",
    "top_p",
    "top_k",
    "stop",
    "stop_sequences",
    "seed",
    "system",
    "messages",
    "tools",
    "parallel_tool_calls",
    "tool_call_id",
    "response_format",
    "json_schema",
    "output_config",
    "thinking",
    "reasoning_effort",
    "cache_control",
    "stream",
    "stream_options",
    "frequency_penalty",
    "presence_penalty",
    "anthropic-version",
    "model",
    "size",
    "quality",
    "n",
    "prompt",
    "images",
    "images[0].image_url",
    "images[1].image_url",
    "images[2].image_url",
    "images[3].image_url",
    "images[4].image_url",
    "images[5].image_url",
    "mask",
    "mask.image_url",
    "tools[0].input_image_mask",
    "tools[0].input_image_mask.image_url",
    "tools[0].action",
    "input",
    "output_format",
    "modalities",
    "modalities[0]",
    "modalities[1]",
    "max_completion_tokens",
    "max_output_tokens",
    "max_tokens",
    "tool_choice",
    "tools[0].type",
    "tools[0].size",
    "tools[0].quality",
    "tools[0].model",
]
REQUEST_ID = r"^req_[0-9a-f]{32}$"


Reason = Literal[
    "capacity",
    "verification",
    "tool_results",
    "token_limit",
    "schema",
    "roles",
    "version",
]
HINTS = {
    "capacity": "The provider has no available capacity for this model. Try another model or retry later.",
    "verification": "This model requires organization verification. Check the API organization settings.",
    "tool_results": "Tool calls and results do not match. Return one result per call ID immediately after the assistant’s tool calls.",
    "token_limit": "The requested output exceeds this model’s generation limit. Lower the output token limit.",
    "schema": "The provider rejected a JSON schema. Check the tool or response schema against this model’s supported keywords.",
    "roles": "The provider rejected the message order. Put system instructions first and check the user and assistant turns.",
    "version": "The provider rejected the API version. Check the gateway’s provider integration.",
    "invalid_api_key": "The provider rejected the API key. Check the connection’s credentials.",
    "context_length_exceeded": "The request exceeds the model’s context window. Shorten the conversation or reduce the output token limit.",
    "model_not_found": "Check model access for this API project and refresh the model catalog.",
    "server_is_overloaded": "The provider is overloaded. Try another model or retry later.",
    "rate_limit_exceeded": "The provider rate limit was reached. Wait before retrying or reduce concurrency.",
}
PARAMS: dict[str, Param] = {name: name for name in get_args(Param)}
REASONS: dict[str, Reason] = {name: name for name in get_args(Reason)}
FIELD = re.compile(
    r"(?<![\w-])("
    + "|".join(map(re.escape, sorted(PARAMS, key=len, reverse=True)))
    + r")(?![\w-])"
)


class ProviderError(Strict):
    request_id: str | None = Field(None, pattern=REQUEST_ID)
    code: Code | None = None
    param: Param | None = None
    reason: Reason | None = None


def _validation(error: Mapping[str, Any]) -> tuple[object, object]:
    """Extract the first field violation from Google or FastAPI style errors."""
    details = error.get("details", error.get("detail"))
    if isinstance(details, list) and details and isinstance(details[0], dict):
        item = details[0]
        violations = item.get("fieldViolations")
        if (
            isinstance(violations, list)
            and violations
            and isinstance(violations[0], dict)
        ):
            field = violations[0]
            return field.get("field"), field.get("description")
        loc = item.get("loc")
        if isinstance(loc, list):
            return next(
                (part for part in loc if part in get_args(Param)), None
            ), item.get("msg")
    return None, None


def _message_code(text: str) -> Code | Reason | None:
    if any(
        t in text
        for t in (
            "credit balance is too low",
            "insufficient credits",
            "insufficient quota",
            "exceeded your current quota",
            "insufficient balance",
        )
    ):
        return "insufficient_quota"
    if any(
        t in text
        for t in (
            "context length",
            "context window",
            "prompt is too long",
            "input is too long",
            "too many input tokens",
        )
    ):
        return "context_length_exceeded"
    if (
        "model not found" in text
        or "model does not exist" in text
        or "not have access to this model" in text
    ):
        return "model_not_found"
    if "anthropic-version" in text:
        return "version"
    if "tool_result" in text or "tool_call_id" in text or "tool_use_id" in text:
        return "tool_results"
    if "invalid schema" in text or "invalid json schema" in text:
        return "schema"
    if "roles must alternate" in text or "first message must" in text:
        return "roles"
    return None


def _classify(text: str, status: int, param: Param | None) -> Code | Reason | None:
    if status == 503 and any(
        phrase in text for phrase in ("no available capacity", "server is overloaded")
    ):
        return "capacity"
    if status in (400, 403) and any(
        phrase in text
        for phrase in (
            "organization must be verified",
            "organization verification required",
        )
    ):
        return "verification"
    if status not in (400, 402, 403, 404, 413, 422, 429):
        return None
    if code := _message_code(text):
        return code
    if param in ("max_tokens", "max_completion_tokens", "max_output_tokens") and any(
        t in text
        for t in ("at most", "too large", "maximum", "less than or equal", "exceeds")
    ):
        return "token_limit"
    if param and any(
        t in text
        for t in (
            "not supported",
            "does not support",
            "unsupported parameter",
            "extra inputs are not permitted",
            "unknown parameter",
            "unrecognized request argument",
        )
    ):
        return "unsupported_parameter"
    if param and ("field required" in text or "is required" in text):
        return "missing_required_parameter"
    return None


# Ordinary nouns like "model" or "input" need a field marker.
AMBIGUOUS = frozenset(
    [
        "input",
        "model",
        "prompt",
        "quality",
        "size",
        "system",
        "stream",
        "n",
        "stop",
        "messages",
        "tools",
        "images",
        "thinking",
        "mask",
    ]
)


def _parameter(field: object, text: str) -> Param | None:
    if isinstance(field, str) and field in PARAMS:
        return PARAMS[field]
    for match in FIELD.finditer(text):
        name = PARAMS[match[1]]
        if name not in AMBIGUOUS:
            return name
        before, after = text[: match.start()], text[match.end() :]
        if (
            before.endswith(("parameter ", "field ", "parameter: "))
            or after.startswith((":", "[", " is required", " is not supported"))
            or (before and after and before[-1] == after[0] and after[0] in "'`\"")
        ):
            return name
    return None


def diagnostic(
    headers: Mapping[str, str], body: object, status: int, *, openai: bool
) -> dict[str, Any] | None:
    """Map untrusted fields to fixed labels. Never forward free-form text."""
    error = error_fields(body)
    field, message = _validation(error)
    raw = message or error.get("message") or error.get("detail")
    text = raw[:2048].lower() if isinstance(raw, str) else ""
    param = (
        _parameter(error.get("param") or field, text) if status in (400, 422) else None
    )
    code = next(
        (v for v in (error.get("code"), error.get("type")) if v in get_args(Code)), None
    )
    inferred = _classify(text, status, param)
    reason = REASONS.get(inferred) if inferred else None
    if code == "server_is_overloaded" and status == 503:
        reason = "capacity"
    elif code == "organization_verification_required":
        reason = "verification"
    if not code and inferred in get_args(Code):
        code = inferred
    request_id = headers.get("x-request-id", "")
    return (
        ProviderError(
            request_id=(
                request_id if openai and re.fullmatch(REQUEST_ID, request_id) else None
            ),
            code=code,
            param=param,
            reason=reason,
        ).model_dump(exclude_none=True)
        or None
    )


def explanation(detail: Mapping[str, object] | None) -> str | None:
    if not detail:
        return None
    code = detail.get("code")
    reason = detail.get("reason")
    if not isinstance(code, str):
        code = ""
    if hint := (HINTS.get(reason) if isinstance(reason, str) else None) or HINTS.get(
        code
    ):
        return hint
    if code in ("insufficient_quota", "billing_hard_limit_reached"):
        return "Check the API project’s remaining credits and billing limits."
    if code in ("moderation_blocked", "content_policy_violation"):
        return (
            "The provider declined this content. Review the prompt before resubmitting."
        )
    param = detail.get("param")
    if isinstance(param, str) and param in get_args(Param):
        return _parameter_explanation(param, code)
    return {
        "unsupported_parameter": "The provider does not support a request parameter. Check the model’s supported options.",
        "unsupported_value": "The provider does not support a requested value. Check the model’s supported options.",
        "unknown_parameter": "The provider did not recognize a request parameter. Check the supported options.",
        "invalid_type": "A request field has the wrong data type. Check the request schema.",
        "missing_required_parameter": "The provider requires a missing field. Check the request schema.",
    }.get(code)


def _parameter_explanation(param: str, code: str) -> str:
    if code in ("unknown_parameter", "unsupported_parameter"):
        return f"This model does not support {param}. Remove it or choose a compatible model."
    if code == "missing_required_parameter":
        return f"The provider requires {param}. Supply it before retrying."
    if code == "invalid_type":
        return (
            f"The provider rejected the type of {param}. Check the expected data type."
        )

    if "mask" in param:
        return "The provider rejected the edit mask. Use a PNG with a transparent edit area matching the source PNG dimensions."
    if param.startswith("images"):
        index = re.fullmatch(r"images\[(\d+)\]\.image_url", param)
        number = f" {int(index[1]) + 1}" if index else ""
        return f"The provider rejected input image{number}. Check its format, size and content."
    if param.startswith("modalities"):
        return "The provider rejected the requested output format. Select a target that supports it."
    return f"The provider rejected the {param} parameter. Check this model’s supported options."

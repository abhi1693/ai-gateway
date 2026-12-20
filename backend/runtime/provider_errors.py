"""An allowlist for diagnostics. No provider-defined messages reach users or logs."""

import re
from typing import Literal, get_args

from pydantic import Field
from settings import Strict

Code = Literal[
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


class ProviderError(Strict):
    request_id: str | None = Field(None, pattern=REQUEST_ID)
    code: Code | None = None
    param: Param | None = None
    reason: Literal["capacity", "verification"] | None = None


def diagnostic(headers, body, status):
    """Called only for the official OpenAI origin. Treat every value as untrusted."""
    request_id = headers.get("x-request-id", "")
    item = body.get("error") if isinstance(body, dict) else None
    error = item if isinstance(item, dict) else {}
    code, param, message = (error.get(k) for k in ("code", "param", "message"))
    text = message.lower() if isinstance(message, str) else ""
    reason = None
    if status == 503 and (
        "no available capacity" in text or code == "server_is_overloaded"
    ):
        reason = "capacity"
    elif status in (400, 403) and (
        code == "organization_verification_required"
        or "organization must be verified" in text
    ):
        reason = "verification"
    return (
        ProviderError(
            request_id=request_id if re.fullmatch(REQUEST_ID, request_id) else None,
            code=code if code in get_args(Code) else None,
            param=param if param in get_args(Param) else None,
            reason=reason,
        ).model_dump(exclude_none=True)
        or None
    )


def explanation(detail):
    if not detail:
        return None
    if detail.get("reason") == "capacity":
        return "OpenAI has no available capacity for this model. Try another model or retry later."
    if detail.get("reason") == "verification":
        return "OpenAI requires organization verification for this model. Check the API organization settings."
    if detail.get("code") in ("insufficient_quota", "billing_hard_limit_reached"):
        return "Check the API project’s remaining credits and billing limits."
    if detail.get("code") in ("moderation_blocked", "content_policy_violation"):
        return "OpenAI declined this content. Review the prompt before resubmitting."
    if detail.get("code") == "model_not_found":
        return "Check model access for this API project and refresh the model catalog."
    if param := detail.get("param"):
        if "mask" in param:
            return "OpenAI rejected the edit mask. Use a PNG with a transparent edit area matching the source PNG dimensions."
        if param.startswith("images"):
            index = re.fullmatch(r"images\[(\d+)\]\.image_url", param)
            number = f" {int(index[1]) + 1}" if index else ""
            return f"OpenAI rejected input image{number}. Check its format, size and content."
        if param.startswith("modalities"):
            return "OpenAI rejected the requested output format. Select a target that supports it."
        return f"OpenAI rejected the {param} parameter. Check this model’s supported options."
    return None

"""Only classify recognized provider signals. Never persist raw error text."""

import re
from typing import get_args

from settings import RetryCondition, Strict

TRANSIENT = frozenset(get_args(RetryCondition))
BUSY = {
    "provider_busy",
    "provider_cooling_down",
    "codex_unavailable",
    "codex_model_not_listed",
    "alias_busy",
}
_MODEL = re.compile(
    r"\bmodel(?: (?:id|name))?(?: ['\x60\"]?[\w./:-]+['\x60\"]?)? (?:is |was |has been )?"
    r"(?:not found|does not exist|unsupported|not supported|unavailable|(?:no longer|not) available|deprecated|retired|disabled)\b"
    r"|\b(?:unknown|unavailable|unsupported|retired|deprecated) model\b(?! (?:parameter|option|argument|setting))"
)
_UPSTREAM = re.compile(
    r"\bupstream(?: (?:request|provider|server))? (?:has |is )?"
    r"(?:failed|error|unavailable|timed out|timeout)\b"
)


def classify(status, body=None):
    """Recognize availability errors without retrying ordinary 4xx rejections."""
    if status in (401, 403):
        return "authentication" if status == 401 else "forbidden"
    error = body.get("error", body) if isinstance(body, dict) else {}
    if isinstance(error, str):
        error = {"message": error}
    if not isinstance(error, dict):
        error = {}
    fields = [error.get(k) for k in ("code", "type", "message")]
    text = "\n".join(
        value[:1024].lower().replace("_", " ")
        for value in fields
        if isinstance(value, str)
    )
    if any(
        term in text
        for term in (
            "invalid api key",
            "authentication",
            "incorrect api key",
            "unauthorized",
        )
    ):
        return "authentication"
    if any(
        term in text for term in ("permission denied", "access denied", "forbidden")
    ):
        return "forbidden"
    if any(
        term in text
        for term in (
            "content policy",
            "content filter",
            "moderation",
            "safety",
            "refusal",
            "invalid prompt",
            "context length exceeded",
        )
    ):
        return "rejected"
    if status == 429:
        return "rate_limit"
    if status == 408:
        return "timeout"
    if 500 <= status <= 599:
        return "server_error"
    if status in (400, 404, 409, 410, 422, 424):
        if _MODEL.search(text) or (
            status == 404
            and text.strip()
            in {
                "unavailable",
                "not available",
                "unsupported",
                "deprecated",
                "disabled",
                "retired",
            }
        ):
            return "model_unavailable"
        if _UPSTREAM.search(text):
            return "upstream_failure"
    return "rejected"


def in_band(meter, body):
    """An error event can carry an HTTP-like status inside an HTTP 200."""
    if not meter:
        return
    if not isinstance(body, dict):
        body = {}
    item = body.get("error", body)
    if not isinstance(item, dict):
        item = {}
    status = 502
    for value in (
        item.get("status"),
        item.get("status_code"),
        item.get("code"),
        body.get("status_code"),
        body.get("status"),
    ):
        if isinstance(value, str) and re.fullmatch(r"[45]\d\d", value):
            value = int(value)
        if type(value) is int and 400 <= value <= 599:
            status = value
            break
    else:
        code = item.get("code") or item.get("type")
        if code in ("rate_limit_exceeded", "rate_limit_error", "insufficient_quota"):
            status = 429
        elif (
            code
            in (
                "invalid_request_error",
                "invalid_value",
                "model_not_found",
                "context_length_exceeded",
                "bad_request",
            )
            or item.get("type") == "invalid_request_error"
        ):
            status = 400
        elif code in ("authentication_error", "invalid_api_key"):
            status = 401
    meter.observation.failure = classify(status, body)
    meter.observation.status = status


def empty(body):
    """Do not mistake refusal, token exhaustion or media output for an outage."""
    choices = body.get("choices")
    if not isinstance(choices, list):
        return False
    for choice in choices:
        if not isinstance(choice, dict) or choice.get("finish_reason") not in (
            None,
            "stop",
        ):
            return False
        message = choice.get("message")
        if not isinstance(message, dict) or any(
            message.get(k)
            for k in (
                "refusal",
                "images",
                "audio",
                "videos",
                "tool_calls",
                "function_call",
            )
        ):
            return False
        text = message.get("content")
        if text is not None and (not isinstance(text, str) or text.strip()):
            return False
    return True


def retry(alias, meter, code, count):
    """A call may fail over only before committing any part of the answer."""
    obs = meter.observation
    if not alias.failover_enabled:
        return False
    if obs.dispatched is None and code in BUSY:
        # No provider call was made. This is a race with routing eligibility.
        return True
    if not obs.failure or count + 1 >= alias.failover_attempts or meter.run.batch:
        return False
    if (
        meter.sent
        and not meter.stats.get("total_tokens")
        and meter.policy.get("budget")
    ):
        # The token's unreported-usage hold already rules out another call.
        return False
    cause = obs.failure
    if cause == "rate_limit":
        return alias.retry_rate_limits and not meter.stats
    # A remote media job can outlive the HTTP exchange.
    if meter.operation in ("image", "video", "audio") and cause != "connection_error":
        return False
    if cause in ("timeout", "interrupted"):
        return alias.retry_ambiguous
    return cause in (alias.retry_on if alias.retry_on is not None else TRANSIENT)


class FailoverSummary(Strict):
    primary_attempted: bool
    primary_failed: bool
    used_fallback: bool
    session_hit: bool
    switches: int
    extra_ms: int
    extra_usd: float | None
    reasons: list[str]


def summary(attempts):
    """Measure actual provider switches separately from validation retries."""
    calls = [c for c in attempts if c.get("dispatched")]
    first = calls[0] if calls else {}
    primary = bool(first and not first.get("fallback"))
    failed = [a for a in calls[:-1] if a.get("retry_reason")]
    costs = [a.get("usage_estimate_usd") for a in failed]
    reasons = [
        a.get("retry_reason") or a.get("failure") or a.get("skip_reason")
        for a in attempts
    ]
    return FailoverSummary(
        primary_attempted=primary,
        primary_failed=primary and bool(first.get("failure")),
        used_fallback=any(c.get("fallback") for c in calls),
        session_hit=any(c.get("session_affinity") for c in calls),
        switches=len(failed),
        extra_ms=sum(c.get("retry_delay_ms", c.get("latency_ms", 0)) for c in failed),
        extra_usd=sum(costs) if None not in costs else None,
        reasons=[r for r in reasons if r],
    ).model_dump()

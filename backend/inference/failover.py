"""Only classify recognized provider signals. Never persist raw error text."""

import re
from typing import TYPE_CHECKING, Any, get_args

from config.settings import RetryCondition, Strict

if TYPE_CHECKING:
    from config.settings import Alias
    from identity.token_policy import Meter

TRANSIENT = frozenset(get_args(RetryCondition))
BUSY = {
    "subscription_quota_limit",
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


# Match non-retryable signals in priority order, even on a provider 5xx.
_REJECTION_TERMS = (
    (
        "authentication",
        ("invalid api key", "authentication", "incorrect api key", "unauthorized"),
    ),
    ("forbidden", ("permission denied", "access denied", "forbidden")),
    (
        "rejected",
        (
            "content policy",
            "content filter",
            "moderation",
            "safety",
            "refusal",
            "invalid prompt",
            "context length exceeded",
        ),
    ),
)


def error_fields(body: object) -> dict[str, Any]:
    error = body.get("error", body) if isinstance(body, dict) else None
    if isinstance(error, str):
        return {"message": error}
    return error if isinstance(error, dict) else {}


def classify(status: int, body: object = None) -> str:
    """Recognize availability errors without retrying ordinary 4xx rejections."""
    return _classify(status, error_fields(body))


def _classify(status: int, error: dict[str, Any]) -> str:
    if status in (401, 403):
        return "authentication" if status == 401 else "forbidden"
    fields = (error.get(k) for k in ("code", "type", "message"))
    text = "\n".join(
        value[:1024].lower().replace("_", " ")
        for value in fields
        if isinstance(value, str)
    )
    for reason, terms in _REJECTION_TERMS:
        if any(term in text for term in terms):
            return reason
    if status == 429:
        return "rate_limit"
    if status == 408:
        return "timeout"
    if 500 <= status <= 599:
        return "server_error"
    return _request_failure(status, text)


def _request_failure(status: int, text: str) -> str:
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


def _event_status(body: dict[str, Any], item: dict[str, Any]) -> int:
    """Prefer explicit status fields over inferred provider error codes."""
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
            return value
    code = item.get("code") or item.get("type")
    if code in ("rate_limit_exceeded", "rate_limit_error", "insufficient_quota"):
        return 429
    if (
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
        return 400
    if code in ("authentication_error", "invalid_api_key"):
        return 401
    return 502


def in_band(meter: "Meter | None", body: object) -> None:
    """An error event can carry an HTTP-like status inside an HTTP 200."""
    if not meter:
        return
    body = body if isinstance(body, dict) else {}
    error = error_fields(body)
    status = _event_status(body, error)
    meter.observation.failure = _classify(status, error)
    meter.observation.status = status


_NON_TEXT_OUTPUT = (
    "refusal",
    "images",
    "audio",
    "videos",
    "tool_calls",
    "function_call",
)


def _empty_choice(choice: object) -> bool:
    if not isinstance(choice, dict) or choice.get("finish_reason") not in (
        None,
        "stop",
    ):
        return False
    message = choice.get("message")
    if not isinstance(message, dict) or any(message.get(k) for k in _NON_TEXT_OUTPUT):
        return False
    text = message.get("content")
    return text is None or (isinstance(text, str) and not text.strip())


def empty(body: dict[str, Any]) -> bool:
    """Do not mistake refusal, token exhaustion or media output for an outage."""
    choices = body.get("choices")
    return isinstance(choices, list) and all(
        _empty_choice(choice) for choice in choices
    )


def retry(alias: "Alias", meter: "Meter", code: str, count: int) -> bool:
    """A call may fail over only before committing any part of the answer."""
    obs = meter.observation
    if not alias.failover_enabled:
        return False
    if obs.dispatched is None and code in BUSY:
        # No provider call was made. This is a race with routing eligibility.
        return True
    if (
        not obs.failure
        or count + 1 >= alias.failover_attempts
        or meter.run is None
        or meter.run.batch
    ):
        return False
    if (
        meter.sent
        and not meter.stats.get("total_tokens")
        and meter.policy.get("budget")
    ):
        # The token's unreported-usage hold already rules out another call.
        return False
    return _retry_failure(alias, meter, obs.failure)


def _retry_failure(alias: "Alias", meter: "Meter", cause: str) -> bool:
    """Apply provider-specific retry rules after checking the attempt and token limits."""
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


def summary(attempts: list[dict[str, Any]]) -> dict[str, Any]:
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
        extra_usd=sum(c for c in costs if c is not None) if None not in costs else None,
        reasons=[r for r in reasons if r],
    ).model_dump()

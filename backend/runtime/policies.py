"""A saved route is the complete execution policy for a recurring workload."""

import json
import re

import image_inputs
from contracts import Issue, compile_schema, document
from fastapi import HTTPException
from settings import RequestLimits

LIMIT_FIELDS = set(RequestLimits.model_fields)


def requires_text(route):
    return bool(
        route
        and (
            route.output_schema is not None
            or route.structured_output == "require"
            or route.checks
            or route.evaluator
        )
    )


def tighten(route, data):
    keys = data.keys() & LIMIT_FIELDS
    if not keys:
        return route
    if not route:
        raise HTTPException(400, "limits_require_route")
    try:
        overrides = RequestLimits.model_validate(
            {key: data.pop(key) for key in keys}
        ).model_dump(exclude_none=True)
    except ValueError:
        raise HTTPException(400, "invalid_route_limit") from None
    if len(overrides) != len(keys):
        raise HTTPException(400, "invalid_route_limit")
    updated = {
        k: min(v, current) if (current := getattr(route, k)) is not None else v
        for k, v in overrides.items()
    }
    return route.model_copy(update=updated)


def apply(route, data, project, *, task=None):
    for feature, used in image_inputs.requested(data).items():
        if used and not getattr(route, feature):
            raise HTTPException(403, feature + "_disabled")
    if route.task_only and not task:
        raise HTTPException(400, "routing_task_required")
    if (
        route.reasoning_effort
        and not route.steps
        and data.setdefault("reasoning_effort", route.reasoning_effort)
        != route.reasoning_effort
    ):
        raise HTTPException(400, "route_effort_conflict")
    if route.max_output_tokens:
        field = (
            "max_completion_tokens" if "max_completion_tokens" in data else "max_tokens"
        )
        limit = min(route.max_output_tokens, project.max_tokens)
        if data.setdefault(field, limit) > limit:
            raise HTTPException(400, "route_output_limit")
    if not route.streaming and data.get("stream"):
        raise HTTPException(403, "streaming_disabled")
    if route.web_search == "enable":
        data.setdefault("web_search_options", {})
    if "web_search_options" in data and (
        route.web_search == "deny"
        or route.max_web_operations == 0
        or route.max_searches == 0
    ):
        raise HTTPException(403, "web_search_disabled")
    if route.require_search and "web_search_options" not in data:
        raise HTTPException(400, "web_search_required")
    # Upstream billing and hosted search cannot be preempted reliably.
    if route.strict_limits and (
        route.max_total_tokens is not None
        or route.max_tokens_per_call is not None
        or route.max_cost_usd is not None
        or (
            (route.max_web_operations or route.max_searches)
            and "web_search_options" in data
        )
    ):
        raise HTTPException(400, "hard_limit_unavailable")
    if route.send_schema:
        fmt = data.setdefault(
            "response_format",
            {
                "type": "json_schema",
                "json_schema": {
                    "name": "route_output",
                    "strict": True,
                    "schema": route.output_schema,
                },
            },
        )
        if canonical(generation_schema(fmt)) != canonical(route.output_schema):
            raise HTTPException(400, "route_schema_conflict")
    fmt = data.get("response_format", {"type": "text"})
    if not isinstance(fmt, dict) or fmt.get("type") not in (
        "text",
        "json_object",
        "json_schema",
    ):
        raise HTTPException(400, "invalid_response_format")
    if fmt.get("type") == "json_schema" and generation_schema(fmt) is None:
        raise HTTPException(400, "invalid_response_format")
    if route.structured_output == "deny" and fmt["type"] != "text":
        raise HTTPException(403, "structured_output_disabled")
    if (
        route.structured_output == "require"
        and fmt["type"] == "text"
        and route.output_schema is None
    ):
        raise HTTPException(400, "structured_output_required")


def generation_schema(fmt):
    if isinstance(fmt, dict) and fmt.get("type") == "json_schema":
        spec = fmt.get("json_schema")
        if isinstance(spec, dict) and isinstance(spec.get("schema"), dict):
            return spec["schema"]
    return None


def validator(route, schema):
    if (
        route
        and route.output_schema is not None
        and canonical(schema) == canonical(route.output_schema)
    ):
        return route.output_validator
    return compile_schema(schema)


def enforcement(route, data, schema):
    # Python container equality conflates JSON true with 1 and false with 0.
    # Deduplicate by JSON representation so distinct constraints still apply.
    schemas = {}
    fmt = data.get("response_format") or {}
    if (
        route
        and (route.validate_output or route.structured_output == "require")
        and fmt.get("type") == "json_schema"
    ):
        spec = generation_schema(fmt)
        schemas[canonical(spec)] = spec
    if route and route.output_schema is not None:
        schemas[canonical(route.output_schema)] = route.output_schema
    if schema is not None:
        schemas[canonical(schema)] = schema
    return [validator(route, s) for s in schemas.values()]


def observe_limits(route):
    return bool(
        route
        and (
            route.max_total_tokens
            or route.max_tokens_per_call
            or route.max_web_operations
            or route.max_searches
        )
    )


def compatibility(route, data, schema):
    fmt = data.get("response_format", {})
    kind = fmt.get("type", "text") if isinstance(fmt, dict) else "invalid"
    issue = None
    try:
        if kind == "json_schema":
            validator(route, generation_schema(fmt))
    except Issue as e:
        issue = e.detail
    requires = bool(
        schema is not None
        or route
        and (
            route.validate_output
            or route.output_schema is not None
            or route.checks
            or route.structured_output == "require"
            or route.require_search
            or route.evaluator
        )
    )
    buffered = requires or observe_limits(route)
    problem = None
    try:
        enforcement(route, data, schema)
    except Issue as e:
        problem = e.detail
    return {
        "generation": {"format": kind, "provider_acceptance": "unconfirmed"},
        "validation": {
            "required": requires,
            "supported": not problem,
            "issue": problem,
        },
        "measurement": {
            "applicable": kind in ("json_schema", "json_object") or requires,
            "supported": not issue and not problem,
            "issue": issue or problem,
        },
        "delivery": "buffered"
        if buffered and data.get("stream")
        else "stream"
        if data.get("stream")
        else "json",
    }


def limits(route):
    if not route:
        return {}
    return {
        "deadline_ms": route.deadline_ms,
        "output_tokens": route.max_output_tokens,
        "max_calls": route.max_calls,
        "observed_tokens_per_call": route.max_tokens_per_call,
        "observed_searches": route.max_searches,
        "observed_total_tokens": route.max_total_tokens,
        "observed_web_operations": route.max_web_operations,
        "estimated_cost_usd": route.max_cost_usd,
        "strict": route.strict_limits,
        "quota_reserve_pct": route.quota_reserve_pct,
        "max_attempts": route.max_attempts,
    }


def resolve(value, path):
    for piece in path.split("/")[1:]:
        key = piece.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]{0,6}", key):
            value = value[int(key)]
        elif isinstance(value, dict):
            value = value[key]
        else:
            raise KeyError
    return value


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def matches(check, output, evidence):
    v = resolve(output, check.path)
    op = check.operator
    if op == "exists":
        return True
    if op == "equals":
        return canonical(v) == canonical(check.value)
    if op == "contains":
        return isinstance(v, list) and any(
            canonical(item) == canonical(check.value) for item in v
        )
    if op == "equals_field":
        return canonical(v) == canonical(resolve(output, check.source))
    source = resolve(evidence, check.source)
    if op == "matches_input":
        return canonical(v) == canonical(source)
    if op == "grounded_in":
        return (
            isinstance(source, str)
            and isinstance(v, str)
            and bool(v.strip())
            and v in source
        )
    if op == "subset_of" and isinstance(v, list) and isinstance(source, list):
        return set(map(canonical, v)) <= set(map(canonical, source))
    return False


def check_fields(content, checks, messages):
    try:
        output = document(content)
        evidence = None
        if any(
            c.operator in ("matches_input", "grounded_in", "subset_of") for c in checks
        ):
            raw = next(m["content"] for m in reversed(messages) if m["role"] == "user")
            evidence = document(raw)
        return all(matches(c, output, evidence) for c in checks)
    except (
        StopIteration,
        LookupError,
        ValueError,
        TypeError,
        RecursionError,
        OverflowError,
    ):
        return False

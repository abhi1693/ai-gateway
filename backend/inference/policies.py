"""A saved alias is the complete execution policy for a recurring workload."""

import json
import os
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from config.settings import Alias, Check, RequestLimits
from fastapi import HTTPException
from inference import alias_graph, searxng
from media import image_inputs
from protocols.contracts import Issue, LocalValidator, compile_schema, document

if TYPE_CHECKING:
    from config.settings import Project, Settings
    from identity.token_policy import Policy
    from starlette.types import Scope

LIMIT_FIELDS = set(RequestLimits.model_fields)


def request_project(
    cfg: "Settings", name: str, scope: "Scope"
) -> "tuple[Project, Policy | None]":
    project = cfg.projects[name]
    policy = scope.get("token_policy")
    if policy:
        project = policy.narrow(project, cfg.accounts)
    return project, policy


def specialist(data: "dict[str, Any]") -> str:
    if "_rerank" in data:
        return "rerank"
    if "_moderation" in data:
        return "moderation"
    if "_transcription" in data:
        return "translation" if data.get("_translation") else "transcription"
    if "_speech" in data:
        return "speech"
    if "_embedding" in data:
        return "embedding"
    return "chat"


def non_chat_compatible(alias: Alias, purpose: str) -> bool:
    # A non-chat result cannot be used as a generated answer or sent to a text evaluator.
    return not (
        (
            purpose
            in ("speech", "transcription", "translation", "moderation", "rerank")
            and (
                alias.max_output_tokens
                or alias.max_tokens_per_call
                or alias.max_total_tokens
            )
        )
        or alias.output_schema is not None
        or alias.decision
        or alias.evaluator
        or alias.checks
        or alias.validate_output
        or alias.require_search
        or alias.web_search == "enable"
        or alias.structured_output == "require"
        or alias.reasoning_effort
        or alias.task_only
        or alias.send_schema
    )


def check_specialist(alias: "Alias | None", purpose: str) -> None:
    if alias and purpose != "chat" and not non_chat_compatible(alias, purpose):
        raise HTTPException(400, f"incompatible_{purpose}_alias")


def requires_text(alias: Alias | None) -> bool:
    return bool(
        alias
        and (
            alias.output_schema is not None
            or alias.structured_output == "require"
            or alias.checks
            or alias.evaluator
        )
    )


def tighten(alias: "Alias | None", data: "dict[str, Any]") -> "Alias | None":
    keys = data.keys() & LIMIT_FIELDS
    if not keys:
        return alias
    if not alias:
        raise HTTPException(400, "limits_require_alias")
    try:
        overrides = RequestLimits.model_validate(
            {key: data.pop(key) for key in keys}
        ).model_dump(exclude_none=True)
    except ValueError:
        raise HTTPException(400, "invalid_alias_limit") from None
    if len(overrides) != len(keys):
        raise HTTPException(400, "invalid_alias_limit")
    updated = {
        k: min(v, current) if (current := getattr(alias, k)) is not None else v
        for k, v in overrides.items()
    }
    return alias.model_copy(update=updated)


def api_search_provider(
    scope: "Scope", cfg: "Settings", alias: "Alias | None"
) -> str | None:
    # Only authenticated Playground dispatch can set this internal flag.
    if scope.get("playground_search"):
        return None
    if alias:
        if alias.search_provider:
            return alias.search_provider
        if any(t.alias for t in alias.targets):
            pins: set[str | None] = {
                leaf.policy.search_provider for leaf in alias_graph.leaves(cfg, alias)
            }
            if len(pins) == 1 and None not in pins:
                return pins.pop()
    return os.getenv("API_SEARCH_PROVIDER", "provider").strip().lower()


def apply_search(
    data: "dict[str, Any]", alias: "Alias | None" = None, *, provider: str | None = None
) -> None:
    if alias and alias.web_search == "enable":
        data.setdefault("web_search_options", {})
    if "web_search_options" not in data:
        if alias and alias.require_search:
            raise HTTPException(400, "web_search_required")
        return
    if alias and (
        alias.web_search == "deny"
        or alias.max_web_operations == 0
        or alias.max_searches == 0
    ):
        raise HTTPException(403, "web_search_disabled")
    _select_search(data, alias, provider)


def _select_search(
    data: dict[str, Any],
    alias: Alias | None,
    provider: str | None,
) -> None:
    pin = alias.search_provider if alias else None
    if provider is not None and provider not in ("provider", "searxng"):
        raise HTTPException(503, "invalid_search_configuration")
    if pin and provider and pin != provider:
        raise HTTPException(403, "search_provider_disabled")
    engine = pin or provider
    if engine == "provider" and searxng.requested(data):
        raise HTTPException(403, "search_provider_disabled")
    if engine == "searxng" and not searxng.requested(data):
        data["web_search_options"] = searxng.OPTION.copy()
    if searxng.requested(data):
        _check_searxng(data, alias)


def _check_searxng(data: dict[str, Any], alias: Alias | None) -> None:
    if not searxng.endpoint():
        raise HTTPException(400, "searxng_unconfigured")
    if (
        alias
        and alias.require_search_query
        and "query" not in data["web_search_options"]
    ):
        raise HTTPException(400, "search_query_required")


def apply(
    alias: "Alias",
    data: "dict[str, Any]",
    project: "Project",
    *,
    task: str | bool | None = None,
    supply_limit: bool = True,
    search_provider: str | None = None,
) -> None:
    if (purpose := specialist(data)) != "chat":
        check_specialist(alias, purpose)
        return
    _apply_features(alias, data, task)
    _apply_output_limit(alias, data, project, supply_limit)
    if not alias.streaming and data.get("stream"):
        raise HTTPException(403, "streaming_disabled")
    apply_search(data, alias, provider=search_provider)
    _check_strict_limits(alias, data)
    _apply_schema(alias, data)


def _apply_features(
    alias: Alias,
    data: dict[str, Any],
    task: str | bool | None,
) -> None:
    for feature, used in image_inputs.requested(data).items():
        if used and not getattr(alias, feature):
            raise HTTPException(403, feature + "_disabled")
    if not alias.allow_reasoning and "reasoning_effort" in data:
        raise HTTPException(403, "reasoning_effort_disabled")
    if alias.task_only and not task:
        raise HTTPException(400, "routing_task_required")
    if (
        alias.reasoning_effort
        and data.setdefault("reasoning_effort", alias.reasoning_effort)
        != alias.reasoning_effort
    ):
        raise HTTPException(400, "alias_effort_conflict")


def _apply_output_limit(
    alias: Alias,
    data: dict[str, Any],
    project: "Project",
    supply_limit: bool,
) -> None:
    if alias.max_output_tokens:
        field = (
            "max_completion_tokens" if "max_completion_tokens" in data else "max_tokens"
        )
        limit = min(alias.max_output_tokens, project.max_tokens)
        if data.get(field, limit) > limit:
            raise HTTPException(400, "alias_output_limit")
        # A caller-supplied limit is binding. A default can be tightened by
        # the selected child, so only materialize it on a complete path.
        if supply_limit:
            data.setdefault(field, limit)


def _check_strict_limits(alias: Alias, data: dict[str, Any]) -> None:
    # Upstream billing and hosted search cannot be preempted reliably.
    if alias.strict_limits and (
        alias.max_total_tokens is not None
        or alias.max_tokens_per_call is not None
        or alias.max_cost_usd is not None
        or (
            (alias.max_web_operations or alias.max_searches)
            and "web_search_options" in data
            and not searxng.requested(data)
        )
    ):
        raise HTTPException(400, "hard_limit_unavailable")


def _apply_schema(alias: Alias, data: dict[str, Any]) -> None:
    if alias.send_schema:
        fmt = data.setdefault(
            "response_format",
            {
                "type": "json_schema",
                "json_schema": {
                    "name": "alias_output",
                    "strict": True,
                    "schema": alias.output_schema,
                },
            },
        )
        if canonical(generation_schema(fmt)) != canonical(alias.output_schema):
            raise HTTPException(400, "alias_schema_conflict")
    fmt = validated_response_format(data)
    if alias.structured_output == "deny" and fmt["type"] != "text":
        raise HTTPException(403, "structured_output_disabled")
    if (
        alias.structured_output == "require"
        and fmt["type"] == "text"
        and alias.output_schema is None
    ):
        raise HTTPException(400, "structured_output_required")


def validated_response_format(data: dict[str, Any]) -> dict[str, Any]:
    fmt = data.get("response_format", {"type": "text"})
    if not isinstance(fmt, dict) or fmt.get("type") not in (
        "text",
        "json_object",
        "json_schema",
    ):
        raise HTTPException(400, "invalid_response_format")
    if fmt.get("type") == "json_schema" and generation_schema(fmt) is None:
        raise HTTPException(400, "invalid_response_format")
    return fmt


def generation_schema(fmt: object) -> dict[str, Any] | None:
    if isinstance(fmt, dict) and fmt.get("type") == "json_schema":
        spec = fmt.get("json_schema")
        if isinstance(spec, dict) and isinstance(schema := spec.get("schema"), dict):
            return schema
    return None


def validator(alias: Alias | None, schema: dict[str, Any] | None) -> LocalValidator:
    if (
        alias
        and alias.output_schema is not None
        and canonical(schema) == canonical(alias.output_schema)
    ):
        cached: LocalValidator = alias.output_validator
        return cached
    return compile_schema(schema)


def enforcement(
    alias: Alias | None, data: dict[str, Any], schema: dict[str, Any] | None
) -> list[LocalValidator]:
    # Python container equality conflates JSON true with 1 and false with 0.
    # Deduplicate by JSON representation so distinct constraints still apply.
    schemas = {}
    fmt = data.get("response_format") or {}
    if (
        alias
        and (alias.validate_output or alias.structured_output == "require")
        and fmt.get("type") == "json_schema"
    ):
        spec = generation_schema(fmt)
        schemas[canonical(spec)] = spec
    if alias and alias.output_schema is not None:
        schemas[canonical(alias.output_schema)] = alias.output_schema
    if schema is not None:
        schemas[canonical(schema)] = schema
    return [validator(alias, s) for s in schemas.values()]


def observe_limits(alias: Alias | None) -> bool:
    return bool(
        alias
        and (
            alias.max_total_tokens
            or alias.max_tokens_per_call
            or alias.max_web_operations
            or alias.max_searches
        )
    )


def compatibility(
    alias: Alias | None, data: dict[str, Any], schema: dict[str, Any] | None
) -> dict[str, Any]:
    fmt = data.get("response_format", {})
    kind = fmt.get("type", "text") if isinstance(fmt, dict) else "invalid"
    issue = None
    try:
        if kind == "json_schema":
            validator(alias, generation_schema(fmt))
    except Issue as e:
        issue = e.detail
    requires = bool(
        schema is not None
        or (
            alias
            and (
                alias.validate_output
                or alias.output_schema is not None
                or alias.checks
                or alias.structured_output == "require"
                or alias.require_search
                or alias.evaluator
            )
        )
    )
    buffered = requires or observe_limits(alias)
    problem = None
    try:
        enforcement(alias, data, schema)
    except Issue as e:
        problem = e.detail
    delivery = "json"
    if data.get("stream"):
        delivery = "buffered" if buffered else "stream"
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
        "delivery": delivery,
    }


def limits(alias: Alias | None) -> dict[str, int | float | bool | None]:
    if not alias:
        return {}
    return {
        "deadline_ms": alias.deadline_ms,
        "output_tokens": alias.max_output_tokens,
        "max_calls": alias.max_calls,
        "observed_tokens_per_call": alias.max_tokens_per_call,
        "observed_searches": alias.max_searches,
        "observed_total_tokens": alias.max_total_tokens,
        "observed_web_operations": alias.max_web_operations,
        "estimated_cost_usd": alias.max_cost_usd,
        "strict": alias.strict_limits,
        "quota_reserve_pct": alias.quota_reserve_pct,
        "max_attempts": alias.max_attempts,
    }


def resolve(value: object, path: str) -> object:
    for piece in path.split("/")[1:]:
        key = piece.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list) and re.fullmatch(r"(?a)0|[1-9]\d{0,6}", key):
            value = value[int(key)]
        elif isinstance(value, dict):
            value = value[key]
        else:
            raise KeyError
    return value


def canonical(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def matches(check: Check, output: object, evidence: object) -> bool:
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
    # Check validates that every remaining operator has a source pointer.
    assert check.source is not None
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


def check_fields(
    content: str, checks: Sequence[Check], messages: Sequence[dict[str, Any]]
) -> bool:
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

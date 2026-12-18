"""Deterministic chat routes. Ranking never executes inference or expands grants."""

import asyncio
import json
import time
from decimal import Decimal
from typing import Literal

import codex_chat
import database as db
import insights
import intent
from fastapi import HTTPException
from model_facts import SyncSettings, identity
from pool import matches
from pydantic import Field
from settings import FeaturePolicy, Strict
from token_policy import Policy

BALANCED = {
    "quality": 30,
    "cost": 25,
    "latency": 20,
    "reliability": 15,
    "throughput": 10,
}
METRIC = {
    "lowest_cost": "cost",
    "fastest": "latency",
    "highest_quality": "quality",
    "highest_throughput": "throughput",
}


class Candidate(Strict):
    assessment: intent.Assessment | None = None
    connection: str
    target: str
    model: str
    status: Literal["eligible", "excluded", "selected"] = "eligible"
    reason: str = ""
    score: float | None = None
    subscription: bool = False
    metrics: dict[str, float] = Field(default_factory=dict)


class Simulation(Strict):
    prompt: str | None = Field(default=None, max_length=16000)
    revision: int
    token_id: str | None = None
    unavailable_models: list[str] = Field(default_factory=list, max_length=512)
    input_tokens: int = Field(default=256, gt=0, le=10**7)
    output_tokens: int | None = Field(default=None, gt=0, le=131072)
    streaming: bool = False
    web_search: bool = False
    structured: bool = False
    reasoning: bool = False


def requested(data):
    fmt = data.get("response_format")
    return {
        "web_search": "web_search_options" in data,
        "structured_output": fmt is not None and fmt != {"type": "text"},
        "streaming": data.get("stream"),
        "reasoning_effort": "reasoning_effort" in data,
    }


def grants(cfg, project):
    return {n for n in project.providers if n != "codex"} | {
        n
        for n in cfg.accounts
        if "codex" in project.providers and matches(n, project.pin)
    }


def snapshot(engine, owner, revision, names, quotas):
    with db.Session(engine) as session:
        row = session.get(db.Workspace, owner)
        if not row or row.revision != revision:
            raise HTTPException(409, "Workspace changed. Reload and retry.")
    items = [{"source": "provider/" + n} for n in sorted(names)]
    enriched = insights.enrich(engine, row, items, quotas, SyncSettings(), ranking=True)
    return {
        n: {**item, "subscription": identity(row.config, n)[1]}
        for n, item in zip(sorted(names), enriched, strict=True)
    }


def available_quota(report, model):
    if not report or report.get("model") not in (None, model):
        return True
    now = time.time()
    if (
        report.get("ordinary_usage_allowed") is False
        and now - report["checked_at"] < 300
    ):
        return False
    for w in report.get("windows", []):
        exhausted = (w.get("used_percent") or 0) >= 100 or w.get("remaining") == 0
        if exhausted and (w.get("resets_at") or report["checked_at"] + 300) > now:
            return False
    return True


def evaluate(c, route, cfg, item, info, data, inputs, outputs, assessment):
    model = c.model
    if not available_quota(item.get("quota"), model):
        return "Quota exhausted"
    pool = cfg.pool_features.get(c.target[5:]) if c.target.startswith("pool/") else None
    flags = cfg.features.get(c.connection, FeaturePolicy()).effective(model, pool)
    stale = info.get("stale", [])
    values = {
        k: v
        for k, v in info.get("values", {}).items()
        if info["sources"][k] not in stale
    }
    for feature, used in requested(data).items():
        if not used:
            continue
        if not flags[feature]:
            return feature.replace("_", " ").capitalize() + " blocked"
        key = {
            "structured_output": "structured_outputs",
            "reasoning_effort": "reasoning",
        }.get(feature, feature)
        if values.get(key) is False:
            return key.replace("_", " ").capitalize() + " unsupported"
    codex = c.connection in cfg.accounts
    context = values.get("context")
    if route.min_context and (context is None or context < route.min_context):
        return "Context limit unknown or too small"
    if (
        (context and context < inputs + outputs)
        or values.get("input", inputs) < inputs
        or values.get("output", outputs) < outputs
    ):
        return "Request exceeds model limits"
    stats = info.get("windows", {}).get("24h", {})
    metrics = c.metrics
    if stats.get("success_pct") == 0 and route.strategy in (
        "fastest",
        "highest_throughput",
    ):
        return "No successful requests in 24h"
    for field, value in (
        ("quality", values.get("intelligence_index")),
        ("latency", stats.get("duration_ms")),
        ("throughput", stats.get("output_per_second")),
        ("reliability", stats.get("success_pct")),
    ):
        if value is not None:
            metrics[field] = value
    if assessment:
        feature = {
            "reasoning": ("reasoning_effort", "reasoning"),
            "extraction": ("structured_output", "structured_outputs"),
            "research": ("web_search", "web_search"),
        }.get(assessment.task)
        if feature and flags[feature[0]] and values.get(feature[1]) is True:
            metrics["capability_match"] = 1
    cost = Decimal(0)
    if c.subscription:
        metrics["cost"] = 0.0
    elif (
        not codex
        and "web_search_options" not in data
        and "input_usd" in values
        and "output_usd" in values
    ):
        cost = (
            Decimal(str(values["input_usd"])) * inputs
            + Decimal(str(values["output_usd"])) * outputs
        ) / 1000000
        metrics["cost"] = float(cost)
    if route.max_cost_usd is not None:
        if "cost" not in metrics:
            return "Cost unknown or stale"
        if cost > Decimal(str(route.max_cost_usd)):
            return "Estimated cost above limit"
    if route.max_latency_ms is not None and (
        "latency" not in metrics or metrics["latency"] > route.max_latency_ms
    ):
        return "Mean latency unavailable or above limit"
    if (
        route.min_success_pct is not None
        and metrics.get("reliability", -1) < route.min_success_pct
    ):
        return "Success rate unavailable or below limit"
    return ""


def rank(
    route,
    cfg,
    catalogs,
    details,
    data,
    inputs,
    outputs,
    *,
    assessment=None,
    blocked=None,
    disabled=None,
    policy=None,
):
    rows = []
    codex_error = False
    if any(n in cfg.accounts and n in catalogs for n, _ in route.targets(cfg.pools)):
        # Codex option validation is independent of model ID. Avoid repeatedly
        # encoding the same conversation when many models share a connection.
        try:
            codex_chat.translate(data, "validation")
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            codex_error = True
    for name, target in route.targets(cfg.pools):
        item = details.get(name, {})
        models = catalogs.get(name)
        eligible = set(models or ())
        for model in sorted(route.models or eligible or {""}):
            c = Candidate(
                connection=name,
                target=target,
                model=model,
                subscription=item.get("subscription", False),
            )
            rows.append(c)
            if name not in catalogs:
                reason = "Connection not granted"
            elif models is None:
                reason = "Catalog unavailable"
            elif model not in eligible:
                reason = "Model unavailable"
            elif model in (disabled or {}).get(name, ()):
                reason = "Model disabled"
            elif policy and policy.models is not None and model not in policy.models:
                reason = "Model not granted"
            elif codex_error and name in cfg.accounts:
                reason = "Unsupported Codex request options"
            else:
                reason = (blocked(name, model) if blocked else None) or evaluate(
                    c,
                    route,
                    cfg,
                    item,
                    item.get("insights", {}).get(model, {}),
                    data,
                    inputs,
                    outputs,
                    assessment,
                )
            if reason:
                c.reason = reason
                c.status = "excluded"
    required = METRIC.get(route.strategy)
    use_fallback = bool(route.fallback_model) and not any(
        c.status == "eligible" and required in c.metrics for c in rows
    )
    for c in rows:
        if c.status == "eligible" and required and required not in c.metrics:
            if use_fallback and c.model == route.fallback_model:
                c.reason = f"Fallback · no eligible model has 24h {required} data"
            else:
                c.status = "excluded"
                c.reason = required.capitalize() + " unknown or stale"
    weights = (
        route.weights.model_dump()
        if route.weights
        else ({METRIC[route.strategy]: 100} if route.strategy in METRIC else BALANCED)
    )
    if assessment:
        weights = assessment.weights.model_dump()
    valid = [c for c in rows if c.status == "eligible"]
    bounds = {}
    for k in weights:
        values = [c.metrics[k] for c in valid if k in c.metrics]
        if values:
            bounds[k] = (min(values), max(values))
    for c in valid:
        if use_fallback:
            continue
        score = 0
        for k, weight in weights.items():
            if k not in c.metrics:
                continue
            low, high = bounds[k]
            ratio = 1 if high == low else (c.metrics[k] - low) / (high - low)
            if low != high and k in ("cost", "latency"):
                ratio = 1 - ratio
            score += weight * ratio
        c.score = round(score, 8)
        missing = [k for k, w in weights.items() if w and k not in c.metrics]
        c.reason = "Missing " + ", ".join(missing) if missing else "Meets limits"
    routine = assessment and assessment.task == "routine"
    preferred = route.routine_tiebreak if routine else None

    def priority(c):
        return (
            c.status == "excluded",
            route.prefer_subscriptions and not c.subscription,
            -(c.score or 0),
            -c.metrics.get("capability_match", 0),
            -sum(w for k, w in weights.items() if k in c.metrics),
        )

    rows.sort(
        key=lambda c: (
            priority(c),
            c.model != preferred,
            c.target,
            c.connection,
            c.model,
        )
    )
    if valid:
        winner = rows[0]
        winner.status = "selected"
        if routine:
            tied = {c.model for c in valid if priority(c) == priority(winner)}
            if len(tied) > 1:
                rule = (
                    "Your routine preference"
                    if winner.model == preferred
                    else "Alphabetical target, connection and model order"
                )
                winner.reason = (
                    f"{len(tied)} models tied. {rule} broke the tie. {winner.reason}"
                )
    if rows and assessment:
        rows[0].assessment = assessment
    return rows


def reports(pool):
    return (
        {a.name: a.usage_report.model_dump() for a in pool.accounts if a.usage_report}
        if pool
        else {}
    )


async def simulate(engine, owner, name, body, pool, router=None):
    def load():
        with db.Session(engine) as s:
            row = s.get(db.Workspace, owner)
            cfg = db.configuration(row)
            if name not in cfg.routes:
                raise HTTPException(404, "Unknown route")
            project = cfg.projects["_personal"]
            policy = None
            token = None
            if body.token_id:
                token = s.exec(
                    db.select(db.ApiToken).where(
                        db.ApiToken.owner == owner, db.ApiToken.id == body.token_id
                    )
                ).first()
                if (
                    not token
                    or token.issued_to != row.identity
                    or token.project not in cfg.projects
                ):
                    raise HTTPException(404, "Unknown token")
                policy = Policy.model_validate(token.policy)
                if not policy.active():
                    raise HTTPException(400, "Token is inactive")
                project = policy.narrow(cfg.projects[token.project], cfg.accounts)
            return cfg, row, token, policy, project

    cfg, row, token, policy, project = await asyncio.to_thread(load)
    disabled = row.disabled
    route = cfg.routes[name]
    names = {n for n, _ in route.targets(cfg.pools)} & grants(cfg, project)
    details = await asyncio.to_thread(
        snapshot, engine, owner, body.revision, names, reports(pool)
    )
    catalogs = {
        n: set(item["insights"]) if "insights" in item else None
        for n, item in details.items()
    }
    data = {
        "messages": [{"role": "user", "content": "Simulation"}],
        "stream": body.streaming,
    }
    if body.web_search:
        data["web_search_options"] = {}
    if body.structured:
        data["response_format"] = {
            "type": "json_schema",
            "json_schema": {"schema": {"type": "object"}},
        }
    if body.reasoning:
        data["reasoning_effort"] = "high"
    if body.output_tokens is not None:
        data["max_tokens"] = body.output_tokens
    if body.output_tokens and body.output_tokens > project.max_tokens:
        raise HTTPException(400, "Output limit exceeds project maximum")
    unavailable = set(body.unavailable_models)

    def ranked(assessment=None):
        return rank(
            route,
            cfg,
            catalogs,
            details,
            data,
            body.input_tokens,
            body.output_tokens or project.max_tokens,
            assessment=assessment,
            blocked=lambda _, model: (
                "Simulated unavailable" if model in unavailable else None
            ),
            disabled=disabled,
            policy=policy,
        )

    if route.decision:
        if not token or not router or not body.prompt or not body.prompt.strip():
            raise HTTPException(
                400, "A token and prompt are required for intent simulation"
            )
        if not intent.permitted(route, grants(cfg, project), policy, disabled):
            raise HTTPException(403, "Decision model not granted")
        rows = ranked()
        if not rows or rows[0].status != "selected":
            return rows
        return ranked(await router.assess(token, row, cfg, route.decision, body.prompt))
    return ranked()


def input_estimate(data):
    # Conservative byte proxy includes framing and structured-output instructions.
    return (
        len(json.dumps(data, ensure_ascii=False).encode())
        + 16 * len(data["messages"])
        + 32
    )

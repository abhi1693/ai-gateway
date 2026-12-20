"""Deterministic chat aliases. Ranking never executes inference or expands grants."""

import asyncio
import json
import time
from decimal import Decimal
from typing import Literal
from weakref import WeakValueDictionary

import alias_graph
import codex_chat
import content_files
import database as db
import image_inputs
import insights
import intent
import policies
from async_work import compute
from costs import budgets, ledger
from costs import messages as cost_messages
from fastapi import HTTPException
from model_facts import SyncSettings, identity
from model_registry.resolve import bindings
from pool import matches
from providers import Capabilities
from pydantic import Field, model_validator
from settings import ROTATING, SEQUENTIAL, FeaturePolicy, Strict
from sqlalchemy import bindparam
from sqlalchemy.orm import load_only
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
    step: int | None = None
    positions: list[int] = Field(default_factory=list)
    alias_path: list[str] = Field(default_factory=list)
    reasoning_effort: str | None = None
    connection: str
    target: str
    model: str
    status: Literal["eligible", "excluded", "selected"] = "eligible"
    reason: str = ""
    score: float | None = None
    subscription: bool = False
    metrics: dict[str, float] = Field(default_factory=dict)


class SimulationImage(Strict):
    source: bool = False
    aspect_ratio: str | None = Field(default=None, pattern=image_inputs.RATIO)
    references: int = Field(default=0, ge=0, le=content_files.MAX_FILES)
    mask: bool = False
    preserve_unmasked: bool = False
    size: str | None = Field(
        default=None, pattern=r"^(auto|[1-9][0-9]{1,3}x[1-9][0-9]{1,3})$"
    )
    quality: Literal["auto", "low", "medium", "high", "xhigh", "max"] | None = None

    @model_validator(mode="after")
    def validate_images(self):
        if self.aspect_ratio and self.size:
            raise ValueError("Choose image size or aspect ratio")
        if self.mask and not self.source:
            raise ValueError("A mask requires a source image")
        if self.preserve_unmasked and (not self.mask or self.size in (None, "auto")):
            raise ValueError(
                "Simulating pixel protection requires a mask and the source size"
            )
        if self.source + self.references + self.mask > content_files.MAX_FILES:
            raise ValueError("Too many image inputs")
        return self

    def apply(self, data):
        # Only the shape is needed for capability checks. The classifier sees
        # the separately supplied text, never images or these placeholders.
        data["modalities"] = ["image"]
        data["image"] = {
            "action": "edit" if self.source else "generate",
            **self.model_dump(
                include={"size", "quality", "aspect_ratio"}, exclude_none=True
            ),
        }
        if self.mask:
            data["image"]["mask"] = ""
        if count := int(self.source) + self.references:
            data["messages"][0]["content"] = [
                {"type": "text", "text": "Simulation"},
                *(
                    {"type": "image_url", "image_url": {"url": ""}}
                    for _ in range(count)
                ),
            ]


class Simulation(Strict):
    image: SimulationImage | None = None
    simulate_candidate: bool = False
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
    reasoning_effort: str | None = Field(
        default=None, pattern=r"^[a-z][a-z0-9_-]{0,31}$"
    )
    task_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,96}$")
    routing_task: str | None = Field(default=None, min_length=1, max_length=2048)


def requested(data):
    fmt = data.get("response_format")
    return {
        **image_inputs.requested(data),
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


async def snapshot(engine, owner, revision, names, quotas):
    async with db.AsyncSession(engine) as session:
        row = await session.get(
            db.Workspace,
            owner,
            options=[load_only(db.Workspace.revision, db.Workspace.config)],
        )
        if not row or row.revision != revision:
            raise HTTPException(409, "Workspace changed. Reload and retry.")
    items = [{"source": "provider/" + n} for n in sorted(names)]
    enriched = await insights.enrich(
        engine, row, items, quotas, SyncSettings(), ranking=True
    )
    return {
        n: {**item, "subscription": identity(row.config, n)[1]}
        for n, item in zip(sorted(names), enriched, strict=True)
    }


QUOTAS = (
    db.select(
        db.Workspace.revision,
        db.ConnectionUsage.name,
        db.ConnectionUsage.activity["quota"],
    )
    .outerjoin(
        db.ConnectionUsage,
        (db.ConnectionUsage.owner == db.Workspace.id)
        & db.ConnectionUsage.name.in_(bindparam("names", expanding=True)),
    )
    .where(db.Workspace.id == bindparam("owner_id"))
)


class Snapshots:
    """Small configuration-local cache. Never cache token grants or quota decisions."""

    def __init__(self):
        from collections import OrderedDict

        self.cache = OrderedDict()
        self.locks = WeakValueDictionary()

    @staticmethod
    async def _fresh_quotas(meter, names):
        async with meter.engine.connect() as connection:
            # Fetch quota and revision together in one read-only statement.
            await connection.execution_options(isolation_level="AUTOCOMMIT")
            rows = (
                await connection.execute(
                    QUOTAS, {"owner_id": meter.owner, "names": names}
                )
            ).all()
        if not rows or rows[0][0] != meter.revision:
            raise HTTPException(409, "workspace_changed")
        return {name: quota for _, name, quota in rows if name is not None}

    async def get(self, meter, names, quotas, *, prices_only=False):
        key = (meter.owner, meter.revision, tuple(sorted(names)))
        # Only serialize cache fills for the same key. Warm requests still
        # check the revision and quotas, independently and outside the lock.
        async with self.locks.setdefault(key, asyncio.Lock()):
            item = self.cache.get(key)
            now = time.time()
            if not item or item[0] <= now:
                details = await snapshot(
                    meter.engine, meter.owner, meter.revision, names, quotas
                )
                deadline = min(
                    [now + 5]
                    + [
                        expiry
                        for v in details.values()
                        for info in v.get("insights", {}).values()
                        for expiry in info.get("expires", [])
                        if expiry > int(now)
                    ]
                )
                self.cache[key] = (deadline, details)
                self.cache.move_to_end(key)
                if len(self.cache) > 8:
                    self.cache.popitem(last=False)
                return details
            details = item[1]
            self.cache.move_to_end(key)
        # Direct requests consult these public/model facts only to estimate
        # cost. Authorization still happens in the admission transaction.
        if prices_only:
            return details
        fresh = await self._fresh_quotas(meter, names)
        return {
            n: {**v, "quota": quotas.get(n) or fresh.get(n)} for n, v in details.items()
        }


def reserve_available(report, model, reserve):
    if not reserve:
        return True
    if (
        not report
        or report.get("model") not in (None, model)
        or time.time() - report["checked_at"] >= 300
    ):
        return False
    windows = report.get("windows", [])
    if not windows:
        return False
    for w in windows:
        if w.get("resets_at") and w["resets_at"] <= time.time():
            return False
        if w.get("used_percent") is not None:
            if 100 - w["used_percent"] <= reserve:
                return False
        elif (
            not w.get("limit")
            or w.get("remaining") is None
            or 100 * w["remaining"] <= reserve * w["limit"]
        ):
            return False
    return True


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


def quota_retry_after(report, model, reserve, reset=None):
    """Wait for every blocking window on this account. Another account may recover sooner."""
    now = int(time.time())
    resets = [reset] if reset and reset > now else []
    if report and report.get("model") in (None, model):
        for w in report.get("windows", []):
            end = w.get("resets_at") or 0
            if end <= now:
                continue
            used = w.get("used_percent")
            remaining = w.get("remaining")
            if (used is not None and 100 - used <= reserve) or (
                remaining is not None
                and 100 * remaining <= reserve * (w.get("limit") or 0)
            ):
                resets.append(end)
    return max(resets) - now if resets else 20


def current_values(info):
    return {
        k: v
        for k, v in info.get("values", {}).items()
        if info["sources"][k] not in info.get("stale", [])
    }


def evaluate(
    c,
    alias,
    cfg,
    item,
    info,
    data,
    inputs,
    outputs,
    assessment,
    live,
    binding=None,
    financial=None,
    protocol=None,
):
    model = c.model
    if not available_quota(item.get("quota"), model):
        return "Quota exhausted"
    if not reserve_available(item.get("quota"), model, alias.quota_reserve_pct):
        return "Quota below reserve or unknown"
    if (
        (alias.max_web_operations or alias.max_searches)
        and "web_search_options" in data
        and c.connection not in cfg.accounts
    ):
        return "Web operations unobservable"
    flags = cfg.features.get(c.connection, FeaturePolicy()).effective(model)
    stale = info.get("stale", [])
    values = current_values(info)
    for feature, used in requested(data).items():
        if not used:
            continue
        if not flags[feature]:
            if live and feature in image_inputs.FEATURES:
                return feature + "_disabled"
            return feature.replace("_", " ").capitalize() + " blocked"
        key = {
            "structured_output": "structured_outputs",
            "reasoning_effort": "reasoning",
        }.get(feature, feature)
        if values.get(key) is False:
            return key.replace("_", " ").capitalize() + " unsupported"
    levels = info.get("reasoning_efforts")
    if (
        not live
        and "reasoning_effort" in data
        and levels is not None
        and "Provider" not in stale
        and data["reasoning_effort"] not in levels
    ):
        return "Unsupported reasoning effort"
    codex = c.connection in cfg.accounts
    if alias.require_search and (not codex or "web_search_options" not in data):
        return "Requires a verifiable web search"
    if (
        alias.min_quality is not None
        and values.get("intelligence_index", -1) < alias.min_quality
    ):
        return "Quality unknown or below minimum"
    context = values.get("context")
    if alias.min_context and (context is None or context < alias.min_context):
        return "Context limit unknown or too small"
    if (
        (context and context < inputs + outputs)
        or values.get("input", inputs) < inputs
        or values.get("output", outputs) < outputs
    ):
        return "Request exceeds model limits"
    stats = info.get("windows", {}).get("24h", {})
    metrics = c.metrics
    if stats.get("success_pct") == 0 and alias.strategy in (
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
    protocol = (
        "codex"
        if codex
        else protocol or (info.get("image_profile") or {}).get("image_backend")
    )
    pricing = ledger.calculator(
        binding, model, info, ledger.operation(data), data, protocol, time.time()
    )
    cost = (
        Decimal(0)
        if c.subscription
        else pricing.quote(inputs, outputs, unbounded=codex)
    )
    if financial and (rejection := financial(c, cost, pricing.issue)):
        return rejection
    if cost is not None:
        metrics["cost"] = float(cost)
    if alias.max_cost_usd is not None:
        if "cost" not in metrics:
            return "Cost unknown or stale"
        if cost > Decimal(str(alias.max_cost_usd)):
            return "Estimated cost above limit"
    if alias.max_latency_ms is not None and (
        "latency" not in metrics or metrics["latency"] > alias.max_latency_ms
    ):
        return "Mean latency unavailable or above limit"
    if (
        alias.min_success_pct is not None
        and metrics.get("reliability", -1) < alias.min_success_pct
    ):
        return "Success rate unavailable or below limit"
    return ""


def rank(
    alias,
    cfg,
    catalogs,
    details,
    data,
    inputs,
    outputs,
    *,
    assessment=None,
    live=False,
    blocked=None,
    disabled=None,
    policy=None,
    next_step=0,
    capacity=None,
    capabilities=None,
    registered=None,
    financial=None,
    protocol_for=None,
    alias_name="",
    attempted=(),
    project=None,
):
    rows = []
    leaves = alias_graph.leaves(cfg, alias, alias_name)
    codex_error = False
    checked_request_schema = None
    if any(t.connection in cfg.accounts and t.connection in catalogs for t in leaves):
        try:
            codex_chat.translate(data, "validation")
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            codex_error = True
    for leaf in leaves:
        name = leaf.connection
        effective = leaf.policy
        item = details.get(name, {})
        models = catalogs.get(name)
        eligible = set(models or ())
        options = [leaf.model] if leaf.model else sorted(eligible or {""})
        index = leaf.positions[0]
        options_data = dict(data)
        effort = effective.reasoning_effort
        issue = None
        if project:
            try:
                policies.apply(effective, options_data, project, task=True)
            except HTTPException as e:
                issue = e.detail
        # A child can opt into validating the caller's generation schema.
        # Compile it at most once per ranking, even across hundreds of paths.
        if (
            not issue
            and (effective.validate_output or effective.structured_output == "require")
            and not (alias.validate_output or alias.structured_output == "require")
            and (schema := policies.generation_schema(data.get("response_format")))
            is not None
        ):
            if checked_request_schema is None:
                try:
                    policies.validator(effective, schema)
                    checked_request_schema = True
                except (ValueError, TypeError, RecursionError, ArithmeticError):
                    checked_request_schema = False
            if not checked_request_schema:
                issue = "unsupported_validation_schema"
        if effort and options_data.setdefault("reasoning_effort", effort) != effort:
            issue = "Unsupported reasoning effort"
        out = options_data.get(
            "max_tokens", options_data.get("max_completion_tokens", outputs)
        )
        for model in options:
            c = Candidate(
                step=index if alias.strategy in SEQUENTIAL else None,
                positions=list(leaf.positions),
                alias_path=list(leaf.path),
                reasoning_effort=options_data.get("reasoning_effort"),
                connection=name,
                target=name,
                model=model,
                subscription=item.get("subscription", False),
            )
            rows.append(c)
            if len(rows) > 16384:
                raise HTTPException(400, "alias_catalog_too_large")
            if name not in catalogs:
                reason = "Connection not granted"
            elif models is None:
                reason = "Catalog unavailable"
            elif model not in eligible or (
                registered
                and name in registered
                and not registered[name].compatible(model)
            ):
                reason = "Model unavailable"
            elif model in (disabled or {}).get(name, ()):
                reason = "Model disabled"
            elif policy and policy.models is not None and model not in policy.models:
                reason = "Model not granted"
            elif (name, model, c.reasoning_effort) in attempted or (
                alias.strategy in SEQUENTIAL and index < next_step
            ):
                reason = "Already attempted"
            elif any(
                node.require_primary and position != (next_step if depth == 0 else 0)
                for depth, (node, position) in enumerate(
                    zip(
                        (alias, *(cfg.aliases[k] for k in leaf.path[1:])),
                        leaf.positions,
                    )
                )
            ):
                reason = "Primary required"
            elif issue:
                reason = (
                    "Unsupported reasoning effort"
                    if issue == "alias_effort_conflict"
                    else issue
                )
            elif capabilities and (
                problem := capabilities(name, model, options_data, effective)
            ):
                reason = problem
            elif name in cfg.accounts and (
                codex_error or options_data.keys() - codex_chat.FIELDS
            ):
                reason = "Unsupported Codex request options"
            else:
                reason = (blocked(name, model) if blocked else None) or evaluate(
                    c,
                    effective,
                    cfg,
                    item,
                    item.get("insights", {}).get(model, {}),
                    options_data,
                    inputs,
                    out,
                    assessment,
                    live,
                    (registered or {}).get(name),
                    financial,
                    protocol_for(name, model, options_data) if protocol_for else None,
                )
            if reason:
                c.reason = reason
                c.status = "excluded"
    ordered = order(alias, cfg, rows, assessment, capacity)
    if ordered and ordered[0].status == "eligible":
        ordered[0].status = "selected"
    if ordered and assessment:
        ordered[0].assessment = assessment
    return ordered


def order(alias, cfg, rows, assessment, capacity, depth=0):
    """A parent orders targets, never individual grandchildren."""
    branches = {}
    for c in rows:
        branches.setdefault(c.positions[depth], []).append(c)
    for index, group in branches.items():
        target = alias.targets[index]
        if target.alias:
            branches[index] = order(
                cfg.aliases[target.alias], cfg, group, None, capacity, depth + 1
            )
        elif target.catalog and alias.strategy in ROTATING | SEQUENTIAL:
            score(alias, group, assessment, capacity)
    if alias.strategy in ROTATING | SEQUENTIAL:
        result = []
        for index, group in branches.items():
            for row in group:
                if row.status == "eligible" and not row.reason:
                    row.reason = {
                        "direct": "Direct target",
                        "failover": "Primary" if not index else f"Fallback {index}",
                        "round_robin": "Round-robin",
                        "weighted_round_robin": f"Weight {alias.targets[index].weight}",
                    }.get(alias.strategy, "Controlled rollout")
                result.append(row)
    else:
        # Rank all directly offered models together. A nested alias competes
        # as one branch so its own ordering and weights remain intact.
        heads = [
            row
            for i, group in branches.items()
            for row in (group[:1] if alias.targets[i].alias else group)
        ]
        score(alias, heads, assessment, capacity)
        result = []
        for head in heads:
            index = head.positions[depth]
            if not alias.targets[index].alias:
                result.append(head)
                continue
            group = branches[index]
            if head.status == "excluded" and len(group) > 1:
                for item in group[1:]:
                    if item.status == "eligible":
                        item.status = "excluded"
                        item.reason = head.reason
            result.extend(group)
    return sorted(result, key=lambda row: row.status == "excluded")


def score(alias, rows, assessment, capacity):
    required = METRIC.get(alias.strategy)
    use_fallback = bool(alias.fallback_model) and not any(
        c.status == "eligible" and required in c.metrics for c in rows
    )
    for c in rows:
        if c.status == "eligible" and required and required not in c.metrics:
            if use_fallback and c.model == alias.fallback_model:
                c.reason = f"Fallback · no eligible model has 24h {required} data"
            else:
                c.status = "excluded"
                c.reason = required.capitalize() + " unknown or stale"
    weights = (
        alias.weights.model_dump()
        if alias.weights
        else ({METRIC[alias.strategy]: 100} if alias.strategy in METRIC else BALANCED)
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
    preferred = alias.routine_tiebreak if routine else None

    def priority(c):
        return (
            c.status == "excluded",
            alias.prefer_subscriptions and not c.subscription,
            -(c.score or 0),
            -c.metrics.get("capability_match", 0),
            -sum(w for k, w in weights.items() if k in c.metrics),
        )

    rows.sort(
        key=lambda c: (
            priority(c),
            c.model != preferred,
            capacity(c.connection) if capacity else 0,
            c.target,
            c.connection,
            c.model,
        )
    )
    if valid:
        winner = rows[0]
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


def reports(pool):
    return (
        {a.name: a.usage_report.model_dump() for a in pool.accounts if a.usage_report}
        if pool
        else {}
    )


async def simulate(engine, owner, name, body, pool, router=None):
    async def load():
        async with db.AsyncSession(engine) as s:
            row = await db.require_workspace(s, owner)
            cfg = db.configuration(row)
            if name not in cfg.aliases:
                raise HTTPException(404, "Unknown alias")
            project = cfg.projects["_personal"]
            policy = None
            token = None
            if body.token_id:
                token = (
                    await s.exec(
                        db.select(db.ApiToken).where(
                            db.ApiToken.owner == owner, db.ApiToken.id == body.token_id
                        )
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
                if not policy.allows_alias(name):
                    raise HTTPException(403, "Alias not granted")
                project = policy.narrow(cfg.projects[token.project], cfg.accounts)
            registered = await bindings(s, row)
            rules = await budgets.current(s, row.identity, owner, time.time())
            return cfg, row, token, policy, project, registered, rules

    cfg, row, token, policy, project, registered, rules = await load()
    disabled = row.disabled
    original = cfg.aliases[name]
    if body.routing_task is not None and (
        not original.decision or not body.routing_task.strip()
    ):
        raise HTTPException(400, "Invalid routing task")
    alias = original.for_task(body.task_id or body.routing_task).rollout(
        body.simulate_candidate
    )
    if alias.decision and (
        not token
        or not router
        or not (body.routing_task or body.task_id or body.prompt or "").strip()
    ):
        raise HTTPException(
            400, "A token and prompt are required for intent simulation"
        )
    if not intent.permitted(original, grants(cfg, project), policy, disabled):
        raise HTTPException(403, "Decision model not granted")
    names = {t.connection for t in alias_graph.leaves(cfg, alias, name)} & grants(
        cfg, project
    )
    details = await snapshot(engine, owner, body.revision, names, reports(pool))
    catalogs = {
        n: set(item["insights"]) if "insights" in item else None
        for n, item in details.items()
    }
    data = {
        "messages": [{"role": "user", "content": "Simulation"}],
        "stream": body.streaming,
    }
    if body.image:
        if body.streaming:
            raise HTTPException(400, "file_stream_unsupported")
        body.image.apply(data)
    if body.web_search:
        data["web_search_options"] = {}
    if body.structured and not alias.send_schema:
        data["response_format"] = {
            "type": "json_schema",
            "json_schema": {"schema": {"type": "object"}},
        }
    if body.reasoning or body.reasoning_effort:
        data["reasoning_effort"] = body.reasoning_effort or "high"
    if body.output_tokens is not None:
        data["max_tokens"] = body.output_tokens
    if body.output_tokens and body.output_tokens > project.max_tokens:
        raise HTTPException(400, "Output limit exceeds project maximum")
    await compute(
        policies.apply,
        alias,
        data,
        project,
        task=body.routing_task or body.task_id,
        supply_limit=False,
    )
    unavailable = set(body.unavailable_models)

    def supported(connection, model, options, effective):
        info = details[connection]["insights"][model]
        profile = info.get("image_profile") or {}
        backend = profile.get("image_backend")
        if not body.image:
            if backend in ("openai_images", "openrouter_images") and not info.get(
                "values", {}
            ).get("output_text"):
                return content_files.FILE_ERRORS["image_request_required"]
            return None
        if "Provider" in info.get("stale", []):
            return "Refresh the connection’s model catalog"
        if not profile:
            return "Image output unavailable or unconfirmed"
        if body.image.preserve_unmasked and not profile.get("image_preserve_unmasked"):
            return (
                "Pixel protection unavailable. Check the model and refresh its catalog."
            )
        if policies.requires_text(effective) or body.structured:
            return content_files.FILE_ERRORS["image_requires_unstructured_alias"]
        caps = Capabilities(
            protocol=backend or "chat",
            inputs=("text", "image") if profile["image_editing"] else ("text",),
            outputs=("image",),
            image_sizes=tuple(profile["image_sizes"]),
            image_ratios=tuple(profile.get("image_aspect_ratios", ())),
            image_min_inputs=profile.get("image_min_inputs", 0),
            image_max_inputs=profile.get("image_max_inputs", content_files.MAX_FILES),
            image_qualities=tuple(profile["image_qualities"]),
            usage=False if backend == "openrouter_images" else None,
        )
        if issue := caps.unsupported(
            options,
            bool(
                (policy and policy.budget)
                or effective.max_tokens_per_call
                or effective.max_total_tokens
            ),
            max_tokens=project.max_tokens,
        ):
            return content_files.FILE_ERRORS.get(issue, issue.replace("_", " "))
        return None

    def financial(c, quote, issue):
        from types import SimpleNamespace

        reason = ledger.check_rules(
            rules,
            SimpleNamespace(owner=owner, identifier=token.id if token else None),
            registered.get(c.connection),
            c.model,
            name,
            c.alias_path,
            quote,
            issue,
        )
        return (
            cost_messages.explanation(reason.detail, reason.cost_reason)["message"]
            if reason
            else None
        )

    def ranked(assessment=None):
        return rank(
            alias,
            cfg,
            catalogs,
            details,
            data,
            body.input_tokens,
            data.get("max_tokens", project.max_tokens),
            assessment=assessment,
            project=project,
            alias_name=name,
            capabilities=supported,
            registered=registered,
            financial=financial,
            blocked=lambda _, model: (
                "Simulated unavailable" if model in unavailable else None
            ),
            disabled=disabled,
            policy=policy,
        )

    if alias.decision:
        prompt = body.routing_task or body.task_id or body.prompt
        rows = await compute(ranked)
        if not rows or rows[0].status != "selected":
            return rows
        rows = await compute(
            ranked, await router.assess(token, row, cfg, alias.decision, prompt)
        )
    else:
        rows = await compute(ranked)
    await alias_graph.rotate(engine, owner, name, alias, cfg, rows, advance=False)
    return rows


def input_estimate(data):
    # Base64 is a transport encoding. Never count it as prompt text or quote
    # text-only prices for media. Leave room for each provider's media tokens.
    reserve = 0
    if "mask" in data.get("image", {}):
        data = {
            **data,
            "image": {k: v for k, v in data["image"].items() if k != "mask"},
        }
        reserve += 4096
    if any(isinstance(m["content"], list) for m in data["messages"]):
        messages = []
        for m in data["messages"]:
            content = m["content"]
            if isinstance(content, list):
                text = []
                for part in content:
                    if part["type"] == "text":
                        text.append(part["text"])
                    else:
                        reserve += 4096
                content = "\n".join(text)
            messages.append({**m, "content": content})
        data = {**data, "messages": messages}
    return (
        reserve
        + len(json.dumps(data, ensure_ascii=False).encode())
        + 16 * len(data["messages"])
        + 32
    )

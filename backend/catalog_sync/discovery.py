"""Read-only descriptions of authorized request shapes, without provider secrets."""

import asyncio
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from concurrency.async_work import compute
from config.settings import DecisionModel, FeaturePolicy
from costs import ledger
from costs import messages as cost_messages
from costs.catalog import catalog_pricing
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from inference import alias_graph, intent, policies, routing
from inference.pool import Account
from media import (
    content_files,
    image_edits,
    image_generation,
    image_inputs,
    speech,
    transcription,
    video_delivery,
)
from models.discovery import discover_profile
from protocols import embeddings, moderation, rerank
from protocols.base import MAX_MESSAGES
from protocols.chat_protocol import (
    DECISION_FIELDS,
    FIELDS,
    INPUT_LIMIT,
    QUESTION_TYPES,
    ROLES,
    TASK_LIMIT,
    chat_target,
    failure,
    is_alias,
    qualified_model,
)
from protocols.registry import paths as native_paths

type Catalogs = dict[str, dict[str, list[str]]]

if TYPE_CHECKING:
    from collections.abc import (
        Awaitable,
        Callable,
        Collection,
        Iterable,
        Iterator,
        Sequence,
    )
    from typing import Any, Protocol

    from config.settings import Alias, Project, Provider, Settings
    from costs.quotes import QuoteCalculator
    from fastapi import FastAPI
    from identity.token_policy import Policy
    from inference.execution import Execution
    from inference.pool import Pool
    from inference.routing import Candidate, Snapshots
    from model_registry.resolve import Binding
    from models.discovery import RequestProfile
    from providers import Capabilities

    type Facts = dict[str, Any]
    type Details = dict[str, dict[str, Any]]
    type PathProfile = tuple[RequestProfile, Facts, Alias | None]
    type PricedProfile = tuple[RequestProfile, Facts, Alias | None, QuoteCalculator]
    type Target = tuple[str, alias_graph.Leaf | None]

    class Discover(Protocol):
        async def __call__(
            self,
            selected: dict[str, str],
            policy: Policy | None,
            /,
            *,
            partial: bool = False,
            purpose: str = "chat",
        ) -> Catalogs | None: ...


SPECIALISTS = (
    "rerank",
    "moderation",
    "embedding",
    "speech",
    "transcription",
    "translation",
)


MODEL_PURPOSES = ("chat", "decision", "image", "video", *SPECIALISTS)


async def lookup_catalogs(
    sources: "Collection[str]", lookup: "Callable[[str], Awaitable[set[str] | None]]"
) -> dict[str, set[str] | None]:
    """Keep unavailable catalogs distinct from successful empty results."""
    results = await asyncio.gather(*(lookup(name) for name in sources))
    return dict(zip(sources, results, strict=True))


async def alias_catalogs(
    names: "Collection[str]",
    lookup: "Callable[[str], Awaitable[set[str] | None]]",
    *,
    decision: DecisionModel | None,
    evaluator: DecisionModel | None,
    preview: bool,
) -> dict[str, set[str] | None]:
    auxiliary = [target for target in (decision, evaluator) if target]
    sources = sorted(set(names) | {target.connection for target in auxiliary})
    catalogs = await lookup_catalogs(sources, lookup)
    for target in auxiliary:
        if target.model in (catalogs[target.connection] or ()):
            continue
        if preview:
            raise HTTPException(400, "auxiliary_model_unavailable")
        raise HTTPException(
            503,
            (
                "evaluator_unavailable"
                if target is evaluator
                else "decision_model_unavailable"
            ),
        )
    return catalogs


@dataclass(frozen=True, repr=False)
class AliasSources:
    names: list[str]
    catalogs: dict[str, set[str] | None]
    accounts: dict[str, Account]
    decision: DecisionModel | None
    prompt: str | None


async def alias_sources(
    cfg: "Settings",
    run: "Execution",
    lookup: "Callable[[str], Awaitable[set[str] | None]]",
    pool: "Pool | None",
    *,
    preview: bool,
) -> "AliasSources | None":
    """Discover granted answer providers and any additional models needed for review."""
    before = time.monotonic()
    alias = run.alias
    assert alias is not None and run.project is not None
    names = sorted(
        {leaf.connection for leaf in alias_graph.leaves(cfg, alias)}
        & routing.grants(cfg, run.project)
    )
    if not names:
        return None
    decision = (
        alias.decision if run.classifier_required and not run.assessment else None
    )
    prompt = run.task or next(
        (m["content"] for m in reversed(run.messages) if m["role"] == "user"),
        None,
    )
    if decision and (not prompt or not prompt.strip()):
        raise HTTPException(400, "decision_prompt_required")
    catalogs = await alias_catalogs(
        names, lookup, decision=decision, evaluator=alias.evaluator, preview=preview
    )
    accounts = (
        {a.name: a for a in pool.accounts if a.name in names}
        if pool and cfg.accounts
        else {}
    )
    run.phase("discovery", before)
    return AliasSources(names, catalogs, accounts, decision, prompt)


def describe(method: str, **fields: object) -> JSONResponse:
    return JSONResponse(
        {"object": "capabilities", "method": method, **fields},
        headers={"Allow": f"{method}, OPTIONS", "Cache-Control": "no-store"},
    )


def video_metadata(profile: "RequestProfile") -> dict[str, object]:
    backend = profile.video_backend
    return {
        "video_aspect_ratios": profile.video_ratios,
        "video_durations": profile.video_durations,
        "video_backend": "openrouter" if backend == "video" else backend,
    }


def summarize(profiles: "Counter[RequestProfile]") -> dict[str, object]:
    """Keep combinations together. Union alone can suggest impossible requests."""
    common = None
    levels = None
    variants = []
    for profile, count in profiles.items():
        params = profile.parameters
        efforts = profile.reasoning_efforts
        common = set(params) if common is None else common.intersection(params)
        levels = (
            set(efforts or ()) if levels is None else levels.intersection(efforts or ())
        )
        variants.append(
            {
                "candidates": count,
                "parameters": params,
                **(
                    {
                        "search_providers": profile.engines,
                        "require_search_query": profile.custom_query,
                        "automatic_search": profile.always_search,
                    }
                    if "searxng" in profile.engines
                    else {}
                ),
                "reasoning_efforts": efforts,
                "unconfirmed_features": profile.unconfirmed_features,
                "input_modalities": profile.input_modalities,
                "output_modalities": profile.output_modalities,
                **dict(profile.image_fields),
                **video_metadata(profile),
                "audio_formats": profile.audio_formats if "audio" in params else (),
            }
        )
    return {
        "common_parameters": sorted(common or ()),
        "common_reasoning_efforts": sorted(levels or ()),
        "variants": variants,
    }


def model_endpoints(
    variants: "list[dict[str, Any]]", purpose: str, provider: "Provider | None"
) -> list[str]:
    if not variants:
        return []
    if purpose == "rerank":
        return [rerank.PATH]
    if purpose == "moderation":
        return [moderation.PATH]
    if purpose == "translation":
        return [transcription.TRANSLATIONS]
    if purpose == "transcription":
        return [transcription.PATH]
    if purpose == "speech":
        return [speech.PATH]
    if purpose == "embedding":
        return [embeddings.PATH]
    if purpose == "decision":
        return ["/v1/systemone"]
    paths = ["/v1/chat/completions", "/v1/chat/completions/validate"]
    if purpose == "chat" and any(
        v["output_modalities"] is None or "text" in v["output_modalities"]
        for v in variants
    ):
        paths.append("/v1/responses/compact")
        if provider:
            paths.extend(f"/v1/{path}" for path in native_paths(provider))
        if "/v1/responses" not in paths:
            paths.append("/v1/responses")
    if any(v.get("video_backend") for v in variants):
        paths.append(video_delivery.PATH)
    if any(v.get("image_min_inputs") == 0 for v in variants):
        paths.append(image_generation.PATH)
    if any(v.get("image_editing") for v in variants):
        paths.append(image_edits.PATH)
    if any(
        v.get("image_editing") and v["image_min_inputs"] <= 1 <= v["image_max_inputs"]
        for v in variants
    ):
        paths.append(image_edits.VARIATIONS)
    return paths


def model_metadata(
    profiles: "Iterable[PricedProfile]",
    limit: int,
    purpose: str,
    provider: "Provider | None",
) -> dict[str, object]:
    """Only publish request-facing fields. Collapse indistinguishable paths."""
    variants: dict[str, dict[str, Any]] = {}
    for shape, facts, policy, book in profiles:
        if policy and routing.limit_issue(policy, facts, 0, 0):
            continue
        params = shape.parameters
        unknown = shape.unconfirmed_features
        context = facts.get("context") or None
        output = min(
            limit,
            (policy and policy.max_output_tokens) or limit,
            facts.get("output") or limit,
            context or limit,
        )
        flags = {
            feature: None if param in unknown else param in params
            for feature, param in (
                ("streaming", "stream"),
                ("structured_output", "response_format"),
                ("web_search", "web_search_options"),
            )
        }
        variant: dict[str, Any] = {
            "context_window": context,
            "max_output_tokens": None if purpose in SPECIALISTS else output,
            "input_modalities": shape.input_modalities,
            "output_modalities": shape.output_modalities,
            "reasoning_efforts": shape.reasoning_efforts,
            **flags,
        }
        if shape.video_backend:
            variant.update(video_metadata(shape))
        if "image" in (shape.output_modalities or ()):
            image = dict(shape.image_fields)
            for key in (
                "image_output_formats",
                "image_min_inputs",
                "image_editing",
                "image_references",
                "image_mask",
                "image_max_inputs",
            ):
                variant[key] = image[key]
        if purpose == "speech":
            variant["audio_formats"] = shape.audio_formats
            variant["voices"] = shape.speech_voices
            variant["supported_parameters"] = shape.parameters
            if shape.speech_speed:
                variant["speed_range"] = shape.speech_speed
        if purpose in ("transcription", "translation"):
            variant["supported_parameters"] = shape.parameters
            variant["response_formats"] = ["json", "text"]
            variant["max_file_bytes"] = content_files.BYTES_LIMIT
        if purpose in ("moderation", "rerank"):
            variant["supported_parameters"] = shape.parameters
        if purpose == "embedding":
            variant["dimensions"] = facts.get("dimensions")
        variant["pricing"] = catalog_pricing(
            book, context, provider_search="provider" in shape.engines
        )
        variants[repr(variant)] = variant
    # Canonical order keeps fallback priority private.
    choices = [variants[key] for key in sorted(variants)]

    def common(key: str) -> object:
        if choices and all(v[key] == choices[0][key] for v in choices):
            return choices[0][key]
        return None

    shared = common("pricing")
    if shared is not None or all(v["pricing"] is None for v in choices):
        for variant in choices:
            del variant["pricing"]
    return {
        "pricing": shared,
        "context_length": common("context_window"),
        "architecture": {
            "input_modalities": common("input_modalities"),
            "output_modalities": common("output_modalities"),
        },
        "top_provider": {"max_completion_tokens": common("max_output_tokens")},
        "reasoning_efforts": common("reasoning_efforts"),
        "supported_endpoints": model_endpoints(choices, purpose, provider),
        "capabilities": choices,
    }


def alias_validation(
    data: "dict[str, Any]",
    schema: "dict[str, Any] | None",
    effective: "Alias",
    run: "Execution | None",
    *,
    rows: "list[Candidate] | None" = None,
    error: "HTTPException | None" = None,
) -> "JSONResponse":
    """Validation can fail before an execution or variant has been assigned."""
    return validation(
        data,
        schema,
        sum(c.status != "excluded" for c in rows or ()),
        alias=run.alias if run else effective,
        issue=error.detail if error else None,
        cost_reason=getattr(error, "cost_reason", None),
        reset_at=getattr(error, "reset_at", None),
        classifier=getattr(run, "classifier_required", False),
        variant=run.report.get("variant") if run else None,
    )


def validation(
    data: "dict[str, Any]",
    schema: "dict[str, Any] | None",
    eligible: int,
    *,
    alias: "Alias | None" = None,
    issue: str | None = None,
    cost_reason: str | None = None,
    reset_at: int | None = None,
    classifier: bool = False,
    variant: str | None = None,
) -> "JSONResponse":
    checks = policies.compatibility(alias, data, schema)
    if issue == "unsupported_validation_schema":
        checks["validation"].update(
            required=True, supported=False, issue=checks["measurement"]["issue"]
        )
    if not checks["validation"]["supported"]:
        issue = "unsupported_validation_schema"
    elif not eligible and not issue:
        issue = "no_eligible_model"
    return JSONResponse(
        {
            "object": "chat.completion.validation",
            "is_alias": alias is not None,
            "valid": not issue,
            "variant": variant,
            "error": issue,
            **cost_messages.explanation(issue, cost_reason, reset_at),
            "eligible_candidates": eligible,
            "classification_required": classifier,
            "inference_performed": False,
            "limits": policies.limits(alias),
            **checks,
        },
        headers={"Cache-Control": "no-store"},
    )


def install(
    api: "FastAPI",
    cfg: "Settings",
    disabled: dict[str, list[str]],
    selection: "Callable[[Project, Sequence[str], bool], dict[str, str]]",
    discover: "Discover",
    support_for: "Callable[[str, str], Capabilities]",
    snapshots: "Snapshots",
    registered: "dict[str, Binding]",
) -> None:
    """Use the same catalogs, metadata cache and allowed members as inference."""
    default_policy = FeaturePolicy()

    def visible(alias: "Alias", name: str) -> "Iterator[alias_graph.Leaf]":
        for t in alias_graph.leaves(cfg, alias, name):
            if (
                alias.strategy == "canary"
                and not alias.trial_percent
                and t.positions[0] == 1
            ):
                continue
            if any(
                n.require_primary and i
                for n, i in zip(
                    (alias, *(cfg.aliases[key] for key in t.path[1:])),
                    t.positions,
                    strict=True,
                )
            ):
                continue
            yield t

    def advertised_efforts(
        model: str, members: "Collection[str]"
    ) -> dict[str, list[str]]:
        # Only advertise the union of known levels for this authorized path.
        levels: dict[str, None] = {}
        known = False
        for member in members:
            efforts = support_for(member, model).efforts
            if efforts is None:
                continue
            known = True
            if cfg.features.get(member, default_policy).effective(model)[
                "reasoning_effort"
            ]:
                levels.update(dict.fromkeys(efforts))
        return {"reasoning_efforts": list(levels)} if known else {}

    def candidate_profile(
        n: str,
        mid: str,
        policy: "Policy | None",
        alias: "Alias | None",
        facts: "Facts",
        *,
        media: str | None = None,
        limit: int | None = None,
        search_provider: str | None = None,
    ) -> "RequestProfile | None":
        """Keep filtered discovery and individual OPTIONS checks in sync."""
        return discover_profile(
            support_for(n, mid),
            cfg.features.get(n, default_policy),
            mid,
            facts,
            codex=n in cfg.accounts,
            policy=policy,
            alias=alias,
            media=media,
            limit=limit,
            search_provider=search_provider,
        )

    def path_profiles(
        n: str,
        model: str,
        leaf: alias_graph.Leaf | None,
        details: "Details",
        policy: "Policy | None",
        project: "Project",
        search_provider: str | None,
        purpose: str = "chat",
    ) -> "Iterator[PathProfile]":
        facts = routing.current_values(
            details.get(n, {}).get("insights", {}).get(model, {})
        )
        effective = leaf.policy if leaf else None
        caps = support_for(n, model)
        modes: list[str | None]
        if purpose in ("image", "video"):
            modes = [purpose]
        else:
            modes = [None]
            modes.extend(
                kind for kind in ("image", "video") if getattr(caps, kind) is not None
            )
        for media in modes:
            shape = candidate_profile(
                n,
                model,
                policy,
                effective,
                facts,
                media=media,
                search_provider=search_provider,
                limit=project.max_tokens,
            )
            if shape is not None:
                yield shape, facts, effective

    @api.options("/v1/models")
    async def model_options(request: Request) -> JSONResponse:
        if request.scope.get("router_project") is None:
            return failure(401, "invalid_api_key")
        policy = request.scope.get("token_policy")
        restricted = policy if policy and policy.aliases is not None else None
        return describe(
            "GET",
            query={
                "purpose": [
                    p for p in MODEL_PURPOSES if not restricted or p != "decision"
                ]
            },
            optional_headers=[] if restricted else ["X-AI-Provider"],
        )

    @api.options("/v1/systemone")
    async def decision_options(request: Request) -> JSONResponse:
        if request.scope.get("router_project") is None:
            return failure(401, "invalid_api_key")
        if (policy := request.scope.get("token_policy")) and policy.aliases is not None:
            return failure(403, "alias_required")
        return describe(
            "POST",
            required=["model", "state", "questions"],
            parameters=sorted(DECISION_FIELDS),
            question_types=sorted(QUESTION_TYPES),
            models="/v1/models?purpose=decision",
            max_body_bytes=INPUT_LIMIT,
        )

    @api.options("/v1/chat/completions")
    async def chat_options(request: Request) -> JSONResponse:
        name = request.scope.get("router_project")
        if name is None:
            return failure(401, "invalid_api_key")
        project, policy = policies.request_project(cfg, name, request.scope)
        contract = {
            "required": ["model", "messages"],
            "models": "/v1/models",
            "preflight": "/v1/chat/completions/validate",
            **content_files.contract(),
            "project_max_tokens": project.max_tokens,
            "max_messages": MAX_MESSAGES,
            "message_roles": list(ROLES),
            "content_type": "application/json",
            "message_content": [
                "text",
                "file",
                "image_url",
                "input_audio",
                "video_url",
            ],
            "include_input_default": True,
            "include_input_stream": False,
            "mutually_exclusive": [["max_tokens", "max_completion_tokens"]],
        }
        restricted = policy if policy and policy.aliases is not None else None
        query = request.query_params
        if len(query.getlist("model")) > 1 or set(query) - {"model"}:
            return failure(400, "invalid_options_query")
        if "model" not in query:
            return describe(
                "POST",
                **contract,
                parameters=sorted(
                    (FIELDS - {"provider"} if restricted else FIELDS)
                    | {"store", "metadata", "context_management"}
                ),
                model_patterns=(
                    ["<alias>"]
                    if restricted
                    else [
                        "<connection>/<model>",
                        "<alias>",
                    ]
                ),
                query=["model"],
                optional_headers=[
                    "X-AI-Session",
                    "X-AI-Trace",
                    "X-AI-Cache",
                    "Idempotency-Key",
                    "X-AI-Evaluation",
                ]
                + ([] if restricted else ["X-AI-Provider"]),
                routing_task={"intent_only": True, "max_length": TASK_LIMIT},
            )
        model = query["model"]
        if restricted and (
            not is_alias(cfg, model, request.headers)
            or not restricted.allows_alias(model)
        ):
            return failure(403, "alias_required")
        targets: list[Target]
        alias = None
        details: Details = {}
        if is_alias(cfg, model, request.headers):
            if "x-ai-provider" in request.headers:
                return failure(400, "invalid_or_conflicting_routing_target")
            alias = cfg.published(model)
            grants = routing.grants(cfg, project)
            if not alias or not intent.permitted(alias, grants, policy, disabled):
                return failure(404, "alias_not_found")
            targets = [
                (leaf.connection, leaf)
                for leaf in visible(alias, model)
                if leaf.connection in grants
            ]
            if not targets:
                return failure(404, "alias_not_found")
            target = model
            allowed = set(alias.models)
            selected = dict.fromkeys((n for n, _ in targets), target)
            if meter := request.scope.get("token_meter"):
                try:
                    details = await snapshots.get(meter, sorted(selected), {})
                except HTTPException:
                    return failure(409, "workspace_changed")
        else:
            data = {"model": model}
            try:
                direct_target = chat_target(data, request.headers)
                if not direct_target:
                    return failure(400, "provider_or_alias_required")
                target = direct_target
                selected = selection(project, [target], False)
            except ValueError:
                return failure(404, "model_not_found")
            targets = [(n, None) for n in selected]
            allowed = {data["model"]}
        catalog = await discover(selected, policy, partial=bool(alias))
        if catalog is None:
            return failure(503, "model_catalog_unavailable")

        def options() -> JSONResponse:
            search_provider = policies.api_search_provider(request.scope, cfg, alias)
            profiles: Counter[RequestProfile] = Counter()
            paths: defaultdict[str, list[alias_graph.Leaf | None]] = defaultdict(list)
            for n, t in targets:
                paths[n].append(t)
            for mid, sources in catalog.items():
                if allowed and mid not in allowed:
                    continue
                for n in sources[target]:
                    for leaf in paths[n]:
                        if leaf and not leaf.allows(mid):
                            continue
                        for shape, _, _ in path_profiles(
                            n, mid, leaf, details, policy, project, search_provider
                        ):
                            profiles[shape] += 1
            if not profiles:
                return failure(404, "model_not_found")
            if alias:
                contract["strategy"] = alias.strategy
                contract["policy"] = {
                    **{
                        feature: getattr(alias, feature)
                        for feature in image_inputs.FEATURES
                    },
                    "max_attempts": alias.max_attempts,
                    "weighted_fallbacks": alias.weighted_fallbacks,
                    "retry_rate_limits": alias.retry_rate_limits,
                    "require_search": alias.require_search,
                    "validate_output": alias.validate_output,
                    "classification_cache_seconds": alias.decision_cache_seconds,
                    "hybrid": bool(alias.task_rules),
                    "task_only": alias.task_only,
                    "reasoning_effort": alias.reasoning_effort,
                    "structured_output": alias.structured_output,
                    "web_search": alias.web_search,
                    "streaming": alias.streaming,
                    "evaluation": bool(alias.evaluator),
                    "trial_percent": alias.trial_percent,
                    "schema_on_alias": alias.output_schema is not None,
                    "send_schema": alias.send_schema,
                    "field_checks": bool(alias.checks),
                    "step_efforts": list(
                        dict.fromkeys(
                            s.reasoning_effort or alias.reasoning_effort
                            for s in alias.targets
                        )
                    ),
                    "limits": policies.limits(alias),
                }

                if alias.decision:
                    contract["routing_task"] = {
                        "max_length": TASK_LIMIT,
                        "default": None if alias.task_only else "latest_user_message",
                        "classifier_only": True,
                    }
            if not alias and any("tools" in shape.parameters for shape in profiles):
                contract["message_roles"].append("tool")
            return describe(
                "POST",
                **contract,
                model=model,
                is_alias=alias is not None,
                **summarize(profiles),
            )

        return await compute(options)

    @api.get("/v1/models/{model_id:path}")
    @api.get("/v1/models")
    async def models(request: Request) -> JSONResponse:
        model_id = request.path_params.get("model_id")
        name = request.scope.get("router_project")
        if name is None:
            return failure(401, "invalid_api_key")
        project, policy = policies.request_project(cfg, name, request.scope)
        if len(request.query_params.getlist("purpose")) > 1:
            return failure(400, "invalid_model_purpose")
        purpose = request.query_params.get("purpose", "chat")
        if purpose not in MODEL_PURPOSES:
            return failure(400, "invalid_model_purpose")
        restricted = policy if policy and policy.aliases is not None else None
        if restricted and (purpose == "decision" or "x-ai-provider" in request.headers):
            return failure(403, "alias_required")
        try:
            selected = selection(
                project, request.headers.getlist("x-ai-provider"), purpose == "decision"
            )
            if restricted:
                targets = {
                    t.connection
                    for key, r in cfg.aliases.items()
                    if cfg.published(key)
                    and restricted.allows_alias(key)
                    and intent.permitted(
                        r, routing.grants(cfg, project), policy, disabled
                    )
                    for t in visible(r, key)
                }
                selected = {n: t for n, t in selected.items() if n in targets}
            if purpose == "video":
                # Subscription workers expose text and image output only.
                selected = {n: t for n, t in selected.items() if n not in cfg.accounts}
            catalogs = await discover(
                selected,
                policy,
                partial=True,
                purpose=purpose,
            )
        except ValueError:
            return failure(404, "provider_not_found")
        if catalogs is None:
            return failure(503, "model_catalog_unavailable")

        def accessible(key: str, item: "Alias") -> bool:
            return (
                purpose != "decision"
                and "x-ai-provider" not in request.headers
                and cfg.published(key) is not None
                and (not policy or policy.allows_alias(key))
                and intent.permitted(
                    item, routing.grants(cfg, project), policy, disabled
                )
            )

        details: Details = {}
        alias = cfg.aliases.get(model_id) if model_id else None
        source, _, direct_model = (model_id or "").partition("/")
        paths: list[Target] = []
        if model_id and alias and accessible(model_id, alias):
            paths = [
                (t.connection, t)
                for t in visible(alias, model_id)
                if t.connection in selected
            ]
        elif not restricted and source in catalogs.get(direct_model, {}):
            paths = [(source, None)]
        if paths and (meter := request.scope.get("token_meter")):
            try:
                details = await snapshots.get(meter, sorted({n for n, _ in paths}), {})
            except HTTPException:
                return failure(409, "workspace_changed")

        def priced_paths() -> "Iterator[PricedProfile]":
            search = policies.api_search_provider(request.scope, cfg, alias)
            at = time.time()
            for name, leaf in paths:
                models = catalogs if leaf else (direct_model,)
                for model in models:
                    if name not in catalogs[model] or (leaf and not leaf.allows(model)):
                        continue
                    info = details.get(name, {}).get("insights", {}).get(model, {})
                    if purpose in SPECIALISTS:
                        if leaf and not policies.non_chat_compatible(
                            leaf.policy, purpose
                        ):
                            continue
                        billing = (
                            "transcription" if purpose == "translation" else purpose
                        )
                        book = ledger.calculator(
                            registered.get(name),
                            model,
                            info,
                            {"speech": "audio", "rerank": "reranking"}.get(
                                purpose, billing
                            ),
                            {},
                            "embeddings" if purpose == "embedding" else billing,
                            at,
                        )
                        binding = registered.get(name)
                        contract = binding.resolve(model) if binding else None
                        facts = routing.current_values(info)
                        if contract and contract.dimensions:
                            facts["dimensions"] = contract.dimensions
                        if purpose == "rerank":
                            shape = rerank.profile()
                        elif purpose == "moderation":
                            shape = moderation.profile(
                                support_for(name, model).moderation
                            )
                        elif purpose == "speech":
                            shape = speech.profile(
                                support_for(name, model).for_request({"_speech": {}})
                            )
                        elif purpose in ("transcription", "translation"):
                            shape = transcription.profile(purpose == "translation")
                        else:
                            shape = embeddings.profile()
                        yield shape, facts, leaf.policy if leaf else None, book
                        continue
                    book = ledger.calculator(
                        registered.get(name), model, info, "chat", {}, "chat", at
                    )
                    for profile in path_profiles(
                        name, model, leaf, details, policy, project, search, purpose
                    ):
                        yield (*profile, book)

        def listing() -> JSONResponse:
            def eligible(name: str, model: str, alias: "Alias | None" = None) -> bool:
                if purpose in SPECIALISTS:
                    return not alias or policies.non_chat_compatible(alias, purpose)
                if purpose not in ("image", "video"):
                    return True
                return (
                    candidate_profile(
                        name,
                        model,
                        policy,
                        alias,
                        {},
                        media=purpose,
                        limit=project.max_tokens,
                    )
                    is not None
                )

            def alias_models(key: str, alias: "Alias") -> "Iterator[tuple[str, str]]":
                for leaf in visible(alias, key):
                    for model, sources in catalogs.items():
                        if (
                            leaf.connection in sources
                            and leaf.allows(model)
                            and eligible(leaf.connection, model, leaf.policy)
                        ):
                            yield leaf.connection, model

            def voices_for(members: "Iterable[tuple[str, str]]") -> list[str]:
                # A failover alias can send the same voice ID to any candidate.
                shared: set[str] | None = None
                for name, model in members:
                    voices = (
                        support_for(name, model)
                        .for_request({"_speech": {}})
                        .speech_voices
                    )
                    shared = (
                        set(voices) if shared is None else shared.intersection(voices)
                    )
                    if not shared:
                        break
                return sorted(shared or ())

            entries: list[dict[str, Any]] = [
                {
                    "id": qualified_model(source, model),
                    "created": 0,
                    "object": "model",
                    "owned_by": source,
                    "is_alias": False,
                    **(
                        {}
                        if purpose in SPECIALISTS
                        else advertised_efforts(model, sources[source])
                    ),
                }
                for model, sources in catalogs.items()
                for source in sources
                if not restricted
                and (model_id is None or qualified_model(source, model) == model_id)
                and (
                    purpose not in ("image", "video")
                    or any(eligible(n, model) for n in sources[source])
                )
            ] + [
                {
                    "id": key,
                    "created": 0,
                    "object": "model",
                    "owned_by": "router",
                    "is_alias": True,
                }
                for key, r in sorted(cfg.aliases.items())
                if (model_id is None or key == model_id)
                and accessible(key, r)
                and any(alias_models(key, r))
            ]
            if purpose == "speech":
                for entry in entries:
                    key = entry["id"]
                    if entry["is_alias"]:
                        entry["voices"] = voices_for(
                            alias_models(key, cfg.aliases[key])
                        )
                    else:
                        connection, _, model = key.partition("/")
                        entry["voices"] = voices_for([(connection, model)])
            headers = {"Cache-Control": "no-store"}
            if model_id is None:
                return JSONResponse(
                    {"object": "list", "data": entries}, headers=headers
                )
            if not entries:
                return failure(404, "model_not_found")
            entry = entries[0]
            provider = None if entry["is_alias"] else cfg.providers.get(source)
            entry.update(
                model_metadata(
                    priced_paths(),
                    project.max_tokens,
                    purpose,
                    provider,
                )
            )
            if "x-api-key" in request.headers or "anthropic-version" in request.headers:
                # The gateway catalog uses epoch zero for unknown creation times.
                entry.update(
                    type="model",
                    display_name=entry["id"],
                    created_at="1970-01-01T00:00:00Z",
                )
            return JSONResponse(entry, headers=headers)

        return await compute(listing)

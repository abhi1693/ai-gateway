"""Read-only descriptions of authorized request shapes, without provider secrets."""

import asyncio
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, replace

import alias_graph
import codex_chat
import content_files
import grok_responses
import image_inputs
import intent
import policies
import routing
import searxng
from async_work import compute
from chat_protocol import (
    DECISION_FIELDS,
    FIELDS,
    INPUT_LIMIT,
    MAX_MESSAGES,
    QUESTION_TYPES,
    ROLES,
    TASK_LIMIT,
    chat_target,
    failure,
    is_alias,
    qualified_model,
)
from costs import messages as cost_messages
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from policies import LIMIT_FIELDS
from pool import Account
from providers import HOSTED_MIN_TOKENS
from settings import DecisionModel, FeaturePolicy

MODEL_PURPOSES = ("chat", "decision", "image", "video")


async def lookup_catalogs(sources, lookup):
    """Keep unavailable catalogs distinct from successful empty results."""
    results = await asyncio.gather(*(lookup(name) for name in sources))
    return dict(zip(sources, results, strict=True))


async def alias_catalogs(names, lookup, *, decision, evaluator, preview):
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
            "evaluator_unavailable"
            if target is evaluator
            else "decision_model_unavailable",
        )
    return catalogs


@dataclass(frozen=True, repr=False)
class AliasSources:
    names: list[str]
    catalogs: dict[str, set[str] | None]
    accounts: dict[str, Account]
    decision: DecisionModel | None
    prompt: str | None


async def alias_sources(cfg, run, lookup, pool, *, preview):
    """Discover granted answer providers and any additional models needed for review."""
    before = time.monotonic()
    alias = run.alias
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


def describe(method, **fields):
    return JSONResponse(
        {"object": "capabilities", "method": method, **fields},
        headers={"Allow": f"{method}, OPTIONS", "Cache-Control": "no-store"},
    )


def profile(fields, flags, caps, facts, *, codex, alias, model, search_provider=None):
    image = caps.image_profile(flags)
    params = set(codex_chat.FIELDS if codex else fields) - {
        "provider",
        "routing_task",
        "task_id",
    }
    params.update(("output_file", "include_input"))
    if caps.outputs is not None:
        if "audio" not in caps.outputs:
            params.discard("audio")
        if not set(caps.outputs) & {"image", "audio", "video"}:
            params.discard("modalities")
    if caps.image_only:
        params.intersection_update(
            {"model", "messages", "modalities", "include_input", "image"}
        )
        if caps.protocol == "openai_responses_image":
            params.update(("max_tokens", "max_completion_tokens"))
    elif not (image.image_editing or image.image_references):
        params.discard("image")
    if caps.video_only:
        params.intersection_update({"model", "messages", "modalities", "include_input"})
        if caps.protocol == "openai_hosted":
            params.update(("max_tokens", "max_completion_tokens"))
        if caps.video_ratios or caps.video_durations:
            params.add("video")
    else:
        params.discard("video")
    if caps.protocol == "responses":
        params -= grok_responses.UNSUPPORTED
    if not alias:
        params.difference_update(LIMIT_FIELDS)
        params.discard("validation_schema")
    else:
        params.update(LIMIT_FIELDS)
        if not (caps.video_only or caps.image_only):
            params.add("validation_schema")
        params.add("task_id")
    if alias and alias.decision:
        params.add("routing_task")
    # A permitted field may still lack a provider declaration.
    unknown = []
    for flag, param, fact, advertised in (
        ("streaming", "stream", "streaming", caps.streaming),
        ("structured_output", "response_format", "structured_outputs", caps.structured),
        ("web_search", "web_search_options", "web_search", caps.web_search),
        (
            "reasoning_effort",
            "reasoning_effort",
            "reasoning",
            bool(caps.efforts) if caps.efforts is not None else None,
        ),
    ):
        if not flags[flag] or advertised is False or facts.get(fact) is False:
            params.discard(param)
        elif (
            param in params
            and advertised is None
            and facts.get(fact) is not True
            and not codex
        ):
            unknown.append(param)
    engines = []
    forced = alias.search_provider if alias else None
    if search_provider is not None:
        if search_provider not in ("provider", "searxng") or (
            forced and forced != search_provider
        ):
            params.discard("web_search_options")
            flags = {**flags, "web_search": False}
        forced = search_provider
    if (
        "web_search_options" in params
        and forced != "searxng"
        and (not alias or not alias.require_search or codex or caps.responses_search)
    ):
        engines.append("provider")
    if (
        flags["web_search"]
        and not (caps.video_only or caps.image_only or caps.search_only)
        and forced != "provider"
        and searxng.endpoint()
    ):
        engines.append("searxng")
    if "provider" not in engines and "web_search_options" in unknown:
        unknown.remove("web_search_options")
    if caps.search_only and not engines:
        return None
    if engines:
        params.add("web_search_options")
    else:
        params.discard("web_search_options")
    if "stream" not in params:
        params.discard("stream_options")
    efforts = caps.efforts if "reasoning_effort" in params else ()
    if alias:
        if (caps.video_only or caps.image_only) and (
            alias.evaluator
            or alias.validate_output
            and alias.output_schema
            or alias.checks
            or alias.reasoning_effort
            or (
                alias.max_output_tokens
                and caps.protocol in ("video", "openai_images", "openrouter_images")
            )
            or (
                alias.max_output_tokens is not None
                and alias.max_output_tokens < HOSTED_MIN_TOKENS
            )
            or alias.max_cost_usd is not None
        ):
            return None
        # A provider may advertise more choices than a saved policy permits.
        if alias.max_output_tokens and codex:
            return None
        if (
            alias.require_search or alias.web_search == "enable"
        ) and "web_search_options" not in params:
            return None
        if (
            alias.send_schema
            or (alias.structured_output == "require" and alias.output_schema is None)
        ) and "response_format" not in params:
            return None
        permitted = {alias.reasoning_effort}
        if None not in permitted and efforts is not None:
            efforts = tuple(e for e in efforts if e in permitted)
            if not efforts:
                return None
    # Retain the whole image profile as one hashable unit. A union could
    # incorrectly offer a mask on the model that only accepts references.
    image_fields = tuple(
        (key, tuple(value) if isinstance(value, list) else value)
        for key, value in image
    )
    if image.image_min_inputs > image.image_max_inputs:
        return None
    return (
        tuple(sorted(params)),
        tuple(engines),
        bool(alias and alias.require_search_query),
        bool(alias and alias.web_search == "enable" and forced == "searxng"),
        efforts,
        tuple(sorted(unknown)),
        caps.inputs,
        caps.outputs,
        image_fields,
        caps.video_ratios,
        caps.video_durations,
        caps.protocol if caps.video_only else None,
        ("wav",) if caps.pcm_audio else ("wav", "mp3"),
    )


def summarize(profiles):
    """Keep combinations together. Union alone can suggest impossible requests."""
    common = None
    levels = None
    variants = []
    for (
        params,
        engines,
        custom_query,
        always_search,
        efforts,
        unknown,
        inputs,
        outputs,
        image_fields,
        ratios,
        durations,
        backend,
        formats,
    ), count in profiles.items():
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
                        "search_providers": engines,
                        "require_search_query": custom_query,
                        "automatic_search": always_search,
                    }
                    if "searxng" in engines
                    else {}
                ),
                "reasoning_efforts": efforts,
                "unconfirmed_features": unknown,
                "input_modalities": inputs,
                "output_modalities": outputs,
                **dict(image_fields),
                "video_aspect_ratios": ratios,
                "video_durations": durations,
                "video_backend": "openrouter" if backend == "video" else backend,
                "audio_formats": formats if "audio" in params else (),
            }
        )
    return {
        "common_parameters": sorted(common or ()),
        "common_reasoning_efforts": sorted(levels or ()),
        "variants": variants,
    }


def alias_validation(data, schema, effective, run, *, rows=None, error=None):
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
    data,
    schema,
    eligible,
    *,
    alias=None,
    issue=None,
    cost_reason=None,
    reset_at=None,
    classifier=False,
    variant=None,
):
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


def install(api, cfg, disabled, selection, discover, support_for, snapshots):
    """Use the same catalogs, metadata cache and allowed members as inference."""
    default_policy = FeaturePolicy()

    def visible(alias, name):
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
                    (alias, *(cfg.aliases[key] for key in t.path[1:])), t.positions
                )
            ):
                continue
            yield t

    def advertised_efforts(model, members):
        # Only advertise the union of known levels for this authorized path.
        levels = {}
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
        n, mid, policy, alias, facts, *, media=None, limit=None, search_provider=None
    ):
        """Keep filtered discovery and individual OPTIONS checks in sync."""
        caps = support_for(n, mid)
        if policies.requires_text(alias):
            # Drop only the image variant when chat and images share a model.
            if media == "image" or caps.image_only:
                return None
            if "image" in (caps.outputs or ()):
                caps = replace(
                    caps, outputs=tuple(m for m in caps.outputs if m != "image")
                )
                if not caps.outputs:
                    return None
        if media:
            caps = caps.for_request({"modalities": [media]})
            if media not in (caps.outputs or ()):
                return None
            if (
                caps.protocol in ("openai_hosted", "openai_responses_image")
                and limit < HOSTED_MIN_TOKENS
            ):
                return None
        if caps.usage is False and (
            (policy and policy.budget)
            or (alias and (alias.max_tokens_per_call or alias.max_total_tokens))
        ):
            return None
        flags = cfg.features.get(n, default_policy).effective(mid)
        if alias:
            for feature in image_inputs.FEATURES:
                flags[feature] = flags[feature] and getattr(alias, feature)
            for feature, denied in (
                (
                    "web_search",
                    alias.web_search == "deny"
                    or alias.max_web_operations == 0
                    or alias.max_searches == 0,
                ),
                (
                    "structured_output",
                    alias.structured_output == "deny",
                ),
                ("streaming", not alias.streaming),
                ("reasoning_effort", not alias.allow_reasoning),
            ):
                if denied:
                    flags[feature] = False
        if not flags["image_generation"] and "image" in (caps.outputs or ()):
            if media == "image" or caps.image_only:
                return None
            caps = replace(caps, outputs=tuple(m for m in caps.outputs if m != "image"))
            if not caps.outputs:
                return None
        if caps.image_only and not (
            flags["image_editing"] or flags["image_references"]
        ):
            caps = replace(caps, inputs=("text",))
        return profile(
            FIELDS,
            flags,
            caps,
            facts,
            codex=n in cfg.accounts,
            search_provider=search_provider,
            alias=alias,
            model=mid,
        )

    @api.options("/v1/models")
    async def model_options(request: Request):
        if request.scope.get("router_project") is None:
            return failure(401, "invalid_api_key")
        policy = request.scope.get("token_policy")
        restricted = policy and policy.aliases is not None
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
    async def decision_options(request: Request):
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
    async def chat_options(request: Request):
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
        restricted = policy and policy.aliases is not None
        query = request.query_params
        if len(query.getlist("model")) > 1 or set(query) - {"model"}:
            return failure(400, "invalid_options_query")
        if "model" not in query:
            return describe(
                "POST",
                **contract,
                parameters=sorted(FIELDS - {"provider"} if restricted else FIELDS),
                model_patterns=["<alias>"]
                if restricted
                else [
                    "<connection>/<model>",
                    "<alias>",
                ],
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
            not is_alias(cfg, model, request.headers) or not policy.allows_alias(model)
        ):
            return failure(403, "alias_required")
        alias = None
        details = {}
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
            selected = {n: target for n, _ in targets}
            if meter := request.scope.get("token_meter"):
                try:
                    details = await snapshots.get(meter, sorted(selected), {})
                except HTTPException:
                    return failure(409, "workspace_changed")
        else:
            data = {"model": model}
            try:
                target = chat_target(data, request.headers)
                if not target:
                    return failure(400, "provider_or_alias_required")
                selected = selection(project, [target], False)
            except ValueError:
                return failure(404, "model_not_found")
            targets = [(n, None) for n in selected]
            allowed = {data["model"]}
        catalog = await discover(selected, policy, partial=bool(alias))
        if catalog is None:
            return failure(503, "model_catalog_unavailable")

        def options():
            search_provider = policies.api_search_provider(request.scope, cfg, alias)
            profiles = Counter()
            paths = defaultdict(list)
            for n, t in targets:
                paths[n].append(t)
            for mid, sources in catalog.items():
                if allowed and mid not in allowed:
                    continue
                for n in sources[target]:
                    facts = routing.current_values(
                        details.get(n, {}).get("insights", {}).get(mid, {})
                    )
                    for leaf in paths[n]:
                        if leaf and not leaf.allows(mid):
                            continue
                        effective = leaf.policy if leaf else None
                        shape = candidate_profile(
                            n,
                            mid,
                            policy,
                            effective,
                            facts,
                            search_provider=search_provider,
                        )
                        if shape is not None:
                            profiles[shape] += 1
                        caps = support_for(n, mid)
                        for media, variant in (
                            ("image", caps.image),
                            ("video", caps.video),
                        ):
                            if variant is not None:
                                shape = candidate_profile(
                                    n,
                                    mid,
                                    policy,
                                    effective,
                                    facts,
                                    media=media,
                                    search_provider=search_provider,
                                    limit=project.max_tokens,
                                )
                                if shape is not None:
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
            return describe(
                "POST",
                **contract,
                model=model,
                is_alias=alias is not None,
                **summarize(profiles),
            )

        return await compute(options)

    @api.get("/v1/models")
    async def models(request: Request):
        name = request.scope.get("router_project")
        if name is None:
            return failure(401, "invalid_api_key")
        project, policy = policies.request_project(cfg, name, request.scope)
        if len(request.query_params.getlist("purpose")) > 1:
            return failure(400, "invalid_model_purpose")
        purpose = request.query_params.get("purpose", "chat")
        if purpose not in MODEL_PURPOSES:
            return failure(400, "invalid_model_purpose")
        restricted = policy and policy.aliases is not None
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
                    and policy.allows_alias(key)
                    and intent.permitted(
                        r, routing.grants(cfg, project), policy, disabled
                    )
                    for t in visible(r, key)
                }
                selected = {n: t for n, t in selected.items() if n in targets}
            if purpose == "video":
                # Subscription workers expose text and image output only.
                selected = {n: t for n, t in selected.items() if n not in cfg.accounts}
            catalogs = await discover(selected, policy, partial=True)
        except ValueError:
            return failure(404, "provider_not_found")
        if catalogs is None:
            return failure(503, "model_catalog_unavailable")

        def listing():
            def eligible(name, model, alias=None):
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

            return JSONResponse(
                {
                    "object": "list",
                    "data": [
                        {
                            "id": qualified_model(source, model),
                            "created": 0,
                            "object": "model",
                            "owned_by": source,
                            "is_alias": False,
                            **advertised_efforts(model, sources[source]),
                        }
                        for model, sources in catalogs.items()
                        for source in sources
                        if not restricted
                        and (
                            purpose not in ("image", "video")
                            or any(eligible(n, model) for n in sources[source])
                        )
                    ]
                    + [
                        {
                            "id": key,
                            "created": 0,
                            "object": "model",
                            "owned_by": "router",
                            "is_alias": True,
                        }
                        for key, r in sorted(cfg.aliases.items())
                        if purpose != "decision"
                        and (not policy or policy.allows_alias(key))
                        and intent.permitted(
                            r, routing.grants(cfg, project), policy, disabled
                        )
                        and "x-ai-provider" not in request.headers
                        and cfg.published(key)
                        and any(
                            t.allows(model)
                            and t.connection in sources
                            and eligible(t.connection, model, t.policy)
                            for t in visible(r, key)
                            for model, sources in catalogs.items()
                        )
                    ],
                },
                headers={"Cache-Control": "no-store"},
            )

        return await compute(listing)

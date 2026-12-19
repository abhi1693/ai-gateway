"""Read-only descriptions of authorized request shapes, without provider secrets."""

from collections import Counter, defaultdict

import codex_chat
import grok_responses
import intent
import policies
import routing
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
    qualified_model,
)
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from policies import LIMIT_FIELDS
from settings import FeaturePolicy


def describe(method, **fields):
    return JSONResponse(
        {"object": "capabilities", "method": method, **fields},
        headers={"Allow": f"{method}, OPTIONS", "Cache-Control": "no-store"},
    )


def profile(fields, flags, caps, facts, *, codex, route, model):
    params = set(codex_chat.FIELDS if codex else fields) - {
        "provider",
        "pool",
        "routing_task",
        "task_id",
    }
    if caps.protocol == "responses":
        params -= grok_responses.UNSUPPORTED
    if not route:
        params.difference_update(LIMIT_FIELDS)
        params.discard("validation_schema")
    else:
        params.update(LIMIT_FIELDS)
        params.add("validation_schema")
        params.add("task_id")
    if route and route.decision:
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
        elif advertised is None and facts.get(fact) is not True and not codex:
            unknown.append(param)
    if "stream" not in params:
        params.discard("stream_options")
    efforts = caps.efforts if "reasoning_effort" in params else ()
    if route:
        # A provider may advertise more choices than a saved policy permits.
        if route.require_search and not codex or route.max_output_tokens and codex:
            return None
        if (
            route.require_search or route.web_search == "enable"
        ) and "web_search_options" not in params:
            return None
        if (
            route.send_schema
            or (route.structured_output == "require" and route.output_schema is None)
        ) and "response_format" not in params:
            return None
        if route.strategy in {"ordered", "strict", "canary"}:
            steps = route.ordered_steps()
            if route.strategy == "strict":
                steps = steps[:1]
            elif route.strategy == "canary" and not route.trial_percent:
                steps = route.rollout(False).ordered_steps()
            permitted = {
                s.reasoning_effort or route.reasoning_effort
                for s in steps
                if s.model == model
            }
        else:
            permitted = {route.reasoning_effort}
        if not permitted:
            return None
        if None not in permitted and efforts is not None:
            efforts = tuple(e for e in efforts if e in permitted)
            if not efforts:
                return None
    return (tuple(sorted(params)), efforts, tuple(sorted(unknown)))


def summarize(profiles):
    """Keep combinations together. Union alone can suggest impossible requests."""
    common = None
    levels = None
    variants = []
    for (params, efforts, unknown), count in profiles.items():
        common = set(params) if common is None else common.intersection(params)
        levels = (
            set(efforts or ()) if levels is None else levels.intersection(efforts or ())
        )
        variants.append(
            {
                "candidates": count,
                "parameters": params,
                "reasoning_efforts": efforts,
                "unconfirmed_features": unknown,
            }
        )
    return {
        "common_parameters": sorted(common or ()),
        "common_reasoning_efforts": sorted(levels or ()),
        "variants": variants,
    }


def validation(
    data, schema, eligible, *, route=None, issue=None, classifier=False, variant=None
):
    checks = policies.compatibility(route, data, schema)
    if not checks["validation"]["supported"]:
        issue = "unsupported_validation_schema"
    elif not eligible and not issue:
        issue = "no_eligible_model"
    return JSONResponse(
        {
            "object": "chat.completion.validation",
            "valid": not issue,
            "variant": variant,
            "error": issue,
            "eligible_candidates": eligible,
            "classification_required": classifier,
            "inference_performed": False,
            "limits": policies.limits(route),
            **checks,
        },
        headers={"Cache-Control": "no-store"},
    )


def install(api, cfg, disabled, selection, discover, support_for, snapshots):
    """Use the same catalogs, metadata cache and allowed members as inference."""
    default_policy = FeaturePolicy()

    def advertised_efforts(source, model, members):
        # Only advertise the union of known levels for this authorized path.
        levels = {}
        known = False
        flags = (
            cfg.pool_features.get(source[5:]) if source.startswith("pool/") else None
        )
        for member in members:
            efforts = support_for(member, model).efforts
            if efforts is None:
                continue
            known = True
            if cfg.features.get(member, default_policy).effective(model, flags)[
                "reasoning_effort"
            ]:
                levels.update(dict.fromkeys(efforts))
        return {"reasoning_efforts": list(levels)} if known else {}

    @api.options("/v1/models")
    async def model_options(request: Request):
        if request.scope.get("router_project") is None:
            return failure(401, "invalid_api_key")
        if (policy := request.scope.get("token_policy")) and policy.routes is not None:
            return describe("GET", query={"purpose": ["chat"]}, optional_headers=[])
        return describe(
            "GET",
            query={"purpose": ["chat", "decision"]},
            optional_headers=["X-AI-Provider"],
        )

    @api.options("/v1/systemone")
    async def decision_options(request: Request):
        if request.scope.get("router_project") is None:
            return failure(401, "invalid_api_key")
        if (policy := request.scope.get("token_policy")) and policy.routes is not None:
            return failure(403, "route_required")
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
        project = cfg.projects[name]
        policy = request.scope.get("token_policy")
        if policy:
            project = policy.narrow(project, cfg.accounts)
        contract = {
            "required": ["model", "messages"],
            "models": "/v1/models",
            "preflight": "/v1/chat/completions/validate",
            "max_body_bytes": INPUT_LIMIT,
            "project_max_tokens": project.max_tokens,
            "max_messages": MAX_MESSAGES,
            "message_roles": list(ROLES),
            "content_type": "application/json",
            "message_content": "text",
            "mutually_exclusive": [["max_tokens", "max_completion_tokens"]],
        }
        restricted = policy and policy.routes is not None
        query = request.query_params
        if len(query.getlist("model")) > 1 or set(query) - {"model"}:
            return failure(400, "invalid_options_query")
        if "model" not in query:
            return describe(
                "POST",
                **contract,
                parameters=sorted(
                    FIELDS - {"provider", "pool"} if restricted else FIELDS
                ),
                model_patterns=["route/<name>"]
                if restricted
                else [
                    "provider/<connection>/<model>",
                    "pool/<pool>/<model>",
                    "route/<name>",
                ],
                query=["model"],
                optional_headers=[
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
            not model.startswith("route/") or not policy.allows_route(model[6:])
        ):
            return failure(403, "route_required")
        route = None
        details = {}
        if model.startswith("route/"):
            if "x-ai-provider" in request.headers:
                return failure(400, "invalid_or_conflicting_routing_target")
            route = cfg.routes.get(model[6:])
            grants = routing.grants(cfg, project)
            if not route or not intent.permitted(route, grants, policy, disabled):
                return failure(404, "route_not_found")
            targets = [(n, t) for n, t in route.targets(cfg.pools) if n in grants]
            if not targets:
                return failure(404, "route_not_found")
            target = model
            allowed = set(route.models)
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
                    return failure(400, "provider_or_pool_required")
                selected = selection(project, [target], False)
            except ValueError:
                return failure(404, "model_not_found")
            targets = list(selected.items())
            allowed = {data["model"]}
        catalog = await discover(selected, policy)
        if catalog is None:
            return failure(503, "model_catalog_unavailable")
        profiles = Counter()
        paths = defaultdict(list)
        for n, t in targets:
            paths[n].append(t)
        for mid, sources in catalog.items():
            if allowed and mid not in allowed:
                continue
            for n in sources[target]:
                caps = support_for(n, mid)
                if caps.usage is False and (
                    (policy and policy.budget)
                    or (route and (route.max_tokens_per_call or route.max_total_tokens))
                ):
                    continue
                facts = routing.current_values(
                    details.get(n, {}).get("insights", {}).get(mid, {})
                )
                for path in paths[n]:
                    pool_flags = (
                        cfg.pool_features.get(path[5:])
                        if path.startswith("pool/")
                        else None
                    )
                    flags = cfg.features.get(n, default_policy).effective(
                        mid, pool_flags
                    )
                    if route:
                        for feature, denied in (
                            (
                                "web_search",
                                route.web_search == "deny"
                                or route.max_web_operations == 0
                                or route.max_searches == 0,
                            ),
                            ("structured_output", route.structured_output == "deny"),
                            ("streaming", not route.streaming),
                        ):
                            if denied:
                                flags[feature] = False
                    shape = profile(
                        FIELDS,
                        flags,
                        caps,
                        facts,
                        codex=n in cfg.accounts,
                        route=route,
                        model=mid,
                    )
                    if shape is not None:
                        profiles[shape] += 1
        if not profiles:
            return failure(404, "model_not_found")
        if route:
            contract["strategy"] = route.strategy
            contract["policy"] = {
                "max_attempts": route.max_attempts,
                "require_search": route.require_search,
                "validate_output": route.validate_output,
                "classification_cache_seconds": route.decision_cache_seconds,
                "hybrid": bool(route.task_rules),
                "task_only": route.task_only,
                "reasoning_effort": route.reasoning_effort,
                "structured_output": route.structured_output,
                "web_search": route.web_search,
                "streaming": route.streaming,
                "evaluation": bool(route.evaluator),
                "trial_percent": route.trial_percent,
                "schema_on_route": route.output_schema is not None,
                "send_schema": route.send_schema,
                "field_checks": bool(route.checks),
                "step_efforts": list(
                    dict.fromkeys(
                        s.reasoning_effort or route.reasoning_effort
                        for s in route.steps
                    )
                ),
                "limits": policies.limits(route),
            }

            if route.decision:
                contract["routing_task"] = {
                    "max_length": TASK_LIMIT,
                    "default": None if route.task_only else "latest_user_message",
                    "classifier_only": True,
                }
        return describe("POST", **contract, model=model, **summarize(profiles))

    @api.get("/v1/models")
    async def models(request: Request):
        name = request.scope.get("router_project")
        if name is None:
            return failure(401, "invalid_api_key")
        project = cfg.projects[name]
        policy = request.scope.get("token_policy")
        if policy:
            project = policy.narrow(project, cfg.accounts)
        if len(request.query_params.getlist("purpose")) > 1:
            return failure(400, "invalid_model_purpose")
        purpose = request.query_params.get("purpose", "chat")
        if purpose not in ("chat", "decision"):
            return failure(400, "invalid_model_purpose")
        restricted = policy and policy.routes is not None
        if restricted and (purpose == "decision" or "x-ai-provider" in request.headers):
            return failure(403, "route_required")
        try:
            selected = selection(
                project, request.headers.getlist("x-ai-provider"), purpose == "decision"
            )
            if restricted:
                targets = {
                    n
                    for key, r in cfg.routes.items()
                    if policy.allows_route(key)
                    and intent.permitted(
                        r, routing.grants(cfg, project), policy, disabled
                    )
                    for n, _ in r.targets(cfg.pools)
                }
                selected = {n: t for n, t in selected.items() if n in targets}
            routes = await discover(selected, policy)
        except ValueError:
            return failure(404, "provider_not_found")
        if routes is None:
            return failure(503, "model_catalog_unavailable")
        return JSONResponse(
            {
                "object": "list",
                "data": [
                    {
                        "id": qualified_model(source, model),
                        "created": 0,
                        "object": "model",
                        "owned_by": source,
                        **advertised_efforts(source, model, sources[source]),
                    }
                    for model, sources in routes.items()
                    for source in sources
                    if not restricted
                ]
                + [
                    {
                        "id": "route/" + key,
                        "created": 0,
                        "object": "model",
                        "owned_by": "router",
                    }
                    for key, r in sorted(cfg.routes.items())
                    if purpose == "chat"
                    and (not policy or policy.allows_route(key))
                    and intent.permitted(
                        r, routing.grants(cfg, project), policy, disabled
                    )
                    and "x-ai-provider" not in request.headers
                    and any(
                        (not r.models or model in r.models)
                        and any(
                            n in members
                            for n, _ in r.targets(cfg.pools)
                            for members in sources.values()
                        )
                        for model, sources in routes.items()
                    )
                ],
            },
            headers={"Cache-Control": "no-store"},
        )

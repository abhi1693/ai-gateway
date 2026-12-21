"""Chat and decision routing. Discover exact model IDs within project-authorized providers."""

import asyncio
import copy
import time
from collections import Counter, defaultdict, deque
from contextlib import AsyncExitStack
from dataclasses import replace

import affinity
import alias_graph
import circuits
import codex_chat
import console
import content_files
import discovery
import execution
import failover
import grok_responses
import httpx
import image_inputs
import intent
import jobs
import journal
import openai_images
import openai_search
import openrouter_images
import policies
import routing
import searxng
import timeline
from async_work import compute, json_response, unpack
from caching import keys as cache_keys
from caching import prompt as prompt_cache
from caching import runtime as cache_runtime
from chat_output import Stream
from chat_protocol import (
    chat_target,
    denied_feature,
    failure,
    is_alias,
    payload,
    qualified_model,
    rejection,
)
from costs import budgets, ledger
from costs import messages as cost_messages
from endpoints import provider_transport
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pool import ModelMissing, matches
from providers import Capabilities, definition
from settings import FeaturePolicy, Settings
from sqlalchemy.exc import SQLAlchemyError
from starlette.routing import Match
from upstream import ProviderCall

from catalog import Cache, connection, http_models, resolve_headers


class Admission:
    """Event-loop local counts, checked against each request's configured limits."""

    def __init__(self):
        self.calls = defaultdict(deque)
        self.previews = defaultdict(deque)
        self.projects = Counter()
        self.providers = Counter()
        self.websockets = asyncio.Semaphore(64)

    def refund_job(self, name, started):
        # An internal capacity retry is still the same project request. The
        # original entry may have aged out while we were discovering models.
        window = self.calls[name]
        if window and window[0] <= started:
            window.remove(started)

    @staticmethod
    def reserve(stack, counts, name):
        # No suspension between capacity check and reservation.
        counts[name] += 1

        def release():
            counts[name] -= 1
            if not counts[name]:
                del counts[name]

        stack.callback(release)


def install(
    api: FastAPI,
    cfg: Settings,
    pool,
    transport=None,
    *,
    disabled=None,
    keys=None,
    registered=None,
):
    registered = registered or {}
    disabled = disabled or {}

    @api.exception_handler(404)
    async def unknown_endpoint(request, exc):
        return failure(404, "endpoint_not_found")

    @api.exception_handler(405)
    async def wrong_method(request, exc):
        response = failure(405, "method_not_allowed")
        # The framework's default Allow header only lists the first matching
        # route. Include discovery and the actual operation on the same path.
        methods = {
            method
            for route in api.routes
            if route.matches(request.scope)[0] is Match.PARTIAL
            for method in route.methods
        }
        response.headers["Allow"] = ", ".join(sorted(methods))
        return response

    @api.exception_handler(SQLAlchemyError)
    async def database_unavailable(request, exc):
        console.log.warning("Database unavailable (%s)", type(exc).__name__)
        response = failure(503, "configuration_unavailable")
        job = request.scope.get("execution")
        if job and job.registered:
            response.headers["X-AI-Trace-ID"] = job.report["trace_id"]
        return response

    bindings = {}
    decisions = set()
    local_admission = Admission()
    decision_cache = execution.DecisionCache()
    snapshots = routing.Snapshots()
    caches = {}
    capabilities = {name: {} for name in cfg.providers}
    for provider_name, provider in cfg.providers.items():
        headers, tls = connection(provider, (keys or {}).get(provider_name))
        caches[provider_name] = Cache()
        decision = definition(provider.base_url, provider.provider_id).id == "typesafe"
        if decision:
            decisions.add(provider_name)
        bindings[provider_name] = (
            provider.base_url.rstrip("/")
            + ("/systemone" if decision else "/chat/completions"),
            headers,
            tls,
            provider.token_field,
        )

    default_policy = FeaturePolicy()

    def selection(project, targets, decision):
        # Intersect grants and pins before looking up catalogs.
        sources = [n for n in project.providers if n != "codex"]
        accounts = [
            n
            for n in cfg.accounts
            if "codex" in project.providers and matches(n, project.pin)
        ]
        sources.extend(accounts)
        return cfg.routing_targets(
            [n for n in sources if (n in decisions) == decision], targets
        )

    jobs.install(api, cfg, selection, disabled)

    async def lookup(source):
        if source in cfg.accounts:
            return await pool.visible_models(source) if pool else None
        return await caches[source].get(
            http_models,
            cfg.providers[source],
            transport,
            bindings[source][1:3],
            capabilities[source],
        )

    async def discover(selected, policy, *, model=None, partial=False):
        catalogs = await asyncio.gather(*(lookup(source) for source in selected))
        available = {
            selected[n] for n, ids in zip(selected, catalogs) if ids is not None
        }
        if set(selected.values()) - available and not (partial and available):
            return None

        def collect():
            aliases = {}
            for source, ids in zip(selected, catalogs, strict=True):
                if not ids:
                    continue
                if model is not None:
                    candidates = (model,) if model in ids else ()
                else:
                    candidates = sorted(ids)
                for name in candidates:
                    if source in registered and not registered[source].compatible(name):
                        continue
                    if name in disabled.get(source, ()):
                        continue
                    if (
                        policy
                        and policy.models is not None
                        and name not in policy.models
                    ):
                        continue
                    aliases.setdefault(name, {}).setdefault(
                        selected[source], []
                    ).append(source)
            return aliases

        # A direct call needs at most one set lookup per connection, even
        # for providers with thousands of models. Full listings run off-loop.
        return collect() if model is not None else await compute(collect)

    def support_for(name, model):
        if name in cfg.accounts:
            account = (
                next((a for a in pool.accounts if a.name == name), None)
                if pool
                else None
            )
            return Capabilities(
                efforts=account.efforts.get(model) if account else None,
                inputs=account.input_modes.get(model, ("text", "image"))
                if account
                else ("text", "image"),
                outputs=("text", "image"),
            )
        caps = capabilities[name].get(model, Capabilities())
        if cfg.providers[name].openai_api and not (caps.video_only or caps.image_only):
            if model.startswith(
                (
                    "gpt-5-search-api",
                    "gpt-4o-search-preview",
                    "gpt-4o-mini-search-preview",
                )
            ):
                return replace(
                    caps, web_search=caps.web_search is not False, search_only=True
                )
            native = (
                caps.web_search
                if caps.web_search is not None
                else bool(openai_search.MODELS.fullmatch(model))
            )
            return replace(
                caps,
                responses_search=native,
                web_search=native,
            )
        return caps

    def batch_supported(name, model, data):
        if name not in cfg.providers or not cfg.providers[name].openai_api:
            return False
        contract = registered[name].resolve(model) if name in registered else None
        return (
            not (contract and contract.batch is False)
            and "web_search_options" not in data
            and not set(data.get("modalities", ())) - {"text"}
            and all(isinstance(m["content"], str) for m in data["messages"])
        )

    def quote_for(name, model, data, project, details, *, inputs=None, decision=False):
        item = details[name]
        info = item.get("insights", {}).get(model, {})
        proto = (
            "codex"
            if name in cfg.accounts
            else support_for(name, model).for_request(data).protocol
        )
        price = ledger.calculator(
            registered.get(name),
            model,
            info,
            "decision" if decision else ledger.operation(data),
            data,
            proto,
            time.time(),
        )
        limit = data.get(
            "max_tokens", data.get("max_completion_tokens", project.max_tokens)
        )
        return price.quote(
            inputs if inputs is not None else ledger.input_bound(data),
            limit,
            unbounded=proto == "codex",
        ), price.issue

    def budget_error(denials):
        # Alternatives only need one candidate to become available.
        limited = [b for b in denials if b.reset_at]
        if limited:
            return min(limited, key=lambda b: b.reset_at)
        return cost_messages.Blocked(
            cost_messages.common(b.cost_reason for b in denials)
        )

    async def budget_denials(meter, members, model, data, target, project, decision):
        if (
            not meter
            or not meter.enforced
            or not (rules := await budgets.restrictions(meter))
        ):
            return {}
        info = await snapshots.get(meter, members, {}, prices_only=True)
        upper = await compute(ledger.input_bound, data)
        denied = {}
        for name in members:
            bound, issue = quote_for(
                name, model, data, project, info, inputs=upper, decision=decision
            )
            if reason := ledger.check_rules(
                rules, meter, registered.get(name), model, None, [], bound, issue
            ):
                denied[name] = reason
        return denied

    async def choose(
        alias,
        project,
        policy,
        meter,
        admission,
        data,
        assess,
        run,
        *,
        preview=False,
        dimensions=(),
    ):
        before = time.monotonic()
        names = sorted(
            {leaf.connection for leaf in alias_graph.leaves(cfg, alias)}
            & routing.grants(cfg, project)
        )
        if not names or not meter:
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
        aux = [model for model in (decision, alias.evaluator) if model]
        sources = sorted(set(names) | {model.connection for model in aux})
        catalogs = dict(
            zip(
                sources,
                await asyncio.gather(*(lookup(n) for n in sources)),
                strict=True,
            )
        )
        for model in aux:
            if model.model not in (catalogs[model.connection] or ()):
                if preview:
                    raise HTTPException(400, "auxiliary_model_unavailable")
                raise HTTPException(
                    503,
                    "evaluator_unavailable"
                    if model is alias.evaluator
                    else "decision_model_unavailable",
                )
        accounts = (
            {a.name: a for a in pool.accounts if a.name in names}
            if pool and cfg.accounts
            else {}
        )
        run.phase("discovery", before)

        async def current_details():
            start = time.monotonic()
            await asyncio.gather(*(a.refresh() for a in accounts.values()))
            details = await snapshots.get(
                meter,
                sources if alias.max_cost_usd is not None or meter.enforced else names,
                routing.reports(pool) if accounts else {},
            )
            run.phase("metadata", start)
            return details

        details = await current_details()
        rules = await budgets.restrictions(meter) if meter.enforced else []
        denials = []

        def remaining(include_decision):
            alias = run.alias
            if alias.max_cost_usd is None and not rules:
                return alias, []
            additional = []
            if include_decision and decision:
                _, payload = intent.prepare(cfg, decision, prompt)
                additional.append((decision, payload))
            if reviewer := alias.evaluator:
                # The answer length is unknown. Check the minimum review envelope
                # here, then quote the full request again before dispatch.
                payload = intent.review(reviewer, run.messages, {"choices": []})
                additional.append((reviewer, payload))
            costs = [
                (
                    registered.get(aux.connection),
                    aux.model,
                    quote_for(
                        aux.connection,
                        aux.model,
                        {**payload, "model": aux.model},
                        project,
                        details,
                        decision="questions" in payload,
                    )[0],
                    "classifier" if aux is decision else "evaluator",
                )
                for aux, payload in additional
            ]
            if alias.max_cost_usd is None:
                return alias, costs
            budget = alias.max_cost_usd - run.cost()
            for _, _, quote, _ in costs:
                if quote is None:
                    raise HTTPException(400, "auxiliary_cost_unavailable_or_exceeded")
                budget -= float(quote)
            if budget < 0:
                raise HTTPException(400, "auxiliary_cost_unavailable_or_exceeded")
            return alias.model_copy(update={"max_cost_usd": budget}), costs

        cooling = {}

        async def ranked(assessment=None):
            nonlocal cooling
            # Take snapshots on the loop before scoring. Admission still
            # rechecks the winning connection after the asynchronous work.
            active = {
                name: accounts[name].active
                if name in accounts
                else admission.providers[name]
                for name in names
            }
            limits = {name: a.limits for name, a in accounts.items()}
            cooling = {} if run.batch else circuits.cooling(cfg, details)
            rank_start = time.monotonic()
            denials.clear()
            result = await compute(score, assessment, active, limits, cooling)
            run.phase("ranking", rank_start)
            return result

        def score(assessment, active, limits, cooling):
            alias, additional = remaining(assessment is None)

            def blocked(name, model, options, effective):
                if run.batch and (
                    not batch_supported(name, model, options)
                    or effective.evaluator
                    or effective.decision
                ):
                    return "Batch unsupported"
                caps = support_for(name, model).for_request(options)
                unsupported = caps.unsupported(
                    options,
                    bool(
                        (policy and policy.budget)
                        or effective.max_total_tokens
                        or effective.max_tokens_per_call
                    ),
                    max_tokens=project.max_tokens,
                    dimensions=dimensions,
                )
                if (name, model) in run.failed_targets:
                    return "Already failed"
                if unsupported == "unsupported_reasoning_effort":
                    return "Unsupported reasoning effort"
                if "image" in options.get("modalities", ()) and (
                    policies.requires_text(effective) or run.entry_schemas
                ):
                    return "image_requires_unstructured_alias"
                if caps.video_only and (
                    policies.requires_text(effective)
                    or (effective.validate_output and run.entry_schemas)
                ):
                    return "unsupported_video_request"
                if unsupported in content_files.FILE_ERRORS:
                    return unsupported
                if (name, model) in cooling or (name, "") in cooling:
                    return "Connection cooling down"
                if name in cfg.accounts:
                    if not limits.get(name):
                        return "Subscription unavailable"
                    if limits[name].exhausted:
                        return "Quota exhausted"
                else:
                    if active[name] >= cfg.providers[name].concurrency:
                        return "Connection busy"
                    if unsupported:
                        return "Unsupported request"
                    if caps.protocol == "responses":
                        try:
                            grok_responses.translate(
                                {
                                    **options,
                                    "model": model,
                                    "max_tokens": project.max_tokens,
                                },
                                "max_tokens",
                            )
                        except (TypeError, KeyError, AttributeError, ValueError):
                            return "Unsupported request"
                return None

            def financial(c, quote, issue):
                reason = ledger.check_rules(
                    rules,
                    meter,
                    registered.get(c.connection),
                    c.model,
                    run.report["requested"],
                    c.alias_path,
                    quote,
                    issue,
                    additional=additional,
                )
                if reason:
                    denials.append(reason)
                    return reason.detail
                return None

            return routing.rank(
                alias,
                cfg,
                catalogs,
                details,
                data,
                run.input_tokens,
                data.get(
                    "max_tokens", data.get("max_completion_tokens", project.max_tokens)
                ),
                assessment=assessment,
                search_provider=run.search_provider,
                capabilities=blocked,
                registered=registered,
                protocol_for=lambda n, m, d: (
                    "openai_batch"
                    if run.batch
                    else support_for(n, m).for_request(d).protocol
                ),
                financial=financial,
                next_step=run.next_step,
                attempted=run.attempted,
                project=project,
                alias_name=run.report["requested"],
                capacity=lambda name: active.get(name, 0),
                policy=policy,
                disabled=disabled,
            )

        rows = await ranked()
        if preview and rows and rows[0].status == "selected":
            # Preflight checks eligibility without classifying or taking a turn.
            return rows
        if alias.decision and rows and rows[0].status == "selected":
            first_decision = run.assessment is None
            result = await run.assess(decision_cache, assess, cfg, prompt)
            if error := run.budget_error(calls_needed=run.answer_calls):
                raise HTTPException(429, error)
            if first_decision:
                # The classifier or another request sharing its cache miss may
                # have used the last quota while the answer was being ranked.
                details = await current_details()
                if meter.enforced:
                    rules = await budgets.restrictions(meter)
            rows = await ranked(result)
        if rows and rows[0].status == "selected":
            c = await affinity.select(run, rows)
            if c is None:
                await alias_graph.rotate(
                    meter.engine,
                    meter.owner,
                    run.report["requested"],
                    alias,
                    cfg,
                    rows,
                )
                c = rows[0]
            run.skip_reason = None
            if not run.attempted and any(c.positions) and not run.pinned:
                for other in rows:
                    if other.status == "excluded" and other.positions < c.positions:
                        cause = {
                            "Connection cooling down": "circuit_open",
                            "Connection busy": "provider_busy",
                            "Quota exhausted": "quota_exhausted",
                            "Subscription unavailable": "codex_unavailable",
                            "Model unavailable": "model_unavailable",
                        }.get(other.reason)
                        if cause:
                            run.skip_reason = cause
                            break
            run.answer_info = (
                details.get(c.connection, {}).get("insights", {}).get(c.model, {})
            )
            return c
        if denials:
            raise budget_error(denials)
        if not run.attempted and names and all(catalogs.get(n) is None for n in names):
            raise HTTPException(503, "model_catalog_unavailable")
        if not run.attempted and any(
            c.reason == "Connection cooling down" for c in rows
        ):
            delay = min(
                cooling.get((c.connection, c.model)) or cooling[(c.connection, "")]
                for c in rows
                if c.reason == "Connection cooling down"
            )
            raise HTTPException(
                503, "provider_cooling_down", headers={"Retry-After": str(delay)}
            )
        if not run.attempted and any(c.reason == "Connection busy" for c in rows):
            raise HTTPException(429, "provider_busy")
        blocked_quota = [
            c
            for c in rows
            if c.reason in {"Quota exhausted", "Quota below reserve or unknown"}
        ]
        if not run.attempted and blocked_quota:
            delay = min(
                routing.quota_retry_after(
                    details[c.connection].get("quota"),
                    c.model,
                    alias.quota_reserve_pct,
                    accounts[c.connection].limits.reset
                    if c.connection in accounts and accounts[c.connection].limits
                    else None,
                )
                for c in blocked_quota
            )
            raise HTTPException(
                429, "quota_unavailable", headers={"Retry-After": str(delay)}
            )
        if not run.attempted and any(
            c.reason == "Unsupported reasoning effort" for c in rows
        ):
            raise HTTPException(400, "unsupported_reasoning_effort")
        if not run.attempted:
            for candidate in rows:
                if candidate.reason == "unsupported_validation_schema":
                    raise HTTPException(400, candidate.reason)
                if candidate.reason in content_files.FILE_ERRORS:
                    status = 403 if candidate.reason.endswith("_disabled") else 400
                    raise HTTPException(status, candidate.reason)
        return None

    discovery.install(api, cfg, disabled, selection, discover, support_for, snapshots)

    @api.get("/v1/traces")
    async def traces(request: Request):
        meter = request.scope.get("token_meter")
        if not meter:
            return failure(401, "invalid_api_key")
        try:
            rows = await journal.history(meter)
        except HTTPException as exc:
            return rejection(exc)
        return await json_response(
            {"data": rows, "quality": execution.quality_history(rows)},
            headers={"Cache-Control": "no-store"},
        )

    @api.post("/v1/feedback")
    async def feedback(request: Request):
        meter = request.scope.get("token_meter")
        if not meter:
            return failure(401, "invalid_api_key")
        try:
            raw = bytearray()
            async with asyncio.timeout(10):
                async for part in request.stream():
                    raw.extend(part)
                    if len(raw) > 4096:
                        return failure(413, "request_too_large")
            body = execution.Feedback.model_validate_json(bytes(raw))
        except (ValueError, TimeoutError):
            return failure(400, "invalid_feedback")
        try:
            await journal.history(meter, feedback=body)
            if not body.accepted and (cache := request.scope.get("cache_service")):
                await cache.reject(body.trace_id)
        except HTTPException as exc:
            return failure(exc.status_code, exc.detail)
        return JSONResponse({"recorded": True}, headers={"Cache-Control": "no-store"})

    @api.post("/v1/chat/completions", max_body_size=content_files.WIRE_LIMIT)
    async def complete(request: Request):
        return await inference(request, decision=False)

    @api.post("/v1/chat/completions/validate", max_body_size=content_files.WIRE_LIMIT)
    async def validate_request(request: Request):
        return await inference(request, decision=False, preview=True)

    @api.post("/v1/systemone")
    async def systemone(request: Request):
        return await inference(request, decision=True)

    async def inference(request, *, decision, preview=False):
        if "x-ai-processing" in request.headers:
            return failure(400, "processing_requires_job")
        name = request.scope.get("router_project")
        if name is None:
            return failure(401, "invalid_api_key")
        project = cfg.projects[name]
        policy = request.scope.get("token_policy")
        if policy:
            project = policy.narrow(project, cfg.accounts)
        if (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            return failure(415, "expected_json")
        now = time.monotonic()
        admission = request.scope.get("admission", local_admission)
        recent = (admission.previews if preview else admission.calls)[name]
        while recent and recent[0] <= now - 60:
            recent.popleft()
        nested = request.scope.get("parent_execution") is not None
        if not nested and (
            len(recent) >= project.requests_per_minute
            or admission.projects[name] >= project.concurrency
        ):
            return failure(
                429,
                "project_limit",
                max(1, int(recent[0] + 61 - now))
                if len(recent) >= project.requests_per_minute
                else 1,
            )
        if not nested:
            recent.append(now)
        async with AsyncExitStack() as stack:
            if not nested:
                admission.reserve(stack, admission.projects, name)
            try:
                data = await payload(request, decision)
            except OverflowError:
                return failure(413, "request_too_large")
            except content_files.FileProblem as exc:
                return failure(400, str(exc))
            except (TypeError, ValueError, RecursionError, TimeoutError):
                return failure(400, "invalid_request")
            routed = not decision and is_alias(
                cfg, data["model"], request.headers, data
            )
            if (
                policy
                and policy.aliases is not None
                and not nested
                and (not routed or decision or not policy.allows_alias(data["model"]))
            ):
                return failure(403, "alias_required")
            request.scope["execution_start"] = now
            cfg_alias = (
                cfg.published(data["model"])
                if not decision and is_alias(cfg, data["model"], request.headers, data)
                else None
            )
            if not (nested or decision or preview):
                try:
                    await cache_runtime.prepare(request, data, cfg_alias)
                except HTTPException as exc:
                    return failure(exc.status_code, exc.detail)
            if data.keys() & policies.LIMIT_FIELDS:
                try:
                    request.scope["limited_alias"] = policies.tighten(cfg_alias, data)
                    cfg_alias = request.scope["limited_alias"]
                except HTTPException as exc:
                    return failure(400, exc.detail)
            budget = cfg_alias.deadline_ms if cfg_alias else None
            if request.scope.get("batch_job") and not budget:
                budget = execution.BATCH_TIMEOUT * 1000
            request.scope["execution_deadline"] = now + (
                (budget or 3600000) / 1000 if not preview else 30
            )
            try:
                response = await execution.watched(
                    request.scope,
                    request.receive,
                    process(
                        request,
                        decision,
                        preview,
                        project,
                        policy,
                        admission,
                        stack,
                        data,
                        cfg_alias,
                    ),
                )
                if isinstance(response, Stream):
                    # Transfer cleanup only after watched has accepted the result.
                    response.stack = stack.pop_all()
                return response
            except TimeoutError:
                response = failure(504, "alias_deadline_exceeded")
            except HTTPException as exc:
                response = rejection(exc)
            except SQLAlchemyError as exc:
                # Set the failure outcome before the exit stack writes a
                # partially completed alias, e.g. after a paid classifier.
                response = await database_unavailable(request, exc)
            if job := request.scope.get("execution"):
                return await job.decorate(response)
            return response

    def cache_destination(choice, data):
        name = choice.connection
        binding = registered.get(name)
        protocol = (
            "codex"
            if name in cfg.accounts
            else support_for(name, choice.model).for_request(data).protocol
        )
        return (binding.connection_id if binding else None, protocol)

    async def reuse_response(run, data, policy, stack, direct=None):
        """Validate just the stored path. A replay never selects or rotates a route."""
        flow = run.reuse
        if not flow:
            return None

        async def validate(route, binding):
            name, model = route.connection, route.model
            if name not in routing.grants(cfg, run.project):
                return None
            candidate = copy.copy(run)
            outgoing = {**data, "model": model}
            if run.alias:
                models = await lookup(name)
                if not models or model not in models:
                    return None
                details = await snapshots.get(run.meter, [name], {})
                rows = await compute(
                    routing.rank,
                    run.alias,
                    cfg,
                    {name: models},
                    details,
                    data,
                    run.input_tokens,
                    run.project.max_tokens,
                    replay=route,
                    policy=policy,
                    disabled=disabled,
                    registered=registered,
                    alias_name=run.report["requested"],
                    project=run.project,
                    search_provider=run.search_provider,
                )
                if not rows or rows[0].status == "excluded":
                    return None
                choice = rows[0]
                try:
                    await compute(
                        candidate.apply_branch, cfg, run.alias, choice, outgoing
                    )
                except HTTPException:
                    return None
                if choice.reasoning_effort:
                    outgoing["reasoning_effort"] = choice.reasoning_effort
                if candidate.buffered:
                    outgoing.pop("stream_options", None)
                    outgoing.pop("stream", None)
            else:
                if not direct or name != direct.connection or model != direct.model:
                    return None
                choice = direct
            effective = flow.policy_for(cfg, choice.alias_path)
            caps = support_for(name, model).for_request(outgoing)
            budget = (policy and policy.budget) or (
                candidate.alias
                and (
                    candidate.alias.max_total_tokens
                    or candidate.alias.max_tokens_per_call
                )
            )
            if (
                not effective.response
                or not cache_keys.text_only(outgoing)
                or denied_feature(
                    outgoing, cfg.features.get(name, default_policy).effective(model)
                )
                or caps.unsupported(
                    outgoing, bool(budget), max_tokens=run.project.max_tokens
                )
            ):
                return None
            expected = await compute(
                cache_keys.binding,
                run,
                flow.key,
                choice,
                cache_destination(choice, outgoing),
                effective,
                outgoing,
            )
            if expected != binding:
                return None
            run.alias = candidate.alias
            run.alias_path, run.alias_limits = (
                candidate.alias_path,
                candidate.alias_limits,
            )
            return choice, effective

        return await flow.lookup(run, data, stack, validate, cfg)

    async def process(
        request, decision, preview, project, policy, admission, stack, data, alias
    ):
        if not decision:
            selected_search = policies.api_search_provider(request.scope, cfg, alias)
            request.scope["api_search_provider"] = selected_search
            if not alias:
                policies.apply_search(data, provider=selected_search)
            request.scope["include_query"] = data.get("include_input", True)
            if searxng.endpoint():
                request.scope["search_query"] = data.get("web_search_options", {}).get(
                    "query"
                ) or searxng.query(data["messages"])
            await content_files.prepare(data, request.scope)
        task_id = data.pop("task_id", None)
        task = data.pop("routing_task", None)
        routed = not decision and is_alias(cfg, data["model"], request.headers, data)
        if "validation_schema" in data and (
            not routed or not isinstance(data["validation_schema"], dict)
        ):
            return failure(400, "invalid_validation_schema")
        schema = data.pop("validation_schema", None)
        if task_id and not routed:
            return failure(400, "task_id_requires_alias")
        if task and not routed:
            return failure(400, "routing_task_requires_intent_alias")
        if not decision:
            fmt = data.get("response_format", {"type": "text"})
            if (
                not isinstance(fmt, dict)
                or fmt.get("type") not in ("text", "json_schema", "json_object")
                or (
                    fmt.get("type") == "json_schema"
                    and policies.generation_schema(fmt) is None
                )
            ):
                return failure(400, "invalid_response_format")
            if "stream_options" in data and (
                not isinstance(data["stream_options"], dict)
                or set(data["stream_options"]) - {"include_usage"}
                or type(data["stream_options"].get("include_usage", False)) is not bool
            ):
                return failure(400, "invalid_stream_options")
            if not data.get("stream"):
                data.pop("stream_options", None)
        if routed:
            if decision or "x-ai-provider" in request.headers or "provider" in data:
                return failure(400, "invalid_or_conflicting_routing_target")
            config = cfg.published(data["model"])
            if not config:
                return failure(404, "alias_not_found")
            if task and not config.decision:
                return failure(400, "routing_task_requires_intent_alias")
            if not intent.permitted(
                config, routing.grants(cfg, project), policy, disabled
            ):
                return failure(403, "decision_model_not_granted")
            limits = [
                data[k] for k in ("max_tokens", "max_completion_tokens") if k in data
            ]
            if len(limits) > 1 or any(
                type(v) is not int or not 0 < v <= project.max_tokens for v in limits
            ):
                return failure(400, "invalid_token_limit")
            run = None
            try:
                effective = request.scope.get("limited_alias", config)

                def prepare():
                    # Compile policy checks, fingerprint and size the input once.
                    # Retries choose new output targets from the same input.
                    policies.apply(
                        effective.for_task(task_id or task),
                        data,
                        project,
                        task=task or task_id,
                        supply_limit=False,
                        search_provider=selected_search,
                    )
                    prepared = execution.Execution(
                        request,
                        effective,
                        data,
                        task,
                        schema,
                        project=project,
                        task_id=task_id,
                    )
                    prepared.input_tokens = routing.input_estimate(data)
                    prepared.report["policy_id"] = execution.policy_id(
                        config, cfg.aliases
                    )
                    return prepared

                run = await compute(prepare)
                await run.assign(data)
                if run.batch and (run.alias.decision or run.alias.evaluator):
                    return failure(400, "batch_unsupported")
                run.plan(decision_cache)
                if preview:
                    rows = await choose(
                        run.alias,
                        project,
                        policy,
                        run.meter,
                        admission,
                        data,
                        None,
                        run,
                        preview=True,
                        dimensions=request.scope.get("image_dimensions", ()),
                    )
                    eligible = sum(c.status != "excluded" for c in rows or ())
                    return discovery.validation(
                        data,
                        schema,
                        eligible,
                        alias=run.alias,
                        classifier=run.classifier_required,
                        variant=run.report.get("variant"),
                    )
                request.scope["execution"] = run
                stack.push_async_callback(run.save)
                response = await reuse_response(run, data, policy, stack)
                if response is None:
                    response = await run_alias(
                        request, project, policy, admission, data, run, stack
                    )
            except HTTPException as exc:
                if preview and exc.status_code in (400, 403, 429, 503):
                    return discovery.validation(
                        data,
                        schema,
                        0,
                        alias=run.alias if run else effective,
                        issue=exc.detail,
                        cost_reason=getattr(exc, "cost_reason", None),
                        reset_at=getattr(exc, "reset_at", None),
                        classifier=getattr(run, "classifier_required", False),
                        variant=run.report.get("variant") if run else None,
                    )
                response = rejection(exc)
                if job := request.scope.get("execution"):
                    return await job.decorate(response)
                return response
            return await run.decorate(response)
        else:
            try:
                target = chat_target(data, request.headers)
            except ValueError:
                return failure(400, "invalid_or_conflicting_routing_target")
            if target is None:
                return failure(400, "provider_or_alias_required")
            model = data["model"]
            before = time.monotonic()
            try:
                aliases = await discover(
                    selection(project, [target], decision), policy, model=model
                )
            except ValueError:
                return failure(404, "provider_not_found")
            finally:
                timeline.mark(request.scope, "discovery", before)
            if aliases is None:
                return failure(503, "model_catalog_unavailable")
            if model not in aliases:
                return failure(404, "model_not_found")
            members = [target]
        if preview:
            if "max_tokens" in data and "max_completion_tokens" in data:
                return failure(400, "conflicting_token_limits")
            limit = data.get(
                "max_tokens", data.get("max_completion_tokens", project.max_tokens)
            )
            if type(limit) is not int or not 0 < limit <= project.max_tokens:
                return failure(400, "invalid_token_limit")
            eligible = 0
            issue = None
            exclusions = []
            denied = await budget_denials(
                request.scope.get("token_meter"),
                members,
                model,
                data,
                target,
                project,
                decision,
            )
            for n in members:
                flags = cfg.features.get(n, default_policy).effective(model)
                caps = support_for(n, model).for_request(data)
                issue = denied_feature(data, flags) or caps.unsupported(
                    data,
                    policy and policy.budget,
                    max_tokens=project.max_tokens,
                    dimensions=request.scope.get("image_dimensions", ()),
                )
                if issue:
                    continue
                try:
                    if n in cfg.accounts:
                        await compute(codex_chat.translate, data, model)
                    elif caps.protocol == "responses":
                        grok_responses.translate(
                            {**data, "max_tokens": limit}, "max_tokens"
                        )
                except (ValueError, TypeError, KeyError, RecursionError):
                    issue = (
                        "unsupported_codex_request"
                        if n in cfg.accounts
                        else "unsupported_openai_search_request"
                        if caps.responses_search
                        else "unsupported_grok_request"
                    )
                    continue
                if n in denied:
                    exclusions.append(denied[n])
                    continue
                eligible += 1
            rejection_detail = (
                budget_error(exclusions) if not eligible and exclusions else None
            )
            return discovery.validation(
                data,
                None,
                eligible,
                issue=rejection_detail.detail
                if rejection_detail
                else None
                if eligible
                else issue,
                cost_reason=getattr(rejection_detail, "cost_reason", None),
                reset_at=getattr(rejection_detail, "reset_at", None),
            )
        run = None
        if request.scope.get("token_meter") and not request.scope.get(
            "parent_execution"
        ):
            try:
                run = execution.Execution(
                    request,
                    None,
                    {**data, "model": qualified_model(target, model)},
                    None,
                    None,
                    project=project,
                )
            except HTTPException as exc:
                return failure(exc.status_code, exc.detail)
            choice = routing.Candidate(
                model=model,
                connection=target,
                target=target,
                reasoning_effort=data.get("reasoning_effort"),
            )
            request.scope["execution"] = run
            stack.push_async_callback(run.save)
            if run.reuse:
                response = await reuse_response(run, data, policy, stack, choice)
                if response is not None:
                    return await run.decorate(response)
            run.attempt(choice, run.meter)
            if run.reuse:
                await run.reuse.selected(
                    cfg, choice, data, cache_destination(choice, data)
                )
        response = await execute(
            request,
            project,
            policy,
            admission,
            data,
            target,
            stack,
            decision=decision,
            run=run,
        )
        if run:
            run.report["attempts"][-1]["status"] = response.status_code
            return await run.decorate(response)
        return response

    async def run_alias(request, project, policy, admission, data, run, stack):
        root = run.alias
        run.alias_limits = {data["model"]: root.concurrency} if root.concurrency else {}
        validation_attempts = 0
        last_failure = None
        # Allow a bounded number of admission races independently of the
        # dispatch ceiling. Every retry still passes the normal grant and budget checks.
        for index in range(14):
            if sum(bool(a.get("dispatched")) for a in run.report["attempts"]) >= 7:
                break
            alias = run.alias = root
            execution.select_deadline(request.scope, root)
            if error := run.budget_error(calls_needed=run.answer_calls):
                return last_failure or failure(429, error)
            if error := run.search_budget_error(data):
                return failure(429, error)
            meter = request.scope["new_meter"]() if index else run.meter
            choice = await choose(
                alias,
                project,
                policy,
                meter,
                admission,
                data,
                request.scope["assess"],
                run,
                dimensions=request.scope.get("image_dimensions", ()),
            )
            if choice is None:
                if last_failure is not None:
                    return last_failure
                if index:
                    break
                return failure(503, "no_eligible_model")
            outgoing = {**data, "model": choice.model}
            await compute(run.apply_branch, cfg, root, choice, outgoing)
            alias = run.alias
            execution.select_deadline(request.scope, alias)
            if error := run.budget_error(calls_needed=run.answer_calls):
                return failure(429, error)
            if (
                alias.max_cost_usd is not None
                and run.cost() + choice.metrics.get("cost", 0) > alias.max_cost_usd
            ):
                return failure(429, "alias_cost_limit")
            if error := run.search_budget_error(outgoing):
                return failure(429, error)
            affinity.record(run, choice, root, cfg, alias)
            run.attempt(choice, meter)
            attempt = run.report["attempts"][-1]
            args = (
                request,
                project,
                policy,
                admission,
                outgoing,
                choice.connection,
            )
            if choice.reasoning_effort:
                outgoing["reasoning_effort"] = choice.reasoning_effort
            if run.buffered:
                outgoing.pop("stream_options", None)
                outgoing.pop("stream", None)
            if run.reuse:
                await run.reuse.selected(
                    cfg, choice, outgoing, cache_destination(choice, outgoing)
                )
            async with AsyncExitStack() as attempt_stack:
                response = await execute(*args, attempt_stack, run=run)
                if (
                    isinstance(response, Stream)
                    and choice.connection not in cfg.accounts
                ) and not await response.prime(meter):
                    status = meter.observation.status
                    response = failure(
                        status if status in (400, 422, 429, 504) else 502,
                        "provider_timeout" if status == 504 else "upstream_error",
                    )
                attempt["status"] = response.status_code
                if response.status_code != 200:
                    code = (await unpack(response))["error"]["code"]
                    attempt.update(success=False, error=code)
                    if failover.retry(alias, meter, code, run.failover_count):
                        if meter.observation.dispatched is not None:
                            run.failover_count += 1
                        attempt["retry_reason"] = meter.observation.failure or code
                        run.failed_targets.add((choice.connection, choice.model))
                        last_failure = response
                        continue
                    return response
                if last_failure is not None:
                    console.recovered()
                last_failure = None
                if not run.buffered:
                    # Settle after public delivery, including streamed chunks.
                    stack.push_async_callback(attempt_stack.pop_all().aclose)
                    return response
                result = await unpack(response)
                run.record_usage(meter)
                if violation := run.budget_error():
                    meter.observation.success = False
                    return failure(429, violation)
                check_start = time.monotonic()
                error = (
                    await compute(
                        execution.invalid,
                        result,
                        run.schemas,
                        alias.require_search,
                        run.json_object,
                        alias.checks,
                        run.messages,
                    )
                    if run.verify
                    else None
                )
                run.phase("validation", check_start)
                if run.verify:
                    attempt["validation"] = error or "passed"
                    if run.schemas or run.json_object:
                        meter.observation.structured = True
                        if error == "validation_limit":
                            # Avoid a second pass that would only check generation.
                            meter.observation.content = None
                        if not error or error in {
                            "schema_mismatch",
                            "invalid_json_object",
                            "check_failed",
                            "search_missing",
                        }:
                            meter.observation.valid = error not in {
                                "schema_mismatch",
                                "invalid_json_object",
                            }
                if error:
                    meter.observation.success = False
                elif not alias.evaluator and not data.get("stream"):
                    # The last check has passed. Settle the accepted answer, usage
                    # and project lease together, as for an unbuffered response.
                    run.status = response.status_code
            # Release the answer slot and settle token usage before the independent
            # evaluator starts. Evaluators can only veto, never choose a provider.
            if not error and alias.evaluator:
                if violation := run.budget_error(calls_needed=1):
                    return failure(429, violation)
                start = time.monotonic()
                try:
                    approved = await request.scope["review"](
                        alias.evaluator, run.messages, result, run
                    )
                finally:
                    run.phase("evaluation", start)
                if violation := run.budget_error():
                    return failure(429, violation)
                if not approved:
                    error = "evaluation_failed"
                    attempt.update(success=False, validation=error)
            if not error:
                if data.get("stream"):
                    include = data.get("stream_options") == {"include_usage": True}
                    return Stream(execution.buffered(result, include), stack)
                return response
            validation_attempts += 1
            if choice.step is not None:
                run.next_step = choice.step + 1
            console.annotate(validation=error)
            if validation_attempts >= alias.max_attempts:
                break
            if error in {"refused", "validation_limit"} or (
                alias.escalate_on is not None and error not in alias.escalate_on
            ):
                break
        return last_failure or failure(502, "output_validation_failed")

    async def execute(
        request,
        project,
        policy,
        admission,
        data,
        member,
        stack,
        *,
        decision=False,
        run=None,
    ):
        model = data["model"]
        routed = bool(run and run.alias)
        if request.scope.get("batch_job") and (
            not run
            or not run.batch
            or decision
            or not batch_supported(member, model, data)
        ):
            return failure(400, "batch_unsupported")
        # A chat or Codex turn can emit an image even in Automatic mode.
        # Keep vision-to-text working, but enforce output policy on delivery.
        implicit_images = (
            image_inputs.requested({**data, "modalities": ["image"]})
            if not decision and "image" not in data.get("modalities", ())
            else {}
        )
        image_blocks = {}
        flags = cfg.features.get(member, default_policy).effective(model)
        if denied := denied_feature(data, flags):
            return failure(403, denied)
        if unsupported := support_for(member, model).unsupported(
            data,
            policy and policy.budget,
            max_tokens=project.max_tokens,
            dimensions=request.scope.get("image_dimensions", ()),
        ):
            return failure(400, unsupported)
        for feature, used in implicit_images.items():
            if used and (
                not flags[feature] or routed and not getattr(run.alias, feature)
            ):
                image_blocks[member] = feature + "_disabled"
                break
        meter = run.meter if run else request.scope.get("token_meter")
        pin = member
        if member in cfg.accounts:
            source_name = "codex"
        else:
            if admission.providers[member] >= cfg.providers[member].concurrency:
                return failure(429, "provider_busy")
            admission.reserve(stack, admission.providers, member)
            source_name = member
        call = ProviderCall(
            model,
            meter,
            run,
            stack,
            request.scope.get("delivery"),
            blocked_image=image_blocks.get(source_name),
        )
        # Only translate a copy. Policies, pricing and output measurement must
        # see the original chat fields, even for Responses-based providers.
        original = data
        external_search = searxng.requested(data)
        if external_search and (
            not request.scope.get("search_query")
            or data["messages"][-1]["role"] != "user"
        ):
            return failure(400, "search_query_required")

        async def retrieve():
            # Only reuse evidence from this execution after normal admission.
            if run and run.retrieval is not None:
                suffix, meter.searxng = run.retrieval
                return suffix
            try:
                started = time.monotonic()
                rows = await searxng.search(request.scope["search_query"])
            except searxng.SearchError as exc:
                return failure(502, str(exc))
            if meter:
                meter.searxng = {
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    "sources": [
                        {"title": item["title"], "url": item["url"]} for item in rows
                    ],
                    **(
                        {"query": request.scope["search_query"]}
                        if request.scope["include_query"]
                        else {}
                    ),
                }
                meter.operations["searxng"] = "search"
                if run:
                    run.operations += 1
                    run.search_attempts += 1
                if error := await meter.recheck():
                    return failure(401 if error == "invalid_api_key" else 409, error)
            suffix = searxng.prompt(rows)
            if run and meter:
                run.retrieval = (suffix, meter.searxng)
            return suffix

        async def admit():
            nonlocal data, outgoing_headers
            if meter:
                parent = request.scope.get("parent_execution")
                job = parent or run
                role = (
                    request.scope.get("auxiliary_role", "answer")
                    if parent
                    else "answer"
                )
                if source_name != "codex":
                    meter.connection = source_name
                    meter.capacity = cfg.providers[source_name].concurrency
                if job:
                    meter.registry = registered
                    meter.operation = next(
                        (
                            m
                            for m in ("image", "video", "audio")
                            if m in (original.get("modalities") or ())
                        ),
                        None,
                    )
                    if decision:
                        meter.operation = "decision"
                    job.begin_call(meter, role, model)
                    name = meter.connection
                    if name and not job.batch:
                        meter.breaker = circuits.policy(cfg, name)
                        meter.circuit_key = (
                            meter.owner,
                            name,
                            circuits.key(meter.breaker, model),
                        )
                    if role == "answer" and routed:
                        info = job.answer_info
                    elif name in cfg.accounts and cfg.accounts[name].auth == "chatgpt":
                        info = {"subscription": True}
                    else:
                        details = await snapshots.get(
                            meter, [name], {}, prices_only=True
                        )
                        info = details[name].get("insights", {}).get(model, {})
                    priced = original
                    if source_name != "codex" and not decision:
                        data, outgoing_headers, priced = await prompt_cache.prepare(
                            cfg.providers[name],
                            support.protocol,
                            meter,
                            info,
                            original,
                            data,
                            outgoing_headers,
                        )
                    await ledger.prepare(
                        meter,
                        model,
                        info,
                        priced,
                        "codex"
                        if source_name == "codex"
                        else "openai_batch"
                        if job.batch
                        else support.protocol,
                        project,
                    )
                    if role != "answer" or not routed or priced is not original:
                        quote = meter.pricing.quote(
                            meter.input_bound,
                            meter.output_bound,
                            unbounded=meter.unbounded,
                        )
                        meter.call["estimated_usd"] = (
                            float(quote) if quote is not None else None
                        )
                        if job.alias and job.alias.max_cost_usd is not None:
                            estimate = meter.call.get("estimated_usd")
                            if (
                                estimate is None
                                or estimate + job.cost() > job.alias.max_cost_usd
                            ):
                                return failure(
                                    400, "auxiliary_cost_unavailable_or_exceeded"
                                )
                error = await meter.admit(continuation=bool(job and job.registered))
                if error:
                    if error in {"cost_unbounded", "cost_budget_exhausted"}:
                        return rejection(meter.cost_denial)
                    code = {
                        "invalid_api_key": 401,
                        "workspace_changed": 409,
                        "duplicate_request": 409,
                        "execution_expired": 409,
                        "provider_cooling_down": 503,
                    }.get(error, 429)
                    return failure(
                        code,
                        error,
                        meter.retry_after if code in (429, 503) else None,
                    )
                meter.include_search_query = request.scope.get("include_query", True)
                meter.routed = routed or parent is not None
                meter.observation.model = model
                meter.observation.structured = isinstance(
                    original.get("response_format"), dict
                ) and original["response_format"].get("type") in (
                    "json_object",
                    "json_schema",
                )
                if (
                    meter.observation.structured
                    and original["response_format"]["type"] == "json_schema"
                ):
                    spec = original["response_format"].get("json_schema")
                    meter.observation.schema = (
                        spec.get("schema", False) if isinstance(spec, dict) else False
                    )
                stack.push_async_callback(meter.close)
            return None

        if run and not routed:
            run.report["attempts"][-1]["subscription"] = (
                source_name == "codex" and cfg.accounts[member].auth == "chatgpt"
            )
        if source_name == "codex":
            try:
                thread, turn = await compute(codex_chat.translate, data, model)
            except (TypeError, ValueError, RecursionError):
                return failure(400, "unsupported_codex_request")
            if meter:
                try:
                    selected = await pool.acquire(pin, model)
                except ModelMissing:
                    return failure(503, "codex_model_not_listed")
                if selected is None:
                    return failure(503, "codex_unavailable")

                def release_account():
                    selected.active -= 1

                stack.callback(release_account)
                meter.selected_account = selected
                meter.connection = selected.name
            if rejected := await admit():
                return rejected
            if external_search:
                suffix = await retrieve()
                if not isinstance(suffix, str):
                    return suffix
                data = searxng.augment(data, suffix)
                thread, turn = await compute(codex_chat.translate, data, model)
            return await call.codex(data, pool, pin, thread, turn, image_blocks)
        url, headers, tls, token_field = bindings[source_name]
        data = dict(original)
        if "max_tokens" in data and "max_completion_tokens" in data:
            return failure(400, "conflicting_token_limits")
        limit = (
            "max_completion_tokens" if "max_completion_tokens" in data else "max_tokens"
        )
        budget = data.pop(limit, project.max_tokens)
        if not decision:
            data[token_field] = budget
        if type(budget) is not int or not 0 < budget <= project.max_tokens:
            return failure(400, "invalid_token_limit")
        support = support_for(source_name, model).for_request(original)
        if support.pcm_audio and "audio" in data:
            # OpenRouter accepts only streamed PCM16. The caller still receives a complete WAV.
            data.update(
                stream=True,
                stream_options={"include_usage": True},
                audio={**data["audio"], "format": "pcm16"},
            )
        if support.protocol == "openrouter_images":
            url, data = await compute(openrouter_images.translate, original, support)
        elif support.image_only:
            url, data = await compute(
                openai_images.translate,
                original,
                budget,
                responses=support.protocol == "openai_responses_image",
                opaque=bool(call.delivery and call.delivery.opaque),
            )
        elif "image" in data.get("modalities", ()):
            data = image_inputs.chat_request(data)
        responses = support.protocol == "responses"
        include_usage = data.get("stream_options") == {"include_usage": True}
        if responses:
            url = cfg.providers[source_name].base_url.rstrip("/") + "/responses"
            try:
                translated = grok_responses.translate(data, token_field)
            except (TypeError, KeyError, AttributeError, ValueError):
                return failure(
                    400,
                    "unsupported_openai_search_request"
                    if support.responses_search
                    else "unsupported_grok_request",
                )
        # Credential refresh can wait on both the identity provider and database.
        # Revalidate all grants after it, immediately before the actual request.
        try:
            outgoing_headers = await resolve_headers(headers)
        except (ValueError, httpx.HTTPError):
            return failure(503, "provider_credentials_unavailable")
        if rejected := await admit():
            return rejected
        if external_search:
            suffix = await retrieve()
            if not isinstance(suffix, str):
                return suffix
            data = searxng.augment(data, suffix)
            if responses:
                data = grok_responses.translate(data, token_field)
        elif responses:
            data = translated
        hide_usage = False
        if (
            not responses
            and meter
            and data.get("stream")
            and (policy.budget or support.usage is True)
        ):
            hide_usage = data.get("stream_options") != {"include_usage": True}
            data["stream_options"] = {"include_usage": True}
        try:
            # Request-scoped clients never share cookies or credentials.
            sockets = request.scope.get("connections")
            if sockets and meter and transport is None:
                outbound = sockets.borrow(
                    stack,
                    (meter.owner, meter.revision, meter.project, source_name),
                    cfg.providers[source_name],
                    tls,
                )
            else:
                outbound = provider_transport(
                    cfg.providers[source_name], tls, transport
                )
            response = await call.http(
                data,
                url=url,
                headers=outgoing_headers,
                transport=outbound,
                tls=tls,
                decision=decision,
                responses=responses,
                video=support.protocol if support.video_only else None,
                image=support.protocol if support.image_only else None,
                openai=cfg.providers[source_name].openai_api,
                include_usage=include_usage,
                hide_usage=hide_usage,
            )
            if meter and meter.run and meter.role != "answer":
                # Auxiliary calls also need the router's status before settlement.
                meter.call["status"] = response.status_code
            return response
        except (httpx.HTTPError, OSError, ValueError):
            return failure(503, "provider_unavailable")

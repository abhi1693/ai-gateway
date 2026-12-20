"""Chat and decision routing. Discover exact model IDs within project-authorized providers."""

import asyncio
import time
from collections import Counter, defaultdict, deque
from contextlib import AsyncExitStack

import codex_chat
import console
import content_files
import discovery
import execution
import grok_responses
import httpx
import image_inputs
import intent
import jobs
import journal
import openai_images
import openrouter_images
import policies
import routing
import timeline
from async_work import compute, json_response, unpack
from chat_output import Stream
from chat_protocol import (
    chat_target,
    denied_feature,
    failure,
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
        self.errors = Counter()
        self.until = {}
        self.providers = Counter()
        self.websockets = asyncio.Semaphore(64)

    def backoff(self, name):
        remaining = self.until.get(name, 0) - time.monotonic()
        if remaining > 0:
            return int(remaining) + 1
        self.until.pop(name, None)
        return 0

    def refund_job(self, name, started):
        # An internal capacity retry is still the same project request. The
        # original entry may have aged out while we were discovering models.
        window = self.calls[name]
        if window and window[0] <= started:
            window.remove(started)

    def observe(self, name, meter):
        if meter.observation.dispatched is None:
            return
        if meter.observation.success:
            self.errors.pop(name, None)
            self.until.pop(name, None)
        elif meter.observation.status >= 500:
            self.errors[name] += 1
            if self.errors[name] >= 3:
                self.errors.pop(name, None)
                self.until[name] = time.monotonic() + 30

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

    cursors = {}
    default_policy = FeaturePolicy()

    def selection(project, targets, decision):
        # Intersect grants and pins before exposing pool names or looking up catalogs.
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
            routes = {}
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
                    routes.setdefault(name, {}).setdefault(selected[source], []).append(
                        source
                    )
            return routes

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
        return capabilities[name].get(model, Capabilities())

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
                rules, meter, registered.get(name), model, None, target, bound, issue
            ):
                denied[name] = reason
        return denied

    async def choose(
        route,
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
            {n for n, _ in route.targets(cfg.pools)} & routing.grants(cfg, project)
        )
        if not names or not meter:
            return None
        decision = (
            route.decision if run.classifier_required and not run.assessment else None
        )
        prompt = run.task or next(
            (m["content"] for m in reversed(run.messages) if m["role"] == "user"),
            None,
        )
        if decision and (not prompt or not prompt.strip()):
            raise HTTPException(400, "decision_prompt_required")
        aux = [model for model in (decision, route.evaluator) if model]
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
                    if model is route.evaluator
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
                sources if route.max_cost_usd is not None or meter.enforced else names,
                routing.reports(pool) if accounts else {},
            )
            run.phase("metadata", start)
            return details

        details = await current_details()
        rules = await budgets.restrictions(meter) if meter.enforced else []
        denials = []

        def remaining(include_decision):
            route = run.route
            if route.max_cost_usd is None and not rules:
                return route, []
            additional = []
            if include_decision and decision:
                _, payload = intent.prepare(cfg, decision, prompt)
                additional.append((decision, payload))
            if reviewer := route.evaluator:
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
            if route.max_cost_usd is None:
                return route, costs
            budget = route.max_cost_usd - run.cost()
            for _, _, quote, _ in costs:
                if quote is None:
                    raise HTTPException(400, "auxiliary_cost_unavailable_or_exceeded")
                budget -= float(quote)
            if budget < 0:
                raise HTTPException(400, "auxiliary_cost_unavailable_or_exceeded")
            return route.model_copy(update={"max_cost_usd": budget}), costs

        async def ranked(assessment=None):
            # Take snapshots on the loop before scoring. Admission still
            # rechecks the winning connection after the asynchronous work.
            active = {
                name: accounts[name].active
                if name in accounts
                else admission.providers[name]
                for name in names
            }
            limits = {name: a.limits for name, a in accounts.items()}
            cooling = {name for name in names if admission.backoff(name)}
            rank_start = time.monotonic()
            denials.clear()
            result = await compute(score, assessment, active, limits, cooling)
            run.phase("ranking", rank_start)
            return result

        def score(assessment, active, limits, cooling):
            route, additional = remaining(assessment is None)

            def blocked(name, model, options):
                if model in run.attempted and not route.steps:
                    return "Already attempted"
                caps = support_for(name, model).for_request(options)
                unsupported = caps.unsupported(
                    options,
                    policy
                    and (
                        policy.budget
                        or route.max_total_tokens
                        or route.max_tokens_per_call
                    ),
                    max_tokens=project.max_tokens,
                    dimensions=dimensions,
                )
                if unsupported == "unsupported_reasoning_effort":
                    return "Unsupported reasoning effort"
                if "image" in options.get("modalities", ()) and (
                    policies.requires_text(route) or run.schemas
                ):
                    return "image_requires_unstructured_route"
                if caps.video_only and (
                    route.evaluator
                    or route.checks
                    or (route.validate_output and run.schemas)
                ):
                    return "unsupported_video_request"
                if unsupported in content_files.FILE_ERRORS:
                    return unsupported
                if name in cfg.accounts:
                    if not limits.get(name):
                        return "Subscription unavailable"
                    if limits[name].exhausted:
                        return "Quota exhausted"
                else:
                    if name in cooling:
                        return "Connection cooling down"
                    if active[name] >= cfg.providers[name].concurrency:
                        return "Connection busy"
                    if unsupported:
                        return "Unsupported request"
                    if caps.protocol == "responses":
                        try:
                            grok_responses.translate(
                                {
                                    **data,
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
                    c.target,
                    quote,
                    issue,
                    additional=additional,
                )
                if reason:
                    denials.append(reason)
                    return reason.detail
                return None

            return routing.rank(
                route,
                cfg,
                catalogs,
                details,
                data,
                run.input_tokens,
                data.get(
                    "max_tokens", data.get("max_completion_tokens", project.max_tokens)
                ),
                live=True,
                assessment=assessment,
                capabilities=blocked,
                registered=registered,
                protocol_for=lambda n, m, d: support_for(n, m).for_request(d).protocol,
                financial=financial,
                next_step=run.next_step,
                capacity=lambda name: active.get(name, 0),
                policy=policy,
                disabled=disabled,
            )

        rows = await ranked()
        if preview and rows and rows[0].status == "selected":
            return rows
        if route.decision and rows and rows[0].status == "selected":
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
            c = rows[0]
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
                admission.backoff(c.connection)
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
                    route.quota_reserve_pct,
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
        nested = request.scope.get("nested_decision", False)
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
            routed = data["model"].startswith("route/")
            if (
                policy
                and policy.routes is not None
                and not request.scope.get("intent_decision")
                and (
                    not routed or decision or not policy.allows_route(data["model"][6:])
                )
            ):
                return failure(403, "route_required")
            request.scope["execution_start"] = now
            cfg_route = (
                cfg.routes.get(data["model"][6:])
                if data["model"].startswith("route/")
                else None
            )
            if data.keys() & policies.LIMIT_FIELDS:
                try:
                    request.scope["limited_route"] = policies.tighten(cfg_route, data)
                    cfg_route = request.scope["limited_route"]
                except HTTPException as exc:
                    return failure(400, exc.detail)
            budget = cfg_route.deadline_ms if cfg_route and not preview else None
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
                    ),
                )
                if isinstance(response, Stream):
                    # Transfer cleanup only after watched has accepted the result.
                    response.stack = stack.pop_all()
                return response
            except TimeoutError:
                response = failure(504, "route_deadline_exceeded")
            except HTTPException as exc:
                response = rejection(exc)
            except SQLAlchemyError as exc:
                # Set the failure outcome before the exit stack writes a
                # partially completed route, e.g. after a paid classifier.
                response = await database_unavailable(request, exc)
            if job := request.scope.get("execution"):
                return await job.decorate(response)
            return response

    async def process(
        request, decision, preview, project, policy, admission, stack, data
    ):
        if not decision:
            await content_files.prepare(data, request.scope)
        task_id = data.pop("task_id", None)
        task = data.pop("routing_task", None)
        routed = data["model"].startswith("route/")
        if "validation_schema" in data and (
            not routed or not isinstance(data["validation_schema"], dict)
        ):
            return failure(400, "invalid_validation_schema")
        schema = data.pop("validation_schema", None)
        if task_id and not routed:
            return failure(400, "task_id_requires_route")
        if task and not routed:
            return failure(400, "routing_task_requires_intent_route")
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
            if (
                decision
                or "x-ai-provider" in request.headers
                or {"provider", "pool"} & data.keys()
            ):
                return failure(400, "invalid_or_conflicting_routing_target")
            config = cfg.routes.get(data["model"][6:])
            if not config:
                return failure(404, "route_not_found")
            if task and not config.decision:
                return failure(400, "routing_task_requires_intent_route")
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
                effective = request.scope.get("limited_route", config)

                def prepare():
                    # Compile policy checks, fingerprint and size the input once.
                    # Retries choose new output targets from the same input.
                    policies.apply(
                        effective.for_task(task_id or task),
                        data,
                        project,
                        task=task or task_id,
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
                    if config is not effective:
                        prepared.report["policy_id"] = execution.policy_id(config)
                    return prepared

                run = await compute(prepare)
                await run.assign(data)
                run.plan(decision_cache)
                if preview:
                    rows = await choose(
                        run.route,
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
                        route=run.route,
                        classifier=run.classifier_required,
                        variant=run.report.get("variant"),
                    )
                request.scope["execution"] = run
                stack.push_async_callback(run.save)
                response = await run_route(
                    request, project, policy, admission, data, run, stack
                )
            except HTTPException as exc:
                if preview and exc.status_code in (400, 403, 429, 503):
                    return discovery.validation(
                        data,
                        schema,
                        0,
                        route=run.route if run else effective,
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
                return failure(400, "provider_or_pool_required")
            model = data["model"]
            before = time.monotonic()
            try:
                routes = await discover(
                    selection(project, [target], decision), policy, model=model
                )
            except ValueError:
                return failure(404, "provider_not_found")
            finally:
                timeline.mark(request.scope, "discovery", before)
            if routes is None:
                return failure(503, "model_catalog_unavailable")
            if model not in routes:
                return failure(404, "model_not_found")
            route = target
            members = routes[model][route]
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
            group = (
                cfg.pool_features.get(route[5:]) if route.startswith("pool/") else None
            )
            exclusions = []
            denied = await budget_denials(
                request.scope.get("token_meter"),
                members,
                model,
                data,
                route,
                project,
                decision,
            )
            for n in members:
                flags = cfg.features.get(n, default_policy).effective(model, group)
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
                    {**data, "model": qualified_model(route, model)},
                    None,
                    None,
                    project=project,
                )
            except HTTPException as exc:
                return failure(exc.status_code, exc.detail)
            run.attempt(
                routing.Candidate(
                    model=model,
                    connection="",
                    target=route,
                    reasoning_effort=data.get("reasoning_effort"),
                ),
                run.meter,
            )
            request.scope["execution"] = run
            stack.push_async_callback(run.save)
        response = await execute(
            request,
            project,
            policy,
            admission,
            data,
            route,
            members,
            stack,
            decision=decision,
            run=run,
        )
        if run:
            run.report["attempts"][-1]["status"] = response.status_code
            return await run.decorate(response)
        return response

    async def run_route(request, project, policy, admission, data, run, stack):
        route = run.route
        for index in range(route.max_attempts):
            if error := run.budget_error(calls_needed=run.answer_calls):
                return failure(429, error)
            if (
                route.max_searches is not None
                and "web_search_options" in data
                and run.search_attempts >= route.max_searches
            ):
                return failure(429, "search_limit")
            if (
                route.max_web_operations is not None
                and "web_search_options" in data
                and run.operations >= route.max_web_operations
            ):
                return failure(429, "web_operation_limit")
            meter = request.scope["new_meter"]() if index else run.meter
            choice = await choose(
                route,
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
                if index:
                    break
                return failure(503, "no_eligible_model")
            run.attempt(choice, meter)
            attempt = run.report["attempts"][-1]
            outgoing = {**data, "model": choice.model}
            args = (
                request,
                project,
                policy,
                admission,
                outgoing,
                choice.target,
                [choice.connection],
            )
            if choice.reasoning_effort:
                outgoing["reasoning_effort"] = choice.reasoning_effort
            if not run.buffered:
                response = await execute(*args, stack, run=run)
                attempt["status"] = response.status_code
                return response
            # Never release partial content or retry a transport/provider failure.
            outgoing.pop("stream_options", None)
            outgoing.pop("stream", None)
            async with AsyncExitStack() as attempt_stack:
                response = await execute(*args, attempt_stack, run=run)
                attempt["status"] = response.status_code
                if response.status_code != 200:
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
                        route.require_search,
                        run.json_object,
                        route.checks,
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
                elif not route.evaluator and not data.get("stream"):
                    # The last check has passed. Settle the accepted answer, usage
                    # and project lease together, as for an unbuffered response.
                    run.status = response.status_code
            # Release the answer slot and settle token usage before the independent
            # evaluator starts. Evaluators can only veto, never choose a provider.
            if not error and route.evaluator:
                if violation := run.budget_error(calls_needed=1):
                    return failure(429, violation)
                start = time.monotonic()
                try:
                    approved = await request.scope["review"](
                        route.evaluator, run.messages, result, run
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
            console.annotate(validation=error)
            if error in {"refused", "validation_limit"} or (
                route.escalate_on is not None and error not in route.escalate_on
            ):
                break
        return failure(502, "output_validation_failed")

    async def execute(
        request,
        project,
        policy,
        admission,
        data,
        route,
        members,
        stack,
        *,
        decision=False,
        run=None,
    ):
        model = data["model"]
        routed = bool(run and run.route)
        pool_flags = (
            cfg.pool_features.get(route.removeprefix("pool/"))
            if route.startswith("pool/")
            else None
        )
        allowed = []
        errors = []
        # A chat or Codex turn can emit an image even in Automatic mode.
        # Keep vision-to-text working, but enforce output policy on delivery.
        implicit_images = (
            image_inputs.requested({**data, "modalities": ["image"]})
            if not decision and "image" not in data.get("modalities", ())
            else {}
        )
        image_blocks = {}
        for member in members:
            flags = cfg.features.get(member, default_policy).effective(
                model, pool_flags
            )
            if denied := denied_feature(data, flags):
                errors.append((403, denied))
            elif unsupported := support_for(member, model).unsupported(
                data,
                policy and policy.budget,
                max_tokens=project.max_tokens,
                dimensions=request.scope.get("image_dimensions", ()),
            ):
                errors.append((400, unsupported))
            else:
                allowed.append(member)
                for feature, used in implicit_images.items():
                    if used and (
                        not flags[feature]
                        or (routed and not getattr(run.route, feature))
                    ):
                        image_blocks[member] = feature + "_disabled"
                        break
        if not allowed:
            return failure(*errors[0])
        meter = run.meter if run else request.scope.get("token_meter")
        if len(allowed) > 1:
            denied = await budget_denials(
                meter, allowed, model, data, route, project, decision
            )
            if denied:
                if len(denied) == len(allowed):
                    return rejection(budget_error(denied.values()))
                allowed = [n for n in allowed if n not in denied]
        if allowed[0] in cfg.accounts:
            pin = allowed[0] if len(allowed) == 1 else frozenset(allowed)
            source_name = "codex"
        else:
            healthy = [n for n in allowed if not admission.backoff(n)]
            if not healthy:
                return failure(
                    503,
                    "provider_cooling_down",
                    min(admission.backoff(n) for n in allowed),
                )
            ready = [
                n
                for n in healthy
                if admission.providers[n] < cfg.providers[n].concurrency
            ]
            if not ready:
                return failure(429, "provider_busy")
            fewest = min(admission.providers[n] for n in ready)
            ready = [n for n in ready if admission.providers[n] == fewest]
            index = cursors.get(route, 0)
            source_name = ready[index % len(ready)]
            cursors[route] = index + 1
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

        async def admit():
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
                    if role == "answer" and routed:
                        info = job.answer_info
                    elif name in cfg.accounts and cfg.accounts[name].auth == "chatgpt":
                        info = {"subscription": True}
                    else:
                        details = await snapshots.get(
                            meter, [name], {}, prices_only=True
                        )
                        info = details[name].get("insights", {}).get(model, {})
                    await ledger.prepare(
                        meter,
                        model,
                        info,
                        original,
                        "codex" if source_name == "codex" else support.protocol,
                        project,
                    )
                    if role != "answer" or not routed:
                        quote = meter.pricing.quote(
                            meter.input_bound,
                            meter.output_bound,
                            unbounded=meter.unbounded,
                        )
                        meter.call["estimated_usd"] = (
                            float(quote) if quote is not None else None
                        )
                        if job.route and job.route.max_cost_usd is not None:
                            estimate = meter.call.get("estimated_usd")
                            if (
                                estimate is None
                                or estimate + job.cost() > job.route.max_cost_usd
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
                    }.get(error, 429)
                    return failure(
                        code,
                        error,
                        meter.retry_after if code == 429 else None,
                    )
                meter.routed = routed or request.scope.get("intent_decision", False)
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
            run.report["attempts"][-1]["subscription"] = source_name == "codex" and all(
                cfg.accounts[n].auth == "chatgpt" for n in allowed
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
                data = grok_responses.translate(data, token_field)
            except (TypeError, KeyError, AttributeError, ValueError):
                return failure(400, "unsupported_grok_request")
        admission.reserve(stack, admission.providers, source_name)
        # Credential refresh can wait on both the identity provider and database.
        # Revalidate all grants after it, immediately before the actual request.
        try:
            outgoing_headers = await resolve_headers(headers)
        except (ValueError, httpx.HTTPError):
            return failure(503, "provider_credentials_unavailable")
        if rejected := await admit():
            return rejected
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
            if meter:
                stack.callback(admission.observe, source_name, meter)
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

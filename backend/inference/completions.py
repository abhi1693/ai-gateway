"""Chat and decision routing. Discover exact model IDs within project-authorized providers."""

import asyncio
import copy
import time
from collections import Counter, defaultdict, deque
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from contextlib import AsyncExitStack
from dataclasses import replace
from decimal import Decimal
from functools import partial
from typing import Any

from api import console
from caching import keys as cache_keys
from caching import runtime as cache_runtime
from caching.policy import Effective
from catalog_sync import discovery
from completion_pipeline import counting
from completion_pipeline.admission import CallAdmission
from completion_pipeline.attempts import CompletionPipeline
from completion_pipeline.dispatch import (
    ProviderDispatch,
    responses_error,
    token_limit,
)
from concurrency.async_work import compute, json_response
from config.settings import Alias, DecisionModel, FeaturePolicy, Project, Settings
from costs import auxiliary, budgets, journal, ledger
from costs import messages as cost_messages
from costs.messages import Blocked
from costs.models import CostBudget, CostPeriod
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from httpx import AsyncBaseTransport
from identity.token_policy import Meter, Policy
from inference import (
    auto_compaction,
    circuits,
    compaction,
    eligibility,
    execution,
    intent,
    policies,
    routing,
    searxng,
)
from inference.eligibility import CandidateChecks
from inference.execution import Execution
from inference.intent import Assessment
from inference.pool import Pool, matches
from inference.routing import Candidate
from jobs import jobs
from media import content_files, image_edits, image_generation, speech, transcription
from model_registry.resolve import Binding
from models.codex import CodexModel
from observability import timeline
from protocols import codex_chat, embeddings, moderation, rerank
from protocols.chat_output import Stream
from protocols.chat_protocol import (
    AliasOptions,
    chat_target,
    denied_feature,
    failure,
    is_alias,
    is_edit_upload,
    is_json_request,
    media_type,
    normalize_chat_options,
    payload,
    rejection,
)
from protocols.output import finish_alias
from protocols.responses import Responses
from providers import Capabilities, definition
from sqlalchemy.exc import SQLAlchemyError
from starlette.routing import Match

from catalog import OperationCatalog, connection

type Details = dict[str, dict[str, Any]]
type Rules = list[tuple[CostBudget, CostPeriod]]


class Admission:
    """Event-loop local counts, checked against each request's configured limits."""

    def __init__(self) -> None:
        self.calls: defaultdict[str, deque[float]] = defaultdict(deque)
        self.previews: defaultdict[str, deque[float]] = defaultdict(deque)
        self.projects: Counter[str] = Counter()
        self.providers: Counter[str] = Counter()
        self.websockets = asyncio.Semaphore(64)

    def reserve_project(
        self,
        stack: AsyncExitStack,
        name: str,
        project: Project,
        now: float,
        *,
        preview: bool,
        nested: bool,
    ) -> int | None:
        """Reserve a project slot or return the retry delay in seconds."""
        recent = (self.previews if preview else self.calls)[name]
        while recent and recent[0] <= now - 60:
            recent.popleft()
        if nested:
            # Auxiliary calls share their parent's reservation.
            return None
        if len(recent) >= project.requests_per_minute:
            return max(1, int(recent[0] + 61 - now))
        if self.projects[name] >= project.concurrency:
            return 1
        recent.append(now)
        self.reserve(stack, self.projects, name)
        return None

    def refund_job(self, name: str, started: float) -> None:
        # An internal capacity retry is still the same project request. The
        # original entry may have aged out while we were discovering models.
        window = self.calls[name]
        if window and window[0] <= started:
            window.remove(started)

    @staticmethod
    def reserve(stack: AsyncExitStack, counts: Counter[str], name: str) -> None:
        # No suspension between capacity check and reservation.
        counts[name] += 1

        def release() -> None:
            counts[name] -= 1
            if not counts[name]:
                del counts[name]

        stack.callback(release)


async def _rank_candidates(
    run: Execution,
    rank: Callable[[Details, Rules, Assessment | None], Awaitable[list[Candidate]]],
    refresh: Callable[[], Awaitable[tuple[Details, Rules]]],
    *,
    classify: Callable[[], Awaitable[Assessment]] | None,
) -> tuple[list[Candidate], Details]:
    """Only classify after a viable first pass. Previews never supply a classifier."""
    details, rules = await refresh()
    rows = await rank(details, rules, None)
    if classify is None or not rows or rows[0].status != "selected":
        return rows, details
    first_decision = run.assessment is None
    assessment = await classify()
    if error := run.budget_error(calls_needed=run.answer_calls):
        raise HTTPException(429, error)
    if first_decision:
        # Classification or a concurrent cache miss can consume the last quota.
        details, rules = await refresh()
    return await rank(details, rules, assessment), details


def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    console.log.warning("Database unavailable (%s)", type(exc).__name__)
    response = failure(503, "configuration_unavailable")
    job = request.scope.get("execution")
    if job and job.registered:
        response.headers["X-AI-Trace-ID"] = job.report["trace_id"]
    return response


async def _decorate_failure(request: Request, response: Response) -> Response:
    # Set the outcome before the exit stack saves a partially completed execution.
    job: Execution | None = request.scope.get("execution")
    if job:
        return await job.decorate(response)
    return response


async def _watch_inference(
    request: Request, stack: AsyncExitStack, operation: Coroutine[Any, Any, Response]
) -> Response:
    try:
        response = await execution.watched(request.scope, request.receive, operation)
    except TimeoutError:
        response = failure(504, "alias_deadline_exceeded")
    except HTTPException as exc:
        response = rejection(exc)
    except SQLAlchemyError as exc:
        response = database_unavailable(request, exc)
    else:
        if isinstance(response, Stream):
            # Transfer cleanup only after watched has accepted the result.
            response.stack = stack.pop_all()
        return response
    return await _decorate_failure(request, response)


def install(
    api: FastAPI,
    cfg: Settings,
    pool: Pool | None,
    transport: AsyncBaseTransport | None = None,
    *,
    disabled: dict[str, list[str]] | None = None,
    keys: dict[str, str | Callable[[], Awaitable[dict[str, str]]]] | None = None,
    registered: dict[str, Binding] | None = None,
) -> None:
    registered = registered or {}
    disabled = disabled or {}

    @api.exception_handler(404)
    async def unknown_endpoint(request: Request, exc: Exception) -> JSONResponse:
        return failure(404, "endpoint_not_found")

    @api.exception_handler(405)
    async def wrong_method(request: Request, exc: Exception) -> JSONResponse:
        response = failure(405, "method_not_allowed")
        # The framework's default Allow header only lists the first matching
        # route. Include discovery and the actual operation on the same path.
        methods = {
            method
            for route in api.routes
            if route.matches(request.scope)[0] is Match.PARTIAL
            for method in getattr(route, "methods", None) or ()
        }
        response.headers["Allow"] = ", ".join(sorted(methods))
        return response

    api.add_exception_handler(SQLAlchemyError, database_unavailable)

    bindings = {}
    decisions = set()
    services = {}
    local_admission = Admission()
    decision_cache = execution.DecisionCache()
    snapshots = routing.Snapshots()
    caches = {}
    if isinstance(pool, Pool):
        pool.configure_catalog(cfg.model_catalog_minutes)
    capabilities: dict[str, dict[str, Capabilities]] = {
        name: {} for name in cfg.providers
    }
    for provider_name, provider in cfg.providers.items():
        headers, tls = connection(provider, (keys or {}).get(provider_name))
        caches[provider_name] = OperationCatalog(
            provider,
            transport,
            (headers, tls),
            capabilities[provider_name],
            registered.get(provider_name),
            cfg.model_catalog_minutes,
        )
        services[provider_name] = definition(provider.base_url, provider.provider_id)
        decision = services[provider_name].decision_only
        if decision:
            decisions.add(provider_name)
        bindings[provider_name] = (
            provider.base_url.rstrip("/")
            + ("/systemone" if decision else "/chat/completions"),
            headers,
            tls,
            (
                services[provider_name].token_field
                if provider.openai_api
                else provider.token_field
            ),
        )

    default_policy = FeaturePolicy()

    def selection(
        project: Project, targets: Sequence[str], decision: bool
    ) -> dict[str, str]:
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

    from protocols import realtime

    realtime.install(api, cfg, bindings, services, disabled, registered)
    submission = jobs.install(api, cfg, selection, disabled)

    async def lookup(
        source: str, *, purpose: str = "chat", model: str | None = None
    ) -> set[str] | None:
        if source in cfg.accounts:
            if purpose in discovery.SPECIALISTS:
                return set()
            return await pool.visible_models(source, model=model) if pool else None
        return await caches[source].get(purpose=purpose, model=model)

    async def discover(
        selected: dict[str, str],
        policy: Policy | None,
        *,
        model: str | None = None,
        partial: bool = False,
        purpose: str = "chat",
    ) -> discovery.Catalogs | None:
        catalogs = await discovery.lookup_catalogs(
            selected, lambda n: lookup(n, purpose=purpose, model=model)
        )
        available = {selected[n] for n, ids in catalogs.items() if ids is not None}
        if set(selected.values()) - available and not (partial and available):
            return None

        def collect() -> discovery.Catalogs:
            aliases: discovery.Catalogs = {}
            for source, ids in catalogs.items():
                if not ids:
                    continue
                candidates: Sequence[str]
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

    def support_for(name: str, model: str) -> Capabilities:
        if name in cfg.accounts:
            account = (
                next((a for a in pool.accounts if a.name == name), None)
                if pool
                else None
            )
            return CodexModel(model).account_capabilities(account)
        caps = capabilities[name].get(model, Capabilities())
        ranks = caches[name].rerank_catalog
        if ranks and model in (ranks.models or ()):
            caps = replace(caps, rerank=True)
        dedicated = caches[name].transcription_catalog
        if dedicated and model in (dedicated.models or ()):
            caps = replace(caps, transcription=True)
        translations = caches[name].translation_catalog
        if caps.translation or (translations and model in (translations.models or ())):
            caps = replace(caps, transcription=True)
        if voice := caches[name].speech_caps.get(model):
            caps = replace(caps, speech=voice)
        return (
            services[name]
            .model(model, provider=cfg.providers[name])
            .request_capabilities(caps)
        )

    def batch_supported(name: str, model: str, data: dict[str, Any]) -> bool:
        if name not in cfg.providers or not cfg.providers[name].openai_api:
            return False
        contract = registered[name].resolve(model) if name in registered else None
        return (
            support_for(name, model).protocol != "responses"
            and not (contract and contract.batch is False)
            and "web_search_options" not in data
            and not set(data.get("modalities", ())) - {"text"}
            and all(isinstance(m["content"], str) for m in data["messages"])
        )

    def quote_for(
        name: str,
        model: str,
        data: dict[str, Any],
        project: Project,
        details: Details,
        *,
        inputs: int | None = None,
        decision: bool = False,
    ) -> tuple[Decimal | None, str | None]:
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
        return (
            price.quote(
                inputs if inputs is not None else ledger.input_bound(data),
                limit,
                unbounded=proto == "codex",
            ),
            price.issue,
        )

    def budget_error(denials: list[Blocked]) -> Blocked:
        # Alternatives only need one candidate to become available.
        limited = [b for b in denials if b.reset_at]
        if limited:
            return min(limited, key=lambda b: b.reset_at or 0)
        return cost_messages.Blocked(
            cost_messages.common(b.cost_reason for b in denials)
        )

    async def direct_budget_denial(
        meter: Meter | None,
        target: str,
        data: dict[str, Any],
        project: Project,
        decision: bool,
    ) -> Blocked | None:
        if not meter or not meter.enforced:
            return None
        rules = await budgets.restrictions(meter)
        if not rules:
            return None
        info = await snapshots.get(meter, [target], {}, prices_only=True)
        upper = await compute(ledger.input_bound, data)
        model = data["model"]
        bound, issue = quote_for(
            target, model, data, project, info, inputs=upper, decision=decision
        )
        return ledger.check_rules(
            rules, meter, registered.get(target), model, None, [], bound, issue
        )

    async def choose(
        policy: Policy | None,
        meter: Meter | None,
        admission: Admission,
        data: dict[str, Any],
        assess: (
            Callable[[Settings, DecisionModel, str, Execution], Awaitable[Assessment]]
            | None
        ),
        run: Execution,
        *,
        preview: bool = False,
        dimensions: Sequence[tuple[int, int]] = (),
    ) -> list[Candidate] | Candidate | None:
        if not meter:
            return None
        resolve = partial(lookup, purpose=policies.specialist(data))
        sources = await discovery.alias_sources(
            cfg, run, resolve, pool, preview=preview
        )
        if sources is None:
            return None
        alias = run.alias
        project = run.project
        assert alias is not None and project is not None
        metadata_names = (
            list(sources.catalogs)
            if alias.max_cost_usd is not None or meter.enforced
            else sources.names
        )
        refresh = partial(
            snapshots.for_ranking, run, meter, metadata_names, sources.accounts, pool
        )
        denials: list[Blocked] = []
        cooling: dict[tuple[str, str], int] = {}

        async def ranked(
            details: Details, rules: Rules, assessment: Assessment | None = None
        ) -> list[Candidate]:
            nonlocal cooling
            # Take snapshots on the loop before scoring. Admission still
            # rechecks the winning connection after the asynchronous work.
            active = {
                name: (
                    sources.accounts[name].active
                    if name in sources.accounts
                    else admission.providers[name]
                )
                for name in sources.names
            }
            limits = {name: a.limits for name, a in sources.accounts.items()}
            cooling = {} if run.batch else circuits.cooling(cfg, details)
            rank_start = time.monotonic()
            denials.clear()
            checks = eligibility.CandidateChecks(
                cfg=cfg,
                active=active,
                limits=limits,
                cooling=cooling,
                max_tokens=project.max_tokens,
                dimensions=dimensions,
                budgeted=bool(policy and policy.budget),
                failed_targets=run.failed_targets,
                native=run.native,
                has_schema=bool(run.entry_schemas),
                support_for=support_for,
                batch_supported=batch_supported if run.batch else None,
            )
            result = await compute(score, assessment, checks, details, rules)
            run.phase("ranking", rank_start)
            return result

        def score(
            assessment: Assessment | None,
            checks: CandidateChecks,
            details: Details,
            rules: Rules,
        ) -> list[Candidate]:
            alias, additional = auxiliary.answer_budget(
                run,
                cfg=cfg,
                decision=sources.decision if assessment is None else None,
                prompt=sources.prompt or "",
                registered=registered,
                rules=rules,
                quote_for=partial(quote_for, project=project, details=details),
            )

            return routing.rank(
                alias,
                cfg,
                sources.catalogs,
                details,
                data,
                run.input_tokens,
                (
                    0
                    if "_embedding" in data
                    or "_moderation" in data
                    or "_rerank" in data
                    else data.get(
                        "max_tokens",
                        data.get("max_completion_tokens", project.max_tokens),
                    )
                ),
                context=routing.RankingContext(
                    assessment=assessment,
                    search_provider=run.search_provider,
                    capabilities=checks.blocked,
                    registered=registered,
                    protocol_for=lambda n, m, d: (
                        "openai_batch"
                        if run.batch
                        else support_for(n, m).for_request(d).protocol
                    ),
                    financial=ledger.candidate_filter(
                        rules,
                        meter,
                        registered,
                        run.report["requested"],
                        additional,
                        denials,
                        can_count=lambda c: (
                            not preview
                            and not run.batch
                            and counting.supported(
                                cfg.providers.get(c.connection),
                                support_for(c.connection, c.model)
                                .for_request(data)
                                .protocol,
                                data,
                            )
                        ),
                    ),
                    next_step=run.next_step,
                    attempted=run.attempted,
                    project=project,
                    alias_name=run.report["requested"],
                    capacity=lambda name: checks.active.get(name, 0),
                    policy=policy,
                    disabled=disabled,
                ),
            )

        classify = None
        if alias.decision and not preview:
            assert assess is not None
            classify = partial(run.assess, decision_cache, assess, cfg, sources.prompt)
        rows, details = await _rank_candidates(
            run,
            ranked,
            refresh,
            classify=classify,
        )
        if rows and rows[0].status == "selected":
            if preview:
                return rows
            return await routing.select_candidate(run, meter, alias, cfg, rows, details)
        if denials:
            raise budget_error(denials)
        if not run.attempted:
            routing.check_exclusions(
                rows,
                cooling,
                details,
                sources.accounts,
                alias.quota_reserve_pct,
                catalogs=(sources.catalogs[n] for n in sources.names),
            )
        return None

    discovery.install(
        api, cfg, disabled, selection, discover, support_for, snapshots, registered
    )

    async def trace_history(request: Request, trace_id: str | None = None) -> Response:
        meter = request.scope.get("token_meter")
        if not meter:
            return failure(401, "invalid_api_key")
        try:
            if trace_id:
                row = await journal.history(meter, trace_id=trace_id)
                return await json_response(row, headers={"Cache-Control": "no-store"})
            rows = await journal.history(meter)
        except HTTPException as exc:
            return rejection(exc)
        return await json_response(
            {"data": rows, "quality": execution.quality_history(rows)},
            headers={"Cache-Control": "no-store"},
        )

    @api.get("/v1/traces/{trace_id}")
    async def trace(request: Request, trace_id: str) -> Response:
        return await trace_history(request, trace_id)

    @api.get("/v1/traces")
    async def traces(request: Request) -> Response:
        return await trace_history(request)

    @api.post("/v1/feedback")
    async def feedback(request: Request) -> Response:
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

    @api.post(image_edits.VARIATIONS, max_body_size=content_files.WIRE_LIMIT)
    @api.post(image_edits.PATH, max_body_size=content_files.WIRE_LIMIT)
    @api.post(image_generation.PATH, max_body_size=content_files.WIRE_LIMIT)
    async def images(request: Request) -> Response:
        request.scope["image_endpoint"] = request.scope["route"].path
        return await image_generation.response(await inference(request, decision=False))

    @api.post(transcription.TRANSLATIONS, max_body_size=content_files.WIRE_LIMIT)
    async def translate_audio(request: Request) -> Response:
        request.scope["transcription_request"] = "translation"
        return await inference(request, decision=False)

    @api.post(transcription.PATH, max_body_size=content_files.WIRE_LIMIT)
    async def transcribe(request: Request) -> Response:
        request.scope["transcription_request"] = True
        return await inference(request, decision=False)

    @api.post(speech.PATH, max_body_size=content_files.TEXT_LIMIT)
    async def synthesize(request: Request) -> Response:
        request.scope["speech_request"] = True
        return await inference(request, decision=False)

    @api.post(rerank.PATH, max_body_size=content_files.TEXT_LIMIT)
    async def rank_documents(request: Request) -> Response:
        request.scope["rerank_request"] = True
        return await inference(request, decision=False)

    @api.post(moderation.PATH, max_body_size=content_files.WIRE_LIMIT)
    async def moderate(request: Request) -> Response:
        request.scope["moderation_request"] = True
        return await inference(request, decision=False)

    @api.post(embeddings.PATH, max_body_size=content_files.WIRE_LIMIT)
    async def embed(request: Request) -> Response:
        request.scope["embedding_request"] = True
        return await inference(request, decision=False)

    @api.post("/v1/messages/count_tokens", max_body_size=content_files.WIRE_LIMIT)
    async def message_tokens(request: Request) -> Response:
        request.scope["native_protocol"] = "messages/count_tokens"
        return await inference(request, decision=False)

    @api.post(compaction.PATH, max_body_size=content_files.TEXT_LIMIT)
    async def compact(request: Request) -> Response:
        request.scope["compact_request"] = True
        response = await inference(request, decision=False)
        return await compaction.respond(request, response)

    @api.post("/v1/responses/input_tokens", max_body_size=content_files.WIRE_LIMIT)
    async def response_tokens(request: Request) -> Response:
        request.scope["native_protocol"] = "responses/input_tokens"
        return await inference(request, decision=False)

    @api.post("/v1/messages", max_body_size=content_files.WIRE_LIMIT)
    async def messages(request: Request) -> Response:
        request.scope["native_protocol"] = "messages"
        return await inference(request, decision=False)

    @api.post("/v1/responses", max_body_size=content_files.WIRE_LIMIT)
    async def responses(request: Request) -> Response:
        request.scope["native_protocol"] = "responses"
        return await inference(request, decision=False)

    @api.post("/v1/chat/completions", max_body_size=content_files.WIRE_LIMIT)
    async def complete(request: Request) -> Response:
        return await inference(request, decision=False)

    @api.post("/v1/chat/completions/validate", max_body_size=content_files.WIRE_LIMIT)
    async def validate_request(request: Request) -> Response:
        return await inference(request, decision=False, preview=True)

    from storage import stored_chats

    stored_chats.install(api, jobs.endpoint)

    @api.post("/v1/systemone")
    async def systemone(request: Request) -> Response:
        return await inference(request, decision=True)

    async def prepare_inference(
        request: Request,
        data: dict[str, Any],
        policy: Policy | None,
        started: float,
        *,
        nested: bool,
        decision: bool,
        preview: bool,
    ) -> tuple[bool, Alias | None]:
        model = data["model"]
        routed = not decision and is_alias(cfg, model, request.headers, data)
        if (
            policy
            and policy.aliases is not None
            and not nested
            and (not routed or not policy.allows_alias(model))
        ):
            raise HTTPException(403, "alias_required")
        native = request.scope.get("native_request")
        if native and routed and (native.protocol != "responses" or native.count_only):
            raise HTTPException(400, "native_connection_required")
        if not native and "tools" in data:
            try:
                target = None if routed else chat_target(data.copy(), request.headers)
            except ValueError:
                target = None
            if (
                target is None
                or target not in services
                or services[target].id != "anthropic"
            ):
                raise HTTPException(400, "unsupported_tools")
        scope = request.scope
        if scope.get("compact_threshold"):
            if data.keys() & (
                policies.LIMIT_FIELDS
                | {"output_file", "tools", "task_id", "routing_task"}
            ) or data.get("modalities", ["text"]) != ["text"]:
                raise HTTPException(400, "unsupported_compaction_input")
            normalize_chat_options(data.copy(), routed=routed)
        scope["execution_start"] = started
        alias = cfg.published(model) if routed else None
        policies.check_specialist(alias, policies.specialist(data))
        if not (
            nested
            or decision
            or preview
            or native
            or scope.get("compact_threshold")
            or scope.get("compact_request")
            or scope.get("rerank_request")
            or scope.get("moderation_request")
            or scope.get("embedding_request")
            or scope.get("speech_request")
            or scope.get("transcription_request")
            or scope.get("image_endpoint")
        ):
            await cache_runtime.prepare(request, data, alias)
        alias = policies.tighten(alias, data)
        timeout = (
            30
            if preview
            else execution.timeout_seconds(alias, batch=scope.get("batch_job"))
        )
        scope["execution_deadline"] = started + timeout
        return routed, alias

    async def inference(
        request: Request, *, decision: bool, preview: bool = False
    ) -> Response:
        if "x-ai-processing" in request.headers:
            return failure(400, "processing_requires_job")
        name = request.scope.get("router_project")
        if name is None:
            return failure(401, "invalid_api_key")
        project, policy = policies.request_project(cfg, name, request.scope)
        if request.scope.get("transcription_request"):
            if media_type(request) != "multipart/form-data":
                return failure(415, "expected_multipart")
        elif not is_json_request(request) and not is_edit_upload(request):
            if request.scope.get("image_endpoint") in image_edits.SOURCE_PATHS:
                return failure(415, "expected_json_or_multipart")
            return failure(415, "expected_json")
        now = time.monotonic()
        admission = request.scope.get("admission", local_admission)
        nested = request.scope.get("parent_execution") is not None
        async with AsyncExitStack() as stack:
            retry_after = admission.reserve_project(
                stack,
                name,
                project,
                now,
                preview=preview,
                nested=nested or request.scope.get("auto_summary", False),
            )
            if retry_after is not None:
                return failure(429, "project_limit", retry_after)
            data = await payload(request, decision, allow_tools=True)
            if isinstance(data, JSONResponse):
                return data
            try:
                routed, cfg_alias = await prepare_inference(
                    request,
                    data,
                    policy,
                    now,
                    nested=nested,
                    decision=decision,
                    preview=preview,
                )
                if request.scope.get("background_response"):
                    admission.refund_job(name, now)
                    return await submission.background(request, data)
            except HTTPException as exc:
                return failure(exc.status_code, exc.detail)
            operation = process(
                request,
                decision,
                preview,
                project,
                policy,
                admission,
                stack,
                data,
                cfg_alias,
                routed=routed,
            )
            response = await _watch_inference(request, stack, operation)
            if status := request.scope.get("compaction_status"):
                response.headers["X-AI-Compaction"] = status
                if (usage := request.scope.get("compaction_usage")) is not None:
                    response.headers["X-AI-Compaction-Tokens"] = str(usage)
            snapshot = request.scope.get("chat_snapshot")
            if snapshot and not preview and response.status_code == 200:
                return await stored_chats.save(request, snapshot, response)
            return response

    def cache_destination(
        choice: Candidate, data: dict[str, Any], *, caps: Capabilities | None = None
    ) -> tuple[str | None, str]:
        name = choice.connection
        binding = registered.get(name)
        if name in cfg.accounts:
            protocol = "codex"
        else:
            if caps is None:
                caps = support_for(name, choice.model).for_request(data)
            protocol = caps.protocol
        return (binding.connection_id if binding else None, protocol)

    async def replay_alias(
        run: Execution,
        route: Candidate,
        data: dict[str, Any],
        policy: Policy | None,
        outgoing: dict[str, Any],
    ) -> tuple[Candidate, Execution] | None:
        """Check only the stored path without selecting or rotating a route."""
        assert run.alias is not None and run.project is not None
        name, model = route.connection, route.model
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
            context=routing.RankingContext(
                replay=route,
                policy=policy,
                disabled=disabled,
                registered=registered,
                alias_name=run.report["requested"],
                project=run.project,
                search_provider=run.search_provider,
            ),
        )
        if not rows or rows[0].status == "excluded":
            return None
        choice = rows[0]
        candidate = copy.copy(run)
        try:
            await candidate.apply_branch(cfg, run.alias, choice, outgoing)
        except HTTPException:
            return None
        return choice, candidate

    async def validate_replay(
        run: Execution,
        data: dict[str, Any],
        policy: Policy | None,
        direct: Candidate | None,
        route: Candidate,
        binding: str,
    ) -> tuple[Candidate, Effective] | None:
        name, model = route.connection, route.model
        assert run.project is not None
        if name not in routing.grants(cfg, run.project):
            return None
        outgoing = {**data, "model": model}
        if run.alias:
            replay = await replay_alias(run, route, data, policy, outgoing)
            if replay is None:
                return None
            choice, candidate = replay
        else:
            if not direct or name != direct.connection or model != direct.model:
                return None
            choice, candidate = direct, run
        flow = run.reuse
        assert flow is not None
        if flow.key is None:
            return None
        effective = flow.policy_for(cfg, choice.alias_path)
        caps = support_for(name, model).for_request(outgoing)
        budget = (policy and policy.budget) or (
            candidate.alias
            and (
                candidate.alias.max_total_tokens or candidate.alias.max_tokens_per_call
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
            cache_destination(choice, outgoing, caps=caps),
            effective,
            outgoing,
        )
        if expected != binding:
            return None
        if run.alias:
            # A rejected cache entry must leave the live route unchanged.
            run.alias = candidate.alias
            run.alias_path, run.alias_limits = (
                candidate.alias_path,
                candidate.alias_limits,
            )
        return choice, effective

    async def reuse_response(
        run: Execution,
        data: dict[str, Any],
        policy: Policy | None,
        stack: AsyncExitStack,
        direct: Candidate | None = None,
    ) -> Response | None:
        if not run.reuse:
            return None
        validate = partial(validate_replay, run, data, policy, direct)
        return await run.reuse.lookup(run, data, stack, validate, cfg)

    async def preview_direct(
        request: Request,
        project: Project,
        policy: Policy | None,
        target: str,
        data: dict[str, Any],
        decision: bool,
    ) -> JSONResponse:
        limit = token_limit(data, project.max_tokens)
        if isinstance(limit, JSONResponse):
            return limit
        denial = await direct_budget_denial(
            request.scope.get("token_meter"), target, data, project, decision
        )
        model = data["model"]
        flags = cfg.features.get(target, default_policy).effective(model)
        caps = support_for(target, model).for_request(data)
        issue = denied_feature(data, flags) or caps.unsupported(
            data,
            bool(policy and policy.budget),
            max_tokens=project.max_tokens,
            dimensions=request.scope.get("image_dimensions", ()),
        )
        if not issue and target in cfg.accounts:
            try:
                await compute(codex_chat.translate, data, model)
            except (ValueError, TypeError, KeyError, RecursionError):
                issue = "unsupported_codex_request"
        elif not issue and not eligibility.can_translate(
            caps.protocol, data, model, limit
        ):
            issue = (
                "unsupported_anthropic_request"
                if caps.protocol == "messages"
                else responses_error(caps, data)
            )
        # A request that cannot be translated is ineligible regardless of budget.
        if issue:
            return discovery.validation(data, None, 0, issue=issue)
        if denial:
            return discovery.validation(
                data,
                None,
                0,
                issue=denial.detail,
                cost_reason=denial.cost_reason,
                reset_at=denial.reset_at,
            )
        return discovery.validation(data, None, 1)

    def alias_config(
        request: Request,
        data: dict[str, Any],
        project: Project,
        policy: Policy | None,
        task: str | None,
    ) -> Alias | JSONResponse:
        if "x-ai-provider" in request.headers or "provider" in data:
            return failure(400, "invalid_or_conflicting_routing_target")
        config = cfg.published(data["model"])
        if not config:
            return failure(404, "alias_not_found")
        if task and not config.decision:
            return failure(400, "routing_task_requires_intent_alias")
        if not intent.permitted(config, routing.grants(cfg, project), policy, disabled):
            return failure(403, "decision_model_not_granted")
        limits = [data[k] for k in ("max_tokens", "max_completion_tokens") if k in data]
        if len(limits) > 1 or any(
            type(v) is not int or not 0 < v <= project.max_tokens for v in limits
        ):
            return failure(400, "invalid_token_limit")
        return config

    def prepare_alias(
        request: Request,
        data: dict[str, Any],
        project: Project,
        config: Alias,
        effective: Alias,
        options: AliasOptions,
    ) -> Execution:
        # Compile and size the effective policy once. Fingerprint the published
        # configuration separately from request-specific limits.
        task_id, task, schema = options
        policies.apply(
            effective.for_task(task_id or task),
            data,
            project,
            task=task or task_id,
            supply_limit=False,
            search_provider=request.scope["api_search_provider"],
        )
        run = execution.Execution(
            request, effective, data, task, schema, project=project, task_id=task_id
        )
        run.input_tokens = (
            data["_embedding"].total
            if "_embedding" in data
            else routing.input_estimate(data)
        )
        run.report["policy_id"] = execution.policy_id(config, cfg.aliases)
        return run

    async def process_alias(
        request: Request,
        data: dict[str, Any],
        project: Project,
        policy: Policy | None,
        admission: Admission,
        stack: AsyncExitStack,
        effective: Alias | None,
        options: AliasOptions,
        preview: bool,
    ) -> Response:
        config = alias_config(request, data, project, policy, options.task)
        if isinstance(config, JSONResponse):
            return config
        if effective is None:
            return failure(404, "alias_not_found")
        run = None
        try:
            run = await compute(
                prepare_alias, request, data, project, config, effective, options
            )
            assert run.alias is not None
            if "_embedding" in data and run.alias.strategy == "canary":
                await run.assign(
                    data, assignment_input=request.scope["embedding_body"]["input"]
                )
            else:
                await run.assign(data)
            if run.batch and (run.alias.decision or run.alias.evaluator):
                return failure(400, "batch_unsupported")
            run.plan(decision_cache)
            if preview:
                rows = await choose(
                    policy,
                    run.meter,
                    admission,
                    data,
                    None,
                    run,
                    preview=True,
                    dimensions=request.scope.get("image_dimensions", ()),
                )
                assert rows is None or isinstance(rows, list)
                return discovery.alias_validation(
                    data, options.schema, effective, run, rows=rows
                )
            response = await pipeline.start(request, run, data, policy, stack)
            if response is None:
                response = await pipeline.run_alias(
                    request, project, policy, admission, data, run, stack
                )
                if run.native and response.status_code == 200:
                    response = await finish_alias(
                        response, run.native, run.report["requested"], run.meter, stack
                    )
        except HTTPException as exc:
            if preview and exc.status_code in (400, 403, 429, 503):
                return discovery.alias_validation(
                    data, options.schema, effective, run, error=exc
                )
            return await _decorate_failure(request, rejection(exc))
        return await run.decorate(response)

    async def process(
        request: Request,
        decision: bool,
        preview: bool,
        project: Project,
        policy: Policy | None,
        admission: Admission,
        stack: AsyncExitStack,
        data: dict[str, Any],
        alias: Alias | None,
        *,
        routed: bool,
    ) -> Response:
        if request.scope.get("compact_threshold"):
            compact_target, _ = submission.target(request, request.headers, data)
            if error := await auto_compaction.run(
                request, data, compact_target, preview
            ):
                return error
        if not decision:
            if policies.specialist(data) != "chat":
                if "_speech" in data or "_moderation" in data:
                    data["include_input"] = False
                    await content_files.prepare(data, request.scope)
                request.scope["api_search_provider"] = None
                options = AliasOptions(None, None, None)
            else:
                selected_search = policies.api_search_provider(
                    request.scope, cfg, alias
                )
                request.scope["api_search_provider"] = selected_search
                if not alias:
                    policies.apply_search(data, provider=selected_search)
                request.scope["include_query"] = data.get("include_input", True)
                if searxng.endpoint():
                    request.scope["search_query"] = data.get(
                        "web_search_options", {}
                    ).get("query") or searxng.query(data["messages"])
                await content_files.prepare(data, request.scope)
                options = normalize_chat_options(data, routed=routed)
            if routed:
                return await process_alias(
                    request,
                    data,
                    project,
                    policy,
                    admission,
                    stack,
                    alias,
                    options,
                    preview,
                )
        target = await discover_direct(request, data, project, policy, decision)
        if isinstance(target, JSONResponse):
            return target
        if preview:
            return await preview_direct(
                request, project, policy, target, data, decision
            )
        native = request.scope.get("native_request")
        if native and native.count_only:
            # Counts have no inference execution, response cache or cost journal.
            return await pipeline.dispatch.execute(
                request, project, policy, admission, data, target, stack
            )
        return await pipeline.run_direct(
            request, project, policy, admission, data, target, stack, decision=decision
        )

    async def discover_direct(
        request: Request,
        data: dict[str, Any],
        project: Project,
        policy: Policy | None,
        decision: bool,
    ) -> str | JSONResponse:
        """Resolve the provider and strip its prefix before preview or execution."""
        try:
            target = chat_target(data, request.headers)
        except ValueError:
            return failure(400, "invalid_or_conflicting_routing_target")
        if target is None:
            return failure(400, "provider_or_alias_required")
        native = request.scope.get("native_request")
        if native:
            if target not in project.providers and not (
                target in cfg.accounts and "codex" in project.providers
            ):
                return failure(400, "native_connection_required")
            provider = cfg.providers.get(target)
            passthrough = provider is not None and native.matches(provider)
            if not passthrough:
                if (
                    native.protocol != "responses"
                    or native.count_only
                    or (target not in cfg.providers and target not in cfg.accounts)
                ):
                    return failure(400, "native_connection_required")
                native = replace(native, translated=True)
                request.scope["native_request"] = native
        model = data["model"]
        before = time.monotonic()
        try:
            catalog = await discover(
                selection(project, [target], decision),
                policy,
                model=model,
                purpose=policies.specialist(data),
            )
        except ValueError:
            return failure(404, "provider_not_found")
        finally:
            timeline.mark(request.scope, "discovery", before)
        if catalog is None:
            return failure(503, "model_catalog_unavailable")
        if model not in catalog:
            return failure(404, "model_not_found")
        if native and native.translated:
            protocol = (
                "codex"
                if target in cfg.accounts
                else support_for(target, model).for_request(data).protocol
            )
            if issue := Responses.translation_error(native.body, protocol, data):
                return failure(400, issue)
        if plan := data.get("_embedding"):
            if plan.token_ids and services[target].text_inputs_only:
                return failure(400, "unsupported_embedding_input")
            if not plan.supported(registered.get(target), model):
                return failure(400, "unsupported_embedding_dimensions")
        return target

    pipeline = CompletionPipeline(
        dispatch=ProviderDispatch(
            cfg=cfg,
            pool=pool,
            bindings=bindings,
            support_for=support_for,
            batch_supported=batch_supported,
            default_policy=default_policy,
            calls=CallAdmission(cfg, registered, snapshots),
            transport=transport,
        ),
        choose=choose,
        reuse_response=reuse_response,
        cache_destination=cache_destination,
    )

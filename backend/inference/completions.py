"""Chat and decision routing. Discover exact model IDs within project-authorized providers."""

import asyncio
import time
from collections import Counter, defaultdict, deque
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from typing import Any

from api import console
from caching import runtime as cache_runtime
from catalog_sync import discovery
from completion_pipeline.admission import CallAdmission
from completion_pipeline.attempts import CompletionPipeline
from completion_pipeline.dispatch import (
    ProviderDispatch,
    responses_error,
    token_limit,
)
from concurrency.async_work import compute, json_response
from config.settings import Alias, FeaturePolicy, Project, Settings
from costs import journal
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from httpx import AsyncBaseTransport
from identity.token_policy import Policy
from inference import (
    auto_compaction,
    compaction,
    eligibility,
    execution,
    intent,
    policies,
    routing,
    searxng,
)
from inference.execution import Execution
from inference.pool import Pool
from inference.provider_catalog import ProviderCatalog
from inference.response_reuse import ResponseReuse
from inference.selection import AliasSelector
from jobs import jobs
from jobs.job_submission import JobSubmission
from media import content_files, image_edits, image_generation, speech, transcription
from model_registry.resolve import Binding
from observability import timeline
from protocols import codex_chat, embeddings, moderation, realtime, rerank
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
from protocols.registry import Native
from protocols.responses import Responses
from providers import Capabilities, definition
from sqlalchemy.exc import SQLAlchemyError
from starlette.routing import Match
from storage import stored_chats

from catalog import OperationCatalog, connection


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


def _check_compaction(data: dict[str, Any], routed: bool) -> None:
    if data.keys() & (
        policies.LIMIT_FIELDS | {"output_file", "tools", "task_id", "routing_task"}
    ) or data.get("modalities", ["text"]) != ["text"]:
        raise HTTPException(400, "unsupported_compaction_input")
    normalize_chat_options(data.copy(), routed=routed)


def _content_type_error(request: Request) -> JSONResponse | None:
    if request.scope.get("transcription_request"):
        if media_type(request) != "multipart/form-data":
            return failure(415, "expected_multipart")
    elif not is_json_request(request) and not is_edit_upload(request):
        if request.scope.get("image_endpoint") in image_edits.SOURCE_PATHS:
            return failure(415, "expected_json_or_multipart")
        return failure(415, "expected_json")
    return None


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


@dataclass(frozen=True, slots=True, repr=False)
class _Inference:
    catalog: ProviderCatalog
    selector: AliasSelector
    pipeline: CompletionPipeline
    local_admission: Admission
    submission: JobSubmission

    def _check_tools(
        self, request: Request, data: dict[str, Any], routed: bool
    ) -> None:
        try:
            target = None if routed else chat_target(data.copy(), request.headers)
        except ValueError:
            target = None
        if (
            target is None
            or target not in self.catalog.services
            or self.catalog.services[target].id != "anthropic"
        ):
            raise HTTPException(400, "unsupported_tools")

    async def prepare_inference(
        self,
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
        routed = not decision and is_alias(
            self.catalog.cfg, model, request.headers, data
        )
        if (
            policy
            and policy.aliases is not None
            and not nested
            and (not routed or not policy.allows_alias(model))
        ):
            raise HTTPException(403, "alias_required")
        scope = request.scope
        native = scope.get("native_request")
        if native and routed and (native.protocol != "responses" or native.count_only):
            raise HTTPException(400, "native_connection_required")
        if not native and "tools" in data:
            self._check_tools(request, data, routed)
        if scope.get("compact_threshold"):
            _check_compaction(data, routed)
        scope["execution_start"] = started
        alias = self.catalog.cfg.published(model) if routed else None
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
        self, request: Request, *, decision: bool, preview: bool = False
    ) -> Response:
        if "x-ai-processing" in request.headers:
            return failure(400, "processing_requires_job")
        name = request.scope.get("router_project")
        if name is None:
            return failure(401, "invalid_api_key")
        project, policy = policies.request_project(
            self.catalog.cfg, name, request.scope
        )
        if error := _content_type_error(request):
            return error
        now = time.monotonic()
        admission = request.scope.get("admission", self.local_admission)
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
                routed, cfg_alias = await self.prepare_inference(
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
                    return await self.submission.background(request, data)
            except HTTPException as exc:
                return failure(exc.status_code, exc.detail)
            operation = self.process(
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

    async def preview_direct(
        self,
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
        denial = await self.catalog.direct_budget_denial(
            request.scope.get("token_meter"), target, data, project, decision
        )
        model = data["model"]
        flags = self.catalog.cfg.features.get(
            target, self.catalog.default_policy
        ).effective(model)
        caps = self.catalog.support_for(target, model).for_request(data)
        issue = denied_feature(data, flags) or caps.unsupported(
            data,
            bool(policy and policy.budget),
            max_tokens=project.max_tokens,
            dimensions=request.scope.get("image_dimensions", ()),
        )
        if not issue and target in self.catalog.cfg.accounts:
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
        self,
        request: Request,
        data: dict[str, Any],
        project: Project,
        policy: Policy | None,
        task: str | None,
        effective: Alias | None,
    ) -> tuple[Alias, Alias] | JSONResponse:
        if "x-ai-provider" in request.headers or "provider" in data:
            return failure(400, "invalid_or_conflicting_routing_target")
        config = self.catalog.cfg.published(data["model"])
        if config is None or effective is None:
            return failure(404, "alias_not_found")
        if task and not config.decision:
            return failure(400, "routing_task_requires_intent_alias")
        if not intent.permitted(
            config,
            routing.grants(self.catalog.cfg, project),
            policy,
            self.catalog.disabled,
        ):
            return failure(403, "decision_model_not_granted")
        limits = [data[k] for k in ("max_tokens", "max_completion_tokens") if k in data]
        if len(limits) > 1 or any(
            type(v) is not int or not 0 < v <= project.max_tokens for v in limits
        ):
            return failure(400, "invalid_token_limit")
        return config, effective

    def prepare_alias(
        self,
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
        run.report["policy_id"] = execution.policy_id(config, self.catalog.cfg.aliases)
        return run

    async def process_alias(
        self,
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
        aliases = self.alias_config(
            request, data, project, policy, options.task, effective
        )
        if isinstance(aliases, JSONResponse):
            return aliases
        if request.scope.get("token_meter") is None:
            return failure(401, "invalid_api_key")
        config, effective = aliases
        run = None
        try:
            run = await compute(
                self.prepare_alias, request, data, project, config, effective, options
            )
            await self._assign(request, run, data)
            if preview:
                rows = await self.selector.preview(
                    policy,
                    admission,
                    data,
                    run,
                    dimensions=request.scope.get("image_dimensions", ()),
                )
                return discovery.alias_validation(
                    data, options.schema, effective, run, rows=rows
                )
            response = await self._run_alias(
                request, project, policy, admission, data, run, stack
            )
        except HTTPException as exc:
            if preview and exc.status_code in (400, 403, 429, 503):
                return discovery.alias_validation(
                    data, options.schema, effective, run, error=exc
                )
            return await _decorate_failure(request, rejection(exc))
        return await run.decorate(response)

    async def _assign(
        self, request: Request, run: Execution, data: dict[str, Any]
    ) -> None:
        alias = execution.require_alias(run.alias)
        if "_embedding" in data and alias.strategy == "canary":
            await run.assign(
                data, assignment_input=request.scope["embedding_body"]["input"]
            )
        else:
            await run.assign(data)
        selected = execution.require_alias(run.alias)
        if run.batch and (selected.decision or selected.evaluator):
            raise HTTPException(400, "batch_unsupported")
        run.plan(self.selector.decision_cache)

    async def _run_alias(
        self,
        request: Request,
        project: Project,
        policy: Policy | None,
        admission: Admission,
        data: dict[str, Any],
        run: Execution,
        stack: AsyncExitStack,
    ) -> Response:
        response = await self.pipeline.start(request, run, data, policy, stack)
        if response is not None:
            return response
        response = await self.pipeline.run_alias(
            request, project, policy, admission, data, run, stack
        )
        if run.native and response.status_code == 200:
            return await finish_alias(
                response, run.native, run.report["requested"], run.meter, stack
            )
        return response

    async def _options(
        self, request: Request, data: dict[str, Any], alias: Alias | None, routed: bool
    ) -> AliasOptions:
        if policies.specialist(data) != "chat":
            if "_speech" in data or "_moderation" in data:
                data["include_input"] = False
                await content_files.prepare(data, request.scope)
            request.scope["api_search_provider"] = None
            return AliasOptions(None, None, None)
        selected_search = policies.api_search_provider(
            request.scope, self.catalog.cfg, alias
        )
        request.scope["api_search_provider"] = selected_search
        if not alias:
            policies.apply_search(data, provider=selected_search)
        request.scope["include_query"] = data.get("include_input", True)
        if searxng.endpoint():
            request.scope["search_query"] = data.get("web_search_options", {}).get(
                "query"
            ) or searxng.query(data["messages"])
        await content_files.prepare(data, request.scope)
        return normalize_chat_options(data, routed=routed)

    async def process(
        self,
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
            compact_target, _ = self.submission.target(request, request.headers, data)
            if error := await auto_compaction.run(
                request, data, compact_target, preview
            ):
                return error
        if not decision:
            options = await self._options(request, data, alias, routed)
            if routed:
                return await self.process_alias(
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
        target = await self.discover_direct(request, data, project, policy, decision)
        if isinstance(target, JSONResponse):
            return target
        if preview:
            return await self.preview_direct(
                request, project, policy, target, data, decision
            )
        native = request.scope.get("native_request")
        if native and native.count_only:
            # Counts have no inference execution, response cache or cost journal.
            return await self.pipeline.dispatch.execute(
                request, project, policy, admission, data, target, stack
            )
        return await self.pipeline.run_direct(
            request, project, policy, admission, data, target, stack, decision=decision
        )

    def _native_target(
        self, target: str, project: Project, native: Native
    ) -> Native | None:
        cfg = self.catalog.cfg
        if target not in project.providers and not (
            target in cfg.accounts and "codex" in project.providers
        ):
            return None
        provider = cfg.providers.get(target)
        if provider and native.matches(provider):
            return native
        if (
            native.protocol != "responses"
            or native.count_only
            or (target not in cfg.providers and target not in cfg.accounts)
        ):
            return None
        return replace(native, translated=True)

    def _embedding_target(
        self, target: str, model: str, plan: embeddings.EmbeddingPlan
    ) -> str | JSONResponse:
        if plan.token_ids and self.catalog.services[target].text_inputs_only:
            return failure(400, "unsupported_embedding_input")
        if not plan.supported(self.catalog.registered.get(target), model):
            return failure(400, "unsupported_embedding_dimensions")
        return target

    async def discover_direct(
        self,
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
            native = self._native_target(target, project, native)
            if native is None:
                return failure(400, "native_connection_required")
            request.scope["native_request"] = native
        model = data["model"]
        before = time.monotonic()
        try:
            catalog = await self.catalog.discover(
                self.catalog.selection(project, [target], decision),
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
                if target in self.catalog.cfg.accounts
                else self.catalog.support_for(target, model).for_request(data).protocol
            )
            if issue := Responses.translation_error(native.body, protocol, data):
                return failure(400, issue)
        if plan := data.get("_embedding"):
            return self._embedding_target(target, model, plan)
        return target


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

    catalog = ProviderCatalog(
        cfg,
        pool,
        registered,
        disabled,
        services,
        decisions,
        caches,
        capabilities,
        snapshots,
        default_policy,
    )
    selector = AliasSelector(catalog, decision_cache)
    reuse = ResponseReuse(catalog)
    realtime.install(api, cfg, bindings, services, disabled, registered)
    submission = jobs.install(api, cfg, catalog.selection, disabled)
    discovery.install(
        api,
        cfg,
        disabled,
        catalog.selection,
        catalog.discover,
        catalog.support_for,
        snapshots,
        registered,
    )
    pipeline = CompletionPipeline(
        dispatch=ProviderDispatch(
            cfg=cfg,
            pool=pool,
            bindings=bindings,
            support_for=catalog.support_for,
            batch_supported=catalog.batch_supported,
            default_policy=default_policy,
            calls=CallAdmission(cfg, registered, snapshots),
            transport=transport,
        ),
        choose=selector.choose,
        reuse_response=reuse.reuse_response,
        cache_destination=reuse.cache_destination,
    )
    inference = _Inference(
        catalog, selector, pipeline, local_admission, submission
    ).inference

    @api.get("/v1/traces/{trace_id}")
    async def trace(request: Request, trace_id: str) -> Response:
        return await trace_history(request, trace_id)

    @api.get("/v1/traces")
    async def traces(request: Request) -> Response:
        return await trace_history(request)

    api.post("/v1/feedback")(feedback)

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

    stored_chats.install(api, jobs.endpoint)

    @api.post("/v1/systemone")
    async def systemone(request: Request) -> Response:
        return await inference(request, decision=True)

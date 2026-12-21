"""Token-private, non-streaming Chat Completions over a durable job resource."""

import asyncio
import json
import re
import time
from functools import wraps

import affinity
import alias_graph
import content_files
import intent
import job_store as store
import policies
import routing
from async_work import compute
from chat_protocol import (
    chat_target,
    failure,
    is_alias,
    parse,
    payload,
    qualified_model,
)
from contracts import unique_object
from cryptography.fernet import InvalidToken
from execution import dedupe_key
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers

PRIVATE = {"Cache-Control": "no-store", "X-Should-Retry": "false"}


def endpoint(fn):
    @wraps(fn)
    async def checked(request: Request, **kwargs):
        if not request.scope.get("job_queue"):
            return failure(401, "invalid_api_key")
        if "job_id" in kwargs and not re.fullmatch("[a-f0-9]{32}", kwargs["job_id"]):
            return failure(404, "job_not_found")
        try:
            return await fn(request, **kwargs)
        except HTTPException as exc:
            return failure(exc.status_code, exc.detail)

    return checked


def target(request, headers, body, cfg, selection, disabled):
    policy = request.scope["token_policy"]
    project = policy.narrow(cfg.projects[request.scope["router_project"]], cfg.accounts)
    model = body["model"]
    if is_alias(cfg, model, headers, body):
        if not policy.allows_alias(model):
            raise HTTPException(403, "alias_required")
        if "provider" in body or "x-ai-provider" in headers:
            raise HTTPException(400, "invalid_or_conflicting_routing_target")
        alias = cfg.published(model)
        if not alias:
            raise HTTPException(404, "alias_not_found")
        if not intent.permitted(alias, routing.grants(cfg, project), policy, disabled):
            raise HTTPException(403, "decision_model_not_granted")
        return model
    if policy.aliases is not None:
        raise HTTPException(403, "alias_required")
    data = body.copy()
    try:
        name = chat_target(data, headers)
    except ValueError:
        raise HTTPException(400, "invalid_or_conflicting_routing_target") from None
    if not name:
        raise HTTPException(400, "provider_or_alias_required")
    try:
        selection(project, [name], False)
    except ValueError:
        raise HTTPException(404, "provider_not_found") from None
    if policy.models is not None and data["model"] not in policy.models:
        raise HTTPException(404, "model_not_found")
    return qualified_model(name, data["model"])


def forwarded(headers):
    result = {}
    if session := affinity.session(headers):
        result[affinity.HEADER] = session
    for name in ("x-ai-provider", "x-ai-cache", "x-ai-trace", "x-ai-evaluation"):
        if name in headers:
            value = headers[name]
            if (
                len(headers.getlist(name)) != 1
                or len(value) > 128
                or not value.isascii()
                or not value.isprintable()
            ):
                raise HTTPException(400, "invalid_request")
            result[name] = value
    return result


async def changes(meter, view, queue):
    last = None
    heartbeat = time.monotonic()
    while True:
        if last != view:
            yield f"event: status\ndata: {json.dumps(view)}\n\n"
            last = view
        if view["status"] not in store.PENDING or queue.stopping:
            return
        if time.monotonic() - heartbeat >= 15:
            yield ": keep-alive\n\n"
            heartbeat = time.monotonic()
        await asyncio.sleep(1)
        try:
            view, _, _ = await store.lookup(meter, view["id"])
        except (HTTPException, SQLAlchemyError):
            # The response is already open. Do not leak a revoked job's state.
            return


def install(api, cfg, selection, disabled):
    @api.options("/v1/jobs")
    @endpoint
    async def options(request: Request):
        settings = request.scope["job_queue"].settings
        return JSONResponse(
            {
                "object": "inference.job.capabilities",
                "input": "/v1/chat/completions",
                "stream": False,
                "processing": {
                    "header": "X-AI-Processing",
                    "default": "standard",
                    "batch": {"provider": "openai", "completion_window": "24h"},
                },
                "events": "status",
                "restart": True,
                **content_files.contract(),
                "include_input_default": True,
                "continue": True,
                "queue_ttl_seconds": settings.jobs_queue_ttl_seconds,
                "result_ttl_seconds": settings.jobs_result_ttl_seconds,
                "retention_seconds": store.RETENTION_SECONDS,
            },
            headers={**PRIVATE, "Allow": "GET, OPTIONS, POST"},
        )

    @api.post("/v1/jobs", max_body_size=content_files.WIRE_LIMIT)
    @endpoint
    async def submit(request: Request):
        queue = request.scope["job_queue"]
        if queue.stopping:
            return failure(503, "job_queue_stopping")
        if (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            return failure(415, "expected_json")
        try:
            body = await payload(request)
        except OverflowError:
            return failure(413, "request_too_large")
        except content_files.FileProblem as exc:
            return failure(400, str(exc))
        except (TypeError, ValueError, RecursionError, TimeoutError):
            return failure(400, "invalid_request")
        return await enqueue(request, body, request.headers)

    @api.post("/v1/jobs/{job_id}/continue", max_body_size=content_files.TEXT_LIMIT)
    @endpoint
    async def follow_up(request: Request, job_id: str):
        if request.scope["job_queue"].stopping:
            return failure(503, "job_queue_stopping")
        if forwarded(request.headers):
            return failure(400, "invalid_request")
        if (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            return failure(415, "expected_json")
        meter = request.scope["token_meter"]
        try:
            async with asyncio.timeout(15):
                raw = bytearray()
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > content_files.TEXT_LIMIT:
                        return failure(413, "request_too_large")
                    raw.extend(chunk)
            request_data = await compute(
                json.loads, raw, object_pairs_hook=unique_object
            )
            if (
                not isinstance(request_data, dict)
                or not {"content"} <= request_data.keys() <= {"content", "search_query"}
                or (
                    "search_query" in request_data
                    and not isinstance(request_data["search_query"], str)
                )
                or not isinstance(request_data["content"], str)
                or not request_data["content"].strip()
            ):
                return failure(400, "invalid_request")
            view, encrypted, job = await store.lookup(meter, job_id, result=True)
            if not encrypted:
                return (
                    failure(409, "job_active")
                    if view["status"] in store.PENDING
                    else failure(410, "job_reply_unavailable")
                )
            headers, raw = await compute(
                store.follow_up,
                job,
                encrypted,
                request_data["content"],
                request_data.get("search_query"),
            )
            body = await compute(parse, raw)
        except InvalidToken:
            return failure(503, "job_input_unavailable")
        except OverflowError:
            return failure(413, "request_too_large")
        except content_files.FileProblem as exc:
            return failure(400, str(exc))
        except (TypeError, ValueError, RecursionError, TimeoutError):
            return failure(400, "invalid_request")
        current, _, _ = await store.lookup(meter, job_id)
        if current["status"] != "succeeded" or time.time() >= job.expires:
            return failure(410, "job_expired")
        return await enqueue(request, body, Headers(headers))

    @api.post("/v1/jobs/{job_id}/restart")
    @endpoint
    async def restart(request: Request, job_id: str):
        if request.scope["job_queue"].stopping:
            return failure(503, "job_queue_stopping")
        # This action only replays an existing input. Do not silently accept
        # changes to the request or its routing options.
        if forwarded(request.headers):
            return failure(400, "invalid_request")
        try:
            async with asyncio.timeout(15):
                async for chunk in request.stream():
                    if chunk:
                        return failure(400, "invalid_request")
        except TimeoutError:
            return failure(400, "invalid_request")
        meter = request.scope["token_meter"]
        source = await store.restart_source(
            meter,
            job_id,
            workspace=request.scope.get("workspace_job_owner") == meter.owner,
        )
        try:
            headers, raw = await compute(store.unpack, source)
            if len(raw) > content_files.WIRE_LIMIT:
                return failure(413, "request_too_large")
            body = await compute(parse, raw)
        except content_files.FileProblem as exc:
            return failure(400, str(exc))
        except (InvalidToken, ValueError, TypeError, RecursionError):
            return failure(503, "job_input_unavailable")
        return await enqueue(request, body, Headers(headers), restart_of=source.id)

    async def enqueue(request, body, headers, *, restart_of=None):
        queue = request.scope["job_queue"]
        meter = request.scope["token_meter"]
        if body.get("stream"):
            return failure(400, "job_stream_unsupported")
        requested = target(request, headers, body, cfg, selection, disabled)
        alias = (
            cfg.published(body["model"])
            if is_alias(cfg, body["model"], headers, body)
            else None
        )
        policies.apply_search(
            body,
            alias,
            provider=policies.api_search_provider(request.scope, cfg, alias),
        )
        saved = forwarded(headers)
        # Continuations and restarts inherit the source mode unless explicitly changed.
        modes = request.headers.getlist("x-ai-processing")
        if len(modes) > 1 or (modes and modes[0] not in ("batch", "standard")):
            return failure(400, "invalid_job_processing")
        if (modes[0] if modes else headers.get("x-ai-processing")) == "batch":
            if "web_search_options" in body or set(body.get("modalities", ())) - {
                "text"
            }:
                return failure(400, "batch_unsupported")
            if is_alias(cfg, body["model"], headers, body):
                alias = cfg.published(body["model"]).for_task(
                    body.get("task_id") or body.get("routing_task")
                )
                names = {leaf.connection for leaf in alias_graph.leaves(cfg, alias)}
                if (
                    alias.decision
                    or alias.evaluator
                    or alias.require_search
                    or alias.web_search == "enable"
                ):
                    return failure(400, "batch_unsupported")
            else:
                names = {requested.split("/", 1)[0]}
            if not any(
                n in cfg.providers and cfg.providers[n].openai_api for n in names
            ):
                return failure(400, "batch_unsupported")
            saved["x-ai-processing"] = "batch"
        job = await compute(
            store.prepare,
            meter,
            body,
            saved,
            dedupe_key(meter, request.headers),
            queue.settings.jobs_queue_ttl_seconds,
            requested,
            restart_of,
        )
        try:
            view, created = await store.enqueue(
                meter, job, queue.settings.jobs_max_pending
            )
        except HTTPException as exc:
            if exc.detail == "job_queue_full":
                queue.record("full")
            raise
        queue.record("submitted" if created else "replayed")
        if created:
            queue.wake.set()
        return JSONResponse(
            view,
            status_code=202 if view["status"] in store.PENDING else 200,
            headers={**PRIVATE, "Location": "/v1/jobs/" + view["id"]},
        )

    @api.get("/v1/jobs")
    @endpoint
    async def listing(request: Request):
        return JSONResponse(
            {
                "object": "list",
                "data": await store.recent(request.scope["token_meter"]),
            },
            headers=PRIVATE,
        )

    @api.get("/v1/jobs/{job_id}")
    @endpoint
    async def status(request: Request, job_id: str):
        view, _, _ = await store.lookup(request.scope["token_meter"], job_id)
        return JSONResponse(view, headers=PRIVATE)

    @api.delete("/v1/jobs/{job_id}")
    @endpoint
    async def cancel(request: Request, job_id: str):
        view, _, _ = await store.lookup(
            request.scope["token_meter"], job_id, cancel=True
        )
        pending = view["status"] == "cancelling"
        if pending:
            request.scope["job_queue"].cancel(job_id)
        return JSONResponse(view, status_code=202 if pending else 200, headers=PRIVATE)

    @api.get("/v1/jobs/{job_id}/result")
    @endpoint
    async def result(request: Request, job_id: str):
        meter = request.scope["token_meter"]
        view, encrypted, job = await store.lookup(meter, job_id, result=True)
        if encrypted is not None:
            try:
                data = await compute(store.result_bytes, job, encrypted)
            except InvalidToken:
                return failure(503, "job_result_unavailable")
            if time.time() >= job.expires:
                return failure(410, "job_expired")
            # Recheck after potentially expensive decryption, including deletion.
            current, _, _ = await store.lookup(meter, job_id)
            if current["status"] != "succeeded":
                return failure(410, "job_expired")
            response = Response(data, media_type="application/json", headers=PRIVATE)
        elif view["status"] in store.PENDING:
            response = failure(409, "job_pending", 1)
        elif view.get("error"):
            error = view["error"]
            response = failure(
                error["status"],
                error["code"],
                provider_status=error.get("provider_status"),
            )
        elif view["status"] == "cancelled":
            response = failure(409, "job_cancelled")
        else:
            response = failure(410, "job_expired")
        if job.trace_id:
            response.headers["X-AI-Trace-ID"] = job.trace_id
        return response

    @api.get("/v1/jobs/{job_id}/events")
    @endpoint
    async def events(request: Request, job_id: str):
        meter = request.scope["token_meter"]
        view, _, _ = await store.lookup(meter, job_id)
        return StreamingResponse(
            changes(meter, view, request.scope["job_queue"]),
            media_type="text/event-stream",
            headers={**PRIVATE, "X-Accel-Buffering": "no"},
        )

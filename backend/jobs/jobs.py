"""Token-private, non-streaming Chat Completions over a durable job resource."""

import asyncio
import json
import re
import time
from functools import wraps
from typing import TYPE_CHECKING, Protocol

from concurrency.async_work import compute
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from jobs import batches
from jobs.job_submission import PRIVATE, JobSubmission
from media import content_files, videos
from protocols.chat_protocol import failure
from sqlalchemy.exc import SQLAlchemyError
from storage import conversations
from storage import job_store as store
from storage import response_store

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Sequence
    from typing import Any

    from config.settings import Project, Settings
    from fastapi import FastAPI
    from identity.token_policy import Meter
    from jobs.job_runner import JobRunner


class CheckedEndpoint(Protocol):
    async def __call__(self, request: Request, **kwargs: str) -> Response: ...


def endpoint(fn: response_store.Handler) -> CheckedEndpoint:
    @wraps(fn)
    async def checked(request: Request, **kwargs: str) -> Response:
        if not request.scope.get("job_queue"):
            return failure(401, "invalid_api_key")
        if "job_id" in kwargs and not re.fullmatch("[a-f0-9]{32}", kwargs["job_id"]):
            return failure(404, "job_not_found")
        try:
            return await fn(request, **kwargs)
        except HTTPException as exc:
            return failure(exc.status_code, exc.detail)

    return checked


async def changes(
    meter: "Meter", view: "dict[str, Any]", queue: "JobRunner"
) -> "AsyncIterator[str]":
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


def _result_error(view: "dict[str, Any]") -> JSONResponse:
    if view["status"] in store.PENDING:
        return failure(409, "job_pending", 1)
    if error := view.get("error"):
        return failure(
            error["status"],
            error["code"],
            provider_status=error.get("provider_status"),
        )
    if view["status"] == "cancelled":
        return failure(409, "job_cancelled")
    return failure(410, "job_expired")


def _result_response(data: bytes, *, video: bool) -> Response:
    if video:
        return Response(
            data,
            media_type="video/mp4",
            headers={**PRIVATE, "X-Content-Type-Options": "nosniff"},
        )
    return Response(data, media_type="application/json", headers=PRIVATE)


async def read_result(
    request: Request, job_id: str, *, video: bool = False
) -> Response:
    meter = request.scope["token_meter"]
    view, encrypted, job = await store.lookup(meter, job_id, result=True, video=video)
    if encrypted is not None:
        try:
            data = await compute(
                videos.mp4 if video else store.result_bytes, job, encrypted
            )
        except (
            InvalidToken,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            RecursionError,
        ):
            return failure(503, "job_result_unavailable")
        if job.expires is None or time.time() >= job.expires:
            return failure(410, "job_expired")
        # Recheck after potentially expensive decryption, including deletion.
        current, _, _ = await store.lookup(meter, job_id, video=video)
        if current["status"] != "succeeded":
            return failure(410, "job_expired")
        response = _result_response(data, video=video)
    else:
        response = _result_error(view)
    if job.trace_id:
        response.headers["X-AI-Trace-ID"] = job.trace_id
    return response


def install(
    api: "FastAPI",
    cfg: "Settings",
    selection: "Callable[[Project, Sequence[str], bool], dict[str, str]]",
    disabled: dict[str, list[str]],
) -> "JobSubmission":
    submission = JobSubmission(cfg, selection, disabled)

    @api.options("/v1/jobs")
    @endpoint
    async def options(request: Request) -> JSONResponse:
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
    async def submit(request: Request) -> JSONResponse:
        return await submission.submit(request)

    @api.post("/v1/jobs/{job_id}/continue", max_body_size=content_files.TEXT_LIMIT)
    @endpoint
    async def follow_up(request: Request, job_id: str) -> JSONResponse:
        return await submission.follow_up(request, job_id)

    @api.post("/v1/jobs/{job_id}/restart")
    @endpoint
    async def restart(request: Request, job_id: str) -> JSONResponse:
        return await submission.restart(request, job_id)

    @api.get("/v1/jobs")
    @endpoint
    async def listing(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "object": "list",
                "data": await store.recent(request.scope["token_meter"]),
            },
            headers=PRIVATE,
        )

    @api.get("/v1/jobs/{job_id}")
    @endpoint
    async def status(request: Request, job_id: str) -> JSONResponse:
        view, _, _ = await store.lookup(request.scope["token_meter"], job_id)
        return JSONResponse(view, headers=PRIVATE)

    @api.delete("/v1/jobs/{job_id}")
    @endpoint
    async def cancel(request: Request, job_id: str) -> JSONResponse:
        view, _, _ = await store.lookup(
            request.scope["token_meter"], job_id, cancel=True
        )
        pending = view["status"] == "cancelling"
        if pending:
            request.scope["job_queue"].cancel(job_id)
        return JSONResponse(view, status_code=202 if pending else 200, headers=PRIVATE)

    @api.get("/v1/jobs/{job_id}/result")
    @endpoint
    async def result(request: Request, job_id: str) -> Response:
        return await read_result(request, job_id)

    conversations.install(api, endpoint)
    response_store.install(api, endpoint)
    batches.install(api, submission, endpoint, result)
    videos.install(api, submission, endpoint, read_result)

    @api.get("/v1/jobs/{job_id}/events")
    @endpoint
    async def events(request: Request, job_id: str) -> StreamingResponse:
        meter = request.scope["token_meter"]
        view, _, _ = await store.lookup(meter, job_id)
        return StreamingResponse(
            changes(meter, view, request.scope["job_queue"]),
            media_type="text/event-stream",
            headers={**PRIVATE, "X-Accel-Buffering": "no"},
        )

    return submission

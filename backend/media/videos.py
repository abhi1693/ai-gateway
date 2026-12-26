"""Asynchronous text-to-video over the shared inference queue."""

import asyncio
import base64
import json
import math
import re
from typing import TYPE_CHECKING, Any, Protocol

from api import queue_pages
from concurrency.async_work import compute
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from jobs.job_submission import PRIVATE, JobSubmission
from media import content_files, uploads
from media.video_delivery import LIMIT, PATH
from protocols.chat_protocol import bounded_body, failure, media_type, parse
from protocols.contracts import unique_object
from sqlmodel import col
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.datastructures import FormData
from storage import job_store as store
from storage.database import InferenceJob as Job

if TYPE_CHECKING:
    from storage.response_store import Endpoint


class ReadResult(Protocol):
    async def __call__(
        self, request: Request, job_id: str, *, video: bool
    ) -> Response: ...


STATES = {"running": "in_progress", "succeeded": "completed", "interrupted": "failed"}


def add_duration(fields: dict[str, Any], options: dict[str, str | int]) -> None:
    if "seconds" not in fields and "duration" not in fields:
        return
    if "seconds" in fields and "duration" in fields:
        raise ValueError
    seconds = fields.get("seconds", fields.get("duration"))
    if isinstance(seconds, str) and re.fullmatch(r"(?a)[1-9]\d{0,3}", seconds):
        seconds = int(seconds)
    if not content_files.video_duration(seconds):
        raise ValueError
    options["duration"] = seconds


def add_aspect_ratio(fields: dict[str, Any], options: dict[str, str | int]) -> None:
    if "size" in fields:
        size = fields["size"]
        if (
            "aspect_ratio" in fields
            or not isinstance(size, str)
            or not re.fullmatch(r"(?a)[1-9]\d{0,3}x[1-9]\d{0,3}", size)
        ):
            raise ValueError
        w, h = map(int, size.split("x"))
        divisor = math.gcd(w, h)
        options["aspect_ratio"] = f"{w // divisor}:{h // divisor}"
    elif "aspect_ratio" in fields:
        options["aspect_ratio"] = fields["aspect_ratio"]


def prepare(fields: object) -> dict[str, Any]:
    if not isinstance(fields, dict) or fields.keys() - {
        "model",
        "prompt",
        "seconds",
        "duration",
        "size",
        "aspect_ratio",
    }:
        raise ValueError
    for key in ("model", "prompt"):
        if not isinstance(fields.get(key), str) or not fields[key].strip():
            raise ValueError
    options: dict[str, str | int] = {}
    add_duration(fields, options)
    add_aspect_ratio(fields, options)
    body = {
        "model": fields["model"],
        "messages": [{"role": "user", "content": fields["prompt"]}],
        "modalities": ["video"],
        "include_input": False,
    }
    if options:
        body["video"] = options
    return parse(json.dumps(body, ensure_ascii=False).encode())


def form_body(form: FormData) -> dict[str, Any]:
    return prepare(unique_object(form.multi_items()))


def json_body(raw: bytes) -> dict[str, Any]:
    return prepare(json.loads(raw, object_pairs_hook=unique_object))


def identifier(value: str) -> str:
    match = re.fullmatch("video_([a-f0-9]{32})", value)
    if not match:
        raise HTTPException(404, "video_not_found")
    return match[1]


def describe(view: dict[str, Any], job: Job) -> dict[str, Any]:
    status = view["status"]
    data: dict[str, Any] = {
        "id": "video_" + job.id,
        "object": "video",
        "model": job.target,
        "created_at": view["created_at"],
        "status": STATES.get(status, status),
        "progress": 100 if status == "succeeded" else 0,
    }
    for key in ("expires_at", "error", "trace_id"):
        if key in view:
            data[key] = view[key]
    if status == "succeeded":
        data["completed_at"] = view.get("finished_at")
    options = job.video_options or {}
    if "duration" in options:
        data["seconds"] = str(options["duration"])
    if "aspect_ratio" in options:
        data["aspect_ratio"] = options["aspect_ratio"]
    return data


def mp4(job: Job, encrypted: bytes) -> bytes:
    result = json.loads(store.decrypt(job, "response", encrypted))
    url = result["choices"][0]["message"]["videos"][0]["video_url"]["url"]
    prefix = "data:video/mp4;base64,"
    if not isinstance(url, str) or not url.startswith(prefix):
        raise ValueError
    raw = base64.b64decode(url[len(prefix) :], validate=True)
    if not 0 < len(raw) <= LIMIT:
        raise ValueError
    return raw


async def request_body(request: Request) -> dict[str, Any] | None:
    stream = bounded_body(request, content_files.TEXT_LIMIT)
    if media_type(request) == "multipart/form-data":
        return await uploads.multipart(request.headers, stream, form_body, max_files=0)
    if media_type(request) == "application/json":
        return await compute(json_body, b"".join([part async for part in stream]))
    return None


async def _submission_body(request: Request) -> dict[str, Any] | JSONResponse:
    if request.scope["job_queue"].stopping:
        return failure(503, "job_queue_stopping")
    try:
        async with asyncio.timeout(15):
            body = await request_body(request)
            if body is None:
                return failure(415, "expected_json_or_multipart")
            return body
    except TimeoutError:
        return failure(408, "request_timeout")
    except OverflowError:
        return failure(413, "request_too_large")
    except content_files.FileProblem as exc:
        return failure(400, content_files.problem_code(exc))
    except (ValueError, RecursionError):
        return failure(400, "invalid_video_request")


def install(
    api: FastAPI,
    submission: JobSubmission,
    endpoint: "Endpoint",
    read_result: ReadResult,
) -> None:
    @endpoint
    async def create(request: Request) -> JSONResponse:
        body = await _submission_body(request)
        if isinstance(body, JSONResponse):
            return body
        view = await submission.create(request, body, request.headers)
        view, _, job = await store.lookup(
            request.scope["token_meter"], view["id"], video=True
        )
        data = describe(view, job)
        return JSONResponse(
            data,
            status_code=202 if view["status"] in store.PENDING else 200,
            headers={**PRIVATE, "Location": PATH + "/" + data["id"]},
        )

    api.add_api_route(
        PATH, create, methods=["POST"], max_body_size=content_files.TEXT_LIMIT
    )

    @api.get(PATH)
    @endpoint
    async def listing(request: Request) -> JSONResponse:
        meter = request.scope["token_meter"]
        async with AsyncSession(meter.engine) as session, session.begin():
            await store.authorize(session, meter)
            query = store.scoped(meter).where(col(Job.video_options).is_not(None))
            rows, more = await queue_pages.page(
                session,
                query,
                Job,
                request.query_params,
                identifier=identifier,
                missing="video_not_found",
            )
            data = [describe(store.describe(job), job) for job in rows]
            return JSONResponse(queue_pages.listing(data, more), headers=PRIVATE)

    missing = {"description": "Video not found."}

    @api.get(PATH + "/{video_id}", responses={404: missing})
    @api.delete(
        PATH + "/{video_id}",
        responses={404: missing, 202: {"description": "Cancellation is pending."}},
    )
    @endpoint
    async def status(request: Request, video_id: str) -> JSONResponse:
        key = identifier(video_id)
        cancel = request.method == "DELETE"
        view, _, job = await store.lookup(
            request.scope["token_meter"], key, video=True, cancel=cancel
        )
        pending = cancel and view["status"] == "cancelling"
        if pending:
            request.scope["job_queue"].cancel(key)
        return JSONResponse(
            describe(view, job), status_code=202 if pending else 200, headers=PRIVATE
        )

    @api.get(
        PATH + "/{video_id}/content",
        responses={400: {"description": "Unsupported video variant."}, 404: missing},
    )
    @endpoint
    async def content(request: Request, video_id: str) -> Response:
        if request.query_params.get("variant", "video") != "video":
            return failure(400, "invalid_video_request")
        return await read_result(request, identifier(video_id), video=True)

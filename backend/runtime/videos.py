"""Asynchronous text-to-video over the shared inference queue."""

import asyncio
import base64
import json
import math
import re

import content_files
import job_store as store
import uploads
from async_work import compute
from chat_protocol import bounded_body, failure, media_type, parse
from contracts import unique_object
from database import InferenceJob as Job
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from job_submission import PRIVATE
from sqlalchemy import tuple_
from sqlmodel.ext.asyncio.session import AsyncSession
from video_delivery import LIMIT, PATH

STATES = {"running": "in_progress", "succeeded": "completed", "interrupted": "failed"}


def prepare(fields):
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
    options = {}
    if "seconds" in fields or "duration" in fields:
        if "seconds" in fields and "duration" in fields:
            raise ValueError
        seconds = fields.get("seconds", fields.get("duration"))
        if isinstance(seconds, str) and re.fullmatch("[1-9][0-9]{0,3}", seconds):
            seconds = int(seconds)
        if not content_files.video_duration(seconds):
            raise ValueError
        options["duration"] = seconds
    if "size" in fields:
        size = fields["size"]
        if (
            "aspect_ratio" in fields
            or not isinstance(size, str)
            or not re.fullmatch("[1-9][0-9]{0,3}x[1-9][0-9]{0,3}", size)
        ):
            raise ValueError
        w, h = map(int, size.split("x"))
        divisor = math.gcd(w, h)
        options["aspect_ratio"] = f"{w // divisor}:{h // divisor}"
    elif "aspect_ratio" in fields:
        options["aspect_ratio"] = fields["aspect_ratio"]
    body = {
        "model": fields["model"],
        "messages": [{"role": "user", "content": fields["prompt"]}],
        "modalities": ["video"],
        "include_input": False,
    }
    if options:
        body["video"] = options
    return parse(json.dumps(body, ensure_ascii=False).encode())


def form_body(form):
    return prepare(unique_object(form.multi_items()))


def json_body(raw):
    return prepare(json.loads(raw, object_pairs_hook=unique_object))


def identifier(value):
    match = re.fullmatch("video_([a-f0-9]{32})", value)
    if not match:
        raise HTTPException(404, "video_not_found")
    return match[1]


def describe(view, job):
    status = view["status"]
    data = {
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
    if "duration" in job.video_options:
        data["seconds"] = str(job.video_options["duration"])
    if "aspect_ratio" in job.video_options:
        data["aspect_ratio"] = job.video_options["aspect_ratio"]
    return data


def mp4(job, encrypted):
    result = json.loads(store.decrypt(job, "response", encrypted))
    url = result["choices"][0]["message"]["videos"][0]["video_url"]["url"]
    prefix = "data:video/mp4;base64,"
    if not isinstance(url, str) or not url.startswith(prefix):
        raise ValueError
    raw = base64.b64decode(url[len(prefix) :], validate=True)
    if not 0 < len(raw) <= LIMIT:
        raise ValueError
    return raw


def install(api, submission, endpoint, read_result):
    @api.post(PATH, max_body_size=content_files.TEXT_LIMIT)
    @endpoint
    async def create(request: Request):
        if request.scope["job_queue"].stopping:
            return failure(503, "job_queue_stopping")
        stream = bounded_body(request, content_files.TEXT_LIMIT)
        try:
            async with asyncio.timeout(15):
                if media_type(request) == "multipart/form-data":
                    body = await uploads.multipart(
                        request.headers, stream, form_body, max_files=0
                    )
                elif media_type(request) == "application/json":
                    body = await compute(
                        json_body, b"".join([part async for part in stream])
                    )
                else:
                    return failure(415, "expected_json_or_multipart")
        except TimeoutError:
            return failure(408, "request_timeout")
        except OverflowError:
            return failure(413, "request_too_large")
        except content_files.FileProblem as exc:
            return failure(400, str(exc))
        except (ValueError, RecursionError):
            return failure(400, "invalid_video_request")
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

    @api.get(PATH)
    @endpoint
    async def listing(request: Request):
        meter = request.scope["token_meter"]
        params = request.query_params
        order = params.get("order", "desc")
        limit = params.get("limit", "50")
        if order not in ("asc", "desc") or not re.fullmatch("[1-9][0-9]?|100", limit):
            return failure(400, "invalid_request")
        limit = int(limit)
        async with AsyncSession(meter.engine) as session, session.begin():
            await store.authorize(session, meter)
            query = store.scoped(meter).where(Job.video_options.is_not(None))
            if "after" in params:
                cursor = (
                    await session.exec(
                        query.where(Job.id == identifier(params["after"]))
                    )
                ).first()
                if cursor is None:
                    raise HTTPException(404, "video_not_found")
                key = tuple_(Job.created, Job.id)
                point = (cursor.created, cursor.id)
                query = query.where(key < point if order == "desc" else key > point)
            sort = (
                (Job.created.desc(), Job.id.desc())
                if order == "desc"
                else (Job.created, Job.id)
            )
            rows = (await session.exec(query.order_by(*sort).limit(limit + 1))).all()
            data = [describe(store.describe(job), job) for job in rows[:limit]]
            return JSONResponse(
                {
                    "object": "list",
                    "data": data,
                    "has_more": len(rows) > limit,
                    "first_id": data[0]["id"] if data else None,
                    "last_id": data[-1]["id"] if data else None,
                },
                headers=PRIVATE,
            )

    @api.get(PATH + "/{video_id}")
    @api.delete(PATH + "/{video_id}")
    @endpoint
    async def status(request: Request, video_id: str):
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

    @api.get(PATH + "/{video_id}/content")
    @endpoint
    async def content(request: Request, video_id: str):
        if request.query_params.get("variant", "video") != "video":
            return failure(400, "invalid_video_request")
        return await read_result(request, identifier(video_id), video=True)

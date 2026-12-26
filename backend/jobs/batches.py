"""Asynchronous chat batches run through the same admission path as individual jobs."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from concurrency.async_work import compute
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from inference.execution import dedupe_key
from jobs import batch_uploads, message_batches
from jobs.job_submission import PRIVATE, JobSubmission
from media import content_files, uploads
from protocols.chat_protocol import (
    bounded_body,
    failure,
    is_json_request,
    parse,
    read_bounded_body,
)
from protocols.contracts import unique_object
from protocols.router_json import render
from starlette.datastructures import FormData, UploadFile
from storage import batch_store as store
from storage import job_store
from storage.database import InferenceJob

JSONL_MEDIA_TYPE = "application/jsonl"

CHAT = "/v1/chat/completions"
MAX_ITEMS = 100


type Payload = dict[str, Any]


def lines(raw: bytes) -> list[object]:
    rows = raw.splitlines()
    if not 1 <= len(rows) <= MAX_ITEMS:
        raise ValueError
    return [json.loads(row, object_pairs_hook=unique_object) for row in rows]


def upload(form: FormData) -> bytes:
    file = form.get("file")
    if (
        len(form.multi_items()) != 2
        or form.get("purpose") != "batch"
        or not isinstance(file, UploadFile)
    ):
        raise ValueError
    raw = file.file.read()
    lines(raw)
    return raw


def envelope(raw: bytes, *, messages: bool = False) -> Payload:
    data = json.loads(raw, object_pairs_hook=unique_object)
    if messages:
        return message_batches.envelope(data, MAX_ITEMS)
    if (
        not isinstance(data, dict)
        or data.keys() - {"endpoint", "completion_window", "input_file_id", "requests"}
        or data.get("endpoint", CHAT) != CHAT
        or data.get("completion_window", "24h") != "24h"
        or ("input_file_id" in data) == ("requests" in data)
    ):
        raise ValueError
    if "input_file_id" in data and (
        not isinstance(data["input_file_id"], str)
        or not data["input_file_id"].startswith("file-")
    ):
        raise ValueError
    return data


def validate(
    rows: object, request: Request, submission: JobSubmission
) -> list[store.BatchItem]:
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ITEMS:
        raise ValueError
    seen = set()
    items = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.keys() - {"method", "url", "body", "custom_id"}
            or row.get("method", "POST") != "POST"
            or row.get("url", CHAT) != CHAT
        ):
            raise ValueError
        custom = row.get("custom_id")
        if (
            not isinstance(custom, str)
            or not custom.strip()
            or not custom.isprintable()
            or len(custom) > 128
            or custom in seen
        ):
            raise HTTPException(400, "invalid_batch_custom_id")
        seen.add(custom)
        body = parse(
            json.dumps(row.get("body"), ensure_ascii=False, allow_nan=False).encode()
        )
        body.setdefault("include_input", False)
        target, saved = submission.validate(request, body, request.headers)
        items.append((custom, body, target, saved))
    return items


def listing(rows: Sequence[InferenceJob]) -> list[Payload]:
    groups: dict[str | None, list[InferenceJob]] = {}
    for job in rows:
        groups.setdefault(job.group_id, []).append(job)
    return [store.describe(group) for group in groups.values()]


def output_line(item: Payload, raw: bytes | memoryview) -> bytes:
    return (
        render(
            {
                "id": item["job_id"],
                "custom_id": item["custom_id"],
                "response": {"status_code": 200, "body": json.loads(bytes(raw))},
                "error": None,
            }
        )
        + b"\n"
    )


async def _create_file(request: Request) -> JSONResponse:
    if (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
        != "multipart/form-data"
    ):
        return failure(415, "invalid_batch_file")
    try:
        async with asyncio.timeout(15):
            raw = await uploads.multipart(
                request.headers,
                bounded_body(request, content_files.WIRE_LIMIT),
                upload,
                max_files=1,
            )
    except OverflowError:
        return failure(413, "request_too_large")
    except (ValueError, TypeError, TimeoutError, RecursionError):
        return failure(400, "invalid_batch_file")
    row = await store.save_file(request.scope["token_meter"], raw)
    return JSONResponse(store.describe_file(row, len(raw)), headers=PRIVATE)


async def _submit_batch(request: Request, submission: JobSubmission) -> JSONResponse:
    queue = request.scope["job_queue"]
    meter = request.scope["token_meter"]
    if queue.stopping:
        return failure(503, "job_queue_stopping")
    if not is_json_request(request):
        return failure(415, "expected_json")
    try:
        async with asyncio.timeout(15):
            raw = await read_bounded_body(request, content_files.WIRE_LIMIT)
        messages = request.url.path.endswith(message_batches.PATH)
        data = await compute(envelope, raw, messages=messages)
        file_id = data.get("input_file_id")
        rows = (
            await compute(lines, await store.input_file(meter, file_id))
            if file_id
            else data["requests"]
        )
        items = await compute(validate, rows, request, submission)
        jobs = await compute(
            store.prepare,
            meter,
            items,
            dedupe_key(meter, request.headers),
            queue.settings.jobs_queue_ttl_seconds,
            file_id,
            prefix=message_batches.PREFIX if messages else "batch",
        )
    except OverflowError:
        return failure(413, "request_too_large")
    except content_files.FileProblem as exc:
        return failure(400, content_files.problem_code(exc))
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        TimeoutError,
        RecursionError,
    ):
        return failure(400, "invalid_batch_request")
    saved, created = await job_store.enqueue_many(
        meter, jobs, queue.settings.jobs_max_pending
    )
    queue.record("submitted" if created else "replayed")
    if created:
        queue.wake.set()
    if messages:
        view = await compute(message_batches.describe, saved)
        return JSONResponse(
            view,
            headers={
                **PRIVATE,
                "Location": message_batches.PATH + "/" + view["id"],
            },
        )
    view = await compute(store.describe, saved)
    return JSONResponse(
        view, headers={**PRIVATE, "Location": "/v1/batches/" + view["id"]}
    )


async def _stream_results(
    request: Request, items: list[Payload], result: message_batches.Result
) -> AsyncIterator[bytes]:
    for item in items:
        if item["status"] != "succeeded":
            continue
        # Reauthorize each result and avoid loading the whole batch into memory.
        response = await result(request, job_id=item["job_id"])
        if response.status_code != 200:
            return
        yield await compute(output_line, item, response.body)


async def _download(
    request: Request, file_id: str, result: message_batches.Result
) -> Response:
    meter = request.scope["token_meter"]
    if not file_id.startswith(("file-out-batch_", "file-err-batch_")):
        raw = await store.input_file(meter, file_id)
        return Response(raw, media_type=JSONL_MEDIA_TYPE, headers=PRIVATE)
    rows = await store.groups(meter, file_id.split("-", 2)[2])
    view = await compute(store.describe, rows)
    if file_id not in (view["output_file_id"], view["error_file_id"]):
        return failure(404, "file_not_found")
    success = file_id == view["output_file_id"]

    if not success:
        failures = b"".join(
            render(
                {
                    "id": i["job_id"],
                    "custom_id": i["custom_id"],
                    "response": None,
                    "error": i["error"],
                }
            )
            + b"\n"
            for i in view["items"]
            if "error" in i
        )
        return Response(failures, media_type=JSONL_MEDIA_TYPE, headers=PRIVATE)

    return StreamingResponse(
        _stream_results(request, view["items"], result),
        media_type=JSONL_MEDIA_TYPE,
        headers=PRIVATE,
    )


def install(
    api: FastAPI,
    submission: JobSubmission,
    endpoint: Callable[[batch_uploads.Handler], batch_uploads.Handler],
    result: message_batches.Result,
) -> None:
    batch_uploads.install(api, endpoint, lines)

    @api.post("/v1/files", max_body_size=content_files.WIRE_LIMIT)
    @endpoint
    async def create_file(request: Request) -> JSONResponse:
        return await _create_file(request)

    @api.get("/v1/files")
    @endpoint
    async def list_files(request: Request) -> JSONResponse:
        return JSONResponse(
            await store.file_metadata(
                request.scope["token_meter"], request.query_params
            ),
            headers=PRIVATE,
        )

    @api.get("/v1/files/{file_id}")
    @endpoint
    async def retrieve_file(request: Request, file_id: str) -> JSONResponse:
        return JSONResponse(
            await store.file_metadata(
                request.scope["token_meter"], request.query_params, file_id
            ),
            headers=PRIVATE,
        )

    @api.delete("/v1/files/{file_id}")
    @endpoint
    async def delete_file(request: Request, file_id: str) -> JSONResponse:
        await store.input_file(request.scope["token_meter"], file_id, remove=True)
        return JSONResponse(
            {"id": file_id, "object": "file", "deleted": True}, headers=PRIVATE
        )

    message_batches.install(api, endpoint, result)

    @api.post(message_batches.PATH, max_body_size=content_files.WIRE_LIMIT)
    @api.post("/v1/batches", max_body_size=content_files.WIRE_LIMIT)
    @endpoint
    async def submit(request: Request) -> JSONResponse:
        return await _submit_batch(request, submission)

    @api.get("/v1/batches")
    @endpoint
    async def recent(request: Request) -> JSONResponse:
        rows = await store.groups(request.scope["token_meter"])
        return JSONResponse(
            {"object": "list", "data": await compute(listing, rows)}, headers=PRIVATE
        )

    @api.get("/v1/batches/{batch_id}")
    @endpoint
    async def retrieve(request: Request, batch_id: str) -> JSONResponse:
        jobs = await store.groups(request.scope["token_meter"], batch_id)
        return JSONResponse(await compute(store.describe, jobs), headers=PRIVATE)

    @api.post("/v1/batches/{batch_id}/cancel")
    @endpoint
    async def cancel(request: Request, batch_id: str) -> JSONResponse:
        jobs = await store.groups(request.scope["token_meter"], batch_id, cancel=True)
        for job in jobs:
            if job.status == "cancelling":
                request.scope["job_queue"].cancel(job.id)
        return JSONResponse(await compute(store.describe, jobs), headers=PRIVATE)

    @api.get("/v1/files/{file_id}/content")
    @endpoint
    async def content(request: Request, file_id: str) -> Response:
        return await _download(request, file_id, result)

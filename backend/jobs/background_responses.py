"""Expose encrypted inference jobs through the Responses lifecycle."""

import json
from typing import TYPE_CHECKING

from concurrency.async_work import compute
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from protocols.base import Payload
from protocols.chat_protocol import failure
from protocols.router_json import render
from starlette.datastructures import QueryParams
from storage import job_store, response_store
from storage.database import InferenceJob

if TYPE_CHECKING:
    from identity.token_policy import Meter


def _saved_response(job: InferenceJob, encrypted: bytes) -> Payload:
    body = json.loads(job_store.decrypt(job, "response", encrypted))
    if not isinstance(body, dict):
        raise TypeError("Expected a stored response object")
    return body


def encode(
    job: InferenceJob,
    view: Payload,
    encrypted: bytes | None,
    params: QueryParams | None,
) -> bytes:
    if params is not None:
        _, raw = job_store.unpack(job)
        items = response_store.snapshot(json.loads(raw)["input"], response_id=job.id)
        return response_store.input_page(items, params)
    if encrypted is not None:
        body = _saved_response(job, encrypted)
    else:
        status = {
            "queued": "queued",
            "running": "in_progress",
            "cancelling": "in_progress",
            "cancelled": "cancelled",
        }.get(view["status"], "failed")
        error = None
        if status == "failed":
            error = {
                "code": "server_error",
                "message": view.get("error", {}).get("code", "job_failed"),
            }
        body = {
            "status": status,
            "output": [],
            "model": job.target,
            "error": error,
            "usage": None,
        }
    body.update(
        id=job.group_id,
        object="response",
        created_at=view["created_at"],
        background=True,
        store=True,
    )
    return render(body)


def unpack_previous(
    job: InferenceJob, encrypted: bytes
) -> tuple[Payload, list[Payload]]:
    _, raw = job_store.unpack(job)
    body = _saved_response(job, encrypted)
    return body, response_store.snapshot(json.loads(raw)["input"], response_id=job.id)


async def previous(meter: "Meter", key: str) -> tuple[Payload, list[Payload]]:
    identifier = key.removeprefix("resp_bg_")
    view, encrypted, job = await job_store.lookup(
        meter, identifier, background=True, inputs=True, result=True
    )
    if view["status"] == "expired":
        raise HTTPException(404, "response_not_found")
    if encrypted is None:
        raise HTTPException(409, "response_not_completed")
    try:
        saved = await compute(unpack_previous, job, encrypted)
    except (InvalidToken, ValueError, KeyError, TypeError):
        raise HTTPException(503, "response_unavailable") from None
    current, _, _ = await job_store.lookup(meter, identifier, background=True)
    if current["status"] != "succeeded":
        raise HTTPException(404, "response_not_found")
    return saved


async def resource(request: Request, key: str) -> Response:
    meter = request.scope["token_meter"]
    identifier = key.removeprefix("resp_bg_")
    path = request.url.path
    inputs = path.endswith("/input_items")
    cancel = path.endswith("/cancel")
    remove = request.method == "DELETE"
    if request.query_params and not inputs:
        return failure(400, "unsupported_response_options")
    view, encrypted, job = await job_store.lookup(
        meter,
        identifier,
        background=True,
        inputs=inputs,
        result=not (remove or inputs),
        cancel=cancel,
        remove=remove,
    )
    if remove:
        return JSONResponse(
            {"id": key, "object": "response.deleted", "deleted": True},
            headers=response_store.PRIVATE,
        )
    if cancel and view["status"] == "cancelling":
        request.scope["job_queue"].cancel(identifier)
    if view["status"] == "expired":
        return failure(404, "response_not_found")
    try:
        data = await compute(
            encode, job, view, encrypted, request.query_params if inputs else None
        )
    except (InvalidToken, ValueError, KeyError, TypeError):
        return failure(503, "response_unavailable")
    if inputs or encrypted is not None:
        current, _, _ = await job_store.lookup(meter, identifier, background=True)
        if current["status"] == "expired":
            return failure(404, "response_not_found")
    return Response(
        data,
        media_type="application/json",
        headers={**response_store.PRIVATE, "Location": "/v1/responses/" + key},
    )

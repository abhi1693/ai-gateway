"""Anthropic Message Batches wire format over gateway job groups."""

import json
import re
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from concurrency.async_work import compute
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from jobs.batch_uploads import Handler
from jobs.job_submission import PRIVATE
from protocols import registry
from protocols.chat_protocol import failure
from protocols.router_json import render
from storage import batch_store as store
from storage import job_store
from storage.database import InferenceJob

PATH = "/v1/messages/batches"
PREFIX = "msgbatch"
RESOURCE = PATH + "/{batch_id}"
FIELDS = {
    "model",
    "system",
    "messages",
    "max_tokens",
    "temperature",
    "top_p",
    "stop_sequences",
    "stream",
}


type Payload = dict[str, Any]


class Result(Protocol):
    async def __call__(self, request: Request, *, job_id: str) -> Response: ...


def translate(params: object) -> Payload:
    if (
        not isinstance(params, dict)
        or params.keys() - FIELDS
        or params.get("stream", False) is not False
        or type(params.get("max_tokens")) is not int
        or params["max_tokens"] <= 0
        or not isinstance(params.get("messages"), list)
        or not params["messages"]
    ):
        raise ValueError
    for message in params["messages"]:
        if message.get("role") not in ("user", "assistant") or message.keys() != {
            "role",
            "content",
        }:
            raise ValueError
        content = message["content"]
        if not isinstance(content, str) and (
            not isinstance(content, list)
            or not content
            or any(block["type"] not in ("text", "image") for block in content)
        ):
            raise ValueError
    base = {k: v for k, v in params.items() if k not in ("temperature", "top_p")}
    _, body = registry.parse(base, "messages", None)
    for name in ("temperature", "top_p"):
        if name in params:
            if type(params[name]) not in (int, float) or not 0 <= params[name] <= 1:
                raise ValueError
            body[name] = params[name]
    return body


def envelope(data: object, limit: int) -> Payload:
    if (
        not isinstance(data, dict)
        or data.keys() != {"requests"}
        or not isinstance(data["requests"], list)
        or not 1 <= len(data["requests"]) <= limit
    ):
        raise ValueError
    rows = []
    for row in data["requests"]:
        if not isinstance(row, dict) or row.keys() != {"custom_id", "params"}:
            raise ValueError
        custom = row["custom_id"]
        if not isinstance(custom, str) or not re.fullmatch(
            "[a-zA-Z0-9_-]{1,64}", custom
        ):
            raise HTTPException(400, "invalid_batch_custom_id")
        rows.append({"custom_id": custom, "body": translate(row["params"])})
    return {"requests": rows}


def timestamp(value: float | None) -> str | None:
    return (
        datetime.fromtimestamp(value, UTC).isoformat().replace("+00:00", "Z")
        if value is not None
        else None
    )


def state(status: str) -> str:
    if status in job_store.PENDING:
        return "processing"
    return {
        "succeeded": "succeeded",
        "cancelled": "canceled",
        "expired": "expired",
    }.get(status, "errored")


def describe(rows: Sequence[InferenceJob]) -> Payload:
    view = store.describe(rows)
    counts = dict.fromkeys(
        ("processing", "succeeded", "errored", "canceled", "expired"), 0
    )
    for entry in view["items"]:
        counts[state(entry["status"])] += 1
    counts["expired"] += view["request_counts"]["total"] - len(view["items"])
    ended = not counts["processing"]
    canceled = [j.finished for j in rows if j.status == "cancelled" and j.finished]
    if ended:
        processing_status = "ended"
    else:
        processing_status = (
            "canceling" if view["status"] == "cancelling" else "in_progress"
        )
    return {
        "type": "message_batch",
        "id": view["id"],
        "processing_status": processing_status,
        "request_counts": counts,
        "created_at": timestamp(min(j.created for j in rows)),
        "ended_at": (
            timestamp(max(j.finished or j.deadline for j in rows)) if ended else None
        ),
        "expires_at": timestamp(min(j.expires or j.deadline for j in rows)),
        "cancel_initiated_at": timestamp(min(canceled, default=None)),
        "archived_at": None,
        "results_url": PATH + "/" + view["id"] + "/results" if ended else None,
    }


def message(raw: bytes | memoryview, key: str) -> Payload:
    body = json.loads(bytes(raw))
    choice = body["choices"][0]
    text = choice["message"]["content"]
    if not isinstance(text, str):
        raise TypeError
    usage = body.get("usage") or {}
    return {
        "id": "msg_" + key,
        "type": "message",
        "role": "assistant",
        "model": body["model"],
        "content": [{"type": "text", "text": text}],
        "stop_reason": {"length": "max_tokens", "content_filter": "refusal"}.get(
            choice.get("finish_reason"), "end_turn"
        ),
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        },
    }


def result_line(entry: Payload, response: Response | None) -> bytes:
    kind = state(entry["status"])
    result: Payload = {"type": kind}
    if kind == "succeeded":
        assert response is not None
        if response.status_code != 200:
            result = {"type": "expired" if response.status_code == 410 else "errored"}
        else:
            try:
                result["message"] = message(response.body, entry["job_id"])
            except (KeyError, TypeError, IndexError, ValueError, AttributeError):
                result = {"type": "errored"}
    if result["type"] == "errored":
        error = entry.get("error", {})
        result["error"] = {
            "type": "error",
            "error": {
                "type": (
                    "invalid_request_error"
                    if error.get("status") == 400
                    else "api_error"
                ),
                "message": error.get("code", "job_result_unavailable"),
            },
        }
    return render({"custom_id": entry["custom_id"], "result": result}) + b"\n"


def install(
    api: FastAPI, endpoint: Callable[[Handler], Handler], result: Result
) -> None:
    @api.get(PATH)
    @endpoint
    async def listing(request: Request) -> JSONResponse:
        params = request.query_params
        limit = params.get("limit", "20")
        if not re.fullmatch(r"(?a)[1-9]\d?|100", limit) or (
            "before_id" in params and "after_id" in params
        ):
            return failure(400, "invalid_request")
        cursor = params.get("after_id", params.get("before_id"))
        if cursor is not None and not re.fullmatch("msgbatch_[a-f0-9]{32}", cursor):
            return failure(404, "batch_not_found")
        groups, more = await store.page(
            request.scope["token_meter"],
            PREFIX,
            int(limit),
            cursor,
            "before_id" in params,
        )
        data = await compute(lambda: [describe(group) for group in groups])
        return JSONResponse(
            {
                "data": data,
                "has_more": more,
                "first_id": data[0]["id"] if data else None,
                "last_id": data[-1]["id"] if data else None,
            },
            headers=PRIVATE,
        )

    @api.get(RESOURCE)
    @api.delete(RESOURCE)
    @api.post(RESOURCE + "/cancel")
    @endpoint
    async def resource(request: Request, batch_id: str) -> JSONResponse:
        cancel = request.method == "POST"
        remove = request.method == "DELETE"
        rows = await store.groups(
            request.scope["token_meter"],
            batch_id,
            prefix=PREFIX,
            cancel=cancel,
            remove=remove,
        )
        if remove:
            return JSONResponse(
                {
                    "type": "message_batch_deleted",
                    "message_batch_id": batch_id,
                    "id": batch_id,
                },
                headers=PRIVATE,
            )
        if cancel:
            for job in rows:
                if job.status == "cancelling":
                    request.scope["job_queue"].cancel(job.id)
        return JSONResponse(await compute(describe, rows), headers=PRIVATE)

    @api.get(RESOURCE + "/results")
    @endpoint
    async def results(request: Request, batch_id: str) -> Response:
        rows = await store.groups(request.scope["token_meter"], batch_id, prefix=PREFIX)
        view = await compute(store.describe, rows)
        if any(i["status"] in job_store.PENDING for i in view["items"]):
            return failure(409, "batch_in_progress")

        async def stream() -> AsyncIterator[bytes]:
            for entry in view["items"]:
                response = None
                if entry["status"] == "succeeded":
                    response = await result(request, job_id=entry["job_id"])
                    if response.status_code in (401, 403, 404, 409):
                        return
                yield await compute(result_line, entry, response)

        return StreamingResponse(
            stream(), media_type="application/x-jsonl", headers=PRIVATE
        )

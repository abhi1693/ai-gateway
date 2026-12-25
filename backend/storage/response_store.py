"""Short-lived encrypted responses and conversations scoped to gateway credentials."""

import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from api import queue_pages
from concurrency.async_work import compute
from costs import journal
from cryptography.fernet import InvalidToken
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from media import content_files
from protocols.base import Payload
from protocols.chat_protocol import failure
from protocols.history import PREFIXES, generated_items, history
from protocols.router_json import render
from sqlalchemy import delete, inspect, update
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.datastructures import QueryParams
from storage import database as db
from storage import job_store
from storage.database import StoredResponse

if TYPE_CHECKING:
    from identity.token_policy import Meter
    from sqlalchemy import ColumnElement
    from storage.conversations import Conversation

type Handler = Callable[..., Awaitable[Response]]
type Endpoint = Callable[[Handler], Handler]
type Inputs = str | list[Payload]

PRIVATE = {"Cache-Control": "no-store", "X-Should-Retry": "false"}


def identifier() -> str:
    return "resp_" + secrets.token_hex(16)


def prefix(row: StoredResponse) -> bytes:
    return (
        json.dumps(["response", row.id, row.owner, row.token_id, row.scope]).encode()
        + b"\n"
    )


def encrypt(row: StoredResponse, body: object) -> bytes:
    return db.cipher().encrypt(prefix(row) + render(body))


def decrypt(row: StoredResponse) -> bytes:
    data = db.cipher().decrypt(row.payload)
    tag = prefix(row)
    if not data.startswith(tag):
        raise InvalidToken
    return data[len(tag) :]


def new_row(meter: "Meter", key: str) -> StoredResponse:
    return StoredResponse(
        id=key,
        payload=b"",
        owner=meter.owner,
        token_id=meter.identifier,
        scope=journal.scope(meter),
        expires=time.time() + job_store.RETENTION_SECONDS,
    )


def snapshot(inputs: Inputs, *, response_id: str | None = None) -> list[Payload]:
    if isinstance(inputs, str):
        inputs = [{"role": "user", "content": inputs}]
    values: list[Payload] = []
    for value in inputs:
        kind = value.get("type", "message")
        item = {
            **value,
            "type": kind,
            "id": PREFIXES[kind]
            + (
                f"{response_id}_{len(values)}" if response_id else secrets.token_hex(16)
            ),
        }
        if kind == "message" and isinstance(item["content"], str):
            item["content"] = [{"type": "input_text", "text": item["content"]}]
        values.append(item)
    return values


def pack_response(row: StoredResponse, body: Payload, inputs: Inputs) -> bytes:
    return encrypt(row, [body, snapshot(inputs)])


async def commit(
    meter: "Meter",
    body: Payload | None = None,
    conversation: "Conversation | None" = None,
    inputs: Inputs | None = None,
) -> None:
    if body is not None:
        if inputs is None:
            raise ValueError("Stored responses require inputs")
        saved = new_row(meter, body["id"])
        saved.payload = await compute(pack_response, saved, body, inputs)
    if conversation:
        row = conversation.row
        payload = await compute(conversation.pack)
    async with AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter, read=False)
        if conversation:
            if inspect(row).transient:
                row.payload = payload
                session.add(row)
            else:
                # Compare the encrypted snapshot without locking during inference.
                query = (
                    update(StoredResponse)
                    .where(
                        *visible(meter, row.id),
                        col(StoredResponse.payload) == row.payload,
                    )
                    .values(
                        payload=payload,
                        expires=time.time() + job_store.RETENTION_SECONDS,
                    )
                    .returning(col(StoredResponse.id))
                )
                if not await session.scalar(query):
                    raise HTTPException(409, "conversation_changed")
        if body is not None:
            session.add(saved)


async def save(
    meter: "Meter | None",
    body: dict[str, Any],
    stored_id: str | None,
    conversation: "Conversation | None",
    inputs: str | list[dict[str, Any]] | None,
) -> JSONResponse | None:
    if meter is None:
        return failure(401, "invalid_api_key")
    if stored_id:
        body.update(id=stored_id, store=True)
    try:
        if conversation:
            body["conversation"] = {"id": conversation.row.id}
            conversation.complete(body["output"])
        await commit(meter, body if stored_id else None, conversation, inputs)
    except HTTPException as exc:
        return failure(exc.status_code, exc.detail)
    except SQLAlchemyError:
        return failure(503, "response_storage_unavailable")
    return None


def visible(meter: "Meter", response_id: str) -> "tuple[ColumnElement[bool],...]":
    return (col(StoredResponse.id) == response_id, *scope_filters(meter))


def scope_filters(meter: "Meter") -> "tuple[ColumnElement[bool],...]":
    return (
        col(StoredResponse.owner) == meter.owner,
        col(StoredResponse.token_id) == meter.identifier,
        col(StoredResponse.scope) == journal.scope(meter),
        col(StoredResponse.expires) > time.time(),
    )


async def remove(meter: "Meter", key: str, kind: str) -> JSONResponse:
    async with AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter, read=False)
        query = (
            delete(StoredResponse)
            .where(*visible(meter, key))
            .returning(col(StoredResponse.id))
        )
        if not await session.scalar(query):
            raise HTTPException(404, kind + "_not_found")
    return JSONResponse(
        {"id": key, "object": kind + ".deleted", "deleted": True}, headers=PRIVATE
    )


async def load(meter: "Meter", key: str, kind: str) -> tuple[StoredResponse, bytes]:
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await job_store.authorize(session, meter)
        row = await session.scalar(select(StoredResponse).where(*visible(meter, key)))
    if row is None:
        raise HTTPException(404, kind + "_not_found")
    try:
        data = await compute(decrypt, row)
    except InvalidToken:
        raise HTTPException(503, kind + "_unavailable") from None
    # Permissions, expiry and deletion may have changed during decryption.
    async with AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter)
        if not await session.scalar(
            select(StoredResponse.id).where(*visible(meter, key))
        ):
            raise HTTPException(404, kind + "_not_found")
    return row, data


def expand_input(
    body: Payload,
    saved: object,
    *,
    require_input: bool,
) -> int:
    if isinstance(saved, dict):
        raise HTTPException(404, "response_inputs_not_stored")
    if not isinstance(saved, (list, tuple)) or len(saved) != 2:
        raise HTTPException(503, "response_unavailable")
    previous, inputs = saved
    if not isinstance(previous, dict) or not isinstance(inputs, list):
        raise HTTPException(503, "response_unavailable")
    values = body.get("input")
    if values is None and not require_input:
        values = []
    if isinstance(values, str):
        values = [{"role": "user", "content": values}]
    if not isinstance(values, list) or (require_input and not values):
        raise ValueError
    try:
        outputs = generated_items(previous["output"], replay=True)
    except HTTPException:
        raise HTTPException(400, "unsupported_previous_output") from None
    if not outputs:
        raise HTTPException(400, "unsupported_previous_output")
    body["input"] = [history(x) for x in inputs] + outputs + values
    size = len(render(body))
    if size > content_files.WIRE_LIMIT:
        raise HTTPException(413, "request_too_large")
    return size


async def expand_previous(
    meter: "Meter", key: object, body: Payload, *, require_input: bool = True
) -> int:
    if not isinstance(key, str) or "conversation" in body:
        raise ValueError
    if re.fullmatch("resp_bg_[a-f0-9]{32}", key):
        from jobs import background_responses

        saved = await background_responses.previous(meter, key)
    elif re.fullmatch("resp_[a-f0-9]{32}", key):
        _, raw = await load(meter, key, "response")
        saved = await compute(json.loads, raw)
    else:
        raise ValueError
    return await compute(expand_input, body, saved, require_input=require_input)


def _valid_snapshot_items(items: object) -> bool:
    if not isinstance(items, list):
        return False
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), str)
            or not isinstance(item.get("type"), str)
        ):
            return False
        if item["type"] == "message":
            content = item.get("content")
            if not isinstance(content, list) or any(
                not isinstance(block, dict) or not isinstance(block.get("type"), str)
                for block in content
            ):
                return False
    return True


def read_response(data: bytes, params: QueryParams | None) -> bytes:
    try:
        saved = json.loads(data)
    except (ValueError, RecursionError):
        raise HTTPException(503, "response_unavailable") from None
    # Earlier response records contain only the provider envelope.
    if isinstance(saved, dict):
        if params is not None:
            raise HTTPException(404, "response_inputs_not_stored")
        return data
    if not isinstance(saved, list) or len(saved) != 2:
        raise HTTPException(503, "response_unavailable")
    body, items = saved
    if not isinstance(body, dict) or not _valid_snapshot_items(items):
        raise HTTPException(503, "response_unavailable")
    if params is None:
        return render(body)
    return input_page(items, params)


def strip_image_urls(items: list[Payload]) -> None:
    for item in items:
        if item["type"] == "message":
            for block in item["content"]:
                if block["type"] == "input_image":
                    block.pop("image_url", None)


def input_page(items: list[Payload], params: QueryParams) -> bytes:
    includes = params.getlist("include") + params.getlist("include[]")
    if any(field != "message.input_image.image_url" for field in includes):
        raise HTTPException(400, "unsupported_response_options")
    page = queue_pages.item_page(
        items,
        {k: v for k, v in params.items() if k not in ("include", "include[]")},
        "response",
    )
    if not includes:
        strip_image_urls(page["data"])
    return render(page)


async def _stored_resource(
    request: Request, response_id: str, inputs: bool
) -> Response:
    meter = request.scope["token_meter"]
    if request.method == "POST":
        return failure(400, "response_not_background")
    if request.method == "DELETE":
        return await remove(meter, response_id, "response")
    _, data = await load(meter, response_id, "response")
    data = await compute(read_response, data, request.query_params if inputs else None)
    return Response(data, media_type="application/json", headers=PRIVATE)


def install(api: FastAPI, endpoint: Endpoint) -> None:
    path = "/v1/responses/{response_id}"
    invalid = {"description": "The requested operation or options are invalid."}
    missing = {"description": "The response was not found."}
    unavailable = {"description": "The stored response is unavailable."}

    @api.post(path + "/cancel", responses={400: invalid, 404: missing})
    @api.get(
        path + "/input_items", responses={400: invalid, 404: missing, 503: unavailable}
    )
    @api.get(path, responses={400: invalid, 404: missing, 503: unavailable})
    @api.delete(path, responses={400: invalid, 404: missing})
    @endpoint
    async def resource(request: Request, response_id: str) -> Response:
        if re.fullmatch("resp_bg_[a-f0-9]{32}", response_id):
            from jobs import background_responses

            return await background_responses.resource(request, response_id)
        if not re.fullmatch("resp_[a-f0-9]{32}", response_id):
            return failure(404, "response_not_found")
        inputs = request.url.path.endswith("/input_items")
        if not inputs and request.query_params:
            return failure(400, "unsupported_response_options")
        return await _stored_resource(request, response_id, inputs)

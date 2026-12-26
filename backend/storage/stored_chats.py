"""Opt-in, token-scoped Chat Completions history across provider adapters."""

import json
import re
import secrets
import time
from collections import defaultdict
from collections.abc import Mapping
from copy import deepcopy
from typing import TYPE_CHECKING, overload

from api import queue_pages
from concurrency.async_work import LARGE, compute, json_response
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from media.content_files import WIRE_LIMIT
from protocols.base import Payload
from protocols.chat_output import Stream, stream_error
from protocols.chat_protocol import failure
from protocols.router_json import render
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar
from storage import conversations, job_store
from storage import response_store as store
from storage.database import StoredResponse as Record

if TYPE_CHECKING:
    from fastapi import FastAPI, Response
    from identity.token_policy import Meter

type Snapshot = tuple[list[Payload], dict[str, str], str]
type StoredChat = tuple[Payload, list[Payload], str]

PATH = "/v1/chat/completions"
RESOURCE = PATH + "/{completion_id}"
KIND = "chat.completion"


def capture(data: Payload) -> Snapshot:
    if not isinstance(data.get("messages"), list) or not isinstance(
        data.get("model"), str
    ):
        raise TypeError
    try:
        metadata = conversations.metadata(data.pop("metadata", None))
    except HTTPException:
        raise ValueError from None
    return deepcopy(data["messages"]), metadata, data["model"]


def pack(
    row: Record, snapshot: Snapshot, body: bytes | Payload
) -> tuple[bytes, bytes | None]:
    messages, metadata, model = snapshot
    document: Payload = json.loads(body) if isinstance(body, bytes) else body
    document.update(id=row.id, metadata=metadata, object=KIND)
    document.setdefault("created", int(time.time()))
    document.setdefault("model", model)
    encrypted = store.encrypt(row, [document, messages, model])
    return encrypted, render(document) if isinstance(body, bytes) else None


async def save(
    request: "Request",
    snapshot: Snapshot,
    response: "Response",
) -> "Response":
    meter: Meter = request.scope["token_meter"]
    row = store.new_row(
        meter, f"chatcmpl-{time.time_ns():020d}" + secrets.token_hex(16)
    )
    if isinstance(response, Stream):
        response.recording = Recording(meter, row, snapshot)
        return response
    try:
        body = await persist(meter, row, snapshot, bytes(response.body))
    except HTTPException as exc:
        return failure(exc.status_code, exc.detail)
    except SQLAlchemyError:
        return failure(503, "chat_storage_unavailable")
    response.body = body
    response.headers["content-length"] = str(len(body))
    response.headers.update(store.PRIVATE)
    return response


@overload
async def persist(
    meter: "Meter", row: Record, snapshot: Snapshot, body: bytes
) -> bytes: ...


@overload
async def persist(
    meter: "Meter", row: Record, snapshot: Snapshot, body: Payload
) -> None: ...


async def persist(
    meter: "Meter", row: Record, snapshot: Snapshot, body: bytes | Payload
) -> bytes | None:
    row.payload, raw = await compute(pack, row, snapshot, body)
    async with AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter, read=False)
        session.add(row)
    return raw


class Choice:
    """Join interleaved text and function arguments without repeated string copies."""

    def __init__(self) -> None:
        self.message: Payload = {"role": "assistant"}
        self.tools: dict[int, Payload] = {}
        self.finish: str | None = None

    def _add_tools(self, parts: list[Payload]) -> None:
        for index, part in enumerate(parts):
            tool = self.tools.setdefault(
                part.get("index", index), {"function": {"arguments": []}}
            )
            for key in ("id", "type"):
                if key in part:
                    tool[key] = part[key]
            function = part.get("function")
            if not isinstance(function, dict):
                function = {}
            if "name" in function:
                tool["function"]["name"] = function["name"]
            tool["function"]["arguments"].append(function.get("arguments", ""))

    def add(self, choice: Payload) -> None:
        self.finish = choice["finish_reason"]
        delta = choice["delta"]
        for field, value in delta.items():
            if value is None or field == "role":
                continue
            if field in ("content", "refusal"):
                self.message.setdefault(field, []).append(value)
            elif field == "tool_calls":
                self._add_tools(value)
            elif isinstance(value, list):
                self.message.setdefault(field, []).extend(value)
            else:
                self.message[field] = value

    def result(self, index: int) -> Payload:
        if not self.finish:
            raise ValueError
        for field in ("content", "refusal"):
            if field in self.message:
                self.message[field] = "".join(self.message[field])
        self.message.setdefault("content", None)
        if self.tools:
            self.message["tool_calls"] = [self.tools[i] for i in sorted(self.tools)]
            for tool in self.tools.values():
                function = tool["function"]
                function["arguments"] = "".join(function["arguments"])
        return {"index": index, "message": self.message, "finish_reason": self.finish}


class Recording:
    """Observe only public SSE frames, including alias and cache replays."""

    def __init__(self, meter: "Meter", row: Record, snapshot: Snapshot) -> None:
        self.meter = meter
        self.row = row
        self.snapshot = snapshot
        self.body: Payload = {}
        self.choices: defaultdict[int, Choice] = defaultdict(Choice)
        self.size = 0

    def append(self, raw: bytes) -> bytes:
        chunk = json.loads(raw.removeprefix(b"data: "))
        if "error" in chunk:
            return raw
        chunk["id"] = self.row.id
        self.size += len(raw)
        if self.size <= WIRE_LIMIT:
            for choice in chunk["choices"]:
                self.choices[choice["index"]].add(choice)
            self.body.update(
                {k: v for k, v in chunk.items() if k != "choices" and v is not None}
            )
        return b"data: " + render(chunk) + b"\n\n"

    def result(self) -> Payload:
        if not self.choices:
            raise ValueError
        self.body["choices"] = [self.choices[i].result(i) for i in sorted(self.choices)]
        return self.body

    async def frame(self, raw: bytes) -> bytes:
        if raw != b"data: [DONE]\n\n":
            if len(raw) >= LARGE:
                return await compute(self.append, raw)
            return self.append(raw)
        if self.size > WIRE_LIMIT:
            return stream_error(
                code="chat_storage_limit",
                status=413,
                message="Chat stream exceeded the storage limit",
            ).encode()
        try:
            body = await compute(self.result)
            await persist(self.meter, self.row, self.snapshot, body)
        except (HTTPException, SQLAlchemyError, ValueError, TypeError):
            return stream_error(
                code="chat_storage_unavailable",
                status=503,
                message="Could not save this chat completion",
            ).encode()
        return raw


def check(key: str) -> None:
    if not re.fullmatch(r"(?a)chatcmpl-\d{20}[0-9a-f]{32}", key):
        raise HTTPException(404, "chat_completion_not_found")


def unpack(raw: bytes) -> StoredChat:
    try:
        body, values, model = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        raise HTTPException(503, "chat_storage_unavailable") from None
    if not (
        isinstance(body, dict)
        and isinstance(body.get("metadata"), dict)
        and isinstance(body.get("id"), str)
        and isinstance(body.get("model"), str)
        and isinstance(values, list)
        and all(isinstance(message, dict) for message in values)
        and isinstance(model, str)
    ):
        raise HTTPException(503, "chat_storage_unavailable")
    try:
        conversations.metadata(body["metadata"])
    except HTTPException:
        raise HTTPException(503, "chat_storage_unavailable") from None
    return body, values, model


def decode(row: Record) -> StoredChat:
    try:
        return unpack(store.decrypt(row))
    except InvalidToken:
        raise HTTPException(503, "chat_storage_unavailable") from None


def page_options(params: Mapping[str, str]) -> tuple[str, int, dict[str, str]]:
    order = params.get("order", "asc")
    limit = params.get("limit", "20")
    if order not in ("asc", "desc") or not re.fullmatch(r"(?a)[1-9]\d?|100", limit):
        raise HTTPException(400, "invalid_request")
    tags = {}
    for key, value in params.items():
        if key in ("order", "limit", "after", "model"):
            continue
        match = re.fullmatch(r"metadata\[(.+)\]", key)
        if not match:
            raise HTTPException(400, "invalid_request")
        tags[match[1]] = value
    return order, int(limit), conversations.metadata(tags, error="invalid_request")


async def _collect_page(
    session: AsyncSession,
    query: SelectOfScalar[Record],
    model: str | None,
    tags: dict[str, str],
    limit: int,
) -> tuple[list[Payload], bool]:
    rows: list[Payload] = []
    total = 0
    more = False
    stream = await session.stream_scalars(query.execution_options(yield_per=1))
    try:
        async for row in stream:
            body, _, requested = await compute(decode, row)
            if model is not None and model not in (requested, body["model"]):
                continue
            if tags.items() <= body["metadata"].items():
                total += len(row.payload)
                if len(rows) == limit or (rows and total > WIRE_LIMIT):
                    more = True
                    break
                rows.append(body)
    finally:
        await stream.close()
    return rows, more


async def listing(meter: "Meter", params: Mapping[str, str]) -> Payload:
    order, limit, tags = page_options(params)
    model = params.get("model")
    query = select(Record).where(
        *store.scope_filters(meter), col(Record.id).startswith("chatcmpl-")
    )
    asc = order == "asc"
    async with AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter)
        if "after" in params:
            key = params["after"]
            check(key)
            if not await session.scalar(
                select(col(Record.id)).where(*store.visible(meter, key))
            ):
                raise HTTPException(404, "chat_completion_not_found")
            query = query.where(col(Record.id) > key if asc else col(Record.id) < key)
        query = query.order_by(col(Record.id) if asc else col(Record.id).desc())
        rows, more = await _collect_page(session, query, model, tags, limit)
    if rows:
        async with AsyncSession(meter.engine) as session, session.begin():
            await job_store.authorize(session, meter)
            ids = [entry["id"] for entry in rows]
            visible = set(
                (
                    await session.exec(
                        select(col(Record.id)).where(
                            *store.scope_filters(meter), col(Record.id).in_(ids)
                        )
                    )
                ).all()
            )
            rows = [entry for entry in rows if entry["id"] in visible]
    return queue_pages.listing(rows, more)


def messages(key: str, values: list[Payload], params: Mapping[str, str]) -> Payload:
    items = [{**message, "id": f"{key}-{i}"} for i, message in enumerate(values)]
    return queue_pages.item_page(items, {"order": "asc", **params}, "chat_completion")


async def update(request: Request, key: str) -> Payload:
    data = await conversations.read(request)
    if data.keys() != {"metadata"}:
        raise HTTPException(400, "invalid_request")
    metadata = conversations.metadata(data["metadata"], error="invalid_request")
    meter: Meter = request.scope["token_meter"]
    async with AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter, read=False)
        row = await session.scalar(
            select(Record).where(*store.visible(meter, key)).with_for_update()
        )
        if not row:
            raise HTTPException(404, "chat_completion_not_found")
        doc = await compute(decode, row)
        doc[0]["metadata"] = metadata
        row.payload = await compute(store.encrypt, row, doc)
    return doc[0]


def install(
    api: "FastAPI",
    endpoint: store.Endpoint,
) -> None:
    @api.get(PATH)
    @endpoint
    async def recent(request: Request) -> "Response":
        data = await listing(request.scope["token_meter"], request.query_params)
        return await json_response(data, headers=store.PRIVATE)

    @api.get(RESOURCE)
    @api.get(RESOURCE + "/messages")
    @api.post(RESOURCE)
    @api.delete(RESOURCE)
    @endpoint
    async def resource(request: Request, completion_id: str) -> "Response":
        check(completion_id)
        meter: Meter = request.scope["token_meter"]
        history = request.url.path.endswith("/messages")
        if not history and request.query_params:
            return failure(400, "invalid_request")
        if request.method == "DELETE":
            return await store.remove(meter, completion_id, KIND)
        if request.method == "POST":
            body = await update(request, completion_id)
        else:
            _, raw = await store.load(meter, completion_id, KIND)
            body, values, _ = await compute(unpack, raw)
            if history:
                body = await compute(
                    messages, completion_id, values, request.query_params
                )
        return await json_response(body, headers=store.PRIVATE)

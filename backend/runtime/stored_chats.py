"""Opt-in, token-scoped Chat Completions history across provider adapters."""

import json
import re
import secrets
import time
from collections import defaultdict
from copy import deepcopy
from typing import TYPE_CHECKING, Any

import conversations
import database as db
import job_store
import queue_pages
import response_store as store
from async_work import LARGE, compute, json_response
from chat_output import Stream, stream_error
from chat_protocol import failure
from content_files import WIRE_LIMIT
from cryptography.fernet import InvalidToken
from database import StoredResponse as Record
from fastapi import HTTPException, Request
from router_json import render
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fastapi import FastAPI, Response

PATH = "/v1/chat/completions"
RESOURCE = PATH + "/{completion_id}"
KIND = "chat.completion"


def capture(data: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str], str]:
    if not isinstance(data.get("messages"), list) or not isinstance(
        data.get("model"), str
    ):
        raise TypeError
    try:
        metadata = conversations.metadata(data.pop("metadata", None))
    except HTTPException:
        raise ValueError from None
    return deepcopy(data["messages"]), metadata, data["model"]


def pack(row, snapshot, body):
    messages, metadata, model = snapshot
    buffered = isinstance(body, bytes)
    if buffered:
        body = json.loads(body)
    body.update(id=row.id, metadata=metadata, object=KIND)
    body.setdefault("created", int(time.time()))
    body.setdefault("model", model)
    encrypted = store.encrypt(row, [body, messages, model])
    return encrypted, render(body) if buffered else None


async def save(
    request: "Request",
    snapshot: "tuple[list[dict[str, Any]], dict[str, Any], str]",
    response: "Response",
) -> "Response":
    meter = request.scope["token_meter"]
    row = store.new_row(
        meter, f"chatcmpl-{time.time_ns():020d}" + secrets.token_hex(16)
    )
    if isinstance(response, Stream):
        response.recording = Recording(meter, row, snapshot)
        return response
    try:
        body = await persist(meter, row, snapshot, response.body)
    except HTTPException as exc:
        return failure(exc.status_code, exc.detail)
    except SQLAlchemyError:
        return failure(503, "chat_storage_unavailable")
    response.body = body
    response.headers["content-length"] = str(len(body))
    response.headers.update(store.PRIVATE)
    return response


async def persist(meter, row, snapshot, body):
    row.payload, raw = await compute(pack, row, snapshot, body)
    async with db.AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter, read=False)
        session.add(row)
    return raw


class Choice:
    """Join interleaved text and function arguments without repeated string copies."""

    def __init__(self):
        self.message = {"role": "assistant"}
        self.tools = {}
        self.finish = None

    def add(self, choice):
        self.finish = choice["finish_reason"]
        delta = choice["delta"]
        for field, value in delta.items():
            if value is None or field == "role":
                continue
            if field in ("content", "refusal"):
                self.message.setdefault(field, []).append(value)
            elif field == "tool_calls":
                for index, part in enumerate(value):
                    tool = self.tools.setdefault(
                        part.get("index", index), {"function": {"arguments": []}}
                    )
                    for key in ("id", "type"):
                        if key in part:
                            tool[key] = part[key]
                    function = part.get("function", {})
                    if "name" in function:
                        tool["function"]["name"] = function["name"]
                    tool["function"]["arguments"].append(function.get("arguments", ""))
            elif isinstance(value, list):
                self.message.setdefault(field, []).extend(value)
            else:
                self.message[field] = value

    def result(self, index):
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

    def __init__(self, meter, row, snapshot):
        self.meter = meter
        self.row = row
        self.snapshot = snapshot
        self.body = {}
        self.choices = defaultdict(Choice)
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

    def result(self):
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


def check(key):
    if not re.fullmatch("chatcmpl-[0-9]{20}[0-9a-f]{32}", key):
        raise HTTPException(404, "chat_completion_not_found")


def decode(row):
    try:
        return json.loads(store.decrypt(row))
    except InvalidToken:
        raise HTTPException(503, "chat_storage_unavailable") from None


def page_options(params):
    order = params.get("order", "asc")
    limit = params.get("limit", "20")
    if order not in ("asc", "desc") or not re.fullmatch("[1-9][0-9]?|100", limit):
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


async def listing(meter, params):
    order, limit, tags = page_options(params)
    model = params.get("model")
    query = select(Record).where(
        *store.scope_filters(meter), Record.id.startswith("chatcmpl-")
    )
    asc = order == "asc"
    rows = []
    total = 0
    more = False
    async with db.AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter)
        if "after" in params:
            key = params["after"]
            check(key)
            if not await session.scalar(
                select(Record.id).where(*store.visible(meter, key))
            ):
                raise HTTPException(404, "chat_completion_not_found")
            query = query.where(Record.id > key if asc else Record.id < key)
        query = query.order_by(Record.id if asc else Record.id.desc())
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
    if rows:
        async with db.AsyncSession(meter.engine) as session, session.begin():
            await job_store.authorize(session, meter)
            ids = [entry["id"] for entry in rows]
            visible = set(
                (
                    await session.exec(
                        select(Record.id).where(
                            *store.scope_filters(meter), Record.id.in_(ids)
                        )
                    )
                ).all()
            )
            rows = [entry for entry in rows if entry["id"] in visible]
    return queue_pages.listing(rows, more)


def messages(key, values, params):
    items = [{**message, "id": f"{key}-{i}"} for i, message in enumerate(values)]
    return queue_pages.item_page(items, {"order": "asc", **params}, "chat_completion")


async def update(request, key):
    data = await conversations.read(request)
    if data.keys() != {"metadata"}:
        raise HTTPException(400, "invalid_request")
    metadata = conversations.metadata(data["metadata"], error="invalid_request")
    meter = request.scope["token_meter"]
    async with db.AsyncSession(meter.engine) as session, session.begin():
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
    endpoint: "Callable[[Callable[..., Awaitable[Response]]], Callable[..., Awaitable[Response]]]",
) -> None:
    @api.get(PATH)
    @endpoint
    async def recent(request: Request):
        data = await listing(request.scope["token_meter"], request.query_params)
        return await json_response(data, headers=store.PRIVATE)

    @api.get(RESOURCE)
    @api.get(RESOURCE + "/messages")
    @api.post(RESOURCE)
    @api.delete(RESOURCE)
    @endpoint
    async def resource(request: Request, completion_id: str):
        check(completion_id)
        meter = request.scope["token_meter"]
        history = request.url.path.endswith("/messages")
        if not history and request.query_params:
            return failure(400, "invalid_request")
        if request.method == "DELETE":
            return await store.remove(meter, completion_id, KIND)
        if request.method == "POST":
            body = await update(request, completion_id)
        else:
            _, raw = await store.load(meter, completion_id, KIND)
            body, values, _ = await compute(json.loads, raw)
            if history:
                body = await compute(
                    messages, completion_id, values, request.query_params
                )
        return await json_response(body, headers=store.PRIVATE)

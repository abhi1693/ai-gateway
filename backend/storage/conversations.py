"""Token-scoped portable history for Responses API calls."""

import asyncio
import json
import re
import secrets
import time
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from api import queue_pages
from concurrency.async_work import compute
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from media import content_files
from protocols.base import Payload
from protocols.chat_protocol import is_json_request, read_bounded_body
from protocols.contracts import unique_object
from protocols.history import check, generated_items, history, items
from protocols.router_json import render
from storage import response_store as store
from storage.database import StoredResponse

if TYPE_CHECKING:
    from identity.token_policy import Meter

PATH = "/v1/conversations"
RESOURCE = PATH + "/{conversation_id}"
ITEMS = RESOURCE + "/items"


def metadata(
    value: object, *, error: str = "invalid_conversation_request"
) -> dict[str, str]:
    if value is None:
        return {}
    if not (
        isinstance(value, dict)
        and len(value) <= 16
        and all(
            0 < len(k) <= 64 and isinstance(v, str) and len(v) <= 512
            for k, v in value.items()
        )
    ):
        raise HTTPException(400, error)
    return value


@dataclass
class Conversation:
    row: StoredResponse
    doc: Payload

    @property
    def view(self) -> Payload:
        return {k: v for k, v in self.doc.items() if k != "items"}

    def pack(self) -> bytes:
        if (
            len(self.doc["items"]) > 1024
            or len(render(self.doc)) > content_files.TEXT_LIMIT
        ):
            raise HTTPException(413, "conversation_too_large")
        return store.encrypt(self.row, self.doc)

    def expand(self, body: Payload) -> int:
        values = body.get("input")
        if isinstance(values, str):
            values = [{"role": "user", "content": values}]
        self.doc["items"].extend(items(values))
        body["input"] = [history(x) for x in self.doc["items"]]
        size = len(render(body))
        if size > content_files.TEXT_LIMIT or len(body["input"]) > 1024:
            raise HTTPException(413, "conversation_too_large")

        return size

    def complete(self, output: list[Payload]) -> None:
        self.doc["items"].extend(generated_items(output))


def validate_key(key: object) -> None:
    if not isinstance(key, str) or not re.fullmatch("conv_[a-f0-9]{32}", key):
        raise HTTPException(404, "conversation_not_found")


async def load(meter: "Meter", key: str) -> Conversation:
    validate_key(key)
    row, data = await store.load(meter, key, "conversation")
    return Conversation(row, await compute(json.loads, data))


async def read(request: Request, *, optional: bool = False) -> Payload:
    try:
        return await read_body(request, optional)
    except OverflowError:
        raise HTTPException(413, "request_too_large") from None
    except (ValueError, RecursionError, TimeoutError):
        raise HTTPException(400, "invalid_conversation_request") from None


async def read_body(request: Request, optional: bool) -> Payload:
    async with asyncio.timeout(15):
        raw = await read_bounded_body(request, content_files.TEXT_LIMIT)
    if not raw and optional:
        return {}
    check(is_json_request(request))
    value = await compute(json.loads, raw, object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise HTTPException(400, "invalid_conversation_request")
    return value


def result(body: Payload) -> JSONResponse:
    return JSONResponse(body, headers=store.PRIVATE)


def install(api: FastAPI, endpoint: store.Endpoint) -> None:
    post = partial(api.post, max_body_size=content_files.TEXT_LIMIT)
    invalid = {"description": "Invalid conversation request."}
    oversized = {"description": "The conversation request exceeds the size limit."}
    missing = {"description": "The conversation or requested item was not found."}
    unavailable = {"description": "The stored conversation is unavailable."}

    @post(PATH, responses={400: invalid, 413: oversized})
    @endpoint
    async def create(request: Request) -> JSONResponse:
        meter: Meter = request.scope["token_meter"]
        data = await read(request, optional=True)
        check(not data.keys() - {"metadata", "items"})
        key = "conv_" + secrets.token_hex(16)
        doc = {
            "id": key,
            "object": "conversation",
            "created_at": int(time.time()),
            "metadata": metadata(data.get("metadata")),
            "items": (
                items(data["items"]) if data.get("items") not in (None, []) else []
            ),
        }
        conv = Conversation(store.new_row(meter, key), doc)
        await store.commit(meter, conversation=conv)
        return result(conv.view)

    @api.get(RESOURCE, responses={404: missing, 503: unavailable})
    @api.delete(RESOURCE, responses={404: missing})
    @post(
        RESOURCE,
        responses={400: invalid, 404: missing, 413: oversized, 503: unavailable},
    )
    @endpoint
    async def resource(request: Request, conversation_id: str) -> JSONResponse:
        meter: Meter = request.scope["token_meter"]
        if request.method == "DELETE":
            validate_key(conversation_id)
            return await store.remove(meter, conversation_id, "conversation")
        conv = await load(meter, conversation_id)
        if request.method == "POST":
            data = await read(request)
            check(set(data) == {"metadata"})
            conv.doc["metadata"] = metadata(data["metadata"])
            await store.commit(meter, conversation=conv)
        return result(conv.view)

    @api.get(ITEMS, responses={404: missing, 503: unavailable})
    @post(
        ITEMS, responses={400: invalid, 404: missing, 413: oversized, 503: unavailable}
    )
    @endpoint
    async def collection(request: Request, conversation_id: str) -> JSONResponse:
        meter: Meter = request.scope["token_meter"]
        conv = await load(meter, conversation_id)
        if request.method == "GET":
            return result(
                queue_pages.item_page(
                    conv.doc["items"], request.query_params, "conversation"
                )
            )
        data = await read(request)
        check(set(data) == {"items"})
        added = items(data["items"])
        conv.doc["items"].extend(added)
        await store.commit(meter, conversation=conv)
        return result(queue_pages.listing(added, False))

    @api.get(ITEMS + "/{item_id}", responses={404: missing, 503: unavailable})
    @api.delete(ITEMS + "/{item_id}", responses={404: missing, 503: unavailable})
    @endpoint
    async def single(
        request: Request, conversation_id: str, item_id: str
    ) -> JSONResponse:
        meter: Meter = request.scope["token_meter"]
        conv = await load(meter, conversation_id)
        values = conv.doc["items"]
        index = queue_pages.position(values, item_id, "conversation")
        if request.method == "GET":
            return result(values[index])
        values.pop(index)
        await store.commit(meter, conversation=conv)
        return result(conv.view)

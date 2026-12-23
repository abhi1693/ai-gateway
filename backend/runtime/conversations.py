"""Token-scoped portable history for direct Responses API calls."""

import asyncio
import json
import re
import secrets
import time
from dataclasses import dataclass

import content_files
import queue_pages
import response_store as store
from async_work import compute
from chat_protocol import bounded_body, is_json_request
from contracts import unique_object
from database import StoredResponse
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from router_json import render

PATH = "/v1/conversations"
RESOURCE = PATH + "/{conversation_id}"
ITEMS = RESOURCE + "/items"


def check(condition):
    if not condition:
        raise HTTPException(400, "invalid_conversation_request")


def metadata(value):
    if value is None:
        return {}
    check(
        isinstance(value, dict)
        and len(value) <= 16
        and all(
            0 < len(k) <= 64 and isinstance(v, str) and len(v) <= 512
            for k, v in value.items()
        )
    )
    return value


def item(data, *, generated=False):
    check(isinstance(data, dict))
    kind = data.get("type", "message")
    if kind == "message":
        check(generated or not data.keys() - {"role", "content", "type", "status"})
        role = data.get("role")
        check(
            role in ("user", "assistant", "system", "developer")
            and (not generated or role == "assistant")
        )
        content = data.get("content")
        if isinstance(content, str):
            content = [{"type": "input_text", "text": content}]
        check(isinstance(content, list) and content)
        parts = []
        for part in content:
            check(
                isinstance(part, dict)
                and part.get("type") in ("input_text", "output_text")
                and isinstance(part.get("text"), str)
            )
            block = {
                "type": "output_text" if role == "assistant" else "input_text",
                "text": part["text"],
            }
            if role == "assistant":
                block["annotations"] = []
            parts.append(block)
        fields = {"role": role, "content": parts}
        prefix = "msg_"
    else:
        check(
            kind in ("function_call", "function_call_output")
            and (not generated or kind == "function_call")
        )
        names = (
            ("call_id", "arguments", "name")
            if kind == "function_call"
            else ("call_id", "output")
        )
        check(all(isinstance(data.get(k), str) for k in names))
        fields = {k: data[k] for k in names}
        prefix = "fc_" if kind == "function_call" else "fco_"
    return {
        "id": prefix + secrets.token_hex(16),
        "type": kind,
        "status": "completed",
        **fields,
    }


def items(values):
    check(isinstance(values, list) and 1 <= len(values) <= 20)
    return [item(x) for x in values]


def history(value):
    return {k: v for k, v in value.items() if k not in ("id", "status")}


@dataclass
class Conversation:
    row: StoredResponse
    doc: dict

    @property
    def view(self):
        return {k: v for k, v in self.doc.items() if k != "items"}

    def pack(self):
        if (
            len(self.doc["items"]) > 1024
            or len(render(self.doc)) > content_files.TEXT_LIMIT
        ):
            raise HTTPException(413, "conversation_too_large")
        return store.encrypt(self.row, self.doc)

    def expand(self, body):
        values = body.get("input")
        if isinstance(values, str):
            values = [{"role": "user", "content": values}]
        self.doc["items"].extend(items(values))
        body["input"] = [history(x) for x in self.doc["items"]]
        size = len(render(body))
        if size > content_files.TEXT_LIMIT or len(body["input"]) > 1024:
            raise HTTPException(413, "conversation_too_large")

        return size

    def complete(self, output):
        self.doc["items"].extend(
            item(x, generated=True)
            for x in output
            if x.get("type") in ("message", "function_call")
        )


def validate_key(key):
    if not isinstance(key, str) or not re.fullmatch("conv_[a-f0-9]{32}", key):
        raise HTTPException(404, "conversation_not_found")


async def load(meter, key):
    validate_key(key)
    row, data = await store.load(meter, key, "conversation")
    return Conversation(row, await compute(json.loads, data))


async def read(request, *, optional=False):
    try:
        return await read_body(request, optional)
    except OverflowError:
        raise HTTPException(413, "request_too_large") from None
    except (ValueError, RecursionError, TimeoutError):
        raise HTTPException(400, "invalid_conversation_request") from None


async def read_body(request, optional):
    async with asyncio.timeout(15):
        raw = b"".join(
            [p async for p in bounded_body(request, content_files.TEXT_LIMIT)]
        )
    if not raw and optional:
        return {}
    check(is_json_request(request))
    value = await compute(json.loads, raw, object_pairs_hook=unique_object)
    check(isinstance(value, dict))
    return value


def result(body):
    return JSONResponse(body, headers=store.PRIVATE)


def page(values, params):
    order = params.get("order", "desc")
    limit = params.get("limit", "20")
    check(order in ("asc", "desc") and re.fullmatch("[1-9][0-9]?|100", limit))
    check(not set(params) - {"order", "limit", "after"})
    if order == "desc":
        values = values[::-1]
    if "after" in params:
        values = values[position(values, params["after"]) + 1 :]
    return queue_pages.listing(values[: int(limit)], len(values) > int(limit))


def position(values, key):
    for index, entry in enumerate(values):
        if entry["id"] == key:
            return index
    raise HTTPException(404, "conversation_item_not_found")


def install(api, endpoint):
    @api.post(PATH, max_body_size=content_files.TEXT_LIMIT)
    @endpoint
    async def create(request: Request):
        meter = request.scope["token_meter"]
        data = await read(request, optional=True)
        check(not data.keys() - {"metadata", "items"})
        key = "conv_" + secrets.token_hex(16)
        doc = {
            "id": key,
            "object": "conversation",
            "created_at": int(time.time()),
            "metadata": metadata(data.get("metadata")),
            "items": items(data["items"])
            if data.get("items") not in (None, [])
            else [],
        }
        conv = Conversation(store.new_row(meter, key), doc)
        await store.commit(meter, conversation=conv)
        return result(conv.view)

    @api.get(RESOURCE)
    @api.delete(RESOURCE)
    @api.post(RESOURCE, max_body_size=content_files.TEXT_LIMIT)
    @endpoint
    async def resource(request: Request, conversation_id: str):
        meter = request.scope["token_meter"]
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

    @api.get(ITEMS)
    @api.post(ITEMS, max_body_size=content_files.TEXT_LIMIT)
    @endpoint
    async def collection(request: Request, conversation_id: str):
        meter = request.scope["token_meter"]
        conv = await load(meter, conversation_id)
        if request.method == "GET":
            return result(page(conv.doc["items"], request.query_params))
        data = await read(request)
        check(set(data) == {"items"})
        added = items(data["items"])
        conv.doc["items"].extend(added)
        await store.commit(meter, conversation=conv)
        return result(queue_pages.listing(added, False))

    @api.get(ITEMS + "/{item_id}")
    @api.delete(ITEMS + "/{item_id}")
    @endpoint
    async def single(request: Request, conversation_id: str, item_id: str):
        meter = request.scope["token_meter"]
        conv = await load(meter, conversation_id)
        values = conv.doc["items"]
        index = position(values, item_id)
        if request.method == "GET":
            return result(values[index])
        values.pop(index)
        await store.commit(meter, conversation=conv)
        return result(conv.view)

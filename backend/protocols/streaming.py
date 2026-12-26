"""Responses SSE delivery for normalized chat streams and verified alias answers."""

from __future__ import annotations

import secrets
from collections.abc import AsyncGenerator, Iterator
from contextlib import AsyncExitStack, aclosing
from typing import TYPE_CHECKING

from concurrency.async_work import decode
from protocols.chat_output import Stream, mark_stream_error
from protocols.router_json import render
from storage import response_store

from .base import Payload
from .completion import FunctionCalls, envelope, finish_reason, response_usage

if TYPE_CHECKING:
    from identity.token_policy import Meter

    from .registry import Native


def frame(kind: str, sequence: int, **fields: object) -> bytes:
    data = render({"type": kind, "sequence_number": sequence, **fields})
    return b"event: " + kind.encode() + b"\ndata: " + data + b"\n\n"


class ResponsesStream(Stream):
    """Keep setup events private until an attempt produces an answer."""

    @staticmethod
    async def ready(raw: str | bytes) -> bool | None:
        if isinstance(raw, str):
            raw = raw.encode()
        header, _, data = raw.partition(b"\ndata: ")
        if header == b"event: error":
            return None
        if header.endswith(b".delta"):
            delta = (await decode(data)).get("delta")
            return bool(delta.strip() if isinstance(delta, str) else delta)
        if header == b"event: response.output_item.added":
            item = (await decode(data)).get("item")
            return isinstance(item, dict) and item.get("type") == "function_call"
        return header.endswith(
            (
                b".completed",
                b".incomplete",
                b".output_item.done",
                b".output_text.done",
                b".refusal.done",
            )
        )

    @staticmethod
    def terminal(raw: bytes) -> bool:
        return raw.startswith(
            (b"event: response.completed\n", b"event: response.incomplete\n")
        )

    @staticmethod
    def failure(code: str, status: int, message: str) -> bytes:
        return frame("error", 0, code=code, message=message, param=None)


class Builder:
    def __init__(self, body: Payload) -> None:
        self.body = body
        self.sequence = 0
        self.parts: dict[str, tuple[Payload, list[str]]] = {}
        self.calls: dict[int, int] = {}
        self.functions: FunctionCalls | None = None
        self.fragments: dict[int, list[str]] = {}
        self.message: int | None = None
        self.reason: str | None = None
        self.usage: object = None

    def event(self, kind: str, **fields: object) -> bytes:
        raw = frame("response." + kind, self.sequence, **fields)
        self.sequence += 1
        return raw

    def error(self) -> bytes:
        return frame(
            "error",
            self.sequence,
            code="provider_stream_interrupted",
            message="Provider stream interrupted.",
            param=None,
        )

    def start(self) -> Iterator[bytes]:
        for kind in ("created", "in_progress"):
            yield self.event(kind, response=self.body)

    def add(self, item: Payload) -> tuple[int, bytes]:
        index = len(self.body["output"])
        self.body["output"].append(item)
        if item["type"] == "function_call":
            self.fragments[index] = []
        return index, self.event("output_item.added", output_index=index, item=item)

    def text(self, value: str, refusal: bool = False) -> Iterator[bytes]:
        if self.message is None:
            self.message, raw = self.add(
                {
                    "id": "msg_" + secrets.token_hex(16),
                    "role": "assistant",
                    "type": "message",
                    "status": "in_progress",
                    "content": [],
                }
            )
            yield raw
        item = self.body["output"][self.message]
        kind = "refusal" if refusal else "output_text"
        if kind not in self.parts:
            index = len(item["content"])
            part = (
                {"type": "refusal", "refusal": ""}
                if refusal
                else {
                    "type": "output_text",
                    "text": "",
                    "annotations": [],
                    "logprobs": [],
                }
            )
            item["content"].append(part)
            where = {
                "output_index": self.message,
                "content_index": index,
                "item_id": item["id"],
            }
            self.parts[kind] = (where, [])
            yield self.event("content_part.added", part=part, **where)
        where, values = self.parts[kind]
        values.append(value)
        yield self.event(
            kind + ".delta",
            delta=value,
            **where,
            **({} if refusal else {"logprobs": []}),
        )

    def tool(self, delta: Payload, request: Payload) -> Iterator[bytes]:
        key = delta["index"]
        if type(key) is not int or key < 0:
            raise ValueError
        fn = delta["function"]
        args = fn.get("arguments")
        if args is not None and not isinstance(args, str):
            raise TypeError
        if key not in self.calls:
            if key != len(self.calls):
                raise ValueError
            if self.functions is None:
                self.functions = FunctionCalls(request)
            call = {**delta, "function": {**fn, "arguments": ""}}
            item = self.functions.add(call, streaming=True)
            self.calls[key], raw = self.add(item)
            yield raw
        index = self.calls[key]
        item = self.body["output"][index]
        if (
            delta.get("id", item["call_id"]) != item["call_id"]
            or fn.get("name", item["name"]) != item["name"]
        ):
            raise ValueError
        if args:
            self.fragments[index].append(args)
            yield self.event(
                "function_call_arguments.delta",
                item_id=item["id"],
                output_index=index,
                delta=args,
            )

    def finish(self, finish: str | None, usage: object) -> Iterator[bytes]:
        reason = finish_reason(finish, self.calls)
        if not reason and not self.body["output"]:
            raise ValueError
        status = "incomplete" if reason else "completed"
        for index, item in enumerate(self.body["output"]):
            item["status"] = status
            if item["type"] == "function_call":
                item["arguments"] = "".join(self.fragments[index])
                yield self.event(
                    "function_call_arguments.done",
                    item_id=item["id"],
                    output_index=index,
                    arguments=item["arguments"],
                    name=item["name"],
                )
            else:
                for kind, (where, values) in self.parts.items():
                    part = item["content"][where["content_index"]]
                    fields = (
                        {"refusal": "".join(values)}
                        if kind == "refusal"
                        else {"text": "".join(values), "logprobs": []}
                    )
                    part.update(fields)
                    yield self.event(kind + ".done", **fields, **where)
                    yield self.event("content_part.done", part=part, **where)
            yield self.event("output_item.done", output_index=index, item=item)
        self.body.update(
            status=status,
            usage=response_usage(usage),
            incomplete_details={"reason": reason} if reason else None,
        )

    def _text_parts(self, delta: Payload) -> Iterator[bytes]:
        for field in ("content", "refusal"):
            value = delta.get(field)
            if value is not None and not isinstance(value, str):
                raise TypeError
            if value:
                yield from self.text(value, field == "refusal")

    def consume(self, chunk: Payload, request: Payload) -> Iterator[bytes]:
        self.usage = chunk.get("usage") or self.usage
        for choice in chunk["choices"]:
            index = choice["index"]
            if type(index) is not int or index != 0 or self.reason is not None:
                raise ValueError
            delta = choice["delta"]
            yield from self._text_parts(delta)
            for call in delta.get("tool_calls", []):
                yield from self.tool(call, request)
            self.reason = choice.get("finish_reason")

    def verified_part(self, index: int, item: Payload) -> Iterator[bytes]:
        for at, part in enumerate(item["content"]):
            where = {
                "output_index": index,
                "item_id": item["id"],
                "content_index": at,
            }
            kind = part["type"]
            key = "refusal" if kind == "refusal" else "text"
            extra: Payload = {} if key == "refusal" else {"logprobs": []}
            yield self.event("content_part.added", part={**part, key: ""}, **where)
            yield self.event(kind + ".delta", delta=part[key], **extra, **where)
            yield self.event(kind + ".done", **{key: part[key]}, **extra, **where)
            yield self.event("content_part.done", part=part, **where)


async def _complete(state: Builder, native: Native, meter: Meter | None) -> bytes:
    body = state.body
    stored = body["id"] if native.body.get("store") else None
    if stored or native.conversation:
        error = await response_store.save(
            meter,
            body,
            stored,
            native.conversation,
            native.body["input"] if stored else None,
        )
        if error is not None:
            raise ValueError
    return state.event(body["status"], response=body)


def _initial_body(native: Native, model: str) -> Payload:
    body = envelope(native.body, model)
    body["store"] = native.body.get("store", False)
    if native.previous_id:
        body["previous_response_id"] = native.previous_id
    if native.conversation:
        body["conversation"] = {"id": native.conversation.row.id}
    return body


async def _translate(
    source: AsyncGenerator[str, None], native: Native, meter: Meter | None, model: str
) -> AsyncGenerator[bytes, None]:
    state = Builder(_initial_body(native, model))
    try:
        async with aclosing(source):
            for raw in state.start():
                yield raw
            async for chunk in source:
                if chunk.strip() == "data: [DONE]":
                    for raw in state.finish(
                        state.reason, state.usage or getattr(meter, "stats", None)
                    ):
                        yield raw
                    yield await _complete(state, native, meter)
                    return
                obj = await decode(chunk[6:])
                if obj.get("error"):
                    # The source adapter has already recorded the provider failure.
                    yield state.error()
                    return
                for raw in state.consume(obj, native.body):
                    yield raw
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    mark_stream_error(meter)
    yield state.error()


def translated_stream(
    source: AsyncGenerator[str, None],
    stack: AsyncExitStack,
    native: Native,
    meter: Meter | None,
    model: str,
) -> ResponsesStream:
    return ResponsesStream(_translate(source, native, meter, model), stack)


async def verified_events(
    body: Payload, native: Native, meter: Meter | None
) -> AsyncGenerator[bytes, None]:
    """Replay a fully checked answer without exposing rejected attempts."""
    state = Builder(
        {
            **body,
            "status": "in_progress",
            "output": [],
            "usage": None,
            "incomplete_details": None,
        }
    )
    for raw in state.start():
        yield raw
    for index, item in enumerate(body["output"]):
        yield state.event(
            "output_item.added",
            output_index=index,
            item=(
                {**item, "status": "in_progress", "content": []}
                if item["type"] == "message"
                else item
            ),
        )
        if item["type"] == "message":
            for raw in state.verified_part(index, item):
                yield raw
        yield state.event("output_item.done", output_index=index, item=item)
    state.body = body
    try:
        yield await _complete(state, native, meter)
    except ValueError:
        mark_stream_error(meter)
        yield frame(
            "error",
            state.sequence,
            code="response_storage_failed",
            message="Could not save response.",
            param=None,
        )

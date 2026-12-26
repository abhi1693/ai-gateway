"""Deliver official SDK envelopes without exposing upstream HTTP headers or errors."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
from concurrency.async_work import (
    LARGE,
    Document,
    decode,
    json_response,
    sized_compute,
    unpack,
)
from inference import failover
from observability.usage import valid_count
from protocols import grok_responses
from protocols.chat_output import Stream, capture_usage, event_data, mark_stream_error
from protocols.claude_output import capture_native_usage
from protocols.contracts import unique_object
from protocols.router_json import render
from providers.transport import bounded
from starlette.responses import Response
from storage import response_store

from .base import Payload
from .completion import from_chat, response_usage
from .streaming import ResponsesStream, verified_events

if TYPE_CHECKING:
    from identity.token_policy import Meter

    from .registry import Native


class ResponseAdapter(ABC):
    """One instance per request, including any stream state."""

    count_object: str | None = None

    @abstractmethod
    def parts(self, body: Payload, meter: Meter | None) -> list[Payload]: ...

    @abstractmethod
    def event(self, event: Payload, meter: Meter | None) -> bool: ...

    @abstractmethod
    def interrupted(self) -> Payload: ...

    def observe(self, body: object, meter: Meter | None) -> None:
        if not isinstance(body, dict):
            raise TypeError
        parts = self.parts(body, meter)
        if meter:
            meter.observation.reported_model = body.get("model")
            meter.observation.completed(
                "".join(
                    p["text"] for p in parts if p.get("type") in ("text", "output_text")
                )
            )

    def count(self, body: object) -> Payload:
        if (
            not isinstance(body, dict)
            or body.get("error")
            or not valid_count(body.get("input_tokens"))
        ):
            raise ValueError
        result = {"input_tokens": body["input_tokens"]}
        if self.count_object:
            if body.get("object") != self.count_object:
                raise ValueError
            result["object"] = self.count_object
        return result


class MessagesOutput(ResponseAdapter):
    started = False

    def parts(self, body: Payload, meter: Meter | None) -> list[Payload]:
        capture_native_usage(body.get("usage"), meter)
        if body.get("error"):
            raise ValueError
        if body.get("type") != "message" or body.get("role") != "assistant":
            raise ValueError
        content = body["content"]
        if not isinstance(content, list):
            raise TypeError
        return content

    def event(self, event: Payload, meter: Meter | None) -> bool:
        kind = event["type"]
        obs = meter.observation if meter else None
        if kind == "message_start":
            msg = event["message"]
            capture_native_usage(msg.get("usage"), meter)
            self.started = True
            if obs:
                obs.reported_model = msg.get("model")
        elif kind == "message_delta":
            capture_native_usage(event.get("usage"), meter)
        elif kind == "content_block_delta" and obs:
            obs.token()
            obs.fragment(event["delta"].get("text"))
        elif kind == "message_stop":
            if not self.started:
                raise ValueError
            if obs:
                obs.completed()
            return True
        return False

    def interrupted(self) -> Payload:
        return {
            "type": "error",
            "error": {"type": "api_error", "message": "Provider stream interrupted."},
        }


class ResponsesOutput(ResponseAdapter):
    count_object = "response.input_tokens"

    def parts(self, body: Payload, meter: Meter | None) -> list[Payload]:
        capture_usage(body, meter)
        if (
            body.get("error")
            or body.get("object") != "response"
            or body.get("status")
            not in (
                "completed",
                "incomplete",
            )
        ):
            raise ValueError
        return [
            part
            for item in body["output"]
            if item.get("type") == "message"
            for part in item["content"]
        ]

    def event(self, event: Payload, meter: Meter | None) -> bool:
        kind = event["type"]
        obs = meter.observation if meter else None
        nested = event.get("response") or {}
        if kind == "response.failed" or nested.get("error"):
            capture_usage(nested, meter)
            raise ValueError
        if not kind.startswith("response."):
            raise ValueError
        if kind in ("response.completed", "response.incomplete"):
            self.observe(event["response"], meter)
            return True
        elif kind == "response.output_text.delta" and obs:
            obs.token()
        return False

    def interrupted(self) -> Payload:
        return {
            "type": "error",
            "code": "provider_stream_interrupted",
            "message": "Provider stream interrupted.",
            "param": None,
            "sequence_number": 0,
        }


OUTPUTS: dict[str, type[ResponseAdapter]] = {
    "messages": MessagesOutput,
    "responses": ResponsesOutput,
}


def _observe_routed(body: Payload, meter: Meter | None) -> None:
    if body.get("error"):
        failover.in_band(meter, body)
    elif body.get("status") == "completed" and body.get("output") == []:
        capture_usage(body, meter)
        if meter:
            meter.observation.failure = "empty_response"
        raise ValueError


async def receive(
    response: httpx.Response,
    mime: str,
    data: Payload,
    native: Native,
    meter: Meter | None,
    stack: AsyncExitStack,
    *,
    routed: bool = False,
) -> Response:
    adapter = OUTPUTS[native.protocol]()
    stored_id = response_store.identifier() if native.body.get("store") else None
    if data.get("stream"):
        inputs = native.body["input"] if stored_id else None
        if mime != "text/event-stream":
            raise ValueError
        stream = ResponsesStream if native.protocol == "responses" else Stream
        delivery = _NativeStream(native, adapter, meter, stored_id, inputs, routed)
        return stream(delivery.events(response), stack)
    if mime != "application/json":
        raise ValueError
    raw = b"".join([part async for part in bounded(response)])
    body = await decode(raw, object_pairs_hook=unique_object)
    if native.count_only:
        return await json_response(
            adapter.count(body), headers={"Cache-Control": "no-store"}
        )
    if routed and isinstance(body, dict):
        _observe_routed(body, meter)
    try:
        adapter.observe(body, meter)
    except (AttributeError, KeyError) as exc:
        raise ValueError from exc
    return await deliver(body, len(raw), native, meter, stored_id=stored_id)


def translate(completion: Payload, native: Native, model: str) -> Payload:
    if native.protocol != "responses" or native.count_only or native.body.get("stream"):
        raise ValueError
    try:
        return from_chat(completion, native.body, model)
    except (KeyError, AttributeError, IndexError, TypeError) as exc:
        raise ValueError from exc


def validation_view(body: Payload, model: str) -> Payload:
    """Alias checks and evaluators inspect chat choices before publishing output."""
    if (
        isinstance(body.get("incomplete_details"), dict)
        and body["incomplete_details"].get("reason") == "content_filter"
    ):
        return {"choices": [{"message": {}, "finish_reason": "content_filter"}]}
    try:
        return grok_responses.result(body, model)
    except ValueError:
        return {}


async def finish_alias(
    response: Response,
    native: Native,
    requested: str,
    meter: Meter | None,
    stack: AsyncExitStack,
) -> Response:
    """Publish the requested alias and persist only after validation and review."""
    if isinstance(response, Stream):
        return response
    body = await unpack(response)
    key = response_store.identifier()
    body.update(model=requested, id=key, store=False)
    alias_fields(body, native)
    if native.body.get("stream"):
        body["store"] = native.body.get("store", False)
        if native.previous_id:
            body["previous_response_id"] = native.previous_id
        return ResponsesStream(verified_events(body, native, meter), stack)
    return await deliver(
        body,
        len(response.body),
        native,
        meter,
        stored_id=key if native.body.get("store") else None,
    )


async def deliver(
    body: Payload,
    size: int,
    native: Native,
    meter: Meter | None,
    *,
    stored_id: str | None,
) -> Response:
    inputs = native.body["input"] if stored_id else None
    if native.previous_id:
        body["previous_response_id"] = native.previous_id
    if stored_id or native.conversation:
        error = await response_store.save(
            meter, body, stored_id, native.conversation, inputs
        )
        if error is not None:
            return error
    headers = {"Cache-Control": "no-store"}
    # Translated output can echo request settings much larger than the reply.
    if 0 < size < LARGE and not native.translated and not native.body.get("tools"):
        return Document(body, headers=headers)
    return await json_response(body, size=size, headers=headers)


def alias_fields(body: Payload, native: Native) -> None:
    for name, default in (
        ("tools", []),
        ("tool_choice", "auto"),
        ("parallel_tool_calls", True),
    ):
        body.setdefault(name, native.body.get(name, default))
    body["usage"] = response_usage(body.get("usage"))


@dataclass(frozen=True, slots=True)
class _NativeStream:
    native: Native
    adapter: ResponseAdapter
    meter: Meter | None
    stored_id: str | None
    inputs: str | list[Payload] | None
    routed: bool

    def _kind(self, event: Payload) -> str:
        kind: str = event["type"]
        if self.routed and (event.get("error") or kind in ("response.failed", "error")):
            failover.in_band(self.meter, event.get("response") or event)
        if (
            not re.fullmatch(r"[a-z_][a-z0-9_.]{0,96}", kind)
            or event.get("error")
            or kind == "error"
        ):
            raise ValueError
        if (
            self.routed
            and kind == "response.completed"
            and event["response"].get("output") == []
        ):
            capture_usage(event["response"], self.meter)
            if self.meter:
                self.meter.observation.failure = "empty_response"
            raise ValueError
        return kind

    def _rewrite(self, event: Payload, public_id: str | None) -> Payload:
        if public_id and "response_id" in event:
            event["response_id"] = public_id
        if "response" not in event:
            return {}
        nested: Payload = event.get("response") or {}
        if public_id:
            nested.update(id=public_id, store=bool(self.stored_id))
        if self.routed:
            nested["model"] = self.native.body["model"]
            alias_fields(nested, self.native)
        if self.native.previous_id:
            nested["previous_response_id"] = self.native.previous_id
        if self.native.conversation:
            nested["conversation"] = {"id": self.native.conversation.row.id}
        return nested

    async def _publish(
        self, event: Payload, public_id: str | None, done: bool, raw: bytes
    ) -> bytes:
        conversation = self.native.conversation
        if not (public_id or conversation or self.native.previous_id):
            return raw
        if "response" not in event and "response_id" not in event:
            return raw
        nested = self._rewrite(event, public_id)
        if done and (self.stored_id or conversation):
            error = await response_store.save(
                self.meter, nested, self.stored_id, conversation, self.inputs
            )
            if error is not None:
                raise ValueError
        # Alias frames can inherit the entire tool catalog.
        size = None if self.routed and self.native.body.get("tools") else len(raw)
        return await sized_compute(size, render, event)

    async def events(self, response: httpx.Response) -> AsyncGenerator[bytes, None]:
        public_id = self.stored_id or (
            response_store.identifier() if self.routed else None
        )
        try:
            async for raw in event_data(response):
                event = await decode(raw, object_pairs_hook=unique_object)
                kind = self._kind(event)
                done = self.adapter.event(event, self.meter)
                raw = await self._publish(event, public_id, done, raw)
                yield b"event: " + kind.encode() + b"\ndata: " + raw + b"\n\n"
                if done:
                    return
        except (
            httpx.HTTPError,
            ValueError,
            TypeError,
            AttributeError,
            KeyError,
            RecursionError,
            TimeoutError,
        ):
            pass
        if self.meter:
            mark_stream_error(self.meter)
        yield (
            "event: error\ndata: " + json.dumps(self.adapter.interrupted()) + "\n\n"
        ).encode()

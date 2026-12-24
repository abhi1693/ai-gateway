"""Public Chat Completions envelopes and bounded server-sent event delivery."""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack
from functools import partial
from typing import TYPE_CHECKING, Any

import httpx
from api import console
from concurrency.async_work import decode, encode
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from inference import execution, failover, searxng
from observability.usage import Usage
from protocols.contracts import unique_object
from providers.base import model_id
from providers.provider_errors import diagnostic
from providers.transport import bounded
from sqlalchemy.exc import SQLAlchemyError

if TYPE_CHECKING:
    from identity.token_policy import Meter
    from starlette.types import Message, Receive, Scope, Send
    from storage.stored_chats import Recording


def metadata(model: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex,
        "created": int(time.time()),
        "model": model,
    }


def capture_usage(body: object, meter: "Meter | None") -> dict[str, Any]:
    """Count usable counters even when the answer itself must be rejected."""
    if not isinstance(body, dict):
        return {}
    if pricing := getattr(meter, "pricing", None):
        pricing.capture(body)
    if not isinstance(body.get("usage"), dict):
        return {}
    stats = meter.stats if meter else Usage()
    stats.update(body["usage"])
    return stats.chat()


def _unbilled_rejection(status: int, body: object) -> bool:
    """Only initial HTTP declines with a readable error and no billing evidence."""
    if status not in (400, 422, 429) or not isinstance(body, dict):
        return False
    error = failover.error_fields(body)
    if not any(
        error.get(key) for key in ("message", "code", "type", "detail", "details")
    ):
        return False
    return not any(
        item.get(key)
        for item in (body, error)
        for key in ("usage", "usageMetadata", "cost", "choices", "output", "content")
    )


async def _error_bytes(response: httpx.Response) -> bytearray:
    """Only a complete error body can establish usage or a rejection."""
    raw = bytearray()
    async for chunk in bounded(response, limit=65536):
        raw.extend(chunk)
    return raw


async def error_details(
    response: httpx.Response, meter: "Meter|None", *, openai: bool
) -> dict[str, Any] | None:
    """Read a bounded error once for usage and allowlisted diagnostics."""
    body = None
    mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if response.headers.get("content-encoding", "identity") == "identity" and mime in (
        "application/json",
        "application/problem+json",
        "text/plain",
    ):
        try:
            async with asyncio.timeout(1):
                raw = await _error_bytes(response)
                if mime == "text/plain":
                    body = {"message": raw.decode("utf-8", errors="replace")}
                else:
                    body = await decode(raw, object_pairs_hook=unique_object)
                    capture_usage(body, meter)
        except (TimeoutError, httpx.HTTPError, ValueError, RecursionError):
            pass
    if meter:
        if pricing := getattr(meter, "pricing", None):
            pricing.rejected = _unbilled_rejection(response.status_code, body)
        meter.observation.failure = failover.classify(response.status_code, body)
    return diagnostic(response.headers, body, response.status_code, openai=openai)


_MEDIA_FIELDS = ("images", "videos", "audio")
_EMPTY_FINISH_REASONS = ("length", "content_filter")
_FINISH_REASONS = (None, "stop", *_EMPTY_FINISH_REASONS)


def _result_metadata(
    data: dict[str, Any], model: str, stream: dict[str, Any] | None
) -> dict[str, Any]:
    streaming = stream is not None
    result = dict(stream) if stream is not None else metadata(model)
    result["object"] = "chat.completion.chunk" if streaming else "chat.completion"
    result["model"] = model_id(data.get("model", result["model"]))
    if "created" in data:
        if type(data["created"]) is not int or not 0 <= data["created"] < 2**53:
            raise ValueError
        result["created"] = data["created"]
    for key in ("id", "system_fingerprint", "service_tier"):
        if data.get(key) is not None:
            value = data[key]
            if (
                not isinstance(value, str)
                or not value.isprintable()
                or len(value) > 512
            ):
                raise ValueError
            result[key] = value
    return result


def _complete_message(
    message: dict[str, Any], part: dict[str, Any], finish: object
) -> dict[str, Any]:
    for key in _MEDIA_FIELDS:
        if part.get(key) is not None and part[key] != []:
            message[key] = part[key]
    if (
        part.get("content") is None
        and not any(message.get(key) for key in _MEDIA_FIELDS)
        and not message.get("tool_calls")
        and not part.get("refusal")
        and finish not in _EMPTY_FINISH_REASONS
    ):
        raise ValueError
    message.setdefault("role", "assistant")
    return message


def _public_message(
    part: object, finish: object, *, streaming: bool, allow_calls: bool = False
) -> dict[str, Any]:
    if (
        not isinstance(part, dict)
        or part.get("role", "assistant") != "assistant"
        or (part.get("tool_calls") and not allow_calls)
        or part.get("function_call")
    ):
        raise ValueError
    for key in ("content", "refusal"):
        if part.get(key) is not None and not isinstance(part[key], str):
            raise ValueError
    message = {
        k: part[k] for k in ("role", "content", "refusal", "annotations") if k in part
    }
    if allow_calls and (not streaming or part.get("tool_calls")):
        calls = part.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            raise ValueError
        message["tool_calls"] = calls
    if streaming:
        return message
    return _complete_message(message, part, finish)


def _public_choices(
    choices: list[object], *, streaming: bool, translated: bool = False
) -> list[dict[str, Any]]:
    result = []
    indices = set()
    field = "delta" if streaming else "message"
    for i, choice in enumerate(choices):
        if not isinstance(choice, dict):
            raise TypeError
        finish = choice.get("finish_reason")
        index = choice.get("index", i)
        if type(index) is not int or index < 0 or index in indices:
            raise ValueError
        allow_calls = translated and (
            finish == "tool_calls" or (streaming and finish is None)
        )
        if not allow_calls and finish not in _FINISH_REASONS:
            raise ValueError
        indices.add(index)
        message = _public_message(
            choice.get(field), finish, streaming=streaming, allow_calls=allow_calls
        )
        result.append({"index": index, field: message, "finish_reason": finish})
    return result


def public_result(
    data: object,
    model: str,
    *,
    stream: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
    translated: bool = False,
) -> dict[str, Any]:
    if (
        not isinstance(data, dict)
        or "error" in data
        or not isinstance(data.get("choices"), list)
    ):
        raise ValueError
    streaming = stream is not None
    if not data["choices"] and not (streaming and usage):
        raise ValueError
    result = _result_metadata(data, model, stream)
    result["choices"] = _public_choices(
        data["choices"], streaming=streaming, translated=translated
    )
    if usage:
        result["usage"] = usage
    return result


def _event_payload(line: bytes) -> bytes | None:
    line = line.strip()
    if not line or line.startswith((b":", b"event:", b"id:", b"retry:")):
        return None
    if not line.startswith(b"data:"):
        raise ValueError
    return line[5:].strip()


async def event_data(response: httpx.Response) -> AsyncIterator[bytes]:
    """Parse data lines without repeatedly copying the remaining response."""
    pending = bytearray()
    # The alias router may read the first event in a different task from
    # the delivery task. Never suspend a timeout context across a yield.
    end = asyncio.get_running_loop().time() + 300
    chunks = bounded(response)
    while True:
        async with asyncio.timeout_at(end):
            chunk = await anext(chunks, None)
        if chunk is None:
            if not pending:
                return
            # Do not discard a final provider error if the stream closes
            # before its trailing newline.
            chunk = b"\n"
        fields = chunk.split(b"\n")
        pending.extend(fields[0])
        if len(fields) == 1:
            continue
        fields[0] = bytes(pending)
        pending = bytearray(fields.pop())
        for line in fields:
            payload = _event_payload(line)
            if payload is not None:
                yield payload


def mark_stream_error(
    meter: "Meter | None", *, code: str = "upstream_error", status: int = 502
) -> None:
    priming = getattr(meter, "priming", False)
    if not priming:
        console.annotate(error=code)
    if not meter:
        return
    obs = meter.observation
    obs.success = False
    if not obs.failure:
        if status == 504:
            obs.failure = "timeout"
        else:
            obs.failure = "interrupted" if obs.first else "empty_response"
    if not priming or obs.status < 400:
        obs.status = status
    if meter.run and not priming:
        meter.run.status = status
        meter.call["status"] = status


def stream_error(
    meter: "Meter|None" = None,
    *,
    code: str = "upstream_error",
    status: int = 502,
    message: str | None = None,
) -> str:
    mark_stream_error(meter, code=code, status=status)
    error = {
        "code": code,
        "type": code,
        "message": message or "Upstream stream interrupted",
    }
    return "data: " + json.dumps({"error": error}) + "\n\n"


class _ChatStream:
    """Track provider metadata and completion independently for each choice."""

    def __init__(
        self, model: str, meter: "Meter | None", alias: str | None, translated: bool
    ) -> None:
        self.translated = translated
        self.model = model
        self.meter = meter
        self.alias = alias
        self.meta = metadata(model)
        self.seen: set[int] = set()
        self.finished: set[int] = set()

    def complete(self) -> None:
        if not self.finished or self.seen != self.finished:
            if self.meter and not self.meter.observation.first:
                self.meter.observation.failure = "empty_response"
            raise ValueError
        if self.meter:
            self.meter.observation.completed()

    def chunk(self, data: object) -> dict[str, Any] | None:
        meter = self.meter
        usage = capture_usage(data, meter)
        if isinstance(data, dict) and "error" in data:
            failover.in_band(meter, data)
            raise ValueError
        if (
            meter
            and isinstance(data, dict)
            and data.get("choices") == []
            and not usage
            and not meter.observation.first
        ):
            # A metadata-only frame before the first token is not an empty reply.
            return None
        obj = public_result(
            data, self.model, stream=self.meta, usage=usage, translated=self.translated
        )
        if not self.seen:
            self.meta = {key: obj[key] for key in ("id", "created", "model")}
        if meter:
            meter.observation.reported_model = obj["model"]
        if self.alias:
            obj["model"] = self.alias
        self._observe_choices(obj)
        return obj

    def _observe_choices(self, obj: dict[str, Any]) -> None:
        for choice in obj["choices"]:
            index = choice["index"]
            if index in self.finished:
                raise ValueError
            self.seen.add(index)
            if choice["finish_reason"]:
                self.finished.add(index)
                obj.update(searxng.evidence(self.meter))
            if self.meter and (content := choice["delta"].get("content")):
                self.meter.observation.token()
                if index == 0:
                    self.meter.observation.fragment(content)


async def _encode_chunk(
    stream: _ChatStream, raw: bytes, hide_usage: bool
) -> str | None:
    data = await decode(raw, object_pairs_hook=unique_object)
    obj = stream.chunk(data)
    if obj is None:
        return None
    if hide_usage:
        obj.pop("usage", None)
        if not obj["choices"]:
            return None
    return "data: " + await encode(obj, len(raw), allow_nan=False) + "\n\n"


async def events(
    response: httpx.Response,
    model: str,
    meter: "Meter|None" = None,
    hide_usage: bool = False,
    *,
    alias: str | None = None,
    translated: bool = False,
) -> "AsyncGenerator[str,None]":
    stream = _ChatStream(model, meter, alias, translated)
    try:
        async for raw in event_data(response):
            if raw == b"[DONE]":
                stream.complete()
                yield "data: [DONE]\n\n"
                return
            chunk = await _encode_chunk(stream, raw, hide_usage)
            if chunk is not None:
                yield chunk
    except (TimeoutError, httpx.TimeoutException):
        yield stream_error(meter, code="provider_timeout", status=504)
        return
    except httpx.HTTPError:
        if meter:
            meter.observation.failure = "interrupted"
    except (ValueError, TypeError, RecursionError):
        if meter and not meter.observation.failure:
            meter.observation.failure = "invalid_response"
    yield stream_error(meter)


def _starts_answer(choice: dict[str, Any]) -> bool:
    delta = choice["delta"]
    return bool(
        (delta.get("content") or "").strip()
        or delta.get("tool_calls")
        or delta.get("refusal")
        or choice.get("finish_reason") in _EMPTY_FINISH_REASONS
    )


class Stream(StreamingResponse):
    """Own transport and capacity until delivery, cancellation or disconnect."""

    body_iterator: AsyncGenerator[str | bytes, None]

    def __init__(
        self, content: AsyncGenerator[str | bytes, None], stack: AsyncExitStack
    ) -> None:
        super().__init__(
            content,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self.stack = stack
        self.recording: Recording | None = None

    @staticmethod
    async def ready(frame: str | bytes) -> bool | None:
        if frame.strip() in ("data: [DONE]", b"data: [DONE]"):
            return None
        obj = await decode(frame[6:])
        if "error" in obj:
            return None
        return any(_starts_answer(item) for item in obj["choices"])

    @staticmethod
    def terminal(frame: bytes) -> bool:
        return frame == b"data: [DONE]\n\n"

    @staticmethod
    def failure(code: str, status: int, message: str) -> bytes:
        return stream_error(code=code, status=status, message=message).encode()

    async def prime(self, meter: "Meter") -> bool:
        """Hold role/usage frames until real output or a terminal rejection."""
        source = self.body_iterator
        prefix = []
        size = 0
        meter.priming = True
        try:
            async for frame in source:
                ready = await self.ready(frame)
                if ready is None:
                    break
                prefix.append(frame)
                if ready:
                    # Delivery can fail before replay() is ever entered.
                    self.stack.push_async_callback(source.aclose)
                    self.body_iterator = replay(prefix, source)
                    return True
                size += len(frame)
                if len(prefix) >= 32 or size > 65536:
                    # An active but malformed stream may already be billable.
                    meter.observation.failure = "invalid_response"
                    break
        finally:
            meter.priming = False
        await source.aclose()
        obs = meter.observation
        obs.success = False
        obs.failure = obs.failure or "empty_response"
        if obs.status < 400:
            obs.status = 502
        return False

    async def _deliver(self, send: "Send", message: "Message") -> None:
        # A client treats [DONE] as success. Withhold it until the ledger
        # commits. HTTP status cannot change once a stream has started.
        if self.terminal(message.get("body", b"")):
            try:
                await self.stack.aclose()
            except SQLAlchemyError:
                message = {
                    **message,
                    "body": self.failure(
                        code="configuration_unavailable",
                        status=503,
                        message="Could not confirm request accounting",
                    ),
                }
        if self.recording and message.get("body"):
            message = {**message, "body": await self.recording.frame(message["body"])}
        await send(message)

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        deliver = partial(self._deliver, send)
        try:
            await execution.watched(scope, receive, self.stream_response(deliver))
        except TimeoutError:
            await send(
                {
                    "type": "http.response.body",
                    "body": self.failure(
                        code="alias_deadline_exceeded",
                        status=504,
                        message="Alias deadline exceeded",
                    ),
                    "more_body": False,
                }
            )
        except (HTTPException, OSError):
            pass
        finally:
            await self._close()

    async def _close(self) -> None:
        try:
            await self.body_iterator.aclose()
        finally:
            try:
                await self.stack.aclose()
            except SQLAlchemyError as exc:
                # The stream was already interrupted.
                console.log.warning("Stream settlement failed (%s)", type(exc).__name__)


async def replay(
    prefix: list[str | bytes], source: AsyncIterator[str | bytes]
) -> AsyncGenerator[str | bytes, None]:
    for frame in prefix:
        yield frame
    async for frame in source:
        yield frame

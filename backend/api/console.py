"""Allowlisted HTTP and WebSocket events. Never log raw URLs or headers."""

import asyncio
import atexit
import json
import logging
import queue
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from logging.handlers import QueueHandler, QueueListener
from typing import TYPE_CHECKING, Any

from config.settings import RuntimeSettings
from observability.timeline import Timeline

if TYPE_CHECKING:
    from observability.telemetry import Observer
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("router")
_context: (
    "ContextVar[tuple[Timeline, dict[str, str | int], Observer | None] | None]"
) = ContextVar("request_log", default=None)
_API_PATHS = {
    "/v1/models",
    "/v1/rerank",
    "/v1/moderations",
    "/v1/embeddings",
    "/v1/audio/transcriptions",
    "/v1/audio/translations",
    "/v1/audio/speech",
    "/v1/images/generations",
    "/v1/images/edits",
    "/v1/images/variations",
    "/v1/videos",
    "/v1/messages/count_tokens",
    "/v1/responses/input_tokens",
    "/v1/messages",
    "/v1/responses",
    "/v1/chat/completions",
    "/v1/chat/completions/validate",
    "/v1/feedback",
    "/v1/traces",
    "/v1/systemone",
}
_APP_LOGGERS = {"router", "metadata", "telemetry", "insights", "database", "pool"}


def safe_record(record: logging.LogRecord) -> bool | logging.LogRecord:
    # Uvicorn includes the raw query in some WebSocket messages, and library
    # exceptions may contain SQL arguments, headers, or upstream responses.
    if record.name in _APP_LOGGERS and not record.exc_info:
        return True
    if record.levelno < logging.WARNING:
        return False
    source = record.name.split(".", 1)[0]
    if source not in _APP_LOGGERS | {
        "uvicorn",
        "websockets",
        "asyncio",
        "sqlalchemy",
        "httpx",
    }:
        source = "runtime"
    kind = (
        record.exc_info[0].__name__
        if record.exc_info and record.exc_info[0]
        else "warning"
    )
    return logging.LogRecord(
        source, record.levelno, "", 0, "Runtime event (%s)", (kind,), None
    )


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "fields", None)
        if event is None:
            event = {"message": record.getMessage()}
        return json.dumps(
            {
                "timestamp": record.created,
                "level": record.levelname,
                "logger": record.name,
                **event,
            }
        )


class LogQueue(QueueHandler):
    dropped = 0

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            # A slow container log sink must never hold up inference.
            type(self).dropped += 1


class LogWriter(QueueListener):
    _sentinel: None = None

    def enqueue_sentinel(self) -> None:
        # Only runs at process exit, after the event loop has stopped.
        if isinstance(self.queue, queue.Queue):
            self.queue.put(self._sentinel)
        else:
            super().enqueue_sentinel()


def configure() -> None:
    config = RuntimeSettings()
    handler = logging.StreamHandler()
    buffered = LogQueue(queue.Queue(maxsize=2048))
    buffered.addFilter(safe_record)
    buffered.setFormatter(logging.Formatter("%(message)s"))
    handler.setFormatter(
        JsonFormatter()
        if config.log_format == "json"
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    writer = LogWriter(buffered.queue, handler)
    writer.start()
    atexit.register(writer.stop)
    logging.basicConfig(level=config.log_level, handlers=[buffered])
    logging.getLogger("httpx").setLevel(logging.WARNING)


def event(level: int, **fields: object) -> None:
    log.log(
        level, " ".join(f"{k}={v}" for k, v in fields.items()), extra={"fields": fields}
    )


def annotate(
    *,
    cost_reason: str | None = None,
    provider_error: dict[str, Any] | None = None,
    **fields: object,
) -> None:
    context = _context.get()
    if context is None:
        return
    clock, saved, _ = context
    for k, v in fields.items():
        if k in {
            "trace",
            "variant",
            "attempts",
            "outcome",
            "tokens",
            "error",
            "validation",
        }:
            saved[k] = v if type(v) is int else label(v)
    if "error" not in fields:
        return
    clock.error = str(saved["error"])
    # Bind the status to this failure only, including nested calls.
    clock.cost_reason = cost_reason
    if clock.cost_reason:
        saved["cost_reason"] = label(clock.cost_reason)
    else:
        saved.pop("cost_reason", None)
    clock.provider_error = provider_error
    status = fields.get("provider_status")
    if type(status) is int and 100 <= status <= 599:
        clock.provider_status = saved["provider_status"] = status
    else:
        clock.provider_status = None
        saved.pop("provider_status", None)


def recovered() -> None:
    """A handled provider failure belongs on its attempt, not the final response."""
    context = _context.get()
    if context:
        clock, saved, _ = context
        clock.error = clock.cost_reason = None
        clock.provider_status = clock.provider_error = None
        for key in ("error", "provider_status", "cost_reason"):
            saved.pop(key, None)


@contextmanager
def phase(name: str) -> Iterator[None]:
    context = _context.get()
    start = time.monotonic()
    try:
        yield
    finally:
        if context:
            context[0].mark(name, start)


def signal(kind: str, value: str) -> None:
    context = _context.get()
    if context and kind == "reset" and len(context[0].reset_decisions) < 16:
        context[0].reset_decisions.append(value)
    if context and context[2]:
        signals = context[2].signals
        if kind == "reset":
            signals.resets.labels(value).inc()
        elif kind == "socket":
            signals.socket.labels(value).inc()


def label(value: object) -> str:
    if isinstance(value, str) and re.fullmatch(r"[\w.:/@+-]{1,120}", value, re.ASCII):
        return value
    return "-"


def dispatch(role: str) -> None:
    context = _context.get()
    if context:
        event(logging.INFO, event="dispatch", id=context[0].id, role=role)


@dataclass(slots=True)
class _Delivery:
    """Per-request state recorded after the ASGI server accepts each message."""

    clock: Timeline
    observer: "Observer | None"
    receive: "Receive"
    send: "Send"
    status: int = 500
    first: int | None = None
    started: float | None = None
    sent: bool = False
    accepted: bool = False
    stream_done: bool = False
    disconnected: bool = False

    async def read(self) -> "Message":
        message = await self.receive()
        if message["type"] == "http.disconnect" and not self.sent:
            self.disconnected = True
        return message

    def _start(self, message: "Message") -> "Message":
        self.status = message.get("status", 101)
        headers = [
            (k, v)
            for k, v in message.get("headers", [])
            if k.lower() != b"x-request-id"
        ]
        headers.append((b"x-request-id", self.clock.id.encode()))
        self.started = time.monotonic()
        return {**message, "headers": headers}

    def _body(self, message: "Message") -> None:
        body = message.get("body", b"")
        if body == b"data: [DONE]\n\n":
            self.stream_done = True
        elif (
            body
            and self.first is None
            and self.status == 200
            and not (self.clock.streaming and body.startswith(b'data: {"error":'))
        ):
            self.first = self.clock.offset()
        if not message.get("more_body"):
            self.sent = True

    async def capture(self, message: "Message") -> None:
        kind = message["type"]
        if kind in (
            "http.response.start",
            "websocket.http.response.start",
            "websocket.accept",
        ):
            message = self._start(message)
        await self.send(message)
        if kind == "websocket.accept":
            self.accepted = True
            signal("socket", "opened")
            if self.observer:
                self.observer.signals.sessions.inc()
        elif kind == "http.response.body":
            self._body(message)

    def finish_socket(self) -> None:
        outcome = "closed" if self.accepted else "rejected"
        signal("socket", outcome)
        if self.observer and self.accepted:
            self.observer.signals.sessions.dec()
        event(
            logging.INFO,
            event="websocket",
            id=self.clock.id,
            outcome=outcome,
            duration_ms=self.clock.offset(),
        )

    def finish_http(self, scope: "Scope", observer: "Observer") -> None:
        job = scope.get("execution")
        if (self.disconnected or self.status == 499) and not scope.get("job_claim"):
            observer.signals.disconnects.labels(
                "admitted" if job and job.registered else "early"
            ).inc()
        if (
            job
            and job.registered
            and job.timeline.streaming
            and self.status == 200
            and not self.stream_done
        ):
            self.sent = False
        try:
            observer.finish(scope, self.status, self.sent, self.first, self.clock.error)
        except Exception as exc:  # noqa: BLE001
            # A broken exporter must never turn a paid answer into an SDK retry.
            observer.signals.dropped.labels("observer").inc()
            log.warning("Monitoring sample dropped (%s)", type(exc).__name__)

    def log_http(self, scope: "Scope", fields: dict[str, str | int]) -> None:
        if scope["path"].startswith("/_next/"):
            return
        template = getattr(scope.get("route"), "path", None) or "unmatched"
        if scope.get("job_claim"):
            template = "background_inference"
        elif scope["path"] in _API_PATHS:
            template = scope["path"]
        event(
            (
                logging.INFO
                if self.status < 400 and not self.clock.error
                else logging.WARNING
            ),
            event="request",
            method=label(scope["method"]),
            path=template,
            status=self.status,
            duration_ms=self.clock.offset(),
            id=self.clock.id,
            **fields,
        )


class RequestLog:
    def __init__(self, app: "ASGIApp", observer: "Observer|None" = None) -> None:
        self.app = app
        self.observer = observer

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        protocol = scope["type"]
        if protocol not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        clock = scope["timeline"] = Timeline()
        delivery = _Delivery(clock, self.observer, receive, send)
        fields: dict[str, str | int] = {}
        token = _context.set((clock, fields, self.observer))
        if self.observer:
            self.observer.signals.active.labels(protocol).inc()
        try:
            await self.app(scope, delivery.read, delivery.capture)
        except asyncio.CancelledError:
            if delivery.started is None:
                delivery.status = 499
            raise
        except (BrokenPipeError, ConnectionResetError):
            delivery.disconnected = True
            raise
        finally:
            if delivery.started is not None:
                clock.mark("delivery", delivery.started)
            if protocol == "websocket":
                delivery.finish_socket()
            elif self.observer:
                delivery.finish_http(scope, self.observer)
            if self.observer:
                self.observer.signals.active.labels(protocol).dec()
            _context.reset(token)
            if protocol == "http":
                delivery.log_http(scope, fields)

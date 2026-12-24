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
    if context is not None:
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
        if "error" in fields:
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


class RequestLog:
    def __init__(self, app: "ASGIApp", observer: "Observer|None" = None) -> None:
        self.app = app
        self.observer = observer

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        protocol = scope["type"]
        if protocol not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        clock = scope["timeline"] = Timeline()
        status = 500
        fields: dict[str, str | int] = {}
        token = _context.set((clock, fields, self.observer))
        first: int | None = None
        started: float | None = None
        sent = False
        accepted = False
        stream_done = False
        disconnected = False
        if self.observer:
            self.observer.signals.active.labels(protocol).inc()

        async def read() -> "Message":
            nonlocal disconnected
            message = await receive()
            if message["type"] == "http.disconnect" and not sent:
                disconnected = True
            return message

        async def capture(message: "Message") -> None:
            nonlocal status, first, started, sent, accepted, stream_done
            kind = message["type"]
            if kind in (
                "http.response.start",
                "websocket.http.response.start",
                "websocket.accept",
            ):
                status = message.get("status", 101)
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"x-request-id"
                ]
                message = {
                    **message,
                    "headers": [*headers, (b"x-request-id", clock.id.encode())],
                }
                started = time.monotonic()
            await send(message)
            if kind == "websocket.accept":
                accepted = True
                signal("socket", "opened")
                if self.observer:
                    self.observer.signals.sessions.inc()
            if kind == "http.response.body":
                if body := message.get("body"):
                    if body == b"data: [DONE]\n\n":
                        stream_done = True
                    elif (
                        first is None
                        and status == 200
                        and not (
                            clock.streaming and body.startswith(b'data: {"error":')
                        )
                    ):
                        first = clock.offset()
                if not message.get("more_body"):
                    sent = True

        try:
            await self.app(scope, read, capture)
        except asyncio.CancelledError:
            if started is None:
                status = 499
            raise
        except (BrokenPipeError, ConnectionResetError):
            disconnected = True
            raise
        finally:
            if started is not None:
                clock.mark("delivery", started)
            if protocol == "websocket":
                signal("socket", "closed" if accepted else "rejected")
                if self.observer and accepted:
                    self.observer.signals.sessions.dec()
                event(
                    logging.INFO,
                    event="websocket",
                    id=clock.id,
                    outcome="closed" if accepted else "rejected",
                    duration_ms=clock.offset(),
                )
            elif self.observer:
                job = scope.get("execution")
                if (disconnected or status == 499) and not scope.get("job_claim"):
                    self.observer.signals.disconnects.labels(
                        "admitted" if job and job.registered else "early"
                    ).inc()
                if (
                    job
                    and job.registered
                    and job.timeline.streaming
                    and status == 200
                    and not stream_done
                ):
                    sent = False
                try:
                    self.observer.finish(scope, status, sent, first, clock.error)
                # isolate monitoring from paid requests
                except Exception as exc:  # noqa: BLE001
                    # A broken exporter must never turn a paid answer into an SDK retry.
                    self.observer.signals.dropped.labels("observer").inc()
                    log.warning("Monitoring sample dropped (%s)", type(exc).__name__)
            if self.observer:
                self.observer.signals.active.labels(protocol).dec()
            _context.reset(token)
            if protocol == "http" and not scope["path"].startswith("/_next/"):
                template = getattr(scope.get("route"), "path", None) or "unmatched"
                if scope.get("job_claim"):
                    template = "background_inference"
                elif scope["path"] in _API_PATHS:
                    template = scope["path"]
                event(
                    (
                        logging.INFO
                        if status < 400 and not clock.error
                        else logging.WARNING
                    ),
                    event="request",
                    method=label(scope["method"]),
                    path=template,
                    status=status,
                    duration_ms=clock.offset(),
                    id=clock.id,
                    **fields,
                )

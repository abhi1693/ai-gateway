"""Allowlisted HTTP and WebSocket events. Never log raw URLs or headers."""

import json
import logging
import re
import time
from contextvars import ContextVar

from settings import RuntimeSettings
from timeline import Timeline

log = logging.getLogger("router")
_context = ContextVar("request_log", default=None)
_API_PATHS = {
    "/v1/models",
    "/v1/chat/completions",
    "/v1/chat/completions/validate",
    "/v1/feedback",
    "/v1/traces",
    "/v1/systemone",
}
_APP_LOGGERS = {"router", "metadata", "telemetry", "insights", "database", "pool"}


def safe_record(record):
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
    def format(self, record):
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


def configure():
    config = RuntimeSettings()
    handler = logging.StreamHandler()
    handler.addFilter(safe_record)
    handler.setFormatter(
        JsonFormatter()
        if config.log_format == "json"
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    logging.basicConfig(level=config.log_level, handlers=[handler])
    logging.getLogger("httpx").setLevel(logging.WARNING)


def event(level, **fields):
    log.log(
        level, " ".join(f"{k}={v}" for k, v in fields.items()), extra={"fields": fields}
    )


def annotate(**fields):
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
            clock.error = saved["error"]


def signal(kind, value):
    context = _context.get()
    if context and kind == "reset" and len(context[0].reset_decisions) < 16:
        context[0].reset_decisions.append(value)
    if context and context[2]:
        signals = context[2].signals
        if kind == "reset":
            signals.resets.labels(value).inc()
        elif kind == "socket":
            signals.socket.labels(value).inc()


def label(value):
    if isinstance(value, str) and re.fullmatch(r"[\w.:/@+-]{1,120}", value, re.ASCII):
        return value
    return "-"


def dispatch(role):
    context = _context.get()
    if context:
        event(logging.INFO, event="dispatch", id=context[0].id, role=role)


class RequestLog:
    def __init__(self, app, observer=None):
        self.app = app
        self.observer = observer

    async def __call__(self, scope, receive, send):
        protocol = scope["type"]
        if protocol not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        clock = scope["timeline"] = Timeline()
        status = 500
        fields = {}
        token = _context.set((clock, fields, self.observer))
        first = None
        started = None
        sent = False
        accepted = False
        stream_done = False
        disconnected = False
        if self.observer:
            self.observer.signals.active.labels(protocol).inc()

        async def read():
            nonlocal disconnected
            message = await receive()
            if message["type"] == "http.disconnect" and not sent:
                disconnected = True
            return message

        async def capture(message):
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
                if disconnected or status == 499:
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
                except Exception as exc:  # noqa: BLE001 - isolate monitoring from paid requests
                    # A broken exporter must never turn a paid answer into an SDK retry.
                    self.observer.signals.dropped.labels("observer").inc()
                    log.warning("Monitoring sample dropped (%s)", type(exc).__name__)
            if self.observer:
                self.observer.signals.active.labels(protocol).dec()
            _context.reset(token)
            if protocol == "http" and not scope["path"].startswith("/_next/"):
                template = getattr(scope.get("route"), "path", None) or "unmatched"
                if scope["path"] in _API_PATHS:
                    template = scope["path"]
                event(
                    logging.INFO
                    if status < 400 and not clock.error
                    else logging.WARNING,
                    event="request",
                    method=label(scope["method"]),
                    path=template,
                    status=status,
                    duration_ms=clock.offset(),
                    id=clock.id,
                    **fields,
                )

"""Small allowlisted access log. Raw URLs can contain OAuth codes."""

import logging
import re
import secrets
import time
from contextvars import ContextVar

from settings import RuntimeSettings

log = logging.getLogger("router")
_context = ContextVar("request_log", default=None)


def configure():
    logging.basicConfig(
        level=RuntimeSettings().log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


def annotate(**fields):
    context = _context.get()
    if context is not None:
        context.update(fields)


def label(value):
    # Only use identifiers selected from a saved policy or authorized catalogue.
    if isinstance(value, str) and re.fullmatch(r"[\w.:/@+-]{1,120}", value, re.ASCII):
        return value
    return "-"


def dispatch(model, role="answer"):
    context = _context.get()
    if context:
        log.info(
            "event=dispatch id=%s role=%s model=%s", context["id"], role, label(model)
        )


class RequestLog:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith("/_next/"):
            return await self.app(scope, receive, send)
        start = time.monotonic()
        status = 500
        context = {"id": secrets.token_hex(8)}
        token = _context.set(context)

        async def capture(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            _context.reset(token)
            # Framework route templates never include user-supplied path values.
            template = getattr(scope.get("route"), "path", None) or "unmatched"
            if scope["path"] in {
                "/v1/models",
                "/v1/chat/completions",
                "/v1/chat/completions/validate",
                "/v1/feedback",
                "/v1/traces",
                "/v1/systemone",
            }:
                template = scope["path"]
            fields = " ".join(f"{k}={label(str(v))}" for k, v in context.items())
            log.log(
                logging.INFO if status < 400 else logging.WARNING,
                "event=request method=%s path=%s status=%d duration_ms=%d %s",
                label(scope["method"]),
                template,
                status,
                round((time.monotonic() - start) * 1000),
                fields,
            )

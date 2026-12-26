"""Request logging must never leak third-party details or interrupt delivery."""

import asyncio
import io
import json
import logging
import queue
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from api import console


@pytest.mark.parametrize("format_name", ["json", "text"])
def test_configured_sink_drains_records_with_third_party_details_removed(
    monkeypatch, format_name
):
    sink = io.StringIO()
    configuration = {}
    stops = []
    monkeypatch.setenv("LOG_FORMAT", format_name)
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setattr(sys, "stderr", sink)
    monkeypatch.setattr(console, "atexit", SimpleNamespace(register=stops.append))
    monkeypatch.setattr(
        logging, "basicConfig", lambda **settings: configuration.update(settings)
    )
    httpx = logging.getLogger("httpx")
    previous = httpx.level
    try:
        console.configure()
        assert configuration["level"] == "INFO"
        assert httpx.level == logging.WARNING
        (handler,) = configuration["handlers"]
        handler.handle(
            logging.LogRecord(
                "router", logging.INFO, "", 0, "Request completed", (), None
            )
        )
        handler.handle(
            logging.LogRecord(
                "unknown.provider", logging.WARNING, "", 0, "private detail", (), None
            )
        )
    finally:
        httpx.setLevel(previous)
        for stop in stops:
            stop()
    output = sink.getvalue()
    assert "private detail" not in output
    assert "Request completed" in output
    assert "Runtime event (warning)" in output
    if format_name == "json":
        assert [json.loads(line)["logger"] for line in output.splitlines()] == [
            "router",
            "runtime",
        ]


def test_full_sink_drops_the_new_sample_without_losing_queued_events(monkeypatch):
    monkeypatch.setattr(console.LogQueue, "dropped", 0)
    backlog = queue.Queue(maxsize=1)
    handler = console.LogQueue(backlog)
    backlog.put("first")
    handler.enqueue(logging.LogRecord("router", logging.INFO, "", 0, "next", (), None))
    assert handler.dropped == 1
    assert backlog.get_nowait() == "first"
    unbounded = queue.SimpleQueue()
    console.LogWriter(unbounded).enqueue_sentinel()
    assert unbounded.get_nowait() is None


async def test_broken_sample_export_never_retries_a_delivered_response(caplog):
    observer = Mock()
    observer.finish.side_effect = RuntimeError("private detail")
    send = AsyncMock()
    scope = {"type": "http", "path": "/private-value", "method": "GET"}

    async def app(scope, receive, send):
        console.annotate(
            trace="private detail",
            error="failed",
            provider_status=429,
            cost_reason="limited",
        )
        console.recovered()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"X-Request-ID", b"untrusted")],
            }
        )
        await send({"type": "http.response.body", "body": b"answer"})

    with caplog.at_level(logging.INFO, logger="router"):
        await console.RequestLog(app, observer)(scope, AsyncMock(), send)
    assert send.await_count == 2
    assert send.await_args_list[0].args[0]["headers"] == [
        (b"x-request-id", scope["timeline"].id.encode())
    ]
    assert send.await_args.args[0]["body"] == b"answer"
    observer.signals.dropped.labels.assert_called_once_with("observer")
    observer.signals.dropped.labels.return_value.inc.assert_called_once()
    assert "Monitoring sample dropped (RuntimeError)" in caplog.text
    assert "trace=-" in caplog.text
    assert "private" not in caplog.text
    assert "limited" not in caplog.text


@pytest.mark.parametrize(
    "failure", [BrokenPipeError, ConnectionResetError, asyncio.CancelledError]
)
async def test_disconnects_propagate_and_always_close_the_request_sample(failure):
    observer = Mock()
    scope = {"type": "http", "path": "/v1/responses", "method": "POST"}

    async def abort(scope, receive, send):
        raise failure

    log = console.RequestLog(abort, observer)
    receive, send = AsyncMock(), AsyncMock()
    with pytest.raises(failure):
        await log(scope, receive, send)
    observer.signals.disconnects.labels.assert_called_once_with("early")
    observer.signals.active.labels.return_value.dec.assert_called_once()
    assert observer.finish.call_args.args[2] is False
    if failure is asyncio.CancelledError:
        assert observer.finish.call_args.args[1] == 499

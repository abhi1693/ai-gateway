"""Realtime handshakes, policy validation, redaction and session accounting."""

import asyncio
import json
import time
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from costs import ledger
from costs.models import CostCall
from fastapi import FastAPI
from fastapi.testclient import TestClient
from inference.completions import Admission
from inference.service import Router
from model_registry.resolve import Binding
from protocols import realtime
from providers.registry import builtin
from sqlmodel import select
from starlette.websockets import WebSocketDisconnect
from storage import database as db
from test_embedding_providers import configure
from test_realtime import AUTH, Remote

PATH = "/v1/realtime?model=a/m"


def usage():
    binding = Binding("conn", "openrouter", False, {})
    price = ledger.calculator(binding, "m", {}, "realtime", {}, "realtime", time.time())
    return realtime.SessionUsage(price)


@pytest.mark.parametrize(
    "raw,error",
    [
        (1, ValueError),
        ("é" * (realtime.LIMIT // 2 + 1), ValueError),
        ("[]", TypeError),
        ('{"type":0}', TypeError),
        ('{"type":"x","type":"y"}', ValueError),
    ],
)
def test_invalid_event_envelope(raw, error):
    with pytest.raises(error):
        realtime.event(raw)


@pytest.mark.parametrize(
    "service,data",
    [
        ("vllm", {"type": "response.create"}),
        ("vllm", {"type": "session.update", "session": {}}),
        ("mistral", {"type": "session.update", "tools": []}),
        ("mistral", {"type": "response.create"}),
        ("openai", {"type": "response.create", "response": {"prompt": {"id": "p"}}}),
        (
            "openai",
            {"type": "session.update", "session": {"input_audio_transcription": True}},
        ),
        (
            "openai",
            {
                "type": "session.update",
                "session": {"audio": {"input": {"transcription": {"model": "other"}}}},
            },
        ),
        ("openai", {"type": "session.update", "session": {"audio": []}}),
        ("openai", {"type": "session.update", "session": {"audio": False}}),
        ("openai", {"type": "session.update", "session": {"audio": {"input": None}}}),
    ],
)
def test_client_settings_cannot_change_model_or_enable_unmetered_services(
    service, data
):
    with pytest.raises(ValueError):
        realtime.client_event(json.dumps(data), "m", 120, service)


@pytest.mark.parametrize(
    "service,extra,expected",
    [
        ("vllm", {}, {"model": "m"}),
        (
            "mistral",
            {"audio_format": {"encoding": "pcm"}},
            {"audio_format": {"encoding": "pcm"}},
        ),
        ("openai", {}, {"session": {"max_output_tokens": 120}}),
        ("xai", {}, {"session": {}}),
    ],
)
def test_supported_session_options_keep_provider_protocol(service, extra, expected):
    message = {"type": "session.update", **extra}
    raw = realtime.client_event(json.dumps(message), "m", 120, service)
    assert json.loads(raw) == {"type": "session.update", **expected}


async def test_provider_socket_rejects_unknown_paths_and_redirects():
    provider = SimpleNamespace(
        base_url="https://compatible.test/v1", oauth=None, openrouter_api=False
    )
    for service in ("groq", "openrouter"):
        with pytest.raises(ValueError):
            await realtime.upstream(provider, builtin(service), "m", ())
    redirect = RuntimeError("unexpected redirect")
    connection = realtime.DirectSocket("ws://worker.test")
    assert connection.process_redirect(redirect) is redirect


def test_reported_session_costs_accumulate_and_incomplete_turns_are_marked():
    session = usage()
    session.observe({"usage": {"cost": 0.125, "total_tokens": 10}})
    session.observe({})
    session.observe({"usage": {"cost": 0.25, "total_tokens": 6}})
    assert session.price.reported == Decimal("0.375")
    assert session.tokens == {"total_tokens": 16}
    assert session.partial


async def test_provider_events_strip_credentials_and_error_details():
    remote = Remote()
    sent = asyncio.Queue()
    incoming = asyncio.Queue()
    ws = SimpleNamespace(
        receive=incoming.get,
        send_json=sent.put,
        send_text=AsyncMock(side_effect=lambda raw: sent.put_nowait(json.loads(raw))),
        scope={"router_valid": AsyncMock(return_value=True)},
    )
    task = asyncio.create_task(realtime.relay(ws, remote, "m", 100, "openai", usage()))
    async with asyncio.timeout(3):
        for kind in ("session.created", "session.updated"):
            await remote.queue.put(
                json.dumps(
                    {
                        "type": kind,
                        "session": {"model": "m", "client_secret": "private"},
                    }
                )
            )
            assert await sent.get() == {"type": kind, "session": {"model": "m"}}
        await remote.queue.put('{"type":"error","error":{"message":"private"}}')
        error = await sent.get()
        assert error["error"]["type"] == "provider_error"
        assert "private" not in json.dumps(error)
        await incoming.put({"type": "websocket.disconnect"})
        await task
    assert remote.sent == []


@pytest.mark.parametrize("revoked", [True, False])
async def test_idle_sessions_close_on_revocation_or_binary_messages(
    monkeypatch, revoked
):
    remote = Remote()
    valid = AsyncMock(return_value=not revoked)
    ws = SimpleNamespace(scope={"router_valid": valid}, receive=asyncio.Queue().get)
    if revoked:
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    else:
        await remote.queue.put(b"unexpected")
    meter = usage()
    async with asyncio.timeout(2):
        with pytest.raises(ValueError if revoked else TypeError):
            await realtime.relay(ws, remote, "m", 100, "openai", meter)
    assert remote.sent == []


@pytest.mark.parametrize(
    "failure,code",
    [
        ("duplicate", 1008),
        ("busy", 1013),
        ("offline", 1011),
        ("revoked", 1008),
    ],
)
async def test_rejected_handshake_releases_slots_and_settles_holds(
    storage, monkeypatch, failure, code
):
    await configure(storage, "openai")
    router = Router(storage)
    capacity = Admission()
    router.admissions["local"] = capacity
    target = PATH
    remote = AsyncMock()
    if failure == "duplicate":
        target += "&model=a/n"
    elif failure == "busy":
        capacity.websockets = asyncio.Semaphore(0)
    elif failure == "offline":
        remote.__aenter__.side_effect = OSError("worker unavailable")
    else:

        async def revoke():
            async with db.AsyncSession(storage) as session, session.begin():
                row = await session.get(db.Workspace, "local")
                row.revision += 1
            return Remote()

        remote.__aenter__.side_effect = revoke
    open_socket = AsyncMock(return_value=remote)
    monkeypatch.setattr(realtime, "upstream", open_socket)
    app = FastAPI()
    app.mount("/", router)
    with (
        TestClient(app, headers=AUTH) as client,
        pytest.raises(WebSocketDisconnect) as error,
        client.websocket_connect(target),
    ):
        pytest.fail("Expected the handshake to be denied")
    assert error.value.code == code
    assert not capacity.projects["app"]
    assert not capacity.providers["a"]
    async with db.AsyncSession(storage) as session:
        calls = (await session.exec(select(CostCall))).all()
    if failure in ("duplicate", "busy"):
        open_socket.assert_not_awaited()
        assert not calls
    else:
        open_socket.assert_awaited_once()
        assert len(calls) == 1
        assert calls[0].state != "pending"
        assert not calls[0].success
        if failure == "offline":
            assert calls[0].state == "free"

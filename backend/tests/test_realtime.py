import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from inference.service import Router
from protocols import realtime
from starlette.websockets import WebSocketDisconnect
from storage import database as db
from test_costs import budget
from test_embedding_providers import configure
from test_routing import AUTH


class Remote:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def __aiter__(self):
        while True:
            yield await self.queue.get()

    async def send(self, raw):
        self.sent.append(json.loads(raw))
        if self.sent[-1]["type"] == "session.update":
            return
        self.queue.put_nowait(
            '{"type":"response.done","response":{"usage":{"total_tokens":12}}}'
        )


@pytest.mark.parametrize(
    "service,path",
    [
        ("openai", "wss://api.openai.com/v1/realtime"),
        ("openrouter", "wss://openrouter.ai/api/alpha/realtime"),
        ("mistral", "wss://api.mistral.ai/v1/audio/transcriptions/realtime"),
        ("xai", "wss://api.x.ai/v1/realtime"),
        ("custom", "wss://compatible.example/v1/realtime"),
        ("vllm", "ws://vllm:8000/v1/realtime"),
    ],
)
async def test_realtime(storage, monkeypatch, service, path):
    base = await configure(storage, service)
    model = {"openai": "gpt-realtime-2.1-mini", "xai": "grok-voice-3.0"}.get(
        service, "vendor/m"
    )
    import httpx

    monkeypatch.setattr(
        realtime,
        "pinned_address",
        AsyncMock(return_value=(httpx.URL(base), "192.0.2.1")),
    )
    remote = Remote()
    opened = []

    def connect(uri, **kwargs):
        opened.append(uri)
        assert kwargs["host"] == "192.0.2.1"
        assert "air_test" not in str(kwargs)
        return remote

    monkeypatch.setattr(realtime, "DirectSocket", connect)
    app = FastAPI()
    app.mount("/", Router(storage))
    with TestClient(app, headers=AUTH) as c:
        for invalid in ["b/m", "m", "a!/m"]:
            with (
                pytest.raises(WebSocketDisconnect) as denied,
                c.websocket_connect(f"/v1/realtime?model={invalid}"),
            ):
                pytest.fail("Ungranted or unqualified model was accepted")
            assert denied.value.code == 1008
        assert not opened
        with c.websocket_connect("/v1/realtime?model=a/" + model) as ws:
            ws.send_json({"type": "input_audio_buffer.append", "audio": "AAAA"})
            assert ws.receive_json()["type"] == "response.done"
            ws.send_json({"type": "session.update", "model": "other"})
            assert ws.receive()["code"] == 1008
    assert opened == [
        path + ("" if service == "vllm" else "?model=" + model.replace("/", "%2F"))
    ]
    assert remote.sent[-1]["audio"] == "AAAA"


async def test_budget(storage, monkeypatch):
    await configure(storage, "openai")
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(budget())
    remote = Remote()
    monkeypatch.setattr(realtime, "upstream", AsyncMock(return_value=remote))
    app = FastAPI()
    app.mount("/", Router(storage))
    with (
        TestClient(app, headers=AUTH) as c,
        pytest.raises(WebSocketDisconnect),
        c.websocket_connect("/v1/realtime?model=a/m"),
    ):
        pytest.fail()
    assert not remote.sent


async def test_real_websocket(storage, monkeypatch):
    import threading

    import httpx
    from costs.models import CostCall
    from sqlmodel import select
    from websockets.sync.server import serve

    def backend(socket):
        assert socket.request.path == "/v1/realtime"
        assert socket.request.headers.get("authorization") is None
        assert json.loads(socket.recv())["model"] == "voice"
        assert json.loads(socket.recv())["audio"] == "AAAA"
        socket.send('{"type":"response.done","response":{"usage":{"total_tokens":12}}}')

    await configure(storage, "vllm")
    with serve(backend, "127.0.0.1", 0) as server:
        port = server.socket.getsockname()[1]
        base = f"http://vllm:{port}/v1"
        async with db.AsyncSession(storage) as session, session.begin():
            row = await session.get(db.Workspace, "local")
            config = json.loads(json.dumps(row.config))
            config["providers"]["a"]["base_url"] = base
            config["projects"]["app"]["concurrency"] = 1
            row.config = config
        monkeypatch.setattr(
            realtime,
            "pinned_address",
            AsyncMock(return_value=(httpx.URL(base), "127.0.0.1")),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        app = FastAPI()
        app.mount("/", Router(storage))
        with TestClient(app, headers=AUTH) as c:
            for _ in range(2):
                with c.websocket_connect("/v1/realtime?model=a/voice") as ws:
                    ws.send_json({"type": "input_audio_buffer.append", "audio": "AAAA"})
                    assert ws.receive_json()["type"] == "response.done"
                    assert ws.receive()["code"] == 1000
    thread.join(2)
    async with db.AsyncSession(storage) as session:
        rows = (await session.exec(select(CostCall))).all()
        assert [(r.state, r.tokens) for r in rows] == [("local", 12)] * 2


def test_session_usage_and_policy():
    import time

    from costs import ledger

    price = ledger.calculator(None, "m", {}, "realtime", {}, "realtime", time.time())
    usage = realtime.SessionUsage(price)
    for _ in range(2):
        usage.observe(
            {
                "usage": {
                    "total_tokens": 10,
                    "input_tokens": 7,
                    "output_tokens": 3,
                    "input_token_details": {"audio_tokens": 5, "cached_tokens": 1},
                }
            }
        )
    assert usage.tokens == {"total_tokens": 20}
    assert price.counts["audio_input"] == 10
    assert price.counts["cache_read"] == 2
    for config in [
        {"model": "other"},
        {"tools": [{"type": "mcp"}]},
        {"max_output_tokens": 1000},
    ]:
        with pytest.raises(ValueError):
            realtime.client_event(
                json.dumps({"type": "session.update", "session": config}),
                "m",
                100,
                "openai",
            )

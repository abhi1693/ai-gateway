import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from gateway import gateway, token
from pydantic import ValidationError
from settings import Provider, Settings
from starlette.testclient import WebSocketDenialResponse

CHAT = "/v1/chat/completions"
AUTH = {"Authorization": "Bearer " + "a" * 32}
OTHER = {"Authorization": "Bearer " + "b" * 32}
DATA = {"model": "local", "messages": [{"role": "user", "content": "private prompt"}]}


def build(tmp_path, handler, **options):
    key = tmp_path / "api.key"
    key.write_text("only-for-provider")
    cfg = Settings(
        cert="cert",
        key="key",
        providers={
            "server": {
                "base_url": "http://localhost:1234/v1",
                "allow_private_http": True,
                "models": {"local": "private-model"},
            },
            "hosted": {
                "base_url": "https://provider.example/v1/",
                "api_key_file": str(key),
                "models": {"cloud": "cloud-model"},
            },
        },
        projects={
            "one": {"token_file": "a", "models": ["local"], **options},
            "two": {"token_file": "b", "models": ["cloud"]},
        },
    )
    return gateway(
        cfg,
        {token("a" * 32): "one", token("b" * 32): "two"},
        transport=httpx.MockTransport(handler),
    )


def test_access_is_per_project(tmp_path):
    def reject(_):
        pytest.fail("Private request escaped")

    with TestClient(build(tmp_path, reject)) as client:
        assert client.get("/v1/models").status_code == 401
        assert client.get("/v1/models", headers=AUTH).json()["data"][0]["id"] == "local"
        assert (
            client.get("/v1/models", headers=OTHER).json()["data"][0]["id"] == "cloud"
        )
        assert client.post(CHAT, headers=OTHER, json=DATA).status_code == 404
        assert (
            client.post(
                CHAT, headers=[("Authorization", AUTH["Authorization"])] * 2, json=DATA
            ).status_code
            == 401
        )
        assert client.post(CHAT, content=b"malformed").status_code == 401
        assert (
            client.post(
                CHAT, headers=AUTH, json={**DATA, "base_url": "http://evil"}
            ).status_code
            == 400
        )
        assert (
            client.post(CHAT, headers=AUTH, json={"x": "x" * 1048576}).status_code
            == 413
        )
        assert (
            client.post(
                CHAT, headers=AUTH, json={**DATA, "max_tokens": 4097}
            ).status_code
            == 400
        )


def test_two_destinations_and_tool_round_trip(tmp_path):
    calls = []

    def handle(request):
        calls.append(request)
        body = json.loads(request.content)
        assert "cookie" not in request.headers and "x-private" not in request.headers
        if request.url.host == "localhost":
            assert "authorization" not in request.headers
            assert body["model"] == "private-model"
            assert body["response_format"]["type"] == "json_schema"
        else:
            assert str(request.url) == "https://provider.example/v1/chat/completions"
            assert request.headers["authorization"] == "Bearer only-for-provider"
            assert body["model"] == "cloud-model"
        return httpx.Response(
            200,
            json={
                "model": "internal",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "weather", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ],
                "usage": {"total_tokens": 42},
            },
            headers={"Set-Cookie": "test=secret"},
        )

    with TestClient(build(tmp_path, handle)) as client:
        fmt = {
            "type": "json_schema",
            "json_schema": {"name": "r", "schema": {"type": "object"}},
        }
        response = client.post(
            CHAT,
            json={**DATA, "response_format": fmt},
            headers={**AUTH, "x-private": "internal", "cookie": "project=1"},
        )
        assert (
            response.json()["model"] == "local" and "set-cookie" not in response.headers
        )
        response = client.post(
            CHAT,
            json={
                **DATA,
                "model": "cloud",
                "tools": [{"type": "function", "function": {"name": "weather"}}],
            },
            headers=OTHER,
        )
        assert (
            response.json()["choices"][0]["message"]["tool_calls"][0]["id"] == "call_1"
        )
        assert response.json()["usage"]["total_tokens"] == 42
        assert len(calls) == 2


@pytest.mark.parametrize(
    "status,expected", [(301, 502), (401, 502), (429, 429), (500, 502)]
)
def test_errors_and_redirects_are_private(tmp_path, status, expected):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(
            status,
            text="credential leak",
            headers={"Location": "https://other.example/"},
        )

    with TestClient(build(tmp_path, handle)) as client:
        result = client.post(CHAT, json=DATA, headers=AUTH)
        assert result.status_code == expected
        assert "credential" not in result.text and "location" not in result.headers
        assert len(calls) == 1


def test_stream_keeps_usage_and_releases_capacity(tmp_path):
    def handle(_):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b': ping\n\ndata: {"model":"private-model","choices":[{"delta":{"content":"Hi"}}]}\r\n\r\n'
                b'data: {"choices":[],"usage":{"total_tokens":3}}\n\ndata: [DONE]\n\n'
            ),
        )

    with TestClient(
        build(tmp_path, handle, concurrency=1, requests_per_minute=2)
    ) as client:
        for _ in range(2):
            response = client.post(CHAT, headers=AUTH, json={**DATA, "stream": True})
            assert response.text.endswith("data: [DONE]\n\n")
            assert (
                "private-model" not in response.text and "total_tokens" in response.text
            )
        assert client.post(CHAT, headers=AUTH, json=DATA).status_code == 429


async def test_concurrency(tmp_path):
    busy = asyncio.Event()
    release = asyncio.Event()

    async def handle(_):
        busy.set()
        await release.wait()
        return httpx.Response(200, json={"choices": []})

    api = build(tmp_path, handle, concurrency=1)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="https://test"
    ) as client:
        first = asyncio.create_task(client.post(CHAT, headers=AUTH, json=DATA))
        await asyncio.wait_for(busy.wait(), 2)
        assert (await client.post(CHAT, headers=AUTH, json=DATA)).status_code == 429
        release.set()
        assert (await first).status_code == 200


@pytest.mark.parametrize(
    "url",
    [
        "file:///root",
        "http://host",
        "https://a:b@host",
        "https://host/path?key=1",
        "https://host/#key",
    ],
)
def test_reject_unsafe_provider(url):
    with pytest.raises(ValidationError):
        Provider(base_url=url, models={"a": "b"}, api_key_file="/secret")


def test_codex_access_does_not_grant_raw_websocket(tmp_path):
    cfg = Settings(
        cert="cert",
        key="key",
        accounts={"a": {}},
        codex_models={"local": "model"},
        projects={"one": {"token_file": "a", "pin": "a", "models": ["local"]}},
    )
    pool = AsyncMock()
    pool.acquire.return_value = None
    with TestClient(gateway(cfg, {token("a" * 32): "one"}, pool)) as client:
        with (
            pytest.raises(WebSocketDenialResponse),
            client.websocket_connect("/", headers=AUTH),
        ):
            pytest.fail()
        for bad in ({"tools": []}, {"max_tokens": 10}, {"response_format": []}):
            assert (
                client.post(CHAT, headers=AUTH, json={**DATA, **bad}).status_code == 400
            )
        pool.acquire.assert_not_awaited()
        assert client.post(CHAT, headers=AUTH, json=DATA).status_code == 503
        pool.acquire.assert_awaited_once_with("a")


async def test_openai_sdk_chat_models_and_stream(tmp_path):
    import httpx2
    from openai import AsyncOpenAI

    def respond(request):
        body = json.loads(request.content)
        base = {"id": "chatcmpl-1", "created": 1, "model": "private-model"}
        if body.get("stream"):
            part = {
                **base,
                "object": "chat.completion.chunk",
                "choices": [
                    {"index": 0, "delta": {"content": "hello"}, "finish_reason": "stop"}
                ],
            }
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=f"data: {json.dumps(part)}\n\ndata: [DONE]\n\n",
            )
        return httpx.Response(
            200,
            json={
                **base,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hello"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    transport = httpx2.ASGITransport(app=build(tmp_path, respond))
    async with AsyncOpenAI(
        api_key="a" * 32,
        base_url="https://test/v1",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=transport),
    ) as client:
        assert [m.id for m in (await client.models.list()).data] == ["local"]
        result = await client.chat.completions.create(**DATA)
        assert result.model == "local" and result.choices[0].message.content == "hello"
        stream = await client.chat.completions.create(**DATA, stream=True)
        assert [chunk.choices[0].delta.content async for chunk in stream] == ["hello"]


@pytest.mark.parametrize(
    "url,key",
    [
        ("http://host.example/v1", None),
        ("http://8.8.8.8", None),
        ("http://localhost", "secret"),
    ],
)
def test_private_http_is_local_and_keyless(url, key):
    with pytest.raises(ValidationError):
        Provider(
            base_url=url,
            allow_private_http=True,
            api_key_file=key,
            models={"chat": "test"},
        )


def test_examples():
    from pathlib import Path

    root = Path(__file__).parents[1]
    local = Settings.load(root / "router.local.toml")
    assert not local.accounts and local.projects["app"].models == ["local"]
    full = Settings.load(root / "router.example.toml")
    assert full.projects["app"].models == ["local", "analysis"]
    assert not full.projects["app"].codex


async def test_codex_chat_uses_account_gates_and_streams_final_answer_only(tmp_path):
    import time

    from pool import Account, Limits, Pool
    from websockets.asyncio.server import serve

    async def fake(ws):
        init = json.loads(await ws.recv())
        await ws.send(json.dumps({"id": init["id"], "result": {}}))
        await ws.recv()
        thread = json.loads(await ws.recv())
        params = thread["params"]
        assert params["ephemeral"] and params["model"] == "real-model"
        assert params["config"]["permissions"][params["permissions"]]["filesystem"] == {
            "/": "deny"
        }
        await ws.send(
            json.dumps(
                {
                    "id": 2,
                    "result": {
                        "activePermissionProfile": {"id": params["permissions"]},
                        "thread": {"id": "t"},
                    },
                }
            )
        )
        turn = json.loads(await ws.recv())
        assert turn["params"]["outputSchema"] == {"type": "object"}

        async def event(method, **fields):
            await ws.send(
                json.dumps(
                    {
                        "method": method,
                        "params": {"threadId": "t", "turnId": "u", **fields},
                    }
                )
            )

        await event(
            "item/completed",
            item={
                "id": "thought",
                "type": "agentMessage",
                "phase": "commentary",
                "text": "Hidden",
            },
        )
        await ws.send(json.dumps({"id": 3, "result": {"turn": {"id": "u"}}}))
        item = {"id": "answer", "type": "agentMessage", "phase": "final_answer"}
        await event("item/started", item=item)
        await event("item/agentMessage/delta", itemId="answer", delta="Hello")
        await event("item/completed", item={**item, "text": "Hello world"})
        await event(
            "thread/tokenUsage/updated",
            tokenUsage={
                "total": {"inputTokens": 20, "outputTokens": 5, "totalTokens": 25}
            },
        )
        await event("turn/completed", turn={"id": "u", "status": "completed"})

    async with serve(fake, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        account = Account(
            "a",
            f"ws://127.0.0.1:{port}",
            limits=Limits(False),
            checked=time.monotonic(),
        )
        pool = Pool([account], tmp_path / "ledger", True)
        pool.before_turn = AsyncMock(wraps=pool.before_turn)
        cfg = Settings(
            cert="cert",
            key="key",
            accounts={"a": {}},
            codex_models={"local": "real-model"},
            projects={"one": {"token_file": "a", "pin": "a", "models": ["local"]}},
        )
        api = gateway(cfg, {token("a" * 32): "one"}, pool)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="https://test"
        ) as client:
            response = await client.post(
                CHAT,
                headers=AUTH,
                json={
                    **DATA,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"schema": {"type": "object"}},
                    },
                },
            )
            assert "Hidden" not in response.text
            assert response.text.count("Hello") == 1 and " world" in response.text
            assert '"total_tokens": 25' in response.text
            assert response.text.endswith("data: [DONE]\n\n")
            assert account.active == 0
            pool.before_turn.assert_awaited_once_with(account, "a")

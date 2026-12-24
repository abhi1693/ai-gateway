import asyncio
import json
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from concurrency.async_work import TLS
from config.settings import Project, Provider, Settings
from fastapi.testclient import TestClient
from gateway import gateway as make_gateway
from inference.completions import Admission
from media.video_delivery import VideoError
from protocols.chat_output import Stream, public_result
from providers.upstream import ProviderCall
from pydantic import ValidationError
from starlette.datastructures import Headers
from starlette.testclient import WebSocketDenialResponse

CHAT = "/v1/chat/completions"
AUTH = {"Authorization": "Bearer " + "a" * 32}
OTHER = {"Authorization": "Bearer " + "b" * 32}
DATA = {
    "model": "private-model",
    "messages": [{"role": "user", "content": "private prompt"}],
}


SERVER = {**DATA, "model": "server/private-model"}


def gateway(cfg, projects, *args, **kwargs):
    app = make_gateway(cfg, *args, **kwargs)

    async def fixture(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            values = Headers(scope=scope).getlist("authorization")
            if len(values) == 1 and values[0] in projects:
                scope["router_project"] = projects[values[0]]
        await app(scope, receive, send)

    return fixture


def build(tmp_path, handler, catalog_handler=None, **options):
    async def dispatch(request):
        if request.method == "GET":
            assert request.url.path == "/v1/models"
            if catalog_handler:
                return catalog_handler(request)
            name = "private-model" if request.url.host == "localhost" else "cloud-model"
            return httpx.Response(200, json={"data": [{"id": name}]})
        response = handler(request)
        return await response if asyncio.iscoroutine(response) else response

    cfg = Settings(
        providers={
            "server": {
                "base_url": "http://localhost:1234/v1",
                "allow_private_http": True,
            },
            "hosted": {
                "base_url": "https://provider.example/v1/",
            },
        },
        projects={
            "one": {"providers": ["server"], **options},
            "two": {"providers": ["hosted"]},
        },
    )
    return gateway(
        cfg,
        {AUTH["Authorization"]: "one", OTHER["Authorization"]: "two"},
        transport=httpx.MockTransport(dispatch),
        keys={"hosted": "only-for-provider"},
    )


@pytest.mark.parametrize(
    ("limits", "code"),
    [
        ({"max_tokens": 1, "max_completion_tokens": 1}, "conflicting_token_limits"),
        ({"max_tokens": True}, "invalid_token_limit"),
        ({"max_completion_tokens": 0}, "invalid_token_limit"),
        ({"max_completion_tokens": 4097}, "invalid_token_limit"),
    ],
)
def test_preview_and_execution_reject_same_token_limits(tmp_path, limits, code):
    def reject(_):
        pytest.fail("Invalid request reached provider inference")

    with TestClient(build(tmp_path, reject, max_tokens=4096)) as client:
        for path in (CHAT + "/validate", CHAT):
            response = client.post(path, headers=AUTH, json={**SERVER, **limits})
            assert response.status_code == 400
            assert response.json()["error"]["code"] == code


def test_access_is_per_project(tmp_path):
    def reject(_):
        pytest.fail("Private request escaped")

    with TestClient(build(tmp_path, reject)) as client:
        assert client.get("/v1/models").status_code == 401
        assert (
            client.get("/v1/models", headers=AUTH).json()["data"][0]["id"]
            == "server/private-model"
        )
        assert (
            client.get("/v1/models", headers=OTHER).json()["data"][0]["id"]
            == "hosted/cloud-model"
        )
        assert client.post(CHAT, headers=OTHER, json=SERVER).status_code == 404
        assert (
            client.post(
                CHAT,
                headers=[("Authorization", AUTH["Authorization"])] * 2,
                json=SERVER,
            ).status_code
            == 401
        )
        assert client.post(CHAT, content=b"malformed").status_code == 401
        assert (
            client.post(
                CHAT, headers=AUTH, json={**SERVER, "base_url": "http://evil"}
            ).status_code
            == 400
        )
        assert (
            client.post(CHAT, headers=AUTH, json={"x": "x" * 1048576}).status_code
            == 413
        )
        assert (
            client.post(
                CHAT, headers=AUTH, json={**SERVER, "max_tokens": 4097}
            ).status_code
            == 400
        )


def test_two_destinations_and_structured_output(tmp_path):
    calls = []

    def handle(request):
        calls.append(request)
        body = json.loads(request.content)
        assert "cookie" not in request.headers
        assert "x-private" not in request.headers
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
                "choices": [{"message": {"role": "assistant", "content": "sunny"}}],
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
            json={**SERVER, "response_format": fmt},
            headers={**AUTH, "x-private": "internal", "cookie": "project=1"},
        )
        assert response.json()["model"] == "internal"
        assert "set-cookie" not in response.headers
        response = client.post(
            CHAT,
            json={
                **SERVER,
                "model": "hosted/cloud-model",
            },
            headers=OTHER,
        )
        assert response.json()["choices"][0]["message"]["content"] == "sunny"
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
        result = client.post(CHAT, json=SERVER, headers=AUTH)
        assert result.status_code == expected
        assert "credential" not in result.text
        assert "location" not in result.headers
        assert len(calls) == 1


@pytest.mark.parametrize("streaming", [False, True])
def test_public_result_rejects_duplicate_choice_indices(streaming):
    stream = {"model": "m"} if streaming else None
    field = "delta" if streaming else "message"
    choice = {field: {"content": "answer"}}
    body = {"choices": [{"index": 1, **choice}, choice]}
    with pytest.raises(ValueError):
        public_result(body, "m", stream=stream)


def test_public_result_distinguishes_partial_and_complete_messages():
    stream = {"model": "m"}
    part = {"role": "assistant", "private": "hidden"}
    chunk = public_result({"choices": [{"delta": part}]}, "m", stream=stream)
    assert chunk["choices"][0]["delta"] == {"role": "assistant"}
    body = {"choices": [{"message": part}]}
    with pytest.raises(ValueError):
        public_result(body, "m")
    body["choices"][0]["finish_reason"] = "length"
    assert public_result(body, "m")["choices"][0]["message"] == {"role": "assistant"}


def test_public_result_accepts_usage_only_for_streams():
    usage = {"total_tokens": 10}
    body = {"choices": []}
    with pytest.raises(ValueError):
        public_result(body, "m", usage=usage)
    chunk = public_result(body, "m", stream={"model": "m"}, usage=usage)
    assert chunk["choices"] == []
    assert chunk["usage"] == usage


@pytest.mark.parametrize("terminal", ["data: [DONE]\n\n", b"data: [DONE]\n\n"])
async def test_priming_empty_stream_closes_source(terminal):
    from observability.measurements import Observation

    closed = asyncio.Event()

    async def frames():
        try:
            yield terminal
        finally:
            closed.set()

    meter = SimpleNamespace(observation=Observation())
    async with AsyncExitStack() as stack:
        stream = Stream(frames(), stack)
        assert not await stream.prime(meter)
        assert closed.is_set()
        assert not meter.priming
        assert meter.observation.failure == "empty_response"
        assert meter.observation.status == 502


async def test_primed_stream_closes_source_on_header_disconnect():
    from types import SimpleNamespace

    cleanup = []

    async def frames():
        try:
            yield 'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
        finally:
            cleanup.append("source")

    async def disconnect(message):
        assert message["type"] == "http.response.start"
        raise OSError("disconnected")

    source = frames()
    stack = AsyncExitStack()
    stack.callback(cleanup.append, "capacity")
    stream = Stream(source, stack)
    assert await stream.prime(SimpleNamespace())
    scope = {"execution_deadline": asyncio.get_running_loop().time() + 5}
    await stream(scope, asyncio.Event().wait, disconnect)
    assert cleanup == ["source", "capacity"]


def test_stream_keeps_usage_and_releases_capacity(tmp_path):
    def handle(_):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b': ping\n\ndata: {"model":"private-model","choices":[{"delta":{"content":"Hi"},"finish_reason":"stop"}]}\r\n\r\n'
                b'data: {"choices":[],"usage":{"total_tokens":3}}\n\ndata: [DONE]\n\n'
            ),
        )

    with TestClient(
        build(tmp_path, handle, concurrency=1, requests_per_minute=2)
    ) as client:
        for _ in range(2):
            response = client.post(CHAT, headers=AUTH, json={**SERVER, "stream": True})
            assert response.text.endswith("data: [DONE]\n\n")
            assert "private-model" in response.text
            assert "total_tokens" in response.text
        assert client.post(CHAT, headers=AUTH, json=SERVER).status_code == 429


async def test_project_admission_shares_slots_but_separates_preview_rate():
    admission = Admission()
    project = Project(concurrency=1, requests_per_minute=1)

    def reserve(stack, now, *, preview=False, nested=False):
        return admission.reserve_project(
            stack, "app", project, now, preview=preview, nested=nested
        )

    async with AsyncExitStack() as stack:
        assert reserve(stack, 100) is None
        assert reserve(stack, 101, nested=True) is None
        assert reserve(stack, 101, preview=True) == 1
        assert reserve(stack, 101) == 60
    async with AsyncExitStack() as stack:
        assert reserve(stack, 102, preview=True) is None
    async with AsyncExitStack() as stack:
        assert reserve(stack, 159.5) == 1
        assert reserve(stack, 160) is None


async def test_concurrency(tmp_path):
    busy = asyncio.Event()
    release = asyncio.Event()

    async def handle(_):
        busy.set()
        await release.wait()
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    api = build(tmp_path, handle, concurrency=1)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="https://test"
    ) as client:
        first = asyncio.create_task(client.post(CHAT, headers=AUTH, json=SERVER))
        await asyncio.wait_for(busy.wait(), 2)
        assert (await client.post(CHAT, headers=AUTH, json=SERVER)).status_code == 429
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
        Provider(base_url=url)


def test_codex_access_does_not_grant_raw_websocket(tmp_path):
    cfg = Settings(
        accounts={"a": {}},
        projects={"one": {"pin": "a", "providers": ["codex"]}},
    )
    pool = AsyncMock()
    pool.visible_models.return_value = {"private-model"}
    pool.acquire.return_value = None
    with TestClient(gateway(cfg, {AUTH["Authorization"]: "one"}, pool)) as client:
        with (
            pytest.raises(WebSocketDenialResponse),
            client.websocket_connect("/", headers=AUTH),
        ):
            pytest.fail()
        for bad in ({"tools": []}, {"max_tokens": 10}, {"response_format": []}):
            assert (
                client.post(
                    CHAT, headers={**AUTH, "X-AI-Provider": "a"}, json={**DATA, **bad}
                ).status_code
                == 400
            )
        pool.acquire.assert_not_awaited()
        assert (
            client.post(
                CHAT, headers={**AUTH, "X-AI-Provider": "a"}, json=DATA
            ).status_code
            == 503
        )
        pool.acquire.assert_awaited_once_with("a", "private-model")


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
        assert [m.id for m in (await client.models.list()).data] == [
            "server/private-model"
        ]
        result = await client.chat.completions.create(**SERVER)
        assert result.model == "private-model"
        assert result.choices[0].message.content == "hello"
        stream = await client.chat.completions.create(**SERVER, stream=True)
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
    from catalog import connection

    with pytest.raises(ValueError):
        connection(Provider(base_url=url, allow_private_http=True), key)


def test_database_settings_reject_token_files():
    cfg = Settings(accounts={"primary": {}}, projects={"app": {"providers": ["codex"]}})
    assert cfg.projects["app"].providers == ["codex"]
    assert not cfg.projects["app"].codex
    with pytest.raises(ValidationError):
        Settings(projects={"app": {"token_file": "ignored"}})


@pytest.mark.parametrize(
    "stream,include_usage,count",
    [
        (False, False, None),
        (False, False, 0),
        (False, False, 2),
        (True, False, 2),
        (True, True, 0),
        (True, True, 2),
    ],
)
async def test_codex_chat_uses_account_gates_and_streams_final_answer_only(
    ledger, stream, include_usage, count
):
    import time

    from inference.pool import Account, Limits, Pool
    from websockets.asyncio.server import serve

    async def fake(ws):
        init = json.loads(await ws.recv())
        await ws.send(json.dumps({"id": init["id"], "result": {}}))
        await ws.recv()
        thread = json.loads(await ws.recv())
        if thread["method"] == "model/list":
            await ws.send(
                json.dumps(
                    {
                        "id": thread["id"],
                        "result": {"data": [{"model": "private-model"}]},
                    }
                )
            )
            return
        params = thread["params"]
        assert params["ephemeral"]
        assert params["model"] == "private-model"
        assert params["environments"] == []
        assert params["allowProviderModelFallback"] is False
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
        search = {
            "type": "webSearch",
            "id": "search1",
            "action": {"type": "search", "query": "private search"},
        }
        await event("item/started", item=search)
        await event("item/completed", turnId="foreign", item=search)
        await event("item/completed", threadId="foreign", item=search)
        await event(
            "item/completed",
            item={**search, "id": "page", "action": {"type": "openPage"}},
        )
        if count:
            await event("item/completed", item=search)
        await ws.send(json.dumps({"id": 3, "result": {"turn": {"id": "u"}}}))
        if count is None:
            await event(
                "turn/completed",
                turn={
                    "id": "u",
                    "status": "failed",
                    "error": {
                        "message": "Unsupported value for reasoning.effort: PRIVATE user data"
                    },
                },
            )
            return
        item = {"id": "answer", "type": "agentMessage", "phase": "final_answer"}
        await event("item/started", item=item)
        await event("item/agentMessage/delta", itemId="answer", delta="Hello")
        if count:
            await event("item/completed", item=search)
            await event("item/completed", item={**search, "id": "search2"})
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
        pool = Pool([account], ledger, True)
        pool.before_turn = AsyncMock(wraps=pool.before_turn)
        cfg = Settings(
            accounts={"a": {}},
            features={"a": {"defaults": {"web_search": True}}},
            projects={"one": {"pin": "a", "providers": ["codex"]}},
        )
        api = gateway(cfg, {AUTH["Authorization"]: "one"}, pool)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="https://test"
        ) as client:
            response = await client.post(
                CHAT,
                headers={**AUTH, "X-AI-Provider": "a"},
                json={
                    **DATA,
                    "stream": stream,
                    "web_search_options": {},
                    "stream_options": {"include_usage": include_usage},
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"schema": {"type": "object"}},
                    },
                },
            )
            if count is None:
                assert response.status_code == 400
                assert (
                    response.json()["error"]["code"] == "unsupported_reasoning_effort"
                )
                assert "PRIVATE" not in response.text
                assert account.active == 0
                return
            assert "Hidden" not in response.text
            assert response.text.count("Hello") == 1
            assert " world" in response.text
            assert "private search" not in response.text
            assert response.text.count('"web_search_calls"') == 1
            if stream:
                assert response.text.endswith("data: [DONE]\n\n")
                chunks = [
                    json.loads(line[6:])
                    for line in response.text.splitlines()
                    if line.startswith("data: {")
                ]
                final = next(
                    chunk
                    for chunk in chunks
                    if chunk.get("choices")
                    and chunk["choices"][0]["finish_reason"] == "stop"
                )
                assert final["web_search_calls"] == count
                assert ('"total_tokens": 25' in response.text) == include_usage
            else:
                assert response.json()["web_search_calls"] == count
                assert response.json()["usage"]["total_tokens"] == 25
            denied = await client.post(
                CHAT,
                headers={**AUTH, "X-AI-Provider": "a"},
                json={**DATA, "model": "analysis"},
            )
            assert denied.status_code == 404
            assert denied.json()["error"]["code"] == "model_not_found"
            assert account.active == 0
            pool.before_turn.assert_awaited_once_with(account, "a", meter=None)


def test_overlapping_models_require_explicit_authorized_provider(tmp_path):
    calls = []

    def handle(request):
        calls.append(request.url.host)
        assert "x-ai-provider" not in request.headers
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    def catalog(request):
        return httpx.Response(200, json={"data": [{"id": "private-model"}]})

    with TestClient(
        build(tmp_path, handle, catalog, providers=["server", "hosted"])
    ) as client:
        rows = client.get("/v1/models", headers=AUTH).json()["data"]
        assert [row["owned_by"] for row in rows] == ["server", "hosted"]
        assert client.post(CHAT, headers=AUTH, json=DATA).status_code == 404
        assert (
            client.post(
                CHAT, headers={**OTHER, "X-AI-Provider": "server"}, json=DATA
            ).status_code
            == 404
        )
        assert (
            client.post(
                CHAT, headers={**AUTH, "X-AI-Provider": "server"}, json=DATA
            ).status_code
            == 200
        )
        assert calls == ["localhost"]


@pytest.mark.parametrize(
    ("model", "status", "code"),
    [
        ("hosted/cloud-model", 404, "provider_not_found"),
        ("server/missing", 404, "model_not_found"),
    ],
)
def test_direct_discovery_errors_match_preflight(tmp_path, model, status, code):
    def reject(_):
        pytest.fail("Discovery failure reached inference")

    with TestClient(build(tmp_path, reject)) as client:
        for path in (CHAT + "/validate", CHAT):
            result = client.post(path, headers=AUTH, json={**DATA, "model": model})
            assert result.status_code == status
            assert result.json()["error"]["code"] == code


def test_catalog_failure_never_sends_prompt_to_another_provider(tmp_path):
    def catalog(request):
        if request.url.host == "localhost":
            return httpx.Response(500, text="secret")
        return httpx.Response(200, json={"data": [{"id": "private-model"}]})

    with TestClient(
        build(
            tmp_path, lambda _: pytest.fail(), catalog, providers=["server", "hosted"]
        )
    ) as client:
        for path in (CHAT + "/validate", CHAT):
            response = client.post(path, headers=AUTH, json=SERVER)
            assert response.status_code == 503
            assert "secret" not in response.text
            assert response.json()["error"]["code"] == "model_catalog_unavailable"
        assert (
            client.get(
                "/v1/models", headers={**AUTH, "X-AI-Provider": "hosted"}
            ).status_code
            == 200
        )


@pytest.mark.parametrize(
    "stream,search", [(True, False), (False, False), (False, True)]
)
def test_grok_oauth_routes_by_model_backend(stream, search, monkeypatch):
    from inference import searxng
    from providers import GROK_PROXY

    if search:
        monkeypatch.setenv("SEARXNG_URL", "http://search:8080")
        monkeypatch.setenv("API_SEARCH_PROVIDER", "searxng")
        rows = [{"title": "Result", "url": "https://example.org", "content": "found"}]
        monkeypatch.setattr(searxng, "search", AsyncMock(return_value=rows))

    def dispatch(request):
        assert request.headers["authorization"] == "Bearer synthetic"
        assert request.url.host == "cli-chat-proxy.grok.com"
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "grok-4.7", "api_backend": "responses"},
                        {"model": "chat-model", "apiBackend": "chat"},
                        {"id": "image", "backend": "image"},
                    ]
                },
            )
        body = json.loads(request.content)
        if body["model"] == "chat-model":
            assert request.url.path == CHAT
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "ok"},
                            "finish_reason": "stop",
                        }
                    ]
                },
            )
        assert request.url.path == "/v1/responses"
        if search:
            assert "https://example.org" in body["input"][-1]["content"]
            assert "tools" not in body
        else:
            assert body["input"] == DATA["messages"]
        assert body["store"] is False
        assert body["max_output_tokens"] == 32
        assert "messages" not in body
        assert "stream_options" not in body
        response = {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "hello"}],
                }
            ],
            "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6},
        }
        if stream:
            events = [
                {"type": "response.output_text.delta", "delta": "hello"},
                {"type": "response.completed", "response": response},
            ]
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content="".join(
                    "event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n"
                    for e in events
                ),
            )
        return httpx.Response(200, json=response)

    cfg = Settings(
        providers={"grok": {"oauth": "xai", "base_url": GROK_PROXY}},
        projects={"app": {"providers": ["grok"]}},
    )
    api = gateway(
        cfg,
        {AUTH["Authorization"]: "app"},
        transport=httpx.MockTransport(dispatch),
        keys={"grok": "synthetic"},
    )
    with TestClient(api) as client:
        assert [
            r["id"] for r in client.get("/v1/models", headers=AUTH).json()["data"]
        ] == ["grok/chat-model", "grok/grok-4.7"]
        assert client.post(
            CHAT, headers=AUTH, json={**DATA, "provider": "grok", "model": "chat-model"}
        ).is_success
        r = client.post(
            CHAT,
            headers=AUTH,
            json={
                **DATA,
                "provider": "grok",
                "model": "grok-4.7",
                "max_tokens": 32,
                **({"web_search_options": {"provider": "searxng"}} if search else {}),
                "stream": stream,
                "stream_options": {"include_usage": True},
            },
        )
        assert r.is_success
        if stream:
            assert r.text.count("hello") == 1
            assert r.text.endswith("data: [DONE]\n\n")
            assert '"total_tokens": 6' in r.text
        else:
            assert r.json()["choices"][0]["message"]["content"] == "hello"
            assert r.json()["usage"]["total_tokens"] == 6


@pytest.mark.parametrize(
    ("name", "base"),
    [
        ("deepseek", "https://api.deepseek.com"),
        ("groq", "https://api.groq.com/openai/v1"),
        ("mistral", "https://api.mistral.ai/v1"),
        ("openrouter", "https://openrouter.ai/api/v1"),
        ("together", "https://api.together.ai/v1"),
        ("fireworks", "https://api.fireworks.ai/inference/v1"),
        ("ollama", "http://ollama:11434/v1"),
        ("lmstudio", "http://host.docker.internal:1234/v1"),
        ("vllm", "http://vllm:8000/v1"),
    ],
)
def test_provider_catalog_and_chat_contract(name, base):
    from providers import definition

    item = definition(base)
    assert item.id == name

    def dispatch(req):
        assert req.headers.get("Authorization") == (
            "Bearer secret" if not item.local else None
        )
        if req.method == "GET":
            if name == "openrouter" and str(req.url) == base + "/images/models":
                return httpx.Response(200, json={"data": []})
            assert str(req.url) == base + (
                "/models/user" if name == "openrouter" else "/models"
            )
            models = [
                {
                    "id": "private-model",
                    "type": "chat",
                    "supported_parameters": ["temperature"],
                }
            ]
            if name in ("openrouter", "mistral", "groq", "together", "fireworks"):
                models.append(
                    {
                        "id": "blocked",
                        "architecture": {"output_modalities": ["image"]},
                        "type": "embedding",
                        "capabilities": {"completion_chat": False},
                        "active": False,
                        "supports_chat": False,
                    }
                )
            return httpx.Response(
                200, json=models if name == "together" else {"data": models}
            )
        assert str(req.url) == base + "/chat/completions"
        payload = json.loads(req.content)
        assert (
            payload["max_completion_tokens" if name == "groq" else "max_tokens"] == 15
        )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "model": payload["model"],
            },
        )

    cfg = Settings(
        providers={
            name: Provider(
                base_url=base,
                allow_private_http=item.local,
                token_field=item.token_field,
            )
        },
        projects={"app": {"providers": [name]}},
    )
    api = gateway(
        cfg,
        {AUTH["Authorization"]: "app"},
        transport=httpx.MockTransport(dispatch),
        keys={} if item.local else {name: "secret"},
    )
    with TestClient(api) as c:
        assert [r["id"] for r in c.get("/v1/models", headers=AUTH).json()["data"]] == [
            f"{name}/private-model"
        ]
        assert c.post(
            CHAT, headers=AUTH, json={**DATA, "provider": name, "max_tokens": 15}
        ).is_success
        if name == "openrouter":
            assert (
                c.post(
                    CHAT,
                    headers=AUTH,
                    json={**DATA, "provider": name, "tools": [{"type": "function"}]},
                ).status_code
                == 400
            )


async def metered(storage, cfg, dispatch=None, pool=None):
    from fastapi import FastAPI
    from inference.service import Router
    from sqlmodel.ext.asyncio.session import AsyncSession
    from storage import database as db

    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        row.identity = "owner"
        row.registered_at = 1
        row.config = cfg.model_dump()
        row.credentials = {
            name: db.seal(
                row.id, name, provider.base_url, "first" if name == "a" else "second"
            )
            for name, provider in cfg.providers.items()
        }
        for name in cfg.projects:
            session.add(
                db.ApiToken(
                    owner=row.id,
                    issued_to=row.identity,
                    project=name,
                    digest=db.digest("air_" + name),
                    id=name,
                    label=name,
                )
            )
    app = FastAPI()
    app.mount(
        "/",
        Router(
            storage,
            {"local": pool} if pool else {},
            transport=httpx.MockTransport(dispatch) if dispatch else None,
        ),
    )
    return TestClient(
        app, headers={"Authorization": "Bearer air_" + next(iter(cfg.projects))}
    )


def rotating(*models):
    return {
        "strategy": "round_robin",
        "targets": [{"connection": n, "model": m} for n in ("a", "b") for m in models],
    }


async def test_explicit_alias_and_feature_routing(storage):
    sent = []

    def dispatch(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "private-model"}]})
        sent.append((request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    cfg = Settings(
        providers={
            name: {"base_url": "https://provider.example/v1"} for name in ("a", "b")
        },
        aliases={"team": rotating("private-model")},
        features={
            "a": {
                "defaults": {
                    "structured_output": False,
                    "streaming": False,
                    "reasoning_effort": False,
                },
                "models": {"private-model": {"web_search": True}},
            },
            "b": {"defaults": {"web_search": False}},
        },
        projects={"one": {"providers": ["a", "b"]}, "two": {"providers": ["b"]}},
    )
    with await metered(storage, cfg, dispatch) as c:

        def post(model="team", project="one", **extra):
            return c.post(
                CHAT,
                headers={"Authorization": "Bearer air_" + project},
                json={**DATA, "model": model, **extra},
            )

        entries = c.get("/v1/models").json()["data"]
        assert [(m["owned_by"], m["is_alias"]) for m in entries] == [
            ("a", False),
            ("b", False),
            ("router", True),
        ]
        assert post().status_code == post().status_code == 200
        assert [r[0] for r in sent] == ["Bearer first", "Bearer second"]
        assert post(web_search_options={}).status_code == 200
        assert sent[-1][0] == "Bearer first"
        assert sent[-1][1]["web_search_options"] == {}
        assert post(project="two", web_search_options={}).is_error
        assert post("a/private-model", project="two").status_code == 404
        for extra in (
            {"stream": True},
            {"reasoning_effort": "high"},
            {"response_format": {"type": "json_object"}},
        ):
            assert post("a/private-model", **extra).status_code == 403
        assert len(sent) == 3
        assert post(response_format={"type": "json_object"}).status_code == 200
        assert sent[-1][0] == "Bearer second"


def test_explicit_alias_can_mix_subscription_and_key_accounts():
    cfg = Settings(
        accounts={"a": {}},
        providers={"b": {"base_url": "https://example.com"}},
        projects={"p": {"providers": ["codex", "b"]}},
        aliases={"mixed": rotating("m")},
    )
    config = cfg.model_dump()
    with pytest.raises(ValidationError):
        Settings.model_validate({**config, "pools": {"mixed": ["a", "b"]}})
    with pytest.raises(ValidationError, match="Circular alias"):
        Settings.model_validate(
            {
                **config,
                "aliases": {
                    "a": {"targets": [{"alias": "b"}]},
                    "b": {"targets": [{"alias": "a"}]},
                },
            }
        )


def test_search_translation_does_not_enable_shell_or_network():
    from protocols import codex_chat, grok_responses

    normal, _ = codex_chat.translate(DATA, DATA["model"])
    assert normal["config"]["web_search"] == "disabled"
    search = {**DATA, "web_search_options": {}}
    thread, _ = codex_chat.translate(search, DATA["model"])
    config = thread["config"]
    assert config["web_search"] == "live"
    assert not config["features"]["shell_tool"]
    assert not config["permissions"][thread["permissions"]]["network"]["enabled"]
    assert grok_responses.translate({**search, "max_tokens": 100}, "max_tokens")[
        "tools"
    ] == [{"type": "web_search"}]


def test_native_multi_account_requires_explicit_route_and_honors_pin():
    cfg = Settings(
        accounts={"one": {}, "two": {}},
        projects={"both": {"codex": True}, "pinned": {"codex": True, "pin": "one"}},
    )
    pool = AsyncMock()
    pool.acquire.return_value = None
    with TestClient(
        gateway(
            cfg, {AUTH["Authorization"]: "both", OTHER["Authorization"]: "pinned"}, pool
        )
    ) as client:
        for headers, status in (
            (AUTH, 409),
            ({**OTHER, "X-AI-Provider": "two"}, 404),
            ({**AUTH, "X-AI-Provider": "two"}, 503),
        ):
            with (
                pytest.raises(WebSocketDenialResponse) as exc,
                client.websocket_connect("/", headers=headers),
            ):
                pytest.fail()
            assert exc.value.status_code == status
        pool.acquire.assert_awaited_once_with("two")


async def test_alias_features_all_models_and_direct_requests(storage):
    sent = []

    def dispatch(request):
        if request.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "first"}, {"id": "second"}]}
            )
        sent.append(request.headers["authorization"])
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    cfg = Settings(
        providers={
            name: {"base_url": "https://provider.example/v1"} for name in ("a", "b")
        },
        aliases={
            "team": {**rotating("first", "second"), "structured_output": "deny"},
            "specific": {"targets": [{"alias": "team", "model": "second"}]},
        },
        features={
            "a": {
                "defaults": {"web_search": False},
                "models": {"first": {"structured_output": True}},
            },
            "b": {"models": {"second": {"web_search": False}}},
        },
        projects={"one": {"providers": ["a", "b"]}},
    )
    with await metered(storage, cfg, dispatch) as client:

        def post(model, **options):
            return client.post(CHAT, json={**DATA, "model": model, **options})

        fmt = {"type": "json_object"}
        for name in ("team", "specific"):
            assert post(name, response_format=fmt).is_error
        assert post("specific", web_search_options={}).is_error
        assert post("b/second", web_search_options={}).status_code == 403
        assert not sent
        assert post("team", web_search_options={}).status_code == 200
        assert post("a/first", response_format=fmt).status_code == 200
        assert sent == ["Bearer second", "Bearer first"]
        assert post("b/first", web_search_options={}).status_code == 200
        assert sent[-1] == "Bearer second"


async def test_subscription_alias_features(storage):
    import time

    from inference.pool import Account, Limits, Pool

    accounts = [
        Account(n, "ws://test", limits=Limits(False), checked=time.monotonic())
        for n in ("a", "b")
    ]
    for a in accounts:
        a.cache.models = {"private-model"}
        a.cache.until = time.monotonic() + 60
    pool = Pool(accounts, None, False)
    pool.acquire = AsyncMock(return_value=None)
    params = {
        "accounts": {"a": {}, "b": {}},
        "projects": {"p": {"providers": ["codex"]}},
    }
    private = rotating("private-model")
    with pytest.raises(ValidationError):
        Settings(**params, aliases={"team": {**private, "tools": True}})
    cfg = Settings(
        **params, aliases={"team": {**rotating("private-model"), "streaming": False}}
    )
    with await metered(storage, cfg, pool=pool) as client:
        assert client.post(
            CHAT, json={**DATA, "model": "team", "stream": True}
        ).is_error
        pool.acquire.assert_not_awaited()
        assert client.post(
            CHAT, json={**DATA, "model": "team", "web_search_options": {}}
        ).is_error
        assert pool.acquire.await_args.args[0] in ("a", "b")


def test_routing_is_required_before_discovery_and_never_forwarded(tmp_path):
    requests = []
    model = "vendor/family/model"

    def catalog(request):
        requests.append(request.url.host)
        return httpx.Response(200, json={"data": [{"id": model}]})

    def handle(request):
        assert "x-ai-provider" not in request.headers
        body = json.loads(request.content)
        assert body["model"] == model
        assert not {"provider", "pool"} & body.keys()
        requests.append(request.url.host)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    with TestClient(
        build(tmp_path, handle, catalog, providers=["server", "hosted"])
    ) as client:
        for fields in [
            {"model": "/m"},
            {"model": "server//m"},
            {"pool": None},
            {"provider": ""},
            {"pool": "not valid"},
            {"provider": "server", "pool": "work"},
            {"pool": "work", "model": "server/test"},
            {"model": "server/"},
            {"model": "server/m", "provider": "hosted"},
        ]:
            result = client.post(CHAT, headers=AUTH, json={**DATA, **fields})
            assert result.status_code == 400
        assert (
            client.post(
                CHAT, headers={**AUTH, "X-AI-Provider": "hosted"}, json=SERVER
            ).status_code
            == 400
        )
        assert client.post(CHAT, headers=OTHER, json=SERVER).status_code == 404
        for unknown in (DATA["model"], model, "provider/server/private-model"):
            assert (
                client.post(
                    CHAT, headers=AUTH, json={**DATA, "model": unknown}
                ).status_code
                == 404
            )
        assert requests == []
        result = client.post(
            CHAT, headers=AUTH, json={**DATA, "model": "server/" + model}
        )
        assert result.status_code == 200
        assert requests == ["localhost", "localhost"]
        headers = {**AUTH, "X-AI-Provider": "server"}
        discovered = client.get("/v1/models", headers=headers).json()["data"][0]["id"]
        assert discovered == "server/" + model
        for h in (AUTH, headers):
            assert client.post(
                CHAT, headers=h, json={**DATA, "model": discovered}
            ).is_success
        assert set(requests) == {"localhost"}


def test_unknown_alias_never_infers_a_provider(tmp_path):
    with TestClient(
        build(tmp_path, lambda _: pytest.fail(), lambda _: pytest.fail())
    ) as client:
        result = client.post(CHAT, headers=AUTH, json=DATA)
        assert result.status_code == 404
        assert result.json()["error"]["code"] == "alias_not_found"

    pool = AsyncMock()
    cfg = Settings(
        accounts={"one": {}, "two": {}},
        projects={"p": {"providers": ["codex"]}},
    )
    with TestClient(gateway(cfg, {AUTH["Authorization"]: "p"}, pool)) as client:
        assert client.post(CHAT, headers=AUTH, json=DATA).status_code == 404
        pool.visible_models.assert_not_awaited()
        pool.visible_models.return_value = {"private-model"}
        assert {
            row["id"] for row in client.get("/v1/models", headers=AUTH).json()["data"]
        } == {"one/private-model", "two/private-model"}


@pytest.mark.parametrize(
    "extra",
    [
        {"tools": []},
        {"tools": [{"type": "function", "function": {"name": "lookup"}}]},
        {"tool_choice": "auto"},
        {"parallel_tool_calls": False},
        {"functions": []},
        {"function_call": "auto"},
        {"messages": [{"role": "tool", "content": "result"}]},
        {"messages": [{"role": "assistant", "content": "answer", "tool_calls": []}]},
        {
            "messages": [
                {"role": "assistant", "content": "answer", "tool_call_id": "abc"}
            ]
        },
    ],
)
def test_tool_calls_rejected_before_discovery(tmp_path, extra):
    with TestClient(
        build(tmp_path, lambda _: pytest.fail(), lambda _: pytest.fail())
    ) as client:
        assert (
            client.post(CHAT, headers=AUTH, json={**SERVER, **extra}).status_code == 400
        )


@pytest.mark.parametrize("stream", [True, False])
def test_unrequested_tools_are_not_returned(tmp_path, stream):
    def respond(request):
        obj = {
            "choices": [
                {
                    "delta" if stream else "message": {
                        "tool_calls": [{"id": "unexpected"}]
                    }
                }
            ]
        }
        if stream:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content="data: " + json.dumps(obj) + "\n\ndata: [DONE]\n\n",
            )
        return httpx.Response(200, json=obj)

    with TestClient(build(tmp_path, respond)) as client:
        response = client.post(CHAT, headers=AUTH, json={**SERVER, "stream": stream})
        assert "unexpected" not in response.text
        if stream:
            assert "upstream_error" in response.text
        else:
            assert response.status_code == 502


def test_codex_uri_annotation_is_removed_only_from_schema_nodes():
    from protocols import codex_chat

    uri = {"type": "string", "format": "uri", "description": "Full source URL"}
    literal = {"format": "uri"}
    schema = {
        "type": "object",
        "properties": {
            "sources": {"type": "array", "items": {"anyOf": [uri, {"type": "null"}]}},
            "format": {"type": "string", "format": "date"},
            "data": {"const": literal, "examples": [literal]},
        },
        "$defs": {"link": uri},
        "required": ["sources", "format", "data"],
        "additionalProperties": False,
    }
    data = {
        **DATA,
        "web_search_options": {},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "brief", "strict": True, "schema": schema},
        },
    }
    thread, turn = codex_chat.translate(data, DATA["model"])
    assert thread["config"]["web_search"] == "live"
    output = turn["outputSchema"]
    assert (
        output["$defs"]["link"]
        == output["properties"]["sources"]["items"]["anyOf"][0]
        == {"type": "string", "description": "Full source URL"}
    )
    assert output["properties"]["format"] == schema["properties"]["format"]
    assert output["properties"]["data"] == {
        "const": {"format": "uri"},
        "examples": [{"format": "uri"}],
    }
    assert output["required"] == schema["required"]
    assert not output["additionalProperties"]
    assert uri["format"] == "uri"


async def test_codex_reasoning_levels_per_account(ledger, storage):
    import time

    from inference.pool import Account, Limits, Pool

    accounts = [
        Account(n, "ws://test", limits=Limits(False), checked=time.monotonic())
        for n in ("a", "b")
    ]
    for account, level in zip(accounts, ["low", "high"], strict=True):
        account.rpc = AsyncMock(
            return_value={
                "data": [
                    {
                        "model": "m",
                        "supportedReasoningEfforts": [
                            {"reasoningEffort": level, "description": "private"}
                        ],
                    }
                ]
            }
        )
    pool = Pool(accounts, ledger, False)
    pool.acquire = AsyncMock(return_value=None)
    cfg = Settings(
        accounts={"a": {}, "b": {}},
        aliases={"team": rotating("m")},
        projects={"app": {"providers": ["codex"]}},
    )
    with await metered(storage, cfg, pool=pool) as client:
        catalog = client.get("/v1/models").json()["data"]
        assert {
            row["id"]: row["reasoning_efforts"]
            for row in catalog
            if not row["is_alias"]
        } == {"a/m": ["low"], "b/m": ["high"]}
        options = client.options(CHAT, params={"model": "team"}).json()
        assert options["common_reasoning_efforts"] == []
        assert {tuple(v["reasoning_efforts"]) for v in options["variants"]} == {
            ("low",),
            ("high",),
        }
        assert "max_tokens" not in options["common_parameters"]
        assert "stream" in options["common_parameters"]
        assert "web_search_options" in options["common_parameters"]
        direct = client.options(CHAT, params={"model": "a/m"}).json()
        assert direct["common_reasoning_efforts"] == ["low"]
        for model in ("team", "a/m"):
            result = client.post(
                CHAT,
                json={**DATA, "model": model, "reasoning_effort": "none"},
            )
            assert result.status_code == 400
            assert result.json()["error"]["code"] == "unsupported_reasoning_effort"
        pool.acquire.assert_not_awaited()
        client.post(
            CHAT,
            json={**DATA, "model": "team", "reasoning_effort": "high"},
        )
        pool.acquire.assert_awaited_once_with("b", "m")


@pytest.mark.parametrize(
    ("detail", "expected", "status"),
    [
        (
            "Unsupported value: none is not supported with this model, reasoning.effort",
            "unsupported_reasoning_effort",
            400,
        ),
        ("Invalid schema for response_format", "unsupported_output_schema", 400),
        ("context_length_exceeded", "context_length_exceeded", 400),
        ("rate_limit_exceeded", "codex_rate_limited", 429),
        ("internal error", "codex_turn_failed", 502),
    ],
)
async def test_codex_sanitized_error(detail, expected, status):
    from protocols import codex_chat

    error = codex_chat.rejection({"message": detail + " PRIVATE user data"})
    assert error.code == expected
    assert error.status == status

    async def source():
        raise error
        yield

    frames = "".join(
        [x async for x in codex_chat.stream("answer", source(), {}, {}, False, set())]
    )
    assert expected in frames
    assert "PRIVATE" not in frames
    assert "[DONE]" not in frames


async def test_codex_preparation_releases_reservation_on_admission_failure():
    from types import SimpleNamespace

    from providers.upstream import ProviderCall

    account = SimpleNamespace(name="a", active=2)
    pool = SimpleNamespace(acquire=AsyncMock(return_value=account))
    meter = SimpleNamespace()
    failure = RuntimeError("admission failed")

    async def attempt():
        async with AsyncExitStack() as stack:
            call = ProviderCall(DATA["model"], meter, None, stack)
            prepared = await call.prepare_codex(DATA, pool, "a")
            assert isinstance(prepared, tuple)
            pool.acquire.assert_awaited_once_with("a", DATA["model"])
            assert meter.selected_account is account
            assert meter.connection == "a"
            assert account.active == 2
            raise failure

    with pytest.raises(RuntimeError, match="admission failed") as raised:
        await attempt()
    assert raised.value is failure
    assert account.active == 1


async def test_codex_preparation_validates_before_reserving_and_defers_unmetered():
    from types import SimpleNamespace

    from providers.upstream import ProviderCall

    pool = SimpleNamespace(acquire=AsyncMock())
    async with AsyncExitStack() as stack:
        call = ProviderCall(DATA["model"], SimpleNamespace(), None, stack)
        invalid = await call.prepare_codex({**DATA, "unsupported": True}, pool, "a")
        assert invalid.status_code == 400
        call.meter = None
        assert isinstance(await call.prepare_codex(DATA, pool, "a"), tuple)
        pool.acquire.assert_not_awaited()


@pytest.mark.parametrize(
    ("limit", "code"), [(8, "call_token_limit"), (10, "alias_token_limit")]
)
def test_codex_usage_counts_current_turn_once(limit, code):
    from types import SimpleNamespace

    from protocols import codex_chat

    current = {"tokens": 8}
    alias = SimpleNamespace(max_tokens_per_call=limit, max_total_tokens=11)
    run = SimpleNamespace(alias=alias, calls=lambda: [{"tokens": 3}, current])
    meter = SimpleNamespace(run=run, call=current)
    usage = {}
    stats = {
        "inputTokens": 6,
        "outputTokens": 2,
        "totalTokens": 8,
        "cachedInputTokens": 4,
        "reasoningOutputTokens": 1,
    }
    for _ in range(2):
        codex_chat._record_usage(stats, usage, meter)
    assert usage["total_tokens"] == 8
    assert usage["prompt_tokens_details"] == {"cached_tokens": 4}
    assert usage["completion_tokens_details"] == {"reasoning_tokens": 1}
    with pytest.raises(codex_chat.Rejection) as error:
        codex_chat._record_usage(
            {**stats, "outputTokens": 3, "totalTokens": 9}, usage, meter
        )
    assert (error.value.status, error.value.code) == (429, code)


def test_codex_unknown_web_action_reserves_search_until_resolved():
    from types import SimpleNamespace

    from protocols import codex_chat

    alias = SimpleNamespace(max_web_operations=2, max_searches=1)
    run = SimpleNamespace(alias=alias, operations=0, search_attempts=0)
    meter = SimpleNamespace(run=run, operations={})
    searches = set()
    for action in ("openPage", "search"):
        item = {"id": action}
        codex_chat._record_web_item(item, False, searches, meter)
        assert run.search_attempts == 1
        item["action"] = {"type": action}
        for _ in range(2):
            codex_chat._record_web_item(item, True, searches, meter)
        assert run.search_attempts == int(action == "search")
    assert run.operations == 2
    assert searches == {"search"}
    with pytest.raises(codex_chat.Rejection) as error:
        codex_chat._record_web_item({}, True, searches, meter)
    assert (error.value.status, error.value.code) == (502, "unverified_web_operation")


@pytest.mark.parametrize(
    "profile", [{"id": "other"}, {"id": "requested", "extends": "base"}]
)
async def test_codex_rejects_unexpected_permissions_before_turn(monkeypatch, profile):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from protocols import codex_chat

    account = SimpleNamespace(name="a", url="ws://local", active=1)
    pool = SimpleNamespace(
        acquire=AsyncMock(return_value=account), before_turn=AsyncMock()
    )
    socket = MagicMock()
    ws = socket.__aenter__.return_value
    ws.send = AsyncMock()
    ws.recv = AsyncMock(
        side_effect=[
            json.dumps({"id": 1, "result": {}}),
            json.dumps(
                {
                    "id": 2,
                    "result": {
                        "activePermissionProfile": profile,
                        "thread": {"id": "t"},
                    },
                }
            ),
        ]
    )
    monkeypatch.setattr(codex_chat, "connect", lambda *args, **kwargs: socket)
    thread = {"model": "test", "permissions": "requested"}
    with pytest.raises(ValueError):
        await anext(codex_chat.generate(pool, "a", thread, {}, {}, set()))
    assert [json.loads(call.args[0])["method"] for call in ws.send.await_args_list] == [
        "initialize",
        "initialized",
        "thread/start",
    ]
    pool.before_turn.assert_not_awaited()
    assert account.active == 0


async def test_codex_routed_turn_rechecks_grant_without_spending_reset_credits():
    from types import SimpleNamespace

    from inference.pool import Limits
    from protocols import codex_chat

    pool = SimpleNamespace(before_turn=AsyncMock())
    account = SimpleNamespace(limits=Limits(exhausted=True, reset=1))
    meter = SimpleNamespace(routed=True, recheck=AsyncMock(return_value=None))
    with pytest.raises(codex_chat.Rejection) as error:
        await codex_chat._admit_turn(pool, account, "a", meter)
    meter.recheck.assert_awaited_once_with()
    pool.before_turn.assert_not_awaited()
    assert (error.value.status, error.value.code) == (429, "codex_rate_limited")
    assert meter.retry_after == 1


def test_codex_stream_tracks_interleaved_answers_and_ignores_late_deltas():
    from protocols.codex_chat import _TurnText

    text = _TurnText()

    def event(method, item_id, **fields):
        item = {
            "type": "agentMessage",
            "id": item_id,
            "phase": "final_answer",
            **fields,
        }
        return text.fragment(method, {"item": item}, 0)

    def delta(item_id, value):
        return text.fragment(
            "item/agentMessage/delta", {"itemId": item_id, "delta": value}, 0
        )

    event("item/started", "private", phase="commentary")
    assert delta("private", "hidden") is None
    assert event("item/completed", "private", phase="commentary", text="hidden") is None
    event("item/started", "a")
    event("item/started", "b")
    assert delta("a", "é") == "é"
    assert delta("b", "ok") == "ok"
    assert event("item/completed", "b", text="ok") == ""
    assert event("item/completed", "a", text="é!") == "!"
    assert delta("a", "late") is None
    assert event("item/completed", "c", text="end") == "end"
    assert text.size == len("éok!end".encode())


def test_codex_stream_rejects_rewritten_prefix():
    from protocols.codex_chat import _TurnText

    text = _TurnText()
    item = {"type": "agentMessage", "id": "a", "phase": "final_answer"}
    text.fragment("item/started", {"item": item}, 0)
    text.fragment("item/agentMessage/delta", {"itemId": "a", "delta": "yes"}, 0)
    with pytest.raises(ValueError):
        text.fragment("item/completed", {"item": {**item, "text": "no"}}, 0)


@pytest.mark.parametrize("image_bytes", [0, 1])
def test_codex_stream_enforces_combined_byte_limit(monkeypatch, image_bytes):
    from protocols import codex_chat

    monkeypatch.setattr(codex_chat, "OUTPUT_LIMIT", 2 + image_bytes)
    text = codex_chat._TurnText()
    item = {"type": "agentMessage", "id": "a", "phase": "final_answer"}
    text.fragment("item/started", {"item": item}, image_bytes)
    text.fragment("item/agentMessage/delta", {"itemId": "a", "delta": "é"}, image_bytes)
    assert text.size == 2
    with pytest.raises(codex_chat.Rejection if image_bytes else ValueError) as error:
        text.fragment("item/completed", {"item": {**item, "text": "é!"}}, image_bytes)
    if image_bytes:
        assert error.value.code == "codex_image_unavailable"


@pytest.mark.parametrize(
    ("turn_error", "expected", "cause"),
    [
        (None, "codex_turn_failed", "empty_response"),
        ({"code": "rate_limit_exceeded"}, "codex_rate_limited", "rate_limit"),
    ],
)
async def test_empty_codex_turn_preserves_worker_error(turn_error, expected, cause):
    from unittest.mock import Mock

    from media.codex_images import TurnImages
    from protocols import codex_chat

    meter = Mock()
    with pytest.raises(codex_chat.Rejection) as error:
        await codex_chat._finish_turn(
            {"status": "completed"}, turn_error, 0, TurnImages(None, "t"), None, meter
        )
    assert (error.value.code, error.value.cause) == (expected, cause)
    meter.observation.completed.assert_not_called()


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({"validation_schema": {}, "task_id": "t"}, "invalid_validation_schema"),
        ({"task_id": "t", "routing_task": "test"}, "task_id_requires_alias"),
        ({"routing_task": "test"}, "routing_task_requires_intent_alias"),
        (
            {"response_format": {"type": "json_schema"}, "stream_options": None},
            "invalid_response_format",
        ),
        ({"stream_options": {"include_usage": 1}}, "invalid_stream_options"),
        ({"stream_options": {"unknown": False}}, "invalid_stream_options"),
    ],
)
def test_direct_chat_option_errors_match_preflight(tmp_path, options, code):
    def reject(_):
        pytest.fail("Invalid chat options reached inference")

    with TestClient(build(tmp_path, reject)) as client:
        for path in (CHAT, CHAT + "/validate"):
            response = client.post(path, headers=AUTH, json={**SERVER, **options})
            assert response.status_code == 400
            assert response.json()["error"]["code"] == code


@pytest.mark.parametrize("stream", [True, False])
def test_alias_normalization_removes_gateway_only_fields(stream):
    from protocols.chat_protocol import normalize_chat_options

    data = {
        **DATA,
        "stream": stream,
        "stream_options": {"include_usage": True},
        "task_id": "t",
        "routing_task": "classify",
        "validation_schema": {"type": "object"},
    }
    assert normalize_chat_options(data, routed=True) == (
        "t",
        "classify",
        {"type": "object"},
    )
    expected = {**DATA, "stream": stream}
    if stream:
        expected["stream_options"] = {"include_usage": True}
    assert data == expected


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("workspace_changed", 409),
        ("execution_expired", 409),
        ("invalid_api_key", 401),
        ("video_failed", 502),
    ],
)
async def test_video_failure_records_gateway_status_and_preserves_provider_status(
    monkeypatch, code, status
):
    monkeypatch.setattr(
        "media.openai_video.generate", AsyncMock(side_effect=VideoError(code, 403))
    )
    meter = SimpleNamespace(observation=SimpleNamespace())
    async with AsyncExitStack() as stack:
        call = ProviderCall(DATA["model"], meter, None, stack)
        response = await call._video(None, {}, DATA, "openai_hosted")

    assert response.status_code == meter.observation.status == status
    error = json.loads(response.body)["error"]
    assert error["code"] == code
    assert error["provider_status"] == 403


@pytest.mark.parametrize("protocol", ["speech", "transcription"])
async def test_missing_audio_adapter_returns_gateway_error(protocol):
    async with AsyncExitStack() as stack:
        call = ProviderCall(DATA["model"], None, None, stack)
        response = await call._send_http(
            DATA,
            url="https://audio.example/generate",
            headers={},
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})),
            tls=TLS,
            decision=False,
            protocol=protocol,
            include_usage=False,
            hide_usage=False,
        )
    assert response.status_code == 502
    assert json.loads(response.body)["error"]["code"] == "invalid_provider_response"


@pytest.mark.parametrize("provider", ["openai_hosted", "openrouter"])
async def test_video_completion_preserves_clip_and_optional_usage(
    monkeypatch, provider
):
    clip = {"video_url": {"url": "data:video/mp4;base64,AAAA"}}
    usage = {"total_tokens": 17}
    if provider == "openai_hosted":
        monkeypatch.setattr(
            "media.openai_video.generate", AsyncMock(return_value=(clip, usage))
        )
    else:
        monkeypatch.setattr(
            "media.openrouter_video.generate", AsyncMock(return_value=clip)
        )

    async with AsyncExitStack() as stack:
        call = ProviderCall(DATA["model"], None, None, stack)
        response = await call._video(None, {}, DATA, provider)

    body = json.loads(response.body)
    assert body["choices"][0]["message"] == {
        "role": "assistant",
        "content": None,
        "videos": [clip],
    }
    if provider == "openai_hosted":
        assert body["usage"] == usage
    else:
        assert "usage" not in body


@pytest.mark.parametrize(
    ("error", "dispatched", "status", "cause"),
    [
        (None, True, 502, "empty_response"),
        (ValueError(), True, 502, "invalid_response"),
        (OSError(), False, 502, "connection_error"),
        (OSError(), True, 502, "interrupted"),
        (TimeoutError(), True, 504, "timeout"),
    ],
)
async def test_codex_turn_failure_classification(
    monkeypatch, error, dispatched, status, cause
):
    async def generate(*args, **kwargs):
        if error is None:
            return
        if dispatched:
            yield "partial answer"
        raise error

    monkeypatch.setattr("protocols.codex_chat.generate", generate)
    observation = SimpleNamespace(dispatched=dispatched, token=lambda: None)
    meter = SimpleNamespace(observation=observation, stats={}, searches=set())
    async with AsyncExitStack() as stack:
        call = ProviderCall(DATA["model"], meter, None, stack)
        response = await call.codex(DATA, None, None, ({}, {}), None)

    assert response.status_code == observation.status == status
    assert observation.failure == cause
    assert b"partial answer" not in response.body


@pytest.mark.parametrize("mode", ["none", "track", "enforce"])
async def test_named_subscription_only_refreshes_configured_budget(
    storage, monkeypatch, mode
):
    import time
    from unittest.mock import MagicMock

    from inference.pool import Account, Pool
    from protocols import codex_chat
    from test_codex_events import event, started

    account = Account("a", "ws://test")
    account.cache.models = {"private-model"}
    account.cache.until = time.monotonic() + 60
    capped = mode == "enforce"
    caps = {"300": 90} if capped else {}
    tracking = {"300": 10} if mode == "track" else {}

    def report(used):
        return {
            "rateLimits": {"primary": {"windowDurationMins": 300, "usedPercent": used}}
        }

    account.rpc = AsyncMock(
        side_effect=(
            [report(20), report(90), report(0)]
            if capped
            else AssertionError("unexpected account lookup")
        )
    )
    pool = Pool([account], None, False)
    pool.acquire = AsyncMock(side_effect=AssertionError("unexpected pool selection"))
    cfg = Settings(
        accounts={"a": {"quota_caps": caps, "quota_tracking": tracking}},
        projects={"app": {"providers": ["codex"]}},
    )
    socket = MagicMock()
    ws = socket.__aenter__.return_value
    ws.send = AsyncMock()
    ws.recv = AsyncMock(
        side_effect=[
            started(),
            event("account/rateLimits/updated"),
            event(
                "item/completed",
                item={"type": "agentMessage", "id": "answer", "text": "hello"},
            ),
            event("turn/completed", turn={"id": "u", "status": "completed"}),
        ]
        * 2
    )
    monkeypatch.setattr(codex_chat, "connect", lambda *args, **kwargs: socket)
    monkeypatch.setattr(codex_chat, "_start_thread", AsyncMock(return_value="t"))
    with await metered(storage, cfg, pool=pool) as client:
        for index in range(2):
            if capped and index:
                response = client.post(CHAT, json={**DATA, "model": "a/private-model"})
                assert response.status_code == 429, response.text
                account.checked = 0  # next refresh sees the new window
            response = client.post(CHAT, json={**DATA, "model": "a/private-model"})
            assert response.status_code == 200, response.text
            assert response.json()["choices"][0]["message"]["content"] == "hello"
            assert account.active == 0
    assert ws.send.await_count == 2
    if capped:
        assert account.rpc.await_count == 3
    else:
        account.rpc.assert_not_awaited()
        assert account.limits is None


async def test_subscription_budget_blocks_direct_and_skips_alias_target(storage):
    import time

    from inference.pool import Account, Pool
    from test_alias_execution import provider

    account = Account("a", "ws://unused")
    account.cache.models = {"m"}
    account.cache.until = time.monotonic() + 60
    account.rpc = AsyncMock(
        return_value={
            "rateLimits": {
                "primary": {"windowDurationMins": 300, "usedPercent": 12},
                "secondary": {
                    "windowDurationMins": 10080,
                    "usedPercent": 85,
                    "resetsAt": int(time.time()) + 3600,
                },
            }
        }
    )
    cfg = Settings(
        accounts={"a": {"quota_caps": {"300": 90, "10080": 85}}},
        providers={"b": {"base_url": "https://b.example/v1"}},
        projects={"app": {"codex": True, "providers": ["codex", "b"]}},
        aliases={
            "team": {
                "strategy": "failover",
                "targets": [
                    {"connection": "a", "model": "m"},
                    {"connection": "b", "model": "m"},
                ],
            }
        },
    )
    calls = []
    with await metered(
        storage, cfg, provider(calls), Pool([account], None, False)
    ) as client:
        response = client.post(CHAT, json={**DATA, "model": "a/m"})
        assert response.status_code == 429, response.text
        assert response.json()["error"]["code"] == "subscription_quota_limit"
        assert 3550 < int(response.headers["Retry-After"]) <= 3600
        assert not calls
        response = client.post(CHAT, json={**DATA, "model": "team"})
        assert response.status_code == 200, response.text
        assert len(calls) == 1
        assert account.active == 0
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/", headers={"X-AI-Provider": "a"}),
        ):
            pytest.fail("Budget must reject the socket before connecting")
        assert denied.value.status_code == 429

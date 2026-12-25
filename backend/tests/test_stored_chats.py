import json

import httpx
import pytest
from inference.service import Router
from openai import AsyncOpenAI
from sqlmodel import select
from storage import database as db
from test_alias_execution import AUTH, CHAT, DATA, DIRECT, Policy, provider, seed
from test_embedding_providers import configure
from test_native_api import events, output
from test_response_cache import stream_reply


@pytest.mark.parametrize(
    "service",
    [
        "openai",
        "openrouter",
        "xai",
        "groq",
        "mistral",
        "deepseek",
        "fireworks",
        "together",
        "vllm",
        "lmstudio",
        "ollama",
        "custom",
        "anthropic",
        "gemini",
    ],
)
@pytest.mark.parametrize("stream", [False, True])
async def test_provider(storage, service, stream):
    await configure(storage, service)
    calls = []

    def send(req):
        if req.method == "POST":
            body = json.loads(req.content)
            assert not body.get("store")
            assert "metadata" not in body
            if stream:
                if req.url.path.endswith(("/messages", "/responses")):
                    frames = events(req.url.path.endswith("/messages"))
                    return httpx.Response(
                        200,
                        headers={"content-type": "text/event-stream"},
                        text="".join(
                            "data: " + json.dumps(frame) + "\n\n" for frame in frames
                        ),
                    )
                return stream_reply()
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json=output(True))
        return provider(calls, "Hi")(req)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        res = await c.post(
            CHAT,
            json={
                **DIRECT,
                "store": True,
                "stream": stream,
                "metadata": {"tag": "private"},
            },
        )
        assert res.status_code == 200, res.text
        if stream:
            assert res.text.endswith("data: [DONE]\n\n"), res.text
            chunks = [
                json.loads(line[6:])
                for line in res.text.splitlines()
                if line and line != "data: [DONE]"
            ]
            (key,) = {chunk["id"] for chunk in chunks}
            data = (await c.get(CHAT + "/" + key)).json()
            assert data["choices"][0]["message"]["content"] in ("First line", "Hi")
            assert data["object"] == "chat.completion"
        else:
            data = res.json()
        assert data["metadata"] == {"tag": "private"}
        path = CHAT + "/" + data["id"]
        assert (await c.get(path)).json() == data
        assert (await c.get(path + "/messages")).json()["data"][0]["content"] == "hi"
        assert (await c.delete(path)).json()["object"] == "chat.completion.deleted"
        assert (await c.get(path)).status_code == 404


async def test_sdk(storage):
    await seed(storage, Policy())
    router = Router(storage, transport=httpx.MockTransport(provider([], "Hello")))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test"
    ) as c:
        sdk = AsyncOpenAI(
            api_key="air_test", base_url="http://test/v1", http_client=c, max_retries=0
        )
        api = sdk.chat.completions
        await api.create(**DIRECT, store=False)
        assert not (await api.list()).data
        first = await api.create(**DATA, store=True)
        second = await api.create(**DIRECT, store=True)
        assert (await api.retrieve(first.id)).id == first.id
        page = await api.list(limit=1)
        assert page.data[0].id == first.id
        assert (await api.list(after=first.id)).data[0].id == second.id
        assert (await api.messages.list(first.id)).data[0].content == "hi"
        await api.update(first.id, metadata={"tag": "one"})
        assert [x.id for x in (await api.list(metadata={"tag": "one"})).data] == [
            first.id
        ]
        assert (await api.delete(second.id)).deleted


async def test_scope(storage):
    await seed(storage, Policy())
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(
            db.ApiToken(
                owner="local",
                project="app",
                issued_to="owner",
                digest=db.digest("air_other"),
                label="other",
            )
        )
    router = Router(storage, transport=httpx.MockTransport(provider([], "Hello")))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        for bad in [
            {"store": 1},
            {"store": True, "stream": 1},
            {"store": True, "metadata": {"tag": 1}},
        ]:
            assert (await c.post(CHAT, json={**DIRECT, **bad})).status_code == 400
        made = await c.post(
            CHAT, json={**DIRECT, "store": True, "metadata": {"tag": "secret_value"}}
        )
        path = CHAT + "/" + made.json()["id"]
        other = {"Authorization": "Bearer air_other"}
        assert (await c.get(CHAT, headers=other)).json()["data"] == []
        for method, suffix in [
            ("GET", ""),
            ("GET", "/messages"),
            ("POST", ""),
            ("DELETE", ""),
        ]:
            assert (
                await c.request(
                    method, path + suffix, headers=other, json={"metadata": {}}
                )
            ).status_code == 404
        async with db.AsyncSession(storage) as session, session.begin():
            row = (await session.exec(select(db.StoredResponse))).one()
            assert b"secret_value" not in row.payload
            row.expires = 0
        assert (await c.get(path)).status_code == 404
        assert (await c.get(CHAT)).json()["data"] == []


async def test_validation_and_messages(storage):
    await seed(storage, Policy())
    calls = []
    router = Router(
        storage,
        transport=httpx.MockTransport(
            provider(
                calls, httpx.Response(400, json={"error": {"message": "bad"}}), "Hi"
            )
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        body = {
            **DIRECT,
            "store": True,
            "messages": [
                {"role": "system", "content": "Be brief"},
                *DIRECT["messages"],
            ],
        }
        assert (await c.post(CHAT + "/validate", json=body)).status_code == 200
        assert not calls
        assert (await c.post(CHAT, json=body)).status_code >= 400
        assert (await c.get(CHAT)).json()["data"] == []
        made = await c.post(CHAT, json=body)
        assert made.status_code == 200, made.text
        path = CHAT + "/" + made.json()["id"]
        first = (await c.get(path + "/messages?limit=1")).json()
        assert first["has_more"]
        assert first["data"][0]["role"] == "system"
        second = (
            await c.get(path + "/messages", params={"after": first["last_id"]})
        ).json()
        assert second["data"][0]["content"] == "hi"
        assert not second["has_more"]
        assert (await c.post(path, json={"model": "x"})).status_code == 400
        assert (await c.get(CHAT + "?model=unknown")).json()["data"] == []
        assert (await c.get(CHAT + "?limit=101")).status_code == 400


async def test_alias_stream_and_cache(storage):
    from test_response_cache import BRIEF, ZERO, setup

    await setup(storage, {"test": BRIEF})
    calls = []
    router = Router(
        storage,
        transport=httpx.MockTransport(
            provider(calls, stream_reply(False), stream_reply())
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        body = {
            **DATA,
            "stream": True,
            "store": True,
            "stream_options": {"include_usage": True},
        }
        partial = await c.post(CHAT, json=body)
        assert "[DONE]" not in partial.text
        assert (await c.get(CHAT)).json()["data"] == []
        api = AsyncOpenAI(
            api_key="air_test", base_url="http://test/v1", http_client=c, max_retries=0
        ).chat.completions
        ids = set()
        for tokens in (7, ZERO["total_tokens"]):
            stream = await api.create(**body)
            chunks = [chunk async for chunk in stream]
            (key,) = {chunk.id for chunk in chunks}
            ids.add(key)
            saved = await api.retrieve(key)
            assert saved.choices[0].message.content == "First line"
            assert saved.usage.total_tokens == tokens
            assert saved.model == "test"
        assert len(ids) == len(calls) == 2


@pytest.mark.parametrize("error", ["chat_storage_limit", "chat_storage_unavailable"])
async def test_stream_storage_failure(storage, monkeypatch, error):
    from sqlalchemy.exc import SQLAlchemyError
    from storage import stored_chats

    await seed(storage, Policy())

    async def reject(*args):
        raise SQLAlchemyError

    if error == "chat_storage_limit":
        monkeypatch.setattr(stored_chats, "WIRE_LIMIT", 10)
    else:
        monkeypatch.setattr(stored_chats, "persist", reject)
    router = Router(
        storage, transport=httpx.MockTransport(provider([], stream_reply()))
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        res = await c.post(CHAT, json={**DIRECT, "stream": True, "store": True})
        assert error in res.text
        assert "[DONE]" not in res.text
        assert (await c.get(CHAT)).json()["data"] == []


def test_stream_assembly():
    from types import SimpleNamespace

    from storage.stored_chats import Recording

    recording = Recording(None, SimpleNamespace(id="chatcmpl-test"), None)

    def emit(index, delta, finish=None):
        data = {"choices": [{"index": index, "delta": delta, "finish_reason": finish}]}
        recording.append(b"data: " + json.dumps(data).encode())

    emit(
        1,
        {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "c",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": "{"},
                }
            ]
        },
    )
    emit(0, {"content": "Hello"})
    emit(
        1, {"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]}, "tool_calls"
    )
    emit(0, {"content": "!", "annotations": [{"type": "url_citation"}]}, "stop")
    first, second = recording.result()["choices"]
    assert first["message"]["content"] == "Hello!"
    assert first["message"]["annotations"] == [{"type": "url_citation"}]
    assert second["message"]["tool_calls"] == [
        {
            "id": "c",
            "type": "function",
            "function": {"name": "lookup", "arguments": "{}"},
        }
    ]


def test_stream_assembly_accepts_null_tool_function_fragment():
    from types import SimpleNamespace

    from storage.stored_chats import Recording

    recording = Recording(None, SimpleNamespace(id="chatcmpl-test"), None)
    for fragment in (
        {"index": 0, "id": "call", "type": "function", "function": None},
        {"index": 0, "function": {"name": "lookup", "arguments": "{}"}},
    ):
        chunk = {
            "choices": [
                {
                    "index": 0,
                    "delta": {"tool_calls": [fragment]},
                    "finish_reason": "tool_calls",
                }
            ]
        }
        recording.append(b"data: " + json.dumps(chunk).encode())
    assert recording.result()["choices"][0]["message"]["tool_calls"] == [
        {
            "id": "call",
            "type": "function",
            "function": {"name": "lookup", "arguments": "{}"},
        }
    ]


async def test_storage_does_not_delay_first_chunk(storage):
    import asyncio

    await seed(storage, Policy())
    first = asyncio.Event()

    class Gated(httpx.AsyncByteStream):
        async def __aiter__(self):
            start, rest = stream_reply().content.split(b"\n\n", 1)
            yield start + b"\n\n"
            await asyncio.wait_for(first.wait(), timeout=3)
            yield rest

    reply = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Gated()
    )
    router = Router(storage, transport=httpx.MockTransport(provider([], reply)))

    async def observe(scope, receive, send):
        async def forward(message):
            body = message.get("body", b"")
            if b"First " in body or b"[DONE]" in body:
                async with db.AsyncSession(storage) as session:
                    rows = (await session.exec(select(db.StoredResponse))).all()
                if b"First " in body:
                    assert not rows
                    first.set()
                else:
                    assert len(rows) == 1
            await send(message)

        await router(scope, receive, forward)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=observe), base_url="http://test", headers=AUTH
    ) as c:
        res = await c.post(CHAT, json={**DIRECT, "store": True, "stream": True})
        assert first.is_set()
        assert res.text.endswith("data: [DONE]\n\n")


@pytest.mark.parametrize("corruption", ["message", "metadata"])
async def test_malformed_stored_chat_is_unavailable(storage, corruption):
    from storage import response_store

    await seed(storage, Policy())
    router = Router(storage, transport=httpx.MockTransport(provider([], "Hello")))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as client:
        made = await client.post(CHAT, json={**DIRECT, "store": True})
        key = made.json()["id"]
        path = CHAT + "/" + key
        async with db.AsyncSession(storage) as session, session.begin():
            row = await session.get(db.StoredResponse, key)
            saved = json.loads(response_store.decrypt(row))
            if corruption == "message":
                saved[1] = ["private malformed message"]
            else:
                saved[0]["metadata"] = {"tag": ["private malformed message"]}
            row.payload = response_store.encrypt(row, saved)

        for response in (
            await client.get(CHAT),
            await client.get(path),
            await client.get(path + "/messages"),
            await client.post(path, json={"metadata": {}}),
        ):
            assert response.status_code == 503
            assert "chat_storage_unavailable" in response.text
            assert "private malformed message" not in response.text
        assert (await client.delete(path)).status_code == 200

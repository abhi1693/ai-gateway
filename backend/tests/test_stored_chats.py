import json

import database as db
import httpx
import pytest
from openai import AsyncOpenAI
from service import Router
from sqlmodel import select
from test_alias_execution import AUTH, CHAT, DATA, DIRECT, Policy, provider, seed
from test_embedding_providers import configure
from test_native_api import output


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
async def test_provider(storage, service):
    await configure(storage, service)
    calls = []

    def send(req):
        if req.method == "POST":
            body = json.loads(req.content)
            assert not body.get("store") and "metadata" not in body
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json=output(True))
        return provider(calls, "Hi")(req)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        res = await c.post(
            CHAT, json={**DIRECT, "store": True, "metadata": {"tag": "private"}}
        )
        assert res.status_code == 200, res.text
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
            {"store": True, "stream": True},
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
        assert first["has_more"] and first["data"][0]["role"] == "system"
        second = (
            await c.get(path + "/messages", params={"after": first["last_id"]})
        ).json()
        assert second["data"][0]["content"] == "hi" and not second["has_more"]
        assert (await c.post(path, json={"model": "x"})).status_code == 400
        assert (await c.get(CHAT + "?model=unknown")).json()["data"] == []
        assert (await c.get(CHAT + "?limit=101")).status_code == 400

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_alias_execution import AUTH, make
from test_embedding_providers import configure
from test_native_api import OPENAI, RESP, events, output, setup_native, upstream

PATH = "/v1/conversations"


async def test_sdk(storage):
    import httpx2
    import openai

    await setup_native(storage)
    with TestClient(make(storage, upstream)) as c:

        def send(req):
            result = c.request(
                req.method,
                str(req.url).split("gw.test")[1],
                headers=dict(req.headers),
                content=req.content,
            )
            assert result.is_success, result.text
            return httpx2.Response(
                result.status_code, headers=dict(result.headers), content=result.content
            )

        sdk = openai.OpenAI(
            base_url="https://gw.test/v1",
            api_key="air_test",
            http_client=httpx2.Client(transport=httpx2.MockTransport(send)),
        )
        api = sdk.conversations
        key = api.create(
            metadata={"topic": "demo"}, items=[{"role": "user", "content": "hi"}]
        ).id
        assert api.retrieve(key).metadata == {"topic": "demo"}
        assert api.update(key, metadata={"topic": "edited"}).metadata == {
            "topic": "edited"
        }
        item = api.items.create(
            key, items=[{"role": "assistant", "content": "hello"}]
        ).data[0]
        assert (
            api.items.retrieve(item.id, conversation_id=key).content[0].text == "hello"
        )
        assert [i.role for i in api.items.list(key, order="asc", limit=1)] == [
            "user",
            "assistant",
        ]
        assert api.items.delete(item.id, conversation_id=key).id == key
        assert api.delete(key).deleted
        assert c.get(PATH + "/" + key, headers=AUTH).status_code == 404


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
    ],
)
async def test_turn(storage, service):
    await configure(storage, service)
    sent = []

    def send(request):
        if request.method == "GET":
            return upstream(request)
        data = json.loads(request.content)
        assert "conversation" not in data
        assert data["store"] is False
        sent.append([m["content"][0]["text"] for m in data["input"]])
        if data.get("stream"):
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text="".join("data: " + json.dumps(e) + "\n\n" for e in events(False)),
            )
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send), headers=AUTH) as c:
        key = c.post(PATH, json={}).json()["id"]
        res = c.post(OPENAI, json={**RESP, "conversation": key, "store": True})
        assert res.status_code == 200, res.text
        assert res.json()["conversation"] == {"id": key}
        assert c.get(OPENAI + "/" + res.json()["id"]).json() == res.json()
        res = c.post(
            OPENAI,
            json={
                **RESP,
                "conversation": {"id": key},
                "input": "again",
                "stream": True,
            },
        )
        assert "response.completed" in res.text, res.text
        assert sent == [["hi"], ["hi", "Hi", "again"]]
        assert len(c.get(f"{PATH}/{key}/items").json()["data"]) == 4


async def test_switch_and_conflict(storage):
    from inference.service import Router
    from sqlmodel import select
    from storage import database as db

    await setup_native(storage)
    async with db.AsyncSession(storage) as s, s.begin():
        ws = await s.get(db.Workspace, "local")
        cfg = json.loads(json.dumps(ws.config))
        cfg["providers"]["b"] = {
            "provider_id": "groq",
            "base_url": "https://api.groq.com/openai/v1",
        }
        ws.config = cfg
        s.add(
            db.ApiToken(
                owner="local",
                project="app",
                issued_to="owner",
                digest=db.digest("air_other"),
                label="another",
            )
        )
    calls = []

    async def handle(req):
        if req.method == "GET":
            return upstream(req)
        calls.append(req.url.host)
        if len(calls) == 2:
            assert [
                m["content"][0]["text"] for m in json.loads(req.content)["input"]
            ] == ["hi", "Hi", "second"]
        if len(calls) == 3:
            edited = await client.post(path, json={"metadata": {"updated": "yes"}})
            assert edited.status_code == 200
        return httpx.Response(200, json=output(False))

    app = Router(storage, transport=httpx.MockTransport(handle))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=AUTH
    ) as client:
        key = (await client.post(PATH, json={})).json()["id"]
        path = PATH + "/" + key
        other = {"Authorization": "Bearer air_other"}
        body = {**RESP, "conversation": key}
        for method in ("GET", "DELETE"):
            assert (
                await client.request(method, path, headers=other)
            ).status_code == 404
        assert (await client.post(OPENAI, json=body, headers=other)).status_code == 404
        assert (await client.post(OPENAI, json=body)).status_code == 200
        second = await client.post(
            OPENAI, json={**body, "model": "b/m", "input": "second"}
        )
        assert second.status_code == 200, second.text
        assert calls == ["api.openai.com", "api.groq.com"]
        conflict = await client.post(OPENAI, json={**body, "store": True})
        assert conflict.status_code == 409, conflict.text
        assert len((await client.get(path + "/items")).json()["data"]) == 4
        assert (await client.get(path)).json()["metadata"] == {"updated": "yes"}
        async with db.AsyncSession(storage) as s:
            row = (await s.exec(select(db.StoredResponse))).one()
            assert b"second" not in row.payload


async def test_invalid(storage):
    await setup_native(storage)
    with TestClient(
        make(storage, lambda req: pytest.fail("unexpected upstream")), headers=AUTH
    ) as c:
        for body in (
            ["not an object"],
            {"metadata": {"a": 1}},
            {"items": [{"role": "user", "content": "hi"}] * 21},
            {"items": [{"type": "item_reference", "id": "msg_abc"}]},
        ):
            assert c.post(PATH, json=body).status_code == 400
        key = c.post(PATH, json={}).json()["id"]
        path = PATH + "/" + key + "/items"
        assert c.post(path, json={"items": []}).status_code == 400
        assert c.get(path + "?limit=101").status_code == 400
        assert c.get(path + "?after=unknown").status_code == 404
        assert c.get(path).json()["data"] == []


async def test_interrupted_stream_does_not_append(storage):
    await setup_native(storage)

    def send(req):
        if req.method == "GET":
            return upstream(req)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="data: " + json.dumps(events(False)[0]) + "\n\n",
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        key = client.post(PATH, json={}).json()["id"]
        reply = client.post(OPENAI, json={**RESP, "conversation": key, "stream": True})
        assert "provider_stream_interrupted" in reply.text
        assert client.get(f"{PATH}/{key}/items").json()["data"] == []

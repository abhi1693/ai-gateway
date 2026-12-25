import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import select
from storage import database as db
from test_alias_execution import AUTH, make
from test_embedding_providers import configure
from test_native_api import OPENAI, RESP, output, setup_native, upstream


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
async def test_response_storage(storage, service):
    base = await configure(storage, service)
    sent = []

    def send(request):
        if request.method == "GET":
            return upstream(request)
        assert str(request.url) == base.rstrip("/") + "/responses"
        body = json.loads(request.content)
        sent.append(body)
        assert "previous_response_id" not in body
        assert body["model"] == "m"
        assert body["store"] is False
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send), headers=AUTH) as c:
        detail = c.get("/v1/models/a/m")
        assert OPENAI in detail.json()["supported_endpoints"], detail.text
        made = c.post(OPENAI, json={**RESP, "store": True})
        assert made.status_code == 200, made.text
        data = made.json()
        assert data["id"] != "resp_1"
        assert data["store"]
        path = OPENAI + "/" + data["id"]
        fetched = c.get(path)
        items = c.get(path + "/input_items")
        assert items.headers["cache-control"] == "no-store"
        assert items.json()["data"][0]["content"] == [
            {"type": "input_text", "text": "hi"}
        ]
        assert fetched.json() == data
        assert fetched.headers["cache-control"] == "no-store"
        follow = {**RESP, "input": "second", "previous_response_id": data["id"]}
        reply = c.post(OPENAI, json=follow)
        assert reply.status_code == 200, reply.text
        assert reply.json()["previous_response_id"] == data["id"]
        assert [i["role"] for i in sent[1]["input"]] == ["user", "assistant", "user"]
        assert sent[1]["input"][1]["content"][0]["text"] == "Hi"
        assert c.delete(path).json() == {
            "id": data["id"],
            "object": "response.deleted",
            "deleted": True,
        }
        assert c.post(OPENAI, json=follow).status_code == 404
        assert c.get(path + "/input_items").status_code == 404
        assert c.get(path).status_code == 404


async def test_stream(storage):
    await setup_native(storage)
    with TestClient(make(storage, upstream), headers=AUTH) as c:
        res = c.post(OPENAI, json={**RESP, "store": True, "stream": True})
        events = [
            json.loads(line[6:])
            for line in res.text.splitlines()
            if line.startswith("data: ")
        ]
        data = events[-1]["response"]
        assert (
            c.get(OPENAI + "/" + data["id"] + "/input_items").json()["data"][0]["role"]
            == "user"
        )
        assert events[0]["response"]["id"] == data["id"]
        assert c.get(OPENAI + "/" + data["id"]).json() == data
    async with db.AsyncSession(storage) as session:
        row = (await session.exec(select(db.StoredResponse))).one()
        assert b"output_text" not in row.payload


async def test_private(storage):
    await setup_native(storage)
    with TestClient(make(storage, upstream), headers=AUTH) as c:
        plain = c.post(OPENAI, json=RESP).json()
        assert c.get(OPENAI + "/" + plain["id"]).status_code == 404
        first = c.post(OPENAI, json={**RESP, "store": True}).json()
        second = c.post(OPENAI, json={**RESP, "store": True}).json()
        assert first["id"] != second["id"]
        async with db.AsyncSession(storage) as session, session.begin():
            rows = (await session.exec(select(db.StoredResponse))).all()
            assert len(rows) == 2
            rows[0].scope = "unrelated"
            rows[1].expires = 0
        for item in (first, second):
            path = OPENAI + "/" + item["id"]
            assert c.get(path).status_code == 404
            assert c.get(path + "/input_items").status_code == 404
            assert c.delete(path).status_code == 404


async def test_another_valid_token_cannot_read_or_delete(storage):
    await setup_native(storage)
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(
            db.ApiToken(
                owner="local",
                project="app",
                issued_to="owner",
                digest=db.digest("air_second"),
                label="second",
            )
        )
    other = {"Authorization": "Bearer air_second"}
    with TestClient(make(storage, upstream), headers=AUTH) as c:
        result = c.post(OPENAI, json={**RESP, "store": True}).json()
        path = OPENAI + "/" + result["id"]
        assert c.get("/v1/models", headers=other).status_code == 200
        assert c.get(path + "/input_items", headers=other).status_code == 404
        assert (
            c.post(
                OPENAI,
                json={**RESP, "previous_response_id": result["id"]},
                headers=other,
            ).status_code
            == 404
        )
        assert c.get(path, headers=other).status_code == 404
        assert c.delete(path, headers=other).status_code == 404
        assert c.get(path).json() == result


async def test_interrupted_stream_is_not_saved(storage):
    await setup_native(storage)

    def send(request):
        if request.method == "GET":
            return upstream(request)
        body = output(False)
        body["status"] = "in_progress"
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="data: "
            + json.dumps({"type": "response.created", "response": body})
            + "\n\n",
        )

    with TestClient(make(storage, send), headers=AUTH) as c:
        result = c.post(OPENAI, json={**RESP, "store": True, "stream": True})
        assert "provider_stream_interrupted" in result.text
    async with db.AsyncSession(storage) as s:
        assert not (await s.exec(select(db.StoredResponse))).all()


async def test_input_pages(storage):
    await setup_native(storage)

    def send(request):
        if request.method == "GET":
            return upstream(request)
        assert json.loads(request.content)["input"] == values
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send), headers=AUTH) as c:
        values = [{"role": "user", "content": text} for text in ("first", "second")]
        saved = c.post(OPENAI, json={**RESP, "input": values, "store": True}).json()
        path = OPENAI + "/" + saved["id"] + "/input_items"
        page = c.get(path, params={"limit": 1}).json()
        assert page["has_more"]
        assert page["data"][0]["content"][0]["text"] == "second"
        rest = c.get(path, params={"after": page["last_id"]}).json()
        assert not rest["has_more"]
        assert rest["data"][0]["content"][0]["text"] == "first"
        assert c.get(path + "?order=asc").json()["data"] == rest["data"] + page["data"]
        assert c.get(path + "?limit=101").status_code == 400
        assert c.get(path + "?after=missing").status_code == 404
        assert c.get(path + "?include=unsupported").status_code == 400


async def test_snapshot_fields():
    from fastapi import HTTPException
    from starlette.datastructures import QueryParams
    from storage import response_store

    read = response_store.read_response
    legacy = b'{"id":"resp_old"}'
    assert read(legacy, None) == legacy
    with pytest.raises(HTTPException) as exc:
        read(legacy, QueryParams())
    assert exc.value.status_code == 404
    image = {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}
    call = {
        "type": "function_call",
        "call_id": "call1",
        "arguments": "{}",
        "name": "sample",
    }
    items = response_store.snapshot([{"role": "user", "content": [image]}, call])
    raw = json.dumps([{}, items]).encode()
    assert b"image_url" not in read(raw, QueryParams())
    page = json.loads(
        read(raw, QueryParams("include[]=message.input_image.image_url&order=asc"))
    )
    assert page["data"] == items
    assert items[1]["call_id"] == "call1"


@pytest.mark.parametrize(
    "raw,items",
    [
        (b"not-json", False),
        (b"[]", False),
        (b"[{},{}]", False),
        (b'[{},[{"content":[]}]]', True),
    ],
)
def test_malformed_stored_response_is_unavailable(raw, items):
    from fastapi import HTTPException
    from starlette.datastructures import QueryParams
    from storage import response_store

    params = QueryParams() if items else None
    with pytest.raises(HTTPException) as error:
        response_store.read_response(raw, params)
    assert error.value.status_code == 503
    assert error.value.detail == "response_unavailable"


async def test_chain_across_connections(storage):
    from inference.service import Router
    from openai import AsyncOpenAI
    from test_native_api import OPENAI_COUNT, events

    await setup_native(storage)
    async with db.AsyncSession(storage) as session, session.begin():
        ws = await session.get(db.Workspace, "local")
        cfg = json.loads(json.dumps(ws.config))
        cfg["providers"]["b"] = {
            "provider_id": "groq",
            "base_url": "https://api.groq.com/openai/v1",
        }
        ws.config = cfg
    sent = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        body = json.loads(req.content)
        sent.append((req.url.host, body))
        assert "previous_response_id" not in body
        if req.url.path == OPENAI_COUNT:
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 9}
            )
        if body.get("stream"):
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text="".join("data: " + json.dumps(e) + "\n\n" for e in events(False)),
            )
        return httpx.Response(200, json=output(False))

    app = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=AUTH
    ) as c:
        api = AsyncOpenAI(
            api_key="air_test", base_url="http://test/v1", http_client=c, max_retries=0
        ).responses
        first = await api.create(**RESP, store=True, instructions="first only")
        follow = {**RESP, "input": "second", "previous_response_id": first.id}
        assert (
            await c.post(OPENAI, json={**follow, "conversation": "conv_invalid"})
        ).status_code == 400
        counted = await c.post(
            OPENAI_COUNT,
            json={"model": "a/m", "input": "second", "previous_response_id": first.id},
        )
        assert counted.json()["input_tokens"] == 9, counted.text
        assert len(sent[-1][1]["input"]) == 3
        stream = await api.create(**{**follow, "model": "b/m"}, stream=True, store=True)
        frames = [event async for event in stream]
        second = frames[-1].response
        assert second.previous_response_id == first.id
        assert sent[-1][0] == "api.groq.com"
        assert "instructions" not in sent[-1][1]
        await api.delete(first.id)
        third = await api.create(**RESP, previous_response_id=second.id, store=True)
        assert third.previous_response_id == second.id
        assert len(sent[-1][1]["input"]) == 5
        assert len((await api.input_items.list(third.id)).data) == 5


async def test_continue_function_and_limits(storage):
    from media.content_files import TEXT_LIMIT

    await setup_native(storage)
    calls = []
    tool = {
        "type": "function_call",
        "call_id": "call_one",
        "name": "lookup",
        "arguments": "{}",
    }

    def send(req):
        if req.method == "GET":
            return upstream(req)
        calls.append(json.loads(req.content))
        reply = output(False)
        if len(calls) == 1:
            reply["output"] = [
                {"type": "reasoning", "id": "private", "summary": []},
                {**tool, "id": "fc_private", "status": "completed"},
            ]
        return httpx.Response(200, json=reply)

    with TestClient(make(storage, send), headers=AUTH) as c:
        first = c.post(OPENAI, json={**RESP, "store": True})
        assert first.status_code == 200, first.text
        follow = {**RESP, "previous_response_id": first.json()["id"]}
        result = {
            "type": "function_call_output",
            "call_id": "call_one",
            "output": "found",
        }
        answer = c.post(OPENAI, json={**follow, "input": [result]})
        assert answer.status_code == 200, answer.text
        assert calls[-1]["input"][1:] == [tool, result]
        assert "private" not in json.dumps(calls[-1])
        assert (
            c.post(
                OPENAI, json={**follow, "input": "x" * (TEXT_LIMIT - 150)}
            ).status_code
            == 413
        )
        assert len(calls) == 2

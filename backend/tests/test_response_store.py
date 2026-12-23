import json

import database as db
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import select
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

    def send(request):
        if request.method == "GET":
            return upstream(request)
        assert str(request.url) == base.rstrip("/") + "/responses"
        body = json.loads(request.content)
        assert body["model"] == "m" and body["store"] is False
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send), headers=AUTH) as c:
        detail = c.get("/v1/models/a/m")
        assert OPENAI in detail.json()["supported_endpoints"], detail.text
        made = c.post(OPENAI, json={**RESP, "store": True})
        assert made.status_code == 200, made.text
        data = made.json()
        assert data["id"] != "resp_1" and data["store"]
        path = OPENAI + "/" + data["id"]
        fetched = c.get(path)
        assert fetched.json() == data
        assert fetched.headers["cache-control"] == "no-store"
        assert c.delete(path).json() == {
            "id": data["id"],
            "object": "response.deleted",
            "deleted": True,
        }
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

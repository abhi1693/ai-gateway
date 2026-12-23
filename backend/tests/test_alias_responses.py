"""Non-streaming Responses through the authorized alias graph."""

import json

import database as db
import httpx
import pytest
from fastapi.testclient import TestClient
from openai.types.responses import Response
from sqlmodel import select
from test_alias_execution import AUTH, TRACE, make
from test_aliases import A, B
from test_native_api import OPENAI, OPENAI_COUNT, output, setup_native, upstream
from test_routing import update_alias
from token_policy import Policy

BODY = {"model": "test", "input": "hi", "store": True}


@pytest.mark.parametrize("first,second", [(A, B), (B, A)])
async def test_retry_across_protocols(storage, first, second):
    await setup_native(storage, Policy(aliases=["test"]))
    await update_alias(
        storage, strategy="failover", targets=[first, second], max_output_tokens=42
    )
    sent = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        claude = req.url.path == "/v1/messages"
        body = json.loads(req.content)
        assert body["model"] == "m"
        assert body["max_tokens" if claude else "max_output_tokens"] == 42
        if claude:
            assert "input" not in body and "store" not in body
            assert body["messages"][0]["content"][0]["text"] == "hi"
        else:
            assert body["input"] == "hi" and body["store"] is False
        sent.append("b" if claude else "a")
        if len(sent) == 1:
            return httpx.Response(503, json={"error": {"message": "temporary"}})
        return httpx.Response(200, json=output(claude))

    with TestClient(make(storage, send), headers=AUTH) as client:
        reply = client.post(OPENAI, json=BODY, headers=TRACE)
        assert reply.status_code == 200, reply.text
        result = Response.model_validate_json(reply.content)
        assert result.model == "test" and result.output_text == "Hi"
        assert result.id.startswith("resp_") and result.id != "resp_1"
        assert sent == [first["connection"], second["connection"]]
        assert reply.json()["routing"]["attempts"][0]["retry_reason"] == "server_error"
        saved = client.get(OPENAI + "/" + result.id).json()
        assert saved["model"] == "test" and "routing" not in saved
        assert client.post(OPENAI, json={**BODY, "model": "a/m"}).status_code == 403


async def test_validate_before_persist(storage):
    await setup_native(storage)
    schema = {
        "type": "object",
        "required": ["answer"],
        "properties": {"answer": {"type": "string"}},
    }
    await update_alias(
        storage,
        strategy="failover",
        targets=[A, B],
        max_attempts=2,
        output_schema=schema,
        send_schema=True,
    )

    def send(req):
        if req.method == "GET":
            return upstream(req)
        body = json.loads(req.content)
        claude = req.url.path == "/v1/messages"
        result = output(claude)
        if claude:
            assert body["output_config"]["format"]["schema"] == schema
            result["content"][0]["text"] = '{"answer":"ok"}'
        else:
            assert body["text"]["format"]["schema"] == schema
        return httpx.Response(200, json=result)

    with TestClient(make(storage, send), headers=AUTH) as client:
        reply = client.post(OPENAI, json=BODY, headers=TRACE)
        assert reply.status_code == 200, reply.text
        assert [a["validation"] for a in reply.json()["routing"]["attempts"]] == [
            "schema_mismatch",
            "passed",
        ]
    async with db.AsyncSession(storage) as session:
        assert (await session.exec(select(db.StoredResponse))).one().id == reply.json()[
            "id"
        ]


async def test_reject_unavailable_alias_modes(storage):
    await setup_native(storage)
    with TestClient(
        make(storage, lambda _: pytest.fail("unexpected dispatch")), headers=AUTH
    ) as client:
        for extra in ({"stream": True}, {"background": True}):
            assert client.post(OPENAI, json={**BODY, **extra}).status_code == 400
        assert (
            client.post(OPENAI_COUNT, json={"model": "test", "input": "hi"}).status_code
            == 400
        )


@pytest.mark.parametrize("empty", [True, False])
async def test_nested_retry_policy(storage, empty):
    await setup_native(storage)
    async with db.AsyncSession(storage) as s, s.begin():
        ws = await s.get(db.Workspace, "local")
        ws.config = {
            **ws.config,
            "aliases": {
                "test": {"strategy": "failover", "targets": [{"alias": "inner"}, B]},
                "inner": {"targets": [A], "published": False},
            },
        }
        db.configuration(ws)
    sent = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        sent.append(req.url.path)
        if req.url.path == OPENAI:
            if empty:
                return httpx.Response(200, json={**output(False), "output": []})
            return httpx.Response(
                400, json={"error": {"code": "invalid_request_error"}}
            )
        return httpx.Response(200, json=output(True))

    with TestClient(make(storage, send), headers=AUTH) as client:
        reply = client.post(OPENAI, json=BODY)
        if empty:
            assert reply.status_code == 200, reply.text
            assert sent == [OPENAI, "/v1/messages"]
        else:
            assert reply.status_code == 400, reply.text
            assert sent == [OPENAI]


async def test_incompatible_primary_skipped(storage):
    await setup_native(storage)
    await update_alias(storage, strategy="failover", targets=[B, A])

    def send(req):
        if req.method == "GET":
            return upstream(req)
        assert req.url.path == OPENAI and json.loads(req.content)["temperature"] == 0.2
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send), headers=AUTH) as client:
        reply = client.post(OPENAI, json={**BODY, "temperature": 0.2}, headers=TRACE)
        assert reply.status_code == 200, reply.text
        assert len(reply.json()["routing"]["attempts"]) == 1


async def test_filtered_output_never_escalates(storage):
    await setup_native(storage)
    await update_alias(
        storage,
        strategy="failover",
        targets=[A, B],
        validate_output=True,
        max_attempts=2,
    )
    sent = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        sent.append(req.url.path)
        return httpx.Response(
            200,
            json={
                **output(False),
                "status": "incomplete",
                "output": [],
                "incomplete_details": {"reason": "content_filter"},
            },
        )

    with TestClient(make(storage, send), headers=AUTH) as client:
        reply = client.post(OPENAI, json=BODY, headers=TRACE)
        assert reply.status_code == 502, reply.text
        assert reply.json()["routing"]["attempts"][0]["validation"] == "refused"
        assert sent == [OPENAI]
    async with db.AsyncSession(storage) as session:
        assert not (await session.exec(select(db.StoredResponse))).all()


async def test_continue_after_fallback(storage):
    await setup_native(storage, Policy(aliases=["test"]))
    await update_alias(storage, strategy="failover", targets=[A, B])
    attempts = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        body = json.loads(req.content)
        attempts.append(req.url.path)
        assert "previous_response_id" not in body
        if len(attempts) == 1:
            return httpx.Response(503, json={"error": {"message": "temporary"}})
        if len(attempts) == 2:
            return httpx.Response(200, json=output(True))
        history = body["input"]
        assert [item["role"] for item in history] == ["user", "assistant", "user"]
        assert history[1]["content"][0]["text"] == "Hi"
        return httpx.Response(200, json=output(False))

    with TestClient(make(storage, send), headers=AUTH) as client:
        first = client.post(OPENAI, json=BODY)
        assert first.status_code == 200, first.text
        key = first.json()["id"]
        reply = client.post(
            OPENAI,
            json={"model": "test", "input": "again", "previous_response_id": key},
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["previous_response_id"] == key
        assert attempts == [OPENAI, "/v1/messages", OPENAI]

"""Playground uses a real browser session and a synthetic, metered provider."""

import json
import secrets
from contextlib import contextmanager

import httpx
import pytest
from api.workspace import workspace_app
from fastapi.testclient import TestClient
from inference.service import Router
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from storage import playground_store as store
from test_account import SCOPE, create, remove
from test_workspace import ISSUER, ORIGIN, PROVIDER, IdP, Login

ROOT = "/api/workspace/playground"
CHATS = ROOT + "/chats"
SEND = ROOT + "/chat"


def respond(request):
    assert request.headers.get("authorization") == "Bearer fixture-secret"
    assert "cookie" not in request.headers
    assert "x-csrf-token" not in request.headers
    if request.url.path == "/v1/models":
        return httpx.Response(200, json={"data": [{"id": "m"}, {"id": "blocked"}]})
    assert request.url.path == "/v1/chat/completions"
    body = json.loads(request.content)
    content = body["messages"][-1]["content"]
    if content == "bad":
        return httpx.Response(
            400, json={"error": {"message": "sensitive upstream error"}}
        )
    usage = {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8}
    if body.get("stream"):
        chunks = [
            {
                "choices": [
                    {"index": 0, "delta": {"content": part}, "finish_reason": None}
                ]
            }
            for part in ("A ", "reply 🦊")
        ]
        if content != "cut":
            chunks.extend(
                [
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    {"choices": [], "usage": usage},
                ]
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join("data: " + json.dumps(c) + "\n\n" for c in chunks)
            + "data: [DONE]\n\n",
        )
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "A reply 🦊"},
                    "finish_reason": "stop",
                },
            ],
            "usage": usage,
        },
    )


ALICE = db.identity(ISSUER, "alice")


@contextmanager
def signed_in(storage, user="alice", handler=respond, *, idp=None):
    if idp is None:
        idp = IdP()
    cfg = Login(issuer=ISSUER, origin=ORIGIN, client_id="client")
    router = Router(storage, transport=httpx.MockTransport(handler))
    api = workspace_app(storage, cfg, httpx.MockTransport(idp), router=router)
    api.mount("/", router)
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        assert c.get(CHATS).status_code == 401
        assert idp.login(c, user, register=True).status_code == 303
        c.headers.update(
            {
                "origin": ORIGIN,
                "X-CSRF-Token": c.get("/api/workspace").json()["csrf_token"],
            }
        )
        yield c, configure_playground(c)


def configure_playground(c):
    assert c.post(
        "/api/workspace/providers/first",
        json={**PROVIDER, "api_key": "fixture-secret"},
    ).is_success
    token = c.post(
        "/api/workspace/tokens",
        json={"name": "demo", "project": "_personal", "policy": {"models": ["m"]}},
    ).json()
    revision = c.get("/api/workspace").json()["revision"]
    return {"revision": revision, "token_id": token["id"]}


def submission(scope, prompt="A private prompt", stream=False, **kw):
    return {
        **scope,
        "turn_id": secrets.token_hex(16),
        "request": {
            "model": "first/m",
            "messages": [{"role": "user", "content": prompt}],
            **(
                {"stream": True, "stream_options": {"include_usage": True}}
                if stream
                else {}
            ),
        },
        **kw,
    }


async def test_stream_reports_history_failure_instead_of_done(storage, monkeypatch):
    async def fail_finish(*args, **kwargs):
        raise SQLAlchemyError("private database detail")

    monkeypatch.setattr(store, "finish", fail_finish)
    with signed_in(storage) as (client, token):
        reply = client.post(SEND, json=submission(token, stream=True))
        assert reply.status_code == 200
        assert "[DONE]" not in reply.text
        assert "private database detail" not in reply.text
        last = reply.text.strip().splitlines()[-1]
        assert (
            json.loads(last.removeprefix("data: "))["error"]["code"]
            == "history_unavailable"
        )


@pytest.mark.parametrize("stream", [True, False])
async def test_workspace_conversation(storage, stream):
    with signed_in(storage) as (c, token):
        body = submission(token, stream=stream)
        preview = c.post(SEND, json={**body, "validate_only": True})
        assert preview.status_code == 200, preview.text
        assert preview.json()["valid"], preview.text
        assert c.get(CHATS).json()["items"] == []
        reply = c.post(SEND, json=body)
        assert reply.status_code == 200, reply.text
        assert reply.headers["cache-control"] == "no-store"
        if stream:
            assert reply.text.endswith("data: [DONE]\n\n")
        chat = reply.headers["x-playground-chat"]
        url = CHATS + "/" + chat
        data = c.get(url).json()
        assert data["status"] == "completed", data
        assert data["number"] == 1, data
        assert data["request"] == body["request"]
        assert data["response"]["choices"][0]["message"]["content"] == "A reply 🦊"
        assert data["response"]["usage"]["total_tokens"] == 8
        assert data["trace_id"] == reply.headers["x-ai-trace-id"]
        assert data["request_id"] == reply.headers["x-request-id"]
        assert c.get(CHATS).json()["items"][0]["title"] == "A private prompt"
        assert c.post(SEND, json=body).status_code == 409
        after = submission(token, "And again", chat_id=chat, head=body["turn_id"])
        after["request"]["messages"][:0] = [
            *body["request"]["messages"],
            data["response"]["choices"][0]["message"],
        ]
        receipt = c.post(SEND, json=after, headers={"Prefer": "return=minimal"})
        assert receipt.status_code == 200
        assert receipt.headers["preference-applied"] == "return=minimal"
        assert receipt.json() == {"chat_id": chat, "turn_id": after["turn_id"]}
        assert c.get(url).json()["number"] == 2
        assert c.get(url + "?number=1").json()["request"] == body["request"]
        assert (
            c.post(SEND, json={**after, "turn_id": secrets.token_hex(16)}).status_code
            == 409
        )
        assert c.patch(url, json={"title": "My scratchpad"}).status_code == 204
        assert c.get(CHATS).json()["items"][0]["title"] == "My scratchpad"
        async with AsyncSession(storage) as s:
            msgs = (await s.exec(select(db.PlaygroundMessage))).all()
            assert len(msgs) == 3
            assert all(b"private prompt" not in row.content for row in msgs)
            assert b"My scratchpad" not in (await s.get(db.PlaygroundChat, chat)).title
            run = await s.get(db.PlaygroundTurn, body["turn_id"])
            assert b"A reply" not in run.response
            assert b"private prompt" not in run.request
        with signed_in(storage, "bob") as (other, second):
            assert other.get(CHATS).json()["items"] == []
            assert other.get(url).status_code == 404
            assert other.patch(url, json={"title": "other"}).status_code == 404
            assert other.delete(url).status_code == 404
            assert (
                other.post(
                    SEND, json=submission(second, chat_id=chat, head=after["turn_id"])
                ).status_code
                == 404
            )
            assert other.post(SEND, json=submission(token)).status_code == 403
        assert c.delete(url).status_code == 204
        assert c.get(url).status_code == 404
        async with AsyncSession(storage) as s:
            for model in (db.PlaygroundChat, db.PlaygroundTurn, db.PlaygroundMessage):
                assert not (await s.exec(select(model))).all()


def test_guardrails_and_partial_answers(storage):
    calls = []

    def track(request):
        if request.method == "POST":
            calls.append(request)
        return respond(request)

    with signed_in(storage, handler=track) as (c, token):
        body = submission(token)
        assert (
            c.post(SEND, json=body, headers={"X-CSRF-Token": "wrong"}).status_code
            == 403
        )
        assert (
            c.post(SEND, json=body, headers={"X-Workspace-ID": "f" * 32}).status_code
            == 404
        )
        assert (
            c.post(SEND, json={**body, "revision": token["revision"] - 1}).status_code
            == 409
        )
        assert (
            c.post(
                SEND, json={**body, "request": {**body["request"], "api_key": "no"}}
            ).status_code
            == 400
        )
        assert not c.get(CHATS).json()["items"]
        body["request"]["model"] = "first/blocked"
        assert c.post(SEND, json=body).is_error
        assert not calls
        for prompt, stream in (("bad", False), ("cut", True)):
            response = c.post(SEND, json=submission(token, prompt, stream))
            record = c.get(CHATS + "/" + response.headers["x-playground-chat"]).json()
            assert record["status"] == "failed"
            assert record["response"]["error"]["code"]
            assert "sensitive upstream" not in json.dumps(record)
            if stream:
                assert "[DONE]" not in response.text
                assert (
                    record["response"]["choices"][0]["message"]["content"]
                    == "A reply 🦊"
                )
        assert len(calls) == 2


async def test_same_account_workspaces_have_independent_history(storage):
    with signed_in(storage) as (c, first):
        primary = c.headers[SCOPE]
        secondary = create(c)
        h = {SCOPE: secondary["id"]}
        assert c.post(
            "/api/workspace/providers/first",
            headers=h,
            json={**PROVIDER, "api_key": "fixture-secret"},
        ).is_success
        token = c.post("/api/workspace/tokens", headers=h, json={"name": "demo"}).json()
        second = {
            "token_id": token["id"],
            "revision": c.get("/api/workspace", headers=h).json()["revision"],
        }
        assert c.post(SEND, headers=h, json=submission(first)).status_code == 403
        assert c.post(SEND, json=submission(second)).status_code == 403
        body = submission(second)
        result = c.post(SEND, headers=h, json=body)
        assert result.status_code == 200
        chat = result.headers["x-playground-chat"]
        url = CHATS + "/" + chat
        assert c.get(CHATS, headers=h).json()["items"][0]["id"] == chat
        assert c.get(CHATS).json()["items"] == []
        assert c.get(url).status_code == 404
        assert c.patch(url, json={"title": "foreign"}).status_code == 404
        assert c.delete(url).status_code == 404
        assert (
            c.post(SEND, json=submission(first, chat_id=chat, head=chat)).status_code
            == 404
        )
        assert c.headers[SCOPE] == primary
        assert c.get(url, headers=h).json()["request"] == body["request"]
        assert c.put(
            "/api/workspace/tokens/" + token["id"] + "/status",
            headers=h,
            json={"paused": True},
        ).is_success
        assert c.post(SEND, headers=h, json=submission(second)).status_code == 403
        assert c.get(url, headers=h).status_code == 200
        assert remove(c, secondary).is_success
        async with AsyncSession(storage) as s:
            for table in (db.PlaygroundChat, db.PlaygroundTurn, db.PlaygroundMessage):
                assert not (await s.exec(select(table))).all()


async def test_deleting_a_running_turn_prevents_late_writes(storage):
    with signed_in(storage) as (c, token):
        owner = c.headers[SCOPE]
        body = store.SendChat.model_validate(submission(token))
        chat, number = await store.start(
            storage, owner, body, "first-delivery", author=ALICE
        )
        assert number == 1
        url = CHATS + "/" + chat
        assert c.get(url).json()["status"] == "running"
        assert (
            c.post(SEND, json=submission(token, chat_id=chat, head=chat)).status_code
            == 409
        )
        assert c.delete(url).is_success
        await store.start(storage, owner, body, "later-delivery", author=ALICE)
        await store.finish(
            storage,
            owner,
            chat,
            body,
            "first-delivery",
            {"content": "stale"},
            status="completed",
        )
        assert c.get(url).json()["status"] == "running"
        assert c.get(url).json()["response"] is None


def test_catalog_picker_includes_only_authorized_alias_targets(storage):
    with signed_in(storage) as (c, token):
        assert c.post(
            "/api/workspace/providers/second",
            json={**PROVIDER, "api_key": "fixture-secret"},
        ).is_success

        def revision():
            return c.get("/api/workspace").json()["revision"]

        assert c.post(
            "/api/workspace/aliases/group",
            json={
                "revision": revision(),
                "alias": {
                    "strategy": "round_robin",
                    "targets": [
                        {"connection": c, "model": "m"} for c in ("first", "second")
                    ],
                },
            },
        ).is_success

        def choices(identifier, **params):
            response = c.get(
                ROOT + "/targets",
                params={
                    "revision": revision(),
                    "token_id": identifier,
                    **params,
                },
            )
            assert response.is_success, response.text
            for item in response.json():
                assert item["is_alias"] is (item["id"] in ("strict", "group"))
            return [item["id"] for item in response.json()]

        assert choices(token["token_id"]) == [
            "group",
            "first/m",
            "second/m",
        ]
        assert choices(token["token_id"], source="first") == ["first/m"]
        limited = c.post(
            "/api/workspace/tokens",
            json={
                "name": "limited",
                "project": "_personal",
                "policy": {"models": ["m"], "connections": ["provider/second"]},
            },
        ).json()
        assert choices(limited["id"]) == ["group", "second/m"]
        # API clients and Playground receive the same grants.
        response = c.get(
            "/v1/models", headers={"Authorization": "Bearer " + limited["token"]}
        )
        assert [m["id"] for m in response.json()["data"]] == ["second/m", "group"]
        assert c.post(
            "/api/workspace/aliases/strict",
            json={
                "revision": revision(),
                "alias": {"targets": [{"alias": "group"}]},
            },
        ).is_success
        alias_only = c.post(
            "/api/workspace/tokens",
            json={
                "name": "alias-only",
                "project": "_personal",
                "policy": {"aliases": ["strict"]},
            },
        ).json()
        assert choices(alias_only["id"]) == ["strict"]


async def test_workspace_speech(storage):
    from test_speech import wav

    calls = []

    def send(req):
        if req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "m",
                            "type": "speech",
                            "voices": [{"id": "sample"}, "sample", None],
                            "response_formats": ["wav"],
                        }
                    ]
                },
            )
        assert req.url.path == "/v1/audio/speech"
        assert "cookie" not in req.headers
        assert "x-csrf-token" not in req.headers
        calls.append(json.loads(req.content))
        return httpx.Response(200, content=wav(), headers={"content-type": "audio/wav"})

    with signed_in(storage, handler=send) as (c, token):
        targets = c.get(ROOT + "/targets", params={**token, "speech": True})
        assert [row["id"] for row in targets.json()] == ["first/m"], targets.text
        path = ROOT + "/speech"
        detail = c.get(path + "/capabilities", params={**token, "target": "first/m"})
        assert detail.json()[0]["voices"] == ["sample"], detail.text
        body = {
            **token,
            "turn_id": secrets.token_hex(16),
            "request": {
                "model": "first/m",
                "voice": "sample",
                "input": "Read me",
                "response_format": "wav",
            },
        }
        assert c.post(path, json={**body, "revision": 0}).status_code == 409
        reply = c.post(path, json=body)
        assert reply.content == wav(), reply.text
        assert reply.headers["cache-control"] == "no-store"
        assert reply.headers["content-type"] == "audio/wav"
        assert calls == [
            {
                "model": "m",
                "voice_id": "sample",
                "input": "Read me",
                "response_format": "wav",
            }
        ]
        assert c.get(CHATS).json()["items"] == []


@pytest.mark.parametrize("mode", ["foreground", "stream", "background", "cancel"])
async def test_playground_responses(storage, mode):
    import asyncio

    from test_native_api import events, output
    from test_response_streaming import sse

    async def handler(req):
        if req.method == "GET":
            return respond(req)
        if mode == "cancel":
            await asyncio.sleep(10)
        assert req.url.path == "/v1/responses"
        data = json.loads(req.content)
        assert data["input"][0]["content"] == "hello"
        assert data["reasoning"] == {"effort": "low"}
        return (
            sse(events(False))
            if mode == "stream"
            else httpx.Response(200, json=output(False))
        )

    with signed_in(storage, handler=handler) as (c, token):
        request = {
            "model": "first/m",
            "input": [{"role": "user", "content": "hello"}],
            "reasoning": {"effort": "low"},
        }
        if mode != "foreground":
            request["stream" if mode == "stream" else "background"] = True
        body = submission(token, request=request)
        assert c.post(SEND, json={**body, "validate_only": True}).status_code == 400
        reply = c.post(SEND, json=body)
        assert reply.status_code == 200, reply.text
        url = CHATS + "/" + reply.headers["x-playground-chat"]
        saved = c.get(url).json()
        assert saved["request"] == request
        if mode == "cancel":
            assert saved["status"] == "running", saved
            assert (
                c.post(url + "/turns/" + secrets.token_hex(16) + "/cancel").status_code
                == 409
            )
            cancelled = c.post(url + "/turns/" + body["turn_id"] + "/cancel")
            assert cancelled.status_code == 204, cancelled.text
        for _ in range(50):
            saved = c.get(url).json()
            if saved["status"] != "running":
                break
            await asyncio.sleep(0.1)
        assert saved["duration_ms"] is not None
        if mode == "cancel":
            assert saved["status"] == "cancelled", saved
        else:
            assert saved["status"] == "completed", saved
            assert saved["response"]["output"][0]["content"][0]["text"] == "Hi"


def test_discovery_rejects_ambiguous_purpose_and_invalid_speech_target(storage):
    def unexpected(request):
        pytest.fail("Invalid discovery input must not reach the provider")

    with signed_in(storage, handler=unexpected) as (client, token):
        formats = client.get(
            ROOT + "/targets", params={**token, "speech": True, "video": True}
        )
        assert formats.status_code == 400
        assert formats.json()["detail"] == "Choose one output format."
        for target in ("../m", "first/./m"):
            result = client.get(
                ROOT + "/speech/capabilities", params={**token, "target": target}
            )
            assert result.status_code == 400
            assert result.json()["detail"] == "Invalid target."


def test_playground_without_inference_rejects_discovery_and_execution(storage):
    provider = IdP()
    app = workspace_app(
        storage,
        Login(issuer=ISSUER, origin=ORIGIN, client_id="client"),
        httpx.MockTransport(provider),
    )
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        assert provider.login(client, "owner", register=True).status_code == 303
        info = client.get("/api/workspace").json()
        client.headers.update({"origin": ORIGIN, "X-CSRF-Token": info["csrf_token"]})
        scope = {"revision": info["revision"], "token_id": "missing"}
        for result in (
            client.get(ROOT + "/targets", params=scope),
            client.post(SEND, json=submission(scope)),
        ):
            assert result.status_code == 503
            assert result.json()["detail"] == "Inference unavailable"


def test_shared_playground_keeps_conversations_private_and_spend_on_the_team(storage):
    from test_account_members import ROOT as ACCOUNTS
    from test_account_members import join, shared, workspaces

    with signed_in(storage) as (owner, _), signed_in(storage, "bob") as (member, _):
        org = shared(owner)
        join(owner, member, org)
        workspace = workspaces(owner, org)[0]["id"]
        personal = member.headers[SCOPE]
        owner.headers[SCOPE] = member.headers[SCOPE] = workspace
        token = configure_playground(owner)
        costs = "/api/account/costs"
        budget = {
            "scope": "account",
            "period": "day",
            "mode": "track",
            "limit_usd": "1",
        }
        assert owner.post(costs + "/budgets", json=budget).status_code == 201

        sent = submission(token, "For the author only")
        reply = member.post(SEND, json=sent)
        assert reply.status_code == 200, reply.text
        chat = CHATS + "/" + reply.headers["x-playground-chat"]
        assert member.get(chat).json()["request"] == sent["request"]
        assert owner.get(CHATS).json()["items"] == []
        assert owner.get(chat).status_code == 404
        assert owner.get(costs).json()["current"]["calls"] == 1
        assert owner.get(costs + "/budgets").json()["budgets"][0]["unresolved"] == 1
        assert "For the author only" not in owner.get(costs + "/calls").text
        assert (
            member.get(costs, headers={SCOPE: personal}).json()["current"]["calls"] == 0
        )
        assert member.get(chat, headers={SCOPE: personal}).status_code == 404

        path = f"{ACCOUNTS}/{org['id']}/members"
        me = next(m for m in member.get(path).json() if m["is_self"])
        assert member.delete(path + "/" + me["id"]).status_code == 204
        assert member.get(chat).status_code == 404
        assert member.post(SEND, json=submission(token)).status_code == 404
        assert owner.post(SEND, json=submission(token)).status_code == 200
        assert owner.get(costs).json()["current"]["calls"] == 2


@pytest.mark.parametrize("mode", ["foreground", "background", "jobs"])
async def test_playground_response_copies_are_private_to_their_author(storage, mode):
    import asyncio

    from test_account_members import join, shared, workspaces
    from test_native_api import output

    def handler(request):
        if request.method == "GET":
            return respond(request)
        assert request.url.path == "/v1/responses"
        return httpx.Response(200, json=output(False))

    with (
        signed_in(storage, handler=handler) as (owner, _),
        signed_in(storage, "bob", handler) as (member, _),
    ):
        org = shared(owner)
        join(owner, member, org)
        owner.headers[SCOPE] = member.headers[SCOPE] = workspaces(owner, org)[0]["id"]
        configure_playground(owner)
        credential = owner.post(
            "/api/workspace/tokens", json={"name": "Team", "project": "_personal"}
        ).json()
        token = {
            "token_id": credential["id"],
            "revision": owner.get("/api/workspace").json()["revision"],
        }
        request = {
            "model": "first/m",
            "input": [{"role": "user", "content": "A private message"}],
        }
        if mode != "foreground":
            request["background"] = True
        reply = member.post(SEND, json=submission(token, request=request))
        assert reply.status_code == 200, reply.text
        key = reply.json()["id"]
        chat = CHATS + "/" + reply.headers["x-playground-chat"]
        for _ in range(50):
            saved = member.get(chat).json()
            if saved["status"] != "running":
                break
            await asyncio.sleep(0.1)
        assert saved["status"] == "completed"
        assert saved["response"]["output"][0]["content"][0]["text"] == "Hi"
        assert owner.get(chat).status_code == 404
        if mode == "jobs":
            jobs = "/api/workspace/jobs"
            key = key.removeprefix("resp_bg_")
            assert owner.get(jobs).json() == {"items": [], "counts": {}}
            personal_jobs = member.get(jobs).json()
            assert [job["id"] for job in personal_jobs["items"]] == [key]
            assert personal_jobs["counts"] == {"succeeded": 1}
            path = jobs + "/" + key
            assert owner.get(path).status_code == 404
            assert owner.get(path + "/result").status_code == 404
            assert owner.delete(path + "/result").status_code == 404
        else:
            # The shared token can still submit API requests. It cannot read or
            # delete conversations created through a person's browser session.
            auth = {"Authorization": "Bearer " + credential["token"]}
            path = "/v1/responses/" + key
            assert owner.get("/v1/models", headers=auth).is_success
            assert owner.get(path, headers=auth).status_code == 404
            assert owner.get(path + "/input_items", headers=auth).status_code == 404
            assert owner.delete(path, headers=auth).status_code == 404
            if mode == "background":
                job = "/v1/jobs/" + key.removeprefix("resp_bg_")
                assert owner.get(job + "/result", headers=auth).status_code == 404

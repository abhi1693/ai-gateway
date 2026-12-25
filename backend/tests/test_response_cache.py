"""End-to-end reuse through the ordinary token, routing and accounting path."""

import asyncio
import json

import httpx
import pytest
from costs.models import CostCall
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_alias_execution import AUTH, CHAT, DATA, TRACE, make, provider
from test_aliases import NORMAL, ROOT, A, recorder, setup

ON = {"response": {"policy": "on"}}
BRIEF = {"targets": [A], "cache": ON}
STATUS = "x-ai-cache-status"
ZERO = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def post(c, status, *, headers=TRACE, data=DATA, **extra):
    result = c.post(CHAT, headers={**headers, **extra}, json=data)
    assert result.is_success, result.text
    assert result.headers.get(STATUS) == status, result.text
    assert result.headers["cache-control"] == "no-store"
    return result


async def test_response_cache_missing_fingerprint_bypasses_reuse(storage, monkeypatch):
    from caching import keys

    await setup(storage, {"test": BRIEF})
    calls = []
    with TestClient(make(storage, provider(calls))) as client:
        post(client, "MISS")
        with monkeypatch.context() as patch:
            patch.setattr(keys, "fingerprint", lambda data: None)
            post(client, "BYPASS")
            post(client, "BYPASS")
        post(client, "HIT")
    assert len(calls) == 3


async def test_response_cache_rebuilds_trace_and_accounting(storage):
    await setup(storage, {"test": {**NORMAL, "cache": ON}}, Policy(budget=100))
    calls = []
    with TestClient(make(storage, recorder(calls, "One", "Two"))) as c:
        first = post(c, "MISS", headers=AUTH)
        hit = post(c, "HIT", data=dict(reversed(DATA.items())))
        assert hit.headers["x-ai-trace-id"] != first.headers["x-ai-trace-id"]
        assert int(hit.headers["x-ai-cache-age"]) >= 0
        assert 0 < int(hit.headers["x-ai-cache-ttl"]) <= 300
        result = hit.json()
        assert result["id"] != first.json()["id"]
        assert result["model"] == "test"
        assert result["input_messages"] == DATA["messages"]
        assert result["choices"] == first.json()["choices"]
        assert result["usage"] == ZERO
        trace = result["routing"]
        assert trace["outcome"] == "completed"
        assert trace["total_tokens"] == trace["usage_estimate_usd"] == 0
        (attempt,) = trace["attempts"]
        assert attempt["success"]
        assert attempt["model"] == "m"
        assert attempt["dispatched"] is False
        assert attempt["cache_status"] == "HIT"
        assert trace["cache"]["status"] == "HIT"
        assert "routing" not in post(c, "HIT", headers=AUTH).json()
        assert len(calls) == 1
        async with AsyncSession(storage) as s:
            token = (await s.exec(select(db.ApiToken))).one()
            assert token.activity["requests"] == 3
            assert "pending" not in token.activity
            assert token.activity["day"]["tokens"] == 10
            assert len((await s.exec(select(db.RequestLog))).all()) == 3
            assert len((await s.exec(select(CostCall))).all()) == 1
            assert not (
                await s.exec(
                    select(db.AdmissionLease).where(db.AdmissionLease.expires > 0)
                )
            ).all()
        different = post(c, "MISS", data={**DATA, "include_input": False})
        assert "input_messages" not in different.json()
        assert calls == [("a", "m"), ("b", "m")]


async def test_response_cache_policy_headers_key_and_feedback(storage):
    await setup(storage, {"test": BRIEF})
    async with AsyncSession(storage) as s, s.begin():
        s.add(
            db.ApiToken(
                owner="local",
                issued_to="owner",
                project="app",
                digest=db.digest("air_other"),
                id="other",
                label="other",
                policy=Policy().model_dump(),
            )
        )
    calls = []
    with TestClient(make(storage, provider(calls, "one", "two", "three", "four"))) as c:
        first = post(c, "MISS")
        hit = post(c, "HIT")
        post(c, "BYPASS", **{"X-AI-Cache": "bypass"})
        post(
            c,
            "BYPASS",
            **{"Cache-Control": "private, no-store", "X-AI-Cache": "refresh"},
        )
        assert post(c, "HIT").json()["choices"] == first.json()["choices"]
        fresh = post(c, "REFRESH", **{"X-AI-Cache": "refresh"})
        assert fresh.json()["choices"] != first.json()["choices"]

        def reject(trace):
            return c.post(
                "/v1/feedback",
                headers=AUTH,
                json={"trace_id": trace.headers["x-ai-trace-id"], "accepted": False},
            )

        assert reject(first).is_success
        assert reject(hit).is_success
        assert post(c, "HIT").json()["choices"] == fresh.json()["choices"]
        assert reject(post(c, "HIT")).is_success
        ratings = c.get("/v1/traces", headers=AUTH).json()["quality"]
        assert sum(group["rated"] for group in ratings) == 1
        post(c, "MISS")
        post(c, "MISS", headers={"Authorization": "Bearer air_other"})
        post(c, "MISS", **{"X-AI-Session": "user"})
        post(c, "MISS", **{"X-AI-Cache-TTL": "60"})
        assert (
            int(post(c, "HIT", **{"X-AI-Cache-TTL": "60"}).headers["x-ai-cache-ttl"])
            <= 60
        )
        post(c, "MISS", **{"X-AI-Prompt-Cache": "bypass"})
        post(c, "MISS", data={**DATA, "temperature": 0})
        post(c, "MISS", data={**DATA, "messages": [{"role": "user", "content": "hi "}]})
        for key, value in [
            ("X-AI-Cache", "on"),
            ("X-AI-Prompt-Cache", "off"),
            ("X-AI-Cache-TTL", "0"),
            ("X-AI-Cache-TTL", "86401"),
            ("X-AI-Cache-TTL", "+1"),
        ]:
            assert (
                c.post(CHAT, headers={**AUTH, key: value}, json=DATA).status_code == 400
            )
        assert (
            c.post(
                CHAT,
                headers=[
                    *AUTH.items(),
                    ("x-ai-cache", "bypass"),
                    ("x-ai-cache", "bypass"),
                ],
                json=DATA,
            ).status_code
            == 400
        )
        assert len(calls) == 11


async def test_response_cache_schema_order_and_nested_limits(storage):
    await setup(
        storage,
        {
            "test": {**ROOT, "cache": ON},
            "workers": {"targets": [A], "cache": {"response": {"ttl_seconds": 22}}},
        },
    )
    calls = []
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
    }
    with TestClient(make(storage, provider(calls, '{"a":"x","b":"y"}'))) as c:
        data = {**DATA, "validation_schema": schema}
        post(c, "MISS", data=data)
        assert int(post(c, "HIT", data=data).headers["x-ai-cache-ttl"]) <= 22
        post(
            c,
            "MISS",
            data={
                **DATA,
                "validation_schema": {
                    **schema,
                    "properties": dict(reversed(schema["properties"].items())),
                },
            },
        )
        assert len(calls) == 2


async def test_stale_binding_preserves_nested_route_for_live_request(
    storage, monkeypatch
):
    from caching import keys

    await setup(storage, {"test": {**ROOT, "cache": ON}, "workers": NORMAL})
    calls = []
    with TestClient(make(storage, recorder(calls, "old", "fresh"))) as c:
        with monkeypatch.context() as patch:
            patch.setattr(keys, "binding", lambda *args: "0" * 64)
            post(c, "MISS")
        fresh = post(c, "MISS").json()
        assert fresh["routing"]["attempts"][0]["alias_path"] == ["test", "workers"]
        assert fresh["choices"][0]["message"]["content"] == "fresh"
        assert post(c, "HIT").json()["choices"] == fresh["choices"]
        assert calls == [("a", "m"), ("b", "m")]


async def test_response_cache_explicit_bypasses_and_direct_models(storage):
    await setup(
        storage,
        {
            "test": {**ROOT, "cache": ON},
            "workers": {"targets": [A], "cache": {"response": {"policy": "off"}}},
        },
    )
    async with AsyncSession(storage) as session, session.begin():
        workspace = await session.get(db.Workspace, "local")
        workspace.cache_config = {"defaults": {"response": "on"}}
    calls = []
    with TestClient(make(storage, provider(calls))) as c:
        post(c, "BYPASS")
        post(c, "BYPASS")
        post(c, "BYPASS", data={**DATA, "model": "a/m"}, **{"x-ai-evaluation": "true"})
        post(c, "MISS", data={**DATA, "model": "a/m"})
        post(c, "HIT", data={**DATA, "model": "a/m"})
        assert len(calls) == 4

        # The provider override is outside the JSON. Each account owns its key.
        data = {**DATA, "model": "m"}
        post(c, "MISS", data=data, **{"X-AI-Provider": "a"})
        post(c, "MISS", data=data, **{"X-AI-Provider": "b"})
        post(c, "HIT", data=data, **{"X-AI-Provider": "a"})
        assert len(calls) == 6


def stream_reply(done=True):
    frames = [
        {
            "choices": [
                {"delta": {"role": "assistant", "content": "First "}, "index": 0}
            ]
        },
        {
            "choices": [
                {"delta": {"content": "line"}, "index": 0, "finish_reason": "stop"}
            ]
        },
        {
            "choices": [],
            "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
        },
    ]
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content="".join("data: " + json.dumps(frame) + "\n\n" for frame in frames)
        + ("data: [DONE]\n\n" if done else ""),
    )


async def test_response_cache_sse_replay_and_partial(storage):
    await setup(storage, {"test": BRIEF})
    calls = []
    data = {**DATA, "stream": True, "stream_options": {"include_usage": True}}
    with TestClient(
        make(
            storage,
            provider(calls, stream_reply(False), stream_reply(), stream_reply(), "ok"),
        )
    ) as c:
        assert "[DONE]" not in post(c, "MISS", data=data).text
        live = post(c, "MISS", data=data)
        replay = post(c, "HIT", data=data)
        assert replay.text.endswith("data: [DONE]\n\n")

        def frames(response):
            return [
                json.loads(line[6:])
                for line in response.text.splitlines()
                if line and "[DONE]" not in line
            ]

        got = frames(replay)
        assert [f["choices"] for f in got] == [f["choices"] for f in frames(live)]
        assert got[-1]["usage"] == ZERO
        assert got[0]["id"] != frames(live)[0]["id"]
        data.pop("stream_options")
        post(c, "MISS", data=data)
        assert "usage" not in post(c, "HIT", data=data).text
        post(c, "MISS")
        assert len(calls) == 4


@pytest.mark.parametrize("mode", ["exact", "deduplicate"])
@pytest.mark.parametrize("stream", [False, True])
async def test_response_cache_one_concurrent_generation(storage, mode, stream):
    await setup(
        storage,
        {"test": {**BRIEF, "cache": {"response": {"policy": "on", "mode": mode}}}},
    )
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.config["providers"]["a"]["concurrency"] = 1
        row.config = json.loads(json.dumps(row.config))
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "config")
    calls = []
    data = (
        {**DATA, "stream": True, "stream_options": {"include_usage": True}}
        if stream
        else DATA
    )
    live = (
        provider(calls, stream_reply(), stream_reply()) if stream else provider(calls)
    )
    entered = asyncio.Event()
    release = asyncio.Event()

    async def handle(request):
        if request.method == "POST":
            entered.set()
            await release.wait()
        return live(request)

    app = make(storage, handle)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as c:

        def call(key):
            return c.post(CHAT, json=data, headers={**TRACE, "Idempotency-Key": key})

        leader = asyncio.create_task(call("first"))
        await asyncio.wait_for(entered.wait(), 3)
        follower = asyncio.create_task(call("second"))
        duplicate = asyncio.create_task(call("first"))
        await waiting(app.routes[-1].app, 2)
        release.set()
        a, b, d = await asyncio.gather(leader, follower, duplicate)
        assert a.headers.get(STATUS) == ("MISS" if mode == "exact" else "BYPASS")
        assert b.headers.get(STATUS) == "COALESCED", b.text
        assert d.status_code == 409
        assert d.json()["error"]["code"] == "duplicate_request"
        assert a.headers["x-ai-trace-id"] != b.headers["x-ai-trace-id"]
        if stream:
            assert a.text.endswith("data: [DONE]\n\n")
            assert b.text.endswith("data: [DONE]\n\n")
            events = [
                json.loads(line[6:])
                for line in b.text.splitlines()
                if line.startswith("data: {")
            ]
            assert (
                "".join(
                    item["delta"].get("content", "")
                    for frame in events
                    for item in frame["choices"]
                )
                == "First line"
            )
            assert events[-1]["usage"] == ZERO
        else:
            assert b.json()["usage"] == ZERO
        assert len(calls) == 1
        store = app.routes[-1].app.cache.stores["memory"]
        assert len(store.entries) == int(mode == "exact")
        if mode == "exact":
            (retained,) = store.entries.values()
            assert retained.hits == 0
        again = await call("third")
        assert again.headers.get(STATUS) == ("HIT" if mode == "exact" else "BYPASS")
        assert len(calls) == (1 if mode == "exact" else 2)
        if mode == "exact":
            assert retained.hits == 1


@pytest.mark.parametrize("ending", ["purge", "failure", "cancel", "revoked"])
async def test_response_cache_waiter_failures(storage, ending):
    await setup(storage, {"test": BRIEF})
    started, go = asyncio.Event(), asyncio.Event()
    calls = []
    live = provider([], "ok")

    async def handle(request):
        if request.method == "POST":
            calls.append(1)
            started.set()
            await go.wait()
            if ending == "failure":
                return httpx.Response(502)
        return live(request)

    app = make(storage, handle)
    router = app.routes[-1].app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as c:

        def request():
            return c.post(CHAT, headers=TRACE, json=DATA)

        leader = asyncio.create_task(request())
        await asyncio.wait_for(started.wait(), 3)
        waiter = asyncio.create_task(request())
        await waiting(router)
        if ending == "revoked":
            async with AsyncSession(storage) as s, s.begin():
                await s.delete((await s.exec(select(db.ApiToken))).one())
        if ending in {"purge", "revoked"}:
            await router.cache.purge("local", "alias", "test")
        if ending == "cancel":
            leader.cancel()
        go.set()
        await asyncio.gather(leader, return_exceptions=True)
        response = await asyncio.wait_for(waiter, 4)
        assert len(calls) == 1
        if ending == "revoked":
            assert response.status_code == 401
        elif ending == "purge":
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "cache_fill_invalidated"
        else:
            assert response.status_code in (502, 503)
            assert response.json()["error"]["code"] in (
                "upstream_error",
                "cache_fill_interrupted",
            )
        assert response.headers["x-should-retry"] == "false"
        assert not router.cache.coordinator.pending
        assert not router.cache.stores["memory"].entries


def enable_workspace(client):
    from test_cache_admin import WORKSPACE

    state = client.get(WORKSPACE).json()
    client.put(
        WORKSPACE,
        json={
            "revision": state["revision"],
            "account_revision": state["account_revision"],
            "defaults": {"response": "on"},
            "connection_id": state["connection_id"],
        },
    ).raise_for_status()


@pytest.mark.parametrize("stream", [True, False])
async def test_response_cache_playground(storage, monkeypatch, stream):
    from storage import playground_store
    from test_playground import CHATS, SEND, respond, signed_in, submission

    calls = []

    def handler(request):
        if request.method == "POST":
            calls.append(1)
        return respond(request)

    with signed_in(storage, handler=handler) as (client, token):
        enable_workspace(client)

        def submit(previous=None, **kwargs):
            if previous:
                kwargs.update(
                    chat_id=previous.headers["x-playground-chat"],
                    head=previous.headers["x-playground-turn"],
                )
            response = client.post(
                SEND,
                json=submission(token, stream=stream, **kwargs),
                headers={"X-AI-Cache": "bypass"},
            )
            assert response.is_success, response.text
            return response

        one = submit()
        assert one.headers[STATUS] == "MISS"
        history = CHATS + "/" + one.headers["x-playground-chat"]
        assert client.get(history).json()["cache"]["status"] == "MISS"
        assert not client.app.routes[-1].app.cache.coordinator.pending
        two = submit(one)
        assert two.headers[STATUS] == "HIT"
        assert client.get(history).json()["cache"]["status"] == "HIT"
        retry = submit(two, bypass_response_cache=True)
        assert retry.headers[STATUS] == "BYPASS"
        assert client.get(history).json()["cache"] == {
            "status": "BYPASS",
            "reason": "request",
        }
        assert client.get(history + "?number=1").json()["cache"]["status"] == "MISS"
        assert submit(retry).headers[STATUS] == "HIT"
        assert submit().headers[STATUS] == "MISS"
        assert len(calls) == 3
        url = "/api/workspace/caching"

        def entries():
            return client.get(url).json()["connections"][0]["usage"]["entries"]

        assert entries() == 2
        assert client.delete(CHATS + "/" + one.headers["x-playground-chat"]).is_success
        assert entries() == 1

        async def lost(*args, **kwargs):
            return False

        monkeypatch.setattr(playground_store, "finish", lost)
        submit()
        assert entries() == 1


async def test_response_cache_limit_and_policy_changes(storage):
    from test_cache_admin import ACCOUNT, CONNECTIONS, DRAFT, WORKSPACE
    from test_playground import SEND, respond, signed_in, submission

    def answer(request):
        response = respond(request)
        if request.method == "GET":
            return response
        result = response.json()
        result["choices"][0]["message"]["content"] = "a" * 2500
        return httpx.Response(200, json=result)

    with signed_in(storage, handler=answer) as (c, token):

        def read():
            return c.get(WORKSPACE).json()

        enable_workspace(c)
        cache = c.post(
            CONNECTIONS,
            json={**DRAFT, "revision": read()["revision"], "make_default": True},
        ).json()["id"]
        last = None

        def ask():
            nonlocal last
            values = (
                {
                    "chat_id": last.headers["x-playground-chat"],
                    "head": last.headers["x-playground-turn"],
                }
                if last
                else {}
            )
            last = c.post(SEND, json=submission(token, **values))
            return last.headers[STATUS]

        assert ask() == "MISS"
        assert ask() == "HIT"
        path = CONNECTIONS + "/" + cache
        for size in (16, 32):
            assert c.put(
                path,
                json={
                    **DRAFT,
                    "name": "New name",
                    "memory_mib": size,
                    "revision": read()["revision"],
                },
            ).is_success
            assert ask() == "HIT"
        assert c.put(
            path, json={**DRAFT, "entry_kib": 1, "revision": read()["revision"]}
        ).is_success
        assert ask() == "MISS"
        assert ask() == "MISS"
        assert c.put(
            ACCOUNT, json={"defaults": {"response": "off"}, "revision": 1}
        ).is_success
        assert ask() == "BYPASS"
        stored = read()["connections"][1]
        assert stored["usage"]["entries"] == 0
        assert stored["usage"]["evictions"] == 1
        assert stored["activity"]["hits"] == 3


async def test_response_cache_replay_respects_spent_or_pending_token_budget(storage):
    import time

    from identity.token_policy import snapshot, window

    policy = Policy(budget=20, period="day")
    await setup(storage, {"test": BRIEF}, policy)
    calls = []
    with TestClient(make(storage, provider(calls))) as c:
        post(c, "MISS")

        async def activity():
            async with AsyncSession(storage) as s:
                return (await s.exec(select(db.ApiToken))).one().activity

        async def patch(**fields):
            async with AsyncSession(storage) as s, s.begin():
                token = (await s.exec(select(db.ApiToken))).one()
                token.activity = {**token.activity, **fields}

        pending = time.time()
        await patch(pending=pending)
        post(c, "HIT")
        current = await activity()
        assert current["pending"] == pending
        assert snapshot(policy, current, pending)["status"] == "pending"
        result = c.post(CHAT, headers=AUTH, json={**DATA, "temperature": 0})
        assert result.status_code == 429
        assert result.json()["error"]["code"] == "token_budget_pending"

        for blocked in ({"tokens": 20}, {"unreported": 1}):
            await patch(pending=None, day={**current["day"], **blocked})
            assert (
                snapshot(policy, await activity(), pending)["status"]
                == "budget_blocked"
            )
            result = c.post(CHAT, headers=AUTH, json=DATA)
            assert result.status_code == 429
            assert result.json()["error"]["code"] == "token_budget_exhausted"

        yesterday = pending - 86400
        await patch(
            pending=yesterday, day={"window": window("day", yesterday), "tokens": 20}
        )
        assert snapshot(policy, await activity(), pending)["status"] == "active"
        post(c, "HIT")
        assert len(calls) == 1


@pytest.mark.parametrize("stream", [True, False])
async def test_response_cache_lost_outer_send(storage, stream):
    await setup(storage, {"test": BRIEF})
    calls = []
    app = make(
        storage,
        provider(calls, *([stream_reply(), stream_reply()] if stream else ["yes"])),
    )

    async def broken(scope, receive, send):
        async def fail(message):
            if message.get("body") and (not stream or b"[DONE]" in message["body"]):
                if stream:
                    # Let the test transport finish an incomplete HTTP stream.
                    await send({**message, "body": b"", "more_body": False})
                raise OSError("client disconnected")
            await send(message)

        await app(scope, receive, fail)

    body = {**DATA, "stream": stream}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=broken, raise_app_exceptions=False),
        base_url="http://gateway",
    ) as c:
        await c.post(CHAT, headers=TRACE, json=body)
    assert not app.routes[-1].app.cache.stores["memory"].entries
    with TestClient(app) as c:
        post(c, "MISS", data=body)
    assert len(calls) == 2


async def test_response_cache_reporting_excludes_replays_from_model_samples(storage):
    from observability import analytics, monitoring

    await setup(storage, {"test": BRIEF})
    with TestClient(make(storage, provider([]))) as c:
        post(c, "MISS")
        hit = post(c, "HIT")
        trace = hit.headers["x-ai-trace-id"]
        assert c.post(
            "/v1/feedback", headers=AUTH, json={"trace_id": trace, "accepted": True}
        ).is_success
        assert not c.get("/v1/traces", headers=AUTH).json()["quality"]
    report = await analytics.report(storage, "local", "test", 1)
    assert report.metrics.requests == 2
    assert report.models["m"].requests == 1
    assert report.metrics.response_hits == 1
    details = await monitoring.details(storage, "local", trace)
    assert details.job.cache_status == "HIT"
    assert details.job.input_tokens == details.job.output_tokens == 0
    assert details.job.attempts == 0
    assert details.job.model == "m"
    assert not details.calls[0].dispatched
    assert details.calls[0].alias_path == ["test"]
    rows = [
        {
            "outcome": "completed",
            "variant": v,
            "attempts": [{"step": 0}],
            "cache": {"status": "HIT"},
            "feedback": {"accepted": v == "control"},
        }
        for v in ["control", "candidate"]
        for _ in range(20)
    ]
    assert not analytics.regression(rows)


@pytest.mark.parametrize("reject_new", [False, True])
async def test_response_cache_refresh_race_and_failed_refresh(storage, reject_new):
    await setup(storage, {"test": BRIEF})
    hold, go = asyncio.Event(), asyncio.Event()
    calls = []

    async def handle(request):
        if request.method == "GET":
            return provider([])(request)
        calls.append(1)
        if len(calls) == 1:
            hold.set()
            await go.wait()
            return provider([], "old")(request)
        if len(calls) == 2:
            return provider([], "new")(request)
        if reject_new:
            return provider([], "after rejection")(request)
        return httpx.Response(502)

    app = make(storage, handle)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as c:
        first = asyncio.create_task(c.post(CHAT, headers=TRACE, json=DATA))
        await asyncio.wait_for(hold.wait(), 3)
        fresh = await c.post(
            CHAT, headers={**TRACE, "X-AI-Cache": "refresh"}, json=DATA
        )
        assert fresh.headers[STATUS] == "REFRESH"
        if reject_new:
            feedback = await c.post(
                "/v1/feedback",
                headers=AUTH,
                json={"trace_id": fresh.headers["x-ai-trace-id"], "accepted": False},
            )
            assert feedback.is_success
        go.set()
        assert (await first).is_success
        if reject_new:
            # Removing the newer answer must not resurrect a slower old fill.
            result = await c.post(CHAT, headers=TRACE, json=DATA)
            assert result.headers[STATUS] == "MISS"
            assert (
                result.json()["choices"][0]["message"]["content"] == "after rejection"
            )
            assert len(calls) == 3
            return
        bad = await c.post(CHAT, headers={**TRACE, "X-AI-Cache": "refresh"}, json=DATA)
        assert not bad.is_success
        hit = await c.post(CHAT, headers=TRACE, json=DATA)
        assert hit.headers[STATUS] == "HIT"
        assert hit.json()["choices"] == fresh.json()["choices"]
        assert len(calls) == 3


async def test_response_cache_bypasses_bad_output_and_oversize(storage):
    await setup(storage, {"test": BRIEF})
    calls = []

    def answer(choice):
        return httpx.Response(200, json={"choices": [choice], "usage": ZERO})

    refused = answer({"message": {"refusal": "No."}, "finish_reason": "stop"})
    short = answer({"message": {"content": "Partial"}, "finish_reason": "length"})
    with TestClient(
        make(
            storage,
            provider(
                calls, refused, short, "x" * (512 * 1024), "ok", "invalid", "invalid"
            ),
        )
    ) as c:
        for _ in range(4):
            post(c, "MISS")
        post(c, "HIT")
        for _ in range(2):
            post(c, "MISS", data={**DATA, "response_format": {"type": "json_object"}})
        assert len(calls) == 6


async def test_response_cache_no_caching_by_default(storage):
    await setup(storage, {"test": {"targets": [A]}})
    calls = []
    with TestClient(make(storage, provider(calls))) as c:
        for model in ("test", "a/m"):
            for _ in range(2):
                post(c, "BYPASS", data={**DATA, "model": model})
        assert len(calls) == 4


async def waiting(router, count=1):
    async with asyncio.timeout(5):
        while (
            sum(g.followers for g in router.cache.coordinator.pending.values()) < count
        ):
            await asyncio.sleep(0.005)


async def test_response_cache_stale_pin_and_fallback(storage):
    from test_aliases import B

    await setup(storage, {"test": {**BRIEF, "strategy": "failover", "targets": [A, B]}})
    calls = []
    with TestClient(
        make(storage, recorder(calls, "ok", httpx.Response(503), "fallback"))
    ) as c:
        headers = {**TRACE, "X-AI-Session": "private-session"}
        post(c, "MISS", headers=headers)
        post(c, "HIT", headers=headers)
        post(c, "BYPASS", headers={**headers, "X-AI-Cache": "bypass"})
        async with AsyncSession(storage) as s:
            pin = (await s.exec(select(db.SessionPin))).one()
            assert "private-session" not in pin.digest
        result = post(c, "BYPASS", headers=headers)
        assert result.json()["routing"]["attempts"][-1]["session_affinity"]
        assert calls == [("a", "m"), ("a", "m"), ("b", "m"), ("b", "m")]


async def test_response_cache_recheck_owner_before_publish(storage, monkeypatch):
    from caching.config import Cache
    from caching.store import MemoryStore

    await setup(storage, {"test": BRIEF})
    calls = []
    app = make(storage, provider(calls))
    router = app.routes[-1].app
    assert isinstance(router.cache, Cache)
    store = router.cache.stores["memory"]
    assert isinstance(store, MemoryStore)
    with TestClient(app) as c:
        post(c, "MISS")
        key = next(iter(store.entries))
        from caching.store import Record

        store.entries[key].record = Record(
            b"corrupt", store.entries[key].record.generation
        )
        post(c, "MISS")
        assert len(calls) == 2

        async def unavailable(*args, **kwargs):
            raise OSError("unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(store, "read", unavailable)
            post(c, "BYPASS")
        with monkeypatch.context() as patch:
            patch.setattr(store, "publish", unavailable)
            post(c, "REFRESH", **{"X-AI-Cache": "refresh"})
        post(c, "HIT")
        assert len(calls) == 4
        assert not router.cache.coordinator.pending


async def test_response_cache_waiter_cancel_and_leader_before_dispatch(
    storage, monkeypatch
):
    from identity.token_policy import Meter

    await setup(storage, {"test": BRIEF})
    calls = []
    app = make(storage, provider(calls))
    router = app.routes[-1].app
    hold = asyncio.Event()
    admit = Meter.admit

    async def paused(meter, *args, **kwargs):
        if not hold.is_set():
            hold.set()
            await asyncio.Event().wait()
        return await admit(meter, *args, **kwargs)

    monkeypatch.setattr(Meter, "admit", paused)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as c:

        def call():
            return asyncio.create_task(c.post(CHAT, headers=TRACE, json=DATA))

        first = call()
        await asyncio.wait_for(hold.wait(), 5)
        a, b, abandoned = call(), call(), call()
        await waiting(router, 3)
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        results = await asyncio.wait_for(asyncio.gather(a, b), 5)
        assert [r.status_code for r in results] == [200, 200]
        assert sorted(r.headers[STATUS] for r in results) == ["COALESCED", "MISS"]
        assert len(calls) == 1
        assert not router.cache.coordinator.pending


async def test_response_cache_no_waiter_retry_after_failed_fallback(storage):
    from test_aliases import B

    await setup(storage, {"test": {**BRIEF, "strategy": "failover", "targets": [A, B]}})
    calls = []
    hold, go = asyncio.Event(), asyncio.Event()

    async def handle(request):
        if request.method == "POST":
            calls.append(request.url.host)
            hold.set()
            await go.wait()
            return httpx.Response(503)
        return provider([])(request)

    app = make(storage, handle)
    router = app.routes[-1].app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as c:

        def call():
            return asyncio.create_task(c.post(CHAT, headers=TRACE, json=DATA))

        first = call()
        await asyncio.wait_for(hold.wait(), 5)
        second = call()
        await waiting(router)
        go.set()
        a, b = await asyncio.wait_for(asyncio.gather(first, second), 5)
        assert a.status_code >= 500
        assert b.status_code >= 500
        assert calls == ["a.example", "b.example"]
        assert not b.headers.get("x-ai-trace-id")


async def test_response_cache_rejected_after_settlement_before_publication(storage):
    await setup(storage, {"test": BRIEF})
    calls = []
    app = make(storage, provider(calls))
    router = app.routes[-1].app
    sent, finish = asyncio.Event(), asyncio.Event()
    trace = None

    async def slowed(scope, receive, send):
        async def pause(message):
            nonlocal trace
            if message["type"] == "http.response.start":
                trace = dict(message["headers"])[b"x-ai-trace-id"].decode()
            if message.get("body"):
                sent.set()
                await finish.wait()
            await send(message)

        await app(scope, receive, pause)

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=slowed), base_url="http://gateway"
        ) as slow,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gateway"
        ) as c,
    ):
        first = asyncio.create_task(slow.post(CHAT, headers=TRACE, json=DATA))
        await asyncio.wait_for(sent.wait(), 5)
        second = asyncio.create_task(c.post(CHAT, headers=TRACE, json=DATA))
        await waiting(router)
        rejected = await c.post(
            "/v1/feedback", headers=AUTH, json={"trace_id": trace, "accepted": False}
        )
        assert rejected.is_success
        finish.set()
        assert (await first).is_success
        assert (await second).json()["error"]["code"] == "cache_fill_invalidated"
        assert len(calls) == 1
        assert not router.cache.stores["memory"].entries
        assert (await c.post(CHAT, headers=TRACE, json=DATA)).headers[STATUS] == "MISS"


async def test_response_cache_replace_driver_and_reject_replay(storage):
    from time import monotonic

    from caching.config import Cache
    from caching.store import Driver, Drivers
    from test_cache_admin import DRAFT
    from test_cache_store import WireStore

    await setup(storage, {"test": BRIEF})
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.cache_config = {
            "connection_id": "f" * 32,
            "connections": {"f" * 32: {**DRAFT, "driver": "wire"}},
        }
    calls = []
    app = make(storage, provider(calls))
    drivers = Drivers()
    drivers.register(Driver("wire", lambda capacity: WireStore(monotonic)))
    router = app.routes[-1].app
    router.cache = Cache(drivers=drivers)
    with TestClient(app) as c:
        post(c, "MISS")
        hit = post(c, "HIT")
        assert not router.cache.stores["memory"].entries
        result = c.post(
            "/v1/feedback",
            headers=AUTH,
            json={"trace_id": hit.headers["x-ai-trace-id"], "accepted": False},
        )
        assert result.is_success
        post(c, "MISS")
        assert len(calls) == 2


async def test_response_cache_sends_bounded_status_metrics(storage):
    from observability.telemetry import Signals

    signals = Signals()
    for status in ["HIT", "COALESCED", "MISS", "BYPASS", "REFRESH", "BAD-USER-DATA"]:
        signals.record(
            "completed",
            0.1,
            False,
            {"cache": {"status": status}, "attempts": [], "auxiliary": []},
            [],
            None,
        )
    assert (
        signals.registry.get_sample_value(
            "ai_gateway_response_cache_total", {"status": "HIT"}
        )
        == 1
    )
    assert (
        signals.registry.get_sample_value(
            "ai_gateway_response_cache_total", {"status": "BAD-USER-DATA"}
        )
        is None
    )


@pytest.mark.parametrize("change", ["rotate", "pause", "revoke"])
async def test_response_cache_token_changes_clear_entries(storage, change):
    from test_cache_admin import WORKSPACE
    from test_playground import SEND, signed_in, submission

    with signed_in(storage) as (client, token):
        enable_workspace(client)
        assert client.post(SEND, json=submission(token)).headers[STATUS] == "MISS"

        def entries():
            return client.get(WORKSPACE).json()["connections"][0]["usage"]["entries"]

        assert entries() == 1
        url = "/api/workspace/tokens/" + token["token_id"]
        if change == "rotate":
            response = client.post(url + "/rotate")
        elif change == "pause":
            response = client.put(url + "/status", json={"paused": True})
        else:
            response = client.delete(url)
        assert response.is_success, response.text
        assert entries() == 0


@pytest.mark.parametrize("change", ["resize", "disable", "delete"])
async def test_response_cache_updates_during_live_request(storage, change):
    from test_cache_admin import DRAFT

    await setup(storage, {"test": BRIEF})
    cid = "f" * 32
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.cache_config = {"connection_id": cid, "connections": {cid: DRAFT}}
    hold, go = asyncio.Event(), asyncio.Event()

    async def handle(request):
        if request.method == "POST":
            hold.set()
            await go.wait()
        return provider([], "x" * 3000)(request)

    app = make(storage, handle)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as c:
        call = asyncio.create_task(c.post(CHAT, headers=TRACE, json=DATA))
        await asyncio.wait_for(hold.wait(), 5)
        async with AsyncSession(storage) as s, s.begin():
            row = await s.get(db.Workspace, "local")
            if change == "resize":
                row.cache_config = {
                    **row.cache_config,
                    "connections": {cid: {**DRAFT, "entry_kib": 1}},
                }
            elif change == "disable":
                s.add(
                    db.AccountProfile(
                        identity="owner",
                        label=None,
                        cache_revision=2,
                        cache_config={"response": "off"},
                    )
                )
            else:
                row.cache_config = {"default_epoch": 2}
        go.set()
        result = await call
        assert result.status_code == 200
        assert not app.routes[-1].app.cache.stores["memory"].entries


async def test_response_cache_waiter_timeout_keeps_owner_and_no_lease(
    storage, monkeypatch
):
    from caching.coordinator import LocalCoordinator

    await setup(storage, {"test": BRIEF})
    calls = []
    hold, go = asyncio.Event(), asyncio.Event()

    async def handle(request):
        if request.method == "POST":
            hold.set()
            await go.wait()
        return provider(calls, "ok")(request)

    app = make(storage, handle)
    wait = LocalCoordinator.wait

    async def timed(self, claim, **kw):
        async with asyncio.timeout(0.02):
            return await wait(self, claim, **kw)

    monkeypatch.setattr(LocalCoordinator, "wait", timed)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as c:
        first = asyncio.create_task(c.post(CHAT, headers=AUTH, json=DATA))
        await asyncio.wait_for(hold.wait(), 5)
        second = await c.post(CHAT, headers=AUTH, json=DATA)
        assert second.status_code == 504
        go.set()
        assert (await first).status_code == 200
        async with AsyncSession(storage) as s:
            assert len((await s.exec(select(db.RequestLog))).all()) == 1
            assert (await s.exec(select(db.ApiToken))).one().activity["requests"] == 1
        assert (await c.post(CHAT, headers=AUTH, json=DATA)).headers[STATUS] == "HIT"
        assert len(calls) == 1


async def test_response_cache_purge_before_nested_selection(storage, monkeypatch):
    from caching.runtime import Exchange

    await setup(storage, {"test": {**ROOT, "cache": ON}, "workers": {"targets": [A]}})
    calls = []
    selected = Exchange.selected

    async def purge_before_select(flow, *args):
        if not calls:
            await flow.cache.purge("local", "alias", "workers")
        return await selected(flow, *args)

    monkeypatch.setattr(Exchange, "selected", purge_before_select)
    with TestClient(make(storage, provider(calls))) as c:
        post(c, "MISS")
        post(c, "MISS")
        post(c, "HIT")
        assert len(calls) == 2


def miss_first_lookup(strategy, monkeypatch):
    """Simulate a concurrent publication between the first read and acquisition."""
    lookup = strategy.lookup

    async def miss_once(store, key):
        monkeypatch.setattr(strategy, "lookup", lookup)

    monkeypatch.setattr(strategy, "lookup", miss_once)


async def test_fill_leader_rechecks_cache_before_dispatch(storage, monkeypatch):
    await setup(storage, {"test": BRIEF})
    calls = []
    with TestClient(make(storage, provider(calls))) as c:
        post(c, "MISS")
        miss_first_lookup(c.app.routes[-1].app.cache.strategy, monkeypatch)
        hit = post(c, "HIT")
        assert hit.json()["routing"]["attempts"][0]["dispatched"] is False
        assert len(calls) == 1


async def test_cancelled_hit_accounting_releases_fill(storage, monkeypatch):
    await setup(storage, {"test": BRIEF})
    calls = []
    app = make(storage, provider(calls))
    cache = app.routes[-1].app.cache
    started = asyncio.Event()

    async def pause_hit(key, generation):
        started.set()
        await asyncio.Event().wait()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        first = await client.post(CHAT, headers=AUTH, json=DATA)
        assert first.headers[STATUS] == "MISS"
        miss_first_lookup(cache.strategy, monkeypatch)
        monkeypatch.setattr(cache.stores["memory"], "note_hit", pause_hit)
        request = asyncio.create_task(client.post(CHAT, headers=AUTH, json=DATA))
        await asyncio.wait_for(started.wait(), 5)
        (group,) = cache.coordinator.pending.values()
        follower = cache.coordinator.acquire(group.key, group.tags)
        assert follower
        assert not follower.leader
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not cache.coordinator.pending
        async with asyncio.timeout(1):
            outcome = await cache.coordinator.wait(follower)
        assert outcome.kind == "ready"
        assert outcome.record is not None
        assert len(calls) == 1


@pytest.mark.parametrize(
    "fail_at", [2, 3], ids=["before_reservation", "after_reservation"]
)
async def test_response_cache_failed_store_recheck(storage, monkeypatch, fail_at):
    await setup(storage, {"test": BRIEF})
    calls = []
    with TestClient(make(storage, provider(calls))) as c:
        post(c, "MISS")
        store = c.app.routes[-1].app.cache.stores["memory"]
        read = store.read
        reads = 0

        async def fail_on_recheck(key):
            nonlocal reads
            reads += 1
            if reads >= fail_at:
                raise OSError("private store failure")
            return await read(key)

        with monkeypatch.context() as patch:
            patch.setattr(store, "read", fail_on_recheck)
            response = c.post(CHAT, headers=TRACE, json=DATA)
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "cache_fill_invalidated"
            assert "private" not in response.text
            assert len(calls) == 1
            async with AsyncSession(storage) as session:
                token = (await session.exec(select(db.ApiToken))).one()
                assert token.activity["requests"] == 1
                assert len((await session.exec(select(db.RequestLog))).all()) == 1
                assert not (
                    await session.exec(
                        select(db.AdmissionLease).where(db.AdmissionLease.expires > 0)
                    )
                ).all()
            post(c, "BYPASS")
        post(c, "HIT")
        assert len(calls) == 2


async def test_response_cache_cold_warm(storage):
    """Display timing without assuming a wall-clock threshold on shared CI."""
    from statistics import median
    from time import perf_counter

    await setup(storage, {"test": BRIEF})
    calls = []
    upstream = provider(calls)

    async def answer(request):
        if request.method == "POST":
            await asyncio.sleep(0.05)
        return upstream(request)

    cold, warm = [], []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, answer)),
        base_url="http://gateway",
    ) as c:
        for i in range(5):
            data = {**DATA, "messages": [{"role": "user", "content": f"Page {i}"}]}
            for sample, status in ((cold, "MISS"), (warm, "HIT")):
                start = perf_counter()
                result = await c.post(CHAT, headers=AUTH, json=data)
                sample.append((perf_counter() - start) * 1000)
                assert result.headers[STATUS] == status
                assert len(calls) == i + 1
            assert result.json()["usage"] == ZERO
    print(
        f"Mock provider with 50 ms delay. Cold median {median(cold):.1f} ms "
        f"({len(calls)} calls), warm median {median(warm):.1f} ms (0 calls)."
    )


@pytest.mark.parametrize("nested", [False, True])
async def test_response_cache_skips_performance_fallback(storage, monkeypatch, nested):
    from inference import routing

    performance = {
        "targets": [A, {"connection": "b", "model": "n"}],
        "strategy": "fastest",
        "fallback_model": "m",
    }
    aliases = (
        {"test": {**ROOT, "strategy": "balanced", "cache": ON}, "workers": performance}
        if nested
        else {"test": {**performance, "cache": ON}}
    )
    await setup(storage, aliases)
    calls = []
    original = routing.Snapshots.get
    recovered = False

    async def snapshots(self, meter, names, quotas, **kwargs):
        facts = await original(self, meter, names, quotas, **kwargs)
        if recovered and "b" in names:
            facts["b"] = {
                **facts.get("b", {}),
                "insights": {
                    "n": {"windows": {"24h": {"duration_ms": 50, "success_pct": 100}}}
                },
            }
        return facts

    monkeypatch.setattr(routing.Snapshots, "get", snapshots)
    with TestClient(make(storage, recorder(calls))) as client:
        cold = client.post(CHAT, headers=TRACE, json=DATA)
        assert cold.status_code == 200, cold.text
        assert calls == [("a", "m")], cold.text
        recovered = True
        recovered_call = client.post(CHAT, headers=TRACE, json=DATA)
        assert recovered_call.status_code == 200, recovered_call.text
        assert calls == [("a", "m"), ("b", "n")]
        assert cold.headers[STATUS] == "BYPASS"
        assert cold.json()["routing"]["cache"]["reason"] == "fallback_or_retry"
        assert recovered_call.headers[STATUS] == "MISS"
        post(client, "HIT")
        assert len(calls) == 2


async def test_response_cache_text_only_parts_preserve_input_identity(storage):
    await setup(storage, {"test": BRIEF})
    calls = []

    def parts(text):
        return {
            **DATA,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Summarize this"},
                        {"type": "text", "text": text},
                    ],
                }
            ],
        }

    with TestClient(make(storage, provider(calls))) as c:
        original = parts("First page")
        first = post(c, "MISS", data=original)
        assert (
            post(c, "HIT", data=original).json()["input_messages"]
            == first.json()["input_messages"]
        )
        post(c, "MISS", data=parts("Another page"))
        joined = {
            **DATA,
            "messages": [{"role": "user", "content": "Summarize this\n\nFirst page"}],
        }
        post(c, "MISS", data=joined)
        assert len(calls) == 3
        attached = parts("First page")
        attached["messages"][0]["content"].append(
            {
                "type": "file",
                "file": {"filename": "sample.txt", "file_data": "cGFnZQ=="},
            }
        )
        for _ in range(2):
            post(c, "BYPASS", data=attached)
        assert len(calls) == 5


async def test_response_cache_unchanged_account_save_preserves_entries(storage):
    from test_cache_admin import ACCOUNT
    from test_playground import SEND, signed_in, submission

    with signed_in(storage) as (client, token):
        enable_workspace(client)
        first = client.post(SEND, json=submission(token))
        assert first.headers[STATUS] == "MISS"
        state = client.get(ACCOUNT).json()
        saved = client.put(
            ACCOUNT, json={"defaults": state["defaults"], "revision": state["revision"]}
        )
        assert saved.is_success, saved.text
        again = submission(
            token,
            chat_id=first.headers["x-playground-chat"],
            head=first.headers["x-playground-turn"],
        )
        assert client.post(SEND, json=again).headers[STATUS] == "HIT"
        assert saved.json()["revision"] == state["revision"]

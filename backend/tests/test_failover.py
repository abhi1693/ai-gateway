"""Exercise provider outages through the real router with offline transports."""

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference import circuits, failover
from inference.service import Router
from observability import analytics, monitoring
from observability.aggregates import Aggregate
from protocols import grok_responses
from protocols.chat_output import events
from storage import database as db
from storage import job_store
from test_alias_execution import AUTH, CHAT, DATA, SCHEMA, TRACE, VALID, make, provider
from test_aliases import ROOT, A, B, recorder, setup

ROUTE = {"strategy": "failover", "targets": [A, B]}
SESSION = {"X-AI-Session": "private-session-id"}
DIRECT = {**DATA, "model": "a/m"}


async def configure(storage, breaker):
    async with db.AsyncSession(storage) as s, s.begin():
        ws = await s.get(db.Workspace, "local")
        ws.config = {
            **ws.config,
            "features": {"a": {"circuit_breaker": breaker}},
        }
        db.configuration(ws)


@pytest.mark.parametrize(
    "body,status,reason",
    [
        (
            {"error": {"status": "403", "code": "rate_limit_error"}, "status": 503},
            403,
            "forbidden",
        ),
        ({"error": "invalid_api_key", "status_code": 503}, 503, "authentication"),
        ({"error": {"message": "content_filter", "status": 429}}, 429, "rejected"),
        ({"error": {"code": "model_not_found"}}, 400, "model_unavailable"),
        ({"type": "rate_limit_exceeded"}, 429, "rate_limit"),
        ({"error": {"code": [], "type": "invalid_request_error"}}, 400, "rejected"),
        ({"error": {"code": "authentication_error"}}, 401, "authentication"),
        ({"error": None}, 502, "server_error"),
    ],
)
def test_in_band_failure_precedence(body, status, reason):
    from types import SimpleNamespace

    meter = SimpleNamespace(observation=SimpleNamespace())
    failover.in_band(meter, body)
    assert meter.observation.status == status
    assert meter.observation.failure == failover.classify(status, body) == reason


@pytest.mark.parametrize(
    "choice",
    [
        {"message": {"content": "answer"}},
        {"message": {"refusal": "declined"}},
        {"message": {"images": ["image"]}},
        {"message": {"audio": {"data": "audio"}}},
        {"message": {"videos": ["video"]}},
        {"message": {"tool_calls": [{"id": "call"}]}},
        {"message": {"function_call": {"name": "lookup"}}},
        {"message": {}, "finish_reason": "length"},
        {"message": {}, "finish_reason": "content_filter"},
        {"message": {"content": []}},
        {},
    ],
)
def test_one_nonempty_or_invalid_choice_prevents_empty_response_retry(choice):
    blank = {"message": {"content": "  "}, "finish_reason": "stop"}
    assert not failover.empty({"choices": [blank, choice]})


@pytest.mark.parametrize(
    "cause,options,expected",
    [
        ("connection_error", {}, True),
        ("connection_error", {"retry_on": []}, False),
        ("server_error", {}, False),
        ("timeout", {"retry_ambiguous": True}, False),
        ("rate_limit", {"retry_rate_limits": True}, True),
    ],
)
def test_media_retry_policy(cause, options, expected):
    from types import SimpleNamespace

    from config.settings import Alias

    alias = Alias(**ROUTE, **options)
    meter = SimpleNamespace(
        observation=SimpleNamespace(dispatched=1, failure=cause),
        run=SimpleNamespace(batch=False),
        operation="video",
        sent=False,
        stats={},
    )
    assert failover.retry(alias, meter, "upstream_error", 0) is expected
    meter.run = None
    assert not failover.retry(alias, meter, "upstream_error", 0)


async def test_provider_failure_preserves_validation_attempts(storage):
    route = {
        **ROUTE,
        "targets": [A, B, {"connection": "a", "model": "n"}],
        "max_attempts": 2,
        "output_schema": SCHEMA,
    }
    await setup(storage, {"test": route})
    calls = []
    outage = httpx.Response(503, json={"error": {"message": "unavailable"}})
    with TestClient(make(storage, recorder(calls, outage, "{}", VALID))) as client:
        response = client.post(CHAT, headers=TRACE, json=DATA)
        assert response.is_success, response.text
        attempts = response.json()["routing"]["attempts"]
        assert attempts[0]["retry_reason"] == "server_error"
        assert [a["validation"] for a in attempts[1:]] == ["schema_mismatch", "passed"]
        assert calls == [("a", "m"), ("b", "m"), ("a", "n")]


@pytest.mark.parametrize(
    "status,message,reason",
    [
        (500, "unknown", "server_error"),
        (502, "bad gateway", "server_error"),
        (504, "gateway timeout", "server_error"),
        (522, "no connection", "server_error"),
        (524, "timeout", "server_error"),
        (404, "The model 'm' was not found", "model_unavailable"),
        (400, "Model unavailable", "model_unavailable"),
        (400, "Unsupported model", "model_unavailable"),
        (400, "Unsupported model parameter", None),
        (400, "Upstream request failed", "upstream_failure"),
        (424, "Upstream timeout", "upstream_failure"),
        (410, "Model m retired", "model_unavailable"),
        (503, "Authentication failed", None),
        (400, "Invalid input", None),
        (401, "Upstream request failed", None),
        (403, "Model unavailable", None),
        (404, "Unknown endpoint", None),
        (422, "Missing parameter", None),
        (500, "Content policy violation", None),
        (408, "Too slow", None),
    ],
)
async def test_provider_failures(storage, status, message, reason):
    await setup(storage, {"test": ROUTE})
    calls = []
    error = httpx.Response(
        status, json={"error": {"message": message + " private-string"}}
    )
    with TestClient(make(storage, recorder(calls, error, "ok")), headers=TRACE) as c:
        response = c.post(CHAT, json=DATA)
        assert response.is_success is bool(reason), response.text
        assert "private-string" not in response.text
        assert calls == ([("a", "m"), ("b", "m")] if reason else [("a", "m")])
        if reason:
            trace = response.json()["routing"]
            assert trace["attempts"][0]["retry_reason"] == reason
            assert trace["attempts"][0]["provider_status"] == status
            assert trace["retries"] == 1
            assert trace["outcome"] == "completed"
        if status in (401, 403):
            async with db.AsyncSession(storage) as s:
                owner = await s.get(db.Workspace, "local")
                state = (await circuits.describe(s, "local", owner.revision))["a"][0]
                assert state["reason"] == (
                    "authentication" if status == 401 else "forbidden"
                )
                assert state["retry_at"] is None
                assert state["failures"] == 0


@pytest.mark.parametrize(
    "case,options,recover",
    [
        ("refused", {}, True),
        ("connect_timeout", {}, True),
        ("timeout", {}, False),
        ("timeout", {"retry_ambiguous": True}, True),
        ("timeout", {"retry_ambiguous": True, "failover_enabled": False}, False),
        ("refused", {"retry_on": ["server_error"]}, False),
        ("empty", {}, True),
        ("missing", {}, True),
        ("no_content_type", {}, True),
        ("blank", {}, True),
        ("refusal", {}, False),
    ],
)
async def test_transport_policy(storage, case, options, recover):
    await setup(storage, {"test": {**ROUTE, **options}})
    calls = []

    def send(req):
        if req.method == "GET":
            return provider([])(req)
        calls.append(req.url.host[0])
        if calls == ["a"]:
            if case == "refused":
                raise httpx.ConnectError("refused")
            if case == "connect_timeout":
                raise httpx.ConnectTimeout("connect")
            if case == "timeout":
                raise httpx.ReadTimeout("reading")
            if case == "empty":
                return httpx.Response(200, json={"choices": []})
            if case == "no_content_type":
                return httpx.Response(200)
            if case == "missing":
                return httpx.Response(200, headers={"Content-Type": "application/json"})
            if case == "refusal":
                return httpx.Response(
                    200, json={"choices": [{"message": {"refusal": "declined"}}]}
                )
            return provider([], "   ")(req)
        return provider([])(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        result = client.post(CHAT, json=DATA)
        assert calls == (["a", "b"] if recover else ["a"])
        assert result.is_success is (recover or case == "refusal"), result.text


def frames(*events):
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text="".join(
            "data: " + (json.dumps(e) if isinstance(e, dict) else e) + "\n\n"
            for e in events
        ),
    )


@pytest.mark.parametrize("ending", ["complete", "unfinished", "late"])
async def test_interleaved_stream_choices(ending):
    def chunk(index, text, finish=None):
        return {
            "choices": [
                {"index": index, "delta": {"content": text}, "finish_reason": finish}
            ]
        }

    start = chunk(0, "first")
    start.update(id="shared", model="provider")
    parts = [start, chunk(1, "second", "stop")]
    if ending == "late":
        parts.append(chunk(1, "unexpected"))
    if ending != "unfinished":
        parts.append(chunk(0, "last", "stop"))
    response = frames(*parts, "[DONE]")
    output = [frame async for frame in events(response, "provider", alias="test")]
    chunks = [json.loads(frame[6:]) for frame in output[:-1]]
    assert all(item["id"] == "shared" and item["model"] == "test" for item in chunks)
    assert [item["choices"][0]["index"] for item in chunks] == (
        [0, 1, 0] if ending == "complete" else [0, 1]
    )
    if ending == "complete":
        assert output[-1].strip() == "data: [DONE]"
    else:
        assert json.loads(output[-1][6:])["error"]["code"] == "upstream_error"


@pytest.mark.parametrize(
    "case,recover",
    [
        ("empty", True),
        ("error", True),
        ("rate", True),
        ("role", True),
        ("done", True),
        ("whitespace", True),
        ("no_choices", True),
        ("json_error", True),
        ("plain_error", True),
        ("preamble_limit", False),
        ("partial", False),
        ("auth", False),
    ],
)
async def test_stream_boundary(storage, case, recover):
    await setup(storage, {"test": ROUTE})
    role = {"choices": [{"delta": {"role": "assistant"}}]}
    error = {
        "error": {
            "status": 401 if case == "auth" else 429 if case == "rate" else 503,
            "message": "private-string",
        }
    }
    part = {"choices": [{"delta": {"content": "Partial"}}]}
    final = {"choices": [{"delta": {"content": "Recovered"}, "finish_reason": "stop"}]}
    primary = frames(
        *{
            "empty": [],
            "error": [error],
            "auth": [error],
            "rate": [error],
            "role": [role, error],
            "done": [role, "[DONE]"],
            "no_choices": [{"choices": []}],
            "whitespace": [
                {"choices": [{"delta": {"content": "  "}, "finish_reason": "stop"}]},
                "[DONE]",
            ],
            "preamble_limit": [role] * 32,
            "json_error": [],
            "plain_error": [],
            "partial": [role, part, error],
        }[case]
    )
    if case == "json_error":
        primary = httpx.Response(200, json=error)
    if case == "plain_error":
        primary = httpx.Response(400, text="Upstream request failed private-string")
    calls = []
    with TestClient(
        make(storage, recorder(calls, primary, frames(role, final, "[DONE]"))),
        headers=AUTH,
    ) as c:
        r = c.post(CHAT, json={**DATA, "stream": True})
        assert "private-string" not in r.text
        assert calls == ([("a", "m"), ("b", "m")] if recover else [("a", "m")])
        if recover:
            assert r.status_code == 200
            assert r.text.count("Recovered") == r.text.count("[DONE]") == 1
            assert r.text.count('"assistant"') == 1
            assert "upstream_error" not in r.text
        elif case == "partial":
            assert r.status_code == 200
            assert "Partial" in r.text
            assert "upstream_error" in r.text
            assert "[DONE]" not in r.text
        else:
            assert r.status_code == 502
        trace = c.get("/v1/traces").json()["data"][0]
        assert trace["outcome"] == ("completed" if recover else "failed")


@pytest.mark.parametrize(
    "opt_in,partial", [(False, False), (True, False), (True, True)]
)
async def test_stream_timeout_before_or_after_output(storage, opt_in, partial):
    await setup(storage, {"test": {**ROUTE, "retry_ambiguous": opt_in}})
    closed = []

    class Interrupt(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
            if partial:
                yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
            raise httpx.ReadTimeout("private-string")

        async def aclose(self):
            closed.append(True)

    primary = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Interrupt()
    )
    backup = frames(
        {"choices": [{"delta": {"content": "fallback"}, "finish_reason": "stop"}]},
        "[DONE]",
    )
    calls = []
    with TestClient(make(storage, recorder(calls, primary, backup)), headers=AUTH) as c:
        response = c.post(CHAT, json={**DATA, "stream": True}, headers=SESSION)
        recovered = opt_in and not partial
        assert "private-string" not in response.text
        assert closed
        assert len(calls) == 1 + int(recovered)
        assert ("fallback" in response.text) == recovered
        if partial:
            assert "first" in response.text
            assert "[DONE]" not in response.text
        async with db.AsyncSession(storage) as s:
            assert len((await s.exec(db.select(db.SessionPin))).all()) == int(recovered)


async def test_nested_conditions_and_attempt_limits(storage):
    targets = [
        A,
        B,
        {"connection": "b", "model": "n"},
        {"connection": "a", "model": "n"},
    ]
    child = {**ROUTE, "targets": targets, "published": False}
    await setup(
        storage,
        {
            "test": ROOT,
            "workers": child,
            "limited": {**ROOT, "failover_attempts": 2},
            "disabled": {**ROOT, "failover_enabled": False},
            "filtered": {**ROOT, "retry_on": ["empty_response"]},
            "primary": {**ROUTE, "require_primary": True},
        },
    )
    await configure(storage, {"enabled": False})
    calls = []

    def respond(req):
        if req.method == "POST":
            calls.append((req.url.host[0], json.loads(req.content)["model"]))
            return httpx.Response(503)
        return provider([])(req)

    with TestClient(make(storage, respond), headers=TRACE) as c:
        for model, limit in [
            ("test", 3),
            ("limited", 2),
            ("disabled", 1),
            ("filtered", 1),
            ("primary", 1),
        ]:
            calls.clear()
            r = c.post(CHAT, json={**DATA, "model": model})
            assert r.status_code == 502, r.text
            assert calls == [("a", "m"), ("b", "m"), ("b", "n")][:limit]
        calls.clear()
        r = c.post(CHAT, json={**DATA, "max_calls": 1})
        assert r.status_code == 502
        assert calls == [("a", "m")]


async def test_session_affinity_between_replicas(storage):
    await setup(
        storage,
        {"test": ROUTE, "other": ROUTE, "optout": {**ROUTE, "session_affinity": False}},
    )
    async with db.AsyncSession(storage) as s, s.begin():
        credential = (await s.exec(db.select(db.ApiToken))).one()
        s.add(
            db.ApiToken(
                owner=credential.owner,
                issued_to=credential.issued_to,
                project=credential.project,
                digest=db.digest("air_other"),
                id="other",
                label="other",
                policy=credential.policy,
            )
        )
    calls = []
    fail = True

    def send(req):
        assert "x-ai-session" not in req.headers
        if req.method == "POST":
            calls.append(req.url.host[0])
            if fail and calls[-1] == "a":
                return httpx.Response(503)
        return provider([])(req)

    with (
        TestClient(make(storage, send), headers=TRACE) as first,
        TestClient(make(storage, send), headers=TRACE) as second,
    ):
        r = first.post(CHAT, json=DATA, headers=SESSION)
        assert r.is_success, r.text
        assert calls == ["a", "b"], r.text
        assert "private-session-id" not in r.text
        fail = False
        r = second.post(CHAT, json=DATA, headers=SESSION)
        assert calls == ["a", "b", "b"]
        assert r.json()["routing"]["attempts"][0]["session_affinity"]
        for opts, headers in [
            ({}, {}),
            ({}, {"X-AI-Session": "another"}),
            ({}, {**SESSION, "Authorization": "Bearer air_other"}),
            ({"model": "other"}, SESSION),
        ]:
            assert second.post(CHAT, json={**DATA, **opts}, headers=headers).is_success
            assert calls[-1] == "a"
        async with db.AsyncSession(storage) as s, s.begin():
            pin = (await s.exec(db.select(db.SessionPin))).one()
            assert "private-session-id" not in str(pin)
            pin.expires = time.time() - 1
        assert second.post(CHAT, json=DATA, headers=SESSION).is_success
        assert calls[-1] == "a"
        fail = True
        assert first.post(
            CHAT, json={**DATA, "model": "optout"}, headers=SESSION
        ).is_success
        fail = False
        assert second.post(
            CHAT, json={**DATA, "model": "optout"}, headers=SESSION
        ).is_success
        assert calls[-1] == "a"
        assert (
            second.post(
                CHAT, json=DATA, headers={"X-AI-Session": "x" * 129}
            ).status_code
            == 400
        )
        assert (
            second.post(
                CHAT, json=DATA, headers=[("X-AI-Session", "a"), ("X-AI-Session", "b")]
            ).status_code
            == 400
        )


async def test_job_continuation_keeps_fallback_and_context(storage):
    await setup(storage, {"test": ROUTE})
    calls = []
    bodies = []

    def send(req):
        if req.method == "POST":
            calls.append(req.url.host[0])
            bodies.append(json.loads(req.content)["messages"])
            if len(calls) == 1:
                return httpx.Response(503)
        return provider([], "answer")(req)

    router = Router(storage, transport=httpx.MockTransport(send))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as c:
        job = await c.post("/v1/jobs", json=DATA)
        assert job.status_code == 202, job.text
        assert (
            await router.jobs.execute(await job_store.claim(storage, batch=False))
            == "succeeded"
        )
        next_job = await c.post(
            f"/v1/jobs/{job.json()['id']}/continue", json={"content": "continue"}
        )
        assert next_job.status_code == 202, next_job.text
        assert (
            await router.jobs.execute(await job_store.claim(storage, batch=False))
            == "succeeded"
        )
        assert calls == ["a", "b", "b"]
        assert bodies[0] == bodies[1]
        assert [m["content"] for m in bodies[2]] == ["hi", "answer", "continue"]


@pytest.mark.parametrize("changed", [False, True])
async def test_settlement_respects_workspace_revision(storage, changed):
    await setup(storage, {"test": ROUTE})
    await configure(storage, {"failure_threshold": 1})

    async def send(req):
        if req.method != "POST":
            return provider([])(req)
        if changed:
            async with db.AsyncSession(storage) as s, s.begin():
                workspace = await s.get(db.Workspace, "local")
                workspace.revision += 1
        return httpx.Response(503)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, send)),
        base_url="http://test",
        headers=TRACE,
    ) as client:
        result = await client.post(CHAT, json=DIRECT)
        assert result.status_code == 502, result.text

    async with db.AsyncSession(storage) as s:
        circuit = await s.get(db.ProviderCircuit, ("local", "a", "m"))
        usage = await s.get(db.ConnectionUsage, ("local", "a"))
        if changed:
            assert circuit is None
            assert usage is None
        else:
            assert circuit.openings == 1
            assert usage.activity["day"]["requests"] == 1
        lease = await s.get(db.AdmissionLease, result.headers["x-ai-trace-id"])
        assert lease.expires == 0


@pytest.mark.parametrize("probes", [1, 2])
async def test_shared_circuit_and_recovery(storage, probes):
    await setup(storage, {"test": ROUTE})
    await configure(
        storage,
        {
            "failure_threshold": 1,
            "cooldown_seconds": 10,
            "max_cooldown_seconds": 15,
            "recovery_probes": probes,
        },
    )
    calls = []
    fail = True
    started, release = asyncio.Event(), asyncio.Event()

    async def send(req):
        if req.method == "POST":
            calls.append((req.url.host[0], json.loads(req.content)["model"]))
            if calls[-1] == ("a", "m"):
                if fail:
                    return httpx.Response(503)
                started.set()
                await release.wait()
        return provider([])(req)

    def client():
        router = Router(storage, transport=httpx.MockTransport(send))
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=router),
            base_url="http://test",
            headers=TRACE,
        )

    async def expire(openings):
        async with db.AsyncSession(storage) as s, s.begin():
            state = await s.get(db.ProviderCircuit, ("local", "a", "m"))
            assert state.openings == openings
            assert state.retry_at - state.updated == (10 if openings == 1 else 15)
            state.retry_at = time.time() - 1
            state.probes = {"crashed": time.time() - 1}

    async with client() as first, client() as second:
        assert (await first.post(CHAT, json=DATA)).is_success
        assert calls == [("a", "m"), ("b", "m")]
        denied = await second.post(CHAT, json=DIRECT)
        assert denied.status_code == 503
        assert int(denied.headers["Retry-After"]) <= 10
        assert (await second.post(CHAT, json={**DIRECT, "model": "a/n"})).is_success
        assert (await second.post(CHAT, json=DATA, headers=SESSION)).is_success
        assert calls == [("a", "m"), ("b", "m"), ("a", "n"), ("b", "m")]
        await expire(1)
        assert (await first.post(CHAT, json=DIRECT)).status_code == 502
        await expire(2)
        fail = False
        pending = []
        try:
            for _ in range(probes):
                started.clear()
                pending.append(asyncio.create_task(first.post(CHAT, json=DIRECT)))
                await asyncio.wait_for(started.wait(), timeout=5)
            denied = await second.post(CHAT, json=DIRECT)
            assert denied.status_code == 503
            assert (await second.post(CHAT, json=DATA)).is_success
            assert calls[-1] == (
                "b",
                "m",
            )
        finally:
            release.set()
            assert all(
                response.is_success for response in await asyncio.gather(*pending)
            )
        assert (await second.post(CHAT, json=DATA)).is_success
        assert calls[-1] == (
            "a",
            "m",
        )
        assert (await second.post(CHAT, json=DATA, headers=SESSION)).is_success
        assert calls[-1] == ("b", "m")


def test_detached_probe_cannot_change_open_circuit():
    from types import SimpleNamespace

    row = SimpleNamespace(revision=1, retry_at=100, probes={"trace": 200})
    meter = SimpleNamespace(revision=1, probe=row, run=None)
    assert not circuits._accept_observation(meter, row)
    assert row.probes == {"trace": 200}


async def test_late_success_cannot_close_newly_opened_circuit(storage):
    await setup(storage, {"test": ROUTE})
    await configure(storage, {"failure_threshold": 1})
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def send(req):
        if req.method == "POST":
            calls.append(req.url.host)
            if started.is_set():
                return httpx.Response(503)
            started.set()
            await release.wait()
        return provider([])(req)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, send)),
        base_url="http://test",
        headers=AUTH,
    ) as client:
        earlier = asyncio.create_task(client.post(CHAT, json=DIRECT))
        try:
            await asyncio.wait_for(started.wait(), 5)
            assert (await client.post(CHAT, json=DIRECT)).status_code == 502
        finally:
            release.set()
            assert (await earlier).is_success
        blocked = await client.post(CHAT, json=DIRECT)
        assert blocked.status_code == 503
        assert int(blocked.headers["retry-after"]) > 0
        assert calls == ["a.example", "a.example"]


async def test_connection_scope_and_slow_calls(storage):
    await setup(storage, {"test": ROUTE})
    await configure(
        storage, {"scope": "connection", "slow_call_ms": 100, "failure_threshold": 1}
    )
    calls = []

    async def send(req):
        if req.method == "POST":
            calls.append(req.url.host[0])
            if req.url.host == "a.example":
                await asyncio.sleep(0.15)
        return provider([])(req)

    with TestClient(make(storage, send), headers=AUTH) as c:
        assert c.post(CHAT, json=DATA).is_success
        assert calls == ["a"]
        assert c.post(CHAT, json={**DIRECT, "model": "a/n"}).status_code == 503
        assert c.post(CHAT, json=DATA).is_success
        assert calls == ["a", "b"]
    async with db.AsyncSession(storage) as s:
        state = await s.get(db.ProviderCircuit, ("local", "a", ""))
        assert state.reason == "slow_call"


async def test_failover_analytics(storage):
    await setup(storage, {"test": ROUTE})
    calls = []
    error = httpx.Response(503, json={"error": {"message": "private-string"}})
    with TestClient(make(storage, recorder(calls, error, "ok")), headers=TRACE) as c:
        result = c.post(CHAT, json=DATA, headers=SESSION).json()["routing"]
        assert c.post(CHAT, json=DATA, headers=SESSION).is_success
    assert calls == [("a", "m"), ("b", "m"), ("b", "m")]
    summary = result["failover"]
    assert summary["primary_failed"]
    assert summary["used_fallback"]
    assert summary["switches"] == 1
    assert summary["reasons"] == ["server_error"]
    assert summary["extra_ms"] >= result["attempts"][0]["latency_ms"]
    assert summary["extra_usd"] is None
    detail = await monitoring.details(storage, "local", result["trace_id"])
    assert "private-string" not in detail.model_dump_json()
    assert detail.job.failover.model_dump() == summary
    assert detail.calls[0].failure == "server_error"
    assert detail.calls[1].fallback
    report = (await analytics.report(storage, "local", "test", 7)).metrics.failover
    assert report.requests == report.fallback_requests == 2
    assert report.primary_calls == report.primary_failures == report.session_hits == 1
    assert report.switched == report.recovered == report.unknown_costs == 1
    assert report.extra_usd is None
    assert report.reasons == {"server_error": 1}
    # A later delivery interruption is not a successful recovery.
    window = Aggregate()
    window.add(result, delivery={"outcome": "interrupted"})
    combined = Aggregate()
    combined.merge(window.dump())
    assert combined.totals().failover.recovered == 0


@pytest.mark.parametrize("status", [429, 404, 503])
async def test_bound_retry_usage(storage, status):
    await setup(storage, {"test": {**ROUTE, "max_total_tokens": 20}}, Policy(budget=50))
    calls = []
    error = httpx.Response(status, json={"error": {"code": "model_not_found"}})
    with TestClient(make(storage, recorder(calls, error, "ok")), headers=TRACE) as c:
        result = c.post(CHAT, json=DATA)
        if status == 503:
            assert result.status_code == 502
            assert len(calls) == 1
        else:
            assert result.is_success, result.text
            assert len(calls) == 2, result.text
            assert result.json()["routing"]["total_tokens"] == 10


async def test_failed_pin_can_return_to_primary(storage):
    await setup(storage, {"test": ROUTE})
    calls = []

    def upstream(req):
        if req.method == "POST":
            calls.append(req.url.host[0])
            if len(calls) in (1, 3):
                return httpx.Response(503)
        return provider([])(req)

    with TestClient(make(storage, upstream), headers=TRACE) as c:
        for _ in range(3):
            assert c.post(CHAT, json=DATA, headers=SESSION).is_success
    assert calls == ["a", "b", "b", "a", "a"]
    async with db.AsyncSession(storage) as s:
        assert not (await s.exec(db.select(db.SessionPin))).all()


@pytest.mark.parametrize(
    "case",
    [
        "empty",
        "failed",
        "denied",
        "partial",
        "refusal",
        "refusal_then_error",
        "invalid",
    ],
)
async def test_responses_stream_failover(storage, monkeypatch, case):
    monkeypatch.setenv("API_SEARCH_PROVIDER", "provider")
    model = "gpt-6.3-astra"
    await setup(
        storage,
        {
            "test": {
                "strategy": "failover",
                "web_search": "enable",
                "targets": [
                    {"connection": name, "model": model} for name in ("a", "b")
                ],
            }
        },
    )
    async with db.AsyncSession(storage) as s, s.begin():
        ws = await s.get(db.Workspace, "local")
        ws.config = {
            **ws.config,
            "providers": {
                name: {"provider_id": "openai", "base_url": "https://api.openai.com/v1"}
                for name in ("a", "b")
            },
        }
    calls = []
    error = {
        "type": "response.failed",
        "response": {
            "error": {
                "code": "permission_denied" if case == "denied" else "server_error",
                "message": "private-string",
            }
        },
    }
    part = {"type": "response.output_text.delta", "delta": "Partial"}

    def done(*parts):
        return {
            "type": "response.completed",
            "response": {
                "model": model,
                "status": "completed",
                "output": (
                    [{"type": "message", "content": list(parts)}] if parts else []
                ),
            },
        }

    def upstream(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": model}]})
        assert req.url.path == "/v1/responses"
        calls.append(json.loads(req.content))
        if len(calls) > 1:
            return frames(done({"type": "output_text", "text": "Recovered"}))
        return frames(
            *{
                "empty": [done()],
                "failed": [error],
                "denied": [error],
                "partial": [part, error],
                "refusal": [done({"type": "refusal", "refusal": "declined"})],
                "refusal_then_error": [
                    {"type": "response.refusal.delta", "delta": "declined"},
                    error,
                ],
                "invalid": ["invalid"],
            }[case]
        )

    with TestClient(make(storage, upstream), headers=AUTH) as c:
        r = c.post(CHAT, json={**DATA, "stream": True})
        assert "private-string" not in r.text
        if case in ("empty", "failed"):
            assert len(calls) == 2, r.text
            assert calls[0] == calls[1], r.text
            assert "Recovered" in r.text
            assert "[DONE]" in r.text
        else:
            assert len(calls) == 1, r.text
            assert "Recovered" not in r.text, r.text
            if case == "partial":
                assert "Partial" in r.text
                assert "[DONE]" not in r.text
            elif case == "refusal":
                assert "declined" in r.text
                assert "[DONE]" in r.text
            else:
                assert r.status_code == 502, r.text


async def test_stream_metadata_and_missing_final_newline(storage):
    await setup(storage, {"test": ROUTE})
    partial_error = httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text='data: {"error":{"status":401}}',
    )
    answer = frames(
        {"choices": []},
        {"choices": [{"delta": {"content": "Primary"}, "finish_reason": "stop"}]},
        "[DONE]",
    )
    calls = []
    with TestClient(
        make(storage, recorder(calls, answer, partial_error)), headers=AUTH
    ) as c:
        first = c.post(CHAT, json={**DATA, "stream": True})
        assert first.is_success
        assert "Primary" in first.text
        assert "[DONE]" in first.text
        denied = c.post(CHAT, json={**DATA, "stream": True})
        assert denied.status_code == 502
        assert calls == [("a", "m"), ("a", "m")]


async def test_unmetered_stream_still_rejects_a_terminal_provider_error():
    events_data = [
        {"type": "response.output_text.delta", "delta": "partial"},
        {"type": "response.failed", "response": {"error": {"code": "invalid_api_key"}}},
    ]
    upstream = httpx.Response(
        200, content="".join(f"data: {json.dumps(item)}\n\n" for item in events_data)
    )
    chunks = grok_responses.events(upstream, "m", None)
    assert await anext(chunks) == "partial"
    with pytest.raises(ValueError):
        await anext(chunks)

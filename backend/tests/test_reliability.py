"""End-to-end reliability contracts through the real router and a private database."""

import asyncio
from threading import Event

import database as db
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlmodel import Session
from test_route_execution import (
    AUTH,
    CHAT,
    DATA,
    PREVIEW,
    SCHEMA,
    TRACE,
    VALID,
    make,
    provider,
    seed,
    update_route,
)
from token_policy import Meter, Policy, describe

SINGLE = {**DATA, "model": "provider/a/m"}
TRACES = "/v1/traces"


def activity(storage):
    with Session(storage) as session:
        return describe(session.get(db.ApiToken, db.digest("air_test")))


@pytest.mark.parametrize("change", ["identity", "registration", "issuer"])
def test_admission_rechecks_identity_after_discovery(storage, change):
    seed(storage, Policy())
    calls = []
    send = provider(calls)

    def changed(request):
        if request.method == "GET":
            with Session(storage) as s, s.begin():
                owner = s.get(db.Workspace, "local")
                if change == "registration":
                    owner.registered_at = None
                elif change == "identity":
                    owner.identity = "different-owner"
                else:
                    s.get(db.ApiToken, db.digest("air_test")).issued_to = "another"
        return send(request)

    with TestClient(make(storage, changed)) as c:
        res = c.post(CHAT, json=SINGLE, headers=AUTH)
        assert (
            res.status_code == 401 and res.json()["error"]["code"] == "invalid_api_key"
        )
        assert not calls
        assert activity(storage)["requests"] == 0


def test_admission_db_failure_never_reaches_provider(storage, monkeypatch):
    seed(storage, Policy())

    def fail(self):
        raise OperationalError(
            "sensitive internal statement", None, Exception("secret")
        )

    monkeypatch.setattr(Meter, "begin", fail)
    calls = []
    with TestClient(make(storage, provider(calls)), raise_server_exceptions=False) as c:
        result = c.post(CHAT, json=SINGLE, headers=AUTH)
        assert result.status_code == 503 and "secret" not in result.text
        assert result.json()["error"]["code"] == "configuration_unavailable"
        assert result.headers["x-should-retry"] == "false"
        assert not calls


async def test_cancellation_waits_for_meter_settlement(storage, monkeypatch):
    seed(storage, Policy(budget=100))
    entered, release = Event(), Event()
    finish = Meter.finish

    def delayed(self):
        entered.set()
        assert release.wait(5)
        finish(self)

    monkeypatch.setattr(Meter, "finish", delayed)
    app = make(storage, provider([]))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=AUTH
    ) as c:
        pending = asyncio.create_task(c.post(CHAT, json=DATA))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            pending.cancel()
            await asyncio.wait({pending}, timeout=0.1)
            assert not pending.done()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await pending
        report = (await c.get(TRACES)).json()["data"][0]
        assert report["outcome"] == "cancelled" and report["status"] == 499
        assert report["total_tokens"] == 10
        assert not activity(storage)["pending"]
        with Session(storage) as s:
            assert s.get(db.AdmissionLease, report["trace_id"]).expires == 0


def test_duplicate_is_identified_before_token_allowances_across_restart(storage):
    seed(storage, Policy(rpm=1, budget=10))
    calls = []
    headers = {**AUTH, "Idempotency-Key": "logical-operation"}
    with TestClient(make(storage, provider(calls)), headers=headers) as c:
        assert c.post(CHAT, json=DATA).is_success
    with TestClient(make(storage, provider(calls)), headers=headers) as c:
        duplicate = c.post(CHAT, json=DATA)
        assert (
            duplicate.status_code == 409
            and duplicate.json()["error"]["code"] == "duplicate_request"
        )
        assert duplicate.headers["x-should-retry"] == "false"
    assert len(calls) == 1 and activity(storage)["used"] == 10


def test_idempotency_and_history_are_private_across_workspaces(storage):
    # Same connection, token label and key string from two independent owners.
    seed(storage, Policy(rpm=1, budget=10))
    import copy

    with Session(storage) as s, s.begin():
        sample = s.get(db.Workspace, "local")
        raw = copy.deepcopy(sample.config)
        for provider_id in ("a", "b"):
            raw["providers"][provider_id]["base_url"] = (
                f"https://{provider_id}.other.example/v1"
            )
        s.add(
            db.Workspace(id="other", identity="other-user", registered_at=1, config=raw)
        )
        s.flush()
        s.add(
            db.ApiToken(
                digest=db.digest("air_other"),
                issued_to="other-user",
                owner="other",
                id="other-key",
                label="test",
                project="app",
                policy=Policy(rpm=1, budget=10).model_dump(),
            )
        )
    hosts = []

    def upstream(request):
        if request.method == "POST":
            hosts.append(request.url.host)
        return provider([])(request)

    with TestClient(make(storage, upstream)) as c:
        traces = []
        for auth in (AUTH, {"Authorization": "Bearer air_other"}):
            result = c.post(
                CHAT, json=SINGLE, headers={**auth, "Idempotency-Key": "same"}
            )
            assert result.status_code == 200
            trace = result.headers["x-ai-trace-id"]
            rows = c.get(TRACES, headers=auth).json()["data"]
            assert [r["trace_id"] for r in rows] == [trace]
            if traces:
                assert (
                    c.post(
                        "/v1/feedback",
                        json={"trace_id": traces[0], "accepted": True},
                        headers=auth,
                    ).status_code
                    == 404
                )
            traces.append(trace)
        assert hosts == ["a.example", "a.other.example"] and traces[0] != traces[1]


@pytest.mark.parametrize("stream", [False, True])
def test_settlement_failure_does_not_acknowledge_success(storage, monkeypatch, stream):
    seed(storage, Policy(budget=100))
    calls = []

    def dropped(self):
        raise OperationalError("sensitive", None, Exception("private"))

    monkeypatch.setattr(Meter, "finish", dropped)
    if stream:
        handler = provider(
            calls,
            httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=b'data: {"choices":[{"delta":{"content":"text"},"finish_reason":"stop"}],"usage":{"total_tokens":10}}\n\ndata: [DONE]\n\n',
            ),
        )
    else:
        handler = provider(calls)
    with TestClient(make(storage, handler), headers=AUTH) as c:
        result = c.post(CHAT, json={**SINGLE, "stream": stream})
        assert "private" not in result.text and "sensitive" not in result.text
        if stream:
            assert (
                "[DONE]" not in result.text
                and "configuration_unavailable" in result.text
            )
        else:
            assert result.status_code == 503
            assert (
                result.headers["x-should-retry"] == "false"
                and "en-us" not in result.text
            )
        row = c.get(TRACES).json()["data"][0]
        assert (
            row["status"] == 503
            and row["outcome"] == "failed"
            and row["total_tokens"] == 10
        )
        assert (
            c.post(CHAT, json=SINGLE).json()["error"]["code"] == "token_budget_pending"
        )
        assert len(calls) == 1


@pytest.mark.parametrize("error", ["duplicate", "unfinished", "refusal", "multiple"])
def test_classifier_rejection_never_spends_on_answer_or_caches_result(storage, error):
    from test_routing import classifier, seed_intent

    seed_intent(storage, Policy(budget=500), False)
    update_route(storage, decision_cache_seconds=60)
    calls = []
    send = classifier(calls).handler

    def provider_response(request):
        response = send(request)
        if request.method == "POST" and request.url.host == "judge.example":
            body = response.json()
            choice = body["choices"][0]
            choice["finish_reason"] = "stop"
            if error == "duplicate":
                part = choice["message"]
                part["content"] = '{"routine":0.4,' + part["content"][1:]
            elif error == "unfinished":
                choice["finish_reason"] = "length"
            elif error == "refusal":
                choice["message"]["refusal"] = "private"
            else:
                body["choices"].append(choice.copy())
            return httpx.Response(200, json=body)
        return response

    with TestClient(make(storage, provider_response), headers=AUTH) as c:
        for _ in range(2):
            r = c.post(CHAT, json={**DATA, "routing_task": "hi"})
            assert (
                r.status_code == 502
                and r.json()["error"]["code"] == "invalid_decision_response"
            )
            assert "private" not in r.text
    assert (
        calls == ["judge.example", "judge.example"] and activity(storage)["used"] == 24
    )


async def test_competing_idempotent_requests_share_one_charge_across_instances(storage):
    seed(storage, Policy(budget=100, rpm=1))
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def upstream(req):
        if req.method == "POST":
            started.set()
            await release.wait()
        return provider(calls)(req)

    def client():
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=make(storage, upstream)),
            base_url="http://test",
            headers={**AUTH, "Idempotency-Key": "one"},
        )

    async with client() as a, client() as b:
        request = asyncio.create_task(a.post(CHAT, json=DATA))
        try:
            await asyncio.wait_for(started.wait(), 3)
            other = await asyncio.wait_for(b.post(CHAT, json=DATA), 3)
            assert (
                other.status_code == 409
                and other.json()["error"]["code"] == "duplicate_request"
            )
        finally:
            release.set()
            assert (await request).is_success
    assert (
        len(calls) == 1
        and activity(storage)["used"] == 10
        and activity(storage)["requests"] == 1
    )


def test_warm_database_statement_and_catalog_budgets(storage):
    from sqlalchemy import event

    seed(storage, Policy())
    update_route(storage, strategy="ordered", models=["m"], output_schema=SCHEMA)
    queries = []
    catalogs = []

    def upstream(req):
        if req.method == "GET":
            catalogs.append(req.url.host)
        return provider([])(req)

    @event.listens_for(storage, "before_cursor_execute")
    def record(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    with TestClient(make(storage, upstream), headers=AUTH) as c:
        for path, body, limit in (
            (PREVIEW, DATA, 2),
            (CHAT, SINGLE, 7),
            (CHAT, DATA, 8),
        ):
            assert c.post(path, json=body).is_success
            queries.clear()
            assert c.post(path, json=body).is_success
            assert 0 < len(queries) <= limit, queries
            assert all(
                "workspace.credentials" not in q and "workspace.config" not in q
                for q in queries
            )
            assert "apitoken.activity" not in queries[0]
    assert sorted(catalogs) == ["a.example", "b.example"]


async def test_simultaneous_settlement_preserves_every_counter(storage):
    seed(storage, Policy())
    calls = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, provider(calls))),
        base_url="http://test",
        headers=AUTH,
    ) as c:
        for _ in range(4):
            results = await asyncio.gather(
                *(c.post(CHAT, json=SINGLE) for _ in range(4))
            )
            assert all(r.status_code == 200 for r in results)
        logs = (await c.get(TRACES)).json()["data"]
        assert len(logs) == len(calls) == 16
        assert (
            sum(row["total_tokens"] for row in logs) == activity(storage)["used"] == 160
        )
        with Session(storage) as s:
            summary = s.get(db.ConnectionUsage, ("local", "a")).activity["day"]
            assert summary["requests"] == 16 and summary["tokens"] == 160
            assert (
                sum(point.requests for point in s.exec(db.select(db.ModelMinute))) == 16
            )
            assert all(
                lease.expires == 0 for lease in s.exec(db.select(db.AdmissionLease))
            )


@pytest.mark.parametrize("revoke", [False, True])
async def test_inflight_revocation_and_rotation_cannot_strand_leases(storage, revoke):
    seed(storage, Policy(budget=100))
    calls = []

    def changed(req):
        if req.method == "POST":
            with Session(storage) as s, s.begin():
                t = s.get(db.ApiToken, db.digest("air_test"))
                if revoke:
                    s.delete(t)
                else:
                    t.digest = db.digest("air_rotated")
        return provider(calls)(req)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, changed)),
        base_url="http://test",
        headers=AUTH,
    ) as c:
        result = await c.post(CHAT, json=SINGLE)
        assert result.status_code == 200 and len(calls) == 1
        assert (await c.post(CHAT, json=SINGLE)).status_code == 401
        with Session(storage) as s:
            trace = result.headers["x-ai-trace-id"]
            assert s.get(db.AdmissionLease, trace).expires == 0
            assert (
                s.get(db.ConnectionUsage, ("local", "a")).activity["day"]["tokens"]
                == 10
            )
            if revoke:
                assert s.get(db.RequestLog, trace) is None
            else:
                token = describe(s.get(db.ApiToken, db.digest("air_rotated")))
                assert token["used"] == 10 and not token["pending"]


@pytest.mark.parametrize(
    "strategy",
    [
        "ordered",
        "strict",
        "balanced",
        "highest_quality",
        "fastest",
        "highest_throughput",
        "lowest_cost",
        "intent",
        "custom",
        "canary",
    ],
)
def test_equal_scores_have_stable_order_across_discovery_orders(strategy):
    import routing
    from test_routing import config, detail

    params = {"models": ["m", "n"], "strategy": strategy}
    if strategy == "custom":
        params["weights"] = routing.BALANCED
    if strategy == "intent":
        params["decision"] = {"connection": "a", "model": "m"}
    cfg = config(**params)
    route = cfg.routes["test"]
    for variant in [True, False] if strategy == "canary" else [False]:
        rankings = []
        for order in ("ab", "ba"):
            cfg.pools["pair"] = list(order)
            values = {name: detail(1, 52, 80, 25) for name in order}
            for item in values.values():
                item["insights"]["n"] = item["insights"]["m"]
            rows = routing.rank(
                route.rollout(variant),
                cfg,
                {name: {"m", "n"} for name in order},
                values,
                DATA,
                100,
                100,
            )
            rankings.append([(row.status, row.connection, row.model) for row in rows])
        assert rankings[0] == rankings[1]
        assert rankings[0][0] == ("selected", "a", "n" if variant else "m")


def test_pre_dispatch_change_blocks_escalation_after_rejected_answer(storage):
    seed(storage, Policy())
    update_route(
        storage,
        strategy="ordered",
        models=["m", "n"],
        max_attempts=2,
        output_schema=SCHEMA,
    )
    calls = []
    send = provider(calls, "private first attempt", VALID)

    def revision_change(request):
        if request.method == "POST":
            update_route(storage, models=["m"])
        return send(request)

    with TestClient(make(storage, revision_change), headers=TRACE) as c:
        response = c.post(CHAT, json=DATA)
        assert len(calls) == 1 and activity(storage)["used"] == 10
        assert "private first attempt" not in response.text
        assert (
            response.status_code == 409
            and response.json()["error"]["code"] == "workspace_changed"
        ), response.text


async def test_shutdown_while_disconnecting_does_not_orphan_admission(
    storage, monkeypatch
):
    """A simultaneous client timeout and server drain can cancel the task twice."""
    seed(storage, Policy(budget=100))
    entered, release, committed = Event(), Event(), Event()
    original = Meter.begin

    def delayed(self, *args, **kwargs):
        entered.set()
        assert release.wait(5)
        result = original(self, *args, **kwargs)
        committed.set()
        return result

    monkeypatch.setattr(Meter, "begin", delayed)
    calls = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, provider(calls))),
        base_url="http://test",
        headers=AUTH,
    ) as c:
        pending = asyncio.create_task(c.post(CHAT, json=DATA))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            for _ in range(2):
                pending.cancel()
                await asyncio.wait({pending}, timeout=0.06)
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await pending
        assert await asyncio.to_thread(committed.wait, 3)
        assert calls == []
        assert not activity(storage)["pending"]
        trace = (await c.get(TRACES)).json()["data"][0]
        assert trace["status"] == 499 and trace["outcome"] == "cancelled"
        with Session(storage) as s:
            assert s.get(db.AdmissionLease, trace["trace_id"]).expires == 0
        assert (await c.post(CHAT, json=DATA)).is_success


@pytest.mark.parametrize("exhausted", [["a"], ["a", "b"]])
def test_reread_answer_quota_after_slow_classifier(storage, exhausted):
    import time

    from test_routing import classifier, seed_intent

    seed_intent(storage, Policy())
    calls = []
    reply = classifier(calls)

    def upstream(request):
        result = reply.handler(request)
        if request.method == "POST" and request.url.host == "api.typesafe.ai":
            now = int(time.time())
            with Session(storage) as session, session.begin():
                for name in exhausted:
                    session.add(
                        db.ConnectionUsage(
                            owner="local",
                            name=name,
                            activity={
                                "quota": {
                                    "checked_at": now,
                                    "windows": [
                                        {"remaining": 0, "resets_at": now + 600}
                                    ],
                                }
                            },
                        )
                    )
        return result

    with TestClient(make(storage, upstream), headers=TRACE) as c:
        reply_http = c.post(CHAT, json=DATA)
        if len(exhausted) == 1:
            assert reply_http.is_success and calls == [
                "api.typesafe.ai",
                "b.example",
            ], reply_http.text
        else:
            assert (
                reply_http.status_code == 429
                and reply_http.json()["error"]["code"] == "quota_unavailable"
            )
            assert 0 < int(reply_http.headers["retry-after"]) <= 600
            assert calls == ["api.typesafe.ai"]
        assert activity(storage)["used"] == 12 * len(calls)
        assert reply_http.json()["routing"]["total_tokens"] == 12 * len(calls)
        assert c.get(TRACES).json()["data"][0]["status"] == reply_http.status_code


def test_upgrade_existing_project_preserves_grants_and_starts_journal(empty_database):
    from alembic import command
    from settings import Settings

    engine = empty_database
    migration = db.migration_config()
    with engine.begin() as conn:
        migration.attributes["connection"] = conn
        command.upgrade(migration, "010")
    base_url = "https://a.example/v1"
    config = Settings(
        providers={"a": {"provider_id": "groq", "base_url": base_url}},
        projects={"app": {"providers": ["a"]}},
    ).model_dump()
    config["routes"] = {
        "test": {"strategy": "balanced", "connections": ["a"], "models": ["m"]}
    }
    secret = db.seal("local", "a", base_url, "synthetic")
    with Session(engine) as s, s.begin():
        s.add(
            db.Workspace(
                id="local",
                registered_at=100,
                identity="owner",
                revision=7,
                config=config,
                rules={"a": {"n": False}},
                credentials={"a": secret},
            )
        )
        s.flush()
        s.add(
            db.ApiToken(
                owner="local",
                issued_to="owner",
                id="old",
                project="app",
                label="before",
                digest=db.digest("air_test"),
                policy={"models": ["m", "n"]},
                activity={"requests": 8},
            )
        )
    with pytest.raises(RuntimeError, match="migrations required"):
        db.require_current(engine)
    db.bootstrap(engine)
    db.bootstrap(engine)
    db.require_current(engine)
    calls = []
    send = provider(calls)

    def upstream(request):
        assert request.headers["authorization"] == "Bearer synthetic"
        return send(request)

    with TestClient(make(engine, upstream), headers=AUTH) as c:
        assert c.get(TRACES).json()["data"] == []
        assert c.post(CHAT, json={**SINGLE, "model": "provider/a/n"}).status_code == 404
        assert c.post(CHAT, json=DATA).is_success
        trace = c.get(TRACES).json()["data"][0]
        assert trace["policy_revision"] == 7 and trace["total_tokens"] == 10
        assert len(calls) == 1 and activity(engine)["requests"] == 9
    with Session(engine) as s:
        row = s.get(db.Workspace, "local")
        assert row.config == config and row.credentials == {"a": secret}
        assert s.get(db.ApiToken, db.digest("air_test")).policy == {
            "models": ["m", "n"]
        }


def test_post_classifier_database_failure_is_not_logged_as_client_cancellation(
    storage, monkeypatch
):
    from routing import Snapshots
    from test_routing import classifier, seed_intent

    seed_intent(storage, Policy())
    calls = []
    original = Snapshots.get

    async def unavailable(self, *args, **kwargs):
        if calls:
            raise OperationalError("private sql", None, Exception("private diagnostic"))
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(Snapshots, "get", unavailable)
    with TestClient(make(storage, classifier(calls)), headers=TRACE) as c:
        reply = c.post(CHAT, json=DATA)
        assert reply.status_code == 503 and "private" not in reply.text
        assert calls == ["api.typesafe.ai"]
        record = c.get(TRACES).json()["data"][0]
        assert record["status"] == 503 and record["outcome"] == "failed"
        assert reply.headers["x-ai-trace-id"] == record["trace_id"]
        assert record["total_tokens"] == activity(storage)["used"] == 12


def reset_during_refresh(storage, ledger, change):
    import time
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from pool import CONSUME, READ, Account, Limits, Pool
    from service import Router
    from settings import Settings
    from test_router import quota

    seed(storage, Policy())
    with Session(storage) as s, s.begin():
        s.get(db.Workspace, "local").config = Settings(
            accounts={"a": {}},
            projects={"app": {"providers": ["codex"], "codex": True}},
            auto_reset=True,
        ).model_dump()
    account = Account(
        "a",
        "ws://local",
        limits=Limits(True, int(time.time()) + 7200, 3),
        checked=time.monotonic(),
    )
    account.budget_id = lambda: "fixture"
    account.visible_models = AsyncMock(return_value={"m"})
    actions = []

    async def read(method, params=None):
        actions.append(method)
        if method == READ:
            if len(actions) == 1:
                with Session(storage) as s, s.begin():
                    if change == "pause":
                        s.get(db.ApiToken, db.digest("air_test")).policy = Policy(
                            paused=True
                        ).model_dump()
                    if change == "revision":
                        s.get(db.Workspace, "local").revision += 1
            return quota()
        assert method == CONSUME
        return {"outcome": "nothingToReset"}

    account.rpc = read
    api = FastAPI()
    api.mount("/", Router(storage, {"local": Pool([account], ledger, True)}))
    return api, account, actions


@pytest.mark.parametrize(
    "change,status", [("pause", 401), ("revision", 409), ("unchanged", 429)]
)
def test_reset_reservation_after_slow_quota_read(
    storage, ledger, monkeypatch, change, status
):
    from unittest.mock import AsyncMock, MagicMock

    import codex_chat
    from pool import CONSUME, READ

    api, account, actions = reset_during_refresh(storage, ledger, change)

    async def handshake(ws, i, method, data):
        if method == "thread/start":
            return {
                "activePermissionProfile": {"id": data["permissions"]},
                "thread": {"id": "t"},
            }
        assert method == "initialize"
        return {}

    socket = MagicMock()
    socket.__aenter__.return_value = AsyncMock()
    monkeypatch.setattr(codex_chat, "connect", lambda *args, **kwargs: socket)
    monkeypatch.setattr(codex_chat, "rpc", handshake)
    with TestClient(api) as c:
        reply = c.post(CHAT, json=SINGLE, headers=AUTH)
    assert READ in actions
    assert actions.count(CONSUME) == int(change == "unchanged")
    assert ledger.recent() == ({"fixture"} if change == "unchanged" else set())
    assert reply.status_code == status, reply.text
    assert not account.active
    assert activity(storage)["unreported"] == 0
    assert all(
        "turn/start" not in c.args[0]
        for c in socket.__aenter__.return_value.send.await_args_list
    )


@pytest.mark.parametrize("change", ["pause", "revision"])
def test_socket_revocation_during_quota_refresh_stops_reset_and_turn(
    storage, ledger, monkeypatch, change
):
    import json

    import gateway
    from pool import READ

    api, account, actions = reset_during_refresh(storage, ledger, change)
    methods = []

    class Worker:
        def __init__(self, *args, **kwargs):
            self.queue = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def send(self, raw):
            request = json.loads(raw)
            methods.append(request["method"])
            reply = {"id": request["id"], "result": {"thread": {"id": "t"}}}
            self.queue.put_nowait(json.dumps(reply))

        async def __aiter__(self):
            while True:
                yield await self.queue.get()

    monkeypatch.setattr(gateway, "connect", Worker)
    with TestClient(api) as client, client.websocket_connect("/", headers=AUTH) as ws:
        ws.send_json({"id": 1, "method": "thread/start", "params": {"model": "m"}})
        assert ws.receive_json()["result"]["thread"]["id"] == "t"
        ws.send_json(
            {
                "id": 2,
                "method": "turn/start",
                "params": {"threadId": "t", "input": [{}]},
            }
        )
        assert ws.receive()["type"] == "websocket.close"
    assert not account.active
    assert actions == [READ] and methods == ["thread/start"]
    assert not ledger.recent()

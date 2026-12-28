"""Cost reconciliation and hard limits using disposable PostgreSQL and simulated providers."""

import asyncio
import time
from decimal import Decimal
from types import SimpleNamespace
from typing import get_args
from unittest.mock import patch

from conftest import own
from costs import budgets, journal, ledger, totals
from costs.models import CostBudget, CostCall, CostPeriod
from costs.totals import CostFilters, report
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from sqlalchemy import event, text
from sqlmodel import select
from storage import database as db
from test_alias_execution import AUTH, CHAT, DIRECT, PREVIEW, TRACE, make, provider
from test_routing import seed

D = Decimal


def call(at, **values):
    import secrets

    return CostCall(
        **dict(
            {
                "owner": "local",
                "created": at,
                "trace_id": secrets.token_hex(16),
                "ordinal": 0,
                "role": "answer",
                "token_id": "test",
                "channel": "api",
                "provider": "test",
                "connection_id": "c",
                "model": "m",
                "operation": "chat",
                "source": "api",
                "details": {},
            },
            **values,
        )
    )


async def test_detail_and_rollup_agree_across_dimensions(storage):
    await seed(storage, Policy())
    today = int(time.time()) // totals.DAY * totals.DAY
    start = today - totals.DAY
    trace = "b" * 32
    async with db.AsyncSession(storage) as s, s.begin():
        for n in range(3):
            s.add(
                call(
                    start + n,
                    trace_id=trace,
                    ordinal=n,
                    model=f"m{n}",
                    alias="root",
                    alias_path=["root", "nested"],
                    state="reported",
                    usd=D("0.01"),
                    details={"creator": "example"},
                )
            )
        s.add(call(start + 5, alias="other", alias_path=["other"], usd=D("10")))

    async def results(**filters):
        async with db.AsyncSession(storage) as s:
            rows = await totals.read(
                s, ["local"], CostFilters(alias="nested", **filters), start, today
            )
            return sorted(rows, key=lambda row: str(row["label"]))

    expected = {
        group: await results(group=group, trace_id=trace)
        for group in get_args(totals.Group)
    }
    assert expected["provider"][0]["known"] == D("0.03")
    for group, rows in expected.items():
        assert await results(group=group) == rows
    await totals.refresh(storage, today)
    for group, rows in expected.items():
        assert await results(group=group) == rows


async def test_cost_dashboard(storage):
    await seed(storage, Policy())
    now = int(time.time())
    yesterday = now // 86400 * 86400 - 86400
    trace = "a" * 32
    async with db.AsyncSession(storage) as s, s.begin():
        for n, (role, amount) in enumerate(
            [
                ("classifier", "0.001"),
                ("answer", "0.009"),
                ("answer", "0.030"),
                ("evaluator", "0.002"),
            ]
        ):
            s.add(
                call(
                    yesterday + 1800 * n,
                    trace_id=trace,
                    role=role,
                    ordinal=int(n == 2),
                    alias="test",
                    alias_path=["test"],
                    state="estimated" if n < 3 else "reported",
                    usd=D(amount),
                    success=n != 1,
                    outcome="completed" if n == 3 else None,
                    accepted=True if n == 3 else None,
                    details={"recovered": n == 3},
                )
            )
        s.add(call(now - 1, channel="local", state="local"))

    async def get(**filters):
        return await report(
            storage, "owner", None, CostFilters(period="7d", **filters), now=now
        )

    report1 = await get(group="role", alias="test")
    assert len(report1.groups) == 4
    cost = report1.current
    assert (cost.calls, cost.recovered, cost.completed, cost.accepted) == (4, 1, 1, 1)
    assert D(cost.known) == D(cost.per_accepted) == D("0.042")
    assert D(cost.estimated) == D("0.040")
    assert D(cost.reported) == D("0.002")
    assert D(cost.retries) == D("0.030")
    assert D(cost.failed) == D("0.009")
    assert (await get()).current.local == 1
    await totals.refresh(storage, now)
    assert await get(group="role", alias="test") == report1
    async with db.AsyncSession(storage) as s, s.begin():
        assert (
            await s.scalar(
                text("SELECT count(*) FROM costbucket WHERE data IS NOT NULL")
            )
            >= 3
        )
        c = await s.scalar(select(CostCall).where(CostCall.usd == D("0.009")))
        c.state = "unknown"
        c.usd = None
    v = (await get()).current
    assert v.unresolved == 1
    assert D(v.known) == D("0.033")
    assert v.per_accepted is None
    await totals.refresh(storage, now)
    assert (await get()).current == v
    assert (await get(state="unresolved")).current.calls == 1
    assert (await get(trace_id=trace)).current.calls == 4
    assert (
        await report(
            storage,
            "owner",
            "local",
            CostFilters(period="custom", start=yesterday + 1, end=yesterday + 3601),
        )
    ).current.calls == 2
    later = now + 40 * 86400
    await totals.refresh(storage, later)
    assert (
        await report(
            storage,
            "owner",
            None,
            CostFilters(period="custom", start=yesterday, end=yesterday + 86400),
            now=later,
        )
    ).current.calls == 4


async def test_gateway_charge(storage):
    from test_routing import DATA

    await seed(storage, Policy())
    sent = []
    with TestClient(make(storage, provider(sent)), headers=TRACE) as c:
        assert c.post(PREVIEW, json=DATA).status_code == 200
        r = c.post(CHAT, json=DATA)
        assert r.status_code == 200, r.text
        value = r.json()["routing"]["cost"]
        assert value["calls"] == 1
        assert value["unresolved"] == 0
    res = await report(storage, "owner", "local", CostFilters(group="alias"))
    assert res.current.calls == 1
    assert res.groups[0].id == "test"
    assert res.current.completed == 1
    assert D(res.current.known) == D(value["usd"]) > 0


def budget(amount="0.10", **fields):
    return CostBudget(
        **dict(
            {
                "identity": "owner",
                "scope": "account",
                "subject": "",
                "mode": "enforce",
                "limit_usd": D(amount),
                "period": "month",
            },
            **fields,
        )
    )


async def test_settlement_reads_state_committed_during_workspace_lock_wait(storage):
    await seed(storage, Policy())
    meter = SimpleNamespace(
        owner="local",
        identifier="test",
        identity="owner",
        connection="a",
        breaker=True,
        circuit_key=("local", "a", "m"),
        run=None,
    )
    async with (
        db.AsyncSession(storage) as reader,
        reader.begin(),
        asyncio.TaskGroup() as tasks,
    ):
        pid = await reader.scalar(text("SELECT pg_backend_pid()"))
        async with db.AsyncSession(storage) as writer, writer.begin():
            ws = await writer.get(db.Workspace, "local", with_for_update=True)
            pending = tasks.create_task(journal.locked_activity(reader, meter))
            # Synchronize on an actual PostgreSQL wait rather than a scheduling delay.
            async with asyncio.timeout(3):
                while not await writer.scalar(
                    text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                    {"pid": pid},
                ):
                    await asyncio.sleep(0.01)
            ws.revision += 1
            revision = ws.revision
            token = await writer.get(db.ApiToken, db.digest("air_test"))
            token.activity = {"requests": 7}
            writer.add(
                db.ConnectionUsage(owner="local", name="a", activity={"requests": 4})
            )
            writer.add(budget())
            writer.add(
                db.ProviderCircuit(
                    owner="local",
                    connection="a",
                    model="m",
                    revision=revision,
                    failures=2,
                    updated=time.time(),
                    reason="timeout",
                )
            )
        current, activity = await pending
        assert current == revision
        assert activity.token == {"requests": 7}
        assert activity.connection == {"requests": 4}
        assert activity.controlled
        assert activity.circuit.failures == 2
        assert activity.circuit in reader

        meter.identifier = "revoked"
        assert await journal.locked_activity(reader, meter) == (revision, None)


async def test_settlement_preserves_rate_window_and_newer_pending_hold(storage):
    from identity.token_policy import Meter

    await seed(storage, Policy(rpm=2))
    digest = db.digest("air_test")
    now = 1_700_000_000.0
    recent = [now - 2, now - 1]
    async with db.AsyncSession(storage) as session, session.begin():
        token = await session.get(db.ApiToken, digest)
        token.activity = {"requests": 2, "pending": now}
        await session.exec(
            text("UPDATE apitoken SET rate_window = :recent WHERE digest = :digest"),
            params={"recent": recent, "digest": digest},
        )
        workspace = await session.get(db.Workspace, "local")
        meter = Meter(storage, token, workspace.revision)
    meter.started = recent[0]
    meter.stats["total_tokens"] = 7
    with patch("identity.token_policy.time", wraps=time) as clock:
        clock.time.return_value = now
        await meter.finish()
        assert await meter.begin() == "token_rate_limit"
    async with db.AsyncSession(storage) as session:
        activity = (await session.get(db.ApiToken, digest)).activity
        assert (
            await session.scalar(
                text("SELECT rate_window FROM apitoken WHERE digest = :digest"),
                {"digest": digest},
            )
            == recent
        )
        assert activity["pending"] == now
        assert activity["requests"] == 2
        assert activity["day"]["tokens"] == activity["month"]["tokens"] == 7


async def test_atomic_budget(storage):
    await seed(storage, Policy())
    now = int(time.time())
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(budget())
        s.add(budget("0.06", owner="local", scope="workspace", subject="local"))

    async def send(value):
        async with db.AsyncSession(storage) as s, s.begin():
            key = call(now)
            err = await budgets.hold(
                s, SimpleNamespace(identity="owner"), key, D(value)
            )
            return None if err else key.id

    assert await send("0.07") is None
    responses = await asyncio.gather(*(send("0.06") for i in range(20)))
    assert responses.count(None) == 19
    async with db.AsyncSession(storage) as s, s.begin():
        limits = (await s.exec(select(CostPeriod))).all()
        assert len(limits) == 2
        assert all(p.reserved == D("0.06") for p in limits)
        item = await s.get(CostCall, next(filter(bool, responses)))
        await budgets.change(s, "owner", item, state="reported", amount=D("0.054"))
        assert all(p.reserved == 0 and p.spent == D("0.054") for p in limits)
    assert not await send("0.007")
    assert await send("0.006")


def test_workspace_receipts_corrections_controls(storage):
    from test_account import SCOPE, create
    from test_playground import SEND, signed_in, submission

    root = "/api/workspace/costs"
    with signed_in(storage) as (c, token):
        account = "/api/account/costs"
        w = c.get("/api/workspace").json()
        scope = w["owner"]
        other = create(c)
        for base in (account, root):
            for path in ("", "/calls", "/budgets"):
                response = c.get(base + path)
                assert response.status_code == 200
                assert response.headers["cache-control"] == "no-store"
        paths = {route.path for route in c.app.routes}
        for suffix in ("/statements", "/corrections", "/calls/{key}/adjustments"):
            assert root + suffix in paths
            assert account + suffix not in paths
        controls = c.get(root + "/budgets").json()
        assert (
            controls["subjects"]["connection"][w["connection_ids"]["first"]] == "first"
        )
        budget = {
            "scope": "token",
            "subject": token["token_id"],
            "mode": "track",
            "period": "month",
            "limit_usd": "0.01",
        }
        assert (
            c.post(root + "/budgets", json={**budget, "mode": "alert"}).status_code
            == 422
        )
        assert (
            c.post(root + "/budgets", json={**budget, "thresholds": [80]}).status_code
            == 422
        )
        created = c.post(root + "/budgets", json=budget)
        assert created.status_code == 201, created.text
        assert created.headers["cache-control"] == "no-store"
        cap = {
            "scope": "account",
            "subject": "",
            "mode": "track",
            "period": "day",
            "limit_usd": "1",
        }
        assert c.post(account + "/budgets", json=cap).status_code == 201
        assert c.post(root + "/budgets", json=cap).status_code == 422
        assert c.post(account + "/budgets", json=budget).status_code == 422
        assert c.post(account + "/budgets", json=cap).status_code == 409
        body = submission(token)
        assert c.post(SEND, json=body).is_success
        current = c.get(root).json()
        assert current["current"]["unresolved"] == 1
        assert c.get(account + "/budgets").json()["budgets"][0]["unresolved"] == 1
        entry = c.get(root + "/calls", params={"turn_id": body["turn_id"]}).json()[
            "items"
        ][0]
        assert entry["source"] == "playground"
        assert entry["chat_id"]
        assert (
            c.get(root, params={"chat_id": entry["chat_id"]}).json()["current"]["calls"]
            == 1
        )
        assert c.get(root, params={"group": "workspace"}).status_code == 403
        second = {SCOPE: other["id"]}
        assert (
            c.get(root, headers=second, params={"workspace_id": scope}).status_code
            == 403
        )
        assert c.get(root, headers=second).json()["current"]["calls"] == 0
        assert not c.get(root + "/budgets", headers=second).json()["budgets"]
        assert c.get(account, params={"workspace_id": "e" * 32}).status_code == 404
        action = {
            "reason": "provider_evidence",
            "entries": [{"call_id": entry["id"], "revision": 1, "usd": "0.015"}],
        }
        correction = root + "/corrections"
        assert c.post(correction, headers=second, json=action).status_code == 404
        preview = c.post(correction, json=action).json()
        assert D(preview["delta"]) == D("0.015")
        assert not preview["applied"]
        assert (
            c.get(root).json() == current
            or c.get(root).json()["current"] == current["current"]
        )
        assert (
            c.post(correction, json={**action, "confirm": "0" * 64}).status_code == 409
        )
        accepted = {**action, "confirm": preview["confirm"]}
        result = c.post(correction, json=accepted)
        assert result.status_code == 200, result.text
        assert result.json()["applied"], result.text
        assert c.post(correction, json=accepted).status_code == 409
        history = c.get(root + "/calls/" + entry["id"] + "/adjustments").json()
        assert len(history) == 1
        assert D(history[0]["updated"]) == D("0.015")
        assert D(c.get(account).json()["current"]["reported"]) == D("0.015")
        v = c.get(root + "/budgets").json()["budgets"][0]
        assert "alerts" not in v
        assert "thresholds" not in v
        assert v["unresolved"] == 0
        assert v["mode"] == "track"
        assert D(v["spent"]) == D("0.015")
        assert D(v["available"]) == 0
        assert (
            c.get(root + "/calls", params={"state": "unresolved"}).json()["items"] == []
        )
        for url in [root, account]:
            exported = c.get(url + "/export")
            assert exported.status_code == 200
            assert entry["id"] in exported.text
            assert exported.headers["cache-control"] == "no-store"
            assert "A private prompt" not in exported.text
            assert "fixture-secret" not in exported.text
        key = root + "/budgets/" + created.json()["id"]
        edit = {**budget, "revision": 1, "limit_usd": "0.02"}
        assert c.put(key, json=edit).is_success
        assert c.put(key, json=edit).status_code == 409
        assert c.delete(key, headers=second, params={"revision": 2}).status_code == 404
        assert c.delete(key, params={"revision": 2}).status_code == 204
        assert c.get(root + "/budgets").json()["budgets"] == []
        today = int(time.time()) // 86400 * 86400
        statement = {
            "provider": "custom",
            "start": today - 86400,
            "end": today,
            "usd": "4.50",
        }
        for invalid in (
            {"start": today - 1},
            {"start": today},
            {"end": today + 86400},
            {"provider": "unknown-provider"},
            {"connection_id": "missing-account"},
        ):
            rejected = c.post(root + "/statements", json={**statement, **invalid})
            assert rejected.status_code == 422, rejected.text
        assert c.get(root + "/statements").json() == []
        compare = c.post(root + "/statements", json=statement)
        assert compare.status_code == 201, compare.text
        assert D(compare.json()["difference"]) == D("4.5")
        assert c.get(root + "/statements", headers=second).json() == []
        assert c.delete(root + "/statements/" + compare.json()["id"]).status_code == 204
        org_id = c.get("/api/account").json()["account"]["id"]
        events = c.get(f"/api/accounts/{org_id}/audit").json()["items"]
        assert [item["action"] for item in events[:5]] == [
            "statement_deleted",
            "statement_added",
            "budget_deleted",
            "budget_updated",
            "charges_corrected",
        ]
        assert events[4]["workspace_id"] == scope


def test_strict_playground_no_dispatch(storage):
    from test_playground import CHATS, SEND, respond, signed_in, submission

    calls = []

    def handler(request):
        if request.method == "POST":
            calls.append(request)
        return respond(request)

    with signed_in(storage, handler=handler) as (c, token):
        root = "/api/account/costs"
        cap = {
            "scope": "account",
            "subject": "",
            "mode": "enforce",
            "period": "month",
            "limit_usd": "1",
        }
        assert c.post(root + "/budgets", json=cap).is_success
        body = submission(token)
        preflight = c.post(SEND, json={**body, "validate_only": True}).json()
        assert not preflight["valid"]
        assert preflight["error"] == "cost_unbounded"
        response = c.post(SEND, json=body)
        assert response.status_code == 400, response.text
        assert "cost_unbounded" in response.text, response.text
        error = response.json()["error"]
        saved = c.get(CHATS + "/" + response.headers["x-playground-chat"]).json()
        assert saved["response"]["error"] == error
        assert error["cost_reason"] == preflight["cost_reason"] == "missing_prices"
        assert error["message"] == preflight["message"]
        assert "Add input and output rates in Models" in error["message"]
        assert not calls
        assert not c.get(root + "/calls").json()["items"]


async def test_locked_connection_and_alias(storage):
    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        w = await s.get(db.Workspace, "local")
        s.add(
            budget(
                "0.00000001",
                scope="connection",
                subject=w.connection_ids["a"],
                owner="local",
            )
        )
    calls = []
    from test_routing import DATA

    def handler(req):
        if req.method == "POST":
            calls.append(req.url.host)
        return provider([])(req)

    with TestClient(make(storage, handler), headers=TRACE) as c:
        pinned = {**DATA, "model": "a/m"}
        dry = c.post(PREVIEW, json=pinned)
        assert dry.status_code == 200, dry.text
        assert not dry.json()["valid"], dry.text
        assert "cost_budget_exhausted" in dry.text, dry.text
        unsupported = c.post(PREVIEW, json={**pinned, "reasoning_effort": "medium"})
        assert unsupported.status_code == 200, unsupported.text
        plan = unsupported.json()
        assert plan["error"] == "unsupported_reasoning_effort"
        assert plan["eligible_candidates"] == 0
        assert not plan.get("cost_reason")
        assert not plan.get("reset_at")
        for body in ({**DATA, "model": "b/m"}, DATA):
            dry = c.post(PREVIEW, json=body)
            assert dry.json()["eligible_candidates"] == 1, dry.text
        assert not calls
        async with db.AsyncSession(storage) as s:
            assert (await s.exec(select(CostCall))).all() == []
            assert (await s.exec(select(CostPeriod))).all() == []
        denied = c.post(CHAT, json=pinned)
        assert denied.status_code == 429, denied.text
        assert denied.json()["error"]["code"] == "cost_budget_exhausted", denied.text
        assert int(denied.headers["retry-after"]) > 0
        for body in ({**DATA, "model": "b/m"}, DATA):
            result = c.post(CHAT, json=body)
            assert result.is_success, result.text
    assert calls == ["b.example", "b.example"]


async def test_websocket_turns_and_cap(storage, ledger, monkeypatch):
    import json

    import gateway
    from config.settings import Settings
    from fastapi import FastAPI
    from inference.pool import Account, Limits, Pool
    from inference.service import Router
    from test_routing import AUTH

    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        record = await s.get(db.Workspace, "local")
        assert record is not None
        record.config = Settings(
            accounts={"a": {}, "b": {"auth": "api"}},
            projects={"app": {"providers": ["codex"], "codex": True}},
        ).model_dump()
        s.add(budget())
    sent = []

    class Worker:
        def __init__(self, *a, **kw):
            self.queue = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def __aiter__(self):
            while True:
                yield await self.queue.get()

        async def send(self, raw):
            req = json.loads(raw)
            if req["method"] == "thread/start":
                self.queue.put_nowait(
                    json.dumps(
                        {"id": 1, "result": {"thread": {"id": "t"}, "model": "m"}}
                    )
                )
                return
            sent.append(req["id"])
            total = {"inputTokens": 6 * len(sent), "outputTokens": 2 * len(sent)}
            for name, body in [
                ("thread/tokenUsage/updated", {"tokenUsage": {"total": total}})
            ] * 2 + [("turn/completed", {"turn": {"status": "completed"}})]:
                self.queue.put_nowait(
                    json.dumps({"method": name, "params": {"threadId": "t", **body}})
                )

    monkeypatch.setattr(gateway, "connect", Worker)
    app = FastAPI()
    app.mount(
        "/",
        Router(
            storage,
            {
                "local": Pool(
                    [
                        Account(
                            "a",
                            "ws://a",
                            limits=Limits(False, None, 0),
                            checked=time.monotonic(),
                        ),
                        Account(
                            "b",
                            "ws://b",
                            api=True,
                            limits=Limits(False),
                            checked=time.monotonic(),
                        ),
                    ],
                    ledger,
                    False,
                )
            },
        ),
    )
    with TestClient(app) as c:
        for name in ["a", "b"]:
            with c.websocket_connect(
                "/", headers={**AUTH, "x-ai-provider": name}
            ) as ws:
                ws.send_json(
                    {"id": 1, "method": "thread/start", "params": {"model": "m"}}
                )
                assert ws.receive_json()["id"] == 1
                for i in [2, 3]:
                    ws.send_json(
                        {
                            "id": i,
                            "method": "turn/start",
                            "params": {"threadId": "t", "input": [{}]},
                        }
                    )
                    if name == "b":
                        error = ws.receive_json()["error"]
                        assert error["data"] == {
                            "code": "cost_unbounded",
                            "cost_reason": "codex",
                        }
                        assert "no fixed output limit" in error["message"]
                    else:
                        assert [ws.receive_json()["method"] for _ in range(3)][
                            -1
                        ] == "turn/completed"
    assert sent == [2, 3]
    result = (
        await report(storage, "owner", "local", CostFilters(source="socket"))
    ).current
    assert result.calls == result.completed == result.subscription == 2
    assert result.subscription_tokens == 16
    assert result.metered == 0


async def test_period_rollover_lost_worker_and_correction(storage):
    from costs import ledger, reconcile

    await seed(storage, Policy())
    today = budgets.interval("day", time.time())[0]
    meter = SimpleNamespace(identity="owner")
    async with db.AsyncSession(storage) as s, s.begin():
        policy = budget(period="day")
        policy_id = policy.id
        s.add(policy)
        await s.flush()
        lost = call(today - 1200)
        await budgets.hold(s, meter, lost, D("0.06"))
        lost_id = lost.id
        delayed = call(today - 1)
        await budgets.hold(s, meter, delayed, D("0.04"))
        delayed_id = delayed.id
        s.add(
            db.AdmissionLease(
                trace_id=delayed.trace_id,
                owner="local",
                project="app",
                alias_path=["test"],
                created=today - 1,
                expires=today + 3600,
            )
        )
    assert await ledger.recover(storage, today + 180) == 1
    assert await ledger.recover(storage, today + 200) == 0
    async with db.AsyncSession(storage) as s, s.begin():
        prev = await s.get(CostPeriod, (policy_id, today - 86400))
        assert prev.reserved == D("0.10")
        assert prev.unresolved == 1
        row = await s.get(CostCall, delayed_id)
        assert row.state == "pending"
        await budgets.change(s, "owner", row, state="estimated", amount=D("0.01"))
        assert prev.reserved == D("0.06")
        assert prev.spent == D("0.01")
        # Only the previous period is affected. An actual charge over the
        # initial estimate is still recorded and blocks subsequent dispatch.
        key = call(today)
        assert await budgets.hold(s, meter, key, D("0.10")) is None
        await budgets.change(s, "owner", key, amount=D("0.11"), state="reported")
        assert (
            await budgets.hold(s, meter, call(today), D("0.01"))
            == "cost_budget_exhausted"
        )
    correction = reconcile.Correction(
        reason="confirmed_no_charge",
        entries=[reconcile.Evidence(call_id=lost_id, revision=1)],
    )

    async def correct():
        return await reconcile.correct(storage, "owner", "local", correction)

    preview = await correct()
    assert D(preview.calls[0].released) == D("0.06")
    correction.confirm = preview.confirm
    assert (await correct()).applied
    async with db.AsyncSession(storage) as s:
        prev = await s.get(CostPeriod, (policy_id, today - 86400))
        assert prev.spent == D("0.01")
        assert prev.reserved == prev.unresolved == 0
        current = await s.get(CostPeriod, (policy_id, today))
        assert current.spent == D("0.11")
        assert current.reserved == 0


async def test_hold_survives_revoke_and_policy_created_mid_call(storage):
    from costs import controls

    await seed(storage, Policy())
    who = "a" * 64
    user = {"identity": who, "owner": "local"}
    async with db.AsyncSession(storage) as s, s.begin():
        workspace = await s.get(db.Workspace, "local")
        workspace.identity = who
        revision = workspace.revision
        record = await s.get(db.ApiToken, db.digest("air_test"))
        assert record is not None
        record.issued_to = who
    sent = []

    async def send(request):
        if request.method == "POST":
            # No network wait may hold an authorization or ledger lock.
            async with db.AsyncSession(storage) as s:
                row = (await s.exec(select(CostCall))).one()
                assert row.state == "pending"
                assert row.reserved > 0
                policy = controls.BudgetPolicy(
                    scope="connection",
                    subject=row.connection_id,
                    mode="enforce",
                    period="month",
                    limit_usd="0.05",
                )
            created = await controls.save(storage, who, "local", policy)
            assert D(created.reserved) == row.reserved
            await db.update_connection(storage, user, "a", "renamed", revision, False)
            await db.manage_token(storage, user, "test")
        return provider(sent)(request)

    with TestClient(make(storage, send), headers=TRACE) as c:
        resp = c.post(CHAT, json={**DIRECT, "model": "a/m"})
        assert resp.is_success, resp.text
    assert len(sent) == 1
    async with db.AsyncSession(storage) as s:
        charge = (await s.exec(select(CostCall))).one()
        assert charge.state == "estimated"
        assert charge.usd == D("0.00001")
        assert charge.token_id == "test"
        p = (await s.exec(select(CostPeriod))).one()
        assert p.spent == charge.usd
        assert p.reserved == 0
    groups = (
        await report(storage, who, "local", CostFilters(group="connection"))
    ).groups
    assert len(groups) == 1
    assert groups[0].name == "renamed"


async def test_mandatory_reviewer_obeys_its_own_limit(storage):
    from test_alias_execution import update_alias
    from test_routing import DATA

    await seed(storage, Policy())
    await update_alias(
        storage, evaluator={"model": "m", "connection": "b", "criteria": "Be brief"}
    )
    async with db.AsyncSession(storage) as s, s.begin():
        w = await s.get(db.Workspace, "local")
        s.add(
            budget(
                "0.00001",
                owner="local",
                scope="connection",
                subject=w.connection_ids["b"],
            )
        )
    calls = []
    with TestClient(make(storage, provider(calls)), headers=TRACE) as c:
        plan = c.post(PREVIEW, json=DATA)
        assert not plan.json()["valid"], plan.text
        assert "cost_budget_exhausted" in plan.text, plan.text
        response = c.post(CHAT, json=DATA)
        assert response.status_code == 429, response.text
    assert not calls


async def test_database_usage_matches_meter_for_current_and_expired_buckets(storage):
    import json

    from identity.token_policy import update_usage, window

    now = 1_700_000_000.25
    meter = SimpleNamespace(started=now, sent=True)
    previous = {
        "day": {"window": "2023-11-13", "tokens": 50},
        "month": {
            "window": window("month", now),
            "tokens": 80,
            "requests": 4,
            "unreported": 1,
        },
        "requests": 12,
        "quota": {"checked_at": 100},
        "last_used": int(now) + 1,
    }
    async with db.AsyncSession(storage) as session:
        for total in (0, 7):
            for connection in (False, True):
                actual = await session.scalar(
                    text(
                        "SELECT add_request_usage(CAST(:previous AS jsonb), :started, :tokens, :connection)"
                    ),
                    {
                        "previous": json.dumps(previous),
                        "started": now,
                        "tokens": total,
                        "connection": connection,
                    },
                )
                expected = dict(previous)
                with patch("identity.token_policy.time", wraps=time) as clock:
                    clock.time.return_value = now
                    update_usage(expected, meter, total, count_request=connection)
                assert actual == expected


async def test_direct_settlement_reuses_usage_receipt(storage):
    events = []
    original_summary = ledger.summary

    def summarize(calls):
        if calls:
            events.append("totals")
        return original_summary(calls)

    @event.listens_for(storage.sync_engine, "before_cursor_execute")
    def observe(conn, cursor, sql, params, context, many):
        if "settle_request(" in sql:
            events.append("settle")
        if "lock_settlement(" in sql:
            events.append("separate lock")

    await seed(storage, Policy())
    with (
        TestClient(make(storage, provider([])), headers=AUTH) as client,
        patch.object(ledger, "receipt", wraps=ledger.receipt) as calculate,
        patch.object(ledger, "summary", summarize),
    ):
        response = client.post(CHAT, json=DIRECT)
        assert response.status_code == 200, response.text
        calculate.assert_called_once()
        assert events == ["totals", "settle"]
    async with db.AsyncSession(storage) as session:
        charge = (await session.exec(select(CostCall))).one()
        trace = await session.get(db.RequestLog, charge.trace_id)
        assert charge.elapsed_ms == trace.data["elapsed_ms"]
        assert charge.outcome == trace.data["outcome"]
        assert charge.state != "pending"
        assert charge.tokens == response.json()["usage"]["total_tokens"]


async def test_combined_settlement_hands_off_new_pending_hold_once(storage):
    await seed(storage, Policy())
    pending = time.time() + 60
    calls = []

    async def send(request):
        if request.method == "POST":
            async with db.AsyncSession(storage) as session, session.begin():
                await session.get(db.Workspace, "local", with_for_update=True)
                token = await session.get(db.ApiToken, db.digest("air_test"))
                token.activity = {**token.activity, "pending": pending}
        return provider(calls)(request)

    with (
        TestClient(make(storage, send), headers=AUTH) as client,
        patch.object(
            journal, "locked_activity", wraps=journal.locked_activity
        ) as staged,
        patch.object(
            journal, "settle_request", wraps=journal.settle_request
        ) as combined,
    ):
        response = client.post(CHAT, json=DIRECT)
        assert response.is_success, response.text
        combined.assert_awaited_once()
        staged.assert_awaited_once()
    async with db.AsyncSession(storage) as session:
        token = await session.get(db.ApiToken, db.digest("air_test"))
        assert token.activity["pending"] == pending
        assert token.activity["day"]["tokens"] == 10
        connection = await session.get(db.ConnectionUsage, ("local", "a"))
        assert connection.activity["month"]["requests"] == 1
        assert (await session.exec(select(db.ModelMinute))).one().requests == 1
        assert (await session.exec(select(CostCall))).one().tokens == 10
        assert (await session.exec(select(db.AdmissionLease))).one().expires == 0


async def test_metered_execution_feedback_and_idempotent_duplicate(storage):
    sent = []
    await seed(storage, Policy())
    with TestClient(make(storage, provider(sent)), headers=TRACE) as c:
        headers = {"Idempotency-Key": "same"}
        resp = c.post(CHAT, json=DIRECT, headers=headers)
        assert resp.status_code == 200, resp.text
        assert c.post(CHAT, json=DIRECT, headers=headers).status_code == 409
        accepted = c.post(
            "/v1/feedback",
            json={"trace_id": resp.headers["x-ai-trace-id"], "accepted": True},
        )
        assert accepted.is_success, accepted.text
    value = (await report(storage, "owner", None, CostFilters())).current
    assert len(sent) == value.calls == value.accepted == 1
    assert value.per_accepted == value.per_completed == value.known


async def test_queued_job_rejected_before_dispatch_retains_reason(storage):
    import httpx
    from inference.service import Router
    from storage import job_store

    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(budget())
    sent = []
    router = Router(storage, transport=httpx.MockTransport(provider(sent)))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=TRACE
    ) as client:
        body = {**DIRECT, "model": "a/n"}
        response = await client.post("/v1/jobs", json=body)
        assert response.status_code == 202, response.text
        path = "/v1/jobs/" + response.json()["id"]
        assert await router.jobs.execute(await job_store.claim(storage)) == "failed"
        failure = (await client.get(path)).json()["error"]
        assert failure["status"] == 400, failure
        assert failure["code"] == "cost_unbounded", failure
        assert failure["cost_reason"] == "missing_prices"
        assert "Add input and output rates" in failure["message"]
        assert not sent
        response = await client.post("/v1/jobs", json={**body, "model": "a/m"})
        assert response.status_code == 202
        job_id = response.json()["id"]
        assert await router.jobs.execute(await job_store.claim(storage)) == "succeeded"
        assert len(sent) == 1
    async with db.AsyncSession(storage) as s:
        item = (await s.exec(select(CostCall))).one()
        assert item.job_id == job_id
        assert item.source == "job"
        assert item.usd == D("0.00001")


async def test_charge_for_classifier_and_answer(storage):
    from catalog_sync import insights
    from test_routing import DATA, classifier, seed_intent

    await seed_intent(storage, Policy())
    async with db.AsyncSession(storage) as s:
        ws = await s.get(db.Workspace, "local")
    await insights.persist(
        storage,
        ws,
        [
            {
                "source": "provider/judge",
                "models": {"jev-latest": "listed"},
                "defaults": [],
            }
        ],
        {"judge": {"jev-latest": {"input_usd": 2, "output_usd": 4}}},
        int(time.time()),
    )
    sent = []
    with TestClient(make(storage, classifier(sent)), headers=TRACE) as c:
        response = c.post(CHAT, json=DATA)
        assert response.status_code == 200, response.text
    async with db.AsyncSession(storage) as s:
        charges = (await s.exec(select(CostCall))).all()
        assert len(sent) == len(charges) == 2
        by_role = {p.role: p for p in charges}
        assert by_role["classifier"].trace_id == by_role["answer"].trace_id
        assert by_role["classifier"].usd == D("0.000028")
        assert by_role["answer"].state == "unknown"


async def test_over_limit_is_reported_before_missing_rates(storage):
    """Do not suggest editing a price when the budget has no funds left."""
    await seed(storage, Policy())
    now = int(time.time())
    async with db.AsyncSession(storage) as s, s.begin():
        cap = budget("0.001", period="day")
        s.add(cap)
        await s.flush()
        p = await budgets.balance(s, cap, now)
        p.spent = D("0.001046")
    sent = []
    with TestClient(make(storage, provider(sent)), headers=TRACE) as c:
        for target in ("a/n", "b/n", "test"):
            body = {**DIRECT, "model": target}
            plan = c.post(PREVIEW, json=body).json()
            failed = c.post(CHAT, json=body)
            assert failed.status_code == 429, failed.text
            error = failed.json()["error"]
            assert plan["error"] == error["code"] == "cost_budget_exhausted"
            assert error["cost_reason"] == plan["cost_reason"] == "limit_reached"
            assert "reached your spending limit" in error["message"]
            assert (
                error["reset_at"] == plan["reset_at"] == budgets.interval("day", now)[1]
            )
            assert int(failed.headers["retry-after"]) > 0
    assert not sent


def test_workspace_limit_is_shared_between_screens_and_enforced_across_tokens(
    storage, monkeypatch
):
    import httpx
    from test_account import SCOPE, create
    from test_playground import SEND, respond, signed_in, submission
    from test_workspace import PROVIDER

    import catalog

    monkeypatch.setattr(
        catalog, "provider_transport", lambda *_: httpx.MockTransport(respond)
    )

    account = "/api/account/costs/budgets"
    workspace = "/api/workspace/costs/budgets"
    with signed_in(storage) as (c, token), signed_in(storage, "bob") as (other, _):
        owner = c.get("/api/workspace").json()["owner"]
        extra = create(c)["id"]
        alien = other.get("/api/workspace").json()["owner"]
        assert c.get("/api/workspace/models").is_success
        query = {"include_models": True}
        for endpoint in (account, workspace):
            choices = c.get(endpoint, params=query).json()["models_by_provider"]
            assert "m" in choices[PROVIDER["provider_id"]]
            assert (
                "m" not in other.get(endpoint, params=query).json()["subjects"]["model"]
            )
        sibling = c.get(workspace, headers={SCOPE: extra}, params=query).json()
        assert "m" not in sibling["subjects"]["model"]
        model = {
            "scope": "model",
            "subject": "m",
            "mode": "track",
            "limit_usd": "1",
            "period": "hour",
        }
        for endpoint in (account, workspace):
            for changes in ({"subject": "not-listed"}, {"provider": "openai"}):
                assert c.post(endpoint, json={**model, **changes}).status_code == 422
            assert other.post(endpoint, json=model).status_code == 422
        assert c.post(workspace, headers={SCOPE: extra}, json=model).status_code == 422
        chosen = c.post(workspace, json=model)
        assert chosen.status_code == 201, chosen.text
        assert (
            c.delete(
                workspace + "/" + chosen.json()["id"], params={"revision": 1}
            ).status_code
            == 204
        )
        options = c.get(account).json()["subjects"]["workspace"]
        assert options.keys() == {owner, extra}
        assert c.get(workspace).json()["subjects"]["workspace"] == {
            owner: "This workspace"
        }
        cap = {
            "scope": "workspace",
            "subject": owner,
            "mode": "enforce",
            "period": "day",
            "limit_usd": "0.5",
        }
        assert c.post(account, json={**cap, "subject": alien}).status_code == 422
        assert c.post(workspace, json={**cap, "subject": extra}).status_code == 422
        assert c.post(account, json={**cap, "subject": ""}).status_code == 422
        created = c.post(account, json=cap)
        assert created.status_code == 201, created.text
        row = created.json()
        assert c.get(workspace).json()["budgets"] == [row]
        assert c.get(workspace, headers={SCOPE: extra}).json()["budgets"] == []
        assert c.post(workspace, json=cap).status_code == 409
        key = "/" + row["id"]
        edit = {**cap, "revision": 1, "limit_usd": "0.75"}
        assert other.get(account).json()["budgets"] == []
        assert other.put(account + key, json=edit).status_code == 404
        assert other.delete(account + key, params={"revision": 1}).status_code == 404
        assert (
            c.delete(
                workspace + key, params={"revision": 1}, headers={SCOPE: extra}
            ).status_code
            == 404
        )
        assert c.put(account + key, json={**edit, "subject": extra}).status_code == 422
        updated = c.put(workspace + key, json=edit)
        assert updated.status_code == 200, updated.text
        assert c.get(account).json()["budgets"] == [updated.json()]
        assert c.put(account + key, json=edit).status_code == 409
        # A token created after the limit, even with a larger, permissive
        # individual budget, cannot spend outside the workspace policy.
        second = c.post(
            "/api/workspace/tokens", json={"name": "more", "project": "_personal"}
        ).json()
        per_token = c.post(
            workspace,
            json={
                **cap,
                "scope": "token",
                "subject": second["id"],
                "mode": "track",
                "limit_usd": "50",
            },
        )
        assert per_token.status_code == 201
        assert (
            c.delete(
                account + "/" + per_token.json()["id"], params={"revision": 1}
            ).status_code
            == 404
        )
        revision = c.get("/api/workspace").json()["revision"]
        for token_id in (token["token_id"], second["id"]):
            request = submission({"token_id": token_id, "revision": revision})
            assert (
                c.post(SEND, json=request).json()["error"]["code"] == "cost_unbounded"
            )
        assert c.get("/api/workspace/costs/calls").json()["items"] == []
        disabled = c.put(account + key, json={**edit, "revision": 2, "mode": "track"})
        assert disabled.is_success, disabled.text
        assert c.post(
            SEND, json=submission({"token_id": second["id"], "revision": revision})
        ).is_success
        active = c.get(account).json()["budgets"]
        assert len(active) == 1
        assert active[0]["unresolved"] == 1
        assert c.delete(account + key, params={"revision": 3}).status_code == 204
        assert [b["scope"] for b in c.get(workspace).json()["budgets"]] == ["token"]


def test_budget_intervals_use_utc_boundaries():
    from datetime import datetime

    import pytest
    from costs.controls import BudgetPolicy
    from pydantic import ValidationError

    def ts(value):
        return int(datetime.fromisoformat(value + "+00:00").timestamp())

    for unit, count, start, end in (
        ("hour", 6, "2026-12-31T18:00", "2027-01-01T00:00"),
        ("hour", 1, "2026-12-20T23:00", "2026-12-21T00:00"),
        ("day", 7, "2026-12-14T00:00", "2026-12-21T00:00"),
        ("month", 3, "2026-10-01T00:00", "2027-01-01T00:00"),
        ("month", 1, "2024-02-01T00:00", "2024-03-01T00:00"),
    ):
        assert budgets.interval(unit, ts(start), count) == (ts(start), ts(end))
        assert budgets.interval(unit, ts(end) - 0.1, count) == (ts(start), ts(end))
        assert budgets.interval(unit, ts(end), count)[0] == ts(end)
    for unit, n in (
        ("hour", 0),
        ("day", -1),
        ("day", True),
        ("month", 1.2),
        ("month", 13),
        ("hour", 841),
        ("day", 366),
    ):
        with pytest.raises(ValidationError):
            BudgetPolicy(
                scope="account",
                period=unit,
                period_count=n,
                limit_usd="1",
                mode="track",
            )


async def test_provider_model_limits_use_actual_provider_and_can_change_period(storage):
    import pytest
    from costs import controls
    from fastapi import HTTPException

    await seed(storage, Policy())
    now = int(time.time())
    async with db.AsyncSession(storage) as s, s.begin():
        workspace = await s.get(db.Workspace, "local")
        await own(s, workspace, db.identity("issuer", "budget-tests"))
        who = workspace.identity
        # Both accounts published the same private ID through different providers.
        workspace.config = {
            **workspace.config,
            "providers": {
                **workspace.config["providers"],
                "a": {"provider_id": "openai", "base_url": "https://api.openai.com/v1"},
            },
        }
        for service, amount in (("openai", "0.07"), ("custom", "0.08")):
            s.add(call(now, provider=service, usd=D(amount), state="reported"))
    body = controls.BudgetPolicy(
        scope="model",
        provider="openai",
        subject="m",
        period="hour",
        period_count=6,
        mode="enforce",
        limit_usd="0.10",
    )
    first = await controls.save(storage, who, "local", body)
    assert D(first.available) == D("0.03")
    second = await controls.save(
        storage, who, "local", body.model_copy(update={"provider": "custom"})
    )
    assert D(second.available) == D("0.02")
    with pytest.raises(HTTPException) as conflict:
        await controls.save(storage, who, "local", body)
    assert conflict.value.status_code == 409
    unknown = body.model_copy(update={"provider": "unknown-id"})
    with pytest.raises(HTTPException) as invalid:
        await controls.save(storage, who, "local", unknown)
    assert invalid.value.status_code == 422
    async with db.AsyncSession(storage) as s, s.begin():
        meter = SimpleNamespace(identity=who)
        assert await budgets.hold(s, meter, call(now, provider="custom"), D("0.03"))
        paid = call(now, provider="openai")
        assert await budgets.hold(s, meter, paid, D("0.03")) is None
        identifier = paid.id
        assert (
            await budgets.hold(
                s, meter, call(now, model="different", provider="openai"), D("5")
            )
            is None
        )
    entry = controls.BudgetEdit(
        **{**body.model_dump(), "period": "day", "period_count": 7, "revision": 1}
    )
    with pytest.raises(HTTPException) as unauthorized:
        await controls.save(storage, who, None, entry, first.id)
    assert unauthorized.value.status_code == 404
    different_provider = entry.model_copy(update={"provider": "custom"})
    with pytest.raises(HTTPException) as retargeted:
        await controls.save(
            storage,
            who,
            "local",
            different_provider,
            first.id,
        )
    assert retargeted.value.status_code == 422
    changed = await controls.save(storage, who, "local", entry, first.id)
    assert changed.revision == 2
    with pytest.raises(HTTPException) as stale:
        await controls.save(storage, who, "local", key=first.id, revision=1)
    assert stale.value.status_code == 409
    assert D(changed.spent) == D("0.07")
    assert D(changed.reserved) == D("0.03")
    async with db.AsyncSession(storage) as s, s.begin():
        await budgets.change(
            s,
            who,
            await s.get(CostCall, identifier),
            amount=D("0.02"),
            state="reported",
        )
    by_id = {b.id: b for b in (await controls.get(storage, who, "local")).budgets}
    assert D(by_id[first.id].available) == D("0.01")
    assert D(by_id[second.id].available) == D("0.02")
    assert by_id[first.id].period_count == 7
    assert by_id[first.id].period == "day"


async def test_multimonth_budget_uses_retained_days_and_current_balance(storage):
    from datetime import datetime

    await seed(storage, Policy())
    now = int(datetime.fromisoformat("2026-12-15T09:00:00+00:00").timestamp())
    prior = now - 50 * 86400
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(call(prior, provider="openai", usd=D("0.07"), state="reported"))
        s.add(call(prior, provider="custom", usd=D("0.08"), state="reported"))
    await totals.refresh(storage, now)
    async with db.AsyncSession(storage) as s, s.begin():
        assert not (await s.exec(select(CostCall))).all()
        cap = budget(scope="model", provider="openai", subject="m", period_count=3)
        s.add(cap)
        await s.flush()
        balance = await budgets.balance(s, cap, now)
        assert balance.spent == D("0.07")
    async with db.AsyncSession(storage) as s, s.begin():
        current = await budgets.current(s, "owner", "local", now)
        assert current[0][1].spent == D("0.07")
        assert await budgets.hold(
            s,
            SimpleNamespace(identity="owner"),
            call(now, provider="openai"),
            D("0.04"),
        )


def test_answer_budget_counts_classifier_once_and_keeps_review_reserved():
    from costs.auxiliary import answer_budget
    from test_routing import config

    cfg = config(
        strategy="intent",
        decision={"connection": "a", "model": "classify"},
        evaluator={"connection": "b", "model": "review", "criteria": "Be brief"},
        max_cost_usd=1,
    )
    alias = cfg.aliases["test"]
    run = SimpleNamespace(
        alias=alias, messages=[{"role": "user", "content": "hello"}], cost=lambda: 0
    )

    def quote_for(name, model, payload, *, decision):
        assert payload["model"] == model
        assert not decision  # Both providers use chat completions.
        return (D("0.25") if name == "a" else D("0.125")), None

    def rank_budget(decision):
        return answer_budget(
            run,
            cfg=cfg,
            decision=decision,
            prompt="hello",
            registered={},
            rules=[],
            quote_for=quote_for,
        )

    before, pending = rank_budget(alias.decision)
    assert [call[3] for call in pending] == ["classifier", "evaluator"]
    assert before.max_cost_usd == 0.625

    run.cost = lambda: 0.125
    after, pending = rank_budget(None)
    assert [call[3] for call in pending] == ["evaluator"]
    assert after.max_cost_usd == 0.75
    assert alias.max_cost_usd == 1


async def test_private_rate_correction_requires_current_batch_preview(storage):
    import pytest
    from costs import reconcile
    from fastapi import HTTPException

    await seed(storage, Policy())
    now = int(time.time())
    async with db.AsyncSession(storage) as s, s.begin():
        workspace = await s.get(db.Workspace, "local")
        workspace.connection_ids = {"a": "c"}
        row = call(
            now,
            state="unknown",
            details={
                "units": {"input": 100, "output": 0},
                "options": {"tier": "batch"},
            },
        )
        key = row.id
        s.add(row)
        s.add(
            db.ModelOverride(
                owner="local", name="a", model="m", checked=now, data={"input_usd": 10}
            )
        )

    body = reconcile.Correction(
        reason="apply_private_rates",
        entries=[reconcile.Evidence(call_id=key, revision=1)],
    )

    async def submit():
        return await reconcile.correct(storage, "owner", "local", body)

    async def set_rate(amount):
        async with db.AsyncSession(storage) as s, s.begin():
            override = await s.get(db.ModelOverride, ("local", "a", "m"))
            override.data = {
                "input_usd": 10,
                "rates": [
                    {
                        "medium": "text",
                        "direction": "input",
                        "unit": "token",
                        "tier": "batch",
                        "usd": amount,
                    }
                ],
            }

    with pytest.raises(HTTPException, match="Set a private rate"):
        await submit()
    await set_rate(2)
    first = await submit()
    assert D(first.delta) == D("0.0002")
    body.confirm = first.confirm
    await set_rate(3)
    with pytest.raises(HTTPException, match="Proposal changed"):
        await submit()
    body.confirm = None
    second = await submit()
    assert D(second.delta) == D("0.0003")
    body.confirm = second.confirm
    assert (await submit()).calls == second.calls
    async with db.AsyncSession(storage) as s, s.begin():
        row = await s.get(CostCall, key)
        assert row.revision == 2
        assert row.usd == D(second.delta)
        row.state = "partial"
        row.details = {**row.details, "basis": "Provider evidence"}
    body.confirm = None
    body.entries[0].revision = 2
    with pytest.raises(HTTPException, match="cannot replace a reported charge"):
        await submit()


async def test_budget_sources_agree_on_nested_alias_balances(storage):
    from costs.balances import CallBalance, RetainedBalance

    await seed(storage, Policy())
    end = int(time.time()) // totals.DAY * totals.DAY
    start = end - totals.DAY
    cap = budget(scope="alias", owner="local", subject="nested")
    async with db.AsyncSession(storage) as s, s.begin():
        for values in (
            {"state": "reported", "usd": D("0.02")},
            {"state": "partial", "usd": D("0.01"), "reserved": D("0.04")},
            {"state": "local", "channel": "local", "usd": D("1")},
            {"state": "subscription", "channel": "subscription", "usd": D("2")},
        ):
            s.add(call(start, alias="root", alias_path=["root", "nested"], **values))
        s.add(
            call(start, alias="root", alias_path=["root"], state="reported", usd=D("3"))
        )
        s.add(
            call(
                end, alias="nested", alias_path=["nested"], state="reported", usd=D("4")
            )
        )

    async def amounts(source):
        async with db.AsyncSession(storage) as s:
            period = await source.load(s, cap, start, end)
            return period.spent, period.reserved, period.unresolved

    expected = (D("0.03"), D("0.04"), 1)
    assert await amounts(CallBalance()) == expected
    await totals.refresh(storage, end + 40 * totals.DAY)
    async with db.AsyncSession(storage) as s:
        assert not (await s.exec(select(CostCall).where(CostCall.created < end))).all()
    assert await amounts(RetainedBalance()) == expected


async def test_settlement_paths_keep_only_unresolved_reservations(storage):
    from costs.pricing import Receipt
    from costs.settlement import BudgetSettlement, JournalSettlement, pending

    await seed(storage, Policy())
    now = time.time()
    async with db.AsyncSession(storage) as s, s.begin():
        cap = budget(amount="1")
        s.add(cap)
        await s.flush()
        meter = SimpleNamespace(identity="owner")
        for state, amount, held in (
            ("unknown", None, D("0.10")),
            ("partial", D("0.03"), D("0.07")),
            ("partial", D("0.12"), D("0")),
            ("reported", D("0.03"), D("0")),
        ):
            item = call(now, details={"quote": "0.10"})
            assert await budgets.hold(s, meter, item, D("0.10")) is None
            await s.flush()
            locked = await pending(s, item.id)
            direct = BudgetSettlement(locked, s, "owner")
            journal = JournalSettlement(
                call(now, reserved=D("0.10"), details={"quote": "0.10"})
            )
            bill = Receipt(state, amount, {"basis": "test"}, D("0.01"))
            for settlement in (direct, journal):
                await settlement.apply(bill, {"total_tokens": 42}, False)
            assert await pending(s, item.id) is None
            assert item.reserved == held
            assert item.details == {"quote": "0.10", "basis": "test"}
            assert item.tokens == 42
            assert item.savings == D("0.01")
            for field in (
                "usd",
                "state",
                "reserved",
                "details",
                "tokens",
                "success",
                "savings",
            ):
                assert journal.parameters()["bill_" + field] == getattr(item, field)
        period = await budgets.balance(s, cap, now)
        assert period.spent == D("0.18")
        assert period.reserved == D("0.17")
        assert period.unresolved == 3


async def test_journal_correction_preserves_explicit_receipts(storage):
    from costs import reconcile

    await seed(storage, Policy())
    now = time.time()
    trace = "f" * 32
    existing = {"state": "reported", "usd": "0.04", "basis": "Provider evidence"}
    data = {
        "attempts": [
            {"dispatched": True, "usage_estimate_usd": 0.01},
            {"dispatched": True, "cost": {"state": "estimated", "usd": "0"}},
            {"dispatched": True, "cost": existing},
            {"dispatched": False, "usage_estimate_usd": 99},
        ],
        "auxiliary": [
            {"dispatched": True},
            {"dispatched": True, "cost": {"state": "subscription", "usd": None}},
            {"dispatched": True, "cost": {"state": "unknown", "usd": None}},
            {"dispatched": True, "usage_estimate_usd": 99},
        ],
    }
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(
            db.RequestLog(
                trace_id=trace,
                owner="local",
                token_id="test",
                scope="app",
                requested="m",
                created=now,
                data=data,
            )
        )
    changes = {
        trace: [
            call(
                now,
                role="classifier",
                source="simulation",
                state="reported",
                usd=D("0.02"),
            ),
            call(now, role="evaluator", state="free", usd=D("0")),
        ]
    }
    async with db.AsyncSession(storage) as s, s.begin():
        await reconcile.update_journal(s, "other", changes)
        assert (await s.get(db.RequestLog, trace)).data == data
        await reconcile.update_journal(s, "local", changes)
    async with db.AsyncSession(storage) as s:
        saved = (await s.get(db.RequestLog, trace)).data
    assert saved["usage_estimate_usd"] == 0.06
    assert saved["cost"] == {
        "usd": "0.06",
        "calls": 6,
        "metered": 5,
        "unresolved": 1,
        "subscription": 1,
        "local": 0,
    }
    attempts = saved["attempts"]
    assert attempts[0]["usage_estimate_usd"] == 0.02
    assert attempts[1]["cost"] == {"state": "estimated", "usd": "0"}
    assert attempts[2]["cost"] == existing
    assert "cost" not in attempts[3]
    assert saved["auxiliary"][0]["cost"]["state"] == "free"


async def test_rejection_releases_only_unbilled_holds(storage):
    import httpx

    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(budget())
    responses = iter(
        [
            httpx.Response(status, json={"error": {"message": "rejected"}})
            for status in (400, 422, 429)
        ]
        + [
            httpx.Response(
                400,
                json={
                    "error": "failed",
                    "usage": {
                        "prompt_tokens": 3,
                        "completion_tokens": 5,
                        "total_tokens": 8,
                    },
                },
            ),
            httpx.Response(
                400, content=b"{", headers={"content-type": "application/json"}
            ),
            httpx.Response(500, json={"error": "failed"}),
        ]
    )

    async def send(request):
        if request.method == "GET":
            return provider([])(request)
        return next(responses)

    with TestClient(make(storage, send), headers=TRACE) as client:
        for status in (400, 422, 429, 400, 400, 500):
            response = client.post(CHAT, json={**DIRECT, "model": "a/m"})
            assert response.json()["error"]["provider_status"] == status, response.text
    async with db.AsyncSession(storage) as s:
        rows = (await s.exec(select(CostCall).order_by(CostCall.created))).all()
        assert len(rows) == 6
        for row in rows[:3]:
            assert row.state == "free"
            assert row.usd == row.reserved == 0
            assert not row.success
        assert rows[3].usd > 0
        assert rows[3].reserved == 0
        assert all(row.state == "unknown" and row.reserved > 0 for row in rows[4:])
        period = (await s.exec(select(CostPeriod))).one()
        assert period.unresolved == 2
        assert period.reserved == sum(row.reserved for row in rows[4:])
        assert period.spent == rows[3].usd

"""Budget admission against mock counting and inference endpoints."""

import asyncio
import json
from decimal import Decimal

import httpx
import pytest
from costs import controls
from costs.models import CostBudget, CostCall, CostPeriod
from fastapi.testclient import TestClient
from observability.telemetry import PHASES
from sqlmodel import select
from storage import database as db
from test_native_api import (
    ANTHROPIC_COUNT,
    AUTH,
    CLAUDE,
    MSG,
    OPENAI,
    OPENAI_COUNT,
    RESP,
    make,
    setup_native,
    upstream,
)


async def configure(storage, mode, limit="0.1", margin=10):
    await setup_native(storage, limit=limit)
    async with db.AsyncSession(storage) as s, s.begin():
        cap = (await s.exec(select(CostBudget))).one()
        cap.token_counting = mode
        cap.safety_margin_pct = margin


async def check_count_timing(storage, expected):
    async with db.AsyncSession(storage) as session:
        row = (await session.exec(select(db.RequestLog))).one()
    names = [step["name"] for step in row.monitor["steps"] if step["name"] in PHASES]
    assert names.count("token_counting") == int(expected)
    if expected:
        phases = [name for name in names if name in {"admission", "token_counting"}]
        assert phases == ["admission", "token_counting", "admission"]


@pytest.mark.parametrize(
    ("mode", "limit", "requests", "status"),
    [
        ("estimated", "0.1", [OPENAI], 200),
        ("estimated", "0.00005", [], 429),
        ("accurate", "0.1", [OPENAI_COUNT, OPENAI], 200),
        ("adaptive", "0.1", [OPENAI], 200),
        ("adaptive", "0.00005", [OPENAI_COUNT, OPENAI], 200),
        ("adaptive", "0.00004", [OPENAI_COUNT], 429),
    ],
)
async def test_counting(storage, mode, limit, requests, status):
    await configure(storage, mode, limit)
    calls = []

    def send(req):
        if req.method == "POST":
            calls.append(req.url.path)
        return upstream(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        resp = client.post(OPENAI, json=RESP)
        assert resp.status_code == status, resp.text
        assert calls == requests
    if status == 200:
        await check_count_timing(storage, OPENAI_COUNT in calls)
    async with db.AsyncSession(storage) as s:
        rows = (await s.exec(select(CostCall))).all()
        if status == 429:
            assert not rows
            return
        assert len(rows) == 1
        assert rows[0].usd == Decimal("0.000005")
        if OPENAI_COUNT in calls:
            assert rows[0].details["input_bound"] == 13
            assert Decimal(rows[0].details["quote"]) == Decimal("0.000045")
        assert (await s.exec(select(CostPeriod))).one().reserved == 0
        token = await s.get(db.ApiToken, db.digest("air_test"))
        assert token.activity["requests"] == 1


async def test_claude_margin(storage):
    await configure(storage, "accurate", margin=50)
    calls = []

    async def send(req):
        if req.method == "POST":
            calls.append(req.url.path)
            async with db.AsyncSession(storage) as s, s.begin():
                await s.exec(select(CostBudget).with_for_update(nowait=True))
                rows = (await s.exec(select(CostCall))).all()
                if req.url.path == ANTHROPIC_COUNT:
                    assert not rows
                else:
                    assert rows[0].reserved == Decimal("0.000086")
        return upstream(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        r = client.post(CLAUDE, json=MSG)
        assert r.status_code == 200, r.text
    assert calls == [ANTHROPIC_COUNT, CLAUDE]
    await check_count_timing(storage, True)


@pytest.mark.parametrize("target", ["test", "a/m"])
async def test_adaptive_chat(storage, target):
    from test_alias_execution import CHAT, provider
    from test_routing import update_alias

    await configure(storage, "adaptive", "0.00005", margin=0)
    await update_alias(storage, targets=[{"connection": "a", "model": "m"}])
    calls = []

    def send(req):
        if req.method == "GET":
            return upstream(req)
        calls.append(req.url.path)
        if req.url.path == OPENAI_COUNT:
            assert json.loads(req.content)["input"] == MSG["messages"]
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 18}
            )
        return provider([])(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        r = client.post(CHAT, json={**MSG, "model": target})
        assert r.status_code == 200, r.text
        assert calls == [OPENAI_COUNT, CHAT]


@pytest.mark.parametrize(
    ("mode", "limit", "status"),
    [("accurate", "0.1", 200), ("adaptive", "0.00005", 429)],
)
async def test_count_failure_uses_local_bound(storage, mode, limit, status):
    await configure(storage, mode, limit)
    calls = []

    def send(req):
        if req.method == "POST":
            calls.append(req.url.path)
        if req.url.path == OPENAI_COUNT:
            return httpx.Response(503, json={"error": "private"})
        return upstream(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        r = client.post(OPENAI, json=RESP)
        assert r.status_code == status, r.text
        assert "private" not in r.text
    assert calls == ([OPENAI_COUNT, OPENAI] if status == 200 else [OPENAI_COUNT])
    if status == 200:
        await check_count_timing(storage, True)


async def test_overlap(storage):
    from test_costs import budget

    await configure(storage, "accurate", margin=0)
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(
            budget(
                owner="local",
                scope="workspace",
                subject="local",
                token_counting="accurate",
                safety_margin_pct=25,
            )
        )
    calls = []

    def send(req):
        if req.method == "POST":
            calls.append(req.url.path)
        return upstream(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        assert client.post(OPENAI, json=RESP).is_success
    assert calls == [OPENAI_COUNT, OPENAI]
    async with db.AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        assert row.details["safety_margin_pct"] == 25
        assert row.details["input_bound"] == 14


async def test_older_client_edit(storage):
    who = "abc123"
    async with db.AsyncSession(storage) as s, s.begin():
        ws = await s.get(db.Workspace, "local")
        ws.identity = who
        ws.registered_at = 1
    body = controls.BudgetPolicy(
        scope="workspace",
        subject="local",
        period="day",
        mode="enforce",
        limit_usd="1",
        token_counting="accurate",
        safety_margin_pct=25,
    )
    item = await controls.save(storage, who, "local", body)
    edit = controls.BudgetEdit(
        **{
            k: getattr(item, k)
            for k in controls.BudgetEdit.model_fields
            if k not in ("token_counting", "safety_margin_pct")
        }
    )
    saved = await controls.save(storage, who, "local", edit, item.id)
    assert saved.token_counting == "accurate"
    assert saved.safety_margin_pct == 25


async def test_count_race_rechecks_remaining_funds(storage):
    await configure(storage, "adaptive", "0.00005")
    barrier = asyncio.Barrier(2)
    blocked = asyncio.Event()
    calls = []

    async def send(req):
        if req.method == "POST":
            calls.append(req.url.path)
        if req.url.path == OPENAI_COUNT:
            await asyncio.wait_for(barrier.wait(), 4)
        if req.url.path == OPENAI:
            await asyncio.wait_for(blocked.wait(), 8)
        return upstream(req)

    transport = httpx.ASGITransport(app=make(storage, send))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", headers=AUTH
    ) as client:

        async def submit():
            resp = await client.post(OPENAI, json=RESP)
            if resp.status_code == 429:
                blocked.set()
            return resp.status_code

        results = await asyncio.gather(submit(), submit())
    assert sorted(results) == [200, 429]
    assert calls.count(OPENAI_COUNT) == 2
    assert calls.count(OPENAI) == 1


@pytest.mark.parametrize("value", [-1, 101, 1.5, True])
def test_invalid_margin(value):
    with pytest.raises(ValueError, match="safety_margin_pct"):
        controls.BudgetPolicy(
            scope="workspace",
            subject="local",
            period="day",
            mode="enforce",
            limit_usd="1",
            safety_margin_pct=value,
        )


async def test_tracking_never_counts(storage):
    await configure(storage, "accurate", "0.00001")
    async with db.AsyncSession(storage) as s, s.begin():
        cap = (await s.exec(select(CostBudget))).one()
        cap.mode = "track"
    calls = []

    def send(req):
        if req.method == "POST":
            calls.append(req.url.path)
        return upstream(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        assert client.post(OPENAI, json=RESP).is_success
    assert calls == [OPENAI]


@pytest.mark.parametrize("protocol", ["chat", "responses", "messages"])
def test_custom_endpoint_never_counts(protocol):
    from completion_pipeline.counting import supported
    from config.settings import Provider

    provider = Provider(base_url="https://example.com/v1")
    assert not supported(provider, protocol, {})


async def test_adaptive_claude_skips_count_when_estimate_fits(storage):
    await configure(storage, "adaptive", margin=0)
    calls = []

    def send(req):
        if req.method == "POST":
            calls.append(req.url.path)
        return upstream(req)

    with TestClient(make(storage, send), headers=AUTH) as client:
        reply = client.post(CLAUDE, json=MSG)
        assert reply.status_code == 200, reply.text
    assert calls == [CLAUDE]
    await check_count_timing(storage, False)

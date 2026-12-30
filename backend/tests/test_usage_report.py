from decimal import Decimal

import pytest
from fastapi import HTTPException
from identity.token_policy import Policy
from storage import database as db
from test_costs import call
from test_playground import signed_in
from test_routing import seed

PATH = "/api/workspace/usage"


def test_usage_workspace_contract(storage):
    with signed_in(storage) as (client, _):
        response = client.get(PATH)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["total"]["requests"] == 0
        for query in ("rows=secret", "workspace_id=foreign", "page=0", "period=90d"):
            assert client.get(PATH + "?" + query).status_code == 422


async def test_usage_report_counts_traces_once_and_scopes_costs(storage):
    from costs.usage import UsageFilters, report

    await seed(storage, Policy())
    now = 1800000000
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(
            db.PlaygroundChat(
                id="chat",
                owner="local",
                author="person",
                title=b"hidden",
                updated=now,
                head="",
                turns=1,
            )
        )
        for i in range(2):
            s.add(
                call(
                    now - 5,
                    trace_id="a" * 32,
                    ordinal=i,
                    usd=Decimal("0.25"),
                    state="reported",
                    tokens=10,
                    chat_id="chat",
                    details={"units": {"input": 7, "output": 3, "cache_read": 2}},
                    savings=Decimal("0.01"),
                )
            )
        s.add(call(now - 20, model="other", state="unknown"))
        s.add(call(now - 20, benchmark=True, usd=Decimal(50)))
        s.add(call(now - 32 * 86400, usd=Decimal(90)))

    async def read(**kwargs):
        return await report(storage, "owner", "local", UsageFilters(**kwargs), now=now)

    data = await read(rows="project", columns="model")
    assert data.total.requests == 2 and data.total.calls == 3
    assert data.total.tokens == 20 and data.total.cached == 4
    assert data.total.hits == 2 and data.total.unpriced == 1
    assert Decimal(data.total.cost) == Decimal("0.50")
    assert Decimal(data.total.saved) == Decimal("0.02")
    assert {(r.label, r.column) for r in data.cells} == {("app", "m"), ("app", "other")}
    assert data.chats[0].requests == 1 and data.chats[0].label == "chat"
    assert data.users[0].active == 1 and data.users[0].median == 0.5
    assert data.recent[0].label == "a" * 32 and data.recent[0].calls == 2
    assert "person" not in data.model_dump_json()
    filtered = await read(model="other", project="app")
    assert filtered.total.cost is None and filtered.total.tokens is None
    assert not filtered.chats and not filtered.users
    assert (
        await read(chat_id="chat", token="test", operation="chat", provider="test")
    ).total.calls == 2
    assert (await read(mode="evaluation")).total.requests == 1
    with pytest.raises(HTTPException, match="Workspace not found"):
        await report(storage, "outsider", "local", UsageFilters())


def test_usage_from_playground_receipt(storage):
    from test_playground import SEND, submission

    with signed_in(storage) as (client, token):
        response = client.post(SEND, json=submission(token))
        assert response.status_code == 200
        chat = response.headers["x-playground-chat"]
        report = client.get(
            PATH, params={"chat_id": chat, "columns": "period", "interval": "week"}
        )
        assert report.status_code == 200
        body = report.json()
        assert body["recent"][0]["label"] == response.headers["x-ai-trace-id"]
        assert body["chats"][0]["label"] == chat
        assert body["total"]["input_tokens"] == 3
        assert body["total"]["output_tokens"] == 5
        assert body["users"][0]["active"] == 1
        assert "A private prompt" not in report.text
        assert "air_" not in report.text and "fixture-secret" not in report.text


async def test_usage_pagination_and_group_limit(storage):
    from costs.usage import UsageFilters, report

    await seed(storage, Policy())
    now = 1800000000
    async with db.AsyncSession(storage) as s, s.begin():
        for i in range(1001):
            s.add(call(now - i, model=f"m-{i}", trace_id=f"{i:032x}"))
    first = await report(storage, "owner", "local", UsageFilters(), now=now)
    assert first.total.requests == 1001 and first.truncated
    assert len(first.cells) == 1000
    assert first.more and len(first.recent) == 25
    last = await report(storage, "owner", "local", UsageFilters(page=41), now=now)
    assert not last.more and last.recent[0].label == f"{1000:032x}"


def test_usage_requires_workspace_activity_permission(storage):
    from test_account_members import team

    with team(storage, "member", "billing") as (_, _, owner, member, billing):
        assert owner.get(PATH).status_code == 200
        assert member.get(PATH).status_code == 200
        assert billing.get(PATH).status_code == 403

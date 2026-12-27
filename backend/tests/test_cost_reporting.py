"""Isolation and retention boundaries for cost reports, budgets and exports."""

import asyncio
import csv
import io
import time
from decimal import Decimal

import pytest
from costs import calls, controls, reconcile, totals
from costs.balances import CallBalance
from costs.totals import DAY, MISSING, CostFilters
from fastapi import HTTPException
from identity.token_policy import Policy
from pydantic import ValidationError
from sqlalchemy import text
from storage import database as db
from test_costs import call
from test_routing import seed


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"limit_usd": "0"}, "positive USD"),
        ({"subject": "token\nname"}, "valid budget target"),
        ({"provider": "openai"}, "only to model budgets"),
    ],
)
def test_token_budgets_reject_invalid_scope_or_limit(overrides, message):
    body = {
        "scope": "token",
        "subject": "t",
        "period": "day",
        "mode": "enforce",
        "limit_usd": "1",
    }
    with pytest.raises(ValidationError, match=message):
        controls.BudgetPolicy.model_validate({**body, **overrides})


async def test_cost_management_checks_workspace_access_before_editing(storage):
    await seed(storage, Policy())
    owner = "a" * 32
    outsider = "b" * 32
    async with db.AsyncSession(storage) as session, session.begin():
        workspace = await session.get(db.Workspace, "local")
        workspace.identity = owner
    policy = controls.BudgetPolicy(
        scope="workspace",
        subject="local",
        period="month",
        mode="enforce",
        limit_usd="1",
    )
    with pytest.raises(HTTPException, match="Workspace not found") as exc:
        await controls.get(storage, outsider, "local")
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException, match="Workspace not found"):
        await controls.save(storage, outsider, "local", policy)
    with pytest.raises(HTTPException, match="Provide a budget policy") as missing:
        await controls.save(storage, owner, "local")
    assert missing.value.status_code == 422
    assert not (await controls.get(storage, owner, "local")).budgets

    with pytest.raises(HTTPException, match="Workspace not found"):
        await reconcile.statements(storage, outsider, "local")
    with pytest.raises(HTTPException, match="Statement not found") as delete:
        await reconcile.statements(storage, owner, "local", key="f" * 32)
    assert delete.value.status_code == 404


async def test_null_provider_filter_and_token_names_are_consistent_across_rollups(
    storage,
):
    await seed(storage, Policy())
    today = int(time.time()) // DAY * DAY
    async with db.AsyncSession(storage) as session, session.begin():
        token = await session.get(db.ApiToken, db.digest("air_test"))
        token.label = "Monthly report"
        session.add(
            call(today - 1, provider=None, state="reported", usd=Decimal("0.25"))
        )
        session.add(
            call(today - 2, provider="openai", state="reported", usd=Decimal(1))
        )
    filters = CostFilters(period="7d", group="token", provider=MISSING)

    async def summary():
        return await totals.report(storage, "owner", "local", filters, now=today)

    result = await summary()
    assert result.current.calls == 1
    assert Decimal(result.current.known) == Decimal("0.25")
    assert [(group.id, group.name) for group in result.groups] == [
        ("test", "Monthly report")
    ]
    await totals.refresh(storage, today)
    assert (await summary()).groups == result.groups


async def test_refresh_leaves_a_locked_cost_bucket_for_the_next_worker(storage):
    await seed(storage, Policy())
    today = int(time.time()) // DAY * DAY
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(call(today - 1, state="reported", usd=Decimal(1)))
    bucket = text(
        "SELECT data IS NULL FROM costbucket WHERE owner='local' "
        "AND bucket=:start AND span=86400 FOR UPDATE"
    )
    params = {"start": today - DAY}
    async with storage.begin() as connection:
        assert await connection.scalar(bucket, params) is True
        await asyncio.wait_for(totals.refresh(storage, today), timeout=10)
        assert await connection.scalar(bucket, params) is True
    await totals.refresh(storage, today)
    async with storage.begin() as connection:
        assert await connection.scalar(bucket, params) is False


async def test_reports_with_no_workspaces_cannot_read_other_owners(storage):
    await seed(storage, Policy())
    now = int(time.time())
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(call(now - 1, state="reported", usd=Decimal(1)))
        await session.flush()
        assert await totals.read(session, [], CostFilters(), now - DAY, now) == []
        balance = CallBalance()
        owners = db.owned_workspaces("owner")
        with pytest.raises(ValueError, match="Account scope"):
            await balance.amounts(
                session,
                owners,
                {"account": "owner"},
                now - DAY,
                now,
            )


async def test_cost_download_is_complete_or_rejected_and_escapes_formulas(
    storage, monkeypatch
):
    await seed(storage, Policy())
    now = int(time.time())
    async with db.AsyncSession(storage) as session, session.begin():
        for n, model in enumerate([" =1+2", "@SUM(1,2)", "normal"]):
            session.add(
                call(now - n - 1, model=model, state="reported", usd=Decimal(1))
            )
    filters = CostFilters(period="7d")

    async def export():
        return await calls.list_calls(storage, "owner", "local", filters, download=True)

    monkeypatch.setattr(calls, "MAX_CSV", 3)
    response = await export()
    rows = list(csv.DictReader(io.StringIO(response.body.decode())))
    assert [row["model"] for row in rows] == ["' =1+2", "'@SUM(1,2)", "normal"]
    assert response.headers["cache-control"] == "no-store"
    monkeypatch.setattr(calls, "MAX_CSV", 2)
    with pytest.raises(HTTPException, match="Narrow your filters") as exc:
        await export()
    assert exc.value.status_code == 422


async def test_retained_aggregates_cannot_be_exported_as_individual_calls(storage):
    now = int(time.time())
    filters = CostFilters(period="custom", start=now - 40 * DAY, end=now)
    assert filters.dates(now) == (now - 40 * DAY, now)
    with pytest.raises(HTTPException, match="35 days") as exc:
        await calls.list_calls(storage, "owner", "local", filters, download=True)
    assert exc.value.status_code == 422
    wide = CostFilters(period="custom", start=now - 401 * DAY, end=now)
    with pytest.raises(HTTPException, match="400 days"):
        wide.dates(now)


async def test_cost_history_covers_the_full_retention_window(storage):
    now = int(time.time())
    owner = "a" * 32
    async with db.AsyncSession(storage) as session, session.begin():
        workspace = await session.get(db.Workspace, "local")
        workspace.identity = owner
        workspace.registered_at = now - 400 * DAY
    report = await totals.report(storage, owner, "local", CostFilters(), now=now)
    assert report.history_since == totals.calendar_floor(now)

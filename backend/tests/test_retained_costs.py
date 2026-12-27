"""Deleting a workspace must not reduce organization spend or budget usage."""

import json
import time
from decimal import Decimal
from types import SimpleNamespace

from costs import controls, retention, totals
from costs.models import CostCall
from costs.totals import DAY, HOUR, refresh
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_account import account, create, headers, remove
from test_account_members import person, team
from test_workspace import ISSUER, IdP, app

ROOT = "/api/account/costs"


async def charge(storage, space, at, amount, provider="openai", *, state="reported"):
    async with AsyncSession(storage) as s, s.begin():
        s.add(
            CostCall(
                owner=space["id"],
                trace_id=f"{at:032x}",
                ordinal=0,
                role="answer",
                created=at,
                token_id="app",
                provider=provider,
                channel="api",
                model="m",
                operation="chat",
                source="api",
                state=state,
                usd=Decimal(amount),
                reserved=Decimal("0.20") if state == "partial" else Decimal(0),
                details={"request": "private content"},
            )
        )


async def test_deleted_and_live_workspaces_share_one_account_report(storage):
    idp = IdP()
    with app(storage, idp) as c, app(storage, idp) as other:
        person(c, idp, "alice")
        person(other, idp, "bob")
        live = account(c)["workspaces"][0]
        old = create(c, "Notebook")
        now = int(time.time())
        yesterday = now // DAY * DAY - DAY
        await charge(storage, old, yesterday, "1.75")
        await refresh(storage, now)
        await charge(storage, old, now, "0.37", "google", state="partial")
        await charge(storage, live, now - 1, "0.08")
        params = {"period": "7d", "group": "workspace"}
        before = c.get(ROOT, params=params).json()
        assert Decimal(before["current"]["known"]) == Decimal("2.20")
        assert remove(c, old).status_code == 204
        after = c.get(ROOT, params=params).json()
        assert after["current"] == before["current"]
        assert after["days"] == before["days"]
        assert not after["incomplete"]
        groups = {g["id"]: g for g in after["groups"]}
        assert groups[old["id"]]["name"] == "Notebook (deleted)"
        assert groups[old["id"]]["current"]["calls"] == 2
        assert groups[live["id"]]["current"]["calls"] == 1
        filters = {**params, "workspace_id": old["id"], "provider": "google"}
        selected = c.get(ROOT, params=filters)
        assert selected.status_code == 200
        assert Decimal(selected.json()["current"]["known"]) == Decimal("0.37")
        assert other.get(ROOT, params=filters).status_code == 404
        assert other.get(ROOT, params=params).json()["groups"] == []
        assert (
            c.get("/api/workspace/costs", params={"period": "7d"}).json()["current"][
                "calls"
            ]
            == 1
        )
        assert c.get(ROOT + "/calls", params=params).json()["incomplete"]
        assert c.get(ROOT, params={**params, "trace_id": f"{now:032x}"}).json()[
            "incomplete"
        ]
        assert c.get(
            ROOT,
            params={
                "period": "custom",
                "start": yesterday + 1,
                "end": yesterday + HOUR,
            },
        ).json()["incomplete"]
        # Individual requests are removed even though their totals survive.
        assert (
            c.get(ROOT + "/calls", params={"period": "7d"}).json()["items"][0][
                "trace_id"
            ]
            == f"{now-1:032x}"
        )
        await refresh(storage, now + 450 * DAY)
        assert c.get(ROOT, params=filters).status_code == 404


async def test_rebuilding_budgets_counts_deleted_spend_exactly_once(
    storage, monkeypatch
):
    idp = IdP()
    with app(storage, idp) as c, app(storage, idp) as other:
        person(c, idp, "alice")
        person(other, idp, "bob")
        space = create(c, "Temporary")
        now = int(time.time())
        # Hold the accounting clock steady across the hourly boundary.
        monkeypatch.setattr(controls, "time", SimpleNamespace(time=lambda: now))
        await charge(storage, space, now, "1.75", state="partial")
        await charge(storage, space, now // HOUR * HOUR - 10, "0.25", "google")
        url = ROOT + "/budgets"
        body = {
            "scope": "account",
            "period": "hour",
            "mode": "enforce",
            "limit_usd": "3",
        }

        def budget(client, **fields):
            r = client.post(url, headers=headers(client), json={**body, **fields})
            assert r.status_code == 201, r.text
            return r.json()

        original = budget(c)
        assert remove(c, space).status_code == 204
        assert c.get(url).json()["budgets"] == [original]
        assert Decimal(budget(other)["spent"]) == 0
        scoped = budget(c, scope="provider", subject="openai")
        assert Decimal(scoped["spent"]) == Decimal("1.75")
        assert scoped["unresolved"] == 1 and Decimal(scoped["reserved"]) == Decimal(
            "0.20"
        )
        rebuilt = c.put(
            url + "/" + original["id"],
            headers=headers(c),
            json={
                **body,
                "revision": original["revision"],
                "period": "month",
                "period_count": 12,
            },
        )
        assert rebuilt.status_code == 200, rebuilt.text
        expected = (
            Decimal(2)
            if rebuilt.json()["start"] <= now // HOUR * HOUR - 10
            else Decimal("1.75")
        )
        assert Decimal(rebuilt.json()["spent"]) == expected
        assert Decimal(budget(c)["spent"]) == Decimal("1.75")


async def test_account_reports_identify_deleted_workspaces_and_exclude_raw_exports(
    storage,
):
    with team(storage, "billing") as (org, _, owner, billing):
        old = create(owner, "Archived")
        now = int(time.time())
        day = now // DAY * DAY
        await charge(storage, old, day - 4 * HOUR, "1.15")
        await charge(storage, old, day - 2 * DAY, "0.75")
        await charge(storage, old, day - 60 * DAY, "2.50")
        await refresh(storage, now)
        assert remove(owner, old).status_code == 204
        q = {"period": "custom", "start": day - DAY, "end": day}
        report = billing.get(ROOT, params=q).json()
        assert report["retained_workspaces"] == {old["id"]: "Archived (deleted)"}
        assert Decimal(report["current"]["known"]) == Decimal("1.15")
        assert Decimal(report["previous"]["known"]) == Decimal("0.75")
        assert not report["incomplete"]
        assert (
            owner.get("/api/workspace/costs", params=q).json()["retained_workspaces"]
            == {}
        )
        hourly = {**q, "start": day - 5 * HOUR, "end": day - 3 * HOUR}
        assert billing.get(ROOT, params=hourly).json()["current"]["calls"] == 1
        assert (
            billing.get(
                ROOT, params={**hourly, "start": day - 3 * HOUR, "end": day}
            ).json()["current"]["calls"]
            == 0
        )
        params = {**q, "workspace_id": old["id"]}
        exported = billing.get(ROOT + "/export", params=params)
        assert exported.status_code == 422
        assert "deleted" in exported.json()["detail"]
        all_rows = billing.get(ROOT + "/export", params=q)
        assert all_rows.status_code == 200 and len(all_rows.text.splitlines()) == 1
        assert (
            owner.get(ROOT, params={**q, "start": day - 65 * DAY}).json()["current"][
                "calls"
            ]
            == 3
        )
        async with AsyncSession(storage) as s:
            retained = (await s.exec(select(db.RetainedCost))).all()
            owning_team = await s.scalar(
                select(db.Organization.id).where(db.Organization.public_id == org["id"])
            )
            assert {row.organization for row in retained} == {owning_team}
            for row in retained:
                values = json.dumps(row.data)
                for private in (
                    "private content",
                    "trace_id",
                    "chat_id",
                    "turn_id",
                    "job_id",
                ):
                    assert private not in values
            other = await s.scalar(
                select(db.Membership.organization).where(
                    db.Membership.identity == db.identity(ISSUER, "owner"),
                    db.Membership.organization != owning_team,
                )
            )
            assert other is not None
        report = await totals.report(
            storage, other, None, totals.CostFilters(period="7d")
        )
        assert not report.retained_workspaces


async def test_deleted_workspace_stays_identifiable_across_empty_periods(storage):
    idp = IdP()
    with app(storage, idp) as c:
        person(c, idp, "alice")
        old = create(c, "Testing")
        day = int(time.time()) // DAY * DAY
        await charge(storage, old, day - 3 * DAY + HOUR, "0.25")
        assert remove(c, old).status_code == 204

        # A comparison row must drill into retained totals even when the
        # deleted workspace has no calls in the current period.
        query = {
            "period": "custom",
            "group": "workspace",
            "start": day - 2 * DAY,
            "end": day - DAY,
        }
        report = c.get(ROOT, params=query).json()
        assert report["current"]["calls"] == 0
        assert report["previous"]["calls"] == 1
        label = {old["id"]: "Testing (deleted)"}
        assert report["retained_workspaces"] == label
        assert report["groups"][0]["name"] == label[old["id"]]

        # Changing the dates keeps the selected workspace filter meaningful.
        query.update(workspace_id=old["id"], start=day - DAY, end=day)
        empty = c.get(ROOT, params=query).json()
        assert empty["retained_workspaces"] == label
        assert not empty["groups"] and not empty["incomplete"]


async def test_deletion_closes_the_last_hour_but_earlier_subhour_ranges_are_incomplete(
    storage, monkeypatch
):
    idp = IdP()
    with app(storage, idp) as c:
        person(c, idp, "alex")
        old = create(c, "Before lunch")
        yesterday = int(time.time()) // DAY * DAY - DAY
        cutoff = yesterday + 10 * HOUR + 1800
        monkeypatch.setattr(retention, "time", SimpleNamespace(time=lambda: cutoff))
        await charge(storage, old, cutoff - 60, "0.75")
        assert remove(c, old).status_code == 204

        def report(end):
            params = {"period": "custom", "start": yesterday, "end": end}
            return c.get(ROOT, params=params).json()

        assert report(cutoff - 30)["incomplete"]
        assert report(cutoff - 30)["current"]["calls"] == 0
        after = report(cutoff + 30)
        assert after["current"]["calls"] == 1
        assert not after["incomplete"]

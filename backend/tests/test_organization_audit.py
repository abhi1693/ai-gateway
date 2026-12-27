"""Organization history is scoped, attributable and free of credential material."""

import json

from sqlalchemy import text
from test_account import account, create, headers, remove
from test_account_members import ROOT, accept, invite, members, person, shared, team
from test_workspace import PROVIDER, IdP, app


def history(c, org, **params):
    response = c.get(f"{ROOT}/{org['id']}/audit", params=params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_history_is_paginated_and_private_to_managers(storage):
    with team(storage, "admin", "member", "billing") as (
        org,
        _,
        owner,
        admin,
        member,
        billing,
    ):
        path = f"{ROOT}/{org['id']}/audit"
        for c in (billing, member):
            assert c.get(path).status_code == 403
        assert owner.get(path, params={"limit": 101}).status_code == 422
        first = history(owner, org, limit=2)
        second = history(admin, org, before=first["next"], limit=10)
        assert len(first["items"]) == 2
        assert first["next"] == first["items"][-1]["id"]
        assert second["next"] is None
        assert [event["action"] for event in first["items"] + second["items"]] == [
            "member_joined",
            "invitation_created",
            "member_joined",
            "invitation_created",
            "member_joined",
            "invitation_created",
            "team_created",
        ]
        assert first["items"][0]["actor"] == "Billing3"
        assert first["items"][0]["after"] == "billing"
        assert first["items"][1]["actor"] == "Owner"
        private = shared(owner, "Another")
        foreign = f"{ROOT}/{private['id']}/audit"
        assert admin.get(foreign).status_code == 404
        assert owner.get(foreign, params={"before": first["next"]}).status_code == 404
        assert len(history(owner, private)["items"]) == 1


def test_history_keeps_actor_and_target_after_leaving_and_omits_secrets(storage):
    with team(storage, "admin", "member") as (org, _, owner, admin, member):
        base = f"{ROOT}/{org['id']}"
        target = members(owner, org)["Member2"]
        member_path = base + "/members/" + target["id"]
        assert (
            admin.put(
                member_path, headers=headers(admin), json={"role": "owner"}
            ).status_code
            == 403
        )
        code = invite(owner, org, email="somebody@example.test").json()
        assert (
            owner.delete(
                base + "/invitations/" + code["id"], headers=headers(owner)
            ).status_code
            == 204
        )
        assert accept(member, code["token"]).status_code == 404
        assert (
            admin.put(
                member_path, headers=headers(admin), json={"role": "billing"}
            ).status_code
            == 200
        )
        assert admin.delete(member_path, headers=headers(admin)).status_code == 204
        assert (
            admin.put(base, headers=headers(admin), json={"name": "Studio"}).status_code
            == 200
        )
        me = members(admin, org)["Owner"]
        partner = members(owner, org)["Admin1"]
        assert (
            owner.post(
                base + "/transfer",
                headers=headers(owner),
                json={"member_id": partner["id"]},
            ).status_code
            == 204
        )
        assert (
            owner.delete(
                base + "/members/" + me["id"], headers=headers(owner)
            ).status_code
            == 204
        )
        events = history(admin, org)["items"]
        assert [e["action"] for e in events[:7]] == [
            "member_left",
            "ownership_transferred",
            "account_renamed",
            "member_removed",
            "member_role_changed",
            "invitation_revoked",
            "invitation_created",
        ]
        assert events[0]["actor"] == "Owner" and events[0]["actor_id"] == me["id"]
        assert events[1]["target_id"] == partner["id"]
        assert events[2]["before"] == "Acme" and events[2]["after"] == "Studio"
        assert (
            events[3]["target_id"] == target["id"] and events[3]["label"] == "Member2"
        )
        assert (events[4]["before"], events[4]["after"]) == ("member", "billing")
        assert len(events) == 12
        for secret in (code["token"], code["email"], account(admin)["csrf_token"]):
            assert secret not in json.dumps(events)


def test_history_tracks_workspace_access_and_budgets_without_credentials(storage):
    with team(storage, "billing") as (org, space, owner, billing):
        temporary = create(owner, "Draft")
        edit = {"name": "Research", "version": temporary["version"]}
        path = "/api/account/workspaces/" + temporary["id"]
        changed = owner.put(path, headers=headers(owner), json=edit)
        assert changed.status_code == 200
        assert remove(owner, changed.json(), name="Wrong").status_code == 409
        assert remove(owner, changed.json()).status_code == 204
        provider = "/api/workspace/providers/first"
        assert (
            owner.post(
                provider,
                headers=headers(owner),
                json={**PROVIDER, "api_key": "secret-provider-key"},
            ).status_code
            == 200
        )
        tokens = "/api/workspace/tokens"
        token = owner.post(
            tokens, headers=headers(owner), json={"name": "My app"}
        ).json()
        token_path = tokens + "/" + token["id"]
        rotated = owner.post(token_path + "/rotate", headers=headers(owner)).json()
        assert owner.delete(token_path, headers=headers(owner)).status_code == 200
        url = "/api/account/costs/budgets"
        body = {
            "scope": "account",
            "period": "month",
            "mode": "enforce",
            "limit_usd": "10",
        }
        budget = billing.post(url, headers=headers(billing), json=body)
        assert budget.status_code == 201
        path = url + "/" + budget.json()["id"]
        changed = billing.put(
            path,
            headers=headers(billing),
            json={**body, "revision": 1, "limit_usd": "20"},
        )
        assert changed.status_code == 200
        assert (
            billing.delete(path + "?revision=1", headers=headers(billing)).status_code
            == 409
        )
        assert (
            billing.delete(path + "?revision=2", headers=headers(billing)).status_code
            == 204
        )
        events = history(owner, org)["items"]
        assert [e["action"] for e in events[:-3]] == [
            "budget_deleted",
            "budget_updated",
            "budget_created",
            "token_revoked",
            "token_rotated",
            "token_created",
            "provider_saved",
            "workspace_deleted",
            "workspace_updated",
            "workspace_created",
        ]
        assert events[1]["actor"] == "Billing1"
        assert "10" in events[1]["before"] and "20" in events[1]["after"]
        assert events[4]["workspace_id"] == space
        assert events[7]["label"] == "Research"
        for secret in (token["token"], rotated["token"], "secret-provider-key"):
            assert secret not in json.dumps(events)


async def test_failed_audit_insert_rolls_back_the_change(storage):
    idp = IdP()
    with app(storage, idp) as owner:
        person(owner, idp, "alex")
        org = shared(owner)
        async with storage.begin() as conn:
            await conn.execute(
                text(
                    "ALTER TABLE auditevent ADD CONSTRAINT reject_rename CHECK (action <> 'account_renamed')"
                )
            )
        response = owner.put(
            f"{ROOT}/{org['id']}", headers=headers(owner), json={"name": "Not saved"}
        )
        assert response.status_code == 503
        assert (
            next(a["name"] for a in account(owner)["accounts"] if a["id"] == org["id"])
            == "Acme"
        )
        assert len(history(owner, org)["items"]) == 1


def test_team_cache_defaults_and_connections_are_scoped_and_audited(storage):
    from test_cache_admin import ACCOUNT, CONNECTIONS, DRAFT, WORKSPACE

    with team(storage, "admin", "member") as (org, space, owner, admin, member):
        h = headers(admin)
        account_change = {"defaults": {"response": "off"}, "revision": 1}
        assert admin.put(ACCOUNT, headers=h, json=account_change).status_code == 200
        assert member.get(WORKSPACE).json()["account"]["response"] == "off"
        assert (
            member.put(
                ACCOUNT, headers=headers(member), json=account_change
            ).status_code
            == 403
        )
        cid = admin.post(CONNECTIONS, headers=h, json={**DRAFT, "revision": 1}).json()[
            "id"
        ]
        assert (
            admin.put(
                WORKSPACE,
                headers=h,
                json={
                    "defaults": {},
                    "connection_id": "local",
                    "account_revision": 2,
                    "revision": 2,
                },
            ).status_code
            == 200
        )
        assert (
            admin.delete(CONNECTIONS + "/" + cid + "?revision=3", headers=h).status_code
            == 204
        )
        del admin.headers["X-Workspace-ID"]
        # Select the initial organization explicitly when both memberships
        # were created in the same second.
        initial = next(a for a in account(admin)["accounts"] if a["id"] != org["id"])
        admin.headers["X-Account-ID"] = initial["id"]
        assert admin.get(ACCOUNT).json()["revision"] == 1
        initial_account = account(admin)
        (created,) = history(admin, initial_account["account"])["items"]
        assert created["action"] == "team_created"
        assert created["target_id"] == initial_account["account"]["id"]
        assert created["workspace_id"] == initial_account["workspaces"][0]["id"]
        items = history(owner, org)["items"][:4]
        assert [i["action"] for i in items] == [
            "cache_removed",
            "cache_defaults_updated",
            "cache_saved",
            "cache_defaults_updated",
        ]
        assert items[0]["workspace_id"] == space and items[-1]["workspace_id"] is None
        assert {item["actor"] for item in items} == {"Admin1"}


async def test_browser_provider_grant_rechecks_membership_when_saving(storage):
    import pytest
    from api import subscriptions
    from fastapi import HTTPException
    from identity import provider_oauth
    from storage import database as db
    from test_workspace import ISSUER

    with team(storage, "admin") as (org, space, owner, admin):
        user = {
            "identity": None,
            "member": db.identity(ISSUER, "admin1"),
            "owner": space,
            "csrf": account(admin)["csrf_token"],
        }
        async with db.AsyncSession(storage) as s:
            user["identity"] = (await db.require_workspace(s, space)).identity
        attempts = provider_oauth.AuthorizationAttempts(storage)
        state = await attempts.begin(user, "work", "gemini", "verifier", 60)
        callback = await attempts.callback_user(user, "gemini", state)
        flow = attempts.take(callback, "gemini", state)
        member = members(owner, org)["Admin1"]
        path = f"{ROOT}/{org['id']}/members/{member['id']}"
        assert (
            owner.put(path, headers=headers(owner), json={"role": "member"}).status_code
            == 200
        )
        tokens = {
            "access_token": "access",
            "refresh_token": "renew",
            "expires_in": 3600,
        }
        with pytest.raises(HTTPException) as denied:
            await provider_oauth.save(storage, callback, flow, "gemini", tokens)
        assert denied.value.status_code == 403
        with pytest.raises(HTTPException) as denied:
            await subscriptions.save(storage, user, "personal", "a" * 32)
        assert denied.value.status_code == 403
        assert "work" not in owner.get("/api/workspace").json()["providers"]
        assert (
            owner.put(path, headers=headers(owner), json={"role": "admin"}).status_code
            == 200
        )
        await provider_oauth.save(storage, callback, flow, "gemini", tokens)
        await subscriptions.save(storage, user, "personal", "a" * 32)
        await subscriptions.save(storage, user, "personal", None)
        items = history(owner, org)["items"][:3]
        assert [(i["action"], i["label"]) for i in items] == [
            ("provider_removed", "personal"),
            ("provider_saved", "personal"),
            ("provider_saved", "work"),
        ]
        assert "renew" not in json.dumps(items) and "a" * 32 not in json.dumps(items)


def test_budget_history_identifies_the_target_and_counting_policy(storage):
    with team(storage, "billing") as (org, _, owner, billing):
        body = {
            "scope": "provider",
            "subject": "openai",
            "limit_usd": "12.50",
            "period": "hour",
            "period_count": 2,
            "mode": "enforce",
        }
        url = "/api/account/costs/budgets"
        response = billing.post(url, headers=headers(billing), json=body)
        assert response.status_code == 201, response.text
        path = url + "/" + response.json()["id"]
        updated = billing.put(
            path,
            headers=headers(billing),
            json={
                **body,
                "revision": 1,
                "token_counting": "accurate",
                "safety_margin_pct": 15,
            },
        )
        assert updated.status_code == 200
        change = history(owner, org)["items"][0]
        assert change["action"] == "budget_updated"
        assert change["label"] == "Provider · openai"
        assert "estimated" in change["before"] and "accurate" in change["after"]
        assert "$12.5 every 2 hours" in change["after"] and "15%" in change["after"]

"""Account membership, roles and retained costs against real PostgreSQL."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from alembic import command
from costs.models import CostBudget, CostCall, CostPeriod
from fastapi.routing import APIRoute
from identity import access
from sqlalchemy import text
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_account import account, create, headers, remove
from test_workspace import ISSUER, PROVIDER, IdP, app

ROOT = "/api/accounts"
ACCEPT = "/api/account/invitations/accept"
ORG = "X-Account-ID"
SCOPE = "X-Workspace-ID"


def person(c, idp, name, email=None):
    idp.claims = {"name": name.title()}
    if email:
        idp.claims |= {"email": email, "email_verified": True}
    assert idp.login(c, name, register=True).status_code == 303


def shared(c, name="Acme"):
    response = c.post(ROOT, headers=headers(c), json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def invite(c, org, role="member", **body):
    return c.post(
        f"{ROOT}/{org['id']}/invitations",
        headers=headers(c),
        json={"role": role, **body},
    )


def accept(c, token):
    return c.post(ACCEPT, headers=headers(c), json={"token": token})


def join(owner, c, org, role="member"):
    created = invite(owner, org, role)
    assert created.status_code == 201, created.text
    response = accept(c, created.json()["token"])
    assert response.status_code == 200, response.text
    return response.json()


def members(c, org):
    response = c.get(f"{ROOT}/{org['id']}/members")
    assert response.status_code == 200, response.text
    return {m["name"]: m for m in response.json()}


def workspaces(c, org):
    response = c.get("/api/account", headers={ORG: org["id"]})
    assert response.status_code == 200, response.text
    return response.json()["workspaces"]


@contextmanager
def team(storage, *roles):
    """A separate team, plus one client per invited role."""
    idp = IdP()
    clients = [app(storage, idp) for _ in range(len(roles) + 1)]
    for c in clients:
        c.__enter__()
    try:
        person(clients[0], idp, "owner")
        org = shared(clients[0])
        space = workspaces(clients[0], org)[0]["id"]
        for index, role in enumerate(roles, 1):
            person(clients[index], idp, f"{role}{index}")
            join(clients[0], clients[index], org, role)
        for c in clients:
            c.headers[SCOPE] = space
        yield org, space, *clients
    finally:
        for c in reversed(clients):
            c.__exit__(None, None, None)


async def provision_personal(storage, *names):
    """Existing private accounts predate the invitation-ready onboarding form."""
    async with AsyncSession(storage) as session, session.begin():
        for name in names:
            org, _ = await db.create_account(
                session, db.identity(ISSUER, name), name=name.title(), personal=True
            )
            session.add(db.new_workspace(org.id))


@pytest.mark.parametrize("chosen", ["Studio", "Personal"])
async def test_personal_organization_keeps_its_chosen_name_after_sign_in(
    storage, chosen
):
    await provision_personal(storage, "one")
    idp = IdP()
    with app(storage, idp) as c, app(storage, idp) as other:
        person(c, idp, "one")
        person(other, idp, "two")
        body = account(c)
        mine = body["account"]
        assert body["accounts"] == [mine]
        assert (mine["name"], mine["own"], mine["role"]) == ("One", True, "owner")
        # The internal key is derived from the sign-in and stays on the server.
        assert db.identity(ISSUER, "one") not in c.get("/api/account").text
        assert other.get(f"{ROOT}/{mine['id']}/members").status_code == 404
        assert other.get("/api/account", headers={ORG: mine["id"]}).status_code == 404
        # Signing in again keeps a name the person chose.
        assert (
            c.put(
                f"{ROOT}/{mine['id']}", headers=headers(c), json={"name": chosen}
            ).status_code
            == 200
        )
        idp.login(c, "one")
        assert account(c)["account"]["name"] == chosen


async def test_personal_accounts_cannot_be_shared_or_abandoned(storage):
    await provision_personal(storage, "one")
    idp = IdP()
    with app(storage, idp) as c:
        person(c, idp, "one")
        mine = account(c)["account"]
        assert invite(c, mine).status_code == 403
        holder = members(c, mine)["One"]
        assert holder["is_holder"]
        path = f"{ROOT}/{mine['id']}/members/{holder['id']}"
        assert c.delete(path, headers=headers(c)).status_code == 409
        assert (
            c.put(path, headers=headers(c), json={"role": "admin"}).status_code == 409
        )
        assert c.post(ROOT, json={"name": "Team"}).status_code == 403
        assert c.post(ROOT, headers=headers(c), json={"name": "   "}).status_code == 422
        second = shared(c, "  Studio  ")
        assert second["name"] == "Studio" and not second["own"]
        assert second["id"] != mine["id"]
        assert account(c)["account"] == mine
        assert len(workspaces(c, second)) == 1
        assert workspaces(c, second)[0]["is_default"]


def test_invalid_display_name_does_not_prevent_sign_in_or_team_membership(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.claims = {
            "name": "Unusable\x00name",
            "email": "river@example.test",
            "email_verified": True,
        }
        assert idp.login(c, "river", register=True).status_code == 303
        assert account(c)["account"]["name"] == "river@example.test"
        org = shared(c)
        founder = members(c, org)[None]
        assert founder["email"] == "river@example.test"
        assert founder["role"] == "owner"


def test_transfer_hands_over_the_team_without_moving_its_workspaces(storage):
    with team(storage, "member") as (org, space, founder, partner):
        people = members(founder, org)
        assert not any(p["is_holder"] for p in people.values())
        root = f"{ROOT}/{org['id']}"
        path = root + "/members/" + people["Owner"]["id"]
        assert founder.delete(path, headers=headers(founder)).status_code == 409
        assert (
            founder.put(
                path, headers=headers(founder), json={"role": "admin"}
            ).status_code
            == 409
        )
        token = invite(founder, org, "owner").json()["token"]

        def transfer(c, key):
            return c.post(
                root + "/transfer", headers=headers(c), json={"member_id": key}
            )

        assert transfer(partner, people["Member1"]["id"]).status_code == 403
        assert transfer(founder, "0" * 32).status_code == 404
        assert transfer(founder, people["Owner"]["id"]).status_code == 409
        assert transfer(founder, people["Member1"]["id"]).status_code == 204
        assert accept(partner, token).status_code == 404
        assert account(founder)["account"]["role"] == "admin"
        assert account(partner)["account"]["role"] == "owner"
        assert founder.delete(path, headers=headers(founder)).status_code == 204
        assert founder.get("/api/workspace").status_code == 404
        assert partner.get("/api/workspace").json()["owner"] == space
        assert list(members(partner, org)) == ["Member1"]


def test_transfer_withdraws_invitations_only_for_changed_roles(storage):
    with team(storage, "admin", "admin") as (org, _, owner, promoted, peer):
        root = f"{ROOT}/{org['id']}"
        target = {"member_id": members(owner, org)["Admin1"]["id"]}
        for sender in (owner, promoted):
            assert invite(sender, org).status_code == 201
        kept = invite(peer, org).json()["id"]
        denied = promoted.post(
            root + "/transfer", json=target, headers=headers(promoted)
        )
        assert denied.status_code == 403
        assert len(owner.get(root + "/invitations").json()) == 3
        moved = owner.post(root + "/transfer", json=target, headers=headers(owner))
        assert moved.status_code == 204
        pending = promoted.get(root + "/invitations").json()
        assert [entry["id"] for entry in pending] == [kept]


def test_invitation_cannot_be_revoked_through_another_team(storage):
    with team(storage) as (org, _, owner):
        other = shared(owner, "Other")
        entry = invite(owner, org).json()
        wrong = f"{ROOT}/{other['id']}/invitations/{entry['id']}"
        assert owner.delete(wrong, headers=headers(owner)).status_code == 404
        pending = owner.get(f"{ROOT}/{org['id']}/invitations").json()
        assert [item["id"] for item in pending] == [entry["id"]]


def test_simultaneous_owner_departures_leave_one_owner(storage):
    with team(storage, "owner") as (org, _, first, second):
        people = members(first, org)

        def leave(c, name):
            path = f"{ROOT}/{org['id']}/members/{people[name]['id']}"
            return c.delete(path, headers=headers(c)).status_code

        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(leave, (first, second), ("Owner", "Owner1")))
        assert sorted(codes) == [204, 409]
        assert len(members((first, second)[codes.index(409)], org)) == 1


async def test_shared_workspaces_stay_apart_from_the_members_own(storage):
    await provision_personal(storage, "admin1")
    with team(storage, "admin") as (org, space, owner, admin):
        listed = {a["name"]: a for a in account(admin)["accounts"]}
        assert listed["Acme"]["role"] == "admin" and not listed["Acme"]["own"]
        assert [w["id"] for w in workspaces(admin, org)] == [space]
        # Without a workspace or account, a request means their own.
        del admin.headers[SCOPE]
        personal = account(admin)["workspaces"]
        assert space not in {w["id"] for w in personal}
        assert create(admin, "Mine")["id"] not in {
            w["id"] for w in workspaces(owner, org)
        }
        made = admin.post(
            "/api/account/workspaces",
            headers={**headers(admin), ORG: org["id"]},
            json={"name": "Shared"},
        )
        assert made.status_code == 201
        assert made.json()["id"] in {w["id"] for w in workspaces(owner, org)}
        admin.headers[SCOPE] = space
        saved = admin.post(
            "/api/workspace/providers/hosted",
            headers=headers(admin),
            json={**PROVIDER, "api_key": "user-secret"},
        )
        assert saved.status_code == 200, saved.text
        assert "hosted" in owner.get("/api/workspace").json()["providers"]
        response = owner.get("/api/workspace", headers={SCOPE: personal[0]["id"]})
        assert response.status_code == 404


async def test_removed_member_loses_access_on_the_next_request(storage):
    await provision_personal(storage, "member1")
    with team(storage, "member") as (org, _, owner, member):
        assert member.get("/api/workspace").status_code == 200
        target = members(owner, org)["Member1"]
        path = f"{ROOT}/{org['id']}/members/{target['id']}"
        assert owner.delete(path, headers=headers(owner)).status_code == 204
        assert member.get("/api/workspace").status_code == 404
        assert member.get("/api/account", headers={ORG: org["id"]}).status_code == 404
        assert member.get(f"{ROOT}/{org['id']}/members").status_code == 404
        assert owner.delete(path, headers=headers(owner)).status_code == 404
        assert member.get("/api/account").status_code == 404
        del member.headers[SCOPE]
        assert account(member)["account"]["own"]


def test_member_can_use_but_not_configure_a_workspace(storage):
    with team(storage, "member") as (org, space, owner, member):
        scope = {**headers(member), ORG: org["id"]}
        assert member.get("/api/workspace").status_code == 200
        assert member.get("/api/workspace/logs").status_code == 200
        assert member.get("/api/workspace/playground/chats").status_code == 200
        denied = (
            ("POST", "/api/workspace/tokens", {"name": "mine"}),
            ("POST", "/api/workspace/providers/x", {**PROVIDER, "api_key": "k"}),
            ("POST", "/api/account/workspaces", {"name": "Extra"}),
            ("DELETE", f"/api/account/workspaces/{space}", {"name": "x", "version": 1}),
            ("POST", "/api/account/costs/budgets", {}),
        )
        for method, path, body in denied:
            response = member.request(method, path, headers=scope, json=body)
            assert response.status_code == 403, (path, response.text)
        # Saved answers can contain another person's prompt.
        job = "/api/workspace/jobs/" + "0" * 32 + "/result"
        assert member.get(job).status_code == 403
        assert owner.get(job).status_code == 404
        created = owner.post(
            "/api/workspace/tokens", headers=headers(owner), json={"name": "app"}
        )
        assert created.status_code == 200, created.text


def test_billing_sees_spend_without_workspace_content(storage):
    with team(storage, "billing") as (org, _, _owner, billing):
        scope = {**headers(billing), ORG: org["id"]}
        assert billing.get("/api/account/costs", headers=scope).status_code == 200
        assert billing.get("/api/workspace/costs").status_code == 200
        for path in ("", "/logs", "/playground/chats", "/jobs", "/models"):
            response = billing.get("/api/workspace" + path)
            assert response.status_code == 403, path
        body = {
            "scope": "account",
            "subject": "",
            "period": "month",
            "mode": "track",
            "limit_usd": "10",
        }
        response = billing.post("/api/account/costs/budgets", headers=scope, json=body)
        assert response.status_code == 201, response.text


def test_unlisted_operations_are_denied_to_limited_roles():
    for role in ("member", "billing", "unknown"):
        assert not access.permits(role, "POST", "/api/workspace/new-feature")
        assert not access.permits(role, "DELETE", "/api/account/new-feature")
        assert not access.permits(role, "GET", None)
        for method in ("GET", "HEAD"):
            assert not access.permits(role, method, "/api/workspace/new-feature")
            assert not access.permits(role, method, "/api/account/costs/new-feature")
            assert not access.permits(role, method, "/api/account/new-feature")
    # A shared prefix must not widen a grant.
    assert not access.permits("billing", "GET", "/api/account/costs-export")
    assert not access.permits("unknown", "GET", "/api/workspace")


def test_role_grants_name_real_routes(storage):
    with app(storage, IdP()) as c:
        routes = {
            (method, route.path)
            for route in c.app.routes
            if isinstance(route, APIRoute)
            for method in route.methods
        }
    # A renamed route would otherwise silently lose or regain protection.
    assert access.MEMBER_WRITES <= routes
    assert access.BILLING_WRITES <= routes
    for grants in (access.MEMBER_READS, access.BILLING_READS):
        assert {("GET", path) for path in grants} <= routes


def test_admin_cannot_grant_or_change_privileged_roles(storage):
    with team(storage, "admin", "admin", "member") as (org, _, owner, admin, _b, _c):
        people = members(admin, org)
        base = f"{ROOT}/{org['id']}/members/"

        def change(c, who, role):
            return c.put(
                base + people[who]["id"], headers=headers(c), json={"role": role}
            ).status_code

        assert change(admin, "Member3", "billing") == 200
        assert change(admin, "Member3", "admin") == 403
        assert change(admin, "Admin1", "owner") == 403
        assert change(admin, "Admin2", "member") == 403
        assert change(admin, "Owner", "member") == 403
        assert invite(admin, org, "owner").status_code == 403
        assert invite(admin, org, "member").status_code == 201
        assert change(owner, "Admin2", "member") == 200
        assert change(owner, "Admin2", "invalid") == 422


def test_limited_roles_cannot_manage_members(storage):
    with team(storage, "member", "billing") as (org, _, owner, member, billing):
        people = members(member, org)
        for c in (member, billing):
            assert invite(c, org).status_code == 403
            assert c.get(f"{ROOT}/{org['id']}/invitations").status_code == 403
            renamed = c.put(
                f"{ROOT}/{org['id']}", headers=headers(c), json={"name": "Taken"}
            )
            assert renamed.status_code == 403
            path = f"{ROOT}/{org['id']}/members/{people['Owner']['id']}"
            assert c.delete(path, headers=headers(c)).status_code == 403
        # Anyone may leave.
        path = f"{ROOT}/{org['id']}/members/{people['Member1']['id']}"
        assert member.delete(path, headers=headers(member)).status_code == 204
        assert "Member1" not in members(owner, org)


async def test_invitation_is_single_use_expiring_and_stored_as_a_digest(storage):
    with team(storage, "member", "member") as (org, _, owner, _a, _b):
        idp = IdP()
        with app(storage, idp) as third, app(storage, idp) as fourth:
            person(third, idp, "third")
            person(fourth, idp, "fourth")
            token = invite(owner, org).json()["token"]
            async with AsyncSession(storage) as s:
                (saved,) = (await s.exec(select(db.Invitation))).all()
                assert token not in json.dumps(saved.model_dump())
            listed = owner.get(f"{ROOT}/{org['id']}/invitations")
            assert len(listed.json()) == 1 and token not in listed.text
            assert third.post(ACCEPT, json={"token": token}).status_code == 403
            assert accept(third, token).status_code == 200
            assert accept(third, token).status_code == 404
            assert accept(fourth, token).status_code == 404
            # An existing member does not consume or change anything.
            again = invite(owner, org, "admin").json()
            assert accept(third, again["token"]).status_code == 409
            assert members(owner, org)["Third"]["role"] == "member"
            async with AsyncSession(storage) as s, s.begin():
                (row,) = (await s.exec(select(db.Invitation))).all()
                row.expires = int(time.time()) - 1
                s.add(row)
            assert accept(fourth, again["token"]).status_code == 404
            revoked = invite(owner, org).json()
            path = f"{ROOT}/{org['id']}/invitations/{revoked['id']}"
            assert owner.delete(path, headers=headers(owner)).status_code == 204
            assert accept(fourth, revoked["token"]).status_code == 404


def test_only_one_member_can_accept_the_same_invitation_at_once(storage):
    idp = IdP()
    with (
        app(storage, idp) as owner,
        app(storage, idp) as first,
        app(storage, idp) as second,
    ):
        for client, name in ((owner, "owner"), (first, "first"), (second, "second")):
            person(client, idp, name)
        org = shared(owner)
        code = invite(owner, org).json()["token"]
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(accept, (first, second), (code, code)))
        assert sorted(r.status_code for r in responses) == [200, 404]
        roster = members(owner, org)
        assert len(roster) == 2
        winner = "First" if responses[0].is_success else "Second"
        events = owner.get(f"{ROOT}/{org['id']}/audit").json()["items"]
        assert [e["actor_id"] for e in events if e["action"] == "member_joined"] == [
            roster[winner]["id"]
        ]


def test_addressed_invitation_requires_the_matching_verified_email(storage):
    idp = IdP()
    with (
        app(storage, idp) as owner,
        app(storage, idp) as wrong,
        app(storage, idp) as right,
    ):
        person(owner, idp, "owner")
        org = shared(owner)
        person(wrong, idp, "wrong")
        person(right, idp, "right", "right@example.test")
        token = invite(owner, org, email="Right@Example.test").json()["token"]
        assert accept(wrong, token).status_code == 403
        assert accept(right, token).status_code == 200
        assert members(owner, org)["Right"]["email"] == "right@example.test"
        assert invite(owner, org, email="not-an-address").status_code == 422


@pytest.mark.parametrize(
    "address", ["jo\x00@example.test", "İ" * 145 + "@example.test"]
)
def test_invitations_reject_addresses_that_cannot_be_stored(storage, address):
    with team(storage) as (org, _, owner):
        response = invite(owner, org, email=address)
        assert response.status_code == 422
        assert owner.get(f"{ROOT}/{org['id']}/invitations").json() == []


def test_losing_manager_access_withdraws_pending_invitations(storage):
    with team(storage, "admin", "member") as (org, _, owner, admin, _member):
        token = invite(admin, org).json()["token"]
        target = members(owner, org)["Admin1"]
        response = owner.put(
            f"{ROOT}/{org['id']}/members/{target['id']}",
            headers=headers(owner),
            json={"role": "member"},
        )
        assert response.status_code == 200
        idp = IdP()
        with app(storage, idp) as late:
            person(late, idp, "late")
            assert accept(late, token).status_code == 404


async def test_playground_chats_stay_with_their_author(storage):
    from storage import playground_store as store

    with team(storage, "member") as (_, space, owner, member):
        author = db.identity(ISSUER, "owner")
        chat = "a" * 32
        body = store.SendChat(
            token_id="t",
            revision=1,
            turn_id=chat,
            request={"model": "m", "messages": [{"role": "user", "content": "x"}]},
        )
        await store.start(storage, space, body, "r", author=author)
        root = "/api/workspace/playground/chats"
        assert [c["id"] for c in owner.get(root).json()["items"]] == [chat]
        assert member.get(root).json()["items"] == []
        path = f"{root}/{chat}"
        assert owner.get(path).status_code == 200
        assert member.get(path).status_code == 404
        edit = {"headers": headers(member), "json": {"title": "Mine"}}
        assert member.patch(path, **edit).status_code == 404
        assert member.delete(path, headers=headers(member)).status_code == 404
        cancel = f"{path}/turns/{chat}/cancel"
        assert member.post(cancel, headers=headers(member)).status_code == 404
        reply = body.model_copy(
            update={"chat_id": chat, "head": chat, "turn_id": "b" * 32}
        )
        with pytest.raises(store.HTTPException) as denied:
            await store.start(
                storage, space, reply, "r2", author=db.identity(ISSUER, "member1")
            )
        assert denied.value.status_code == 404
        assert owner.delete(path, headers=headers(owner)).status_code == 204


async def test_deleted_workspace_keeps_its_costs_with_the_account(storage):
    idp = IdP()
    with app(storage, idp) as c:
        person(c, idp, "one")
        public_id = account(c)["account"]["id"]
        space = create(c, "Temporary")
        empty = create(c, "Unused")
        now = int(time.time())
        old = now // 86400 * 86400 - 60 * 86400
        async with AsyncSession(storage) as s, s.begin():
            for ordinal, usd in enumerate(("1.25", "0.50")):
                s.add(
                    CostCall(
                        owner=space["id"],
                        trace_id="t",
                        ordinal=ordinal,
                        role="answer",
                        created=now,
                        token_id="k",
                        provider="openai",
                        channel="api",
                        model="m",
                        operation="chat",
                        source="api",
                        state="reported",
                        usd=usd,
                        tokens=10,
                        details={},
                    )
                )
            await s.flush()
            # Raw calls expire. Older days exist only as a daily summary.
            await s.exec(
                text(
                    "INSERT INTO costbucket(owner,span,bucket,data) VALUES "
                    "(:o,86400,:b,CAST(:d AS jsonb)),(:o,3600,:b,CAST(:d AS jsonb))"
                ),
                params={"o": space["id"], "b": old, "d": '[{"known": 3}]'},
            )
        assert remove(c, space, name="Wrong").status_code == 409
        async with AsyncSession(storage) as s:
            assert (await s.exec(select(db.RetainedCost))).all() == []
        assert remove(c, space).status_code == 204
        assert remove(c, empty).status_code == 204
    async with AsyncSession(storage) as s:
        rows = (
            await s.exec(
                select(db.RetainedCost)
                .where(db.RetainedCost.span == 86400)
                .order_by(db.RetainedCost.bucket)
            )
        ).all()
        assert (await s.exec(select(CostCall))).all() == []
    assert [r.bucket for r in rows] == [old, now // 86400 * 86400]
    async with AsyncSession(storage) as s:
        org = (
            await s.exec(
                select(db.Organization).where(db.Organization.public_id == public_id)
            )
        ).one()
        assert {r.organization for r in rows} == {org.id}
    assert {(r.workspace_id, r.workspace_name) for r in rows} == {
        (space["id"], "Temporary")
    }
    assert rows[0].data == [{"known": 3}]
    (recent,) = rows[1].data and [rows[1].data]
    assert sum(item["known"] for item in recent) == pytest.approx(1.75)
    assert sum(item["calls"] for item in recent) == 2


def _upgrade(connection, revision):
    config = db.migration_config()
    config.attributes["connection"] = connection
    command.upgrade(config, revision)


async def test_large_chat_upgrade_bounds_writes_and_preserves_every_author(
    empty_database,
):
    # Simulate a database that refuses large updates without relying on CI timing.
    async with empty_database.begin() as conn:
        await conn.run_sync(_upgrade, "003")
        for sql in (
            """
            INSERT INTO workspace(id,identity,registered_at,revision,config,rules,credentials)
            VALUES ('one',repeat('a',64),1,1,'{}','{}','{}'),
                   ('two',repeat('b',64),2,1,'{}','{}','{}'),
                   ('local',NULL,NULL,1,'{}','{}','{}')
            """,
            """
            INSERT INTO playgroundchat(id,owner,title,updated,head,turns)
            SELECT lpad(n::text,32,'0'),
                   CASE WHEN n <= 10000 THEN 'local' WHEN n%2=0 THEN 'one' ELSE 'two' END,
                   'x',n,'h',1 FROM generate_series(1,30001) n
            """,
            """
            CREATE FUNCTION bound_writes() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF (SELECT count(*) FROM changed) > 10000 THEN
                RAISE EXCEPTION 'Too many chats in one statement';
              END IF;
              RETURN NULL;
            END $$
            """,
            """
            CREATE TRIGGER bound_writes AFTER UPDATE ON playgroundchat
            REFERENCING NEW TABLE AS changed FOR EACH STATEMENT EXECUTE FUNCTION bound_writes()
            """,
        ):
            await conn.execute(text(sql))
        await conn.run_sync(_upgrade, "head")
        counts = await conn.execute(text("""
            SELECT c.owner, count(*) FROM playgroundchat c JOIN workspace w ON w.id=c.owner
            WHERE c.author IS NOT DISTINCT FROM w.identity GROUP BY c.owner
            """))
        assert dict(counts.all()) == {"local": 10000, "one": 10000, "two": 10001}


async def test_upgrade_gives_existing_sign_ins_their_own_organization(empty_database):
    who, waiting = "a" * 64, "b" * 64

    insert = text(
        "INSERT INTO workspace(id,identity,registered_at,revision,config,rules,"
        "credentials,name,is_default) VALUES (:id,:who,:at,1,'{}','{}','{}',:name,:d)"
    )
    async with empty_database.begin() as conn:
        await conn.run_sync(_upgrade, "003")
        for values in (
            {"id": "1" * 32, "who": who, "at": 5, "name": "A", "d": True},
            {"id": "2" * 32, "who": who, "at": 9, "name": "B", "d": False},
            {"id": "3" * 32, "who": waiting, "at": None, "name": "C", "d": True},
            {"id": "local", "who": None, "at": None, "name": "D", "d": True},
        ):
            await conn.execute(insert, values)
        await conn.execute(
            text(
                "INSERT INTO playgroundchat(id,owner,title,updated,head,turns) "
                "VALUES ('c',:o,'x',1,'h',1)"
            ),
            {"o": "2" * 32},
        )
        await conn.execute(
            text(
                "INSERT INTO accountprofile(identity,label,cache_config,cache_revision) VALUES(:who,'Home lab',jsonb_build_object('prompt','off'),3)"
            ),
            {"who": who},
        )
        await conn.execute(
            text(
                "INSERT INTO apitoken(digest,id,owner,issued_to,label,project,created) VALUES(:digest,'app',:workspace,:who,'Tool','_personal',9)"
            ),
            {"digest": "9" * 64, "workspace": "2" * 32, "who": who},
        )
        await conn.execute(
            text(
                "INSERT INTO costbudget(id,identity,scope,subject,period,mode,limit_usd) VALUES('existing',:who,'account','','month','enforce',100)"
            ),
            {"who": who},
        )
        await conn.execute(
            text(
                "INSERT INTO costperiod(budget_id,start,spent,reserved,unresolved) VALUES('existing',0,5,1,2)"
            )
        )
        await conn.run_sync(_upgrade, "head")
    async with AsyncSession(empty_database) as s:
        assert (await s.exec(select(db.RegisteredIdentity.identity))).all() == [who]
        orgs = {o.id: o for o in (await s.exec(select(db.Organization))).all()}
        assert orgs.keys() == {who, waiting}
        assert orgs[who].name == "Home lab"
        assert orgs[waiting].name == "Personal"
        profile = await s.get(db.AccountProfile, who)
        assert (profile.cache_revision, profile.cache_config) == (3, {"prompt": "off"})
        token = await s.get(db.ApiToken, "9" * 64)
        assert (token.owner, token.issued_to, token.label) == ("2" * 32, who, "Tool")
        budget = await s.get(CostBudget, "existing")
        assert (budget.identity, budget.limit_usd, budget.mode) == (who, 100, "enforce")
        balance = await s.get(CostPeriod, ("existing", 0))
        assert (balance.spent, balance.reserved, balance.unresolved) == (5, 1, 2)
        assert all(o.personal for o in orgs.values())
        assert len({o.public_id for o in orgs.values()}) == 2
        assert not {o.public_id for o in orgs.values()} & orgs.keys()
        links = (await s.exec(select(db.Membership))).all()
        assert {(m.organization, m.identity, m.role) for m in links} == {
            (who, who, "owner"),
            (waiting, waiting, "owner"),
        }
        assert (await s.exec(select(db.PlaygroundChat.author))).all() == [who]
        kept = (await s.exec(select(db.Workspace.id, db.Workspace.identity))).all()
        assert ("2" * 32, who) in kept and ("local", None) in kept


async def test_upgrade_registers_people_without_treating_a_team_as_a_sign_in(
    empty_database,
):
    owner, guest = db.identity(ISSUER, "owner"), db.identity(ISSUER, "guest")
    async with empty_database.begin() as conn:
        await conn.run_sync(_upgrade, "004")
    async with AsyncSession(empty_database) as s, s.begin():
        personal, _ = await db.create_account(s, owner)
        team_org, _ = await db.create_account(s, owner, personal=False, name="Studio")
        s.add(db.new_workspace(personal.id))
        s.add(db.new_workspace(team_org.id))
        await db.add_member(s, team_org.id, guest, "member")
        team_id = team_org.id
    async with empty_database.begin() as conn:
        await conn.run_sync(_upgrade, "head")
    async with AsyncSession(empty_database) as s, s.begin():
        assert set((await s.exec(select(db.RegisteredIdentity.identity))).all()) == {
            owner,
            guest,
        }
        participant = await s.get(db.Membership, (team_id, guest))
        assert participant.role == "member"
        await s.delete(participant)
    # A person who leaves their last team can sign in and finish setup.
    idp = IdP()
    with app(empty_database, idp) as c:
        assert idp.login(c, "guest", onboard=False).headers["location"] == "/onboarding"
    async with AsyncSession(empty_database) as s:
        assert await db.login_state(s, owner, register=False) == "active"
        assert await db.login_state(s, team_id, register=False) == "unknown"


async def test_account_follows_the_workspace_and_names_the_account(storage):
    await provision_personal(storage, "owner", "member1")
    with team(storage, "member") as (org, space, owner, member):
        for c, role in ((owner, "owner"), (member, "member")):
            # A workspace page knows only its workspace.
            body = c.get("/api/account").json()
            assert [w["id"] for w in body["workspaces"]] == [space]
            assert body["account"] == {**org, "role": role, "own": False}
            del c.headers[SCOPE]
            own = c.get("/api/account").json()["account"]
            assert own["own"]
            # An explicit account wins over the workspace.
            chosen = {ORG: own["id"], SCOPE: space}
            assert c.get("/api/account", headers=chosen).json()["account"] == own
        assert {a["name"] for a in body["accounts"]} == {"Member1", "Acme"}


def test_account_rejects_workspaces_from_other_accounts(storage):
    idp = IdP()
    with app(storage, idp) as c, app(storage, idp) as stranger:
        person(c, idp, "one")
        person(stranger, idp, "two")
        for value in (c.headers[SCOPE], "0" * 32, "invalid"):
            response = stranger.get("/api/account", headers={SCOPE: value})
            assert response.status_code == 404
            assert response.json() == {"detail": "Workspace not found"}


def test_ambiguous_account_headers_do_not_fall_back_to_a_private_account(storage):
    with team(storage, "member") as (org, space, _, member):
        del member.headers[SCOPE]
        mine = account(member)
        for key, first, second in (
            (SCOPE, space, mine["workspaces"][0]["id"]),
            (ORG, org["id"], mine["account"]["id"]),
        ):
            response = member.get("/api/account", headers=[(key, first), (key, second)])
            assert response.status_code == 400
            assert response.json() == {"detail": "Select one account"}


def test_members_page_is_served_to_signed_in_people(storage):
    idp = IdP()
    with app(storage, idp) as c:
        path = "/o/" + "b" * 32 + "/members"
        assert c.get(path).headers["location"] == "/"
        person(c, idp, "one")
        assert (
            c.get(
                "/o/" + c.get("/api/account").json()["account"]["id"] + "/members"
            ).status_code
            != 404
        )


def test_admin_cannot_withdraw_an_owner_invitation(storage):
    with team(storage, "admin") as (org, _, owner, admin):
        info = invite(owner, org, "owner").json()
        path = f"{ROOT}/{org['id']}/invitations/{info['id']}"
        assert admin.delete(path, headers=headers(admin)).status_code == 403
        assert owner.delete(path, headers=headers(owner)).status_code == 204


def test_verified_invitation_link_is_private_and_requires_confirmation(storage):
    idp = IdP()
    with app(storage, idp) as owner, app(storage, idp) as guest:
        person(owner, idp, "owner")
        org = shared(owner)
        created = invite(owner, org, role="admin", email="Guest@Example.test").json()
        url = "/api/account/invitations/" + created["id"]
        body = {"invitation_id": created["id"]}

        def confirm():
            return guest.post(ACCEPT, headers=headers(guest), json=body)

        assert guest.get(url).status_code == 401
        person(guest, idp, "guest", "another@example.test")
        assert guest.get(url).status_code == 404
        assert confirm().status_code == 404
        idp.claims = {
            "name": "Guest",
            "email": "guest@example.test",
            "email_verified": False,
        }
        assert idp.login(guest, "guest").status_code == 303
        assert guest.get(url).status_code == 404
        assert confirm().status_code == 404
        person(guest, idp, "guest", "guest@example.test")
        preview = guest.get(url)
        assert preview.status_code == 200, preview.text
        assert preview.headers["cache-control"] == "no-store"
        assert preview.json() == {
            "name": "Acme",
            "role": "admin",
            "expires": created["expires"],
        }
        assert list(members(owner, org)) == ["Owner"]
        assert guest.post(ACCEPT, json=body).status_code == 403
        assert (
            guest.post(
                ACCEPT, headers=headers(guest), json={**body, "token": created["token"]}
            ).status_code
            == 422
        )
        assert confirm().json()["role"] == "admin"
        assert guest.get(url).status_code == 404
        assert accept(guest, created["token"]).status_code == 404
        assert confirm().status_code == 404


async def test_public_id_cannot_replace_invitation_code_or_restore_expired_invites(
    storage,
):
    idp = IdP()
    with app(storage, idp) as owner, app(storage, idp) as c:
        person(owner, idp, "owner")
        org = shared(owner)
        person(c, idp, "casey", "casey@example.test")
        address = {"email": "casey@example.test"}
        general = invite(owner, org).json()
        expired = invite(owner, org, **address).json()
        revoked = invite(owner, org, **address).json()
        async with storage.begin() as conn:
            await conn.execute(
                text("UPDATE invitation SET expires=0 WHERE id=:id"),
                {"id": expired["id"]},
            )
        assert (
            owner.delete(
                f"{ROOT}/{org['id']}/invitations/{revoked['id']}",
                headers=headers(owner),
            ).status_code
            == 204
        )
        for entry in (general, expired, revoked):
            assert c.get("/api/account/invitations/" + entry["id"]).status_code == 404
            assert (
                c.post(
                    ACCEPT, headers=headers(c), json={"invitation_id": entry["id"]}
                ).status_code
                == 404
            )
        assert accept(c, general["token"]).status_code == 200


def test_verified_email_is_never_truncated_into_another_invitation_recipient(storage):
    idp = IdP()
    with app(storage, idp) as owner, app(storage, idp) as guest:
        person(owner, idp, "owner")
        org = shared(owner)
        address = "a" * 241 + "@example.test"
        token = invite(owner, org, email=address).json()["token"]
        person(guest, idp, "guest", address + ".invalid")
        assert accept(guest, token).status_code == 403
        assert account(guest)["email"] is None


def test_invitation_is_bound_to_login_flow_and_stays_out_of_provider_redirect(storage):
    from urllib.parse import parse_qs, urlsplit

    from test_workspace import start_login

    idp = IdP()
    with app(storage, idp) as c:
        public = "1" * 32

        def login(register=False):
            url = start_login(c, register=register, invitation=public).json()[
                "redirect"
            ]
            assert public not in url
            idp.params = parse_qs(urlsplit(url).query)
            params = {
                "code": "guest",
                "state": idp.params["state"][0],
                "invitation": "2" * 32,
            }
            return c.get("/auth/callback", params=params).headers["location"]

        assert login() == "/?registration=required&invitation=" + public
        assert login(True) == "/onboarding?invitation=" + public
        assert login() == "/onboarding?invitation=" + public
        assert (
            start_login(c, register=True, invitation="https://example.test").status_code
            == 422
        )
        assert start_login(c, invitation="../member").status_code == 422


def test_removal_during_account_refresh_returns_missing_instead_of_old_workspaces(
    storage, monkeypatch
):
    from api import accounts

    with team(storage, "member") as (org, _, owner, guest):
        key = members(owner, org)["Member1"]["id"]
        credentials = headers(owner)
        original = accounts.joined_accounts

        async def after_removal(s, who):
            response = owner.delete(
                f"{ROOT}/{org['id']}/members/{key}", headers=credentials
            )
            assert response.status_code == 204
            return await original(s, who)

        monkeypatch.setattr(accounts, "joined_accounts", after_removal)
        response = guest.get("/api/account")
        assert response.status_code == 404
        assert response.json() == {"detail": "Account not found"}


async def test_upgrade_expires_unattributed_background_copies_only(empty_database):
    from storage import job_store

    job = db.InferenceJob(
        id="ordinary",
        owner="one",
        token_id="token",
        scope="scope",
        dedupe="ordinary",
        fingerprint="test",
        status="succeeded",
        created=1,
        available=1,
        deadline=2,
        finished=2,
    )
    payload = job_store.encrypt(job, "response", b"ordinary result")
    async with empty_database.begin() as conn:
        await conn.run_sync(_upgrade, "003")
        await conn.execute(text("""
            INSERT INTO workspace(id,identity,registered_at,revision,config,rules,credentials)
            VALUES ('one',repeat('a',64),1,1,'{}','{}','{}')
        """))
        await conn.execute(
            text("""
            INSERT INTO inferencejob(id,owner,token_id,scope,dedupe,fingerprint,
                created,available,deadline,finished,status,group_id,request,response,expires)
            VALUES
              ('ordinary','one','token','scope','ordinary','test',1,1,2,2,'succeeded',
                NULL,NULL,:payload,4102444800),
              ('private','one','token','scope','private','test',1,1,2,2,'succeeded',
                'resp_bg_private','input','output',4102444800),
              ('pending','one','token','scope','pending','test',1,1,2,NULL,'queued',
                'resp_bg_pending','input',NULL,NULL)
        """),
            {"payload": payload},
        )
        await conn.run_sync(_upgrade, "005")
        await conn.execute(text("""
            INSERT INTO inferencejob(id,owner,token_id,scope,dedupe,fingerprint,
                created,available,deadline,finished,status,group_id,playground_author,response)
            VALUES ('attributed','one','token','scope','attributed','test',
                1,1,2,2,'succeeded','resp_bg_attributed',repeat('a',64),'preserved')
        """))
        await conn.run_sync(_upgrade, "head")
    async with AsyncSession(empty_database) as s:
        attributed = await s.get(db.InferenceJob, "attributed")
        assert attributed.status == "succeeded"
        assert attributed.response == b"preserved"
        ordinary = await s.get(db.InferenceJob, job.id)
        assert (
            job_store.decrypt(ordinary, "response", ordinary.response)
            == b"ordinary result"
        )
        for key in ("private", "pending"):
            copy = await s.get(db.InferenceJob, key)
            assert copy.status == "expired"
            assert copy.request is None
            assert copy.response is None
            assert copy.group_id is None

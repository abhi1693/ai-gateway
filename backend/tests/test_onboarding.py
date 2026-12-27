"""Organization onboarding and the first workspace's setup progress."""

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from api import web
from costs import totals
from costs.models import CostCall
from costs.totals import DAY, RAW_DAYS
from sqlalchemy import text
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_account import SCOPE, account, create, headers
from test_account_members import ACCEPT, ROOT, _upgrade, invite, team
from test_workspace import ISSUER, ORIGIN, IdP, app

START = "/api/onboarding"
ORGANIZATION = {"name": "  Fieldwork  "}


def answered(c, workspace=None):
    headers = {SCOPE: workspace} if workspace else {}
    response = c.get("/api/workspace", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["answered"]


def call(owner, *, success, ordinal=0):
    return CostCall(
        owner=owner,
        trace_id="t",
        ordinal=ordinal,
        role="answer",
        created=time.time(),
        token_id="k",
        provider="openai",
        channel="api",
        model="m",
        operation="chat",
        source="api",
        state="reported",
        success=success,
        details={},
    )


def pending(c, idp, user="one"):
    first = idp.login(c, user, register=True, onboard=False)
    assert first.headers["location"] == "/onboarding"
    state = c.get(START)
    assert state.status_code == 200
    assert state.headers["cache-control"] == "no-store"
    return {"origin": ORIGIN, "X-CSRF-Token": state.json()["csrf_token"]}


async def test_sign_up_waits_for_an_organization_and_blocks_direct_access(
    storage, tmp_path, monkeypatch
):
    (tmp_path / "onboarding.html").write_text("Create your organization")
    monkeypatch.setattr(web, "ROOT", tmp_path)
    idp = IdP()
    with app(storage, idp) as c:
        assert c.get(START).status_code == 401
        assert c.get("/onboarding").headers["location"] == "/"
        auth = pending(c, idp)
        assert c.get("/onboarding").text == "Create your organization"
        for path in (
            "/",
            "/o/" + "b" * 32 + "/members",
            "/o/" + "b" * 32 + "/w/" + "a" * 32 + "/overview",
            "/o/" + "b" * 32 + "/w/" + "a" * 32 + "/setup",
        ):
            blocked = c.get(path)
            assert blocked.status_code == 303
            assert blocked.headers["location"] == "/onboarding"
        blocked_account = c.get("/api/account")
        assert blocked_account.status_code == 403
        assert blocked_account.headers.get("X-Organization-Required") == "true"
        assert c.get("/api/workspace", headers={SCOPE: "a" * 32}).status_code == 403
        assert c.post(ROOT, headers=auth, json={"name": "Skip"}).status_code == 403
        assert c.post(START, json=ORGANIZATION).status_code == 403
        wrong = {**auth, "origin": "https://other.invalid"}
        assert c.post(START, headers=wrong, json=ORGANIZATION).status_code == 403
        who = db.identity(ISSUER, "one")
        async with AsyncSession(storage) as s:
            assert await s.get(db.Organization, who) is None
            assert not (
                await s.exec(select(db.Membership).where(db.Membership.identity == who))
            ).all()
            assert not (
                await s.exec(select(db.Workspace).where(db.Workspace.identity == who))
            ).all()
        assert c.post("/auth/logout", headers=auth).status_code == 204
        again = idp.login(c, "one", onboard=False)
        assert again.headers["location"] == "/onboarding"


def test_onboarding_redirects_preserve_only_public_invitation_ids(storage):
    idp = IdP()
    link = "?invitation=" + "a" * 32
    with app(storage, idp) as c:
        assert (
            c.get("/onboarding" + link + "&token=private").headers["location"]
            == "/" + link
        )
        assert (
            c.get("/onboarding?invitation=bad&token=private").headers["location"] == "/"
        )
        auth = pending(c, idp)
        for page in ("/", "/o/" + "b" * 32 + "/members"):
            assert (
                c.get(page + link + "&token=private").headers["location"]
                == "/onboarding" + link
            )
        assert c.post(START, headers=auth, json=ORGANIZATION).status_code == 201
        assert (
            c.get("/onboarding" + link).headers["location"]
            == "/o/" + c.get("/api/account").json()["account"]["id"] + "/members" + link
        )


def test_signed_in_people_are_routed_before_rendering_public_forms(storage):
    idp = IdP()
    link = "?invitation=" + "c" * 32
    with app(storage, idp) as client:
        auth = pending(client, idp)
        for path in ("/", "/register"):
            waiting = client.get(path + link + "&token=private")
            assert waiting.status_code == 303
            assert waiting.headers["location"] == "/onboarding" + link
        assert client.post(START, headers=auth, json=ORGANIZATION).status_code == 201
        for path in ("/", "/register"):
            home = client.get(path)
            assert home.status_code == 303
            assert (
                home.headers["location"]
                == "/o/"
                + client.get("/api/account").json()["account"]["id"]
                + "/workspaces"
            )
            invited = client.get(path + link + "&token=private")
            assert invited.status_code == 303
            assert (
                invited.headers["location"]
                == "/o/"
                + client.get("/api/account").json()["account"]["id"]
                + "/members"
                + link
            )


async def test_first_workspace_and_its_history_commit_together(storage):
    idp = IdP()
    with app(storage, idp) as c:
        auth = pending(c, idp)
        async with storage.begin() as conn:
            before = await conn.scalar(text("SELECT count(*) FROM workspace"))
            await conn.execute(
                text(
                    "ALTER TABLE auditevent ADD CONSTRAINT reject_team CHECK (action <> 'team_created')"
                )
            )
        assert c.post(START, headers=auth, json=ORGANIZATION).status_code == 503
        assert c.get(START).status_code == 200
        assert c.get("/api/account").status_code == 403
        async with storage.begin() as conn:
            assert not await conn.scalar(
                text("SELECT EXISTS (SELECT 1 FROM organization WHERE NOT personal)")
            )
            assert await conn.scalar(text("SELECT count(*) FROM workspace")) == before
            await conn.execute(
                text("ALTER TABLE auditevent DROP CONSTRAINT reject_team")
            )
        assert c.post(START, headers=auth, json=ORGANIZATION).status_code == 201
        org = account(c)["account"]
        events = c.get(f"{ROOT}/{org['id']}/audit").json()["items"]
        assert [event["action"] for event in events] == ["team_created"]


def test_onboarding_creates_default_workspace_from_organization_name(storage):
    idp = IdP()
    with app(storage, idp) as c:
        auth = pending(c, idp)
        locked = c.post(START, headers=auth, json={**ORGANIZATION, "personal": True})
        assert locked.status_code == 422
        for value in (" ", "a" * 81, "not\x00valid"):
            bad = c.post(START, headers=auth, json={"name": value})
            assert bad.status_code == 422
        created = c.post(START, headers=auth, json=ORGANIZATION)
        assert created.status_code == 201, created.text
        body = account(c)
        (org,) = body["accounts"]
        (space,) = body["workspaces"]
        assert created.json() == {"account_id": org["id"], "workspace_id": space["id"]}
        assert org["name"] == "Fieldwork" and org["role"] == "owner" and not org["own"]
        assert space["is_default"] and space["name"] == "Default workspace"
        assert invite(c, org).status_code == 201
        assert c.post(START, headers=auth, json=ORGANIZATION).status_code == 409
        assert c.get(START).status_code == 409
        assert c.get("/onboarding").headers["location"] == f"/o/{org['id']}/workspaces"
        assert idp.login(c, "one").headers["location"] == "/"
        assert account(c)["accounts"] == [org]
        assert account(c)["workspaces"] == [space]


def test_concurrent_onboarding_cannot_create_duplicate_organizations(storage):
    idp = IdP()
    with app(storage, idp) as a, app(storage, idp) as b:
        one, two = pending(a, idp), pending(b, idp)
        with ThreadPoolExecutor(2) as pool:
            results = [
                pool.submit(c.post, START, headers=h, json=ORGANIZATION)
                for c, h in ((a, one), (b, two))
            ]
        assert sorted(r.result().status_code for r in results) == [201, 409]
        assert len(account(a)["accounts"]) == len(account(b)["workspaces"]) == 1


@pytest.mark.parametrize("addressed", [True, False])
def test_invited_person_can_join_directly_and_must_onboard_again_if_removed(
    storage, addressed
):
    idp = IdP()
    email = "guest@example.test"
    idp.claims = {"email": email, "email_verified": True}
    with team(storage) as (org, space, owner), app(storage, idp) as guest:
        auth = pending(guest, idp, "guest")
        entry = invite(owner, org, email=email if addressed else None).json()
        path = "/api/account/invitations/" + entry["id"]
        if addressed:
            assert guest.get(path).json()["name"] == org["name"]
            assert guest.get("/api/account").status_code == 403
            join = {"invitation_id": entry["id"]}
        else:
            join = {"token": entry["token"]}
        assert (
            guest.post(ACCEPT, headers=auth, json={"token": "wrong"}).status_code == 404
        )
        assert guest.get("/api/account").status_code == 403
        assert guest.post(ACCEPT, headers=auth, json=join).status_code == 200
        assert guest.post(ACCEPT, headers=auth, json=join).status_code == 404
        assert idp.login(guest, "guest").headers["location"] == "/"
        current = account(guest)
        assert [x["id"] for x in current["accounts"]] == [org["id"]]
        assert [x["id"] for x in current["workspaces"]] == [space]
        people = f"{ROOT}/{org['id']}/members"
        me = next(m for m in guest.get(people).json() if m["is_self"])
        assert (
            owner.delete(people + "/" + me["id"], headers=headers(owner)).status_code
            == 204
        )
        assert guest.get("/api/account").status_code == 403
        assert (
            guest.get(f"/o/{org['id']}/workspaces").headers["location"] == "/onboarding"
        )
        assert (
            idp.login(guest, "guest", onboard=False).headers["location"]
            == "/onboarding"
        )


async def test_only_a_successful_answer_completes_setup(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "one", register=True)
        space, other = c.headers[SCOPE], create(c, "Other")["id"]
        assert answered(c) is False
        for ordinal, success in enumerate((None, False)):
            async with AsyncSession(storage) as s, s.begin():
                s.add(call(space, success=success, ordinal=ordinal))
            assert answered(c) is False
        async with AsyncSession(storage) as s, s.begin():
            s.add(call(space, success=True, ordinal=2))
        assert answered(c) is True
        assert answered(c, other) is False


@pytest.mark.parametrize(("age", "expected"), [(1, False), (RAW_DAYS + 1, True)])
async def test_setup_stays_complete_after_call_details_expire(
    empty_database, age, expected
):
    # Older deployments retained daily totals without per-call success flags.
    async with empty_database.begin() as conn:
        await conn.run_sync(_upgrade, "005")
        await conn.execute(text("""
            INSERT INTO workspace(id,revision,config,rules,credentials)
            VALUES ('old',1,'{}','{}','{}'), ('recent',1,'{}','{}','{}')
        """))
        await conn.execute(
            text(
                "INSERT INTO costbucket(owner,span,bucket,data) VALUES ('old',86400,:bucket,'[]')"
            ),
            {"bucket": (int(time.time()) // DAY - age) * DAY},
        )
    async with AsyncSession(empty_database) as s, s.begin():
        s.add(call("recent", success=True))
    async with empty_database.begin() as conn:
        await conn.run_sync(_upgrade, "head")
    await totals.refresh(empty_database, int(time.time()) + 500 * DAY)
    assert await totals.answered(empty_database, "old") is expected
    assert await totals.answered(empty_database, "recent") is True


def test_workspace_reports_the_viewers_role(storage):
    with team(storage, "admin", "member") as (_, _, *clients):
        roles = [c.get("/api/workspace").json()["role"] for c in clients]
    assert roles == ["owner", "admin", "member"]


def test_page_paths_bind_organization_and_workspace(storage):
    idp = IdP()
    with app(storage, idp) as client:
        auth = pending(client, idp)
        created = client.post(START, headers=auth, json=ORGANIZATION).json()
        org = created["account_id"]
        workspace = created["workspace_id"]
        root = f"/o/{org}"
        assert client.get("/").headers["location"] == root + "/workspaces"
        other = "f" * 32
        assert client.get(f"/o/{other}/w/{workspace}/overview").status_code == 404
        assert client.get(f"/o/{other}/workspaces").status_code == 404
        assert (
            client.get(
                f"/o/{other}/w/{workspace}/overview", headers={"X-Account-ID": org}
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/workspace",
                headers={"X-Account-ID": other, "X-Workspace-ID": workspace},
            ).status_code
            == 404
        )


async def test_setup_survives_entire_cost_retention_window(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "one", register=True)
        owner = c.headers[SCOPE]
        other = create(c, "Other")["id"]
        async with AsyncSession(storage) as s, s.begin():
            s.add(call(owner, success=None))
            s.add(call(other, success=False, ordinal=1))
        async with AsyncSession(storage) as s, s.begin():
            await s.exec(
                text("UPDATE costcall SET success=true WHERE owner=:id"),
                params={"id": owner},
            )
        await totals.refresh(storage, int(time.time()))
        await totals.refresh(storage, int(time.time()) + 500 * DAY)
        async with AsyncSession(storage) as s:
            assert not await s.scalar(text("SELECT count(*) FROM costcall"))
            assert not await s.scalar(text("SELECT count(*) FROM costbucket"))
        assert answered(c) is True
        assert answered(c, other) is False

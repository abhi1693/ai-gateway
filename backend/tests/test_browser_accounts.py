"""One browser can keep multiple explicit, independently expiring sign-ins."""

import time
from urllib.parse import parse_qs, urlsplit

import database as db
from browser_sessions import COOKIE, FLOW
from sqlmodel.ext.asyncio.session import AsyncSession
from test_account import account, create, headers
from test_workspace import ISSUER, ORIGIN, IdP, app

BASE = "/auth/accounts"


def begin(c, idp, register=False):
    response = c.post(
        BASE + "/add", headers=headers(c), json={"create_account": register}
    )
    assert response.status_code == 200, response.text
    idp.params = parse_qs(urlsplit(response.json()["redirect"]).query)
    assert idp.params["prompt"] == ["login"]
    assert idp.params["max_age"] == ["0"]
    assert idp.params["code_challenge_method"] == ["S256"]
    return idp.params["state"][0]


def finish(c, state, who):
    response = c.get("/auth/callback", params={"code": who, "state": state})
    assert response.status_code == 303, response.text
    return response.headers["location"]


def connect(c, idp, who, register=True):
    assert (
        finish(c, begin(c, idp, register), who)
        == "/account/workspaces?account=connected"
    )
    return account(c)


def change(c, profile, action="switch", **kw):
    return c.post(
        BASE + "/" + action,
        headers=kw.get("headers") or headers(c),
        json={"account_id": profile},
    )


def test_browser_account_switch_and_logout(storage):
    idp = IdP()
    with app(storage, idp) as c:
        assert c.get(BASE).status_code == 401
        idp.login(c, "one", register=True)
        create(c, "Private A")
        first = account(c)
        a = first["active_account"]
        original = c.cookies[COOKIE]
        initial = headers(c)
        other = connect(c, idp, "two")
        b = other["active_account"]
        assert a != b and c.cookies[COOKIE] != original
        assert first["csrf_token"] != other["csrf_token"]
        assert [w["name"] for w in other["workspaces"]] == ["Default workspace"]
        assert {row["id"] for row in other["accounts"]} == {a, b}
        assert all(
            set(r) == {"id", "name", "email", "expires", "label"}
            for r in other["accounts"]
        )
        assert db.identity(ISSUER, "one") not in c.get(BASE).text
        assert c.get(BASE).headers["cache-control"] == "no-store"
        assert c.get("/api/workspace").status_code == 404
        assert c.get("/api/account/activity", headers=initial).status_code == 401
        assert change(c, a, headers=initial).status_code == 403
        assert (
            c.get(
                "/api/account", headers={"Cookie": COOKIE + "=" + original}
            ).status_code
            == 401
        )
        stale = headers(c)
        assert change(c, a).status_code == 204
        again = account(c)
        assert again["active_account"] == a
        assert again["workspaces"] == first["workspaces"]
        assert again["csrf_token"] not in (first["csrf_token"], other["csrf_token"])
        assert c.post("/auth/logout", headers=stale).status_code == 403
        assert change(c, b, "remove").status_code == 204
        assert len(account(c)["accounts"]) == 1
        assert change(c, b).status_code == 404
        other = connect(c, idp, "two", register=False)
        assert len(other["accounts"]) == 2
        active = other["active_account"]
        assert change(c, active, "remove").status_code == 204
        assert c.get("/api/account").status_code == 401
        chooser = c.get(BASE).json()
        assert chooser["active_account"] is None
        assert [p["id"] for p in chooser["accounts"]] == [a]
        assert (
            change(
                c, a, headers={"origin": ORIGIN, "X-CSRF-Token": chooser["csrf_token"]}
            ).status_code
            == 204
        )
        assert account(c)["active_account"] == a
        connect(c, idp, "two", register=False)
        assert c.post("/auth/logout", headers=headers(c)).status_code == 303
        assert c.get(BASE).status_code == 401
        assert c.get("/api/account").status_code == 401


def test_browser_account_link_is_explicit_and_bound_to_initiator(storage):
    idp = IdP()
    with app(storage, idp) as c, app(storage, idp) as other:
        idp.login(c, "one", register=True)
        idp.login(other, "two", register=True)
        first = account(c)
        foreign = account(other)["active_account"]
        assert change(c, foreign).status_code == 404
        assert change(c, foreign, "remove").status_code == 404
        for action, body in (
            ("add", {}),
            ("remove", {"account_id": first["active_account"]}),
            ("switch", {"account_id": first["active_account"]}),
        ):
            for bad in ({}, {**headers(c), "origin": "https://different.test"}):
                assert (
                    c.post(BASE + "/" + action, headers=bad, json=body).status_code
                    == 403
                )
        assert "registration-required" in finish(c, begin(c, idp), "unknown")
        assert account(c) == first
        state = begin(c, idp, register=True)
        other.cookies.set(FLOW, c.cookies[FLOW])
        assert (
            other.get(
                "/auth/callback", params={"code": "new", "state": state}
            ).status_code
            == 400
        )
        assert account(c) == first
        assert account(other)["active_account"] == foreign
        assert (
            c.get("/auth/callback", params={"code": "new", "state": state}).status_code
            == 400
        )
        same = connect(c, idp, "one", register=False)
        assert (
            same["active_account"] == first["active_account"]
            and len(same["accounts"]) == 1
        )
        idp.login(c, "two")
        assert len(account(c)["accounts"]) == 1
        assert change(c, first["active_account"]).status_code == 404


async def test_browser_account_expiry_and_restart(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "one", register=True)
        initial = account(c)
        a = initial["active_account"]
        b = connect(c, idp, "two")["active_account"]
        state = begin(c, idp)
        assert change(c, a).status_code == 204
        assert (
            c.get("/auth/callback", params={"state": state, "code": "two"}).status_code
            == 400
        )
        cookie = c.cookies[COOKIE]
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Browser, db.digest(cookie))
        profiles = row.data["accounts"]
        assert profiles[a]["expires"] == initial["accounts"][0]["expires"]
        row.data = {
            **row.data,
            "accounts": {
                **profiles,
                a: {**profiles[a], "expires": int(time.time()) - 1},
            },
        }
    with app(storage, idp) as c:
        c.cookies.set(COOKIE, cookie, domain="router.test")
        assert c.get("/api/account").status_code == 401
        chooser = c.get(BASE).json()
        assert chooser["active_account"] is None and [
            p["id"] for p in chooser["accounts"]
        ] == [b]
        proof = {"origin": ORIGIN, "X-CSRF-Token": chooser["csrf_token"]}
        add = c.post(BASE + "/add", headers=proof, json={})
        idp.params = parse_qs(urlsplit(add.json()["redirect"]).query)
        assert (
            finish(c, idp.params["state"][0], "new")
            == "/?account=registration-required"
        )
        assert c.get(BASE).json() == chooser
        assert change(c, a, headers=proof).status_code == 404
        assert (
            c.put(BASE + "/" + a, headers=proof, json={"label": "Expired"}).status_code
            == 404
        )
        assert change(c, b, headers=proof).status_code == 204
        assert account(c)["active_account"] == b
        assert change(c, a).status_code == 404


def test_label_follows_the_verified_account_across_sign_ins(storage):
    idp = IdP()
    with app(storage, idp) as c, app(storage, idp) as other:
        idp.login(c, "first", register=True)
        idp.login(other, "first")
        initial = account(c)
        key = initial["active_account"]
        path = BASE + "/" + key
        assert c.put(path, json={"label": "unsafe"}).status_code == 403
        assert (
            other.put(
                path, headers=headers(other), json={"label": "unsafe"}
            ).status_code
            == 404
        )
        assert (
            c.put(path, headers=headers(c), json={"label": "x\ny"}).status_code == 422
        )
        assert (
            c.put(path, headers=headers(c), json={"label": "  Research   "}).status_code
            == 204
        )
        assert account(c)["accounts"][0]["label"] == "Research"
        assert c.put(path, headers=headers(c), json={"label": "Lab"}).status_code == 204
        assert account(c)["accounts"][0]["label"] == "Lab"
        assert account(c)["name"] == initial["name"]
        assert c.post("/auth/logout", headers=headers(c)).status_code == 303
        idp.login(c, "first")
        fresh = account(c)
        assert fresh["active_account"] != key
        assert fresh["accounts"][0]["label"] == "Lab"
        assert account(other)["accounts"][0]["label"] == "Lab"
        assert other.get(BASE).json()["accounts"][0]["label"] == "Lab"
        assert (
            c.put(path, headers=headers(c), json={"label": "stale"}).status_code == 404
        )
        path = BASE + "/" + fresh["active_account"]
        assert connect(c, idp, "first", register=False)["accounts"][0]["label"] == "Lab"
        assert c.put(path, headers=headers(c), json={"label": ""}).status_code == 204
        assert account(c)["accounts"][0]["label"] is None
        assert account(other)["accounts"][0]["label"] is None


async def test_account_label_replaces_only_the_selected_sign_ins_legacy_name(storage):
    idp = IdP()
    with app(storage, idp) as c, app(storage, idp) as other:
        idp.login(c, "first", register=True)
        first = account(c)["active_account"]
        idp.login(other, "first")
        second = connect(c, idp, "second")["active_account"]
        # Simulate a label saved under the old, explicitly browser-only policy.
        async with AsyncSession(storage) as s, s.begin():
            row = await s.get(db.Browser, db.digest(c.cookies[COOKIE]))
            profiles = row.data["accounts"]
            row.data = {
                **row.data,
                "accounts": {
                    **profiles,
                    first: {**profiles[first], "label": "Old local label"},
                },
            }

        def names():
            return {a["id"]: a["label"] for a in c.get(BASE).json()["accounts"]}

        assert names() == {first: "Old local label", second: None}
        assert account(other)["accounts"][0]["label"] is None
        path = BASE + "/" + first
        assert (
            c.put(path, headers=headers(c), json={"label": "Work"}).status_code == 204
        )
        assert names() == {first: "Work", second: None}
        assert account(c)["active_account"] == second
        assert account(other)["accounts"][0]["label"] == "Work"
        assert c.put(path, headers=headers(c), json={"label": "   "}).status_code == 204
        assert names() == {first: None, second: None}
        assert account(other)["accounts"][0]["label"] is None


async def test_upgrade_keeps_existing_browser_and_its_expiry(empty_database):
    from alembic import command
    from auth import Login, session_policy
    from sqlalchemy import text

    def before(connection):
        migration = db.migration_config()
        migration.attributes["connection"] = connection
        command.upgrade(migration, "021")

    async with empty_database.begin() as conn:
        await conn.run_sync(before)
    who = db.identity(ISSUER, "owner")
    policy = session_policy(Login(issuer=ISSUER, origin=ORIGIN, client_id="client"))
    until = int(time.time()) + 300
    async with AsyncSession(empty_database) as s, s.begin():
        # Insert against the historical shape, independent of current ORM fields.
        workspace = "c" * 32
        await s.exec(
            text("""
            INSERT INTO workspace (id, identity, name, description, is_default, version, registered_at, revision, config, rules, credentials)
            VALUES (:id,:identity,'Default workspace','',true,1,:now,1,
                    '{"providers": {}, "accounts": {}, "projects": {}}','{}','{}')
        """),
            params={"id": workspace, "identity": who, "now": int(time.time())},
        )
        s.add(
            db.Browser(
                digest=db.digest("old-cookie"),
                expires=until,
                data={
                    "identity": who,
                    "csrf": "same",
                    "name": "Existing owner",
                    "email": None,
                    "policy": policy,
                    "origin": ORIGIN,
                },
            )
        )
        s.add(
            db.Browser(
                digest=db.digest("pending-flow"), expires=until, data={"state": "nonce"}
            )
        )
    await db.bootstrap(empty_database)
    async with AsyncSession(empty_database) as s:
        assert (await s.get(db.Browser, db.digest("pending-flow"))).data == {
            "state": "nonce"
        }
    with app(empty_database, IdP()) as c:
        c.cookies.set(COOKIE, "old-cookie", domain="router.test")
        state = account(c)
        assert state["name"] == "Existing owner"
        assert state["accounts"][0]["expires"] == until
        assert state["active_account"] == state["accounts"][0]["id"]
        assert state["workspaces"][0]["id"] == workspace
        assert state["csrf_token"] == "same"

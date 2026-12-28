"""A browser holds exactly one sign-in at a time."""

import time

import pytest
from identity.browser_sessions import COOKIE, FLOW
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_account import account, headers
from test_workspace import ISSUER, IdP, app, start_login


def cookie(value):
    return {"Cookie": COOKIE + "=" + value}


async def test_new_sign_in_replaces_the_previous_person(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "one", register=True)
        first, original, stale = account(c), c.cookies[COOKIE], headers(c)
        idp.login(c, "two", register=True)
        second = account(c)
        assert c.cookies[COOKIE] != original
        assert second["csrf_token"] != first["csrf_token"]
        assert second["workspaces"][0]["id"] != first["workspaces"][0]["id"]
        # A tab opened for the first person cannot act as the second.
        assert c.get("/api/account/activity", headers=stale).status_code == 401
        assert c.post("/auth/logout", headers=stale).status_code == 403
        assert c.get("/api/account", headers=cookie(original)).status_code == 401
        async with AsyncSession(storage) as s:
            (row,) = (await s.exec(select(db.Browser))).all()
        assert row.data["account"]["identity"] == db.identity(ISSUER, "two")


def test_account_response_describes_one_person(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.claims = {"name": "River", "email": "r@example.test"}
        idp.login(c, "one", register=True)
        body = account(c)
        assert body.keys() == {
            "avatar_url",
            "name",
            "email",
            "csrf_token",
            "workspaces",
            "account",
            "accounts",
        }
        assert body["avatar_url"] is None
        # The provider did not verify this address.
        assert (body["name"], body["email"]) == ("River", None)
        assert db.identity(ISSUER, "one") not in c.get("/api/account").text


def test_account_chooser_endpoints_are_gone(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "one", register=True)
        paths = {getattr(route, "path", "") for route in c.app.routes}
        assert "/auth/logout" in paths
        assert not {path for path in paths if path.startswith("/auth/accounts")}
        # Without a route the token-protected gateway answers, not the session.
        response = c.post("/auth/accounts/switch", headers=headers(c), json={})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_api_key"


def test_sign_out_requires_proof_and_ends_the_session(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "one", register=True)
        original = c.cookies[COOKIE]
        assert c.post("/auth/logout").status_code == 403
        assert account(c)
        assert start_login(c).status_code == 200
        assert FLOW in c.cookies
        response = c.post("/auth/logout", headers=headers(c))
        assert response.status_code == 204
        assert response.content == b""
        assert "location" not in response.headers
        assert response.headers["cache-control"] == "no-store"
        assert COOKIE not in c.cookies and FLOW not in c.cookies
        assert c.get("/api/account", headers=cookie(original)).status_code == 401


def test_unregistered_sign_in_does_not_keep_the_previous_person(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "one", register=True)
        response = idp.login(c, "unknown")
        assert response.headers["location"] == "/?registration=required"
        assert c.get("/api/account").status_code == 401


@pytest.mark.parametrize("change", ["expired", "earlier format"])
async def test_unusable_session_requires_a_fresh_sign_in(storage, change):
    idp = IdP()
    with app(storage, idp) as c:
        idp.login(c, "one", register=True)
        async with AsyncSession(storage) as s, s.begin():
            row = await s.get(db.Browser, db.digest(c.cookies[COOKIE]))
            if change == "expired":
                row.expires = int(time.time()) - 1
            else:
                profile = row.data["account"]
                rest = {k: v for k, v in row.data.items() if k != "account"}
                row.data = {**rest, "accounts": {"a": profile}, "active": "a"}
        assert c.get("/api/account").status_code == 401
        assert idp.login(c, "one").status_code == 303
        assert account(c)["workspaces"]


async def test_hosted_grant_cannot_move_between_sessions_for_the_same_user(storage):
    idp = IdP()
    with app(storage, idp) as first, app(storage, idp) as second:
        idp.login(first, "one", register=True)
        idp.login(second, "one")
        async with AsyncSession(storage) as s, s.begin():
            source = await s.get(db.Browser, db.digest(first.cookies[COOKIE]))
            target = await s.get(db.Browser, db.digest(second.cookies[COOKIE]))
            target.data = {**target.data, "userinfo": source.data["userinfo"]}
        assert second.get("/api/account").status_code == 401
        assert first.get("/api/account").status_code == 200

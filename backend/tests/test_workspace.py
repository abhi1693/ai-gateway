import asyncio
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from api.workspace import FeatureChange, workspace_app
from config.settings import Provider, Settings
from conftest import member_workspace, own
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from identity.auth import Login
from identity.browser_sessions import COOKIE
from identity.oidc import challenge
from inference.service import Router
from providers import BUILTINS
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

ORIGIN = "https://router.test"
ISSUER = "https://login.test"
URL = "https://provider.test/v1"
PROVIDER = {"provider_id": "mistral", "method": "api_key"}


def start_login(client, *, register=False, invitation=None, query=None, headers=None):
    origin = str(client.base_url).rstrip("/")
    return client.post(
        "/auth/start",
        json={"intent": "register" if register else "login", "invitation": invitation},
        headers={"origin": origin} if headers is None else headers,
        params=query,
    )


class IdP:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.bad = False
        self.age = 0
        self.methods = ["S256"]
        self.claims = {}
        self.subjects = {}

    def __call__(self, request):
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "token_endpoint": ISSUER + "/token",
                    "authorization_endpoint": ISSUER + "/authorize",
                    "jwks_uri": ISSUER + "/keys",
                    "code_challenge_methods_supported": self.methods,
                },
            )
        if request.url.path == "/oidc/v1/userinfo":
            token = request.headers["authorization"].removeprefix("Bearer ")
            return httpx.Response(200, json={"sub": self.subjects[token]})
        if request.url.path == "/keys":
            return httpx.Response(
                200,
                json={
                    "keys": [
                        json.loads(
                            jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key())
                        )
                    ]
                },
            )
        assert request.url.path == "/token"
        form = parse_qs(request.content.decode())
        assert challenge(form["code_verifier"][0]) == self.params["code_challenge"][0]
        now = int(time.time())
        token = jwt.encode(
            {
                "iss": ISSUER,
                "sub": form["code"][0],
                "iat": now,
                **({"auth_time": now - self.age} if self.age is not None else {}),
                "exp": now + 120,
                "aud": self.params["client_id"][0],
                "nonce": "invalid" if self.bad else self.params["nonce"][0],
                **self.claims,
            },
            self.key,
            algorithm="RS256",
        )
        access = str(len(self.subjects))
        self.subjects[access] = self.claims.get("sub", form["code"][0])
        return httpx.Response(
            200,
            json={"id_token": token, "access_token": access, "token_type": "Bearer"},
        )

    def login(self, client, user, *, register=False, tamper=False, onboard=True):
        start = start_login(
            client, register=register, query={"register": "1"} if tamper else None
        )
        assert start.status_code == 200, start.text
        destination = start.json()["redirect"]
        self.params = parse_qs(urlsplit(destination).query)
        assert self.params["max_age"] == ["0"]
        assert self.params["prompt"] == ["create" if register else "login"]
        assert self.params["code_challenge_method"] == ["S256"]
        callback = {"code": user, "state": self.params["state"][0]}
        if tamper:
            callback["register"] = "1"
        response = client.get("/auth/callback", params=callback)
        assert client.get("/auth/callback", params=callback).status_code == 400
        landing = response.headers.get("location", "")
        if landing == "/onboarding" and onboard:
            # Submit the organization name as the browser does.
            start = client.get("/api/onboarding")
            assert start.status_code == 200, start.text
            profile = start.json()
            result = client.post(
                "/api/onboarding",
                headers={
                    "origin": str(client.base_url).rstrip("/"),
                    "X-CSRF-Token": profile["csrf_token"],
                },
                json={
                    "name": (profile["name"] or profile["email"] or "Personal")[:80],
                },
            )
            assert result.status_code == 201, result.text
        if landing == "/" or (landing == "/onboarding" and onboard):
            # The previous person's workspace is not part of this sign-in.
            client.headers.pop("X-Workspace-ID", None)
            account = client.get("/api/account").json()
            client.headers["X-Workspace-ID"] = account["workspaces"][0]["id"]
        return response


def app(storage, idp):
    cfg = Login(
        issuer=ISSUER,
        origin=ORIGIN,
        client_id="client",
    )
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))

    def provider(request):
        assert request.headers["authorization"] == "Bearer user-secret"
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"data": [{"id": "m"}]})

    api.mount("/", Router(storage, None, httpx.MockTransport(provider)))
    return TestClient(api, base_url=ORIGIN, follow_redirects=False)


async def test_workspace_accounts_are_database_bound(storage):
    from gateway import workspace_root

    async with AsyncSession(storage) as session, session.begin():
        owner = await member_workspace(session, db.identity(ISSUER, "subscriber"))
        other = await member_workspace(session, db.identity(ISSUER, "second"))
        assert not owner.config["accounts"]
        assert not owner.config["providers"]
        assert not owner.config["auto_reset"]
        db.set_account(owner, "primary", "synthetic-key")
        assert "synthetic-key" not in json.dumps(owner.config)
        first_id, second_id = owner.id, other.id

    workers = await db.worker_configs(storage)
    assert set(workers) == {first_id}
    profile = workers[first_id].accounts["primary"]
    assert (
        db.account_key(first_id, "primary", profile).get_secret_value()
        == "synthetic-key"
    )
    with pytest.raises(ValueError):
        db.account_key(second_id, "primary", profile)
    with pytest.raises(ValueError):
        db.account_key(first_id, "different", profile)
    with pytest.raises(ValueError):
        workspace_root(None, "local")


async def test_browser_session_survives_recreation_and_respects_identity_boundary(
    storage,
):
    idp = IdP()
    cfg = Login(
        issuer=ISSUER,
        client_id="client",
        origin=ORIGIN,
        extra_scopes=["org:one", "profile"],
    )

    def start(config):
        api = workspace_app(storage, config, httpx.MockTransport(idp))
        return TestClient(api, base_url=ORIGIN, follow_redirects=False)

    with start(cfg) as client:
        idp.login(client, "member", register=True)
        sid = client.cookies.get(COOKIE)
        expected = client.get("/api/workspace").json()
    async with AsyncSession(storage) as session:
        expires = (await session.get(db.Browser, db.digest(sid))).expires
    await db.bootstrap(storage)
    async with AsyncSession(storage) as session:
        assert (await session.get(db.Browser, db.digest(sid))).expires == expires
    for change in (
        {"issuer": "https://other.test"},
        {"client_id": "different"},
        {"extra_scopes": ["org:two"]},
    ):
        with start(cfg.model_copy(update=change)) as other:
            other.cookies.set(COOKIE, sid)
            assert other.get("/api/workspace").status_code == 401
    revised = cfg.model_copy(update={"extra_scopes": ["profile", "org:one"]})
    with start(revised) as restarted:
        restarted.cookies.set(COOKIE, sid)
        restarted.headers["X-Workspace-ID"] = expected["owner"]
        refreshed = restarted.get("/api/workspace").json()
        assert refreshed["owner"] == expected["owner"]
        assert refreshed["provider_catalog"] == expected["provider_catalog"]
        headers = {"origin": ORIGIN, "X-CSRF-Token": expected["csrf_token"]}
        assert restarted.post("/auth/logout", headers=headers).status_code == 204
    with start(cfg) as again:
        again.cookies.set(COOKIE, sid)
        assert again.get("/api/workspace").status_code == 401


async def test_signup_and_returning_user_keep_one_private_workspace(storage):
    idp = IdP()
    with app(storage, idp) as client:
        assert idp.login(client, "first", register=True).status_code == 303
        first = client.get("/api/workspace").json()
        assert first["owner"] != "local"
        assert not first["codex"]
        assert not first["providers"]
        headers = {"origin": ORIGIN, "X-CSRF-Token": first["csrf_token"]}
        for name in ("hosted", "second"):
            assert (
                client.post(
                    "/api/workspace/providers/" + name,
                    headers=headers,
                    json={**PROVIDER, "api_key": "user-secret"},
                ).status_code
                == 200
            )
        assert idp.login(client, "second", register=True).status_code == 303
        other = client.get("/api/workspace").json()
        assert other["owner"] != first["owner"]
        assert not other["providers"]
        assert idp.login(client, "first").status_code == 303
        again = client.get("/api/workspace").json()
        assert again["owner"] == first["owner"]
        assert set(again["providers"]) == {"hosted", "second"}
        assert await db.worker_configs(storage) == {}


async def test_sign_in_cannot_register_or_grant_access(storage):
    idp = IdP()
    with app(storage, idp) as client:
        for headers in ({}, {"origin": "https://other.test"}):
            for register in (False, True):
                assert (
                    start_login(client, register=register, headers=headers).status_code
                    == 403
                )
        response = idp.login(client, "unknown", tamper=True)
        assert response.headers["location"] == "/?registration=required"
        assert COOKIE not in client.cookies
        assert client.get("/api/workspace").status_code == 401
        assert (
            client.post("/api/workspace/tokens", json={"name": "invalid"}).status_code
            == 401
        )
        async with AsyncSession(storage) as session:
            assert (
                await session.exec(
                    select(db.Workspace).where(db.Workspace.identity.is_not(None))
                )
            ).first() is None
            assert (await session.exec(select(db.Browser))).first() is None


@pytest.mark.parametrize("age", [None, 3600, -60])
def test_fresh_authentication_required(storage, age):
    idp = IdP()
    with app(storage, idp) as client:
        idp.age = age
        assert idp.login(client, "user", register=True).status_code == 400
        idp.age = 0
        landing = idp.login(client, "user", register=True).headers["location"]
        assert landing == "/onboarding"
        client.cookies.clear()
        idp.age = age
        assert idp.login(client, "user").status_code == 400
        assert client.get("/api/workspace").status_code == 401


def test_organization_routing_for_both_flows(storage, monkeypatch):
    monkeypatch.setenv("AUTH_PROVIDER", "zitadel")
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("OIDC_CLIENT_ID", "client")
    monkeypatch.setenv("OIDC_ORIGIN", ORIGIN)
    monkeypatch.setenv("OIDC_EXTRA_SCOPES", '["openid","urn:example:org:123"]')
    api = workspace_app(storage, Login.load(), httpx.MockTransport(IdP()))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as client:
        login = start_login(client, query={"scope": "other"}).json()["redirect"]
        registration = start_login(client, register=True).json()["redirect"]
        for url in (login, registration):
            params = parse_qs(urlsplit(url).query)
            assert params["scope"] == ["openid profile email urn:example:org:123"]
            assert params["code_challenge_method"] == ["S256"]


def test_registration_prompt_is_separate_from_login(storage):
    idp = IdP()
    cfg = Login(issuer=ISSUER, origin=ORIGIN, client_id="client")
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as client:
        url = start_login(client, register=True).json()["redirect"]
        assert parse_qs(urlsplit(url).query)["prompt"] == ["create"]
        url = start_login(client).json()["redirect"]
        assert parse_qs(urlsplit(url).query)["prompt"] == ["login"]


async def test_catalog_constrains_auth_and_credential_destination(storage, monkeypatch):
    monkeypatch.setenv("GEMINI_OAUTH_CLIENT_ID", "")
    idp = IdP()
    cfg = Login(
        issuer=ISSUER,
        origin=ORIGIN,
        client_id="client",
    )
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as client:
        idp.login(client, "owner", register=True)
        config = client.get("/api/workspace").json()

        methods = {item["id"]: item["methods"] for item in config["provider_catalog"]}
        assert set(methods) == {item.id for item in BUILTINS}
        assert methods["openai"] == methods["xai"] == ["oauth", "api_key"]
        assert methods["gemini"] == methods["anthropic"] == ["api_key"]
        choices = {item["id"]: item for item in config["provider_catalog"]}
        assert choices["openai"]["icon"] == "openai"
        assert choices["gemini"]["oauth_description"] is None
        assert "Grok" in choices["xai"]["oauth_description"]
        profiles = client.get("/api/account/catalog").json()["providers"]
        for profile in profiles:
            if profile["id"] in choices:
                published = choices[profile["id"]]["profile"]
                assert published["description"]
                assert all(published[key] == profile[key] for key in published)
        headers = {"origin": ORIGIN, "X-CSRF-Token": config["csrf_token"]}
        path = "/api/workspace/providers/myaccount"
        data = {"provider_id": "gemini", "method": "api_key"}
        assert client.post(path, headers=headers, json=data).status_code == 400
        assert (
            client.post(
                path, headers=headers, json={**data, "method": "keyless"}
            ).status_code
            == 403
        )
        assert (
            client.post(
                path, headers=headers, json={**data, "method": "oauth"}
            ).status_code
            == 422
        )
        data["api_key"] = "secret-test"
        assert (
            client.post(
                path, headers=headers, json={**data, "base_url": "https://localhost"}
            ).status_code
            == 422
        )
        assert client.post(path, headers=headers, json=data).is_success
        assert (
            client.put(
                path, headers=headers, json={**data, "provider_id": "xai"}
            ).status_code
            == 400
        )
        info = client.get("/api/workspace").json()["providers"]["myaccount"]
        assert info["provider_id"] == "gemini"
        assert info["has_key"]
        assert (
            info["base_url"]
            == "https://generativelanguage.googleapis.com/v1beta/openai"
        )
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, config["owner"])
            assert (
                row.config["providers"]["myaccount"]["base_url"]
                == "https://generativelanguage.googleapis.com/v1beta/openai"
            )


async def test_revoke_keeps_token_when_job_cancellation_fails(storage, monkeypatch):
    async with AsyncSession(storage) as session, session.begin():
        token = db.ApiToken(
            digest="synthetic",
            owner="local",
            issued_to="local",
            label="test",
            project="app",
        )
        identifier = token.id
        session.add(token)

    async def fail_cancel(session, owner, token_id):
        assert (owner, token_id) == ("local", identifier)
        raise RuntimeError("cancellation failed")

    monkeypatch.setattr("storage.job_store.cancel_pending", fail_cancel)
    with pytest.raises(RuntimeError, match="cancellation failed"):
        await db.mutate(storage, "local", "revoke", name=identifier)
    async with AsyncSession(storage) as session:
        assert await session.get(db.ApiToken, "synthetic") is not None


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ({"video_generation": False}, "Video is an account setting"),
        ({"circuit_breaker": {}}, "Circuit breakers are an account setting"),
    ],
)
async def test_model_features_reject_account_options_atomically(
    storage, options, error
):
    saved = await db.mutate(
        storage, "local", "add", name="private", provider=Provider(base_url=URL)
    )
    change = FeatureChange(
        revision=saved["revision"], model="m", flags={"streaming": False}, **options
    )
    with pytest.raises(ValueError, match=error):
        await db.mutate(
            storage, "local", "features", name="private", feature_change=change
        )
    async with AsyncSession(storage) as session:
        row = await session.get(db.Workspace, "local")
        assert row.revision == saved["revision"]
        assert "private" not in row.config.get("features", {})


@pytest.mark.parametrize(
    "action, error",
    [("create_alias", "Alias required"), ("features", "Feature change required")],
)
async def test_missing_mutation_body_preserves_revision(storage, action, error):
    with pytest.raises(ValueError, match=error):
        await db.mutate(storage, "local", action, name="one", revision=1)
    async with AsyncSession(storage) as session:
        row = await session.get(db.Workspace, "local")
        assert row.revision == 1
        assert "one" not in row.config.get("aliases", {})


def test_rule_and_token_crud(storage):
    idp = IdP()
    with app(storage, idp) as client:

        def enroll(user):
            idp.login(client, user, register=True)
            return {
                "origin": ORIGIN,
                "X-CSRF-Token": client.get("/api/workspace").json()["csrf_token"],
            }

        alice = enroll("a")
        path = "/api/workspace/providers/primary"
        assert client.post(
            path, headers=alice, json={**PROVIDER, "api_key": "user-secret"}
        ).is_success
        rules = path + "/models"
        for enabled in (False, True):
            assert client.put(
                rules, headers=alice, json={"model": "family/id", "enabled": enabled}
            ).is_success
            assert (
                client.get("/api/workspace").json()["rules"]["primary"]["family/id"]
                is enabled
            )
        token = client.post(
            "/api/workspace/tokens", headers=alice, json={"name": "initial"}
        ).json()
        url = "/api/workspace/tokens/" + token["id"]
        assert client.patch(url, headers=alice, json={"name": "renamed"}).is_success
        assert client.get("/api/workspace").json()["tokens"][0]["name"] == "renamed"
        bob = enroll("b")
        assert client.patch(url, headers=bob, json={"name": "other"}).status_code == 400
        assert (
            client.delete(rules, params={"model": "family/id"}, headers=bob).status_code
            == 400
        )
        idp.login(client, "a")
        alice["X-CSRF-Token"] = client.get("/api/workspace").json()["csrf_token"]
        assert client.delete(
            rules, params={"model": "family/id"}, headers=alice
        ).is_success
        assert not client.get("/api/workspace").json()["rules"]["primary"]
        assert client.delete(url, headers=alice).is_success


@pytest.mark.parametrize(
    "path", ["/.well-known/openid-configuration", "/token", "/keys"]
)
def test_sign_in_rejects_non_object_provider_response(storage, path):
    idp = IdP()

    def provider(request):
        if request.url.path == path:
            return httpx.Response(200, json=[])
        return idp(request)

    with app(storage, provider) as client:
        if path == "/.well-known/openid-configuration":
            assert start_login(client).status_code == 503
        else:
            assert idp.login(client, "owner").status_code == 400
        assert client.get("/api/account").status_code == 401


def test_login_denials(storage):
    idp = IdP()
    with app(storage, idp) as c:
        idp.bad = True
        assert idp.login(c, "owner").status_code == 400
        assert c.get("/api/workspace").status_code == 401
        idp.methods = ["plain"]
        assert start_login(c).status_code == 503


async def test_per_user_crud_and_revocation(storage):
    idp = IdP()
    with app(storage, idp) as client:

        def login(subject):
            assert idp.login(client, subject, register=True).status_code == 303
            config = client.get("/api/workspace").json()
            assert not config["codex"]
            assert not config["providers"]
            return {"origin": ORIGIN, "X-CSRF-Token": config["csrf_token"]}

        alice = login("alice")
        assert (
            client.post("/api/workspace/tokens", json={"name": "a"}).status_code == 403
        )
        path = "/api/workspace/providers/local"
        payload = {**PROVIDER, "api_key": "user-secret"}
        assert (
            client.post(
                path,
                headers=alice,
                json={**payload, "provider_id": "unapproved"},
            ).status_code
            == 403
        )
        assert client.post(path, headers=alice, json=payload).status_code == 200
        assert (
            client.put(
                path, headers=alice, json={**PROVIDER, "concurrency": 2}
            ).status_code
            == 200
        )
        assert "user-secret" not in client.get("/api/workspace").text
        token = client.post(
            "/api/workspace/tokens", headers=alice, json={"name": "service"}
        ).json()
        assert token["token"] not in client.get("/api/workspace").text
        auth = {"Authorization": "Bearer " + token["token"]}

        def models():
            return client.get("/v1/models", headers=auth).json()["data"]

        assert models()[0]["id"] == "local/m"
        for enabled in (False, True):
            assert (
                client.put(
                    path + "/models",
                    headers=alice,
                    json={"model": "m", "enabled": enabled},
                ).status_code
                == 200
            )
            assert bool(models()) == enabled
            if not enabled:
                assert (
                    client.post(
                        "/v1/chat/completions",
                        headers=auth,
                        json={
                            "model": "local/m",
                            "messages": [{"role": "user", "content": "test"}],
                        },
                    ).status_code
                    == 404
                )
        sid = client.cookies.get(COOKIE)
        assert client.post("/auth/logout", headers=alice).status_code == 204
        assert (
            client.get(
                "/api/workspace", headers={**auth, "Cookie": COOKIE + "=" + sid}
            ).status_code
            == 401
        )
        bob = login("bob")
        revoke = "/api/workspace/tokens/" + token["id"]
        assert client.delete(revoke, headers=bob).status_code == 400
        assert client.delete(path, headers=bob).status_code == 400
        assert client.post(path, headers=bob, json=payload).status_code == 200
        assert (
            client.put(
                path + "/models", headers=bob, json={"model": "m", "enabled": False}
            ).status_code
            == 200
        )
        assert models()[0]["id"] == "local/m"
        assert idp.login(client, "alice").status_code == 303
        alice["X-CSRF-Token"] = client.get("/api/workspace").json()["csrf_token"]
        assert client.delete(path, headers=alice).status_code == 200
        assert not models()
        assert client.delete(revoke, headers=alice).status_code == 200
        assert client.get("/v1/models", headers=auth).status_code == 401
        async with AsyncSession(storage) as s:
            for row in await s.exec(select(db.Workspace)):
                assert "user-secret" not in repr(row)


async def test_only_an_owner_can_activate_a_provisioned_workspace(storage):
    founder = db.identity(ISSUER, "founder")
    guest = db.identity(ISSUER, "guest")
    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        await own(session, row, founder)
        await db.add_member(session, row.identity, guest, "member")
        assert await db.login_state(session, guest, register=True) == "onboarding"
        assert await db.login_state(session, founder, register=True) == "active"
        assert await db.login_state(session, guest, register=False) == "active"


async def test_registered_workspace_tokens_and_restart(storage):
    from unittest.mock import AsyncMock

    owner = "ab" * 16
    pool = AsyncMock()
    pool.visible_models.return_value = {"m", "other"}

    def models(token):
        with TestClient(router_app(), base_url=ORIGIN) as client:
            rows = client.get(
                "/v1/models", headers={"Authorization": "Bearer " + token}
            ).json()["data"]
            return {row["id"] for row in rows}

    def router_app():
        api = workspace_app(storage)
        api.mount("/", Router(storage, {owner: pool}))
        return api

    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        row.id = owner
        assert not row.identity
        assert (await session.exec(select(db.ApiToken))).first() is None
        await own(session, row, db.identity(ISSUER, "alice"))
    idp = IdP()
    with app(storage, idp) as client:
        assert (
            idp.login(client, "alice").headers["location"] == "/?registration=required"
        )
        assert client.get("/api/workspace").status_code == 401
        assert idp.login(client, "alice", register=True).status_code == 303
        headers = {
            "origin": ORIGIN,
            "X-CSRF-Token": client.get("/api/workspace").json()["csrf_token"],
        }
        assert (
            client.post(
                "/api/workspace/tokens",
                headers=headers,
                json={"name": "bad", "project": "other"},
            ).status_code
            == 400
        )
        project = client.post(
            "/api/workspace/tokens",
            headers=headers,
            json={"name": "test", "project": "app"},
        ).json()["token"]
        person = client.post(
            "/api/workspace/tokens", headers=headers, json={"name": "test"}
        ).json()["token"]
    assert models(project) == models(person) == {"one/m", "one/other"}
    await db.mutate(storage, owner, "disable", name="one", model="m")
    await db.bootstrap(storage)
    assert models(project) == models(person) == {"one/other"}
    await db.mutate(storage, owner, "enable", name="one", model="m")
    assert "one/m" in models(person)
    async with AsyncSession(storage) as s:
        assert await s.get(db.ApiToken, person) is None
        assert (await s.get(db.ApiToken, db.digest(person))).owner == owner


async def test_provider_update_never_moves_credentials(storage):
    await db.mutate(
        storage,
        "local",
        "add",
        name="private",
        provider=Provider(base_url=URL),
        key="sensitive",
        projects=["app"],
    )
    async with AsyncSession(storage) as s:
        row = await s.get(db.Workspace, "local")
        assert db.read_key(row, "private") == "sensitive"
        assert "sensitive" not in repr(row)
    await db.mutate(
        storage,
        "local",
        "update",
        name="private",
        provider=Provider(base_url="https://other.test/v1"),
    )
    async with AsyncSession(storage) as s:
        assert db.read_key(await s.get(db.Workspace, "local"), "private") is None
    await db.mutate(storage, "local", "remove", name="private")
    async with AsyncSession(storage) as session:
        assert db.configuration(await session.get(db.Workspace, "local")).projects[
            "app"
        ].providers == ["codex"]


async def test_provider_project_assignment_distinguishes_omitted_and_empty(storage):
    provider = Provider(base_url=URL)
    await db.mutate(
        storage, "local", "add", name="private", provider=provider, projects=["app"]
    )
    await db.mutate(storage, "local", "update", name="private", provider=provider)
    async with AsyncSession(storage) as session:
        row = await session.get(db.Workspace, "local")
        assert row.config["projects"]["app"]["providers"] == ["codex", "private"]

    await db.mutate(
        storage, "local", "update", name="private", provider=provider, projects=[]
    )
    async with AsyncSession(storage) as session:
        row = await session.get(db.Workspace, "local")
        assert row.config["projects"]["app"]["providers"] == ["codex"]
        assert "private" in row.config["providers"]


async def test_unknown_project_rolls_back_provider_and_credentials(storage):
    async with AsyncSession(storage) as session:
        revision = (await session.get(db.Workspace, "local")).revision
    with pytest.raises(ValueError, match="Unknown project"):
        await db.mutate(
            storage,
            "local",
            "add",
            name="private",
            provider=Provider(base_url=URL),
            key="synthetic",
            projects=["app", "missing"],
        )
    async with AsyncSession(storage) as session:
        row = await session.get(db.Workspace, "local")
        assert row.revision == revision
        assert "private" not in row.credentials
        assert "private" not in row.config["providers"]
        assert row.config["projects"]["app"]["providers"] == ["codex"]


def test_only_configured_hosts_can_select_callback(storage):
    idp = IdP()
    lan = "https://192.168.1.101:4501"
    cfg = Login(
        issuer=ISSUER, origin=ORIGIN, additional_origins=[lan], client_id="client"
    )
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))
    with TestClient(api, base_url=lan, follow_redirects=False) as client:
        assert start_login(client, headers={"host": "unknown.test"}).status_code == 400
        assert idp.login(client, "lan-user", register=True).status_code == 303
        assert idp.params["redirect_uri"] == [lan + "/auth/callback"]
        csrf = client.get("/api/workspace").json()["csrf_token"]
        assert (
            client.post(
                "/api/workspace/tokens",
                headers={"origin": ORIGIN, "X-CSRF-Token": csrf},
                json={"name": "test"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/workspace/tokens",
                headers={"origin": lan, "X-CSRF-Token": csrf},
                json={"name": "test"},
            ).status_code
            == 200
        )


def test_http_without_server_certificate(storage):
    idp = IdP()
    url = "http://192.168.1.101:4501"
    cfg = Login(issuer=ISSUER, origin=url, client_id="client")
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))
    with TestClient(api, base_url=url, follow_redirects=False) as client:
        response = idp.login(client, "http-user", register=True)
        assert response.status_code == 303
        assert idp.params["redirect_uri"] == [url + "/auth/callback"]
        assert "Secure" not in response.headers["set-cookie"]
        assert "HttpOnly" in response.headers["set-cookie"]
        csrf = client.get("/api/workspace").json()["csrf_token"]
        assert (
            client.post(
                "/auth/logout", headers={"origin": url, "X-CSRF-Token": csrf}
            ).status_code
            == 204
        )
        assert client.get("/api/workspace").status_code == 401


async def test_matching_unregistered_identity_still_requires_registration(storage):
    from starlette.websockets import WebSocketDisconnect

    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        await own(session, row, db.identity(ISSUER, "unregistered"))
        identity = row.identity
        session.add(
            db.ApiToken(
                owner=row.id,
                issued_to=identity,
                label="unregistered",
                digest=db.digest("air_unregistered"),
                project="app",
            )
        )
    assert await db.worker_configs(storage) == {}
    with pytest.raises(ValueError):
        await db.issue(storage, {"owner": "local", "identity": identity}, "new", "app")
    with app(storage, IdP()) as client:
        headers = {"Authorization": "Bearer air_unregistered"}
        assert client.get("/v1/models", headers=headers).status_code == 401
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/", headers=headers),
        ):
            pytest.fail("An unregistered workspace must not open a socket")


async def test_no_credential_before_verified_ownership(storage):
    from starlette.websockets import WebSocketDisconnect

    async with AsyncSession(storage) as session, session.begin():
        assert not (await session.exec(select(db.ApiToken))).first()
        session.add(
            db.ApiToken(
                owner="local",
                issued_to="wrong",
                label="old",
                digest=db.digest("air_test"),
                project="app",
            )
        )
    with pytest.raises(ValueError):
        await db.issue(storage, {"owner": "local", "identity": "wrong"}, "token", "app")
    with app(storage, IdP()) as client:
        for value in ("a" * 32, "air_test"):
            headers = {"Authorization": "Bearer " + value}
            assert client.get("/v1/models", headers=headers).status_code == 401
            assert (
                client.post(
                    "/v1/chat/completions", headers=headers, json={}
                ).status_code
                == 401
            )
            assert (
                client.post(
                    "/api/workspace/tokens", headers=headers, json={"name": "test"}
                ).status_code
                == 401
            )
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect("/", headers=headers),
            ):
                pytest.fail()
        async with AsyncSession(storage) as session, session.begin():
            record = await session.get(db.Workspace, "local")
            assert record is not None
            await own(session, record, db.identity(ISSUER, "alice"))
        assert client.get("/v1/models", headers=headers).status_code == 401


async def test_removing_worker_without_a_home(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from gateway import Workers
    from inference.pool import Account, Pool

    workers = Workers(tmp_path, None)
    account = Account("local", "ws://localhost")
    workers.accounts.append(account)
    workers.pools["owner"] = Pool([account], None, False)
    monkeypatch.setattr(workers, "publish", AsyncMock())
    monkeypatch.setattr(workers, "stop", AsyncMock())

    await workers.replace("owner", account.name, None, False)

    workers.stop.assert_awaited_once_with(account)
    assert not workers.accounts
    assert "owner" not in workers.pools


async def test_chatgpt_subscription_lifecycle(storage, tmp_path, monkeypatch):

    import gateway
    from api import subscriptions
    from inference.pool import Account

    workers = gateway.Workers(tmp_path, storage)
    monkeypatch.setattr(gateway, "WORKERS", tmp_path / "workers.json")
    manager = subscriptions.Subscriptions(storage, workers)
    created = []

    async def start(owner, name, home_id):
        home = gateway.workspace_root(tmp_path, owner) / ".subscriptions" / home_id
        home.mkdir(parents=True)
        created.append(home)
        return Account(name, "ws://unused", home=home)

    async def login(account, challenge):
        challenge.set_result(("https://auth.openai.com/codex/device", "FAKE-1234"))
        if account.name == "waiting":
            await asyncio.Event().wait()
        (account.home / "auth.json").write_text("synthetic")

    monkeypatch.setattr(workers, "start_device", start)
    monkeypatch.setattr(workers, "alive", lambda account: True)
    monkeypatch.setattr(subscriptions, "authorize", login)
    idp = IdP()
    cfg = Login(issuer=ISSUER, origin=ORIGIN, client_id="client")
    api = workspace_app(
        storage,
        cfg,
        httpx.MockTransport(idp),
        pools=workers.pools,
        subscriptions=manager,
    )
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as client:

        def config():
            return client.get("/api/workspace").json()

        def headers():
            return {"origin": ORIGIN, "X-CSRF-Token": config()["csrf_token"]}

        def begin(name, preferences=None):
            response = client.post(
                "/api/workspace/subscriptions/" + name + "/login",
                headers=headers(),
                json=preferences,
            )
            assert response.headers["cache-control"] == "no-store"
            return "/api/workspace/device-logins/" + response.json()["attempt"]

        endpoint = "/api/workspace/subscriptions/personal"
        assert client.post(endpoint + "/login").status_code == 401
        idp.login(client, "alice", register=True)
        owner = config()["owner"]
        assert client.post(endpoint + "/login").status_code == 403
        pending = begin("waiting")
        assert client.post(pending, headers=headers()).json()["status"] == "waiting"
        assert not config()["codex"]
        assert not workers.pools
        assert client.delete(pending, headers=headers()).status_code == 204
        assert not created[0].exists()
        preferences = {"revision": config()["revision"], "flags": {"web_search": False}}
        first = begin("personal", preferences)
        assert client.post(first, headers=headers()).json()["status"] == "connected"
        assert config()["features"]["personal"]["defaults"]["web_search"] is False
        assert (
            client.post(
                endpoint + "/login", headers=headers(), json=preferences
            ).status_code
            == 409
        )
        assert client.post(first, headers=headers()).status_code == 404
        assert config()["subscriptions"] == ["personal"]
        assert "FAKE-1234" not in str(config())
        assert workers.pools[owner].accounts[0].home == created[1]
        profile = (await db.worker_configs(storage))[owner].accounts["personal"]
        assert gateway.account_home(tmp_path, owner, "personal", profile) == created[1]
        account = workers.pools[owner].accounts[0]
        async with AsyncSession(storage) as session, session.begin():
            row = await session.get(db.Workspace, owner)
            row.config = {
                **row.config,
                "projects": {
                    "demo": {"providers": ["codex"], "pin": "personal", "codex": False}
                },
            }

        def rename(old, new, **changes):
            return client.patch(
                "/api/workspace/connections/" + old,
                headers=headers(),
                json={
                    "name": new,
                    "revision": config()["revision"],
                    "subscription": True,
                    **changes,
                },
            )

        assert rename("personal", "codex").status_code == 409
        before = config()["revision"]
        assert rename("personal", "primary", video_generation=True).status_code == 400
        assert config()["revision"] == before
        assert account.name == "personal"
        assert account.home == created[1]
        assert rename("personal", "primary", defaults={"streaming": False}).is_success
        assert config()["revision"] == before + 1
        assert config()["features"]["primary"]["defaults"]["streaming"] is False
        assert "personal" not in config()["features"]
        assert config()["subscriptions"] == ["primary"]
        assert account.name == "primary"
        assert account.home == created[1]
        assert (await db.worker_configs(storage))[owner].projects[
            "demo"
        ].pin == "primary"
        assert json.loads(gateway.WORKERS.read_text())[owner] == {
            "primary": account.url
        }
        assert rename("primary", "personal").is_success
        async with AsyncSession(storage) as session, session.begin():
            row = await session.get(db.Workspace, owner)
            row.config = {**row.config, "projects": {}}
        again = begin("personal")
        assert created[1].exists()
        assert client.post(again, headers=headers()).is_success
        assert not created[1].exists()
        second = begin("work")
        assert client.post(second, headers=headers()).is_success
        assert len(workers.pools[owner].accounts) == 2
        assert client.delete(endpoint + "/work", headers=headers()).status_code == 404
        assert client.delete(
            "/api/workspace/subscriptions/work", headers=headers()
        ).is_success
        pending = begin("waiting")
        idp.login(client, "bob", register=True)
        assert client.post(pending, headers=headers()).status_code == 404
        assert client.delete(endpoint, headers=headers()).status_code == 404
        assert not config()["subscriptions"]
        idp.login(client, "alice")
        assert client.post(pending, headers=headers()).status_code == 404
        assert client.delete(endpoint, headers=headers()).status_code == 204
        assert not config()["codex"]
        assert not workers.pools
        client.portal.call(manager.close)
        assert not any(home.exists() for home in created)


@pytest.mark.parametrize("kind", ["gemini", "xai"])
async def test_delegated_provider(storage, monkeypatch, kind):
    from types import SimpleNamespace

    from identity import provider_oauth as oauth
    from providers import GROK_PROXY

    monkeypatch.setenv("GEMINI_OAUTH_CLIENT_ID", "app")
    monkeypatch.setenv("GEMINI_OAUTH_CLIENT_SECRET", "private")
    now = [100]
    monkeypatch.setattr(
        oauth, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0])
    )
    idp = IdP()
    polls = []

    def handle(request):
        if request.url.host == "login.test":
            return idp(request)
        if str(request.url) == oauth.XAI_DEVICE:
            return httpx.Response(
                200,
                json={
                    "device_code": "device-secret",
                    "user_code": "USER",
                    "verification_uri": "https://auth.x.ai/device",
                    "interval": 5,
                    "expires_in": 300,
                },
            )
        assert str(request.url) == oauth.TOKEN[kind]
        form = parse_qs(request.content.decode())
        if form["grant_type"] == ["refresh_token"]:
            assert form["refresh_token"] == ["refresh-secret"]
            return httpx.Response(
                200,
                json={
                    "access_token": "replacement",
                    "refresh_token": "rotated",
                    "expires_in": 3600,
                },
            )
        if kind == "gemini":
            assert form["client_secret"] == ["private"]
            assert challenge(form["code_verifier"][0]) == params["code_challenge"][0]
        else:
            assert form["device_code"] == ["device-secret"]
            polls.append(now[0])
            if len(polls) == 1:
                return httpx.Response(400, json={"error": "slow_down"})
        return httpx.Response(
            200,
            json={
                "access_token": "access-secret",
                "refresh_token": "refresh-secret",
                "expires_in": 100,
            },
        )

    transport = httpx.MockTransport(handle)
    cfg = Login(issuer=ISSUER, origin=ORIGIN, client_id="client")
    api = workspace_app(storage, cfg, transport)
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as client:
        idp.login(client, "user", register=True)
        config = client.get("/api/workspace").json()
        assert next(
            p["methods"] for p in config["provider_catalog"] if p["id"] == kind
        ) == ["oauth", "api_key"]
        headers = {"origin": ORIGIN, "X-CSRF-Token": config["csrf_token"]}
        path = f"/api/workspace/{kind}/my/login"
        preferences = {"revision": config["revision"], "flags": {"streaming": False}}
        body = (
            {"project": "cloud-project", "preferences": preferences}
            if kind == "gemini"
            else preferences
        )
        assert client.post(path, json=body).status_code == 403
        result = client.post(path, headers=headers, json=body)
        assert "secret" not in result.text
        if kind == "gemini":
            params = parse_qs(urlsplit(result.json()["url"]).query)
            assert params["redirect_uri"] == [ORIGIN + oauth.CALLBACK]
            assert params["code_challenge_method"] == ["S256"]
            args = {"state": params["state"][0], "code": "code"}
            assert (
                client.get(oauth.CALLBACK, params={"state": "wrong"}).status_code == 404
            )
            assert (
                client.get(oauth.CALLBACK, params=args).headers["location"]
                == "/o/"
                + client.get("/api/account").json()["account"]["id"]
                + "/w/"
                + client.headers["X-Workspace-ID"]
                + "/providers/connections/provider-my?oauth=connected"
            )
            assert client.get(oauth.CALLBACK, params=args).status_code == 404
        else:
            check = "/api/workspace/xai/device/" + result.json()["attempt"]
            for moment in [100, 105, 110, 115]:
                now[0] = moment
                status = client.post(check, headers=headers).json()["status"]
                assert status == ("connected" if moment == 115 else "waiting")
            assert polls == [105, 115]
            assert client.post(check, headers=headers).status_code == 404
        info = client.get("/api/workspace")
        assert "secret" not in info.text
        assert info.json()["providers"]["my"]["oauth"] == kind
        assert info.json()["features"]["my"]["defaults"]["streaming"] is False
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, config["owner"])
            if kind == "xai":
                assert row.config["providers"]["my"]["base_url"] == GROK_PROXY
            assert "secret" not in json.dumps([row.config, row.credentials])
            resolve = oauth.credential(storage, row, "my")
        assert (await resolve())["Authorization"] == "Bearer access-secret"
        now[0] += 70
        fresh = await resolve(transport=transport)
        assert fresh["Authorization"] == "Bearer replacement"
        if kind == "gemini":
            assert fresh["X-Goog-User-Project"] == "cloud-project"
        async with AsyncSession(storage) as session:
            assert (
                db.read_key(await session.get(db.Workspace, config["owner"]), "my")[
                    "refresh"
                ]
                == "rotated"
            )
        target = "/api/workspace/providers/my"
        assert (
            client.put(
                target,
                headers=headers,
                json={"provider_id": kind, "method": "api_key", "api_key": "swap"},
            ).status_code
            == 400
        )
        path = "/api/workspace/connections/my"
        body = {
            "name": "renamed",
            "revision": info.json()["revision"],
            "subscription": False,
            "defaults": {"streaming": False},
        }
        assert client.patch(path, json=body).status_code == 403
        assert client.patch(path, headers=headers, json=body).is_success
        assert client.patch(path, headers=headers, json=body).status_code == 409
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, config["owner"])
            assert "my" not in row.credentials
            assert row.config["features"]["renamed"]["defaults"] == {"streaming": False}
            assert (await oauth.credential(storage, row, "renamed")())[
                "Authorization"
            ] == "Bearer replacement"
        assert client.delete(
            "/api/workspace/providers/renamed", headers=headers
        ).is_success
        with pytest.raises(ValueError):
            (await resolve())


async def test_rename_provider_grants_and_rules(storage):
    idp = IdP()
    cfg = Login(issuer=ISSUER, origin=ORIGIN, client_id="client")
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as client:
        idp.login(client, "alice", register=True)
        data = client.get("/api/workspace").json()
        headers = {"origin": ORIGIN, "X-CSRF-Token": data["csrf_token"]}
        for name in ("old", "existing"):
            assert client.post(
                "/api/workspace/providers/" + name,
                headers=headers,
                json={**PROVIDER, "api_key": "test-key"},
            ).is_success
        async with AsyncSession(storage) as session, session.begin():
            row = await session.get(db.Workspace, data["owner"])
            row.config = {
                **row.config,
                "projects": {"app": {"providers": ["old"], "codex": False}},
                "aliases": {
                    "direct": {"targets": [{"connection": "old", "model": "m"}]},
                    "pair": {
                        "strategy": "round_robin",
                        "targets": [
                            {"connection": n, "model": "m"} for n in ("old", "existing")
                        ],
                    },
                },
                "features": {"old": {"models": {"restricted": {"web_search": False}}}},
            }
            row.rules = {"old": {"hidden": False}}
            body = {
                "name": "new",
                "subscription": False,
                "revision": row.revision,
                "settings": {**PROVIDER, "concurrency": 2},
                "defaults": {"streaming": False},
            }
        path = "/api/workspace/connections/old"
        assert (
            client.patch(
                path, headers=headers, json={**body, "name": "existing"}
            ).status_code
            == 409
        )
        unchanged = client.get("/api/workspace").json()
        assert unchanged["revision"] == body["revision"]
        assert unchanged["providers"]["old"]["concurrency"] == 8
        assert [t["connection"] for t in unchanged["aliases"]["pair"]["targets"]] == [
            "old",
            "existing",
        ]
        assert client.patch(path, headers=headers, json=body).is_success
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, data["owner"])
            assert db.read_key(row, "new") == "test-key"
            assert db.read_key(row, "old") is None
            assert row.disabled == {"new": ["hidden"]}
            config = db.configuration(row)
            assert config.projects["app"].providers == ["new"]
            assert [t.connection for t in config.aliases["pair"].targets] == [
                "new",
                "existing",
            ]
            assert config.aliases["direct"].targets[0].connection == "new"
            assert config.providers["new"].concurrency == 2
            assert config.features["new"].defaults.streaming is False
            assert config.features["new"].models["restricted"].web_search is False


@pytest.mark.parametrize("stream", [True, False])
def test_token_scope_rotation_and_metering(storage, stream):
    idp = IdP()
    cfg = Login(issuer=ISSUER, origin=ORIGIN, client_id="client")
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))

    def provider(request):
        assert request.headers["authorization"] == "Bearer first"
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "m"}, {"id": "hidden"}]})
        assert request.url.path == "/v1/chat/completions"
        limits = {
            "x-ratelimit-limit-requests": "30",
            "x-ratelimit-remaining-requests": "0",
            "x-ratelimit-reset-requests": "6m0s",
            "x-ratelimit-limit-tokens": "bad",
            "x-private": "sensitive",
        }
        if stream:
            assert json.loads(request.content)["stream_options"] == {
                "include_usage": True
            }
            return httpx.Response(
                200,
                headers={**limits, "content-type": "text/event-stream"},
                content=b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: {"choices":[],"usage":{"total_tokens":10}}\n\ndata: [DONE]\n\n',
            )
        return httpx.Response(
            200,
            headers=limits,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"total_tokens": 10},
            },
        )

    api.mount("/", Router(storage, None, httpx.MockTransport(provider)))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        idp.login(c, "owner", register=True)

        def workspace():
            return c.get("/api/workspace").json()

        h = {"origin": ORIGIN, "X-CSRF-Token": workspace()["csrf_token"]}
        for name in ["first", "second"]:
            assert c.post(
                "/api/workspace/providers/" + name,
                headers=h,
                json={**PROVIDER, "api_key": name},
            ).is_success
        base = "/api/workspace/tokens"
        body = {
            "name": "limited",
            "project": "_personal",
            "policy": {
                "connections": ["provider/first"],
                "models": ["m"],
                "budget": 10,
            },
        }
        assert (
            c.post(
                base,
                headers=h,
                json={**body, "policy": {"connections": ["provider/fake"]}},
            ).status_code
            == 400
        )
        assert (
            c.post(base, headers=h, json={**body, "policy": {"expires": 1}}).status_code
            == 400
        )
        created = c.post(base, headers=h, json=body).json()
        url = base + "/" + created["id"]
        auth = {"Authorization": "Bearer " + created["token"]}

        def models():
            return c.get("/v1/models", headers=auth)

        assert [r["id"] for r in models().json()["data"]] == ["first/m"]
        assert (
            c.get("/v1/models", headers={**auth, "X-AI-Provider": "second"}).status_code
            == 404
        )

        def chat(model):
            return c.post(
                "/v1/chat/completions",
                headers=auth,
                json={
                    "messages": [{"role": "user", "content": "test"}],
                    "model": model,
                    "provider": "first",
                    "stream": stream,
                },
            )

        assert chat("hidden").status_code == 404
        assert chat("m").is_success

        def report(name):
            response = c.get(f"/api/workspace/providers/{name}/usage")
            assert response.is_success
            assert "sensitive" not in response.text
            return response.json()

        data = report("first")
        assert (
            data["day"]
            == data["month"]
            == {"requests": 1, "tokens": 10, "unreported": 0}
        )
        assert report("second")["day"]["requests"] == 0
        quota = data["quota"]
        (win,) = quota["windows"]
        assert win["remaining"] == 0
        assert win["limit"] == 30
        assert win["resets_at"] == quota["checked_at"] + 360
        info = workspace()["tokens"][0]
        assert info["used"] == 10
        assert info["requests"] == 1
        assert info["last_used"]
        assert chat("m").status_code == 429
        assert c.put(url + "/status", headers=h, json={"paused": True}).is_success
        assert models().status_code == 401
        assert c.put(url + "/status", headers=h, json={"paused": False}).is_success
        assert c.post(url + "/rotate").status_code == 403
        rotated = c.post(url + "/rotate", headers=h).json()
        assert models().status_code == 401
        auth["Authorization"] = "Bearer " + rotated["token"]
        assert chat("m").status_code == 429
        assert c.put(
            url,
            headers=h,
            json={**body, "policy": {**body["policy"], "budget": None, "rpm": 1}},
        ).is_success
        if not stream:
            assert chat("m").is_success
            assert chat("m").status_code == 429
        assert c.patch(
            "/api/workspace/connections/first",
            headers=h,
            json={
                "name": "renamed",
                "revision": workspace()["revision"],
                "subscription": False,
            },
        ).is_success
        assert models().json()["data"][0]["owned_by"] == "renamed"
        assert report("renamed")["day"]["tokens"] >= 10
        assert c.delete("/api/workspace/providers/renamed", headers=h).is_success
        assert c.post(
            "/api/workspace/providers/renamed",
            headers=h,
            json={**PROVIDER, "api_key": "second"},
        ).is_success
        assert models().json()["data"] == []
        assert report("renamed")["day"]["requests"] == 0
        assert report("renamed")["quota"] is None
        idp.login(c, "outsider", register=True)
        other = {"origin": ORIGIN, "X-CSRF-Token": workspace()["csrf_token"]}
        assert c.post(url + "/rotate", headers=other).status_code == 404
        assert c.put(url, headers=other, json=body).status_code == 400


def test_token_account_selection_respects_project_pin():
    from config.settings import Project
    from identity.token_policy import Policy
    from inference.pool import matches

    accounts = ["first", "second", "later"]
    p = Policy(connections=["codex/first", "codex/second"])
    project = Project(providers=["codex", "external"])
    scope = p.narrow(project, accounts)
    assert scope.providers == ["codex"]
    assert [n for n in accounts if matches(n, scope.pin)] == accounts[:2]
    project.pin = "second"
    assert p.narrow(project, accounts).pin == {"second"}
    project.pin = "later"
    assert p.narrow(project, accounts).providers == []


async def test_provider_choices_and_url_defaults(storage, monkeypatch):
    monkeypatch.setenv(
        "LOCAL_PROVIDER_URLS", '{"vllm":"https://inference.internal/v1"}'
    )
    monkeypatch.setenv("PROVIDER_PRIVATE_HOSTS", '["192.168.30.0/24"]')
    hosted = [
        "anthropic",
        "cerebras",
        "deepseek",
        "groq",
        "mistral",
        "openrouter",
        "fireworks",
        "together",
        "typesafe",
    ]
    local = ["ollama", "lmstudio", "vllm"]
    cfg = Login(
        issuer=ISSUER,
        origin=ORIGIN,
        client_id="client",
    )
    idp = IdP()
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        idp.login(c, "owner", register=True)
        info = c.get("/api/workspace").json()
        headers = {"origin": ORIGIN, "X-CSRF-Token": info["csrf_token"]}
        choices = {p["id"]: p for p in info["provider_catalog"]}
        for name in hosted + local:
            p = choices[name]
            assert p["local"] == (name in local)
            assert "base_url" in p
            body = {"provider_id": name, "method": "api_key", "api_key": "synthetic"}
            path = "/api/workspace/providers/" + name
            assert (
                c.post(
                    path,
                    headers=headers,
                    json={**body, "base_url": "https://example.invalid"},
                ).status_code
                == 422
            )
            if name in ("ollama", "lmstudio"):
                assert p["base_url"] is None
                assert p["methods"] == ["api_key", "keyless"]
                assert c.post(path, headers=headers, json=body).status_code == 422
                body = {
                    "provider_id": name,
                    "method": "keyless",
                    "base_url": "http://192.168.30.40:8000/v1",
                }
            assert c.post(path, headers=headers, json=body).is_success
        assert choices["openrouter"]["methods"] == ["oauth", "api_key"]
        assert choices["vllm"]["methods"] == ["api_key", "keyless"]
        saved = c.get("/api/workspace").json()["providers"]
        assert all(saved[n]["provider_id"] == n for n in hosted + local)
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, info["owner"])
            assert (
                row.config["providers"]["vllm"]["base_url"]
                == "https://inference.internal/v1"
            )
            assert "synthetic" not in json.dumps(row.credentials)


async def test_openrouter_authorization(storage):
    from identity import provider_oauth

    idp = IdP()
    cfg = Login(
        issuer=ISSUER,
        origin=ORIGIN,
        client_id="client",
    )
    callback = "/auth/providers/openrouter/callback"

    def handler(request):
        if request.url.host == "login.test":
            return idp(request)
        assert str(request.url) == "https://openrouter.ai/api/v1/auth/keys"
        body = json.loads(request.content)
        assert body["code"] == "approval"
        assert body["code_challenge_method"] == "S256"
        assert challenge(body["code_verifier"]) == params["code_challenge"][0]
        return httpx.Response(200, json={"key": "synthetic-secret"})

    api = workspace_app(storage, cfg, httpx.MockTransport(handler))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        idp.login(c, "owner", register=True)
        info = c.get("/api/workspace").json()
        headers = {"origin": ORIGIN, "X-CSRF-Token": info["csrf_token"]}
        path = "/api/workspace/openrouter/work/login"
        assert c.post(path).status_code == 403
        settings = {
            "flags": {"web_search": False},
            "video_generation": True,
            "revision": info["revision"],
        }
        url = urlsplit(c.post(path, headers=headers, json=settings).json()["url"])
        assert url.netloc == "openrouter.ai"
        assert url.path == "/auth"
        params = parse_qs(url.query)
        assert params["callback_url"] == [ORIGIN + callback]
        assert params["code_challenge_method"] == ["S256"]
        assert "code_verifier" not in params
        args = {"state": params["state"][0], "code": "approval"}
        assert (
            c.get(callback, params={"state": "bad", "code": "approval"}).status_code
            == 404
        )
        assert (
            c.get(callback, params=args).headers["location"]
            == "/o/"
            + c.get("/api/account").json()["account"]["id"]
            + "/w/"
            + c.headers["X-Workspace-ID"]
            + "/providers/connections/provider-work?oauth=connected"
        )
        assert c.get(callback, params=args).status_code == 404
        response = c.get("/api/workspace")
        assert "synthetic-secret" not in response.text
        assert response.json()["providers"]["work"]["oauth"] == "openrouter"
        assert response.json()["providers"]["work"]["video_generation"] is True
        assert response.json()["features"]["work"]["defaults"]["web_search"] is False
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, info["owner"])
            assert "synthetic-secret" not in row.credentials["work"]
            headers = await provider_oauth.credential(storage, row, "work")()
            assert headers == {
                "Authorization": "Bearer synthetic-secret",
                "Accept-Encoding": "identity",
            }


def test_alias_and_feature_changes_are_private_and_revision_checked(storage):
    idp = IdP()
    with app(storage, idp) as client:
        idp.login(client, "person", register=True)

        def config():
            return client.get("/api/workspace").json()

        headers = {"origin": ORIGIN, "X-CSRF-Token": config()["csrf_token"]}
        for name in ("first", "second"):
            assert (
                client.post(
                    "/api/workspace/providers/" + name,
                    headers=headers,
                    json={**PROVIDER, "api_key": "secret"},
                ).status_code
                == 200
            )
        path = "/api/workspace/aliases/work"
        body = {
            "revision": config()["revision"],
            "alias": {
                "strategy": "round_robin",
                "web_search": "enable",
                "targets": [
                    {"connection": n, "model": "m"} for n in ("first", "second")
                ],
            },
        }
        assert client.post(path, json=body).status_code in (401, 403)
        assert client.post(path, headers=headers, json=body).status_code == 200
        assert client.put(path, headers=headers, json=body).status_code == 409
        assert (
            client.delete("/api/workspace/providers/first", headers=headers).status_code
            == 409
        )
        assert config()["aliases"]["work"]["web_search"] == "enable"

        def update(**params):
            return client.put(
                path,
                headers=headers,
                json={
                    "revision": config()["revision"],
                    "alias": {**body["alias"], **params},
                },
            )

        assert update().status_code == 200
        assert config()["aliases"]["work"]["web_search"] == "enable"
        assert update(web_search="allow").status_code == 200
        assert config()["aliases"]["work"]["web_search"] == "allow"
        assert update(streaming=False).status_code == 200
        for flags in (
            {"flags": {"streaming": False}},
            {"model": "team/model", "flags": {"web_search": True}},
        ):
            assert (
                client.put(
                    "/api/workspace/features/first",
                    headers=headers,
                    json={"revision": config()["revision"], **flags},
                ).status_code
                == 200
            )
        assert (
            client.patch(
                "/api/workspace/connections/first",
                headers=headers,
                json={
                    "revision": config()["revision"],
                    "name": "new",
                    "subscription": False,
                },
            ).status_code
            == 200
        )
        current = config()
        assert current["aliases"]["work"]["streaming"] is False
        assert [t["connection"] for t in current["aliases"]["work"]["targets"]] == [
            "new",
            "second",
        ]
        assert current["features"]["new"]["defaults"]["streaming"] is False
        assert current["features"]["new"]["models"]["team/model"]["web_search"] is True
        assert (
            client.put(
                "/api/workspace/features/new",
                headers=headers,
                json={
                    "revision": current["revision"],
                    "model": "team/model",
                    "flags": {},
                },
            ).status_code
            == 200
        )
        assert not config()["features"]["new"]["models"]
        assert (
            client.delete(
                path, headers=headers, params={"revision": config()["revision"]}
            ).status_code
            == 200
        )
        assert not config()["aliases"]
        idp.login(client, "other", register=True)
        assert not config()["features"]
        assert (
            client.post(
                path,
                headers={"origin": ORIGIN, "X-CSRF-Token": config()["csrf_token"]},
                json={**body, "revision": config()["revision"]},
            ).status_code
            == 400
        )


async def test_fixed_provider_urls_reject_overrides(storage, monkeypatch):
    # Even an approved destination is not interchangeable with a hosted endpoint.
    monkeypatch.setenv("PROVIDER_PRIVATE_HOSTS", '["192.168.23.0/24"]')
    cfg = Login(
        issuer=ISSUER,
        origin=ORIGIN,
        client_id="client",
    )
    idp = IdP()
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        idp.login(c, "owner", register=True)
        info = c.get("/api/workspace").json()
        headers = {"origin": ORIGIN, "X-CSRF-Token": info["csrf_token"]}
        for name, provider_id, url, method in [
            ("hosted", "openai", "https://api.openai.com/v1", "api_key"),
            ("configured", "anthropic", "https://api.anthropic.com/v1", "api_key"),
        ]:
            path = "/api/workspace/providers/" + name
            body = {"provider_id": provider_id, "method": method}
            if method == "api_key":
                body["api_key"] = "first-key"
            override = {**body, "base_url": "https://192.168.23.10/v1"}
            denied = c.post(path, headers=headers, json=override)
            assert denied.status_code == 422
            assert "fixed" in denied.json()["detail"]
            assert name not in c.get("/api/workspace").json()["providers"]
            assert c.post(path, headers=headers, json=body).is_success
            update = {"provider_id": provider_id, "method": method, "concurrency": 3}
            assert c.put(
                path, headers=headers, json={**update, "base_url": url + "/"}
            ).is_success
            before = c.get("/api/workspace").json()
            if method == "api_key":
                override["api_key"] = "replacement-key"
            for target in (override["base_url"], url + "/other"):
                denied = c.put(
                    path, headers=headers, json={**override, "base_url": target}
                )
                assert denied.status_code == 422
                assert "fixed" in denied.json()["detail"]
            after = c.get("/api/workspace").json()
            assert before["revision"] == after["revision"]
            assert after["providers"][name]["base_url"] == url
            assert after["providers"][name]["concurrency"] == 3
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, info["owner"])
            assert db.read_key(row, "hosted") == "first-key"


async def test_workspace_custom_addresses_and_key_binding(storage, monkeypatch):
    monkeypatch.setenv(
        "LOCAL_PROVIDER_URLS", '{"vllm":"https://inference.internal/v1"}'
    )
    monkeypatch.setenv(
        "PROVIDER_PRIVATE_HOSTS", '["192.168.23.0/24","inference.lan:8080"]'
    )
    cfg = Login(
        issuer=ISSUER,
        origin=ORIGIN,
        client_id="client",
    )
    idp = IdP()
    api = workspace_app(storage, cfg, httpx.MockTransport(idp))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        idp.login(c, "owner", register=True)
        info = c.get("/api/workspace").json()
        headers = {"origin": ORIGIN, "X-CSRF-Token": info["csrf_token"]}
        path = "/api/workspace/providers/"
        local = {"provider_id": "ollama", "method": "keyless"}
        for name, url in [
            ("first", "http://192.168.23.50:11434/v1"),
            ("second", "http://inference.lan:8080/v1"),
        ]:
            assert (
                c.post(
                    path + name, headers=headers, json={**local, "base_url": url + "/"}
                ).status_code
                == 200
            )
            saved = c.get("/api/workspace").json()["providers"][name]
            assert saved["provider_id"] == "ollama"
            assert saved["base_url"] == url
        revision = c.get("/api/workspace").json()["revision"]
        assert (
            c.post(
                "/api/workspace/aliases/lan",
                headers=headers,
                json={
                    "revision": revision,
                    "alias": {
                        "strategy": "round_robin",
                        "targets": [
                            {"connection": n, "model": "m"} for n in ("first", "second")
                        ],
                    },
                },
            ).status_code
            == 200
        )
        assert (
            c.put(
                path + "first",
                headers=headers,
                json={**local, "base_url": "http://192.168.23.51:11434/v1"},
            ).status_code
            == 200
        )
        assert (
            c.post(
                path + "bad",
                headers=headers,
                json={**local, "base_url": "http://192.168.24.2:11434/v1"},
            ).status_code
            == 422
        )
        keyed = {
            "provider_id": "vllm",
            "method": "api_key",
            "base_url": "https://192.168.23.10/v1",
        }
        assert (
            c.post(
                path + "keyed", headers=headers, json={**keyed, "api_key": "first-key"}
            ).status_code
            == 200
        )
        keyed["base_url"] = "https://192.168.23.11/v1"
        assert c.put(path + "keyed", headers=headers, json=keyed).status_code == 409
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, info["owner"])
            assert db.read_key(row, "keyed") == "first-key"
            assert (
                row.config["providers"]["keyed"]["base_url"]
                == "https://192.168.23.10/v1"
            )
        assert (
            c.put(
                path + "keyed", headers=headers, json={**keyed, "api_key": "second-key"}
            ).status_code
            == 200
        )
        saved = c.get("/api/workspace").json()["providers"]["keyed"]
        assert saved["provider_id"] == "vllm"
        assert saved["base_url"] == keyed["base_url"]
        assert "second-key" not in str(saved)


async def test_connection_check_drafts_saved_keys_and_scoped_discovery(
    storage, monkeypatch
):
    import catalog

    monkeypatch.setenv(
        "PROVIDER_PRIVATE_HOSTS",
        '["192.168.23.50:11434","192.168.23.10:443","192.168.23.11:443"]',
    )
    idp = IdP()
    api = workspace_app(
        storage,
        Login(
            issuer=ISSUER,
            origin=ORIGIN,
            client_id="client",
        ),
        httpx.MockTransport(idp),
    )
    calls = []

    def serve(request):
        if request.method == "POST" and request.url.path == "/api/show":
            assert request.url.host == "192.168.23.10"
            assert request.headers["authorization"] == "Bearer original"
            assert json.loads(request.content) == {"model": "demo"}
            return httpx.Response(200, json={"capabilities": ["completion"]})
        assert request.method == "GET"
        if request.url.host == "generativelanguage.googleapis.com":
            return httpx.Response(
                403,
                json={
                    "error": {
                        "details": [{"reason": "SERVICE_DISABLED"}],
                        "message": "private-detail",
                    }
                },
            )
        assert request.url.path == "/v1/models"
        key = request.headers.get("authorization")
        calls.append((request.url.host, key))
        if key == "Bearer throttled":
            return httpx.Response(429, json={"message": "private-detail"})
        if key == "Bearer expired":
            return httpx.Response(401, json={"message": "private-detail"})
        if key == "Bearer timeout":
            raise httpx.ReadTimeout("private-detail")
        if key == "Bearer invalid":
            return httpx.Response(200, text="private-detail")
        if key == "Bearer redirect":
            return httpx.Response(
                302, headers={"Location": "https://other.example/v1/models"}
            )
        return httpx.Response(
            200, json={"data": [{"id": "demo"}] if key != "Bearer empty" else []}
        )

    real = catalog.http_models

    async def lookup(*args, **kwargs):
        return await real(*args, transport=httpx.MockTransport(serve), **kwargs)

    monkeypatch.setattr(catalog, "http_models", lookup)
    path = "/api/workspace/connections/test"
    local = {
        "provider_id": "ollama",
        "method": "keyless",
        "base_url": "http://192.168.23.50:11434/v1",
    }
    hosted = {"provider_id": "openai", "method": "api_key", "api_key": "working"}
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        assert c.post(path, json={"settings": local}).status_code == 401
        idp.login(c, "owner", register=True)
        state = c.get("/api/workspace").json()
        headers = {"origin": ORIGIN, "X-CSRF-Token": state["csrf_token"]}

        def check(settings=None, account=None):
            return c.post(
                path, headers=headers, json={"account": account, "settings": settings}
            )

        assert c.post(path, json={"settings": local}).status_code == 403
        assert check().status_code == 422
        assert check(account="missing").status_code == 404
        assert check({**hosted, "api_key": None}).status_code == 400
        for key in ("two words", "a\nb", "non-ascii-ø"):
            invalid = check({**hosted, "api_key": key})
            assert invalid.status_code == 422
            assert key not in invalid.text
        disabled = check({**hosted, "provider_id": "gemini"})
        assert disabled.status_code == 422
        assert "Enable the Generative Language API" in disabled.text
        assert "private-detail" not in disabled.text
        assert (
            check({**hosted, "base_url": "https://other.example/v1"}).status_code == 422
        )
        assert check({**local, "api_key": "unexpected"}).status_code == 400
        assert (
            check({**local, "method": "api_key", "api_key": "unsafe"}).status_code
            == 422
        )
        for base_url in [
            "http://192.168.23.50:1111/v1",
            "http://169.254.169.254/v1",
            local["base_url"] + "?secret=draft",
        ]:
            assert check({**local, "base_url": base_url}).status_code == 422
        assert calls == []
        ok = check(local)
        assert ok.status_code == 200
        assert ok.headers["cache-control"] == "no-store"
        assert ok.json()["models"] == 1
        assert ok.json()["duration_ms"] >= 0
        assert set(ok.json()) == {"models", "duration_ms"}
        assert calls == [("192.168.23.50", None)]
        assert check(hosted).status_code == 200
        assert calls[-1] == ("api.openai.com", "Bearer working")
        assert check({**hosted, "api_key": "empty"}).json()["models"] == 0
        for key, code in (
            ("expired", 502),
            ("throttled", 502),
            ("timeout", 504),
            ("invalid", 502),
            ("redirect", 502),
        ):
            failed = check({**hosted, "api_key": key})
            assert failed.status_code == code
            if key == "throttled":
                assert "Rate limit reached" in failed.text
            assert "private-detail" not in failed.text
            assert key not in failed.text
            assert calls[-1] == ("api.openai.com", "Bearer " + key)
        after = c.get("/api/workspace").json()
        assert after["revision"] == state["revision"]
        assert not after["providers"]

        root = "/api/workspace/providers/"
        secure = {**local, "method": "api_key", "base_url": "https://192.168.23.10/v1"}
        assert c.post(
            root + "lab", headers=headers, json={**secure, "api_key": "original"}
        ).is_success
        assert c.post(root + "cloud", headers=headers, json=hosted).is_success
        assert c.get("/api/workspace").json()["providers"]["cloud"]["video_generation"]
        calls.clear()
        assert check(secure, "lab").is_success
        with monkeypatch.context() as patch:
            patch.setattr(
                db, "read_key", lambda row, name: {"access_token": "unexpected"}
            )
            assert check(secure, "lab").status_code == 409
        assert calls == [("192.168.23.10", "Bearer original")]
        moved = {**secure, "base_url": "https://192.168.23.11/v1"}
        assert check(moved, "lab").status_code == 422
        assert check(hosted, "lab").status_code == 409
        assert len(calls) == 1
        assert check({**moved, "api_key": "replacement"}, "lab").is_success
        assert calls[-1] == ("192.168.23.11", "Bearer replacement")
        assert check(local, "lab").is_success
        assert calls[-1] == ("192.168.23.50", None)
        assert check(account="lab").is_success
        assert calls[-1] == ("192.168.23.10", "Bearer original")
        calls.clear()
        assert c.get("/api/workspace/models?account=missing").status_code == 404
        assert (
            c.get("/api/workspace/models?account=lab&account=missing").status_code
            == 404
        )
        assert not calls
        only = c.get("/api/workspace/models?account=lab")
        assert only.status_code == 200
        assert [item["source"] for item in only.json()] == ["provider/lab"]
        assert calls == [("192.168.23.10", "Bearer original")]
        both = c.get("/api/workspace/models?account=lab&account=cloud")
        assert {item["source"] for item in both.json()} == {
            "provider/lab",
            "provider/cloud",
        }
        # A rename must not bypass the endpoint binding on a retained key.
        original = c.get("/api/workspace").json()
        patch = "/api/workspace/connections/lab"
        edit = {
            "name": "local-new",
            "revision": original["revision"],
            "subscription": False,
            "settings": moved,
            "defaults": {"streaming": False},
        }
        assert c.patch(patch, headers=headers, json=edit).status_code == 409
        failed = c.get("/api/workspace").json()
        for field in ("revision", "providers", "features"):
            assert failed[field] == original[field]
        assert check(account="lab").is_success
        assert calls[-1] == ("192.168.23.10", "Bearer original")
        assert c.patch(
            patch, headers=headers, json={**edit, "settings": local}
        ).is_success
        saved = c.get("/api/workspace").json()
        assert "lab" not in saved["providers"]
        assert not saved["providers"]["local-new"]["has_key"]
        assert saved["features"]["local-new"]["defaults"]["streaming"] is False
        assert check(account="local-new").is_success
        assert calls[-1] == (
            "192.168.23.50",
            None,
        )
        calls.clear()
        idp.login(c, "other", register=True)
        headers["X-CSRF-Token"] = c.get("/api/workspace").json()["csrf_token"]
        assert check(account="local-new").status_code == 404
        assert c.get("/api/workspace/models?account=local-new").status_code == 404
        assert not calls


async def test_connection_form_permissions_and_video_are_atomic(storage):
    idp = IdP()
    api = workspace_app(
        storage,
        Login(
            issuer=ISSUER,
            origin=ORIGIN,
            client_id="client",
        ),
        httpx.MockTransport(idp),
    )
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        idp.login(c, "owner", register=True)
        before = c.get("/api/workspace").json()
        headers = {"origin": ORIGIN, "X-CSRF-Token": before["csrf_token"]}
        path = "/api/workspace/providers/studio"
        draft = {
            "provider_id": "openai",
            "method": "api_key",
            "concurrency": 4,
            "defaults": {"web_search": True, "streaming": False},
            "video_generation": True,
            "revision": before["revision"],
        }
        assert (
            c.post(
                path,
                headers=headers,
                json={**draft, "provider_id": "groq", "api_key": "bad"},
            ).status_code
            == 400
        )
        assert c.post(
            path, headers=headers, json={**draft, "api_key": "first"}
        ).is_success
        saved = c.get("/api/workspace").json()
        assert saved["revision"] == before["revision"] + 1
        assert saved["providers"]["studio"]["video_generation"]
        assert saved["features"]["studio"]["defaults"]["web_search"]
        assert not saved["features"]["studio"]["defaults"]["streaming"]
        edit = {**draft, "defaults": {}, "video_generation": False, "concurrency": 12}
        assert c.put(path, headers=headers, json=edit).status_code == 409
        assert c.get("/api/workspace").json()["features"] == saved["features"]
        assert c.put(
            path, headers=headers, json={**edit, "revision": saved["revision"]}
        ).is_success
        changed = c.get("/api/workspace").json()
        assert changed["revision"] == saved["revision"] + 1
        assert changed["providers"]["studio"]["concurrency"] == 12
        assert not changed["providers"]["studio"]["video_generation"]
        assert "studio" not in changed["features"]
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, before["owner"])
            assert db.read_key(row, "studio") == "first"
            identifier = row.connection_ids["studio"]

        # The account editor submits one PATCH for the name, credentials and defaults.
        path = "/api/workspace/connections/studio"
        patch = {
            "name": "production",
            "subscription": False,
            "settings": {
                "provider_id": "openai",
                "method": "api_key",
                "concurrency": 3,
            },
            "defaults": {"web_search": False},
            "video_generation": True,
            "revision": changed["revision"],
        }
        assert (
            c.patch(path, headers=headers, json={**patch, "name": "codex"}).status_code
            == 409
        )
        assert c.patch(path, headers=headers, json=patch).is_success
        assert c.patch(path, headers=headers, json=patch).status_code == 409
        renamed = c.get("/api/workspace").json()
        assert renamed["revision"] == changed["revision"] + 1
        assert "studio" not in renamed["providers"]
        assert renamed["providers"]["production"]["concurrency"] == 3
        assert renamed["providers"]["production"]["video_generation"]
        assert renamed["features"]["production"]["defaults"]["web_search"] is False
        async with AsyncSession(storage) as session:
            row = await session.get(db.Workspace, before["owner"])
            assert row.connection_ids == {"production": identifier}
            assert db.read_key(row, "production") == "first"
            assert db.read_key(row, "studio") is None


async def test_provider_usage_scope_and_read_only_limits(storage):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from inference.pool import READ, Account

    idp = IdP()
    pools = {}
    cfg = Login(issuer=ISSUER, origin=ORIGIN, client_id="client")
    api = workspace_app(storage, cfg, httpx.MockTransport(idp), pools=pools)
    path = "/api/workspace/providers/personal/usage"
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        assert c.get(path).status_code == 401
        idp.login(c, "owner", register=True)
        owner = c.get("/api/workspace").json()["owner"]
        async with AsyncSession(storage) as s, s.begin():
            db.set_account(await s.get(db.Workspace, owner), "personal")
        assert c.get(path).json()["quota"] is None
        account = Account("personal", "ws://unused")
        pools[owner] = SimpleNamespace(accounts=[account])
        main = {
            "planType": "plus",
            "primary": {
                "windowDurationMins": 300,
                "usedPercent": 0,
                "resetsAt": 1800000000,
            },
            "secondary": {"windowDurationMins": 10080, "usedPercent": 100},
        }
        account.rpc = AsyncMock(
            return_value={
                "accountId": "sensitive",
                "rateLimits": main,
                "rateLimitsByLimitId": {
                    "codex": main,
                    "other": {"primary": {"usedPercent": 75}},
                },
                "ordinaryUsageAllowed": False,
                "rateLimitResetCredits": {"availableCount": 2},
            }
        )
        response = c.get(path)
        assert response.headers["cache-control"] == "no-store"
        assert "sensitive" not in response.text
        report = response.json()["quota"]
        assert report["plan"] == "plus"
        assert report["reset_credits"] == 2
        assert report["ordinary_usage_allowed"] is False
        assert [w["used_percent"] for w in report["windows"]] == [0, 100, 75]
        assert report["windows"][0]["resets_at"] == 1800000000
        assert report["windows"][1]["resets_at"] is None
        assert c.get(path).json()["quota"] == report
        account.rpc.assert_awaited_once_with(READ)
        account.rpc.return_value = {"data": [{"id": "test-model"}]}
        catalog = c.get("/api/workspace/models")
        assert catalog.status_code == 200
        assert catalog.headers["cache-control"] == "no-store"
        assert "sensitive" not in catalog.text
        (entry,) = catalog.json()
        assert entry["models"] == {"test-model": "listed"}
        assert entry["quota"] == report
        account.rpc.reset_mock()
        account.rpc.return_value = {
            "data": [{"id": "visible"}, {"id": "secret", "hidden": True}]
        }
        headers = {
            "origin": ORIGIN,
            "X-CSRF-Token": c.get("/api/workspace").json()["csrf_token"],
        }
        budget = path.removesuffix("usage") + "quota-budget"
        revision = c.get("/api/workspace").json()["revision"]
        for caps in ({"45": 90}, {"300": 101}, {"300": 0}):
            assert (
                c.put(
                    budget,
                    headers=headers,
                    json={"revision": revision, "quota_caps": caps},
                ).status_code
                == 422
            )
        body = {
            "revision": revision,
            "quota_caps": {"300": 80},
            "quota_tracking": {"10080": 95},
        }
        for invalid in ({"300": 90}, {"45": 80}, {"10080": 101}):
            assert (
                c.put(
                    budget, headers=headers, json={**body, "quota_tracking": invalid}
                ).status_code
                == 422
            )
        saved = c.put(budget, headers=headers, json=body)
        assert saved.status_code == 200, saved.text
        assert c.get("/api/workspace").json()["quota_tracking"] == {
            "personal": {"10080": 95}
        }
        assert c.get("/api/workspace").json()["quota_caps"] == {
            "personal": body["quota_caps"]
        }
        assert c.put(budget, headers=headers, json=body).status_code == 409
        assert (
            c.put(
                budget, headers=headers, json={**saved.json(), "quota_caps": {}}
            ).status_code
            == 200
        )
        result = c.post(
            "/api/workspace/connections/test",
            headers=headers,
            json={"account": "personal"},
        )
        assert result.status_code == 200
        assert result.json()["models"] == 1
        account.rpc.assert_awaited_once_with(
            "model/list", {"includeHidden": True, "cursor": None}
        )
        account.usage_until = 0
        account.rpc.side_effect = TimeoutError
        assert c.get(path).json()["quota"] is None
        idp.login(c, "outsider", register=True)
        assert c.get(path).status_code == 404


def test_oauth_basic_form_encodes_both_credentials(storage):
    import base64

    from pydantic import SecretStr

    idp = IdP()
    cfg = Login(
        issuer=ISSUER,
        origin=ORIGIN,
        client_id="client:+ /%",
        secret=SecretStr("s+ :%/é"),
    )

    def exchange(request):
        if request.url.path == "/token":
            assert (
                request.headers["authorization"]
                == "Basic "
                + base64.b64encode(b"client%3A%2B+%2F%25:s%2B+%3A%25%2F%C3%A9").decode()
            )
            assert b"client_secret" not in request.content
        return idp(request)

    api = workspace_app(storage, cfg, httpx.MockTransport(exchange))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        assert idp.login(c, "owner", register=True).status_code == 303


async def test_worker_restart_never_reuses_sqlite(tmp_path, monkeypatch, storage):
    from pathlib import Path
    from unittest.mock import AsyncMock

    import gateway

    root = tmp_path / "workers"
    stale = root / "1"
    stale.mkdir(parents=True)
    (stale / "logs_2.sqlite").write_text("private")
    launch = AsyncMock()
    launch.return_value.returncode = 0
    monkeypatch.setattr(gateway.asyncio, "create_subprocess_exec", launch)
    directories = []
    for owner in ("alice", "bob"):
        workers = gateway.Workers(tmp_path, storage)
        workers.sqlite = root
        await workers.launch("same", tmp_path / owner)
        directory = Path(launch.call_args.kwargs["env"]["CODEX_SQLITE_HOME"])
        assert directory.name.isdecimal()
        assert directory.parent == root
        assert not list(directory.iterdir())
        assert directory.stat().st_mode & 0o777 == 0o700
        (directory / "logs_2.sqlite").write_text(owner)
        directories.append(directory)
        await workers.watchers.copy().pop()
    assert directories[0] != directories[1]
    assert (stale / "logs_2.sqlite").read_text() == "private"


CHAT_PATH = "/v1/chat/completions"
CHAT_BODY = {
    "model": "test/m",
    "messages": [{"role": "user", "content": "test"}],
}


async def admission_client(
    storage, handler, *, project_limit=4, provider_limit=1, rpm=60
):
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.identity = "owner"
        row.registered_at = int(time.time())
        row.config = Settings(
            providers={"test": {"base_url": URL, "concurrency": provider_limit}},
            projects={
                "app": {
                    "providers": ["test"],
                    "concurrency": project_limit,
                    "requests_per_minute": rpm,
                }
            },
        ).model_dump()
        s.add(
            db.ApiToken(
                owner=row.id,
                issued_to=row.identity,
                label="example",
                digest=db.digest("air_test"),
                project="app",
            )
        )
    router = Router(storage, transport=httpx.MockTransport(handler))
    return router, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router),
        base_url=ORIGIN,
        headers={"Authorization": "Bearer air_test"},
    )


async def revise(storage):
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.revision += 1
        row.rules = {"test": {"unrelated": False}}


async def test_changed_permission_during_discovery_rejects_before_metering(storage):
    async def upstream(request):
        assert request.method == "GET"
        async with AsyncSession(storage) as s, s.begin():
            row = await s.get(db.Workspace, "local")
            row.rules = {"test": {"m": False}}
            row.revision += 1
        return httpx.Response(200, json={"data": [{"id": "m"}]})

    _, client = await admission_client(storage, upstream)
    async with client:
        result = await client.post(CHAT_PATH, json=CHAT_BODY)
        assert result.status_code == 409
        assert result.json()["error"]["code"] == "workspace_changed"
        assert (await client.post(CHAT_PATH, json=CHAT_BODY)).status_code == 404
    async with AsyncSession(storage) as s:
        assert (await s.get(db.ApiToken, db.digest("air_test"))).activity == {}


@pytest.mark.parametrize("evict", [False, True])
@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"project_limit": 1}, "project_limit"),
        ({"rpm": 1}, "project_limit"),
        ({}, "provider_busy"),
    ],
)
async def test_capacity_survives_rebuild(storage, evict, options, expected):

    entered, release = asyncio.Event(), asyncio.Event()

    async def upstream(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        entered.set()
        await release.wait()
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    router, client = await admission_client(storage, upstream, **options)
    async with client:
        task = asyncio.create_task(client.post(CHAT_PATH, json=CHAT_BODY))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            if evict:
                router.apps.clear()
            else:
                await revise(storage)
            result = await asyncio.wait_for(client.post(CHAT_PATH, json=CHAT_BODY), 3)
            assert result.status_code == 429
            assert result.json()["error"]["code"] == expected
        finally:
            release.set()
            assert (await task).is_success
        if "rpm" not in options:
            assert (await client.post(CHAT_PATH, json=CHAT_BODY)).is_success


async def test_provider_reserved_before_meter_and_released_on_rejection(
    storage, monkeypatch
):

    from identity.token_policy import Meter

    entered, release = asyncio.Event(), asyncio.Event()
    begin = Meter.begin

    async def paused(meter):
        if not entered.is_set():
            entered.set()
            assert await asyncio.wait_for(release.wait(), 5)
            return "token_rate_limit"
        return await begin(meter)

    monkeypatch.setattr(Meter, "begin", paused)

    def upstream(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    _, client = await admission_client(storage, upstream)
    async with client:
        task = asyncio.create_task(client.post(CHAT_PATH, json=CHAT_BODY))
        try:
            assert await asyncio.wait_for(entered.wait(), 3)
            result = await asyncio.wait_for(client.post(CHAT_PATH, json=CHAT_BODY), 2)
            assert result.status_code == 429
            assert result.json()["error"]["code"] == "provider_busy"
            async with AsyncSession(storage) as s:
                assert (await s.get(db.ApiToken, db.digest("air_test"))).activity == {}
        finally:
            release.set()
            assert (await task).status_code == 429
        assert (await client.post(CHAT_PATH, json=CHAT_BODY)).is_success


def test_typesafe_decisions_are_explicit_scoped_and_metered(storage, monkeypatch):
    idp = IdP()
    login = Login(issuer=ISSUER, origin=ORIGIN, client_id="client")
    api = workspace_app(storage, login, httpx.MockTransport(idp))
    calls = []
    body = {
        "model": "jev-latest",
        "state": "Duplicate charge",
        "questions": {
            "billing": {"type": "noul", "instructions": "Is this about billing?"}
        },
    }
    result = {
        "model": "jev-1.14.0",
        "answers": {"billing": {"type": "noul", "noul": 0.98}},
        "usage": {"input_tokens": 12, "output_tokens": 1},
    }

    def provider(request):
        calls.append(request.url.path)
        assert request.url.host == "api.typesafe.ai"
        assert request.headers["authorization"] == "Bearer synthetic"
        if request.method == "GET":
            assert request.url.path == "/v1/models"
            return httpx.Response(
                200, json={"models": [{"name": "jev-latest"}, {"name": "jev-1.14.0"}]}
            )
        assert request.url.path == "/v1/systemone"
        assert json.loads(request.content) == body
        return httpx.Response(200, json=result)

    api.mount("/", Router(storage, transport=httpx.MockTransport(provider)))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        idp.login(c, "owner", register=True)
        h = {
            "origin": ORIGIN,
            "X-CSRF-Token": c.get("/api/workspace").json()["csrf_token"],
        }
        assert c.post(
            "/api/workspace/providers/decisions",
            headers=h,
            json={
                "provider_id": "typesafe",
                "method": "api_key",
                "api_key": "synthetic",
            },
        ).is_success
        token = c.post(
            "/api/workspace/tokens",
            headers=h,
            json={
                "name": "limited",
                "project": "_personal",
                "policy": {
                    "connections": ["provider/decisions"],
                    "models": ["jev-latest"],
                    "budget": 13,
                },
            },
        ).json()["token"]
        auth = {"Authorization": "Bearer " + token}
        alias = "decisions/jev-latest"
        payload = {**body, "model": alias}
        assert c.post("/v1/systemone", json=payload).status_code == 401
        assert c.get("/v1/models", headers=auth).json()["data"] == []
        assert (
            c.post(
                CHAT_PATH, headers=auth, json={**CHAT_BODY, "model": alias}
            ).status_code
            == 404
        )
        assert not calls
        models = c.get("/v1/models?purpose=decision", headers=auth).json()["data"]
        assert [m["id"] for m in models] == [alias]

        def ask(**changes):
            return c.post("/v1/systemone", headers=auth, json={**payload, **changes})

        assert ask(model="decisions/jev-1.14.0").status_code == 404
        assert ask(stream=True).status_code == 400
        assert ask(questions={}).status_code == 400
        assert ask().json() == result
        assert ask().json()["error"]["code"] == "token_budget_exhausted"
        assert calls == ["/v1/models", "/v1/systemone"]

        import catalog

        real = catalog.http_models

        async def lookup(*args, **kwargs):
            return await real(*args, transport=httpx.MockTransport(provider), **kwargs)

        monkeypatch.setattr(catalog, "http_models", lookup)

        def insights():
            response = c.get("/api/workspace/models")
            assert "synthetic" not in response.text
            return response.json()[0]["insights"]["jev-latest"]

        detail = insights()
        assert detail["windows"]["24h"]["input_tokens"] == 12
        assert "estimate_usd" not in detail["windows"]["24h"]
        path = "/api/workspace/providers/decisions/metadata"
        data = {
            "revision": c.get("/api/workspace").json()["revision"],
            "model": "jev-latest",
            "values": {"input_usd": 1, "output_usd": 0},
        }
        assert c.put(path, json=data).status_code == 403
        assert c.put(path, headers=h, json=data).is_success
        detail = insights()
        assert detail["sources"]["output_usd"] == "Override"
        # Editing the current price must never rewrite previously unpriced usage.
        assert "estimate_usd" not in detail["windows"]["24h"]
        costs = c.get("/api/workspace/costs", headers=h).json()
        assert costs["current"]["unresolved"] == 1
        assert float(costs["current"]["known"]) == 0
        assert c.put(path, headers=h, json=data).status_code == 409


def test_alias_crud_and_workspace_isolation(storage):
    idp = IdP()
    with app(storage, idp) as client:
        idp.login(client, "person", register=True)

        def config():
            return client.get("/api/workspace").json()

        headers = {"origin": ORIGIN, "X-CSRF-Token": config()["csrf_token"]}
        provider = "/api/workspace/providers/first"
        assert client.post(
            provider, headers=headers, json={**PROVIDER, "api_key": "user-secret"}
        ).is_success
        url = "/api/workspace/aliases/smart"
        body = {
            "alias": {"targets": [{"connection": "first", "model": "m"}]},
            "revision": config()["revision"],
        }
        assert client.post(url, json=body).status_code == 403
        assert client.post(url, headers=headers, json=body).is_success
        assert client.put(url, headers=headers, json=body).status_code == 409
        assert client.delete(provider, headers=headers).status_code == 409
        rev = config()["revision"]
        cyclic = client.put(
            url,
            headers=headers,
            json={"revision": rev, "alias": {"targets": [{"alias": "smart"}]}},
        )
        assert cyclic.status_code == 400
        assert cyclic.json() == {"detail": "Circular alias reference"}
        assert config()["revision"] == rev
        body["revision"] = rev
        body["alias"]["strategy"] = "fastest"
        assert client.put(url, headers=headers, json=body).is_success
        assert config()["aliases"]["smart"]["strategy"] == "fastest"
        with app(storage, idp) as other:
            idp.login(other, "other", register=True)
            assert not other.get("/api/workspace").json()["aliases"]
        assert client.delete(
            url, headers=headers, params={"revision": config()["revision"]}
        ).is_success
        assert not config()["aliases"]

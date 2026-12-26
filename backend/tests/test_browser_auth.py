"""Sign-in boundaries with an isolated identity provider and real browser sessions."""

import time
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from api.workspace import workspace_app
from fastapi import FastAPI
from fastapi.testclient import TestClient
from identity import auth
from pydantic import SecretStr
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_workspace import ISSUER, ORIGIN, IdP, app


def login_config(**values):
    return auth.Login(
        **{"issuer": ISSUER, "client_id": "client", "origin": ORIGIN, **values}
    )


def test_login_configuration_requires_confidential_client_secret(monkeypatch):
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("OIDC_CLIENT_ID", "client")
    monkeypatch.setenv("OIDC_AUTH_METHOD", "client_secret_post")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "")
    with pytest.raises(ValueError, match="OIDC_CLIENT_SECRET required"):
        auth.Login.load()


@pytest.mark.parametrize(
    "options",
    [
        {"origin": ORIGIN + "/account"},
        {"additional_origins": [ORIGIN]},
        {"issuer": ISSUER + "?invalid=1"},
        {"issuer": "http://login.test"},
    ],
)
def test_ambiguous_origins_and_invalid_issuers_fail_at_startup(options):
    app = FastAPI()
    config = login_config(**options)
    with pytest.raises(ValueError):
        auth.auth_routes(app, None, config)


def test_only_allowed_identity_algorithms_are_accepted():
    token = jwt.encode({}, "fixture" * 8, algorithm="HS256")
    config = login_config()
    with pytest.raises(ValueError):
        auth.user_claims(token, {"keys": []}, config, "nonce")


@pytest.mark.parametrize(
    "document",
    [
        {"prompt_values_supported": "login"},
        {"token_endpoint_auth_methods_supported": "none"},
        {"response": "x" * (1024**2)},
    ],
)
def test_unusable_provider_discovery_never_redirects(storage, document):
    with app(storage, lambda _: httpx.Response(200, json=document)) as client:
        response = client.get("/auth/login")
        assert response.status_code == 503
        assert "location" not in response.headers
        assert response.json()["detail"] == "Identity provider unavailable"


def test_browser_login_disabled_rejects_both_steps(storage, monkeypatch):
    monkeypatch.setenv("OIDC_ISSUER", "")
    monkeypatch.setenv("OIDC_CLIENT_ID", "")
    assert auth.Login.load() is None
    api = FastAPI()
    auth.auth_routes(api, storage, None)
    with TestClient(api, base_url=ORIGIN) as client:
        for path in ("/auth/login", "/auth/callback"):
            assert client.get(path).status_code == 503


def test_callback_requires_exactly_one_code_and_consumes_failed_flows(storage):
    idp = IdP()
    with app(storage, idp) as client:
        for params in ({}, {"code": ""}, {"code": ["a", "b"]}, {"error": "cancel"}):
            start = client.get("/auth/login")
            state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
            reply = client.get("/auth/callback", params={"state": state, **params})
            assert reply.status_code == 400
            assert reply.json()["detail"] == "Sign-in failed"
            replay = client.get(
                "/auth/callback", params={"state": state, "code": "abc"}
            )
            assert replay.status_code == 400
            assert replay.json()["detail"] == "Login expired"


def test_secret_post_and_multi_account_prompt_and_cancellation(storage):
    idp = IdP()
    config = login_config(
        method="client_secret_post", secret=SecretStr("synthetic value")
    )

    def exchange(request):
        if request.url.path.endswith("openid-configuration"):
            info = idp(request).json()
            return httpx.Response(
                200,
                json={**info, "prompt_values_supported": ["login", "select_account"]},
            )
        if request.url.path == "/token":
            assert "authorization" not in request.headers
            form = parse_qs(request.content.decode())
            assert form["client_id"] == [config.client_id]
            assert form["client_secret"] == [config.secret.get_secret_value()]
        return idp(request)

    api = workspace_app(storage, config, httpx.MockTransport(exchange))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as client:
        assert idp.login(client, "alice", register=True).status_code == 303
        state = client.get("/auth/accounts").json()
        start = client.post(
            "/auth/accounts/add",
            headers={
                "origin": ORIGIN,
                "X-CSRF-Token": state["csrf_token"],
            },
            json={},
        )
        params = parse_qs(urlsplit(start.json()["redirect"]).query)
        assert params["prompt"] == ["login select_account"]
        assert "client_secret" not in params
        cancelled = client.get(
            "/auth/callback",
            params={"state": params["state"][0], "error": "access_denied"},
        )
        assert cancelled.status_code == 303
        assert cancelled.headers["location"] == "/account/workspaces?account=cancelled"
        assert client.get("/auth/accounts").json() == state


async def test_missing_default_clears_active_account_without_granting_access(storage):
    idp = IdP()
    with app(storage, idp) as client:
        idp.login(client, "alice", register=True)
        state = client.get("/auth/accounts").json()
        async with AsyncSession(storage) as session, session.begin():
            row = await db.require_workspace(session, client.headers["X-Workspace-ID"])
            row.is_default = False
        assert client.get("/api/account").status_code == 401
        assert client.get("/auth/accounts").json()["active_account"] is None
        switch = client.post(
            "/auth/accounts/switch",
            headers={
                "origin": ORIGIN,
                "X-CSRF-Token": state["csrf_token"],
            },
            json={"account_id": state["active_account"]},
        )
        assert switch.status_code == 404
        assert switch.json()["detail"] == "Account unavailable"


def test_token_expiring_after_verification_cannot_create_a_session(
    storage, monkeypatch
):
    idp = IdP()
    clock = Mock(wraps=time)
    verify = auth.user_claims

    def advance(*args):
        claims = verify(*args)
        clock.time.return_value = claims["exp"]
        return claims

    monkeypatch.setattr(auth, "time", clock)
    monkeypatch.setattr(auth, "user_claims", advance)
    with app(storage, idp) as client:
        result = idp.login(client, "alice", register=True)
        assert result.status_code == 400
        assert result.json()["detail"] == "Sign-in expired"
        assert client.get("/auth/accounts").status_code == 401

"""OpenRouter supports redirects on HTTPS/localhost and code entry on LAN HTTP."""

import base64
import hashlib
import json
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from api.workspace import workspace_app
from fastapi import HTTPException
from fastapi.testclient import TestClient
from identity.provider_oauth import AuthorizationAttempts, openrouter_denial_path
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_workspace import ISSUER, ORIGIN, IdP, Login

LAN = "http://192.168.1.101:4501"
ROOT = "/api/workspace/openrouter"
START = ROOT + "/studio/login"
COMPLETE = ROOT + "/complete"
CANCEL = ROOT + "/cancel"
CALLBACK = "/auth/providers/openrouter/callback"


def application(storage, idp, exchange=None, origin=LAN):
    def send(request):
        if request.url.host == "login.test":
            return idp(request)
        assert str(request.url) == "https://openrouter.ai/api/v1/auth/keys"
        assert request.method == "POST"
        assert exchange is not None
        return exchange(json.loads(request.content))

    cfg = Login(
        issuer=ISSUER,
        origin=ORIGIN,
        additional_origins=[origin],
        client_id="browser",
    )
    return workspace_app(storage, cfg, httpx.MockTransport(send))


def sign_in(c, idp, user="owner", register=True):
    assert idp.login(c, user, register=register).status_code == 303
    info = c.get("/api/workspace").json()
    c.headers.update(
        {"Origin": str(c.base_url).rstrip("/"), "X-CSRF-Token": info["csrf_token"]}
    )
    return info


@pytest.mark.parametrize("origin", ["http://localhost:4501", "http://127.0.0.1:8080"])
def test_openrouter_loopback_still_redirects(storage, origin):
    idp = IdP()
    api = application(storage, idp, origin=origin)
    with TestClient(api, base_url=origin, follow_redirects=False) as c:
        sign_in(c, idp)
        grant = c.post(START).json()
        params = parse_qs(urlsplit(grant["url"]).query)
        assert params["callback_url"] == [origin + CALLBACK]
        assert params["key_label"] == ["AI Gateway"]
        assert not grant.get("attempt")
        # A redirect state cannot be used to submit a code or cancel via the LAN endpoints.
        state = {"attempt": params["state"][0]}
        assert c.post(COMPLETE, json={**state, "code": "wrong"}).status_code == 404
        assert c.post(CANCEL, json=state).status_code == 404


def test_redirect_binds_original_workspace_even_when_other_tab_changes_default(storage):
    idp = IdP()
    origin = "http://localhost:4501"
    calls = []

    def exchange(data):
        calls.append(data["code"])
        return httpx.Response(200, json={"key": "synthetic-credential"})

    api = application(storage, idp, exchange, origin)
    with TestClient(api, base_url=origin, follow_redirects=False) as c:
        first = sign_in(c, idp)["owner"]
        link = c.post(START).json()["url"]
        state = parse_qs(urlsplit(link).query)["state"][0]
        other = c.post("/api/account/workspaces", json={"name": "Other"}).json()
        c.headers["X-Workspace-ID"] = other["id"]
        assert c.put(
            "/api/account/workspaces/" + other["id"] + "/default", json={"version": 1}
        ).is_success
        assert (
            c.get(CALLBACK, params={"error": "denied"}).headers["location"]
            == "/o/"
            + c.get("/api/account").json()["account"]["id"]
            + "/workspaces?oauth=openrouter_failed"
        )
        callback = {"state": state, "code": "grant"}
        assert (
            c.get(CALLBACK, params=callback).headers["location"]
            == "/o/"
            + c.get("/api/account").json()["account"]["id"]
            + "/w/"
            + first
            + "/providers/connections/provider-studio?oauth=connected"
        )
        assert c.get(CALLBACK, params=callback).status_code == 404
        assert c.get("/api/workspace").json()["providers"] == {}
        c.headers["X-Workspace-ID"] = first
        assert (
            c.get("/api/workspace").json()["providers"]["studio"]["oauth"]
            == "openrouter"
        )
        assert calls == ["grant"]


async def test_openrouter_lan_keeps_address_private_and_exchanges_code_once(storage):
    idp = IdP()
    calls = []

    def exchange(data):
        calls.append(data["code"])
        assert data["code_challenge_method"] == "S256"
        digest = hashlib.sha256(data["code_verifier"].encode()).digest()
        assert base64.urlsafe_b64encode(digest).decode().rstrip("=") == challenge
        return httpx.Response(200, json={"key": "synthetic-credential"})

    api = application(storage, idp, exchange)
    with TestClient(api, base_url=LAN, follow_redirects=False) as c:
        info = sign_in(c, idp)
        response = c.post(START)
        assert response.headers["cache-control"] == "no-store"
        grant = response.json()
        url = urlsplit(grant["url"])
        assert (url.scheme, url.netloc, url.path) == ("https", "openrouter.ai", "/auth")
        params = parse_qs(url.query, keep_blank_values=True)
        assert params["key_label"] == ["AI Gateway"]
        assert "callback_url" not in params
        assert "state" not in params
        assert "code_verifier" not in params
        assert "192.168" not in grant["url"]
        assert grant["attempt"] not in grant["url"]
        assert params["code_challenge_method"] == ["S256"]
        challenge = params["code_challenge"][0]
        body = {"attempt": grant["attempt"], "code": "  single-use-approval\n"}
        assert (
            c.post(COMPLETE, headers={"X-CSRF-Token": "invalid"}, json=body).status_code
            == 403
        )
        assert (
            c.post(COMPLETE, headers={"Origin": ORIGIN}, json=body).status_code == 403
        )
        assert (
            c.get(
                CALLBACK, params={"state": body["attempt"], "code": "wrong"}
            ).status_code
            == 404
        )
        result = c.post(COMPLETE, json=body)
        assert result.status_code == 200
        assert result.json() == {"status": "connected"}
        assert result.headers["cache-control"] == "no-store"
        assert c.post(COMPLETE, json=body).status_code == 404
        assert calls == ["single-use-approval"]
        workspace = c.get("/api/workspace")
        assert workspace.json()["providers"]["studio"]["oauth"] == "openrouter"
        assert workspace.json()["providers"]["studio"]["video_generation"] is True
        assert "synthetic-credential" not in workspace.text + result.text
        async with AsyncSession(storage) as s:
            row = await s.get(db.Workspace, info["owner"])
            assert "synthetic-credential" not in row.credentials["studio"]


def test_openrouter_lan_attempt_is_bound_to_browser_and_revocable(storage):
    idp = IdP()
    api = application(storage, idp)
    with TestClient(api, base_url=LAN, follow_redirects=False) as c:
        sign_in(c, idp)
        first = c.post(START).json()["attempt"]
        attempt = c.post(START).json()["attempt"]
        assert c.post(CANCEL, json={"attempt": first}).status_code == 404
        body = {"attempt": attempt, "code": "only-for-original-browser"}
        with TestClient(api, base_url=LAN, follow_redirects=False) as other:
            sign_in(other, idp, register=False)
            assert other.post(COMPLETE, json=body).status_code == 404
            assert other.post(CANCEL, json={"attempt": attempt}).status_code == 404
        assert c.post(CANCEL, json={"attempt": attempt}).status_code == 200
        assert c.post(COMPLETE, json=body).status_code == 404
        assert not c.get("/api/workspace").json()["providers"]


@pytest.mark.parametrize("origin", [LAN, ORIGIN])
def test_openrouter_aborts_before_issuing_a_key_for_changed_workspace(storage, origin):
    idp = IdP()
    api = application(storage, idp)
    with TestClient(api, base_url=origin, follow_redirects=False) as c:
        sign_in(c, idp)
        grant = c.post(START).json()
        assert (
            c.post(
                "/api/workspace/providers/other",
                json={
                    "provider_id": "openrouter",
                    "method": "api_key",
                    "api_key": "synthetic",
                },
            ).status_code
            == 200
        )
        if origin == LAN:
            body = {"attempt": grant["attempt"], "code": "stale"}
            assert c.post(COMPLETE, json=body).status_code == 409
            assert c.post(COMPLETE, json=body).status_code == 404
        else:
            state = parse_qs(urlsplit(grant["url"]).query)["state"][0]
            params = {"state": state, "code": "stale"}
            result = c.get(CALLBACK, params=params)
            assert (
                result.headers["location"]
                == "/o/"
                + c.get("/api/account").json()["account"]["id"]
                + "/w/"
                + c.headers["X-Workspace-ID"]
                + "/providers/connections?oauth=openrouter_failed"
            )
            assert c.get(CALLBACK, params=params).status_code == 404
        assert set(c.get("/api/workspace").json()["providers"]) == {"other"}


@pytest.mark.parametrize("status,expected", [(400, 400), (403, 400), (503, 502)])
def test_openrouter_lan_rejects_bad_input_and_sanitizes_upstream_failures(
    storage, status, expected
):
    idp = IdP()

    def reject(data):
        assert data["code"] == "expired-secret"
        return httpx.Response(
            status, json={"error": {"message": "private-upstream-detail"}}
        )

    api = application(storage, idp, reject)
    with TestClient(api, base_url=LAN, follow_redirects=False) as c:
        sign_in(c, idp)
        attempt = c.post(START).json()["attempt"]
        for invalid in (
            "   ",
            "bad input",
            "x" * 5000,
            "https://example.test/",
            "sk-or-v1-wrong-key",
        ):
            response = c.post(COMPLETE, json={"attempt": attempt, "code": invalid})
            assert response.status_code == 422
            assert invalid not in response.text
        body = {"attempt": attempt, "code": "expired-secret"}
        result = c.post(COMPLETE, json=body)
        assert result.status_code == expected
        assert "private-upstream-detail" not in result.text
        assert "expired-secret" not in result.text
        assert c.post(COMPLETE, json=body).status_code == 404
        assert not c.get("/api/workspace").json()["providers"]


async def test_replaced_attempt_survives_old_expiry_and_is_consumed_once():
    attempts = AuthorizationAttempts(None)
    attempts.revision = AsyncMock(return_value=1)
    user = {"owner": "one", "csrf": "browser"}
    old = await attempts.begin(user, "first", "openrouter", "a", 60)
    new = await attempts.begin(user, "second", "openrouter", "b", 60, manual=True)
    attempts.discard("one", "openrouter", old)
    with pytest.raises(HTTPException) as mismatch:
        attempts.take(user, "openrouter", new)
    assert mismatch.value.status_code == 404
    assert attempts.take(user, "openrouter", new, manual=True).name == "second"
    with pytest.raises(HTTPException) as replay:
        attempts.take(user, "openrouter", new, manual=True)
    assert replay.value.status_code == 404


def test_openrouter_invalid_issued_key_does_not_replace_credentials(storage):
    idp = IdP()
    api = application(
        storage, idp, lambda _: httpx.Response(200, json={"key": "malformed value"})
    )
    with TestClient(api, base_url=LAN, follow_redirects=False) as c:
        sign_in(c, idp)
        grant = c.post(START).json()
        body = {"attempt": grant["attempt"], "code": "issued-once"}
        response = c.post(COMPLETE, json=body)
        assert response.status_code == 502
        assert "Check OpenRouter for unused keys" in response.text
        assert "malformed value" not in response.text
        assert c.post(COMPLETE, json=body).status_code == 404
        assert "studio" not in c.get("/api/workspace").json()["providers"]


@pytest.mark.parametrize("organization", ["../other", "//example.org", "a" * 33])
def test_denial_rejects_invalid_organization_destinations(organization):
    with pytest.raises(HTTPException) as error:
        openrouter_denial_path(organization)
    assert error.value.status_code == 400


def test_denial_preserves_leading_zeros_in_public_id():
    organization = "0" * 31 + "a"
    assert openrouter_denial_path(organization) == (
        f"/o/{organization}/workspaces?oauth=openrouter_failed"
    )

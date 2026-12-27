"""Browser-bound OAuth attempts, provider declines and disconnected workspaces."""

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from config.settings import AccountDefaults
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from identity import provider_oauth as oauth
from pydantic import SecretStr
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

USER = {
    "account": "a" * 32,
    "owner": "local",
    "identity": "owner",
    "member": "owner",
    "csrf": "browser",
    "origin": "https://router.test",
}
START = "/api/workspace/xai/work/login"
DEVICE = "/api/workspace/xai/device/"
GOOGLE = "/api/workspace/gemini/work/login"
PROJECT = {"project": "sample-project"}
GRANT = {
    "verification_uri": "https://auth.x.ai/device",
    "device_code": "pending",
    "user_code": "ABCD",
    "expires_in": 60,
    "interval": 1,
}


def api_for(storage, providers, handler):
    api = FastAPI()
    user = Depends(lambda: USER)
    clients = oauth.Clients(
        gemini_oauth_client_id="client", gemini_oauth_client_secret=SecretStr("fixture")
    )
    entries = {name: oauth.destination(name)[0] for name in providers}
    oauth.routes(
        api, user, user, storage, entries, clients, httpx.MockTransport(handler)
    )
    return TestClient(api, base_url=USER["origin"], follow_redirects=False)


@pytest.fixture
async def workspace(storage):
    async with AsyncSession(storage) as session, session.begin():
        row = await db.require_workspace(session, "local")
        row.identity = USER["identity"]
        org = await session.get(db.Organization, row.identity)
        assert org
        org.public_id = USER["account"]
        row.registered_at = 1
    return storage


def test_disabled_providers_never_start_external_authorization(storage):
    def unexpected(request):
        pytest.fail("Provider should not be contacted")

    with api_for(storage, [], unexpected) as client:
        for path, body in (
            (GOOGLE, PROJECT),
            (START, None),
            ("/api/workspace/openrouter/work/login", None),
        ):
            assert client.post(path, json=body).status_code == 403


async def test_demoted_admin_cannot_finish_a_pending_authorization(workspace):
    attempts = oauth.AuthorizationAttempts(workspace)
    state = await attempts.begin(USER, "work", "gemini", "verifier", 60)

    async def change(role):
        async with AsyncSession(workspace) as session, session.begin():
            link = await session.get(db.Membership, ("owner", "owner"))
            link.role = role

    for role in ("member", "billing"):
        await change(role)
        with pytest.raises(HTTPException) as denied:
            await attempts.callback_user(USER, "gemini", state)
        assert denied.value.status_code == 404
    await change("admin")
    assert await attempts.callback_user(USER, "gemini", state) == USER


async def test_pending_attempt_checks_scope_conflicts_and_preferences(workspace):
    attempts = oauth.AuthorizationAttempts(workspace)
    with pytest.raises(HTTPException) as missing:
        await attempts.revision("missing", "work", "gemini")
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as conflict:
        await attempts.revision("local", "one", "gemini")
    assert conflict.value.status_code == 409
    for pref, status in [
        (AccountDefaults(revision=0, flags={}), 409),
        (AccountDefaults(revision=1, flags={}, video_generation=True), 422),
    ]:
        with pytest.raises(HTTPException) as rejected:
            await attempts.begin(
                USER, "work", "gemini", "verifier", 60, preferences=pref
            )
        assert rejected.value.status_code == status
    state = await attempts.begin(USER, "work", "gemini", "verifier", 60)
    other = {**USER, "member": "another"}
    with pytest.raises(HTTPException) as unauthorized:
        await attempts.callback_user(other, "gemini", state)
    assert unauthorized.value.status_code == 404
    assert await attempts.callback_user(USER, "gemini", state) == USER
    flow = attempts.take(USER, "gemini", state)
    with pytest.raises(ValueError):
        await oauth.save(
            workspace,
            {**USER, "identity": "another"},
            flow,
            "gemini",
            {"access_token": "access", "refresh_token": "rotate", "expires_in": 3600},
        )
    async with AsyncSession(workspace) as session:
        row = await db.require_workspace(session, "local")
        assert "work" not in row.credentials


def test_grok_rejects_untrusted_and_expired_codes_before_creating_attempt(storage):
    overrides = iter(
        [
            {"verification_uri": "https://example.invalid/"},
            {"expires_in": 0},
            {"user_code": "x" * 65},
        ]
    )

    def start(request):
        assert str(request.url) == oauth.XAI_DEVICE
        return httpx.Response(200, json={**GRANT, **next(overrides)})

    with api_for(storage, ["xai"], start) as client:
        for _ in range(3):
            result = client.post(START)
            assert result.status_code == 502
            assert result.json() == {"detail": "Could not start Grok authorization"}


def test_grok_cancel_and_provider_denial_both_consume_the_attempt(
    workspace, monkeypatch
):
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(oauth, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def send(request):
        if str(request.url) == oauth.XAI_DEVICE:
            return httpx.Response(200, json=GRANT)
        assert str(request.url) == oauth.TOKEN["xai"]
        return httpx.Response(
            400, json={"error": "access_denied", "message": "internal"}
        )

    with api_for(workspace, ["xai"], send) as client:
        path = DEVICE + client.post(START).json()["attempt"]
        assert client.delete(path).json() == {"cancelled": True}
        assert client.post(path).status_code == 404
        path = DEVICE + client.post(START).json()["attempt"]
        assert client.post(path).json() == {"status": "waiting"}
        clock.now += 2
        denied = client.post(path)
        assert denied.status_code == 400
        assert denied.json() == {"detail": "Grok authorization failed. Start again."}
        assert client.post(path).status_code == 404


def test_google_failure_redirects_to_initiating_workspace_without_provider_details(
    workspace,
):
    def decline(request):
        return httpx.Response(400, json={"error": "declined", "detail": "private"})

    with api_for(workspace, ["gemini"], decline) as client:
        start = client.post(GOOGLE, json=PROJECT)
        state = parse_qs(urlsplit(start.json()["url"]).query)["state"][0]
        params = {"state": state, "code": "one-time"}
        failure = client.get(oauth.CALLBACK, params=params)
        assert failure.status_code == 303
        assert (
            failure.headers["location"]
            == "/o/" + "a" * 32 + "/w/local/providers/connections?oauth=failed"
        )
        assert client.get(oauth.CALLBACK, params=params).status_code == 404

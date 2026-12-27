"""In-app Clerk sign-in through FastAPI with signed session tokens."""

import base64
import json
import time

import httpx
import jwt
import pytest
from api import web
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_login_adapters import client_for, configure
from test_workspace import ISSUER, ORIGIN, IdP, start_login

KEY = "pk_test_" + base64.b64encode(b"login.test$").decode().rstrip("=")
SECRET = "sk_test_fixture_only"


class Clerk(IdP):
    def __init__(self):
        super().__init__()
        self.active = True
        self.user_state = {}
        self.status = 200
        self.verified = True
        self.picture = "https://img.clerk.com/profile"
        self.calls = []

    def token(self, **overrides):
        now = int(time.time())
        return jwt.encode(
            dict(
                {
                    "sub": "user_Alex",
                    "sid": "sess_ABC",
                    "iss": ISSUER,
                    "azp": ORIGIN,
                    "iat": now,
                    "nbf": now - 1,
                    "exp": now + 60,
                    "sts": "active",
                },
                **overrides,
            ),
            self.key,
            algorithm="RS256",
            headers={"kid": "a"},
        )

    def __call__(self, request):
        path = request.url.path
        self.calls.append(path)
        if path == "/.well-known/jwks.json":
            assert request.url.host == "login.test"
            assert "authorization" not in request.headers
            key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
            return httpx.Response(200, json={"keys": [{**key, "kid": "a"}]})
        assert request.url.host == "api.clerk.com"
        assert request.headers["authorization"] == "Bearer " + SECRET
        if path == "/v1/users/user_Alex":
            if self.status != 200:
                return httpx.Response(self.status)
            return httpx.Response(
                200,
                json={
                    "id": "user_Alex",
                    **self.user_state,
                    "first_name": "Alex",
                    "image_url": self.picture,
                    "last_name": "River",
                    "primary_email_address_id": "e",
                    "email_addresses": [
                        {
                            "id": "e",
                            "email_address": "alex@example.test",
                            "verification": {
                                "status": "verified" if self.verified else "unverified"
                            },
                        }
                    ],
                },
            )
        if path == "/v1/sessions/sess_ABC/revoke":
            assert request.method == "POST"
            self.active = False
        else:
            assert path == "/v1/sessions/sess_ABC"
        return httpx.Response(
            200,
            json={
                "id": "sess_ABC",
                "user_id": "user_Alex",
                "status": "active" if self.active else "revoked",
                "expire_at": (int(time.time()) + 1800) * 1000,
            },
        )


@pytest.fixture
def embedded(storage, monkeypatch, tmp_path):
    configure(monkeypatch, "clerk")
    monkeypatch.setenv("NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY", KEY)
    monkeypatch.setenv("CLERK_SECRET_KEY", SECRET)
    monkeypatch.setenv("OIDC_CLIENT_ID", "")
    monkeypatch.setenv("OIDC_ISSUER", "")
    (tmp_path / "account").mkdir()
    for slug in ("index", "register", "onboarding", "account/profile"):
        (tmp_path / f"{slug}.html").write_text(
            "<html><head></head><body></body></html>"
        )
    monkeypatch.setattr(web, "ROOT", tmp_path)
    clerk = Clerk()
    with client_for(storage, clerk) as client:
        client.headers.update({"Origin": ORIGIN})
        yield client, clerk


def post(client, token, intent="register", **extra):
    return client.post("/auth/clerk", json={"intent": intent, "token": token, **extra})


def test_clerk_registration_and_sign_out(embedded):
    client, clerk = embedded
    for path in ("/", "/register"):
        page = client.get(path)
        assert KEY in page.text and SECRET not in page.text
        assert f'rel="preload" href="{ISSUER}/npm/@clerk/clerk-js@6/' in page.text
        assert ISSUER in page.headers["content-security-policy"]
        assert "worker-src 'self' blob:" in page.headers["content-security-policy"]
    assert start_login(client).status_code == 400
    token = clerk.token()
    assert post(client, token, "login").json()["redirect"] == "/?registration=required"
    assert client.get("/api/onboarding").status_code == 401
    invite = "a" * 32
    assert (
        post(client, token, invitation=invite).json()["redirect"]
        == "/onboarding?invitation=" + invite
    )
    info = client.get("/api/onboarding").json()
    assert info["name"] == "Alex River"
    assert info["email"] == "alex@example.test"
    assert client.get("/api/account").status_code == 403
    page = client.get("/onboarding")
    assert (
        KEY not in page.text and ISSUER not in page.headers["content-security-policy"]
    )
    assert (
        client.post(
            "/auth/logout", headers={"X-CSRF-Token": info["csrf_token"]}
        ).status_code
        == 204
    )
    assert not clerk.active
    assert post(client, token).status_code == 401


def test_clerk_ignores_unverified_email(embedded):
    client, clerk = embedded
    clerk.verified = False
    assert post(client, clerk.token()).status_code == 200
    assert client.get("/api/onboarding").json()["email"] is None


def test_clerk_verifies_signature_origin_and_active_session(embedded):
    client, clerk = embedded
    client.headers["origin"] = "https://elsewhere.test"
    assert post(client, clerk.token()).status_code == 403
    assert not clerk.calls
    client.headers["origin"] = ORIGIN
    for token in (
        Clerk().token(),
        clerk.token(azp="https://other.test"),
        clerk.token(iss="https://other.test"),
        clerk.token(exp=0),
        clerk.token(sts="pending"),
        clerk.token(sid="../users"),
        "invalid",
    ):
        assert post(client, token).status_code == 401
    assert "/v1/users/user_Alex" not in clerk.calls
    assert client.get("/api/onboarding").status_code == 401


@pytest.mark.parametrize("trusted", [True, False])
def test_clerk_avatar_is_limited_to_provider_images(embedded, trusted):
    client, clerk = embedded
    if not trusted:
        clerk.picture = "https://img.clerk.com.other.test/track"
    assert post(client, clerk.token()).status_code == 200
    info = client.get("/api/onboarding").json()
    created = client.post(
        "/api/onboarding",
        headers={"X-CSRF-Token": info["csrf_token"]},
        json={"name": "Fieldwork"},
    )
    assert created.status_code == 201
    assert client.get("/api/account").json()["avatar_url"] == (
        clerk.picture if trusted else None
    )
    policy = client.get(
        "/o/" + client.get("/api/account").json()["account"]["id"] + "/profile"
    ).headers["content-security-policy"]
    assert "https://img.clerk.com" in policy.split("img-src ")[1].split(";")[0]


async def test_embedded_sign_in_prunes_abandoned_sessions(storage, embedded):
    client, clerk = embedded
    now = int(time.time())
    async with AsyncSession(storage) as s, s.begin():
        s.add(db.Browser(digest="expired", expires=now - 1, data={"name": "old"}))
        s.add(db.Browser(digest="active", expires=now + 300, data={"name": "other"}))
    assert post(client, clerk.token()).status_code == 200
    async with AsyncSession(storage) as s:
        assert await s.get(db.Browser, "expired") is None
        assert await s.get(db.Browser, "active") is not None
    assert client.get("/api/onboarding").is_success


@pytest.mark.parametrize(
    "event", ["revoked", "deleted", "locked", "banned", "mismatch"]
)
def test_clerk_rechecks_existing_browser_sessions(embedded, event):
    client, clerk = embedded
    assert post(client, clerk.token()).status_code == 200
    assert client.get("/api/onboarding").status_code == 200
    clerk.status = 429
    assert client.get("/api/onboarding").status_code == 503
    clerk.status = 404 if event == "deleted" else 200
    clerk.active = event != "revoked"
    clerk.user_state = {"id": "user_Other"} if event == "mismatch" else {event: True}
    assert client.get("/api/onboarding").status_code == 401
    clerk.status, clerk.active, clerk.user_state = 200, True, {}
    assert client.get("/api/onboarding").status_code == 401
    assert client.get("/onboarding").headers["location"] == "/"

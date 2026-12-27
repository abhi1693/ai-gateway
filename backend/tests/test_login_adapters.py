"""Hosted sign-in providers exercised through the public browser endpoints."""

from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from api.workspace import workspace_app
from fastapi.testclient import TestClient
from identity.auth import Login
from test_workspace import ISSUER, ORIGIN, IdP, start_login


def configure(monkeypatch, provider="zitadel"):
    for key, value in {
        "AUTH_PROVIDER": provider,
        "NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY": "",
        "CLERK_SECRET_KEY": "",
        "OIDC_ISSUER": ISSUER,
        "OIDC_CLIENT_ID": "browser",
        "OIDC_ORIGIN": ORIGIN,
        "OIDC_CLIENT_SECRET": "",
        "OIDC_EXTRA_SCOPES": "[]",
    }.items():
        monkeypatch.setenv(key, value)


def client_for(storage, idp):
    app = workspace_app(storage, Login.load(), httpx.MockTransport(idp))
    return TestClient(app, base_url=ORIGIN, follow_redirects=False)


def begin(client, *, register=True, query=None, invitation=None):
    response = start_login(
        client, register=register, query=query, invitation=invitation
    )
    assert response.status_code == 200, response.text
    url = urlsplit(response.json()["redirect"])
    assert response.headers["cache-control"] == "no-store"
    assert url.scheme == "https" and url.netloc == "login.test"
    params = parse_qs(url.query)
    assert params["redirect_uri"] == [ORIGIN + "/auth/callback"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["response_type"] == ["code"]
    assert "client_secret" not in params
    assert "invitation" not in params
    return params


def finish(client, idp, **query):
    return client.get(
        "/auth/callback",
        params={"state": idp.params["state"][0], "code": "alex", **query},
    )


class Hosted(IdP):
    """Provider boundary with live discovery, a signed token and separate UserInfo."""

    def __init__(self):
        super().__init__()
        self.metadata = {"userinfo_endpoint": ISSUER + "/userinfo"}
        self.info = {
            "sub": "alex",
            "email": "alex@example.test",
            "email_verified": True,
            "name": "Alex",
        }
        self.reads = 0
        self.token_requests = 0

    def __call__(self, request):
        if request.url.path == "/userinfo":
            assert request.method == "GET"
            assert request.headers["authorization"] == "Bearer test-access"
            assert not request.url.query
            self.reads += 1
            return httpx.Response(200, json=self.info)
        response = super().__call__(request)
        if request.url.path.endswith("/openid-configuration"):
            return httpx.Response(200, json={**response.json(), **self.metadata})
        if request.url.path == "/token":
            self.token_requests += 1
            return httpx.Response(
                200,
                json={
                    **response.json(),
                    "token_type": "Bearer",
                    "access_token": "test-access",
                },
            )
        return response


@pytest.mark.parametrize("provider", ["unknown", "zitadel,clerk", "clerk better-auth"])
def test_reject_unknown_or_multiple_providers(monkeypatch, provider):
    configure(monkeypatch, provider)
    with pytest.raises(ValueError, match="AUTH_PROVIDER"):
        Login.load()


def test_zitadel_reads_current_prompts_and_ignores_browser_overrides(
    storage, monkeypatch
):
    configure(monkeypatch)
    monkeypatch.setenv("OIDC_EXTRA_SCOPES", '["urn:zitadel:iam:org:id:42","email"]')
    idp = Hosted()
    with client_for(storage, idp) as client:
        query = {"provider": "clerk", "prompt": "none", "scope": "other"}
        signup = begin(client, query=query)
        assert signup["prompt"] == ["create"]
        assert signup["max_age"] == ["0"]
        assert signup["scope"] == ["openid profile email urn:zitadel:iam:org:id:42"]
        idp.metadata["prompt_values_supported"] = ["login"]
        fallback = begin(client)
        assert fallback["prompt"] == ["login"]
        idp.metadata["prompt_values_supported"].append("create")
        assert begin(client)["prompt"] == ["create"]
        login = begin(client, register=False, query=query)
        assert login["prompt"] == ["login"]
        assert login["scope"] == signup["scope"]
        assert login["state"] != signup["state"]
        assert login["nonce"] != signup["nonce"]


def test_zitadel_userinfo_cannot_replace_signed_identity(storage, monkeypatch):
    configure(monkeypatch)
    idp = Hosted()
    with client_for(storage, idp) as client:
        idp.params = begin(client)
        idp.info["sub"] = "different"
        assert finish(client, idp).status_code == 400
        assert client.get("/api/onboarding").status_code == 401
        assert idp.reads == 1
        idp.params = begin(client)
        idp.bad = True
        assert finish(client, idp).status_code == 400
        assert idp.reads == 1


def test_zitadel_verification_is_bound_to_one_email(storage, monkeypatch):
    configure(monkeypatch)
    idp = Hosted()
    idp.claims = {"email_verified": True}
    idp.info.pop("email_verified")
    with client_for(storage, idp) as client:
        idp.params = begin(client)
        assert finish(client, idp).headers["location"] == "/onboarding"
        profile = client.get("/api/onboarding").json()
        assert profile["email"] is None
        assert profile["name"] == "Alex"


def test_discovery_never_forwards_credentials_outside_the_issuer(storage, monkeypatch):
    configure(monkeypatch)
    idp = Hosted()
    with client_for(storage, idp) as client:
        for field in ["userinfo_endpoint", "token_endpoint", "jwks_uri"]:
            idp.metadata[field] = "https://other.test/endpoint"
            response = start_login(client)
            assert response.status_code == 503
            assert "location" not in response.headers
            del idp.metadata[field]
        assert idp.token_requests == 0


def test_unusable_authorization_url_never_reaches_the_browser(storage, monkeypatch):
    configure(monkeypatch)
    idp = Hosted()
    with client_for(storage, idp) as client:
        for suffix in ["?", "?prompt=none", "a" * 65536]:
            idp.metadata["authorization_endpoint"] = ISSUER + "/authorize" + suffix
            response = start_login(client)
            assert response.status_code == 503
            assert "redirect" not in response.json()
        assert idp.token_requests == 0


def test_untrusted_signature_never_opens_a_session(storage, monkeypatch):
    configure(monkeypatch)
    idp = Hosted()
    trusted = IdP()

    def provider(request):
        if request.url.path == "/keys":
            return trusted(request)
        return idp(request)

    with client_for(storage, provider) as client:
        idp.params = begin(client)
        assert finish(client, idp).status_code == 400
        assert idp.reads == 0
        assert client.get("/api/onboarding").status_code == 401
        assert client.get("/api/account").status_code == 401


def test_duplicate_issuer_and_registration_origin_are_rejected(storage, monkeypatch):
    configure(monkeypatch)
    idp = Hosted()
    with client_for(storage, idp) as client:
        origins = [("Origin", ORIGIN), ("Origin", "https://other.test")]
        assert start_login(client, register=True, headers=origins).status_code == 403
        idp.params = begin(client)
        assert finish(client, idp, iss=[ISSUER, ISSUER]).status_code == 400
        assert idp.token_requests == 0


def test_secret_is_not_silently_downgraded_to_public(storage, monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "fixture")
    idp = Hosted()
    idp.metadata["token_endpoint_auth_methods_supported"] = ["none"]
    with client_for(storage, idp) as client:
        assert start_login(client).status_code == 503
        assert idp.token_requests == 0


def test_wrong_flow_cookie_cannot_resume_an_authenticated_session(storage, monkeypatch):
    configure(monkeypatch)
    idp = Hosted()
    with client_for(storage, idp) as client:
        idp.params = begin(client)
        assert finish(client, idp).status_code == 303
        session = client.cookies.get("__Host-router-session")
        assert session
        client.cookies.clear()
        client.cookies.set("__Host-router-flow", session)
        assert finish(client, idp).status_code == 400
        assert client.get("/api/onboarding").status_code == 401


def test_clerk_hosted_signup_uses_live_options_and_a_verified_profile(
    storage, monkeypatch
):
    configure(monkeypatch, "clerk")
    idp = Hosted()
    # Clerk's published discovery schema omits userinfo_endpoint. Its OAuth API
    # documents /oauth/userinfo and prompt=login for forced reauthentication.
    idp.metadata = {}
    idp.age = None
    invitation = "a" * 32

    def clerk(request):
        if request.url.path == "/oauth/userinfo":
            assert request.headers["authorization"] == "Bearer test-access"
            return httpx.Response(200, json={**idp.info, "user_id": "alex"})
        return idp(request)

    with client_for(storage, clerk) as client:
        idp.params = begin(client, invitation=invitation, query={"provider": "zitadel"})
        assert idp.params["prompt"] == ["login"]
        assert "max_age" not in idp.params
        assert idp.params["scope"] == ["openid profile email"]
        assert (
            finish(client, idp).headers["location"]
            == "/onboarding?invitation=" + invitation
        )
        assert client.get("/api/onboarding").json()["email"] == "alex@example.test"
        assert client.get("/api/account").status_code == 403
        client.cookies.clear()
        idp.params = begin(client, register=False)
        assert idp.params["prompt"] == ["login"]
        assert finish(client, idp).headers["location"] == "/onboarding"


@pytest.mark.parametrize("failure", ["stale_issue", "stale_login", "nonce", "audience"])
def test_clerk_rejects_unbound_or_stale_tokens(storage, monkeypatch, failure):
    configure(monkeypatch, "clerk")
    idp = Hosted()
    idp.age = None
    with client_for(storage, idp) as client:
        idp.params = begin(client)
        if failure == "stale_issue":
            idp.claims["iat"] = 1
        elif failure == "stale_login":
            idp.age = 3600
        elif failure == "audience":
            idp.claims["aud"] = "someone-else"
        else:
            idp.bad = True
        assert finish(client, idp).status_code == 400
        assert idp.reads == 0
        assert client.get("/api/onboarding").status_code == 401


def test_switching_provider_invalidates_pending_and_completed_logins(
    storage, monkeypatch
):
    configure(monkeypatch)
    idp = Hosted()
    with client_for(storage, idp) as client:
        idp.params = begin(client)
        assert finish(client, idp).status_code == 303
        assert client.get("/api/onboarding").status_code == 200
        idp.params = begin(client)
        previous = client.cookies
    configure(monkeypatch, "clerk")
    with client_for(storage, idp) as other:
        other.cookies.update(previous)
        assert other.get("/api/onboarding").status_code == 401
        assert finish(other, idp).status_code == 400
        assert idp.token_requests == 1


def test_better_auth_uses_the_configured_issuer_path_and_its_hosted_pages(
    storage, monkeypatch
):
    import json
    import time

    import jwt
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from identity.oidc import challenge

    configure(monkeypatch, "better-auth")
    issuer = ISSUER + "/api/auth"
    monkeypatch.setenv("OIDC_ISSUER", issuer)
    key = Ed25519PrivateKey.generate()
    audience = "browser"
    prompts = ["login", "consent", "create"]
    subject = "alex"
    verified = {
        "sub": subject,
        "email": "team@example.test",
        "email_verified": True,
        "name": "Alex",
    }
    seen = []

    def server(request):
        seen.append(request.url.path)
        assert request.url.path.startswith("/api/auth/")
        path = request.url.path.removeprefix("/api/auth/")
        if path == ".well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": issuer + "/oauth2/authorize",
                    "token_endpoint": issuer + "/oauth2/token",
                    "userinfo_endpoint": issuer + "/oauth2/userinfo",
                    "jwks_uri": issuer + "/jwks",
                    "prompt_values_supported": prompts,
                    "token_endpoint_auth_methods_supported": [
                        "none",
                        "client_secret_basic",
                        "client_secret_post",
                    ],
                    "code_challenge_methods_supported": ["S256"],
                },
            )
        if path == "jwks":
            return httpx.Response(
                200,
                json={
                    "keys": [
                        json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(key.public_key()))
                    ]
                },
            )
        if path == "oauth2/userinfo":
            assert request.headers["authorization"] == "Bearer access"
            return httpx.Response(200, json=verified)
        assert path == "oauth2/token" and request.method == "POST"
        data = parse_qs(request.content.decode())
        assert data["client_id"] == [audience]
        assert challenge(data["code_verifier"][0]) == params["code_challenge"][0]
        now = int(time.time())
        token = jwt.encode(
            {
                "iss": issuer,
                "sub": subject,
                "aud": audience,
                "nonce": params["nonce"][0],
                "iat": now,
                "auth_time": now,
                "exp": now + 300,
            },
            key,
            algorithm="EdDSA",
        )
        return httpx.Response(
            200,
            json={"id_token": token, "access_token": "access", "token_type": "Bearer"},
        )

    with client_for(storage, server) as client:
        url = start_login(client, register=True).json()["redirect"]
        assert url.startswith(issuer + "/oauth2/authorize?")
        params = parse_qs(urlsplit(url).query)
        assert params["prompt"] == ["create"]
        assert params["max_age"] == ["0"]
        result = client.get(
            "/auth/callback",
            params={"code": "ok", "state": params["state"][0], "iss": issuer},
        )
        assert result.headers["location"] == "/onboarding"
        assert client.get("/api/onboarding").json()["email"] == verified["email"]
        assert seen[-1] == "/api/auth/oauth2/userinfo"
        assert begin(client, register=False)["prompt"] == ["login"]
        prompts.remove("create")
        assert begin(client)["prompt"] == ["login"]


def test_better_auth_requires_signed_identity_and_fresh_authentication(
    storage, monkeypatch
):
    configure(monkeypatch, "better-auth")
    idp = Hosted()
    idp.age = None
    with client_for(storage, idp) as client:
        idp.params = begin(client)
        assert finish(client, idp).status_code == 400
        assert idp.reads == 0
        idp.metadata["jwks_uri"] = None
        assert start_login(client).status_code == 503


def test_better_auth_requires_userinfo_before_leaving_the_form(storage, monkeypatch):
    configure(monkeypatch, "better-auth")
    idp = Hosted()
    del idp.metadata["userinfo_endpoint"]
    with client_for(storage, idp) as client:
        assert start_login(client, register=True).status_code == 503
        assert idp.token_requests == 0


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"intent": "link"},
        {"intent": "login", "provider": "clerk"},
        {"intent": "register", "return_to": "https://other.test"},
        {"intent": "login", "email": "field@example.test"},
    ],
)
def test_browser_cannot_supply_identity_fields_or_override_the_flow(
    storage, monkeypatch, data
):
    configure(monkeypatch)

    def offline(request):
        raise AssertionError("Invalid request must not reach the provider")

    with client_for(storage, offline) as client:
        result = client.post("/auth/start", json=data, headers={"origin": ORIGIN})
        assert result.status_code == 422
        assert set(result.json()) == {"detail"}
        assert not result.cookies


@pytest.mark.parametrize(
    ("register", "error", "path"),
    [
        (True, "access_denied", "/register?auth=cancelled"),
        (False, "temporarily_unavailable", "/?auth=failed"),
    ],
)
def test_hosted_failure_returns_browser_to_its_form_without_provider_details(
    storage, monkeypatch, register, error, path
):
    configure(monkeypatch)
    idp = Hosted()
    public = "b" * 32
    with client_for(storage, idp) as client:
        params = begin(client, register=register, invitation=public)
        callback = {
            "state": params["state"][0],
            "error": error,
            "error_description": "internal detail",
            "invitation": "a" * 32,
        }
        response = client.get(
            "/auth/callback", params=callback, headers={"accept": "text/html"}
        )
        assert response.status_code == 303
        assert response.headers["location"] == path + "&invitation=" + public
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["cache-control"] == "no-store"
        assert idp.token_requests == 0
        assert client.get("/api/onboarding").status_code == 401
        assert client.get("/auth/callback", params=callback).status_code == 400


def test_provider_failure_in_browser_does_not_turn_into_an_untrusted_link(
    storage, monkeypatch
):
    configure(monkeypatch)
    idp = Hosted()
    with client_for(storage, idp) as client:
        idp.params = begin(client)
        idp.bad = True
        result = client.get(
            "/auth/callback",
            params={
                "state": idp.params["state"][0],
                "code": "alex",
                "return_to": "https://other.test",
            },
            headers={"accept": "text/html"},
        )
        assert result.status_code == 303
        assert result.headers["location"] == "/register?auth=failed"
        assert client.get("/api/onboarding").status_code == 401
        expired = client.get(
            "/auth/callback",
            params={"invitation": "f" * 32},
            headers={"accept": "text/html"},
        )
        assert expired.status_code == 303
        assert expired.headers["location"] == "/?auth=expired"


@pytest.mark.parametrize(
    "failure", ["missing", "method", "endpoint", "malformed", "timeout"]
)
def test_incompatible_or_changed_exchange_fails_closed(storage, monkeypatch, failure):
    configure(monkeypatch)
    idp = Hosted()

    def request(req):
        if req.url.path == "/userinfo" and failure == "timeout":
            raise httpx.ReadTimeout("Private details")
        response = idp(req)
        if req.url.path == "/token" and failure in ("missing", "malformed"):
            body = response.json()
            if failure == "missing":
                del body["access_token"]
            else:
                body["token_type"] = "other"
            return httpx.Response(200, json=body)
        return response

    with client_for(storage, request) as client:
        idp.params = begin(client)
        if failure == "method":
            idp.metadata["token_endpoint_auth_methods_supported"] = [
                "client_secret_basic"
            ]
        if failure == "endpoint":
            idp.metadata["token_endpoint"] = ISSUER + "/changed"
        result = finish(client, idp)
        assert result.status_code == 400
        assert result.json() == {"detail": "Sign-in failed"}
        assert idp.token_requests == (0 if failure in ("method", "endpoint") else 1)
        assert client.get("/api/onboarding").status_code == 401


def test_zitadel_avatar_and_username_from_userinfo(storage, monkeypatch):
    configure(monkeypatch)
    idp = Hosted()
    idp.info.update(name="", preferred_username="alex", picture=ISSUER + "/alex.jpg")
    with client_for(storage, idp) as client:
        idp.params = begin(client)
        assert finish(client, idp).headers["location"] == "/onboarding"
        info = client.get("/api/onboarding").json()
        created = client.post(
            "/api/onboarding",
            headers={"X-CSRF-Token": info["csrf_token"], "Origin": ORIGIN},
            json={"name": "Fieldwork"},
        )
        assert created.status_code == 201
        profile = client.get("/api/account").json()
        assert profile["name"] == "alex"
        assert profile["avatar_url"] == idp.info["picture"]


def test_local_better_auth_requires_a_signed_session_id(storage, monkeypatch):
    configure(monkeypatch, "better-auth")
    monkeypatch.setenv("BETTER_AUTH_SESSION_SOCKET", "/unused")
    idp = Hosted()
    with client_for(storage, idp) as client:
        idp.params = begin(client)
        assert finish(client, idp).status_code == 400


@pytest.mark.parametrize("revoked", [None, "somebody-else"])
def test_local_better_auth_invalidates_the_gateway_session(
    storage, monkeypatch, tmp_path, revoked
):
    from http.server import BaseHTTPRequestHandler
    from socketserver import UnixStreamServer
    from threading import Thread

    configure(monkeypatch, "better-auth")
    path = str(tmp_path / "auth.sock")
    monkeypatch.setenv("BETTER_AUTH_SESSION_SOCKET", path)
    idp = Hosted()
    idp.claims = {"sid": "active-session"}
    subject = "alex"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.headers["X-Session-ID"] == "active-session"
            self.send_response(200 if subject else 401)
            self.end_headers()
            if subject:
                self.wfile.write(subject.encode())

        def log_message(self, *args):
            pass

    with client_for(storage, idp) as client:
        idp.params = begin(client)
        assert finish(client, idp).headers["location"] == "/onboarding"
        # Outages deny access without erasing an otherwise valid session.
        assert client.get("/api/onboarding").status_code == 503
        with UnixStreamServer(path, Handler) as service:
            thread = Thread(target=service.serve_forever, daemon=True)
            thread.start()
            try:
                assert client.get("/api/onboarding").status_code == 200
                subject = revoked
                assert client.get("/api/onboarding").status_code == 401
                subject = "alex"
                assert client.get("/api/account").status_code == 401
                assert client.get("/onboarding").headers["location"] == "/"
            finally:
                service.shutdown()
                thread.join()


@pytest.mark.parametrize("provider", ["zitadel", "clerk", "better-auth"])
@pytest.mark.parametrize("event", [401, 403, "subject", "banned", "locked"])
def test_hosted_browser_session_revocation(storage, monkeypatch, provider, event):
    configure(monkeypatch, provider)
    idp = Hosted()
    status = 200

    def provider_api(request):
        if request.url.path == "/userinfo" and status != 200:
            return httpx.Response(status)
        return idp(request)

    with client_for(storage, provider_api) as client:
        idp.params = begin(client)
        assert finish(client, idp).headers["location"] == "/onboarding"
        assert client.get("/api/onboarding").status_code == 200
        status = 503
        assert client.get("/api/onboarding").status_code == 503
        status = event if isinstance(event, int) else 200
        if event == "subject":
            idp.info["sub"] = "other"
        elif isinstance(event, str):
            idp.info[event] = True
        assert client.get("/api/onboarding").status_code == 401
        idp.info = {"sub": "alex"}
        status = 200
        assert client.get("/api/onboarding").status_code == 401
        assert client.get("/onboarding").headers["location"] == "/"

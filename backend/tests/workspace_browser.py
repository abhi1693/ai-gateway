"""Verify authentication and CSP against the compiled Next.js export."""

from test_workspace import ORIGIN, IdP, app


def test_public_home_and_private_workspace(storage):
    idp = IdP()
    with app(storage, idp) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert 'href="/register"' in home.text
        assert "Sign in to AI Gateway" in home.text
        registration = client.get("/register")
        assert registration.status_code == 200
        assert 'href="/"' in registration.text
        assert "Create your account" in registration.text
        assert not registration.cookies
        paths = [
            "/overview",
            "/budgets/add",
            "/budgets/sample/edit",
            "/caching/defaults/edit",
        ] + [
            f"/{section}{suffix}"
            for section in ("providers/connections", "aliases", "models", "tokens")
            for suffix in ("", "/add", "/sample", "/sample/edit")
        ]
        for path in paths:
            assert (
                client.get("/o/" + "b" * 32 + "/w/" + "0" * 32 + path).headers[
                    "location"
                ]
                == "/"
            )
        assert client.get("/api/workspace").status_code == 401
        login = idp.login(client, "user", register=True, onboard=False)
        assert login.status_code == 303 and login.headers["location"] == "/onboarding"
        onboarding = client.get("/onboarding")
        assert onboarding.status_code == 200
        assert onboarding.headers["cache-control"] == "no-store"
        assert "sha256-" in onboarding.headers["content-security-policy"]
        assert (
            client.get("/o/" + "b" * 32 + "/workspaces").headers["location"]
            == "/onboarding"
        )
        assert client.get("/register").headers["location"] == "/onboarding"
        session = client.get("/api/onboarding").json()
        created = client.post(
            "/api/onboarding",
            headers={"origin": ORIGIN, "X-CSRF-Token": session["csrf_token"]},
            json={"name": "Studio"},
        )
        assert created.status_code == 201
        root = "/o/" + created.json()["account_id"]
        client.headers["X-Workspace-ID"] = created.json()["workspace_id"]
        assert client.get("/onboarding").headers["location"] == root + "/workspaces"
        for path in ("/o/add", "/o/join"):
            assert client.get(path).status_code == 200
        for action in (
            "/edit",
            "/settings",
            "/members/add",
            "/workspaces/add",
            "/workspaces/" + created.json()["workspace_id"] + "/edit",
            "/budgets/add",
            "/budgets/sample/edit",
        ):
            assert client.get(root + action).status_code == 200
        for path in paths:
            page = client.get(root + "/w/" + client.headers["X-Workspace-ID"] + path)
            assert page.status_code == 200
            assert "/_next/static/" in page.text
            assert "sha256-" in page.headers["content-security-policy"]
        workspace = client.get("/api/workspace").json()
        logout = client.post(
            "/auth/logout",
            headers={"origin": ORIGIN, "X-CSRF-Token": workspace["csrf_token"]},
        )
        assert logout.status_code == 204 and "location" not in logout.headers
        assert client.get("/api/workspace").status_code == 401

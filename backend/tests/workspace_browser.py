"""Verify authentication and CSP against the compiled Next.js export."""

from test_workspace import ORIGIN, IdP, app


def test_public_home_and_private_workspace(storage):
    idp = IdP()
    with app(storage, idp) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert 'href="/auth/login"' in home.text
        assert "Create account" in home.text
        assert 'href="/register"' not in home.text
        assert client.get("/register").headers["location"] == "/"
        paths = ["/overview"] + [
            f"/{section}{suffix}"
            for section in ("providers/connections", "aliases", "models", "tokens")
            for suffix in ("", "/add", "/sample", "/sample/edit")
        ]
        for path in paths:
            assert client.get("/w/" + "0" * 32 + path).headers["location"] == "/"
        assert client.get("/api/workspace").status_code == 401
        login = idp.login(client, "user", register=True)
        assert login.status_code == 303 and login.headers["location"] == "/"
        for path in paths:
            page = client.get("/w/" + client.headers["X-Workspace-ID"] + path)
            assert page.status_code == 200
            assert "/_next/static/" in page.text
            assert "sha256-" in page.headers["content-security-policy"]
        workspace = client.get("/api/workspace").json()
        logout = client.post(
            "/auth/logout",
            headers={"origin": ORIGIN, "X-CSRF-Token": workspace["csrf_token"]},
        )
        assert logout.status_code == 303 and logout.headers["location"] == "/"
        assert client.get("/api/workspace").status_code == 401

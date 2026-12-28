"""Verify explicit OIDC sign-in and switching over the real browser interface."""

import json
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from browser_support import run_browser
from fastapi import Request
from fastapi.responses import RedirectResponse


def grant(app, idp):
    @app.get("/test/consent/{person}")
    async def consent(request: Request, person: str):
        idp.claims = {
            "name": person.title(),
            "email": person + "@example.test",
            "email_verified": True,
        }
        idp.params = parse_qs(request.url.query)
        assert idp.params["scope"] == ["openid profile email"]
        assert idp.params["max_age"] == ["0"]
        assert idp.params["code_challenge_method"] == ["S256"]
        params = {"state": idp.params["state"][0]}
        if person == "cancel":
            params["error"] = "access_denied"
        else:
            params["code"] = person
        return RedirectResponse("/auth/callback?" + urlencode(params), 303)


def verify(origin, _):
    subprocess.run(
        ["node", "tests/session-browser.cjs"],
        cwd=Path(__file__).resolve().parents[2] / "frontend",
        input=json.dumps({"origin": origin}),
        text=True,
        timeout=120,
        check=True,
    )


async def test_session_browser(storage, monkeypatch):
    def offline(request):
        raise AssertionError("Unexpected provider request")

    await run_browser(storage, monkeypatch, offline, verify, setup=grant)

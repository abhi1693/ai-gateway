"""Static page access and content security use the actual exported HTML."""

import base64
import hashlib

import pytest
from api import web
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

SCRIPT = 'window.value = "a & b";'


@pytest.fixture
def pages(tmp_path, monkeypatch):
    assets = tmp_path / "_next"
    assets.mkdir()
    (assets / "page.js").write_text(SCRIPT)
    (tmp_path / "index.html").write_text(
        f'<script src="/_next/page.js"></script><p>outside</p><script>{SCRIPT}</script>'
    )
    (tmp_path / "setup.html").write_text("setup")
    (tmp_path / "overview.html").write_text("workspace")
    (tmp_path / "register.html").write_text("register")
    (tmp_path / "account").mkdir()
    (tmp_path / "account" / "profile.html").write_text("account")
    monkeypatch.setattr(web, "ROOT", tmp_path)
    monkeypatch.setattr(web, "ASSETS", assets)
    api = FastAPI()

    async def account(request):
        if not request.headers.get("viewer"):
            raise HTTPException(401)
        return {"user": "viewer"}

    async def workspace(request):
        user = await account(request)
        if request.path_params["workspace_id"] != "owned":
            raise HTTPException(403)
        return user

    web.mount_pages(api, account, workspace)
    with TestClient(api, follow_redirects=False) as client:
        yield client


def test_export_hashes_only_inline_script_bodies_and_serves_assets(pages):
    response = pages.get("/")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    policy = response.headers["content-security-policy"]
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    assert f"script-src 'self' 'sha256-{digest}';" in policy
    assert policy.count("sha256-") == 1
    assert pages.get("/_next/page.js").text == SCRIPT
    assert pages.get("/_next/index.html").status_code == 404


def test_pages_check_workspace_access_before_reading_the_export(pages):
    registration = pages.get("/register")
    assert registration.status_code == 200
    assert registration.text == "register"
    assert "set-cookie" not in registration.headers
    for path in ("/o/org/profile", "/o/org/w/owned/overview", "/o/org/w/owned/setup"):
        response = pages.get(path)
        assert response.status_code == 303
        assert response.headers["location"] == "/"
    pages.headers.update({"viewer": "signed-in"})
    assert pages.get("/account/workspaces").status_code == 404
    assert pages.get("/w/owned/overview").status_code == 404
    assert pages.get("/o/org/w/foreign/setup").status_code == 403
    assert pages.get("/o/org/w/owned/setup").text == "setup"
    assert pages.get("/o/org/w/foreign/overview").status_code == 403
    assert pages.get("/o/org/profile").text == "account"
    assert pages.get("/o/org/w/owned/overview").text == "workspace"
    assert pages.get("/o/org/w/owned/jobs/invalid").status_code == 404
    missing = pages.get("/o/org/w/owned/jobs/" + "1" * 32)
    assert missing.status_code == 503
    assert missing.json() == {"detail": "Frontend build unavailable"}

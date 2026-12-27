"""Audit authenticated production pages with disposable data and identity."""

import os
import subprocess
from pathlib import Path

import httpx
from browser_support import run_browser
from identity.browser_sessions import COOKIE, cookie
from test_playground import respond
from test_workspace import PROVIDER

ROOT = Path(__file__).resolve().parents[2]


def check_lighthouse(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as client:
        assert idp.login(client, "lighthouse", register=True).status_code == 303
        workspace = client.headers["X-Workspace-ID"]
        client.headers.update(
            {
                "origin": origin,
                "X-CSRF-Token": client.get("/api/workspace").json()["csrf_token"],
            }
        )
        client.post(
            "/api/workspace/providers/first",
            json={**PROVIDER, "api_key": "fixture-secret"},
        ).raise_for_status()
        token = (
            client.post(
                "/api/workspace/tokens",
                json={"name": "Audit token", "policy": {"models": ["m"]}},
            )
            .raise_for_status()
            .json()["token"]
        )
        client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer " + token},
            json={
                "model": "first/m",
                "messages": [{"role": "user", "content": "Synthetic audit request"}],
            },
        ).raise_for_status()

        subprocess.run(
            ["npm", "--prefix", "frontend", "run", "ci:lighthouse"],
            cwd=ROOT,
            env={
                **os.environ,
                "LIGHTHOUSE_ORIGIN": origin,
                "LIGHTHOUSE_ORGANIZATION": client.get("/api/account").json()["account"][
                    "id"
                ],
                "LIGHTHOUSE_WORKSPACE": workspace,
                "LIGHTHOUSE_COOKIE_NAME": cookie(origin, COOKIE),
                "LIGHTHOUSE_COOKIE": client.cookies[cookie(origin, COOKIE)],
            },
            check=True,
            timeout=300,
        )


async def test_lighthouse_authenticated_pages(storage, monkeypatch):
    await run_browser(storage, monkeypatch, respond, check_lighthouse)

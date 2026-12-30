"""Exercise the Cerebras account flow against the real Next.js export and API."""

import json
import subprocess
from pathlib import Path

import httpx
from browser_support import run_browser

import catalog


def connect(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as c:
        assert idp.login(c, "operator", register=True).status_code == 303
        c.post(
            "/api/workspace/tokens",
            headers={
                "origin": origin,
                "X-CSRF-Token": c.get("/api/workspace").json()["csrf_token"],
            },
            json={"name": "Playground"},
        ).raise_for_status()
        subprocess.run(
            ["node", "tests/cerebras-browser.cjs"],
            cwd=Path(__file__).resolve().parents[2] / "frontend",
            input=json.dumps(
                {
                    "origin": origin,
                    "workspace": c.headers["X-Workspace-ID"],
                    "organization": c.get("/api/account").json()["account"]["id"],
                    "cookies": dict(c.cookies),
                }
            ),
            text=True,
            timeout=60,
            check=True,
        )
        workspace = c.get("/api/workspace")
        assert "fixture-secret" not in workspace.text
        assert "fast" not in workspace.json()["providers"]


async def test_cerebras_browser(storage, monkeypatch):
    from test_playground import respond

    def send(request):
        assert request.url.host == "api.cerebras.ai"
        if request.method == "GET":
            assert request.headers["authorization"] in (
                "Bearer first-fixture",
                "Bearer fixture-secret",
            )
            return httpx.Response(
                200, json={"data": [{"id": "gpt-oss-120b"}, {"id": "qwen-3.8-27b"}]}
            )
        assert json.loads(request.content)["model"] == "gpt-oss-120b"
        return respond(request)

    monkeypatch.setattr(
        catalog, "provider_transport", lambda *_: httpx.MockTransport(send)
    )
    await run_browser(storage, monkeypatch, send, connect)

"""Exercise the OpenRouter code flow against the real Next.js export and API."""

import json
import subprocess
from pathlib import Path

import httpx
from browser_support import run_browser

import catalog


def connect(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as c:
        assert idp.login(c, "operator", register=True).status_code == 303
        subprocess.run(
            ["node", "tests/openrouter-browser.cjs"],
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
        providers = c.get("/api/workspace").json()["providers"]
        assert set(providers) == {"design"}
        assert providers["design"]["oauth"] == "openrouter"
        assert providers["design"]["video_generation"] is False


async def test_openrouter_browser(storage, monkeypatch):
    exchanged = []

    def send(request):
        assert request.url.host == "openrouter.ai"
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        assert request.url.path == "/api/v1/auth/keys"
        body = json.loads(request.content)
        exchanged.append(body["code"])
        if body["code"] == "expired":
            return httpx.Response(403, json={"error": {"message": "private-detail"}})
        return httpx.Response(200, json={"key": "synthetic-key"})

    monkeypatch.setattr(
        catalog, "provider_transport", lambda *_: httpx.MockTransport(send)
    )
    # Exercise a non-callback HTTP host without exposing the server to the LAN.
    await run_browser(storage, monkeypatch, send, connect, host="127.0.0.2")
    assert exchanged == ["expired", "signed-grant", "replacement-grant"]

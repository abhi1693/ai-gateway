"""Run against a compiled Next.js export using scripts/test-postgres.sh --browser."""

import json
import subprocess
import time
from pathlib import Path

import httpx
from browser_support import run_browser
from test_alias_execution import CHAT, DATA, SCHEMA, VALID, provider
from test_workspace import PROVIDER


def check_browser(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as client:
        assert idp.login(client, "synthetic", register=True).status_code == 303
        headers = {
            "origin": origin,
            "X-CSRF-Token": client.get("/api/workspace").json()["csrf_token"],
        }

        def create(path, body):
            response = client.post("/api/workspace/" + path, headers=headers, json=body)
            response.raise_for_status()
            return response

        create("providers/solo", {**PROVIDER, "api_key": "synthetic"})
        create(
            "aliases/studio",
            {
                "revision": client.get("/api/workspace").json()["revision"],
                "alias": {
                    "strategy": "failover",
                    "targets": [{"connection": "solo", "model": m} for m in ("m", "n")],
                    "output_schema": SCHEMA,
                    "send_schema": True,
                    "validate_output": True,
                    "max_attempts": 2,
                },
            },
        )
        token = create("tokens", {"name": "Notebook"}).json()["token"]
        auth = {"Authorization": "Bearer " + token}
        reply = client.post(CHAT, headers=auth, json={**DATA, "model": "studio"})
        reply.raise_for_status()
        trace = reply.headers["x-ai-trace-id"]
        client.post(
            "/v1/feedback",
            headers=auth,
            json={"trace_id": trace, "accepted": False, "reason": "incorrect_facts"},
        ).raise_for_status()
        deadline = time.monotonic() + 5
        while True:
            report = client.get("/api/workspace/monitoring").json()["current"]
            if report["sent"]:
                break
            assert time.monotonic() < deadline, "Missing delivery observation"
            time.sleep(0.05)
        assert report["sent"] == report["recovered"] == report["rated"] == 1
        assert report["accepted"] == 0 and report["tokens"] == 20
        # Pass only the synthetic browser session over stdin. Chrome talks
        # to the actual API and static export on this ephemeral loopback port.
        subprocess.run(
            ["node", "tests/monitoring-browser.cjs"],
            cwd=Path(__file__).resolve().parents[2] / "frontend",
            input=json.dumps(
                {
                    "origin": origin,
                    "workspace": client.headers["X-Workspace-ID"],
                    "organization": client.get("/api/account").json()["account"]["id"],
                    "cookies": dict(client.cookies),
                    "trace": trace,
                    "request": reply.headers["x-request-id"],
                }
            ),
            text=True,
            timeout=60,
            check=True,
        )


async def test_monitoring_browser(storage, monkeypatch):
    calls = []
    await run_browser(storage, monkeypatch, provider(calls, "{}", VALID), check_browser)
    assert len(calls) == 2

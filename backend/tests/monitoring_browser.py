"""Run against a compiled Next.js export using scripts/test-postgres.sh --browser."""

import asyncio
import json
import socket
import subprocess
import time
from pathlib import Path

import httpx
import uvicorn
from service import Router
from test_route_execution import CHAT, DATA, SCHEMA, VALID, provider
from test_workspace import ISSUER, PROVIDER, URL, IdP, Login
from workspace import workspace_app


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
            "routes/studio",
            {
                "revision": client.get("/api/workspace").json()["revision"],
                "route": {
                    "connections": ["solo"],
                    "strategy": "ordered",
                    "models": ["m", "n"],
                    "output_schema": SCHEMA,
                    "send_schema": True,
                    "validate_output": True,
                    "max_attempts": 2,
                },
            },
        )
        token = create("tokens", {"name": "Notebook"}).json()["token"]
        auth = {"Authorization": "Bearer " + token}
        reply = client.post(CHAT, headers=auth, json={**DATA, "model": "route/studio"})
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
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "false")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        idp = IdP()
        app = workspace_app(
            storage,
            Login(
                issuer=ISSUER,
                origin=origin,
                client_id="browser",
                allowed_endpoints=[URL],
            ),
            httpx.MockTransport(idp),
        )
        calls = []
        transport = httpx.MockTransport(provider(calls, "{}", VALID))
        app.mount("/", Router(storage, transport=transport))
        server = uvicorn.Server(
            uvicorn.Config(app, ws="none", access_log=False, log_level="error")
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    assert not task.done()
                    await asyncio.sleep(0.01)
            await asyncio.to_thread(check_browser, origin, idp)
            assert len(calls) == 2
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)

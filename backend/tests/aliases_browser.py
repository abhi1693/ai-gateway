"""Browser-to-PostgreSQL alias authoring and metered Playground calls."""

import json
import subprocess
from pathlib import Path

import httpx
from browser_support import run_browser
from test_playground import PROVIDER, respond

import catalog


def check_aliases(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as client:
        assert idp.login(client, "editor", register=True).status_code == 303
        path = "/api/workspace"
        client.headers.update(
            {"origin": origin, "X-CSRF-Token": client.get(path).json()["csrf_token"]}
        )
        for name in ("first", "second"):
            client.post(
                path + "/providers/" + name,
                json={**PROVIDER, "api_key": f"fixture-secret-{name}"},
            ).raise_for_status()
        token = (
            client.post(
                path + "/tokens", json={"name": "Testing", "policy": {"models": ["m"]}}
            )
            .raise_for_status()
            .json()["token"]
        )
        workspace = client.headers["X-Workspace-ID"]
        root = "/o/" + client.get("/api/account").json()["account"]["id"]
        for removed in ("pools", "routes"):
            assert (
                client.get(
                    f"{root}/w/{workspace}/{removed}",
                    headers={"Authorization": "Bearer " + token},
                ).status_code
                == 404
            )
        subprocess.run(
            ["node", "tests/aliases-browser.cjs"],
            cwd=Path(__file__).resolve().parents[2] / "frontend",
            input=json.dumps(
                {
                    "origin": origin,
                    "workspace": workspace,
                    "organization": client.get("/api/account").json()["account"]["id"],
                    "cookies": dict(client.cookies),
                }
            ),
            text=True,
            check=True,
            timeout=100,
        )
        aliases = client.get(path).json()["aliases"]
        assert set(aliases) == {"workers", "answer"}
        assert aliases["answer"]["strategy"] == "failover"
        assert aliases["answer"]["targets"][0]["alias"] == "workers"
        assert not aliases["workers"]["published"]
        assert [t["weight"] for t in aliases["workers"]["targets"]] == [3, 1]
        headers = {"Authorization": "Bearer " + token, "X-AI-Trace": "true"}
        catalog = (
            client.get("/v1/models", headers=headers).raise_for_status().json()["data"]
        )
        assert {item["id"]: item["is_alias"] for item in catalog} == {
            "first/m": False,
            "second/m": False,
            "answer": True,
        }
        result = (
            client.post(
                "/v1/chat/completions",
                headers=headers,
                json={
                    "model": "answer",
                    "messages": [{"role": "user", "content": "After edit"}],
                },
            )
            .raise_for_status()
            .json()
        )
        assert result["model"] == "answer"
        assert result["routing"]["attempts"][0]["model"] == "m"


async def test_alias_authoring(storage, monkeypatch):
    calls = []
    accounts = []

    def upstream(req):
        account = req.headers["authorization"].removeprefix("Bearer fixture-secret-")
        assert account in ("first", "second")
        req.headers["authorization"] = "Bearer fixture-secret"
        if req.method == "POST":
            calls.append(json.loads(req.content))
            accounts.append(account)
            if len(calls) == 1:
                return httpx.Response(503)
        return respond(req)

    monkeypatch.setattr(
        catalog, "provider_transport", lambda *_: httpx.MockTransport(upstream)
    )
    await run_browser(storage, monkeypatch, upstream, check_aliases)
    assert [(c["model"], c["messages"][-1]["content"]) for c in calls] == [
        ("m", "Browser alias check"),
        ("m", "Browser alias check"),
        ("m", "Keep chatting"),
        ("m", "After edit"),
    ]
    assert accounts[0] != accounts[1] == accounts[2]
    assert calls[0] == calls[1]
    assert [m["content"] for m in calls[2]["messages"]] == [
        "Browser alias check",
        "A reply 🦊",
        "Keep chatting",
    ]

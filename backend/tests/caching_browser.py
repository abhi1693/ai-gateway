"""Exercise the exported cache controls with a signed-in account and a real router."""

import json
import subprocess
from pathlib import Path

import httpx
from browser_support import run_browser
from test_playground import PROVIDER, respond

import catalog


def check_cache(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as client:
        assert idp.login(client, "cache-editor", register=True).status_code == 303
        path = "/api/workspace"
        client.headers.update(
            {"origin": origin, "X-CSRF-Token": client.get(path).json()["csrf_token"]}
        )
        client.post(
            path + "/providers/first", json={**PROVIDER, "api_key": "fixture-secret"}
        ).raise_for_status()
        token = (
            client.post(
                path + "/tokens", json={"name": "Tester", "policy": {"models": ["m"]}}
            )
            .raise_for_status()
            .json()["token"]
        )
        for name, alias in (
            ("summarize", {"targets": [{"connection": "first", "model": "m"}]}),
            (
                "limited",
                {
                    "targets": [{"connection": "first", "model": "blocked"}],
                    "published": False,
                    "cache": {"response": {"mode": "deduplicate"}},
                },
            ),
            (
                "live-only",
                {
                    "cache": {"response": {"policy": "on"}},
                    "targets": [{"alias": "limited"}],
                },
            ),
            (
                "web",
                {
                    "published": False,
                    "web_search": "enable",
                    "targets": [{"connection": "first", "model": "blocked"}],
                },
            ),
            (
                "mixed-search",
                {
                    "strategy": "failover",
                    "cache": {"response": {"policy": "on"}, "prompt": {"policy": "on"}},
                    "targets": [
                        {"connection": "first", "model": "m"},
                        {"alias": "web"},
                    ],
                },
            ),
            (
                "nested",
                {
                    "strategy": "failover",
                    "cache": {"response": {"policy": "on"}},
                    "targets": [{"alias": "summarize"}, {"alias": "limited"}],
                },
            ),
        ):
            client.post(
                path + "/aliases/" + name,
                json={"alias": alias, "revision": client.get(path).json()["revision"]},
            ).raise_for_status()
        workspace = client.headers["X-Workspace-ID"]
        root = "/o/" + client.get("/api/account").json()["account"]["id"]
        for page in (root + "/caching", f"{root}/w/{workspace}/caching"):
            assert client.get(page).status_code == 200
        subprocess.run(
            ["node", "tests/caching-browser.cjs"],
            cwd=Path(__file__).resolve().parents[2] / "frontend",
            input=json.dumps(
                {
                    "origin": origin,
                    "workspace": workspace,
                    "organization": client.get("/api/account").json()["account"]["id"],
                    "cookies": dict(client.cookies),
                    "token": token,
                }
            ),
            text=True,
            check=True,
            timeout=110,
        )
        cache = client.get(path + "/caching").json()
        assert cache["account"]["prompt"] == "off"
        assert cache["defaults"]["ttl_seconds"] == 900
        assert cache["connection_id"] == "local"
        assert [c["name"] for c in cache["connections"]] == ["Local"]
        alias = client.get(path).json()["aliases"]["summarize"]["cache"]
        assert alias["response"]["ttl_seconds"] == 3600
        assert alias["response"]["policy"] == "on"
        assert alias["prompt"]["policy"] == "on"


async def test_caching_controls(storage, monkeypatch):
    calls = []

    def upstream(request):
        if request.method == "POST":
            calls.append(json.loads(request.content))
        reply = respond(request)
        if (
            request.method == "POST"
            and calls[-1]["messages"][-1]["content"] == "More results 4"
        ):
            body = reply.json()
            body["choices"][0]["message"][
                "content"
            ] = "<b>Plain text</b> & **Markdown**"
            return httpx.Response(200, json=body)
        return reply

    monkeypatch.setattr(
        catalog, "provider_transport", lambda *_: httpx.MockTransport(upstream)
    )
    await run_browser(storage, monkeypatch, upstream, check_cache)
    assert [body["model"] for body in calls] == ["m"] * 13
    assert [len(body["messages"]) for body in calls[2:8]] == [1, 3, 5, 5, 3, 5]
    assert [body["messages"][-1]["content"] for body in calls[8:]] == [
        f"More results {i}" for i in range(5)
    ]
    assert calls[4] == calls[5]

"""Run the account and per-workspace UI against a fresh schema."""

import json
import subprocess
import time
from decimal import Decimal
from pathlib import Path

import httpx
from browser_support import run_browser
from config.settings import Provider
from conftest import member_workspace
from costs.budgets import interval
from costs.models import CostCall
from storage import database as db
from test_workspace import ISSUER

import catalog

LOCAL = "qwen3:4b-instruct-2507-q4_K_M"


def workspaces(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as c:
        assert idp.login(c, "workspace-owner", register=True).status_code == 303
        first = c.headers["X-Workspace-ID"]
        assert LOCAL in c.get("/api/workspace/models").json()[0]["models"]
        subprocess.run(
            ["node", "tests/account-browser.cjs"],
            cwd=Path(__file__).resolve().parents[2] / "frontend",
            input=json.dumps(
                {
                    "origin": origin,
                    "first": first,
                    "organization": c.get("/api/account").json()["account"]["id"],
                    "cookies": dict(c.cookies),
                }
            ),
            text=True,
            timeout=150,
            check=True,
        )
        items = c.get("/api/account").json()["workspaces"]
        assert len(items) == 1 and items[0]["id"] == first


async def test_account_browser(storage, monkeypatch):
    def offline(request):
        if (
            request.method == "POST"
            and request.url == "https://studio-local.test/api/show"
        ):
            assert json.loads(request.content)["model"] in {
                LOCAL,
                "gemma3:1b",
                "gemma2:2b",
            }
            return httpx.Response(200, json={"capabilities": ["completion"]})
        if (
            request.method == "GET"
            and str(request.url) == "https://studio-local.test/v1/models"
        ):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": LOCAL},
                        {
                            "id": "gemma3:1b",
                            "context_length": 8192,
                            "capabilities": {"structured_outputs": True},
                        },
                        {"id": "gemma2:2b"},
                    ]
                },
            )
        if (
            request.method == "GET"
            and request.url == "https://api.openai.com/v1/models"
        ):
            if (
                request.headers.get("authorization")
                != "Bearer synthetic-for-local-test"
            ):
                return httpx.Response(401, json={"error": "never forward credentials"})
            return httpx.Response(200, json={"data": [{"id": "studio-demo"}]})
        raise AssertionError("Unexpected external request")

    monkeypatch.setattr(
        catalog, "provider_transport", lambda *_: httpx.MockTransport(offline)
    )
    now = time.time()
    async with db.AsyncSession(storage) as session, session.begin():
        who = db.identity(ISSUER, "workspace-owner")
        owner = await member_workspace(session, who)
        owner.registered_at = int(now) - 21 * 86400
        owner.config = {
            **owner.config,
            "providers": {
                "lab": Provider(
                    provider_id="ollama", base_url="https://studio-local.test/v1"
                ).model_dump()
            },
        }
        owner.rules = {"lab": {"gemma2:2b": False}}
        for i, name in enumerate(("Publishing", "Research")):
            session.add(
                db.ApiToken(
                    owner=owner.id,
                    id=f"{i + 1:032x}",
                    digest=db.digest(name),
                    label=name,
                    issued_to=owner.identity,
                    project="_personal",
                    created=int(now) - 3000,
                    policy={"paused": i == 1},
                )
            )
        await session.flush()
        for i in range(90):
            model = ("gpt-5-mini", "gemini-2.5-pro", "grok-4")[i % 3]
            if 4 <= i <= 9:
                model = (
                    "deepseek-chat",
                    "mistral-small",
                    "llama-3.3",
                    "nova-lite",
                    "gpt-4.1-mini",
                    "qwen-plus",
                )[i - 4]
            if i in (2, 11):
                model = LOCAL
            cost = (i % 9 + 1) * 0.006 if i % 3 != 2 else None
            success = i % 13 != 7
            output = (i * 53) % 290 + 50
            prompt = 120 + i * 21
            call = {
                "dispatched": True,
                "model": model,
                "tokens": prompt + output,
                "usage": {
                    "prompt_tokens": prompt,
                    "completion_tokens": output,
                    "prompt_tokens_details": {"cached_tokens": prompt // 3},
                },
                "usage_estimate_usd": cost,
                "latency_ms": 1000 + i * 35,
                "dispatch_ms": 20,
                "status": 200 if success else 502,
                "success": success,
            }
            if model == LOCAL:
                success = i == 2
                call.update(
                    success=success,
                    status=200 if success else 502,
                    tokens=41 if success else None,
                    usage=(
                        {"prompt_tokens": 25, "completion_tokens": 16}
                        if success
                        else None
                    ),
                )
            # Keep the spend fixture in this calendar month even on the first day.
            session.add(
                CostCall(
                    owner=owner.id,
                    token_id=f"{i % 2 + 1:032x}",
                    trace_id=f"{i + 100:032x}",
                    created=max(interval("month", now)[0], now - i * 3600 - 30),
                    ordinal=0,
                    role="answer",
                    provider=(
                        "ollama"
                        if model == LOCAL
                        else ("openai", "gemini", "xai")[i % 3]
                    ),
                    model=model,
                    operation="chat",
                    source="api",
                    channel="local" if model == LOCAL else "api",
                    state=(
                        "local"
                        if model == LOCAL
                        else (
                            "unknown"
                            if cost is None
                            else "reported" if i % 2 else "estimated"
                        )
                    ),
                    usd=Decimal(str(cost)) if cost is not None else None,
                    success=success,
                    outcome="completed" if success else "failed",
                    tokens=call["tokens"],
                    details={},
                )
            )
            session.add(
                db.RequestLog(
                    owner=owner.id,
                    token_id=f"{i % 2 + 1:032x}",
                    trace_id=f"{i + 100:032x}",
                    scope="chat",
                    requested="" + ("draft", "research", "review")[i % 3],
                    created=now - (i if i < 30 else (i - 30) * 3) * 3600 - 30,
                    monitor={
                        "calls": [
                            {
                                "index": 0,
                                "role": "answer",
                                "connection": (
                                    "lab"
                                    if model == LOCAL
                                    else ("primary", "studio", "xai")[i % 3]
                                ),
                                "start_ms": 12,
                            }
                        ],
                        "request_id": f"{1000 + i:016x}",
                    },
                    data={
                        "outcome": "completed" if success else "failed",
                        "status": 200 if success else 502,
                        "total_tokens": call["tokens"],
                        "usage_estimate_usd": cost,
                        "attempts": [call],
                    },
                    delivery={
                        "elapsed_ms": 1045 + i * 35,
                        "status": 200 if success else 502,
                    },
                )
            )
    await run_browser(
        storage,
        monkeypatch,
        offline,
        workspaces,
    )

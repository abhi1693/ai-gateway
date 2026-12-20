"""Run the account and per-workspace UI against a fresh schema."""

import json
import subprocess
import time
from pathlib import Path

import database as db
import httpx
from browser_support import run_browser
from test_workspace import ISSUER


def workspaces(origin, idp):
    with httpx.Client(base_url=origin, trust_env=False) as c:
        assert idp.login(c, "workspace-owner", register=True).status_code == 303
        first = c.headers["X-Workspace-ID"]
        subprocess.run(
            ["node", "tests/account-browser.cjs"],
            cwd=Path(__file__).resolve().parents[2] / "frontend",
            input=json.dumps(
                {"origin": origin, "first": first, "cookies": dict(c.cookies)}
            ),
            text=True,
            timeout=150,
            check=True,
        )
        items = c.get("/api/account").json()["workspaces"]
        assert len(items) == 1 and items[0]["id"] == first


async def test_account_browser(storage, monkeypatch):
    def offline(request):
        raise AssertionError("Unexpected external request")

    now = time.time()
    async with db.AsyncSession(storage) as session, session.begin():
        who = db.identity(ISSUER, "workspace-owner")
        owner = await db.workspace_for_login(session, who, register=True)
        owner.registered_at = int(now) - 21 * 86400
        for i, name in enumerate(("Publishing", "Research")):
            session.add(
                db.ApiToken(
                    owner=owner.id,
                    id=f"{i + 1:032x}",
                    digest=db.digest(name),
                    label=name,
                    issued_to=who,
                    project="_personal",
                    created=int(now) - 3000,
                    policy={"paused": i == 1},
                )
            )
        await session.flush()
        for i in range(90):
            model = ("gpt-5-mini", "gemini-2.5-pro", "grok-4")[i % 3]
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
            session.add(
                db.RequestLog(
                    owner=owner.id,
                    token_id=f"{i % 2 + 1:032x}",
                    trace_id=f"{i + 100:032x}",
                    scope="chat",
                    requested="route/" + ("draft", "research", "review")[i % 3],
                    created=now - (i if i < 30 else (i - 30) * 3) * 3600 - 30,
                    monitor={
                        "calls": [
                            {
                                "index": 0,
                                "role": "answer",
                                "connection": ("primary", "studio", "xai")[i % 3],
                                "start_ms": 12,
                            }
                        ],
                        "request_id": f"{1000 + i:016x}",
                    },
                    data={
                        "outcome": "completed" if success else "failed",
                        "status": 200 if success else 502,
                        "total_tokens": prompt + output,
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
        ["openai", "openrouter", "gemini", "xai"],
        offline,
        workspaces,
    )

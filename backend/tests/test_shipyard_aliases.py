"""Exercise the optional Shipyard policies with local fixtures and no inference."""

import json
import time
from pathlib import Path

import pytest
from config.settings import Settings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference import policies, routing
from inference.pool import Account, Limits, Pool
from inference.service import Router
from protocols import codex_chat
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_routing import CHAT, TRACE, seed

LUNA = "gpt-6-luna"
TERRA = "gpt-6.1-terra"
ASTRA = "gpt-6.3-astra"
CASES = {
    "product-autofill": ([LUNA, TERRA], "low", 30000),
    "product-description": ([LUNA, TERRA], "low", 30000),
    "blog-research": ([TERRA, ASTRA], "high", 240000),
    "blog-drafting": ([ASTRA], "high", 240000),
    "blog-reviewing": ([ASTRA], "xhigh", 240000),
}


@pytest.fixture
def config():
    root = Path(__file__).resolve().parents[2] / "examples" / "shipyard"
    aliases = {f.stem: json.loads(f.read_bytes()) for f in root.glob("shipyard-*.json")}
    assert set(aliases) == {"shipyard-" + task for task in CASES}
    return Settings(
        projects={"app": {"providers": ["codex"]}},
        accounts={"first": {}, "second": {}},
        aliases={
            **aliases,
            "openai": json.loads((root.parent / "openai.json").read_bytes()),
        },
    )


@pytest.mark.parametrize("task", CASES)
def test_shipyard_order_and_permissions(config, task):
    alias = config.aliases["shipyard-" + task]
    order, effort, timeout = CASES[task]
    research = task == "blog-research"
    assert alias.models == order
    assert all(t.alias == "openai" for t in alias.targets)
    assert alias.deadline_ms == timeout
    assert not alias.decision
    assert not alias.evaluator
    assert alias.validate_output
    assert alias.output_schema
    assert not alias.send_schema
    assert alias.require_search == research
    assert alias.max_attempts == alias.max_calls == (2 if research else 1)
    data = {
        "messages": [{"role": "user", "content": "{}"}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"schema": {"type": "object"}},
        },
    }
    if research:
        data["web_search_options"] = {}
    policies.apply(alias, data, config.projects["app"])
    assert data["reasoning_effort"] == effort
    catalogs = {name: {LUNA, TERRA, ASTRA} for name in config.accounts}
    for index, expected in enumerate([*order, None]):
        blocked = dict.fromkeys(catalogs, order[:index])
        rows = routing.rank(
            alias,
            config,
            catalogs,
            {},
            data,
            500,
            4096,
            context=routing.RankingContext(disabled=blocked),
        )
        winners = [c.model for c in rows if c.status == "selected"]
        assert winners == ([expected] if expected else [])


async def test_shipyard_research_validation_and_search_escalation(
    storage, config, monkeypatch
):
    await seed(
        storage, Policy(aliases=[k for k, a in config.aliases.items() if a.published])
    )
    async with AsyncSession(storage) as session, session.begin():
        record = await session.get(db.Workspace, "local")
        assert record is not None
        record.config = config.model_dump()
    accounts = []
    for name in config.accounts:
        account = Account(
            name, "ws://unused", limits=Limits(False), checked=time.monotonic()
        )
        account.cache.models = {LUNA, TERRA, ASTRA}
        account.cache.until = time.monotonic() + 60
        accounts.append(account)
    app = FastAPI()
    app.mount("/", Router(storage, {"local": Pool(accounts, None, False)}))
    calls = []
    answers = []

    async def generate(
        pool, pin, thread, turn, usage, searches, meter, *, image_blocks, quota_caps
    ):
        assert not image_blocks
        assert thread["config"]["web_search"] == "live"
        assert turn["effort"] == "high"
        assert "maxLength" not in turn["outputSchema"]["properties"]["angle"]
        meter.connection = pin
        meter.dispatch()
        calls.append(thread["model"])
        length, searched = answers.pop(0)
        usage.update(prompt_tokens=7, completion_tokens=3, total_tokens=10)
        if searched:
            searches.add("search")
        yield json.dumps(
            {
                "angle": "a" * length,
                "sources": [
                    {
                        "title": "Source",
                        "url": f"https://example.org/{i}",
                        "finding": "Evidence",
                    }
                    for i in range(2)
                ],
                "questions": ["One?", "Two?", "Three?"],
            }
        )

    monkeypatch.setattr(codex_chat, "generate", generate)
    payload = {
        "model": "shipyard-blog-research",
        "messages": [{"role": "user", "content": "Topic"}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "blog_research",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"angle": {"type": "string"}},
                },
            },
        },
    }
    with TestClient(app) as client:

        def send(body):
            return client.post(CHAT, headers=TRACE, json=body)

        assert send(payload).json()["error"]["code"] == "web_search_required"
        payload["web_search_options"] = {}
        assert (
            send({**payload, "model": "shipyard-blog-drafting"}).json()["error"]["code"]
            == "web_search_disabled"
        )
        assert not calls
        for failed, reason in [
            ((501, True), "schema_mismatch"),
            ((500, False), "search_missing"),
        ]:
            calls.clear()
            answers.extend([failed, (500, True)])
            result = send(payload)
            assert result.status_code == 200, result.text
            body = result.json()
            assert calls == [TERRA, ASTRA]
            assert body["model"] == "shipyard-blog-research"
            assert body["web_search_calls"] == 1
            assert body["routing"]["total_tokens"] == 20
            assert [a["validation"] for a in body["routing"]["attempts"]] == [
                reason,
                "passed",
            ]
        calls.clear()
        answers.extend([(540, True), (501, True)])
        result = send(payload)
        assert result.status_code == 502
        assert calls == [TERRA, ASTRA]
        assert result.json()["error"]["code"] == "output_validation_failed"
        assert "choices" not in result.json()

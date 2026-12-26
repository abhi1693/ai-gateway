"""Inspect the actual provider requests and cost receipts using synthetic catalogs."""

import json
import time
from decimal import Decimal

import httpx
import pytest
from catalog_sync import insights
from config.settings import OPENAI_BASE, OPENROUTER_BASE
from costs.models import CostCall
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_alias_execution import AUTH, CHAT, TRACE, make
from test_aliases import setup

CLAUDE = "anthropic/claude-sonnet-4.5"
GPT = "gpt-4o-mini"
HINTS = {"prompt": {"policy": "on", "allow_explicit_writes": True}}
PREFIX = [
    {"role": "system", "content": "Summarize the next page."},
    {"role": "system", "content": "Use short paragraphs."},
]


async def install(
    storage,
    *,
    openai=False,
    anthropic=False,
    hints=HINTS,
    price=False,
    custom=False,
    fallback=False,
    affinity=True,
    child=None,
    model=None,
):
    model = model or (GPT if openai else CLAUDE)
    targets = [{"connection": "a", "model": model}]
    if fallback:
        targets.append({"connection": "b", "model": GPT})
    root = {
        "targets": targets,
        "cache": hints,
        "session_affinity": affinity,
        "strategy": "failover" if fallback else "direct",
    }
    aliases = {"test": root}
    if child:
        aliases["private"] = {"targets": targets, "cache": child}
        root["targets"] = [{"alias": "private"}]
    await setup(storage, aliases)
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        one = {
            "base_url": (
                "https://custom.test/v1"
                if custom
                else OPENAI_BASE if openai else OPENROUTER_BASE
            ),
            "provider_id": "openai" if openai else "openrouter",
        }
        if anthropic:
            one = {
                "base_url": "https://api.anthropic.com/v1",
                "provider_id": "anthropic",
            }
        row.config = {
            **row.config,
            "providers": {
                "a": one,
                "b": {
                    "base_url": OPENAI_BASE if not openai else "https://b.example/v1"
                },
            },
        }
        db.configuration(row)
        s.add(
            db.ApiToken(
                owner="local",
                issued_to="owner",
                project="app",
                digest=db.digest("air_other"),
                id="other",
                label="other",
                policy=Policy().model_dump(),
            )
        )
    async with AsyncSession(storage) as s:
        ws = await s.get(db.Workspace, "local")
    rates = {"input_usd": 3, "output_usd": 15, "cache_read_usd": 0.3}
    if price:
        rates["cache_write_usd"] = 3.75
    await insights.persist(
        storage,
        ws,
        [{"source": "provider/a", "models": {model: "listed"}, "defaults": []}],
        {"a": {model: rates}},
        int(time.time()) + 1,
    )


def upstream(calls, *, fail=False, models=(CLAUDE, GPT, "other")):
    def handle(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": name} for name in models]})
        data = json.loads(request.content)
        calls.append((request.headers, data))
        if fail and len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 2,
                    "total_tokens": 102,
                    "prompt_tokens_details": {
                        "cached_tokens": 30,
                        "cache_write_tokens": 20,
                    },
                },
            },
        )

    return handle


def request(client, page="first", headers=TRACE, prefix=PREFIX, **kw):
    response = client.post(
        CHAT,
        headers=headers,
        json={
            "model": "test",
            "messages": [*prefix, {"role": "user", "content": page}],
            **kw,
        },
    )
    assert response.status_code == 200, response.text
    return response


@pytest.mark.parametrize("openai", [True, False])
async def test_prompt_cache_prefix_session_and_token_isolation(storage, openai):
    await install(storage, openai=openai)
    calls = []
    with TestClient(make(storage, upstream(calls))) as client:
        request(client)
        request(client, "second", headers={**TRACE, "X-AI-Cache": "bypass"})
        request(client, headers={"Authorization": "Bearer air_other"})
        request(client, headers={**TRACE, "X-AI-Prompt-Cache": "bypass"})
        request(client, prefix=[])
        session = {**TRACE, "X-AI-Session": "private_session_value"}
        request(client, headers=session)
        request(client, "new page", headers=session)
        request(client, headers={**TRACE, "X-AI-Evaluation": "true"})
        request(client, headers={**TRACE, "X-AI-Session": "different"})
    key = calls[0][1]["prompt_cache_key"]
    assert key == calls[1][1]["prompt_cache_key"] != calls[2][1]["prompt_cache_key"]
    for index in (3, 4, 7):
        assert "prompt_cache_key" not in calls[index][1]
        assert "x-session-id" not in calls[index][0]
    assert "private_session_value" not in str(calls)

    def session_value(index):
        headers, body = calls[index]
        return body["prompt_cache_key"] if openai else headers["x-session-id"]

    assert key != session_value(5) == session_value(6) != session_value(8)
    for headers, body in calls:
        assert "x-ai-cache" not in headers
        assert "x-ai-prompt-cache" not in headers
        assert ("x-openrouter-cache" in headers) != openai
        if not openai:
            assert headers["x-openrouter-cache"] == "false"
        assert "cache_control" not in json.dumps(body)


@pytest.mark.parametrize(
    "price,permission,child,expected",
    [
        (True, True, None, True),
        (False, True, None, False),
        (True, False, None, False),
        (True, True, {"prompt": {"allow_explicit_writes": False}}, False),
    ],
)
async def test_prompt_cache_write_requires_covered_price_and_consent(
    storage, price, permission, child, expected
):
    await install(
        storage,
        hints={"prompt": {"policy": "on", "allow_explicit_writes": permission}},
        price=price,
        child=child,
    )
    calls = []
    with TestClient(make(storage, upstream(calls))) as c:
        result = request(c)
        body = calls[0][1]
        assert body["messages"][0] == PREFIX[0]
        assert body["messages"][2] == {"role": "user", "content": "first"}
        assert ("cache_control" in json.dumps(body)) == expected
        if expected:
            assert body["messages"][1]["content"] == [
                {
                    "type": "text",
                    "text": PREFIX[1]["content"],
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        trace = result.json()["routing"]
        assert trace["prompt_cache"]["explicit_write"] == expected
        assert (
            trace["attempts"][0]["usage"]["prompt_tokens_details"]["cache_write_tokens"]
            == 20
        )
        async with AsyncSession(storage) as s:
            item = (await s.exec(select(CostCall))).one()
            if price:
                assert item.usd == Decimal("0.000264")
                assert Decimal(item.details["quote"]) > item.usd
            else:
                assert item.state == "partial"
                assert item.usd == Decimal("0.000189")
                assert "Missing text cache write rate" in item.details["reason"]
        activity = c.app.routes[-1].app.cache.activity
        stats = next(iter(activity.values()))
        assert stats.prompt_reads == 30
        assert stats.prompt_writes == 20


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (CLAUDE + "-20260228", True),
        ("anthropic/claude-3.5-sonnet-20260228", True),
        (CLAUDE + "-20260230", False),
        (CLAUDE + "-20269999", False),
    ],
)
async def test_prompt_cache_write_requires_valid_dated_claude_model(
    storage, model, expected
):
    await install(storage, model=model, price=True)
    calls = []
    with TestClient(make(storage, upstream(calls, models=(model,)))) as client:
        result = request(client)
    assert ("cache_control" in json.dumps(calls[0][1])) is expected
    assert result.json()["routing"]["prompt_cache"]["explicit_write"] is expected


@pytest.mark.parametrize("priced", [True, False])
async def test_prompt_cache_partial_costs_never_count_as_savings(storage, priced):
    await install(storage, hints={**HINTS, "response": {"policy": "on"}}, price=priced)
    calls = []
    with TestClient(make(storage, upstream(calls))) as c:
        assert request(c).headers["x-ai-cache-status"] == "MISS"
        assert request(c).headers["x-ai-cache-status"] == "HIT"
        stats = next(iter(c.app.routes[-1].app.cache.activity.values()))
        assert stats.unpriced == int(not priced)
        assert stats.avoided_usd == (Decimal("0.000264") if priced else 0)
        assert len(calls) == 1


async def test_prompt_cache_fallback_does_not_inherit_breakpoint_or_headers(storage):
    await install(storage, price=True, fallback=True)
    calls = []
    with TestClient(make(storage, upstream(calls, fail=True))) as c:
        request(c, headers={**TRACE, "X-AI-Session": "private"})
    assert len(calls) == 2
    first, second = calls
    assert first[0]["x-session-id"]
    assert first[0]["x-openrouter-cache"] == "false"
    assert "cache_control" in json.dumps(first[1])
    assert "cache_control" not in json.dumps(second[1])
    assert second[1]["prompt_cache_key"] != first[0]["x-session-id"]
    assert "x-session-id" not in second[0]
    assert "x-openrouter-cache" not in second[0]


@pytest.mark.parametrize("case", ["off", "custom", "disabled_affinity", "unsupported"])
async def test_prompt_cache_no_unsupported_hints(storage, case):
    await install(
        storage,
        custom=case == "custom",
        hints={} if case == "off" else HINTS,
        affinity=case != "disabled_affinity",
        openai=case == "unsupported",
        model="other" if case == "unsupported" else None,
    )
    calls = []
    with TestClient(make(storage, upstream(calls))) as c:
        request(
            c,
            headers={**AUTH, "X-AI-Session": "session"},
            prefix=[] if case == "disabled_affinity" else PREFIX,
        )
    headers, body = calls[0]
    assert "x-session-id" not in headers
    assert "prompt_cache_key" not in body
    assert "cache_control" not in json.dumps(body)
    assert ("x-openrouter-cache" in headers) == (case in {"off", "disabled_affinity"})


async def test_prompt_cache_binds_provider_identity_after_router_rebuild(storage):
    await install(storage, hints={**HINTS, "response": {"policy": "on"}}, price=True)
    calls = []
    with TestClient(make(storage, upstream(calls))) as c:
        assert request(c).headers["x-ai-cache-status"] == "MISS"
        router = c.app.routes[-1].app
        router.apps.clear()
        assert request(c).headers["x-ai-cache-status"] == "HIT"
        # Reusing a display name cannot carry either layer to a different account.
        async with AsyncSession(storage) as session, session.begin():
            row = await session.get(db.Workspace, "local")
            row.connection_ids = {**row.connection_ids, "a": "8" * 32}
        router.apps.clear()
        assert request(c).headers["x-ai-cache-status"] == "MISS"
        assert calls[0][1]["prompt_cache_key"] != calls[1][1]["prompt_cache_key"]


@pytest.mark.parametrize("recover", [True, False])
async def test_prompt_cache_counts_each_charged_attempt_even_when_validation_fails(
    storage, recover
):
    from test_alias_execution import SCHEMA, VALID
    from test_routing import update_alias

    await install(storage, price=True, fallback=True)
    await update_alias(
        storage, validate_output=True, output_schema=SCHEMA, max_attempts=2
    )
    calls = []
    live = upstream(calls)

    def checked(request):
        response = live(request)
        if request.method != "POST":
            return response
        data = response.json()
        if recover and len(calls) == 2:
            data["choices"][0]["message"]["content"] = VALID
        return httpx.Response(200, json=data)

    with TestClient(make(storage, checked)) as client:
        response = client.post(
            CHAT,
            headers=TRACE,
            json={
                "model": "test",
                "messages": [*PREFIX, {"role": "user", "content": "First page"}],
            },
        )
        assert len(calls) == 2, response.text
        assert response.is_success == recover, response.text
        stats = next(iter(client.app.routes[-1].app.cache.activity.values()))
        assert (stats.prompt_reads, stats.prompt_writes) == (60, 40)


async def test_prompt_cache_accepts_all_text_content_parts(storage):
    await install(storage, openai=True)
    calls = []
    with TestClient(make(storage, upstream(calls))) as client:
        request(client, page=[{"type": "text", "text": "first"}])
        request(client, page=[{"type": "text", "text": "second"}])
    assert len(calls) == 2
    assert calls[0][1]["prompt_cache_key"] == calls[1][1]["prompt_cache_key"]
    assert calls[1][1]["messages"][-1]["content"] == "second"


@pytest.mark.parametrize(
    "price,bypass,write",
    [(True, False, True), (False, False, False), (True, True, False)],
)
async def test_claude_breakpoint_and_usage(storage, price, bypass, write):
    model = "claude-test"
    await install(storage, anthropic=True, model=model, price=price)
    calls = []

    def send(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": model}]})
        assert request.url.path == "/v1/messages"
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 50,
                    "cache_read_input_tokens": 30,
                    "cache_creation_input_tokens": 20,
                    "output_tokens": 2,
                },
            },
        )

    with TestClient(make(storage, send)) as c:
        headers = {**TRACE, "X-AI-Prompt-Cache": "bypass"} if bypass else TRACE
        result = request(c, headers=headers).json()
        assert result["model"] == "test"
        assert result["usage"]["total_tokens"] == 102
        assert ("cache_control" in calls[0]["system"][-1]) == write
        assert "prompt_cache_key" not in calls[0]
        if price:
            async with AsyncSession(storage) as s:
                item = (await s.exec(select(CostCall))).one()
                assert item.usd == Decimal("0.000264")


async def test_session_without_system_instructions_cannot_request_a_paid_write(storage):
    await install(storage, price=True)
    calls = []
    with TestClient(make(storage, upstream(calls))) as client:
        result = request(
            client, prefix=[], headers={**TRACE, "X-AI-Session": "private"}
        )
    hint = result.json()["routing"]["prompt_cache"]
    assert hint["hint"] == "session"
    assert not hint["explicit_write"]
    assert hint["reason"] == "no_system_instruction"
    headers, body = calls[0]
    assert headers["x-session-id"] != "private"
    assert "cache_control" not in json.dumps(body)

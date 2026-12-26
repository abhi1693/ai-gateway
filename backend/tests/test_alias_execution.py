"""Contract and lifecycle regressions using private PostgreSQL fixtures and no live inference."""

import asyncio
import gc
import json
import logging
import weakref

import httpx
import pytest
from api import console
from config.settings import Alias
from fastapi import FastAPI
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference.service import Router
from observability import analytics
from observability.usage import Usage
from protocols import contracts
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_routing import (
    AUTH,
    CHAT,
    DATA,
    TRACE,
    classifier,
    seed,
    seed_intent,
    update_alias,
)

PREVIEW = CHAT + "/validate"
DIRECT = {**DATA, "model": "a/m"}
SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["locale", "credit"],
    "properties": {
        "locale": {"$ref": "#/$defs/code"},
        "credit": {"anyOf": [{"type": "integer", "minimum": 0}, {"type": "null"}]},
    },
    "$defs": {
        "code": {
            "type": "string",
            "pattern": "^[a-z]{2,3}(?:-[a-z0-9]{2,8})*$",
            "maxLength": 35,
        }
    },
    "additionalProperties": False,
}
VALID = '{"locale":"en-us","credit":null}'


def make(storage, handler, logging=False):
    app = FastAPI()
    if logging:
        app.add_middleware(console.RequestLog)
    app.mount(
        "/",
        Router(
            storage,
            transport=(
                handler
                if isinstance(handler, httpx.MockTransport)
                else httpx.MockTransport(handler)
            ),
        ),
    )
    return app


def provider(calls, *answers):
    def send(request):
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "m", "supported_reasoning_efforts": ["low", "high"]},
                        {"id": "n"},
                    ]
                },
            )
        body = json.loads(request.content)
        calls.append(body)
        answer = answers[min(len(calls) - 1, len(answers) - 1)] if answers else VALID
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": answer}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 7,
                    "completion_tokens": 3,
                    "total_tokens": 10,
                    "completion_tokens_details": {"reasoning_tokens": 2},
                },
            },
        )

    return send


def test_validation_subset():
    assert contracts.validate(VALID, SCHEMA)
    assert contracts.validate(VALID.replace("en-us", "INVALID"), SCHEMA) is False
    assert contracts.validate(VALID.replace("null", "true"), SCHEMA) is False
    assert contracts.validate(VALID.replace("null", 'null,"credit":2'), SCHEMA) is False
    assert contracts.validate('{"a":1e990}', None) is False
    assert contracts.validate('{"a":NaN}', None) is False
    assert contracts.validate(
        '{"a":1}',
        {"$defs": {"a/b": {"const": 1}}, "properties": {"a": {"$ref": "#/$defs/a~1b"}}},
    )
    assert not contracts.validate(
        '"a"', {"$defs": {"x": {"type": "string"}}, "$ref": "#/$defs/x", "minLength": 2}
    )
    assert contracts.validate(
        '{"$ref":"https://example.test"}', {"const": {"$ref": "https://example.test"}}
    )


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "https://example.test/schema"},
        {"$defs": {"unused": {"$ref": "file:///secret"}}},
        {"$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}}},
        {"$defs": {"a": {"$ref": "#/$defs/a"}}},
        {"$schema": "https://example.test"},
        {"pattern": r"(x+)\1"},
        {"pattern": "(?=a)"},
        {"pattern": []},
        {"pattern": "(?i)foo"},
        {"pattern": "a" * 257},
        {"type": "not-a-type"},
        {"oneOf": [{"type": "number"}] * 9},
        {"type": "string", "minLength": "5"},
        {"properties": {"a/b~": {"pattern": "[unclosed"}}},
        {"anyOf": [{"items": {"$dynamicRef": "#/"}}]},
        {"$id": "http://something", "properties": {}},
        {"description": "a" * 8200},
        {
            "$defs": {
                str(i): {"anyOf": [{"$ref": "#/$defs/" + str(i + 1)}] * 4}
                for i in range(6)
            }
            | {"6": {"type": "object"}}
        },
    ],
)
def test_schema_safety(schema):
    with pytest.raises(contracts.Issue):
        contracts.compile_schema(schema)
    assert contracts.validate("{}", schema) is None


@pytest.mark.parametrize(
    ("schema", "code", "pointer"),
    [
        (
            {"$defs": {"a/b~": {"$ref": "#/$defs/a~1b~0"}}},
            "recursive_reference",
            "/$defs/a~1b~0/$ref",
        ),
        (
            {"properties": {"a/b": {"items": {"$ref": "#/definitions/missing"}}}},
            "unresolved_reference",
            "/properties/a~1b/items/$ref",
        ),
        (
            {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "definitions": {"x": {"type": "string"}},
                "$ref": "#/definitions/x",
                "minLength": 1,
            },
            "ambiguous_reference",
            "/$ref",
        ),
    ],
)
def test_schema_reference_diagnostics(schema, code, pointer):
    with pytest.raises(contracts.Issue) as exc:
        contracts.compile_schema(schema)
    assert exc.value.detail == {"code": code, "keyword": "$ref", "pointer": pointer}


def test_empty_schema_pattern_matches_any_string():
    schema = {"type": "string", "pattern": ""}
    validator = contracts.compile_schema(schema)
    assert validator.is_valid("hello")
    assert validator.is_valid("")
    assert not validator.is_valid(42)


def test_schema_expansion_counts_repeated_literals_across_branches():
    schema = {
        "$defs": {"x": {"description": "a" * 4000}},
        "allOf": [{"$ref": "#/$defs/x"}] * 8,
    }
    with pytest.raises(contracts.Issue) as exc:
        contracts.compile_schema(schema)
    assert exc.value.detail["code"] == "schema_too_complex"
    schema["allOf"].pop()
    assert contracts.compile_schema(schema).is_valid({})


async def test_validation_work_limit_does_not_report_a_mismatch_or_retry(storage):
    values = {"type": "array", "items": {"enum": list(range(100))}}
    assert contracts.validate("[1,2]", values)
    assert contracts.validate("[100]", values) is False
    oversized = json.dumps([1] * 2000)
    assert contracts.validate(oversized, values) is None
    assert contracts.validate('"' + "ø" * 33000 + '"', {"type": "string"}) is None
    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": "a", "model": m} for m in ("m", "n")],
        max_attempts=2,
        output_schema=values,
    )
    calls = []
    with TestClient(make(storage, provider(calls, oversized, "[1]"))) as c:
        out = c.post(CHAT, headers=TRACE, json=DATA)
        assert out.status_code == 502, out.text
        assert len(calls) == 1, out.text
        attempt = out.json()["routing"]["attempts"][0]
        assert attempt["validation"] == "validation_limit"
        assert attempt["schema_valid"] is None


async def test_preflight_is_scoped_does_not_spend_and_points_at_unsupported_keywords(
    storage,
):
    await seed_intent(storage, Policy(rpm=1, budget=50))
    await update_alias(storage, validate_output=True)
    calls = []
    judge = classifier(calls)

    async def transport(request):
        if request.url.host == "api.typesafe.ai":
            return await judge.handler(request)
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        return provider(calls)(request)

    with TestClient(make(storage, transport)) as c:
        assert c.post(PREVIEW, json=DATA).status_code == 401
        request = {
            **DATA,
            "routing_task": "hi",
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "x", "schema": SCHEMA},
            },
        }
        r = c.post(PREVIEW, headers=AUTH, json=request)
        assert r.status_code == 200, r.text
        plan = r.json()
        assert plan["valid"]
        assert plan["classification_required"]
        assert plan["eligible_candidates"] == 2
        assert plan["validation"]["supported"]
        assert plan["measurement"]["supported"]
        assert plan["generation"]["provider_acceptance"] == "unconfirmed"
        assert "judge" not in r.text
        assert "locale" not in r.text
        request["response_format"]["json_schema"]["schema"] = {
            "properties": {"a/b~": {"$ref": "https://sensitive.example"}}
        }
        r = c.post(PREVIEW, headers=AUTH, json=request)
        assert not r.json()["valid"]
        assert "sensitive" not in r.text
        assert r.json()["validation"]["issue"]["pointer"] == "/properties/a~1b~0/$ref"
        assert c.post(CHAT, headers=AUTH, json=request).status_code == 400
        async with AsyncSession(storage) as s:
            assert not (await s.get(db.ApiToken, db.digest("air_test"))).activity
            assert (await s.exec(db.select(db.RequestLog))).first() is None
        assert not calls
        assert c.post(CHAT, headers=AUTH, json=DATA).status_code == 200
        assert len(calls) == 2


async def test_steps_same_model_effort_and_local_contract(storage):
    await seed(storage, Policy(budget=100, rpm=1))
    await update_alias(
        storage,
        strategy="failover",
        targets=[
            {"connection": "a", "model": "m", "reasoning_effort": "low"},
            {"connection": "a", "model": "m", "reasoning_effort": "high"},
        ],
        validate_output=True,
        output_schema=SCHEMA,
        send_schema=True,
        max_attempts=2,
        checks=[
            {"path": "/locale", "operator": "matches_input", "source": "/expected"}
        ],
    )
    calls = []
    with TestClient(
        make(storage, provider(calls, VALID.replace("en-us", "en"), VALID))
    ) as c:
        body = {
            **DATA,
            "messages": [{"role": "user", "content": '{"expected":"en-us"}'}],
        }
        assert not c.post(
            PREVIEW, headers=AUTH, json={**body, "reasoning_effort": "none"}
        ).json()["valid"]
        r = c.post(CHAT, headers=TRACE, json=body)
        assert r.status_code == 200, r.text
        report = r.json()["routing"]
        assert [a["validation"] for a in report["attempts"]] == [
            "check_failed",
            "passed",
        ]
        assert report["total_tokens"] == 20
        assert report["retries"] == 1
        assert [d["reasoning_effort"] for d in calls] == ["low", "high"]
        assert all(
            d["response_format"]["json_schema"]["schema"] == SCHEMA for d in calls
        )
        assert c.post(
            "/v1/feedback",
            headers=AUTH,
            json={"trace_id": r.headers["x-ai-trace-id"], "accepted": True},
        ).is_success
        report = await analytics.report(storage, "local", "test", 7)
        m = report.metrics
        assert (
            m.requests,
            m.completed,
            m.recovered,
            m.retries,
            m.checked,
            m.invalid,
        ) == (1, 1, 1, 1, 2, 0)
        assert m.accepted == 1
        assert m.tokens_per_accepted == 20
        assert m.reasoning_tokens == 4
        assert m.usd_per_accepted == pytest.approx(20 / 1e6)


async def test_task_id_hybrid_and_private_classifier(storage):
    await seed_intent(storage, Policy())
    await update_alias(
        storage, task_only=True, task_rules={"extract": ["m"]}, reasoning_effort="low"
    )
    calls = []
    with TestClient(make(storage, classifier(calls))) as c:
        assert c.post(CHAT, headers=AUTH, json=DATA).status_code == 400
        result = c.post(CHAT, headers=TRACE, json={**DATA, "task_id": "extract"})
        assert result.is_success, result.text
        assert result.json()["routing"]["task_rule"]
        assert len(calls) == 1
        assert calls[0] != "api.typesafe.ai"
        assert (
            c.post(
                CHAT, headers=AUTH, json={**DIRECT, "task_id": "extract"}
            ).status_code
            == 400
        )
        assert (
            c.post(
                CHAT, headers=AUTH, json={**DATA, "task_id": "unsafe task"}
            ).status_code
            == 400
        )


@pytest.mark.parametrize(
    "case,expected",
    [
        ({"streaming": False}, 403),
        ({"structured_output": "require"}, 400),
        ({"max_total_tokens": 9}, 429),
        ({"strict_limits": True, "max_total_tokens": 100}, 400),
        ({"max_web_operations": 0}, 403),
        ({"max_output_tokens": 3}, 400),
        ({"reasoning_effort": "high"}, 400),
        ({"quota_reserve_pct": 5}, 429),
    ],
)
async def test_run_policy_limits(storage, case, expected):
    await seed(storage, Policy())
    await update_alias(storage, **case)
    request = DATA.copy()
    for k, v in [
        ("streaming", {"stream": True}),
        ("max_web_operations", {"web_search_options": {}}),
        ("max_output_tokens", {"max_completion_tokens": 4}),
        ("reasoning_effort", {"reasoning_effort": "none"}),
    ]:
        if k in case:
            request.update(v)
    calls = []
    with TestClient(make(storage, provider(calls))) as client:
        result = client.post(CHAT, headers=TRACE, json=request)
        assert result.status_code == expected, result.text
        assert len(calls) == int(case.get("max_total_tokens") == 9)
        assert "en-us" not in result.text


async def test_direct_trace_feedback_idempotency_and_logs(storage, caplog):
    await seed(storage, Policy())
    calls = []
    caplog.set_level(logging.INFO, logger="router")
    with TestClient(make(storage, provider(calls), logging=True)) as c:
        payload = {
            **DIRECT,
            "messages": [{"role": "user", "content": "sensitive-body"}],
        }
        headers = {**TRACE, "Idempotency-Key": "secret-key"}
        result = c.post(CHAT + "?code=sensitive-url", headers=headers, json=payload)
        assert result.is_success, result.text
        trace = result.headers["x-ai-trace-id"]
        assert result.json()["routing"]["total_tokens"] == 10
        rejected = c.post(CHAT, headers=headers, json=payload)
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "duplicate_request"
        assert len(calls) == 1
        assert c.post(
            "/v1/feedback",
            headers=AUTH,
            json={"trace_id": trace, "accepted": False, "reason": "incorrect_facts"},
        ).is_success
        r = c.get("/v1/traces", headers=AUTH)
        assert r.json()["quality"][0]["accepted"] == 0
        events = " ".join(
            record.message for record in caplog.records if record.name == "router"
        )
        assert "dispatch" in events
        assert "tokens=10" in events
        assert "duplicate_request" in events
        assert all(
            secret not in events + r.text
            for secret in (
                "sensitive-body",
                "sensitive-url",
                "secret-key",
                "air_test",
                "en-us",
            )
        )
    with TestClient(make(storage, provider(calls))) as restarted:
        assert restarted.post(CHAT, headers=headers, json=payload).status_code == 409
        assert len(calls) == 1


async def test_declined_and_unknown_dispatch_usage(storage):
    await seed(storage, Policy(budget=100))
    calls = []
    with TestClient(
        make(
            storage,
            provider(
                calls,
                httpx.Response(429, headers={"Retry-After": "18"}),
                httpx.Response(500),
            ),
        )
    ) as c:
        limited = c.post(CHAT, headers=AUTH, json=DIRECT)
        assert limited.status_code == 429
        assert limited.headers["Retry-After"] == "18"
        assert c.post(CHAT, headers=AUTH, json=DIRECT).status_code == 502
        rejected = c.post(CHAT, headers=AUTH, json=DIRECT)
        assert rejected.json()["error"]["code"] == "token_budget_exhausted"
        assert 0 < int(rejected.headers["Retry-After"]) <= 31 * 86400
        assert len(calls) == 2


@pytest.mark.parametrize("count_request", [False, True])
def test_usage_settlement_across_utc_midnight(monkeypatch, count_request):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from identity import token_policy

    midnight = datetime(2026, 12, 2, tzinfo=UTC).timestamp()
    monkeypatch.setattr(token_policy, "time", SimpleNamespace(time=lambda: midnight))
    meter = SimpleNamespace(started=midnight - 1, sent=True)
    today = {"window": "2026-12-02", "tokens": 4}
    activity = {
        "day": today.copy(),
        "month": {"window": "2026-12", "tokens": 10, "unreported": 1},
    }
    token_policy.update_usage(activity, meter, 7, count_request=count_request)
    assert activity["day"] == today
    expected = {"window": "2026-12", "tokens": 17, "unreported": 1}
    if count_request:
        expected["requests"] = 1
    assert activity["month"] == expected


def test_retry_after_uses_utc_calendar_boundaries():
    from datetime import UTC, datetime

    from identity.token_policy import until_reset

    for year, month, days in ((2024, 2, 29), (2025, 2, 28), (2026, 12, 31)):
        now = datetime(year, month, 1, 23, 59, 59, tzinfo=UTC).timestamp() + 0.5
        assert until_reset("day", now) == 1
        assert until_reset("month", now) == 1 + (days - 1) * 86400


async def test_alias_retry_after_waits_for_earliest_recovered_connection(storage):
    import time

    await seed(storage, Policy())
    now = int(time.time())
    async with AsyncSession(storage) as s, s.begin():
        for name, seconds in (("a", 900), ("b", 300)):
            s.add(
                db.ConnectionUsage(
                    name=name,
                    owner="local",
                    activity={
                        "quota": {
                            "model": "m",
                            "checked_at": now,
                            "windows": [
                                {"remaining": 0, "resets_at": now + 60},
                                {"used_percent": 100, "resets_at": now + seconds},
                            ],
                        }
                    },
                )
            )
    calls = []
    with TestClient(make(storage, provider(calls))) as c:
        request = c.post(CHAT, headers=AUTH, json=DATA)
        assert request.status_code == 429
        assert not calls
        assert 295 <= int(request.headers["Retry-After"]) <= 300


def test_usage_update_accepts_pairs_and_keyword_overrides():
    usage = Usage()
    usage.update([("input_tokens", 1), ("output_tokens", 3)], input_tokens=5)
    assert usage["total_tokens"] == 8


def test_usage_merges_cumulative_aliases_and_detail_counters():
    usage = Usage()
    usage.update(
        input_tokens=4,
        output_tokens=2,
        input_tokens_details={"cached_tokens": 1, "cache_creation_tokens": 2},
        output_tokens_details={"reasoning_tokens": 1},
    )
    usage.update(
        prompt_tokens=3,
        completion_tokens=5,
        prompt_tokens_details={"cached_tokens": 2, "cache_write_tokens": 4},
        completion_tokens_details={"reasoning_tokens": 3},
    )
    assert usage["prompt_tokens"] == 4
    assert usage["input_tokens"] == 4
    assert usage["completion_tokens"] == 5
    assert usage["output_tokens"] == 5
    assert usage["total_tokens"] == 9
    assert usage["prompt_tokens_details"] == {
        "cached_tokens": 2,
        "cache_write_tokens": 4,
    }
    assert usage["completion_tokens_details"] == {"reasoning_tokens": 3}


def test_monotonic():
    usage = Usage()
    usage.update(
        prompt_tokens=7,
        completion_tokens=3,
        total_tokens=10,
        prompt_tokens_details={"cached_tokens": 5},
    )
    usage.update(
        prompt_tokens=4,
        completion_tokens=2,
        total_tokens=6,
        prompt_tokens_details={"cached_tokens": 2},
    )
    usage.update(
        prompt_tokens=True, output_tokens=-1, total_tokens=10**20, arbitrary="ignored"
    )
    assert usage == {
        "prompt_tokens": 7,
        "completion_tokens": 3,
        "total_tokens": 10,
        "prompt_tokens_details": {"cached_tokens": 5},
    }


@pytest.mark.parametrize("allow,stream", [(True, False), (True, True), (False, False)])
async def test_optional_evaluation_charged_and_scoped(storage, allow, stream):
    await seed(
        storage,
        Policy(rpm=1, budget=100, connections=None if allow else ["provider/a"]),
    )
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": "a", "model": m} for m in ("m", "n")],
        evaluator={"connection": "b", "model": "m", "criteria": "No speculation."},
        streaming=True,
        max_attempts=2,
    )
    calls = []
    with TestClient(
        make(
            storage,
            provider(
                calls, "vetoed answer", '{"accepted":false}', VALID, '{"accepted":true}'
            ),
        )
    ) as c:
        body = (
            {**DATA, "stream": True, "stream_options": {"include_usage": True}}
            if stream
            else DATA
        )
        r = c.post(CHAT, headers=AUTH if stream else TRACE, json=body)
        if not allow:
            assert r.status_code == 403
            assert not calls
            return
        assert r.is_success, r.text
        assert len(calls) == 4
        if stream:
            assert "vetoed answer" not in r.text
            answer, usage = [
                json.loads(line[6:])
                for line in r.iter_lines()
                if line.startswith("data: {")
            ]
            assert answer["choices"][0]["delta"]["content"] == VALID
            assert usage["usage"]["total_tokens"] == 10
            assert r.text.rstrip().endswith("data: [DONE]")
        else:
            trace = r.json()["routing"]
            assert [a["role"] for a in trace["auxiliary"]] == ["evaluator", "evaluator"]
            assert trace["total_tokens"] == 40
            assert trace["attempts"][0]["validation"] == "evaluation_failed"
            assert "No speculation." not in json.dumps(trace)
        assert (
            await analytics.report(storage, "local", "test", 7)
        ).metrics.evaluator_tokens == 20


async def test_shared_lease_and_release_across_replicas(storage):
    await seed(storage, Policy())
    await update_alias(storage, concurrency=1)
    started = asyncio.Event()
    resume = asyncio.Event()
    handler = provider([])

    async def upstream(req):
        if req.method == "POST":
            started.set()
            await resume.wait()
        return handler(req)

    def client():
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=make(storage, upstream)),
            base_url="https://local",
            headers=AUTH,
        )

    async with client() as first, client() as other:
        task = asyncio.create_task(first.post(CHAT, json=DATA))
        try:
            await asyncio.wait_for(started.wait(), 5)
            r = await other.post(CHAT, json=DATA)
            assert r.status_code == 429
            assert r.json()["error"]["code"] == "alias_busy"
        finally:
            resume.set()
            assert (await task).is_success
        assert (await other.post(CHAT, json=DATA)).is_success


@pytest.mark.parametrize(
    "batch,deadline_ms,lease_seconds",
    [(False, None, 3660), (True, None, 90060), (True, 1501, 62), (False, 1000, 61)],
)
def test_execution_lease_covers_deadline(batch, deadline_ms, lease_seconds):
    from types import SimpleNamespace

    from fastapi import Request
    from inference.execution import Execution

    request = Request(
        {
            "type": "http",
            "headers": [],
            "batch_job": batch,
            "token_meter": SimpleNamespace(revision=1),
        }
    )
    alias = Alias(targets=[{"connection": "a", "model": "m"}], deadline_ms=deadline_ms)
    run = Execution(request, alias, DATA, None, None)
    assert run.lease_seconds == lease_seconds


def test_alias_budget_distinguishes_missing_usage_from_zero():
    from types import SimpleNamespace

    from fastapi import Request
    from inference.execution import Execution

    request = Request(
        {"type": "http", "headers": [], "token_meter": SimpleNamespace(revision=1)}
    )
    alias = Alias(
        targets=[{"connection": "a", "model": "m"}],
        max_total_tokens=10,
        max_tokens_per_call=8,
    )
    run = Execution(request, alias, DATA, None, None)
    answer = {"dispatched": True}
    run.report["attempts"] = [answer, {"dispatched": False}]
    run.report["auxiliary"] = [{"dispatched": True, "tokens": 2, "estimated_usd": 0.01}]

    assert run.budget_error() == "alias_usage_unknown"
    assert run.cost() == float("inf")
    answer.update(tokens=0, estimated_usd=0)
    assert run.budget_error() is None
    assert run.cost() == 0.01
    answer["tokens"] = 8
    assert run.budget_error() is None
    assert run.budget_error(calls_needed=1) == "alias_token_limit"
    answer["tokens"] = 9
    assert run.budget_error() == "call_token_limit"


async def test_deadline_cancels_and_accounts_before_output(storage):
    await seed(storage, Policy(budget=100))
    # Discovery and admission share this deadline. Let them complete even on a
    # cold runner so cancellation happens during the blocked provider request.
    await update_alias(storage, deadline_ms=2000)
    stopped = asyncio.Event()

    async def upstream(req):
        if req.method == "POST":
            try:
                await asyncio.sleep(5)
            finally:
                stopped.set()
        return provider([])(req)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, upstream)),
        base_url="https://local",
        headers=AUTH,
    ) as c:
        r = await c.post(CHAT, headers=TRACE, json=DATA)
        assert r.status_code == 504
        assert stopped.is_set()
        assert r.json()["error"]["code"] == "alias_deadline_exceeded"
        routing = r.json()["routing"]
        assert routing["status"] == 504
        assert routing["outcome"] == "deadline"
        assert (await c.post(CHAT, json=DIRECT)).status_code == 429
        saved = (await c.get("/v1/traces")).json()["data"][0]
        assert saved["outcome"] == "deadline"
        assert saved["trace_id"] == routing["trace_id"] == r.headers["x-ai-trace-id"]


async def test_revisions_do_not_replace_grants(storage):
    rev = await seed(storage, Policy())
    original = (await analytics.report(storage, "local", "test", 7)).versions[0]
    updated = Alias(targets=[{"connection": "a", "model": "n"}])
    await db.mutate(
        storage, "local", "update_alias", name="test", revision=rev, alias=updated
    )
    versions = (await analytics.report(storage, "local", "test", 7)).versions
    assert len(versions) == 2
    assert versions[1].alias == original.alias
    with pytest.raises(db.ConnectionConflict):
        await db.mutate(
            storage,
            "local",
            "update_alias",
            name="test",
            revision=rev,
            alias=original.alias,
        )
    await db.mutate(
        storage,
        "local",
        "update_alias",
        name="test",
        revision=rev + 1,
        alias=original.alias,
    )
    assert (
        await analytics.report(storage, "local", "test", 7)
    ).policy_id == original.policy_id


async def test_capabilities_apply_alias_denials_and_preflight_buffering(storage):
    await seed(storage, Policy())
    await update_alias(
        storage, streaming=False, web_search="deny", structured_output="deny"
    )
    with TestClient(make(storage, provider([]))) as c:
        result = c.options(CHAT, headers=AUTH, params={"model": "test"}).json()
        for variant in result["variants"]:
            assert not set(variant["parameters"]) & {
                "stream",
                "stream_options",
                "response_format",
                "web_search_options",
            }
        await update_alias(
            storage,
            streaming=True,
            targets=[{"connection": "a", "model": "m"}],
            max_total_tokens=30,
        )
        body = c.post(PREVIEW, headers=AUTH, json={**DATA, "stream": True}).json()
        assert body["valid"]
        assert body["delivery"] == "buffered"


async def test_circuit_breaker_does_not_block_another_member(storage):
    await seed(storage, Policy())
    calls = []
    responses = provider(calls, *([httpx.Response(503)] * 3), VALID)
    hosts = []

    def upstream(request):
        if request.method == "POST":
            hosts.append(request.url.host)
        return responses(request)

    with TestClient(make(storage, upstream)) as c:
        target = {**DATA, "model": "a/m"}
        for _ in range(3):
            assert c.post(CHAT, headers=AUTH, json=target).status_code == 502
        rejected = c.post(CHAT, headers=AUTH, json=target)
        assert rejected.status_code == 503
        assert rejected.json()["error"]["code"] == "provider_cooling_down"
        assert 0 < int(rejected.headers["retry-after"]) <= 30
        assert c.post(CHAT, headers=AUTH, json={**DATA, "model": "b/m"}).is_success
        assert c.post(CHAT, headers=AUTH, json=DATA).is_success
    assert hosts == ["a.example"] * 3 + ["b.example"] * 2


async def test_shared_connections_isolate_owner_revision_and_cookies(monkeypatch):
    from contextlib import AsyncExitStack

    from providers import endpoints

    seen = []

    def send(request):
        assert "cookie" not in request.headers
        return httpx.Response(200, headers={"set-cookie": "session=example"})

    def create(*args):
        t = httpx.MockTransport(send)
        seen.append(t)
        return t

    monkeypatch.setattr(endpoints, "provider_transport", create)
    sockets = endpoints.Connections()
    for k in (("one", 1), ("one", 1), ("one", 2), ("two", 2)):
        async with AsyncExitStack() as stack:
            borrowed = sockets.borrow(stack, k, None, None)
            async with httpx.AsyncClient(transport=borrowed) as client:
                await client.get("https://example.test/v1")
                assert "session" in client.cookies
    assert len(seen) == 3
    await sockets.close()
    assert not sockets.entries


async def test_preview_apply_export_and_conflict(storage, monkeypatch, capsys):
    import io
    import sys

    import manage

    rev = await seed(storage, Policy())
    monkeypatch.setattr(db, "engine", lambda: storage)

    async def command(cmd, *args, body=""):
        monkeypatch.setattr(
            sys, "argv", ["manage", "--workspace", "local", cmd, "test", *args]
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO(body))
        await manage.main()
        return json.loads(capsys.readouterr().out)

    original = await command("export-alias")
    assert [t["connection"] for t in original["targets"]] == [
        "a",
        "b",
    ]
    assert "credentials" not in original
    proposed = json.dumps({**original, "description": "A revised alias"})
    opts = ["--revision", str(rev)]
    preview = await command("apply-alias", *opts, body=proposed)
    assert preview["change"] == "update"
    assert not preview["applied"]
    assert await command("export-alias") == original
    with pytest.raises(SystemExit):
        await command(
            "apply-alias",
            *opts,
            "--apply",
            body='{"targets":[{"connection":"missing","model":"m"}]}',
        )
    saved = await command("apply-alias", *opts, "--apply", body=proposed)
    assert saved["applied"]
    assert saved["revision"] == rev + 1
    with pytest.raises(SystemExit):
        await command("apply-alias", *opts, "--apply", body=proposed)
    repeated = await command(
        "apply-alias", "--revision", str(rev + 1), "--apply", body=proposed
    )
    assert repeated["change"] == "unchanged"
    assert not repeated["applied"]
    assert (await analytics.report(storage, "local", "test", 7)).policy_id == saved[
        "policy_id"
    ]


def test_workspace_trial_runs_as_selected_token_and_excludes_practice_traffic(storage):
    from api.workspace import workspace_app
    from identity.auth import Login
    from test_workspace import ISSUER, ORIGIN, PROVIDER, IdP

    calls = []
    idp = IdP()
    api = workspace_app(
        storage,
        Login(issuer=ISSUER, origin=ORIGIN, client_id="client"),
        httpx.MockTransport(idp),
        router=Router(storage, transport=httpx.MockTransport(provider(calls))),
    )
    path = "/api/workspace/aliases/replay"
    evaluate = path + "/evaluate"
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
        assert c.get(path + "/report").status_code == 401

        def login(name):
            assert idp.login(c, name, register=True).status_code == 303
            return {
                "origin": ORIGIN,
                "X-CSRF-Token": c.get("/api/workspace").json()["csrf_token"],
            }

        def setup(h):
            assert c.post(
                "/api/workspace/providers/primary",
                headers=h,
                json={**PROVIDER, "api_key": "user-secret"},
            ).is_success
            token = c.post(
                "/api/workspace/tokens", headers=h, json={"name": "tester"}
            ).json()
            rev = c.get("/api/workspace").json()["revision"]
            result = c.post(
                path,
                headers=h,
                json={
                    "alias": {"targets": [{"connection": "primary", "model": "m"}]},
                    "revision": rev,
                },
            )
            assert result.is_success, result.text
            return token["id"], result.json()["revision"]

        h = login("user")
        key, rev = setup(h)
        case = {
            "token_id": key,
            "target": "replay",
            "request": {"messages": [{"role": "user", "content": "input-private"}]},
            "expected_json": json.loads(VALID),
            "revision": rev,
        }
        assert c.post(evaluate, json=case).status_code == 403
        preview = c.post(evaluate, json=case, headers=h)
        assert preview.is_success, preview.text
        assert preview.json()["accepted"], preview.text
        assert not calls, preview.text
        assert not preview.json()["executed"]
        for change, status in (
            ({"revision": rev - 1}, 409),
            ({"token_id": "other"}, 403),
            ({"target": "other"}, 400),
        ):
            assert (
                c.post(
                    evaluate, json={**case, **change, "execute": True}, headers=h
                ).status_code
                == status
            )
        result = c.post(evaluate, json={**case, "execute": True}, headers=h)
        assert result.is_success, result.text
        assert result.json()["accepted"]
        assert result.json()["tokens"] == 10
        assert len(calls) == 1
        assert "input-private" not in result.text
        assert "en-us" not in result.text
        report = c.get(path + "/report")
        assert report.headers["cache-control"] == "no-store"
        assert report.json()["metrics"]["requests"] == 0
        assert len(report.json()["recent"]) == 1
        # A direct baseline cannot receive alias-only fields, but its output
        # must pass the exact same case-level schema to count as accepted.
        direct = {
            **case,
            "target": "primary/m",
            "execute": True,
            "request": {
                **case["request"],
                "task_id": "extract",
                "routing_task": "Extract fields",
                "validation_schema": {"properties": {"locale": {"const": "de"}}},
            },
        }
        baseline = c.post(evaluate, json=direct, headers=h)
        assert baseline.is_success
        assert not baseline.json()["accepted"]
        assert len(calls) == 2
        assert not calls[-1].keys() & {"task_id", "routing_task", "validation_schema"}
        direct["request"]["validation_schema"] = {"$ref": "https://example.test"}
        blocked = c.post(evaluate, json=direct, headers=h)
        assert not blocked.json()["executed"]
        assert blocked.json()["error"] == "unsupported_evaluation_schema"
        direct["request"]["max_total_tokens"] = 50
        assert c.post(evaluate, json=direct, headers=h).status_code == 400
        assert len(calls) == 2
        h = login("someone-else")
        assert c.get(path + "/report").status_code == 404
        _, second_rev = setup(h)
        assert (
            c.post(
                evaluate,
                json={**case, "execute": True, "revision": second_rev},
                headers=h,
            ).status_code
            == 403
        )
        assert len(calls) == 2


async def test_token_restricted_to_named_aliases_cannot_bypass_via_direct_or_reused_name(
    storage,
):
    from test_routing import config

    p = Policy(aliases=["test"])
    cfg = config()
    p.validate_access(cfg, "app")
    assert p.restricted()
    for invalid in (
        Policy(aliases=[]),
        Policy(aliases=["other"]),
        Policy(aliases=["test", "test"]),
    ):
        with pytest.raises(ValueError):
            invalid.validate_access(cfg, "app")
    rev = await seed(storage, p)
    calls = []
    with TestClient(make(storage, provider(calls))) as c:
        assert [m["id"] for m in c.get("/v1/models", headers=AUTH).json()["data"]] == [
            "test"
        ]
        assert c.get("/v1/models?purpose=decision", headers=AUTH).status_code == 403
        assert c.options("/v1/systemone", headers=AUTH).status_code == 403
        assert c.options(CHAT, headers=AUTH).json()["model_patterns"] == ["<alias>"]
        for model in ("a/m", "b/m", "other"):
            assert (
                c.options(CHAT, params={"model": model}, headers=AUTH).status_code
                == 403
            )
            for path in (PREVIEW, CHAT):
                assert (
                    c.post(
                        path, json={**DATA, "model": model}, headers=AUTH
                    ).status_code
                    == 403
                )
        assert not calls
        assert c.post(CHAT, json=DATA, headers=AUTH).is_success
        await db.mutate(storage, "local", "delete_alias", name="test", revision=rev)
        await db.mutate(
            storage,
            "local",
            "create_alias",
            name="test",
            alias=cfg.aliases["test"],
            revision=rev + 1,
        )
        assert not c.get("/v1/models", headers=AUTH).json()["data"]
        assert c.post(CHAT, json=DATA, headers=AUTH).status_code == 403
        assert len(calls) == 1


async def test_alias_only_token_permits_internal_classifier_and_evaluator(storage):
    await seed_intent(storage, Policy(aliases=["test"]))
    await update_alias(
        storage,
        evaluator={"model": "m", "connection": "b", "criteria": "Must be clear"},
    )
    calls = []
    judge = classifier(calls)
    answers = []
    respond = provider(answers, VALID, '{"accepted":true}')

    async def transport(request):
        return (
            await judge.handler(request)
            if request.url.host == "api.typesafe.ai"
            else respond(request)
        )

    with TestClient(make(storage, transport)) as c:
        result = c.post(CHAT, headers=TRACE, json=DATA)
        assert result.is_success, result.text
        assert [a["role"] for a in result.json()["routing"]["auxiliary"]] == [
            "classifier",
            "evaluator",
        ]
        assert len(answers) == 2


async def test_availability_shares_only_before_dispatch(storage, monkeypatch):
    from inference import routing
    from sqlalchemy.ext.asyncio import AsyncConnection

    rev = await seed(storage, Policy())
    cache = routing.Snapshots()
    key = ("local", rev, ("a",))
    started = asyncio.Event()
    release = asyncio.Event()
    execute = AsyncConnection.execute
    reads = 0

    async def hold_first(connection, statement, *args, **kwargs):
        nonlocal reads
        result = await execute(connection, statement, *args, **kwargs)
        if statement is routing.AVAILABILITY:
            reads += 1
            if reads == 1:
                started.set()
                await release.wait()
        return result

    monkeypatch.setattr(AsyncConnection, "execute", hold_first)
    first, second = [
        asyncio.create_task(cache._availability(storage, key)) for _ in range(2)
    ]
    try:
        await asyncio.wait_for(started.wait(), 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        async with AsyncSession(storage) as session, session.begin():
            session.add(
                db.ConnectionUsage(
                    owner="local", name="a", activity={"quota": {"model": "new"}}
                )
            )
        fresh, _ = await asyncio.wait_for(cache._availability(storage, key), 5)
        assert fresh["a"]["model"] == "new"
    finally:
        release.set()
    original, _ = await second
    assert not original.get("a")
    assert reads == 2
    assert not cache.pending_reads


async def test_availability_retries_failed_checkout():
    from inference import routing

    class Offline:
        attempts = 0

        def connect(self):
            self.attempts += 1
            raise ConnectionError

    cache = routing.Snapshots()
    engine = Offline()
    key = ("local", 1, ("a",))
    for _ in range(2):
        with pytest.raises(ConnectionError):
            await cache._availability(engine, key)
    assert engine.attempts == 2
    assert not cache.pending_reads


async def test_concurrent_snapshot_refresh_coalesces_and_reads_current_quota(
    storage, monkeypatch
):
    from identity.token_policy import Meter
    from inference import routing

    rev = await seed(storage, Policy())
    async with AsyncSession(storage) as s:
        meter = Meter(storage, await s.get(db.ApiToken, db.digest("air_test")), rev)
    loads = []
    original = routing.snapshot

    def load(*args):
        loads.append(1)
        return original(*args)

    monkeypatch.setattr(routing, "snapshot", load)
    cache = routing.Snapshots()
    await asyncio.gather(*[cache.get(meter, ["a"], {}) for _ in range(6)])
    async with AsyncSession(storage) as s, s.begin():
        s.add(
            db.ConnectionUsage(
                owner="local",
                name="a",
                activity={"quota": {"model": "m", "checked_at": 1}},
            )
        )
    assert (await cache.get(meter, ["a"], {}))["a"]["quota"]["model"] == "m"
    assert len(loads) == 1
    await update_alias(storage, description="New revision")
    with pytest.raises(routing.HTTPException) as stale:
        await cache.get(meter, ["a"], {})
    assert stale.value.status_code == 409


@pytest.mark.parametrize(
    "limit,searches,observed,interrupt,code",
    [
        (1, None, 2, True, "web_operation_limit"),
        (2, None, 2, False, "web_operation_limit"),
        (3, None, 4, True, "web_operation_limit"),
        (4, None, 4, False, "output_validation_failed"),
        (5, 1, 2, False, "search_limit"),
    ],
)
async def test_codex_operation_budget_is_shared_across_attempts(
    storage, monkeypatch, limit, searches, observed, interrupt, code
):
    import time

    from config.settings import Settings
    from inference.pool import Account, Limits, Pool
    from protocols import codex_chat

    await seed(storage, Policy())
    config = Settings(
        accounts={"sub": {}},
        projects={"app": {"providers": ["codex"]}},
        features={"sub": {"defaults": {"web_search": True}}},
        aliases={
            "test": {
                "strategy": "failover",
                "targets": [{"connection": "sub", "model": m} for m in ("m", "n")],
                "web_search": "enable",
                "require_search": True,
                "max_web_operations": limit,
                "max_attempts": 2,
                "output_schema": SCHEMA,
            }
        },
    )
    async with AsyncSession(storage) as s, s.begin():
        record = await s.get(db.Workspace, "local")
        assert record is not None
        record.config = config.model_dump()
    sub = Account("sub", "ws://local", limits=Limits(False), checked=time.monotonic())
    sub.cache.models = {"m", "n"}
    sub.cache.until = time.monotonic() + 60
    pool = Pool([sub], None, False)
    actions = []

    class Worker:
        def __init__(self, *args, **kwargs):
            self.queue = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def recv(self):
            return await self.queue.get()

        def event(self, method, **values):
            self.queue.put_nowait(
                json.dumps(
                    {
                        "method": method,
                        "params": {"threadId": "t", "turnId": "u", **values},
                    }
                )
            )

        async def send(self, raw):
            msg = json.loads(raw)
            method = msg["method"]
            actions.append(method)
            if method in ("initialized", "turn/interrupt"):
                return
            reply = {}
            if method == "thread/start":
                reply = {
                    "activePermissionProfile": {"id": msg["params"]["permissions"]},
                    "thread": {"id": "t"},
                }
            if method == "turn/start":
                reply = {"turn": {"id": "u"}}
            self.queue.put_nowait(json.dumps({"id": msg["id"], "result": reply}))
            if method == "turn/start":
                self.event(
                    "thread/tokenUsage/updated",
                    tokenUsage={
                        "total": {"inputTokens": 6, "outputTokens": 2, "totalTokens": 8}
                    },
                )
                for kind in ("search", "openPage"):
                    for phase in ("started", "completed"):
                        self.event(
                            "item/" + phase,
                            item={
                                "type": "webSearch",
                                "id": kind,
                                "action": {"type": kind},
                            },
                        )
                self.event(
                    "item/completed",
                    item={
                        "id": "answer",
                        "type": "agentMessage",
                        "phase": "final_answer",
                        "text": "{}",
                    },
                )
                self.event("turn/completed", turn={"id": "u", "status": "completed"})

    monkeypatch.setattr(codex_chat, "connect", Worker)
    api = FastAPI()
    api.mount("/", Router(storage, {"local": pool}))
    with TestClient(api) as c:
        body = {**DATA, "max_searches": searches} if searches else DATA
        res = c.post(CHAT, headers=TRACE, json=body)
        assert res.json()["error"]["code"] == code, res.text
        assert ("turn/interrupt" in actions) is interrupt
        assert actions.count("turn/start") == (1 if limit <= 2 or searches else 2)
        data = c.get("/v1/traces", headers=AUTH).json()["data"][0]
        assert sum(a["web_operations"] for a in data["attempts"]) == observed
        assert data["total_tokens"] == actions.count("turn/start") * 8
        assert not sub.active


@pytest.mark.parametrize("cache_traffic", [False, True])
async def test_canary_sticks_to_one_path_and_pauses_for_a_regression(
    storage, cache_traffic
):
    import time

    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="canary",
        trial_percent=50,
        targets=[{"connection": "a", "model": m} for m in ("m", "n")],
    )
    calls = []
    with TestClient(make(storage, provider(calls))) as c:
        examples = {}
        for i in range(30):
            body = {
                **DATA,
                "messages": [{"role": "user", "content": "private-" + str(i)}],
            }
            plan = c.post(PREVIEW, headers=AUTH, json=body).json()
            examples[plan["variant"]] = body
            if len(examples) == 2:
                break
        assert set(examples) == {"control", "candidate"}
        assert not calls
        for which, body in examples.items():
            for _ in range(2):
                result = c.post(CHAT, headers=TRACE, json=body)
                assert result.is_success, result.text
                assert result.json()["routing"]["variant"] == which
                assert result.json()["model"] == "test"
                assert result.json()["routing"]["attempts"][0]["model"] == (
                    "n" if which == "candidate" else "m"
                )
        assert len(calls) == 4
        report = await analytics.report(storage, "local", "test", 7)
        assert (
            report.variants["control"].requests
            == report.variants["candidate"].requests
            == 2
        )
        async with AsyncSession(storage) as s, s.begin():
            source = (await s.exec(db.select(db.RequestLog))).first()
            for i in range(40):
                control = i % 2 == 0
                data = {
                    **source.data,
                    "variant": "control" if control else "candidate",
                    "feedback": {"accepted": control},
                }
                s.add(
                    db.RequestLog(
                        owner="local",
                        token_id=source.token_id,
                        scope=source.scope,
                        requested="test",
                        trace_id=f"{i:032x}",
                        created=time.time() - i,
                        data=data,
                    )
                )
            if cache_traffic:
                # A busy cache must not displace evidence from live rollouts.
                now = time.time()
                for i in range(500):
                    s.add(
                        db.RequestLog(
                            owner="local",
                            token_id=source.token_id,
                            scope=source.scope,
                            requested="test",
                            trace_id=f"{1000 + i:032x}",
                            created=now,
                            data={
                                **source.data,
                                "cache": {"status": "HIT" if i % 2 else "COALESCED"},
                            },
                        )
                    )
        result = c.post(CHAT, headers=TRACE, json=examples["candidate"])
        assert result.is_success, result.text
        assert result.json()["model"] == "test", result.text
        assert result.json()["routing"]["attempts"][0]["model"] == "m"
        assert result.json()["routing"]["variant"] == "held"
        await update_alias(storage, trial_percent=0)
        assert (
            c.post(PREVIEW, headers=AUTH, json=examples["candidate"]).json()["variant"]
            == "control"
        )
        assert len(calls) == 5
    with pytest.raises(ValueError):
        Alias(strategy="canary", targets=[{"connection": "a", "model": "m"}])
    with pytest.raises(ValueError):
        Alias(
            strategy="failover",
            targets=[{"connection": "a", "model": m} for m in ("m", "n")],
            trial_percent=1,
        )


def test_sparse_or_evaluation_feedback_does_not_move_production_traffic():
    rows = [
        {
            "variant": name,
            "feedback": {"accepted": name == "control"},
            "attempts": [{"step": 0}],
            "outcome": "completed",
        }
        for name in ("control", "candidate")
        for _ in range(20)
    ]
    assert analytics.regression(rows)
    assert not analytics.regression(rows[:-1])
    assert not analytics.regression([{**r, "benchmark": True} for r in rows])
    assert not analytics.regression([{**r, "attempts": [{"step": 1}]} for r in rows])
    assert not analytics.regression(
        [{**r, "feedback": {"accepted": True}} for r in rows]
    )


async def test_callers_can_only_tighten_limits_and_no_limits_leave_router(storage):
    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": "a", "model": m} for m in ("m", "n")],
        max_calls=2,
        max_tokens_per_call=20,
        max_total_tokens=40,
        deadline_ms=8000,
        output_schema=SCHEMA,
        max_attempts=2,
    )
    calls = []
    with TestClient(make(storage, provider(calls, "{}", VALID))) as client:
        body = {
            **DATA,
            "max_calls": 1,
            "max_total_tokens": 300,
            "max_tokens_per_call": 18,
            "deadline_ms": 10000,
        }
        plan = client.post(PREVIEW, headers=AUTH, json=body).json()
        assert plan["limits"]["observed_total_tokens"] == 40
        assert plan["limits"]["deadline_ms"] == 8000
        assert plan["limits"]["max_calls"] == 1
        assert plan["limits"]["observed_tokens_per_call"] == 18
        answer = client.post(CHAT, headers=TRACE, json=body)
        assert answer.status_code == 429
        assert answer.json()["error"]["code"] == "alias_call_limit"
        assert len(calls) == 1
        assert not (
            {"max_tokens_per_call", "deadline_ms", "max_calls", "max_total_tokens"}
            & calls[0].keys()
        )
        assert (
            answer.json()["routing"]["policy_id"]
            == (await analytics.report(storage, "local", "test", 7)).policy_id
        )
        answer = client.post(
            CHAT, headers=TRACE, json={**DATA, "max_tokens_per_call": 9}
        )
        assert answer.status_code == 429
        assert answer.json()["error"]["code"] == "call_token_limit"
        for extra in (
            {"max_calls": True},
            {"max_searches": None},
            {"max_total_tokens": -1},
            {"deadline_ms": 9999999},
        ):
            assert (
                client.post(CHAT, headers=AUTH, json={**DATA, **extra}).status_code
                == 400
            )
        assert (
            client.post(
                CHAT, headers=AUTH, json={**DIRECT, "deadline_ms": 1000}
            ).status_code
            == 400
        )
        assert len(calls) == 2


async def test_call_cap_counts_decision_and_review_and_saves_no_prompt(storage):
    await seed_intent(storage, Policy())
    await update_alias(
        storage, evaluator={"model": "m", "connection": "b", "criteria": "Be brief"}
    )
    calls = []
    judge = classifier(calls)
    answers = []
    respond = provider(answers, VALID, '{"accepted":true}')

    async def transport(request):
        return (
            await judge.handler(request)
            if request.url.host == "api.typesafe.ai"
            else respond(request)
        )

    with TestClient(make(storage, transport)) as c:
        for limit in (1, 2):
            body = {**DATA, "max_calls": limit}
            assert not c.post(PREVIEW, headers=AUTH, json=body).json()["valid"]
            assert c.post(CHAT, headers=AUTH, json=body).status_code == 400
        assert not calls
        assert not answers
        answer = c.post(CHAT, headers=TRACE, json={**DATA, "max_calls": 3})
        assert answer.is_success, answer.text
        assert len(answers) == 2
        assert len(calls) == 1


async def test_preflight_and_dispatch_reserve_cache_misses_and_mandatory_review(
    storage,
):
    await seed_intent(storage, Policy())
    await update_alias(storage, decision_cache_seconds=60)
    calls = []
    body = {**DATA, "routing_task": "hi", "max_calls": 1}
    with TestClient(make(storage, classifier(calls))) as c:
        plan = c.post(PREVIEW, headers=AUTH, json=body).json()
        assert not plan["valid"]
        assert plan["error"] == "insufficient_call_limit"
        assert c.post(CHAT, headers=AUTH, json=body).status_code == 400
        assert not calls
        assert c.post(CHAT, headers=AUTH, json={**body, "max_calls": 2}).is_success
        plan = c.post(PREVIEW, headers=AUTH, json=body).json()
        assert plan["valid"]
        assert not plan["classification_required"]
        assert (
            c.post(CHAT, headers=TRACE, json=body).json()["routing"]["decision_cache"]
            == "hit"
        )
        bypass = {**AUTH, "X-AI-Cache": "bypass"}
        assert c.post(CHAT, headers=bypass, json=body).status_code == 400
        assert calls == ["api.typesafe.ai", "a.example", "a.example"]


async def test_escalation_cannot_spend_the_last_call_without_review(storage):
    await seed(storage, Policy())
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": "a", "model": m} for m in ("m", "n")],
        max_attempts=2,
        evaluator={"model": "m", "connection": "b", "criteria": "Be brief"},
    )
    calls = []
    with TestClient(make(storage, provider(calls, VALID, '{"accepted":false}'))) as c:
        result = c.post(CHAT, headers=TRACE, json={**DATA, "max_calls": 3})
        assert result.status_code == 429, result.text
        assert result.json()["error"]["code"] == "alias_call_limit"
        assert len(calls) == 2


async def test_unpriced_classifier_blocks_preflight_and_dispatch(storage):
    await seed_intent(storage, Policy())
    await update_alias(storage, max_cost_usd=1)
    calls = []
    with TestClient(make(storage, classifier(calls))) as c:
        plan = c.post(PREVIEW, headers=AUTH, json=DATA).json()
        assert not plan["valid"]
        assert plan["error"] == "auxiliary_cost_unavailable_or_exceeded"
        assert c.post(CHAT, headers=AUTH, json=DATA).status_code == 400
        assert not calls


async def test_review_cost_is_reserved_before_sending_answer(storage):
    await seed(storage, Policy())
    await update_alias(
        storage,
        evaluator={"model": "m", "connection": "b", "criteria": "Be brief"},
        max_cost_usd=0.011,
    )
    calls = []
    with TestClient(make(storage, provider(calls, VALID, '{"accepted":true}'))) as c:
        # The cheapest answer and the mandatory review each fit in isolation.
        plan = c.post(PREVIEW, headers=AUTH, json=DATA).json()
        assert not plan["valid"]
        assert not plan["eligible_candidates"]
        assert c.post(CHAT, headers=AUTH, json=DATA).status_code == 503
        assert not calls
        await update_alias(storage, max_cost_usd=0.03)
        assert c.post(PREVIEW, headers=AUTH, json=DATA).json()["valid"]
        answer = c.post(CHAT, headers=TRACE, json=DATA)
        assert answer.is_success, answer.text
        assert 0.011 < answer.json()["routing"]["estimated_usd"] < 0.03
        assert len(calls) == 2


async def test_duplicate_request_fields_rejected_before_dispatch(storage):
    await seed(storage, Policy())
    calls = []
    with TestClient(make(storage, provider(calls))) as c:
        raw = json.dumps(DATA)[:-1] + ',"model":"test"}'
        for path in (CHAT, PREVIEW, "/v1/jobs"):
            for media_type, status, code in (
                ("text/plain", 415, "expected_json"),
                ("Application/JSON; charset=utf-8", 400, "invalid_request"),
            ):
                r = c.post(
                    path, headers={**AUTH, "Content-Type": media_type}, content=raw
                )
                assert r.status_code == status, r.text
                assert r.json()["error"]["code"] == code
        assert not calls


async def test_journal_recovers_stale_leases_but_preserves_rate_windows(storage):
    import time

    from costs import journal

    now = time.time()
    await seed(storage, Policy())
    with TestClient(make(storage, provider([]))) as client:
        assert client.post(CHAT, headers=AUTH, json=DATA).is_success
    async with AsyncSession(storage) as s, s.begin():
        log = (await s.exec(db.select(db.RequestLog))).one()
        assert log.data["outcome"] == "completed"
        assert (await s.get(db.AdmissionLease, log.trace_id)).expires == 0
        s.add(
            db.AdmissionLease(
                trace_id="a" * 32,
                owner="local",
                project="app",
                alias_path=["test"],
                created=now - 900,
                expires=now - 120,
            )
        )
        s.add(
            db.RequestLog(
                trace_id="a" * 32,
                owner="local",
                token_id="test",
                scope=log.scope,
                requested=log.requested,
                created=now - 900,
                data={**log.data, "trace_id": "a" * 32, "outcome": "pending"},
            )
        )
    assert await journal.cleanup(storage, now) == 1
    async with AsyncSession(storage) as s:
        row = await s.get(db.RequestLog, "a" * 32)
        assert row.data["outcome"] == "interrupted"
        assert row.data["total_tokens"] is None
        assert len((await s.exec(db.select(db.AdmissionLease))).all()) == 1
    assert await journal.cleanup(storage, now + 31 * 86400) == 0
    async with AsyncSession(storage) as s:
        assert not (await s.exec(db.select(db.RequestLog))).all()
        assert not (await s.exec(db.select(db.AdmissionLease))).all()


async def test_readme_policy_and_example(storage):
    from pathlib import Path

    doc = (
        (Path(__file__).resolve().parents[2] / "README.md")
        .read_text()
        .split("### One alias per workload")[1]
    )
    policy = Alias.model_validate_json(doc.split("```json\n")[1].split("```")[0])
    body = json.loads(doc.split("-d '")[1].split("'")[0])
    await seed(storage, Policy())
    async with AsyncSession(storage) as s, s.begin():
        ws = await s.get(db.Workspace, "local")
        ws.config = {
            **ws.config,
            "aliases": {"extract": policy.model_dump()},
        }
    calls = []
    answer = provider(calls, '{"quote":"made up"}', '{"quote":"at noon"}')

    def upstream(request):
        if request.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "small"}, {"id": "large"}]}
            )
        return answer(request)

    with TestClient(make(storage, upstream)) as client:
        preflight = client.post(PREVIEW, headers=AUTH, json=body)
        assert preflight.is_success, preflight.text
        assert preflight.json()["valid"], preflight.text
        assert not calls, preflight.text
        result = client.post(CHAT, headers=TRACE, json=body)
        assert result.is_success, result.text
        assert result.json()["model"] == "extract", result.text
        assert [r["reasoning_effort"] for r in calls] == ["low", "high"]
        assert result.json()["routing"]["total_tokens"] == 20
        assert "made up" not in result.text


async def test_alias_preflight_keeps_request_limits_local_on_early_failure(storage):
    await seed(storage, Policy())
    await update_alias(storage, streaming=False, max_calls=3)
    calls = []
    with TestClient(make(storage, provider(calls)), headers=AUTH) as client:
        rejected = client.post(PREVIEW, json={**DATA, "stream": True, "max_calls": 1})
        assert rejected.status_code == 200, rejected.text
        plan = rejected.json()
        assert plan["error"] == "streaming_disabled"
        assert plan["limits"]["max_calls"] == 1
        assert plan["eligible_candidates"] == 0
        assert not plan["inference_performed"]

        accepted = client.post(PREVIEW, json=DATA).json()
        assert accepted["valid"]
        assert accepted["limits"]["max_calls"] == 3
        assert not accepted["inference_performed"]
    assert not calls


async def test_router_releases_request_without_cyclic_gc(storage):
    await seed(storage, Policy())
    app = make(storage, provider([]))
    refs = {}

    async def observe(scope, receive, send):
        await app(scope, receive, send)
        for key in ("execution", "token_meter", "reuse"):
            refs[key] = weakref.ref(scope[key])

    enabled = gc.isenabled()
    gc.disable()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=observe),
            base_url="http://test",
            headers=AUTH,
        ) as client:
            response = await client.post(CHAT, json=DIRECT)
            assert response.status_code == 200
        await asyncio.sleep(0)
        assert not [key for key, ref in refs.items() if ref() is not None]
    finally:
        if enabled:
            gc.enable()


@pytest.mark.parametrize("restricted", [True, False])
async def test_model_retrieval_matches_visible_catalog(storage, restricted):
    await seed(storage, Policy(aliases=["test"] if restricted else None))
    calls = []
    with TestClient(make(storage, provider(calls))) as client:
        base = "/v1/models/"
        assert client.get(base + "test").status_code == 401
        entries = client.get("/v1/models", headers=AUTH).json()["data"]
        for entry in entries:
            result = client.get(base + entry["id"], headers=AUTH)
            assert all(result.json()[k] == v for k, v in entry.items())
            if entry["is_alias"]:
                body = result.json()
                assert body["supported_endpoints"] == [
                    CHAT,
                    PREVIEW,
                    "/v1/responses/compact",
                    "/v1/responses",
                ]
                assert body["pricing"] is None
                assert [v["pricing"] for v in body["capabilities"]] == [
                    {"prompt": "0.000001", "completion": "0.000001"},
                    {"prompt": "0.000002", "completion": "0.000002"},
                    None,
                ]
                assert all(
                    v["streaming"] is False and v["context_window"] is None
                    for v in body["capabilities"]
                )
                assert "capabilities" not in entry
            else:
                body = result.json()
                assert "pricing" not in entry
                assert body["supported_endpoints"] == [
                    CHAT,
                    PREVIEW,
                    "/v1/responses/compact",
                    "/v1/responses",
                ]
                assert "pricing" not in body["capabilities"][0]
                if entry["id"] == "a/m":
                    assert body["pricing"] == {
                        "prompt": "0.000001",
                        "completion": "0.000001",
                    }
            assert result.headers["cache-control"] == "no-store"
        missing = client.get(base + "unknown", headers=AUTH)
        assert missing.status_code == 404
        direct = client.get(base + "a%2Fm", headers=AUTH)
        if restricted:
            assert direct.status_code == 404
            assert direct.json() == missing.json()
        else:
            assert direct.json()["id"] == "a/m"
            assert (
                client.get(base + "test?purpose=decision", headers=AUTH).status_code
                == 404
            )
        key = {"x-api-key": "air_test"}
        model = client.get(base + "test", headers=key).json()
        assert model["type"] == "model"
        assert model["display_name"] == "test"
        assert client.get(base + "test", headers={**AUTH, **key}).status_code == 401
        assert client.get(base + "test?purpose=bad", headers=AUTH).status_code == 400
    assert not calls


async def test_alias_metadata_restricts_features_and_limits(storage, monkeypatch):
    from inference import routing

    await seed(storage, Policy(aliases=["test"], models=["m"]))
    await update_alias(
        storage,
        max_output_tokens=512,
        web_search="deny",
        structured_output="deny",
        reasoning_effort="low",
    )

    async def snapshot(self, meter, names, quotas):
        return {
            name: {
                "insights": {
                    "m": {
                        "values": {
                            "context": 8192,
                            "output": 256 if name == "a" else 1024,
                        },
                        "sources": {"context": "provider", "output": "provider"},
                    }
                }
            }
            for name in names
        }

    monkeypatch.setattr(routing.Snapshots, "get", snapshot)
    with TestClient(make(storage, provider([]))) as client:
        data = client.get("/v1/models/test", headers=AUTH).json()
        assert set(data) == {
            "id",
            "created",
            "object",
            "owned_by",
            "is_alias",
            "supported_endpoints",
            "context_length",
            "architecture",
            "top_provider",
            "reasoning_efforts",
            "pricing",
            "capabilities",
        }
        assert data["context_length"] == 8192
        assert data["top_provider"]["max_completion_tokens"] is None
        assert data["reasoning_efforts"] == ["low"]
        assert data["pricing"] is None
        assert sorted(data["capabilities"], key=lambda v: v["max_output_tokens"]) == [
            {
                "context_window": 8192,
                "max_output_tokens": limit,
                "input_modalities": None,
                "output_modalities": None,
                "reasoning_efforts": ["low"],
                "streaming": False,
                "structured_output": False,
                "web_search": False,
            }
            for limit in (256, 512)
        ]

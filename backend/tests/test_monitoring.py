"""Owner-only diagnostics, outage isolation and accounting over retained history."""

import asyncio
import json
import logging
import time

import httpx
import pytest
from api import console
from api.workspace import workspace_app
from catalog_sync.model_facts import SyncSettings
from config.settings import MonitoringSettings
from costs import journal
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gateway import health
from identity.auth import Login
from identity.token_policy import Policy
from inference.service import Router
from observability import analytics, monitoring, rollups, telemetry
from observability.timeline import Timeline
from sqlalchemy import delete, insert, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_alias_execution import SCHEMA, VALID, provider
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
from test_workspace import ISSUER, ORIGIN, PROVIDER, IdP

BASE = "/api/workspace/monitoring"
JOBS = "/api/workspace/logs"
TOKEN = "metrics-token-" + ("z" * 36)


def test_signals_record_only_known_dispatched_calls():
    signals = telemetry.Signals()
    signals.record(
        "failed",
        0.5,
        False,
        {
            "retries": 1,
            "cache": {"status": "MISS"},
            "attempts": [
                {
                    "role": "answer",
                    "dispatched": True,
                    "success": False,
                    "status": 429,
                    "tokens": None,
                    "dispatch_ms": 5,
                    "first_ms": 3,
                    "latency_ms": 15,
                },
                {"role": "private-role", "dispatched": True},
                {"role": "answer", "dispatched": False},
            ],
            "auxiliary": [
                {
                    "role": "classifier",
                    "dispatched": True,
                    "success": True,
                    "status": 200,
                    "tokens": 7,
                    "latency_ms": 12,
                }
            ],
        },
        [{"name": "admission", "start_ms": 0, "duration_ms": 10}],
        None,
    )
    sample = signals.registry.get_sample_value
    assert sample("ai_gateway_calls_total", {"role": "answer", "result": "failed"}) == 1
    assert (
        sample("ai_gateway_calls_total", {"role": "classifier", "result": "success"})
        == 1
    )
    assert sample("ai_gateway_unknown_usage_total", {"role": "answer"}) == 1
    assert sample("ai_gateway_tokens_total", {"role": "classifier"}) == 7
    assert sample("ai_gateway_upstream_limits_total", {"role": "answer"}) == 1
    assert sample("ai_gateway_response_cache_total", {"status": "MISS"}) == 1
    assert (
        sample("ai_gateway_phase_duration_seconds_count", {"phase": "admission"}) == 1
    )
    assert sample("ai_gateway_phase_duration_seconds_count", {"phase": "answer"}) == 1
    assert (
        sample("ai_gateway_calls_total", {"role": "private-role", "result": "failed"})
        is None
    )


def test_otlp_spans_exclude_undispatched_and_unknown_roles():
    timeline = Timeline()
    timeline.steps = [
        {"name": "admission", "start_ms": 1, "duration_ms": 3},
        {"name": "private-phase", "start_ms": 2, "duration_ms": 4},
    ]
    timeline.calls = [
        {
            "role": role,
            "index": 0,
            "connection": "private-connection",
            "target": "private-target",
            "alias_path": ["private-alias"],
            "start_ms": 5,
        }
        for role in ("answer", "classifier", "private-role")
    ]
    report = {
        "trace_id": "a" * 32,
        "attempts": [
            {
                "dispatched": True,
                "latency_ms": 8,
                "dispatch_ms": 2,
                "success": True,
                "usage": {"input_tokens": 7, "output_tokens": 3},
            }
        ],
        "auxiliary": [{"dispatched": False}],
    }
    spans = telemetry.otlp_spans_v1(timeline, report, 20, "completed")
    assert [span["name"] for span in spans] == [
        "ai_gateway.request",
        "ai_gateway.admission",
        "chat",
    ]
    assert spans[2]["kind"] == 3
    assert spans[2]["parentSpanId"] == spans[0]["spanId"]
    assert {attribute["key"] for attribute in spans[2]["attributes"]} == {
        "gen_ai.operation.name",
        "ai_gateway.role",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
    }
    assert "private-" not in json.dumps(spans)


@pytest.mark.parametrize(
    "path,method,claim,operation",
    [
        ("/v1/chat/completions", "POST", False, "chat"),
        ("/v1/chat/completions", "GET", False, "stored_chat"),
        ("/v1/chat/completions/validate", "POST", False, "preflight"),
        ("/v1/responses/input_tokens", "POST", False, "token_count"),
        ("/v1/responses/r1", "GET", False, "stored_response"),
        ("/v1/conversations/c1", "GET", False, "conversation"),
        ("/v1/videos/v1", "GET", False, "video"),
        ("/v1/traces/t1", "GET", False, "traces"),
        ("/v1/models/m1", "GET", False, "models"),
        ("/v1/jobs/j1", "GET", False, "queue"),
        ("/v1/chat/completions", "POST", True, "job_execution"),
    ],
)
def test_observer_route_labels_preserve_operation_precedence(
    path, method, claim, operation
):
    observer = telemetry.Observer(None)
    observer.finish(
        {"path": path, "method": method, "job_claim": claim}, 200, True, None, None
    )
    assert (
        observer.signals.registry.get_sample_value(
            "ai_gateway_http_requests_total",
            {"operation": operation, "status_class": "2xx"},
        )
        == 1
    )


@pytest.mark.parametrize(
    "original,status,sent,error,expected,first_ms",
    [
        ("pending", 200, True, None, "failed", 7),
        ("completed", 200, False, None, "cancelled", 7),
        ("completed", 503, True, "upstream_failure", "failed", None),
        ("completed", 200, True, None, "completed", 7),
    ],
)
def test_observer_delivery_outcome_and_first_output(
    original, status, sent, error, expected, first_ms
):
    from types import SimpleNamespace

    observer = telemetry.Observer(None)
    observer.running = True
    job = SimpleNamespace(
        registered=True,
        timeline=Timeline(),
        meter=SimpleNamespace(owner="local"),
        report={
            "trace_id": "a" * 32,
            "attempts": [],
            "auxiliary": [],
            "outcome": original,
        },
    )
    observer.finish(
        {"path": "/v1/chat/completions", "execution": job},
        status,
        sent,
        7,
        error,
    )
    delivery = observer.deliveries.get_nowait()["info"]
    assert delivery["outcome"] == expected
    assert delivery["first_ms"] == first_ms
    assert delivery.get("error") == (error if expected != "completed" else None)


@pytest.mark.parametrize(
    "cache,usage,expected",
    [
        ({}, [], (None, None)),
        ({"status": "HIT"}, [], (0, 0)),
        ({"status": "COALESCED"}, [{}], (0, 0)),
        ({}, [{"input_tokens": 4, "output_tokens": 2}], (4, 2)),
        ({}, [{"prompt_tokens": 3, "completion_tokens": 1}, {}], (None, None)),
    ],
)
def test_monitoring_log_usage_preserves_unknown_and_cached_tokens(
    cache, usage, expected
):
    log = db.RequestLog(
        trace_id="a" * 32,
        owner="local",
        token_id="test",
        scope="chat",
        requested="model",
        created=1,
        data={
            "outcome": "completed",
            "cache": cache,
            "attempts": [{"dispatched": True, "usage": item} for item in usage],
        },
    )
    job = monitoring.entry(log, "test")
    expected_input, expected_output = expected
    assert job.input_tokens == expected_input
    assert job.output_tokens == expected_output


def test_monitoring_calls_keep_relative_timing_and_sort_unknown_starts_last():
    log = db.RequestLog(
        trace_id="a" * 32,
        owner="local",
        token_id="test",
        scope="chat",
        requested="model",
        created=1,
        data={
            "attempts": [
                {"model": "first", "dispatch_ms": 20, "latency_ms": 15, "first_ms": 10},
                {"model": "unlinked"},
            ],
            "auxiliary": [{"role": "classifier", "model": "judge", "latency_ms": 5}],
        },
        monitor={
            "calls": [
                {"role": "answer", "index": 0, "start_ms": 100},
                {"role": "classifier", "index": 0, "start_ms": 50},
            ]
        },
    )
    calls = monitoring.call_details(log)
    assert [call.model for call in calls] == ["judge", "first", "unlinked"]
    assert calls[1].start_ms == 120
    assert calls[1].duration_ms == 0
    assert calls[1].first_token_ms == 0
    assert calls[2].start_ms is None


@pytest.mark.parametrize(
    "outcome,expected",
    [
        (
            "pending",
            "The request is still open. Check its deadline before submitting another job.",
        ),
        (
            "interrupted",
            "Check router restarts and database readiness. Confirm upstream usage before retrying.",
        ),
        (
            "cancelled",
            "Check the client's timeout and network. An upstream call may already have incurred usage.",
        ),
    ],
)
def test_monitoring_terminal_recommendation_precedes_provider_error(outcome, expected):
    log = db.RequestLog(
        trace_id="a" * 32,
        owner="local",
        token_id="test",
        scope="chat",
        requested="model",
        created=1,
        data={"outcome": outcome},
        monitor={"provider_status": 429},
    )
    assert monitoring.recommend(monitoring.entry(log, "test")) == expected


def observed(storage, send, settings=None):
    observer = telemetry.Observer(
        storage, settings or MonitoringSettings(metrics_token=TOKEN)
    )
    api = FastAPI(lifespan=observer.lifespan)
    api.add_middleware(console.RequestLog, observer=observer)
    api.mount("/", Router(storage, transport=httpx.MockTransport(send)))
    return observer, TestClient(api)


async def test_private_metrics_and_trace_filters(storage, caplog, monkeypatch):
    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "false")
    await seed(storage, Policy())
    calls = []
    await update_alias(
        storage,
        strategy="failover",
        targets=[{"connection": "a", "model": m} for m in ("m", "n")],
        output_schema=SCHEMA,
        send_schema=True,
        validate_output=True,
        max_attempts=2,
    )
    caplog.set_level(logging.INFO, logger="router")
    observer, client = observed(storage, provider(calls, "{}", VALID))
    with client as c:
        assert c.get("/metrics").status_code != 200
        denied = c.post(
            CHAT + "?code=private-path", headers={"x-request-id": "untrusted-id"}
        )
        assert denied.status_code == 401
        assert len(denied.headers["x-request-id"]) == 16
        h = {**TRACE, "Idempotency-Key": "private-idempotency"}
        payload = {**DATA, "messages": [{"role": "user", "content": "private-prompt"}]}
        reply = c.post(CHAT, headers=h, json=payload)
        assert reply.is_success, reply.text
        trace = reply.headers["x-ai-trace-id"]
        assert c.post(CHAT, headers=h, json=payload).status_code == 409
        assert len(calls) == 2
        assert c.post(
            "/v1/feedback",
            headers=AUTH,
            json={"trace_id": trace, "accepted": False, "reason": "incomplete"},
        ).is_success
        token_history = c.get("/v1/traces", headers=AUTH).text
        assert "request_id" not in token_history
        assert "delivery" not in token_history
    item = await monitoring.details(storage, "local", trace)
    assert item.job.request_id == reply.headers["x-request-id"]
    assert item.job.outcome == "completed"
    assert item.job.sent
    assert item.job.attempts == 2
    assert item.job.tokens == 20
    assert item.job.accepted is False
    assert len(item.calls) == 2
    assert item.calls[-1].validation == "passed"
    assert {
        "authorization",
        "admission",
        "database_checkout",
        "settlement",
        "validation",
        "delivery",
    } <= {s.name for s in item.phases}
    for filters in [
        {"target": "test"},
        {"target": "test", "connection": "a"},
        {"connection": item.job.connection},
        {"model": "m"},
        {"model": "n"},
        {"token_id": "test"},
        {"feedback": "rejected"},
        {"request_id": item.job.request_id},
        {"trace_id": trace},
        {"stream": False},
        {"policy_id": item.job.policy_id},
        {"revision": item.job.revision},
        {"reason": "incomplete"},
        {"outcome": "completed"},
        {"min_ms": 0},
    ]:
        entries = await monitoring.requests(
            storage, "local", monitoring.QueryFields(**filters)
        )
        assert [x.trace_id for x in entries.items] == [trace], filters
    overview = await monitoring.overview(storage, "local")
    m = overview.current
    assert (m.requests, m.completed, m.retries, m.recovered, m.calls) == (1, 1, 1, 1, 2)
    assert (m.rated, m.accepted, m.final_valid, m.sent) == (1, 0, 1, 1)
    assert m.usd_per_accepted is None
    assert m.tokens_per_accepted is None
    assert sum(x.requests for x in overview.trend) == 1
    await observer.sample(SyncSettings(metadata_public_sync=False))
    with TestClient(health([], storage, observer=observer)) as private:
        assert private.get("/metrics").status_code == 401
        assert private.get("/metrics", headers=AUTH).status_code == 401
        assert private.get("/readyz").is_success
        scrape = private.get("/metrics", headers={"Authorization": "Bearer " + TOKEN})
        assert scrape.status_code == 200
        assert (
            'ai_gateway_jobs_total{mode="json",outcome="completed"} 1.0' in scrape.text
        )
        assert 'ai_gateway_rejections_total{family="duplicate"} 1.0' in scrape.text
        assert "ai_gateway_feed_age_ratio{" not in scrape.text
        assert "ai_gateway_catalog_refresh_failed 0.0" in scrape.text
        assert "ai_gateway_catalog_offerings " in scrape.text
        assert 'ai_gateway_worker_timestamp_seconds{task="catalog"}' in scrape.text
        assert trace not in scrape.text
        assert '"test"' not in scrape.text
    logs = " ".join(
        record.message for record in caplog.records if record.name == "router"
    )
    for secret in (
        "private-idempotency",
        "private-path",
        "private-prompt",
        "untrusted-id",
        "air_test",
        TOKEN,
        "en-us",
    ):
        assert secret not in logs + scrape.text + item.model_dump_json()


def test_browser_scope_and_no_api_token_access(storage):
    idp = IdP()
    api = workspace_app(
        storage,
        Login(issuer=ISSUER, origin=ORIGIN, client_id="client"),
        httpx.MockTransport(idp),
    )
    api.mount("/", Router(storage, transport=httpx.MockTransport(provider([]))))
    with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:

        def register(name):
            assert idp.login(c, name, register=True).status_code == 303
            h = {
                "origin": ORIGIN,
                "x-csrf-token": c.get("/api/workspace").json()["csrf_token"],
            }
            assert c.post(
                "/api/workspace/providers/same",
                headers=h,
                json={**PROVIDER, "api_key": "private-credential"},
            ).is_success
            assert c.post(
                "/api/workspace/aliases/shared",
                headers=h,
                json={
                    "alias": {
                        "targets": [{"connection": "same", "model": "m"}],
                    },
                    "revision": c.get("/api/workspace").json()["revision"],
                },
            ).is_success
            return c.post(
                "/api/workspace/tokens", headers=h, json={"name": name}
            ).json()

        token = register("alice")
        bearer = {"Authorization": "Bearer " + token["token"]}
        reply = c.post(CHAT, headers=bearer, json={**DATA, "model": "same/m"})
        assert reply.is_success, reply.text
        trace = reply.headers["x-ai-trace-id"]
        listing = c.get(
            JOBS,
            params={
                "period": "7d",
                "target": "same/",
                "stream": "false",
                "limit": 1,
            },
        )
        assert listing.status_code == 200, listing.text
        assert listing.json()["items"][0]["trace_id"] == trace
        routed = c.post(CHAT, headers=bearer, json={**DATA, "model": "shared"})
        assert routed.is_success, routed.text
        routed_trace = routed.headers["x-ai-trace-id"]
        assert (
            c.get(JOBS, params={"target": "shared"}).json()["items"][0]["trace_id"]
            == routed_trace
        )
        for url in [BASE, JOBS, JOBS + "/" + trace]:
            r = c.get(url)
            assert r.status_code == 200, r.text
            assert r.headers["cache-control"] == "no-store", r.text
            assert "private-credential" not in r.text
            assert "en-us" not in r.text
        assert c.get(JOBS + "?owner=someone-else").status_code == 422
        assert c.get(JOBS + "?limit=2000").status_code == 422
        c.cookies.clear()
        for url in [BASE, JOBS, JOBS + "/" + trace]:
            assert c.get(url, headers=bearer).status_code == 401
        second = register("bob")
        assert c.get(BASE).json()["current"]["requests"] == 0
        own = c.post(
            CHAT,
            headers={"Authorization": "Bearer " + second["token"]},
            json={**DATA, "model": "shared"},
        )
        assert own.is_success, own.text
        assert c.get(BASE).json()["current"]["requests"] == 1
        rows = c.get(JOBS, params={"target": "shared"}).json()["items"]
        assert [job["trace_id"] for job in rows] == [own.headers["x-ai-trace-id"]]
        assert c.get(JOBS + "/" + routed_trace).status_code == 404
        assert c.get(JOBS + "/" + trace).status_code == 404
        assert c.get(JOBS, params={"trace_id": trace}).json()["items"] == []
        assert c.get(JOBS, params={"cursor": trace}).status_code == 400


async def test_hourly_rollups_reconcile_late_ratings_deletes_and_restarts(storage):
    await seed(storage, Policy())
    now = int(time.time())
    bucket = now // 3600 * 3600 - 3 * 3600
    policy = (await analytics.report(storage, "local", "test", 7)).policy_id

    def job(i):
        trace = f"{i:032x}"
        data = {
            "trace_id": trace,
            "created": bucket + 60,
            "requested": "test",
            "policy_id": policy if i != 2000 else "other",
            "outcome": "completed",
            "status": 200,
            "total_tokens": 4,
            "usage_estimate_usd": 0.001,
            "elapsed_ms": i + 1,
            "attempts": [
                {
                    "dispatched": True,
                    "model": "m",
                    "tokens": 4,
                    "usage": {},
                    "success": True,
                    "web_operations": 0,
                    "searches": 0,
                }
            ],
            "auxiliary": [],
            "feedback": {"accepted": True},
            "benchmark": i == 2001,
        }
        return {
            "trace_id": trace,
            "owner": "local",
            "scope": "scope",
            "token_id": "test",
            "requested": "test",
            "created": bucket + 60,
            "data": data,
        }

    async with storage.begin() as conn:
        await conn.execute(
            insert(db.RequestLog.__table__), [job(i) for i in range(2003)]
        )

    async def read():
        return await monitoring.overview(storage, "local", now=now)

    before = await read()
    assert before.summarized_hours == 0
    assert before.current.requests == 2002
    assert (
        await analytics.report(storage, "local", "test", 1)
    ).metrics.requests == 2001
    await rollups.refresh(storage, now)
    await rollups.refresh(storage, now)
    after = await read()
    assert after.summarized_hours == 1
    assert after.current == before.current
    assert after.current.tokens == 8008
    assert after.current.tokens_per_accepted == 4
    assert after.current.p95_ms == pytest.approx(1903, rel=0.02)
    assert (
        await monitoring.overview(storage, "local", mode="evaluation", now=now)
    ).current.requests == 1
    # A partially populated summary must fall back to the original requests.
    async with AsyncSession(storage) as s, s.begin():
        summary = await s.get(db.MonitorHour, ("local", bucket))
        summary.refreshed = None
    fallback = await read()
    assert fallback.summarized_hours == 0
    assert fallback.current == before.current
    async with AsyncSession(storage) as s, s.begin():
        summary = await s.get(db.MonitorHour, ("local", bucket))
        summary.refreshed = after.last_rollup
    first = await monitoring.requests(storage, "local", monitoring.QueryFields(limit=2))
    second = await monitoring.requests(
        storage, "local", monitoring.QueryFields(limit=2, cursor=first.next_cursor)
    )
    assert len({x.trace_id for x in first.items + second.items}) == 4
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.RequestLog, "0" * 32)
        row.data = {**row.data, "feedback": {"accepted": False}}
    assert (await read()).summarized_hours == 0
    await rollups.refresh(storage, now)
    assert (await read()).current.accepted == 2001
    async with storage.begin() as conn:
        await conn.execute(delete(db.ApiToken).where(db.ApiToken.id == "test"))
    assert (await read()).current.requests == 0
    await rollups.refresh(storage, now)
    assert (await read()).current.requests == 0
    await journal.cleanup(storage, now + 31 * 86400)
    await rollups.refresh(storage, now + 31 * 86400)
    async with AsyncSession(storage) as s:
        assert await s.scalar(select(db.MonitorHour)) is None


async def test_classifier_and_recovery_have_one_outcome_and_all_usage(storage):
    await seed_intent(storage, Policy())
    await update_alias(
        storage,
        targets=[{"connection": "a", "model": m} for m in ("m", "n")],
        output_schema=SCHEMA,
        send_schema=True,
        validate_output=True,
        max_attempts=2,
        decision_cache_seconds=60,
    )
    decisions, answers = [], []
    classify = classifier(decisions)
    reply = provider(answers, "{}", VALID)

    async def send(request):
        if request.url.host == "api.typesafe.ai":
            return await classify.handle_async_request(request)
        return reply(request)

    _, client = observed(storage, send)
    with client as c:
        result = c.post(CHAT, headers=TRACE, json={**DATA, "routing_task": "hi"})
        assert result.status_code == 200, result.text
        trace = result.headers["x-ai-trace-id"]
        assert result.json()["usage"]["total_tokens"] == 10
    detail = await monitoring.details(storage, "local", trace)
    assert [x.role for x in detail.calls] == ["classifier", "answer", "answer"]
    assert [x.tokens for x in detail.calls] == [12, 10, 10]
    assert detail.job.tokens == 32
    assert len(answers) == 2
    assert len(decisions) == 1
    assert detail.calls[0].connection == "judge"
    for model, expected in [("jev-latest", 1), ("m", 0)]:
        matches = await monitoring.requests(
            storage, "local", monitoring.QueryFields(connection="judge", model=model)
        )
        assert len(matches.items) == expected
    assert detail.calls[1].schema_valid is False
    assert detail.calls[2].schema_valid
    assert {"classification", "ranking", "validation"} <= {
        s.name for s in detail.phases
    }
    overview = await monitoring.overview(storage, "local")
    m = overview.current
    assert (m.requests, m.completed, m.calls, m.retries, m.recovered) == (1, 1, 3, 1, 1)
    assert (m.checked, m.invalid, m.final_valid, m.lookup_count) == (2, 1, 1, 1)
    assert (m.tokens, m.classifier_tokens, m.reasoning_tokens) == (32, 12, 4)
    for outcome, expected in [
        ("recovered", [trace]),
        ("completed", [trace]),
        ("failed", []),
    ]:
        jobs = await monitoring.requests(
            storage, "local", monitoring.QueryFields(outcome=outcome)
        )
        assert [x.trace_id for x in jobs.items] == expected
    for opt in ("valid", "invalid"):
        page = await monitoring.requests(
            storage, "local", monitoring.QueryFields(validation=opt)
        )
        assert [x.trace_id for x in page.items] == [trace]


@pytest.mark.parametrize(
    "complete,output", [(True, True), (False, True), (False, False)]
)
async def test_http_success_and_stream_completion_are_independent(
    storage, complete, output
):
    await seed(storage, Policy())
    final = (
        'data: {"choices":[],"usage":{"total_tokens":7}}\n\n'
        if complete
        else 'data: {"error":{"message":"private-stream"}}\n\n'
    )
    response = httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content=(
            'data: {"choices":[{"delta":{"content":"private-answer"},"finish_reason":"stop"}]}\n\n'
            if output
            else ""
        )
        + final
        + "data: [DONE]\n\n",
    )
    observer, client = observed(storage, provider([], response))
    with client as c:
        reply = c.post(
            CHAT, headers=AUTH, json={**DATA, "model": "a/m", "stream": True}
        )
        assert reply.status_code == 200, reply.text
        assert ("[DONE]" in reply.text) == complete
    trace = await monitoring.details(storage, "local", reply.headers["x-ai-trace-id"])
    assert trace.job.sent is complete
    assert trace.job.streaming
    assert trace.job.http_status == 200
    assert trace.job.status == (200 if complete else 502)
    assert trace.job.outcome == ("completed" if complete else "failed")
    assert (trace.first_output_ms is not None) == output
    assert "private-" not in trace.model_dump_json()
    m = (await monitoring.overview(storage, "local")).current
    assert (m.requests, m.sent, m.completed, m.failed) == (
        1,
        int(complete),
        int(complete),
        int(not complete),
    )
    assert (
        observer.signals.registry.get_sample_value(
            "ai_gateway_jobs_total", {"mode": "stream", "outcome": trace.job.outcome}
        )
        == 1
    )


def test_exception_logs_and_unexpected_responses_exclude_sensitive_inputs(
    storage, caplog
):
    import io
    import re

    app = workspace_app(
        storage, Login(issuer=ISSUER, origin=ORIGIN, client_id="client")
    )

    @app.get("/problem")
    def problem():
        raise RuntimeError("private-provider-error")

    caplog.set_level(logging.INFO, logger="router")
    with TestClient(app, raise_server_exceptions=False) as client:
        reply = client.get("/problem?value=private-query")
        assert reply.status_code == 500
        assert reply.headers["cache-control"] == "no-store"
        request_id = reply.headers["x-request-id"]
        assert re.fullmatch("[a-f0-9]{16}", request_id)
    assert any(
        request_id in record.getMessage()
        for record in caplog.records
        if record.name == "router"
    )
    for formatter in [logging.Formatter(), console.JsonFormatter()]:
        log = io.StringIO()
        handler = logging.StreamHandler(log)
        handler.setFormatter(formatter)
        handler.addFilter(console.safe_record)
        handler.handle(
            logging.LogRecord(
                "uvicorn.error",
                logging.INFO,
                "",
                0,
                "WebSocket /?value=%s",
                ("private-query",),
                None,
            )
        )
        error = RuntimeError("private-provider-error")
        handler.handle(
            logging.LogRecord(
                "uvicorn.error",
                logging.ERROR,
                "",
                0,
                "private-url",
                (),
                (RuntimeError, error, None),
            )
        )
        assert "RuntimeError" in log.getvalue()
        assert "private-" not in log.getvalue() + reply.text


async def test_otlp_is_allowlisted_and_isolated_from_the_caller(storage, caplog):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    received = []

    class Collector(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            received.append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b"private-collector-error")

    await seed(storage, Policy())
    caplog.set_level(logging.INFO, logger="router")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Collector)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        settings = MonitoringSettings(
            otel_exporter_otlp_traces_endpoint=f"http://127.0.0.1:{server.server_port}/v1/traces",
            otel_traces_sampler_arg=1,
        )
        observer, client = observed(storage, provider([], "private-answer"), settings)
        with client as c:
            result = c.post(
                CHAT + "?private-query=true",
                headers={
                    **AUTH,
                    "Cookie": "private-cookie",
                    "X-Request-ID": "private-header",
                },
                json={
                    **DATA,
                    "model": "a/m",
                    "messages": [{"role": "user", "content": "private-content"}],
                },
            )
            assert result.is_success, result.text
            trace = result.headers["x-ai-trace-id"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert len(received) == 1
    resource = received[0]["resourceSpans"][0]
    attributes = resource["resource"]["attributes"]
    assert {"key": "service.name", "value": {"stringValue": "ai-gateway"}} in attributes
    scope = resource["scopeSpans"][0]
    assert scope["scope"]["name"] == "ai-gateway"
    spans = scope["spans"]
    assert spans[0]["name"] == "ai_gateway.request"
    assert all(span["traceId"] == trace for span in spans)
    assert all(span["parentSpanId"] == spans[0]["spanId"] for span in spans[1:])
    chat = next(span for span in spans if span["kind"] == 3)
    assert any(
        a["key"] == "gen_ai.usage.input_tokens" and a["value"] == {"intValue": "7"}
        for a in chat["attributes"]
    )
    assert (
        observer.signals.registry.get_sample_value(
            "ai_gateway_telemetry_dropped_total", {"sink": "otlp"}
        )
        == 1
    )
    monitoring_data = await monitoring.details(storage, "local", trace)
    assert monitoring_data.job.tokens == 10
    assert monitoring_data.job.sent
    logs = [
        json.loads(console.JsonFormatter().format(r))
        for r in caplog.records
        if r.name in {"router", "telemetry"}
    ]
    assert any(
        e.get("id") == result.headers["x-request-id"] and e.get("trace") == trace
        for e in logs
    )
    for marker in ("private-", "air_test", "a/m", "a.example"):
        assert marker not in json.dumps(logs) + json.dumps(received)
    assert "private-" not in monitoring_data.model_dump_json()


async def test_collector_stopping_during_traffic_preserves_accounting(storage):
    async def collect(reader, writer):
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            size = next(
                int(line.split(b":")[1])
                for line in headers.lower().splitlines()
                if line.startswith(b"content-length:")
            )
            await reader.readexactly(size)
            body = b'{"partialSuccess":{"rejectedSpans":"1"}}'
            writer.write(
                b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\n\r\n"
                + body
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    await seed(storage, Policy())
    server = await asyncio.start_server(collect, "127.0.0.1", 0)
    async with server:
        observer = telemetry.Observer(
            storage,
            MonitoringSettings(
                otel_exporter_otlp_traces_endpoint=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/traces",
                otel_traces_sampler_arg=1,
            ),
        )
        app = FastAPI()
        app.add_middleware(console.RequestLog, observer=observer)
        app.mount("/", Router(storage, transport=httpx.MockTransport(provider([]))))
        async with (
            observer.lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            for i in range(9):
                result = await client.post(
                    CHAT, headers=AUTH, json={**DATA, "model": "a/m"}
                )
                assert result.is_success, result.text
                if i == 0:
                    await asyncio.wait_for(observer.traces.join(), 5)
                    server.close()
                    await server.wait_closed()
    sample = observer.signals.registry.get_sample_value
    assert sample("ai_gateway_otlp_rejected_spans_total") == 1
    assert sample("ai_gateway_telemetry_dropped_total", {"sink": "otlp"}) == 8
    assert observer.deliveries.empty()
    assert observer.traces.empty()
    totals = (await monitoring.overview(storage, "local")).current
    assert (totals.requests, totals.sent, totals.calls, totals.tokens) == (9, 9, 9, 90)


async def test_database_unavailable_keeps_private_scrapes_local(storage, monkeypatch):
    from sqlalchemy.exc import OperationalError

    await seed(storage, Policy())
    calls = []
    observer, client = observed(storage, provider(calls))
    check = health([], storage, observer=observer)

    def offline(*args, **kwargs):
        raise OperationalError("private-database", None, RuntimeError("private-sql"))

    monkeypatch.setattr(storage.sync_engine, "connect", offline)
    with client as c, TestClient(check) as health_client:
        assert health_client.get("/livez").status_code == 200
        assert health_client.get("/readyz").status_code == 503
        result = c.post(CHAT, headers=AUTH, json=DATA)
        assert result.status_code == 503
        assert not calls
        assert "x-request-id" in result.headers
        assert "x-ai-trace-id" not in result.headers
        scrape = health_client.get(
            "/metrics", headers={"Authorization": "Bearer " + TOKEN}
        )
        assert scrape.is_success
        assert "ai_gateway_ready 0.0" in scrape.text
        assert 'ai_gateway_rejections_total{family="database"} 1.0' in scrape.text
        assert "private-" not in scrape.text + result.text
    with TestClient(
        health(
            [],
            storage,
            observer=telemetry.Observer(storage, MonitoringSettings(metrics_token="")),
        )
    ) as c:
        assert c.get("/metrics").status_code == 404


async def test_post_delivery_failure_preserves_settlement(storage, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    await seed(storage, Policy())
    observer, client = observed(storage, provider([]))

    async def unavailable(*args):
        raise SQLAlchemyError("private-sql")

    monkeypatch.setattr(telemetry, "save_deliveries", unavailable)
    with client as c:
        result = c.post(CHAT, headers=AUTH, json=DATA)
        assert result.is_success
    assert (
        observer.signals.registry.get_sample_value(
            "ai_gateway_telemetry_dropped_total", {"sink": "delivery"}
        )
        == 1
    )
    m = (await monitoring.overview(storage, "local")).current
    assert m.unobserved_writes == 1
    assert m.completed == 1
    assert m.tokens == 10
    async with AsyncSession(storage) as s:
        assert (await s.get(db.ApiToken, db.digest("air_test"))).activity[
            "requests"
        ] == 1


@pytest.mark.parametrize(
    "config",
    [
        {"metrics_token": "short"},
        {"metrics_token": "x" * 32 + " with-space"},
        {"otel_exporter_otlp_traces_endpoint": "http://outside.example/path"},
        {"otel_exporter_otlp_traces_endpoint": "https://user:pass@host.example/traces"},
        {"otel_exporter_otlp_traces_endpoint": "https://host.example/traces?key=key"},
        {"otel_traces_sampler_arg": 1.5},
    ],
)
def test_invalid_monitoring_config_is_rejected(config):
    with pytest.raises(ValueError):
        MonitoringSettings(**config)


def test_bounded_delivery_and_trace_queues_never_block(storage):
    from types import SimpleNamespace

    from observability.timeline import Timeline

    observer = telemetry.Observer(
        storage,
        MonitoringSettings(
            metrics_token="",
            otel_exporter_otlp_traces_endpoint="http://collector:4318/v1/traces",
            otel_traces_sampler_arg=1,
        ),
    )
    observer.running = True
    job = SimpleNamespace(
        registered=True,
        timeline=Timeline(),
        meter=SimpleNamespace(owner="local"),
        report={
            "trace_id": "e" * 32,
            "attempts": [],
            "auxiliary": [],
            "outcome": "completed",
        },
    )
    for _ in range(1030):
        observer.finish({"path": CHAT, "execution": job}, 200, True, 2, None)
    assert observer.deliveries.qsize() == 1024
    assert observer.traces.qsize() == 128
    count = observer.signals.registry.get_sample_value
    assert count("ai_gateway_telemetry_dropped_total", {"sink": "delivery"}) == 6
    assert count("ai_gateway_telemetry_dropped_total", {"sink": "otlp"}) == 902
    assert (
        count("ai_gateway_jobs_total", {"outcome": "completed", "mode": "json"}) == 1030
    )


def test_socket_sessions_and_gate_outcomes_are_separate_from_jobs(storage, ledger):
    from fastapi import WebSocket
    from gateway import relay
    from inference.pool import Pool
    from test_router import quota, spends, worker

    observer = telemetry.Observer(storage, MonitoringSettings(metrics_token=""))
    api = FastAPI(lifespan=observer.lifespan)
    api.add_middleware(console.RequestLog, observer=observer)
    account = worker("private-reset-subject", quota())
    pool = Pool([account], ledger, True)

    async def frames():
        yield json.dumps({"method": "turn/started", "params": {}})
        yield json.dumps(
            {"method": "turn/completed", "params": {"turn": {"status": "completed"}}}
        )
        yield json.dumps(
            {
                "method": "turn/completed",
                "params": {"turn": {"status": "private-unknown-status"}},
            }
        )

    @api.websocket("/")
    async def socket(ws: WebSocket):
        await ws.accept()
        await pool.before_turn(account, None)
        await pool.before_turn(account, None)
        await relay(ws, frames(), pool, account, None)
        await ws.close()

    with TestClient(api) as c, c.websocket_connect("/") as client:
        for method in ("turn/started", "turn/completed", "turn/completed"):
            assert client.receive_json()["method"] == method
    count = observer.signals.registry.get_sample_value
    assert count("ai_gateway_websocket_sessions") == 0
    assert spends(account) == 1
    for event in ("opened", "closed", "turn_started", "turn_completed", "turn_ended"):
        assert count("ai_gateway_websocket_events_total", {"event": event}) == 1
    for status in ("reset", "gate_denied"):
        assert count("ai_gateway_reset_decisions_total", {"outcome": status}) == 1
    assert (
        count("ai_gateway_jobs_total", {"mode": "json", "outcome": "completed"}) is None
    )
    assert (
        "private-" not in telemetry.generate_latest(observer.signals.registry).decode()
    )


async def test_early_disconnect_is_counted_once(storage):
    observer = telemetry.Observer(storage)

    async def app(scope, receive, send):
        assert (await receive())["type"] == "http.disconnect"
        await send({"type": "http.response.start", "status": 499})
        await send({"type": "http.response.body", "body": b""})

    async def send(message):
        pass

    async def disconnect():
        return {"type": "http.disconnect"}

    await console.RequestLog(app, observer=observer)(
        {"type": "http", "method": "POST", "path": CHAT}, disconnect, send
    )
    count = observer.signals.registry.get_sample_value
    assert count("ai_gateway_client_disconnects_total", {"stage": "early"}) == 1
    assert count("ai_gateway_active_requests", {"protocol": "http"}) == 0


def test_outcome_warnings_need_evidence_and_coverage():
    from observability.aggregates import Aggregate

    baseline = (
        Aggregate()
        .totals()
        .model_copy(
            update={
                "requests": 50,
                "completed": 50,
                "checked": 50,
                "rated": 50,
                "accepted": 50,
            }
        )
    )
    sparse = baseline.model_copy(
        update={"rated": 10, "accepted": 0, "checked": 10, "invalid": 10}
    )
    assert not monitoring.warnings(sparse, baseline)
    partial = baseline.model_copy(update={"rated": 30, "accepted": 0})
    assert not monitoring.warnings(partial, baseline)
    drop = baseline.model_copy(update={"rated": 50, "accepted": 10, "invalid": 42})
    assert len(monitoring.warnings(drop, baseline)) == 2


async def test_quota_requires_fresh_evidence_across_alias_targets(storage):
    await seed(storage, Policy())
    now = int(time.time())
    quota = {
        "checked_at": now,
        "source": "headers",
        "windows": [{"label": "Requests", "remaining": 0, "resets_at": now + 400}],
    }

    async def store(name, value):
        async with AsyncSession(storage) as s, s.begin():
            await s.merge(
                db.ConnectionUsage(owner="local", name=name, activity={"quota": value})
            )

    async def inspect():
        state = await monitoring.overview(storage, "local", now=now)
        return [
            c.name
            for c in state.capacity
            if c.exhausted and c.quota and not c.quota.model
        ]

    await store("a", quota)
    assert await inspect() == ["a"]
    await store("b", {**quota, "checked_at": now - 301})
    assert await inspect() == ["a"]
    await store("b", quota)
    assert await inspect() == ["a", "b"]
    await store("b", {**quota, "model": "one-only"})
    assert await inspect() == ["a"]
    await store(
        "b",
        {
            **quota,
            "windows": [{"label": "Tokens", "remaining": 0, "resets_at": now - 1}],
        },
    )
    assert await inspect() == ["a"]


async def test_five_minute_series_does_not_collapse_a_summarized_hour(storage):
    await seed(storage, Policy())
    start = (int(time.time()) // 3600 - 2) * 3600
    async with AsyncSession(storage) as s, s.begin():
        for i in (0, 6, 11):
            s.add(
                db.RequestLog(
                    owner="local",
                    token_id="test",
                    trace_id=f"{i:032x}",
                    scope="test",
                    requested="test",
                    created=start + i * 300,
                    data={"outcome": "completed", "elapsed_ms": 1},
                )
            )
    await rollups.refresh(storage, start + 3600)
    hour = await monitoring.overview(storage, "local", period="1h", now=start + 3600)
    assert [i for i, v in enumerate(hour.trend) if v.completed] == [0, 6, 11]
    assert len(hour.trend) == 12


def test_private_page_mapping_and_repeated_lifespan(storage, monkeypatch, tmp_path):
    from api import web

    monkeypatch.setattr(web, "ROOT", tmp_path / "web")
    root = tmp_path / "web"
    for slug in (
        "overview",
        "logs",
        "logs/record",
        "account/logs",
        "account/logs/record",
    ):
        (root / slug).parent.mkdir(parents=True, exist_ok=True)
        (root / (slug + ".html")).write_text(slug)
    api = workspace_app(
        storage,
        Login(issuer=ISSUER, origin=ORIGIN, client_id="client"),
        httpx.MockTransport(idp := IdP()),
    )
    for index in range(2):
        with TestClient(api, base_url=ORIGIN, follow_redirects=False) as c:
            assert c.get("/o/" + "b" * 32 + "/logs").status_code == 303
            assert (
                c.get("/o/" + "b" * 32 + "/w/" + "a" * 32 + "/overview").status_code
                == 303
            )
            assert idp.login(c, "user" + str(index), register=True).status_code == 303
            root = "/o/" + c.get("/api/account").json()["account"]["id"]
            prefix = root + "/w/" + c.headers["X-Workspace-ID"]
            for url in (
                prefix + "/overview",
                prefix + "/logs",
                prefix + "/logs/" + "a" * 32,
                root + "/logs",
                root + "/logs/" + "a" * 32,
            ):
                reply = c.get(url)
                assert reply.status_code == 200
                assert "no-store" in reply.headers["cache-control"]
                assert reply.headers["referrer-policy"] == "no-referrer"
                if url.endswith("a" * 32):
                    assert reply.text.endswith("logs/record")
            assert (
                c.get("/o/" + "b" * 32 + "/w/" + "a" * 32 + "/logs").status_code == 404
            )
            assert c.get("/monitoring").status_code != 200


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("provider", "provider_busy"),
        ("concurrency", "project_limit"),
        ("rpm", "project_limit"),
        ("alias", "alias_busy"),
    ],
)
async def test_admission_of_existing_db_lease_cannot_charge_or_record_a_rejected_call(
    storage, mode, expected
):
    """Simulate a competing replica without touching the process semaphores."""
    await seed(storage, Policy(budget=100, rpm=10))
    now = time.time()
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        cfg = json.loads(json.dumps(row.config))
        cfg["projects"]["app"].update(
            concurrency=1 if mode == "concurrency" else 4,
            requests_per_minute=1 if mode == "rpm" else 60,
        )
        cfg["providers"]["a"]["concurrency"] = 1
        cfg["aliases"]["test"]["concurrency"] = 1
        row.config = cfg
        s.add(
            db.AdmissionLease(
                trace_id="f" * 32,
                owner="local",
                project="app",
                alias_path=["test" if mode == "alias" else "other"],
                connection="a" if mode == "provider" else None,
                created=now - 2,
                expires=0 if mode == "rpm" else now + 40,
            )
        )
    calls = []
    _, client = observed(storage, provider(calls))
    payload = DATA if mode == "alias" else {**DATA, "model": "a/m"}
    with client as c:
        reply = c.post(CHAT, json=payload, headers=AUTH)
        assert reply.status_code == 429, reply.text
        assert reply.json()["error"]["code"] == expected, reply.text
        assert "x-ai-trace-id" not in reply.headers
        assert not calls
        if mode == "rpm":
            assert int(reply.headers["retry-after"]) > 1
        async with AsyncSession(storage) as s, s.begin():
            assert (await s.get(db.ApiToken, db.digest("air_test"))).activity == {}
            assert await s.scalar(select(db.RequestLog)) is None
            assert await s.scalar(select(db.MonitorHour)) is None
            assert (
                await s.exec(db.select(db.AdmissionLease))
            ).one().trace_id == "f" * 32
            await s.exec(delete(db.AdmissionLease))
        # The early, process-local flood guard counts attempted requests,
        # including rejections. Check durable admission with a fresh replica.
        if mode == "rpm":
            assert c.post(CHAT, json=payload, headers=AUTH).status_code == 429
    _, replica = observed(storage, provider(calls))
    with replica as c:
        assert c.post(CHAT, json=payload, headers=AUTH).is_success
    async with AsyncSession(storage) as s:
        assert (await s.get(db.ApiToken, db.digest("air_test"))).activity[
            "requests"
        ] == 1
        assert (await s.exec(db.select(db.RequestLog))).one().data[
            "outcome"
        ] == "completed"
        assert len(calls) == 1


async def test_interruption_replaces_pending_with_late_delivery_evidence_once(storage):
    await seed(storage, Policy())
    now = int(time.time())
    trace = "e" * 32
    async with AsyncSession(storage) as s, s.begin():
        data = {"outcome": "pending", "attempts": []}
        s.add(
            db.RequestLog(
                owner="local",
                token_id="test",
                trace_id=trace,
                scope="x",
                requested="test",
                created=now - 8000,
                data=data,
                delivery={"outcome": "failed", "status": 503, "sent": False},
            )
        )
        s.add(
            db.AdmissionLease(
                owner="local",
                trace_id=trace,
                alias_path=["test"],
                project="app",
                created=now - 8000,
                expires=now - 300,
            )
        )
    await rollups.refresh(storage, now)
    assert (await monitoring.overview(storage, "local")).current.pending == 1
    assert await journal.cleanup(storage, now) == 1
    assert await journal.cleanup(storage, now) == 0
    await rollups.refresh(storage, now, 1)
    result = await monitoring.overview(storage, "local")
    assert result.summarized_hours == 1
    assert result.current.interrupted == 1
    assert result.current.failed == 0
    assert (
        await monitoring.details(storage, "local", trace)
    ).job.outcome == "interrupted"
    page = await monitoring.requests(
        storage, "local", monitoring.QueryFields(outcome="interrupted")
    )
    assert [x.trace_id for x in page.items] == [trace]

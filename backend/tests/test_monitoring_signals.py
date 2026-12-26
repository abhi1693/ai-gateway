"""Operational signals and workspace guidance at delivery and reporting boundaries."""

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest
from api import console
from catalog_sync.model_facts import SyncSettings
from config.settings import MonitoringSettings
from fastapi import FastAPI
from identity.token_policy import Policy
from observability import monitoring, telemetry
from observability.aggregates import Aggregate
from observability.connection_usage import Quota, UsageWindow
from observability.timeline import Timeline
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_routing import seed

CHAT = "/v1/chat/completions"


@pytest.mark.parametrize(
    "status,code,family",
    [
        (408, None, "timeout"),
        (504, "upstream_error", "timeout"),
        (502, "output_validation_failed", "validation"),
        (500, "unexpected", "service"),
    ],
)
def test_rejections_have_bounded_error_families(status, code, family):
    observer = telemetry.Observer(None)
    observer.finish({"path": CHAT}, status, False, None, code)
    value = observer.signals.registry.get_sample_value(
        "ai_gateway_rejections_total", {"family": family}
    )
    assert value == 1


async def test_without_storage_only_local_counters_are_recorded():
    observer = telemetry.Observer(None)
    job = SimpleNamespace(
        registered=True,
        timeline=Timeline(),
        report={"outcome": "completed", "attempts": [], "auxiliary": []},
    )
    async with observer.lifespan(FastAPI()):
        await observer.sample(SyncSettings())
        observer.finish({"execution": job, "path": CHAT}, 200, True, 5, None)
        assert not observer.running
        assert observer.deliveries.empty()
        assert (
            observer.signals.registry.get_sample_value(
                "ai_gateway_http_requests_total",
                {"operation": "chat", "status_class": "2xx"},
            )
            == 1
        )
    with pytest.raises(RuntimeError, match="database engine"):
        await observer._save([])


async def test_drop_metric_accumulates_only_new_console_losses(monkeypatch):
    observer = telemetry.Observer(None)
    monkeypatch.setattr(console.LogQueue, "dropped", 0)
    counter = "ai_gateway_telemetry_dropped_total"
    task = asyncio.create_task(observer._loop_probe())
    try:
        async with asyncio.timeout(4):
            for total in (3, 8):
                monkeypatch.setattr(console.LogQueue, "dropped", total)
                while observer.logged_drops < total:
                    await asyncio.sleep(0.01)
                assert (
                    observer.signals.registry.get_sample_value(
                        counter, {"sink": "console"}
                    )
                    == total
                )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_metrics_separate_busy_request_pool_from_background_pool(storage):
    async with storage.connect() as connection:
        schema = await connection.scalar(text("SELECT current_schema()"))
    options = {"options": f"-c search_path={schema}"}
    primary = create_async_engine(storage.url, connect_args=options)
    background = create_async_engine(storage.url, connect_args=options)
    try:
        observer = telemetry.Observer(primary, background_engine=background)
        sample = observer.signals.registry.get_sample_value
        config = SyncSettings(metadata_public_sync=False)
        async with primary.connect():
            await observer.sample(config)
            assert sample("ai_gateway_database_connections", {"state": "in_use"}) == 1
            assert (
                sample(
                    "ai_gateway_background_database_connections", {"state": "in_use"}
                )
                == 0
            )
        await observer.sample(config)
        for pool, limit in [
            ("database", db.POOL_SIZE + db.POOL_OVERFLOW),
            ("background_database", db.BACKGROUND_CONNECTIONS),
        ]:
            name = f"ai_gateway_{pool}_connections"
            assert sample(name, {"state": "limit"}) == limit
            assert sample(name, {"state": "idle"}) == 1
            assert sample(name, {"state": "in_use"}) == 0
    finally:
        await asyncio.gather(primary.dispose(), background.dispose())


async def test_collector_response_limit_is_cumulative_across_chunks():
    class Oversized(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b" " * 8192
            yield b"x"
            pytest.fail("collector body was consumed after it crossed the limit")

    settings = MonitoringSettings(
        otel_exporter_otlp_traces_endpoint="http://collector:4318/v1/traces"
    )
    observer = telemetry.Observer(None, settings)

    def respond(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, stream=Oversized())

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        observer.client = client
        with pytest.raises(ValueError, match="oversized acknowledgement"):
            await observer._export([[]])


def test_rate_decline_orders_equal_volume_changes_before_stable_routes():
    def results(completed):
        aggregate = Aggregate()
        for i in range(10):
            aggregate.add({"outcome": "completed" if i < completed else "failed"})
        return aggregate

    before = {"stable": results(8), "worse": results(10)}
    current = {"stable": results(8), "worse": results(8)}
    assert [c.name for c in monitoring.changes(current, before)] == ["worse", "stable"]


@pytest.mark.parametrize(
    "allowed,exhausted", [(False, True), (True, False), (None, False)]
)
def test_quota_denial_overrides_unspent_fresh_credits(allowed, exhausted):
    quota = Quota(
        source="subscription",
        checked_at=900,
        ordinary_usage_allowed=allowed,
        windows=[
            UsageWindow(label="current", remaining=2, resets_at=1200),
            UsageWindow(label="previous", remaining=0, resets_at=999),
        ],
    )
    assert monitoring.is_exhausted(quota, 1000) is exhausted
    assert monitoring.is_exhausted(quota, 1200) is None


def logged(data, monitor=None):
    return db.RequestLog(
        trace_id="f" * 32,
        owner="local",
        token_id="test",
        scope="chat",
        requested="test",
        created=time.time(),
        data=data,
        monitor=monitor,
    )


@pytest.mark.parametrize(
    "status,monitor,expected",
    [
        (502, {"provider_status": 401}, "authentication"),
        (502, {"error": "codex_image_unavailable"}, "image generation access"),
        (504, {}, "slowest phase"),
        (429, {}, "token limits"),
        (502, {"error": "output_validation_failed"}, "output schema"),
    ],
)
def test_failed_delivery_recommendations_identify_the_relevant_cause(
    status, monitor, expected
):
    job = monitoring.entry(
        logged({"outcome": "failed", "status": status}, monitor), "token"
    )
    assert expected in monitoring.recommend(job)


@pytest.mark.parametrize(
    "valid,expected", [(True, "passed"), (False, "schema_mismatch")]
)
def test_validation_label_uses_last_schema_result(valid, expected):
    log = logged(
        {
            "outcome": "completed",
            "attempts": [{"schema_valid": not valid}, {"schema_valid": valid}],
        }
    )
    assert monitoring.entry(log, "token").validation == expected


async def test_unchecked_output_filter_requires_a_dispatched_structured_attempt(
    storage,
):
    await seed(storage, Policy())
    async with AsyncSession(storage) as session, session.begin():
        for i, (sent, structured, valid) in enumerate(
            [
                (True, True, None),
                (False, True, None),
                (True, False, None),
                (True, True, False),
            ]
        ):
            call = {"dispatched": sent, "structured": structured, "schema_valid": valid}
            log = logged({"outcome": "completed", "attempts": [call]})
            log.trace_id = f"{i:032x}"
            session.add(log)
    async with AsyncSession(storage) as session:
        filters = monitoring.QueryFields(validation="unchecked")
        query = monitoring.page_query("local", filters, time.time())
        found = (await session.exec(query)).all()
        assert [item.trace_id for item, _ in found] == ["0" * 32]

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import metadata_worker as worker
import pytest
from catalog_sync import insights
from catalog_sync.model_facts import SyncSettings, identity, native, number
from fastapi import HTTPException
from observability import measurements
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

# Exercise the standalone OpenRouter and legacy feed schedules.
CONFIG = SyncSettings(metadata_public_sync=True, model_catalog_url="")
MODEL = "gpt-sample"
KEY = "openai/" + MODEL


async def load(engine):
    async with AsyncSession(engine) as s:
        return await s.get(db.Workspace, "local")


async def seed(engine):
    row = await load(engine)
    items = [
        {
            "source": "codex/one",
            "models": {MODEL: "listed", "private-name": "listed", "hidden": "hidden"},
            "defaults": [],
        }
    ]
    await insights.persist(
        engine, row, items, {"one": {MODEL: {"context": 12000}}}, int(time.time())
    )
    return row


async def test_hidden_snapshot_models_stay_unavailable_when_offline(storage):
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.identity = "abc"
        row.registered_at = 1
        s.add(
            db.InventorySnapshot(
                owner="local",
                name="one",
                checked=123,
                data={
                    "models": {MODEL: "listed", "secret": "hidden"},
                    "defaults": ["secret", MODEL],
                    "facts": {MODEL: {}, "secret": {"context": 42}},
                },
            )
        )
    row = await load(storage)
    (item,) = await insights.enrich(
        storage, row, [{"source": "codex/one", "error": "offline"}], {}, CONFIG
    )
    assert item["models"] == {MODEL: "listed"}
    assert item["defaults"] == [MODEL]
    assert set(item["insights"]) == {MODEL}
    body = insights.OverrideInput(
        model="secret", revision=row.revision, values=insights.Overrides(context=999)
    )
    with pytest.raises(HTTPException) as exc:
        await insights.save_override(
            storage, {"owner": "local", "identity": "abc"}, "one", body
        )
    assert exc.value.status_code == 404


async def test_sync_lock_refresh_and_private_ids(storage, monkeypatch):
    monkeypatch.setattr(worker, "FEEDS", {"models.dev": worker.FEEDS["models.dev"]})
    row = await seed(storage)
    calls = []

    def send(request):
        assert "authorization" not in request.headers
        calls.append(str(request.url))
        if request.url.host == "models.dev":
            assert str(request.url) == "https://models.dev/api.json"
            return httpx.Response(
                200,
                json={
                    "openai": {
                        "models": {
                            MODEL: {"id": MODEL, "cost": {"input": 2, "output": 8}}
                        }
                    }
                },
            )
        assert request.url.host == "openrouter.ai"
        if request.url.path.endswith("/endpoints"):
            assert request.url.path == "/api/v1/models/" + KEY + "/endpoints"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": KEY,
                        "endpoints": [
                            {
                                "name": "test",
                                "latency_last_30m": {"p50": 0.3},
                                "throughput_last_30m": None,
                            }
                        ],
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": KEY,
                        "pricing": {"prompt": "0.000001"},
                        "benchmarks": {
                            "artificial_analysis": {"intelligence_index": 57}
                        },
                    }
                ]
            },
        )

    transport = httpx.MockTransport(send)
    await asyncio.gather(
        worker.sync(storage, CONFIG, transport), worker.sync(storage, CONFIG, transport)
    )
    await worker.sync(storage, CONFIG, transport)
    assert len(calls) == 3
    assert not any("private-name" in url for url in calls)
    async with AsyncSession(storage) as s, s.begin():
        prices = await s.get(db.PublicFeed, "models.dev")
        assert prices.data[KEY][0]["rates"][1]["usd"] == 8
        prices.checked = 1
        feed = await s.get(db.PublicFeed, "openrouter")
        assert feed.data[KEY]["input_usd"] == 1
        feed.checked = 1
    await worker.sync(
        storage,
        CONFIG,
        httpx.MockTransport(lambda _: httpx.Response(200, json={"data": []})),
    )
    result = (
        await insights.enrich(
            storage,
            row,
            [{"source": "codex/one", "error": "catalog unavailable"}],
            {},
            CONFIG,
        )
    )[0]
    assert "hidden" not in result["models"]
    detail = result["insights"][MODEL]
    assert detail["values"] == {"intelligence_index": 57, "context": 12000}
    assert set(detail["stale"]) == {"Provider", "OpenRouter"}
    assert detail["endpoints"]["test"] == {"latency_p50": 0.3}
    assert detail["subscription"]
    assert detail["sources"]["context"] == "Provider"
    await worker.sync(
        storage,
        SyncSettings(metadata_public_sync=False),
        httpx.MockTransport(lambda _: pytest.fail("disabled")),
    )
    async with AsyncSession(storage) as s:
        assert (await s.get(db.PublicFeed, "openrouter")).checked == 1
        prices = await s.get(db.PublicFeed, "models.dev")
        assert prices.checked == 1
        assert prices.data[KEY][0]["rates"][0]["usd"] == 2


async def test_empty_public_endpoints_are_cached_but_invalid_replies_keep_evidence(
    storage,
):
    await seed(storage)
    checked = int(time.time())
    endpoint = "endpoint/" + KEY
    async with AsyncSession(storage) as s, s.begin():
        for key in worker.FEEDS:
            s.add(db.PublicFeed(key=key, checked=checked, data={}))
        s.add(
            db.PublicFeed(
                key="openrouter", checked=checked, data={KEY: {"context": 12000}}
            )
        )
        s.add(
            db.PublicFeed(
                key=endpoint,
                checked=checked - 86400,
                data={"earlier": {"latency_p50": 1}},
            )
        )

    calls = []

    def respond(request):
        calls.append(request.url.path)
        assert request.url.path == "/api/v1/models/" + KEY + "/endpoints"
        return httpx.Response(200, json={"data": payload})

    transport = httpx.MockTransport(respond)
    for invalid_payload in (
        {"id": "other/model", "endpoints": []},
        {"id": KEY, "endpoints": {}},
        {"id": KEY, "endpoints": [{"name": None}]},
        {"id": KEY},
    ):
        payload = invalid_payload
        await worker.sync(storage, CONFIG, transport)
        async with AsyncSession(storage) as s:
            previous = await s.get(db.PublicFeed, endpoint)
            assert previous.checked == checked - 86400
            assert "earlier" in previous.data

    payload = {"id": KEY, "endpoints": []}
    await worker.sync(storage, CONFIG, transport)
    await worker.sync(storage, CONFIG, transport)
    assert len(calls) == 5
    async with AsyncSession(storage) as s:
        fresh = await s.get(db.PublicFeed, endpoint)
        assert fresh.checked >= checked
        assert fresh.data == {}
    assert await worker.pending(
        storage, fresh.checked + CONFIG.metadata_endpoint_seconds, CONFIG
    ) == [KEY]


async def test_mismatched_public_ids_wait_for_the_next_interval(storage, monkeypatch):
    await seed(storage)
    now = int(time.time())
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now))
    async with AsyncSession(storage) as s, s.begin():
        for key in worker.FEEDS:
            s.add(db.PublicFeed(key=key, checked=now, data={}))
        s.add(
            db.PublicFeed(key="openrouter", checked=now, data={KEY: {"context": 100}})
        )

    checked = []

    def send(request):
        assert request.url.path == "/api/v1/models/" + KEY + "/endpoints"
        checked.append(now)
        model = "openai/other" if len(checked) == 1 else KEY
        return httpx.Response(
            200, json={"data": {"id": model, "endpoints": [{"name": "api"}]}}
        )

    retry_after = {}
    transport = httpx.MockTransport(send)
    config = SyncSettings(
        metadata_public_sync=True,
        model_catalog_url="",
        metadata_catalog_seconds=900,
        metadata_endpoint_seconds=300,
    )
    await worker.sync(storage, config, transport, retry_after=retry_after)
    now += 299
    await worker.sync(storage, config, transport, retry_after=retry_after)
    assert len(checked) == 1
    async with AsyncSession(storage) as s:
        assert await s.get(db.PublicFeed, "endpoint/" + KEY) is None
    now += 1
    await worker.sync(storage, config, transport, retry_after=retry_after)
    assert len(checked) == 2
    assert not retry_after
    async with AsyncSession(storage) as s:
        assert (await s.get(db.PublicFeed, "endpoint/" + KEY)).checked == now


def test_custom_urls_cannot_inherit_prices():
    config = {
        "accounts": {},
        "providers": {
            "a": {"provider_id": "openai", "base_url": "https://local.invalid/v1"}
        },
    }
    assert identity(config, "a") == (None, False)
    assert number("0.000002", 10**6) == 2
    assert number("0") == 0
    for v in ("NaN", "Infinity", -1, True, None):
        assert number(v) is None
    assert native(
        {
            "context_length": 42,
            "pricing": {"prompt": "invalid"},
            "capabilities": {"streaming": False},
        },
        "openrouter",
    ) == {"context": 42, "streaming": False}


async def test_refresh_override_revision_and_subscription_pricing(storage):
    async with AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        row.identity = "abc"
        row.registered_at = 1
    row = await load(storage)
    rpc = AsyncMock(
        return_value={"data": [{"id": MODEL, "supportedReasoningEfforts": ["low"]}]}
    )
    account = SimpleNamespace(name="one", rpc=rpc)
    view = await insights.refresh(storage, row, [account])
    assert view[0]["insights"][MODEL]["values"]["reasoning"]
    assert view[0]["insights"][MODEL]["reasoning_efforts"] == ["low"]
    user = {"owner": "local", "identity": "abc"}
    body = insights.OverrideInput(
        model=MODEL, revision=row.revision, values=insights.Overrides(input_usd=5)
    )
    with pytest.raises(HTTPException) as exc:
        await insights.save_override(storage, user, "one", body)
    assert exc.value.status_code == 400
    body.values = insights.Overrides(context=999)
    await insights.save_override(storage, user, "one", body)
    with pytest.raises(HTTPException) as exc:
        await insights.save_override(storage, user, "one", body)
    assert exc.value.status_code == 409
    rpc.side_effect = TimeoutError
    result = await insights.refresh(storage, await load(storage), [account])
    assert result[0]["insights"][MODEL]["values"]["context"] == 999
    async with AsyncSession(storage) as s, s.begin():
        await db.adjust_grants(s, "local", "codex/one", "codex/new")
    async with AsyncSession(storage) as s, s.begin():
        assert await s.get(db.ModelOverride, ("local", "new", MODEL))
        await db.adjust_grants(s, "local", "codex/new")
    async with AsyncSession(storage) as s:
        assert not (await s.exec(select(db.ModelOverride))).all()
        assert not (await s.exec(select(db.InventorySnapshot))).all()


async def test_telemetry_windows_isolation_and_retention(storage):
    async with AsyncSession(storage) as s, s.begin():
        s.add(db.Workspace(id="second", config=(await load(storage)).config))
        await s.flush()
        for owner, status in [("local", 200), ("local", 429), ("second", 504)]:
            obs = measurements.Observation()
            obs.model = MODEL
            obs.dispatch()
            if status == 200:
                obs.structured = True
                obs.token()
                obs.completed('{"sensitive":true}')
            obs.check_output()
            obs.status = status
            await measurements.record(
                s,
                SimpleNamespace(
                    owner=owner,
                    observation=obs,
                    connection="one",
                    stats=(
                        {"prompt_tokens": 7, "completion_tokens": 4}
                        if status == 200
                        else {}
                    ),
                ),
            )
    now = int(time.time())
    async with AsyncSession(storage) as s:
        windows = (await measurements.summary(s, "local", now))["one", MODEL]
        assert set(windows) == set(measurements.WINDOWS)
        item = windows["5m"]
        assert item["requests"] == 2
        assert item["limited"] == 1
        assert item["success_pct"] == 50
        assert item["timeouts"] == 0
        assert item["structured_valid_pct"] == 100
        assert item["output_tokens"] == 4
        assert "sensitive" not in str((await s.exec(select(db.ModelMinute))).all())
        assert (
            "5m"
            not in (await measurements.summary(s, "local", now + 400))["one", MODEL]
        )
        assert not await measurements.summary(s, "local", now + 31 * 86400)
    await worker.pending(storage, now + 31 * 86400, CONFIG)
    async with AsyncSession(storage) as s:
        assert not (await s.exec(select(db.ModelMinute))).all()


async def test_telemetry_target_filter_preserves_complete_sample_rate(storage):
    obs = measurements.Observation()
    obs.model = MODEL
    obs.start -= 1
    obs.dispatch()
    obs.token()
    obs.completed()
    async with AsyncSession(storage) as s, s.begin():
        await measurements.record(
            s,
            SimpleNamespace(
                owner="local",
                observation=obs,
                connection="one",
                stats={"prompt_tokens": 7, "completion_tokens": 4},
            ),
        )
    async with AsyncSession(storage) as s:
        assert not await measurements.summary(
            s, "local", int(time.time()), targets={"other"}
        )
        rows = await measurements.summary(s, "local", int(time.time()), targets={"one"})
    assert set(rows) == {("one", MODEL)}
    assert set(rows["one", MODEL]) == {"24h"}
    item = rows["one", MODEL]["24h"]
    assert item["requests"] == 1
    assert item["samples"] == 1
    assert item["input_tokens"] == 7
    assert item["output_tokens"] == 4
    assert item["output_per_second"] > 0


def test_schema_validation_is_local_and_bounded():
    schema = {
        "type": "object",
        "required": ["x"],
        "properties": {"x": {"type": "integer"}},
    }
    assert measurements.validate('{"x":1}', schema)
    assert not measurements.validate('{"x":true}', schema)
    assert not measurements.validate("invalid", schema)
    for unsafe in [
        {"$ref": "https://example.invalid/schema"},
        {"pattern": "(?=test)"},
        {"anyOf": [schema] * 9},
    ]:
        assert measurements.validate('{"x":1}', unsafe) is None
    assert (
        measurements.validate("{}", {"properties": {"x": {"$ref": "file:///unused"}}})
        is None
    )


async def test_google_resource_names_stay_intact():
    from catalog_sync.model_facts import public_id, reference_id
    from config.settings import Provider

    from catalog import connection, http_models

    p = Provider(
        provider_id="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
    )

    def send(request):
        if request.url.path == "/v1beta/openai/models":
            return httpx.Response(200, json={"data": [{"id": "models/gemini-example"}]})
        assert request.url.path == "/v1beta/models"
        assert "authorization" not in request.headers
        assert request.headers["x-goog-api-key"] == "synthetic"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemini-example",
                        "inputTokenLimit": 555,
                        "outputTokenLimit": 42,
                    },
                    {"name": "other", "outputTokenLimit": 32},
                ]
            },
        )

    facts = {}
    models = await http_models(
        p, httpx.MockTransport(send), connection(p, "synthetic"), facts=facts
    )
    assert models == {"models/gemini-example": "listed"}
    assert facts == {"models/gemini-example": {"input": 555, "output": 42}}
    assert public_id("gemini", "models/gemini-example") == "google/gemini-example"
    assert reference_id("gemini", "models/gemini-example") == "gemini-example"
    assert reference_id("openai", "models/gemini-example") == "models/gemini-example"


async def test_postgres_filters_feed_keys_before_returning_reference_data(storage):
    row = await seed(storage)
    async with AsyncSession(storage) as session, session.begin():
        snapshots = {"one": await session.get(db.InventorySnapshot, ("local", "one"))}
        for key, data in (
            (
                "openrouter",
                {KEY: {"intelligence_index": 77}, "other/irrelevant": {"context": 5}},
            ),
            ("endpoint/" + KEY, {"matched": {}}),
            ("endpoint/other/irrelevant", {"unused": {}}),
        ):
            session.add(db.PublicFeed(key=key, checked=100, data=data))
        await session.flush()
        for ranking in [True, False]:
            feeds = await insights.reference_feeds(
                session, row.config, snapshots, ranking
            )
            assert feeds["openrouter"].checked == 100
            assert feeds["openrouter"].data == {KEY: {"intelligence_index": 77}}
            assert ("endpoint/" + KEY in feeds) != ranking
            assert "endpoint/other/irrelevant" not in feeds
        private = {
            "accounts": {},
            "providers": {
                "one": {
                    "base_url": "https://private.example/v1",
                    "provider_id": "openai",
                }
            },
        }
        assert await insights.reference_feeds(session, private, snapshots, True) == {}


async def test_public_price_projection_and_expiry(storage):
    from costs.pricing import price_book
    from price_feeds import FEEDS

    costs = {
        MODEL: {"input": 2, "output": 8, "cache_read": 0},
        "tiered": {"input": 2, "output": 8, "tiers": [{}]},
        "unsupported": {"input": 2, "output": 8, "unrecognized": 10},
        "invalid": {"input": -1, "output": 8},
    }
    models = {k: {"id": k, "cost": v} for k, v in costs.items()}
    prices = FEEDS["models.dev"].parse({"openai": {"models": models}})
    assert set(prices) == {KEY}
    await seed(storage)
    config = {"accounts": {"one": {"auth": "api"}}, "providers": {}}
    async with AsyncSession(storage) as session, session.begin():
        snap = await session.get(db.InventorySnapshot, ("local", "one"))
        session.add(db.PublicFeed(key="models.dev", checked=100, data=prices))
        await session.flush()
        feeds = await insights.reference_feeds(session, config, {"one": snap}, True)
        session.expunge(snap)

    def book(now, native=None):
        info = insights.combine(
            "openai",
            False,
            MODEL,
            native or {},
            snap,
            feeds,
            {},
            {},
            "one",
            now,
            CONFIG,
            False,
        )
        return {
            r["direction"]: (r["source"], r["usd"]) for r in price_book(None, info, now)
        }

    assert book(101)["output"] == ("models.dev", 8)
    partial = book(101, {"input_usd": 3})
    assert partial["input"] == ("Provider", 3)
    assert partial["output"] == ("models.dev", 8)
    assert book(100 + CONFIG.metadata_price_seconds) == {}


async def test_cancelled_sync_releases_lock_for_another_connection(
    storage, monkeypatch
):
    from sqlalchemy import text

    started = asyncio.Event()

    async def wait_for_cancel(engine, now):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "_maintenance", wait_for_cancel)
    async with storage.connect() as observer:
        task = asyncio.create_task(worker.sync(storage, CONFIG))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            check = text("SELECT pg_try_advisory_xact_lock(47201852)")
            assert not await observer.scalar(check)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert await observer.scalar(check)


async def test_monitoring_failure_does_not_skip_cost_or_registry_refresh(
    storage, monkeypatch
):
    from costs import totals

    monitoring = AsyncMock(side_effect=ValueError("bad monitoring row"))
    costs = AsyncMock()
    registry = AsyncMock()
    monkeypatch.setattr(worker.rollups, "refresh", monitoring)
    monkeypatch.setattr(totals, "refresh", costs)
    monkeypatch.setattr(worker, "synchronize", registry)
    await worker.sync(storage, SyncSettings(metadata_public_sync=False))
    monitoring.assert_awaited_once()
    costs.assert_awaited_once()
    registry.assert_awaited_once()


@pytest.mark.parametrize("status", [404, 410, 503])
async def test_endpoint_http_errors_keep_snapshot_and_identify_public_model(
    storage, caplog, status
):
    now = int(time.time())
    key = "endpoint/" + KEY
    await worker.save(storage, key, {"previous": {}}, now - 1000)
    retry_after = {}
    caplog.set_level("INFO", logger="metadata")
    transport = httpx.MockTransport(
        lambda request: httpx.Response(status, text="sensitive-response")
    )
    async with httpx.AsyncClient(transport=transport) as client:
        cycle = worker._Refresh(storage, client, CONFIG, now, retry_after)
        await cycle.fetch(
            key, worker.BASE + "/" + KEY + "/endpoints?secret=value", worker.endpoints
        )
    assert KEY in caplog.text
    assert f"HTTP {status}" in caplog.text
    assert "sensitive-response" not in caplog.text
    assert "secret=value" not in caplog.text
    assert retry_after == ({} if status == 503 else {KEY: now + 900})
    async with AsyncSession(storage) as session:
        old = await session.get(db.PublicFeed, key)
        assert old.checked == now - 1000
        assert old.data == {"previous": {}}


async def test_endpoint_snapshot_rejects_suffix_only_model_id(storage):
    now = int(time.time())
    key = "endpoint/" + KEY
    await worker.save(storage, key, {"previous": {}}, now - 1000)
    retry_after = {}
    payload = {"data": {"id": MODEL, "endpoints": []}}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))

    async with httpx.AsyncClient(transport=transport) as client:
        cycle = worker._Refresh(storage, client, CONFIG, now, retry_after)
        await cycle.fetch(key, worker.BASE + "/" + KEY + "/endpoints", worker.endpoints)

    assert retry_after == {KEY: now + CONFIG.metadata_endpoint_seconds}
    async with AsyncSession(storage) as session:
        old = await session.get(db.PublicFeed, key)
        assert old.checked == now - 1000
        assert old.data == {"previous": {}}

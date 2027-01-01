import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import metadata_worker as worker
import pytest
from catalog_sync import insights
from catalog_sync.model_facts import SyncSettings, identity, native
from fastapi import HTTPException
from models.facts import number
from observability import measurements
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_model_catalog_sync import INDEX, LABEL, Publisher, listing

CONFIG = SyncSettings(metadata_public_sync=True)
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


async def test_sync_lock_refresh_and_private_ids(storage):
    row = await seed(storage)
    server = Publisher(int(time.time()) - 1)
    server.publish("openai", listing(MODEL, provider="openai"))
    await asyncio.gather(server.sync(storage), server.sync(storage))
    await server.sync(storage)
    assert server.calls == [INDEX, "/v1/shards/openai.json"]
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
    assert detail["values"] == {"context": 12000}
    assert detail["stale"] == ["Provider"]
    assert detail["subscription"]
    assert detail["sources"]["context"] == "Provider"
    assert detail["catalog"] is None
    assert detail["public_prices"] is None
    await worker.sync(
        storage,
        SyncSettings(metadata_public_sync=False),
        httpx.MockTransport(lambda _: pytest.fail("disabled")),
    )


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
    await worker.prune(storage, now + 31 * 86400)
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
    from catalog_sync.model_facts import reference_id
    from config.settings import Provider
    from price_feeds.rates import price_id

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
    assert price_id("gemini", "models/gemini-example") == "gemini/gemini-example"
    assert reference_id("gemini", "models/gemini-example") == "gemini-example"
    assert reference_id("openai", "models/gemini-example") == "models/gemini-example"


async def test_postgres_filters_feed_keys_before_returning_reference_data(storage):
    await seed(storage)
    async with AsyncSession(storage) as session, session.begin():
        snapshots = {"one": await session.get(db.InventorySnapshot, ("local", "one"))}
        for key in ("openrouter", "endpoint/" + KEY, LABEL):
            data = {
                KEY: {"context": 77},
                "other/irrelevant": {"context": 5},
                "_index": {"v": 1},
            }
            session.add(db.PublicFeed(key=key, checked=100, data=data))
        await session.flush()
        config = {"accounts": {"one": {"auth": "api"}}, "providers": {}}
        feeds = await insights.reference_feeds(session, config, snapshots)
        assert set(feeds) == {LABEL}
        assert feeds[LABEL].checked == 100
        assert feeds[LABEL].data == {KEY: {"context": 77}, "_index": {"v": 1}}
        private = {
            "accounts": {},
            "providers": {
                "one": {
                    "base_url": "https://private.example/v1",
                    "provider_id": "openai",
                }
            },
        }
        assert await insights.reference_feeds(session, private, snapshots) == {}


async def test_public_price_projection_and_expiry(storage):
    from costs.pricing import price_book

    await seed(storage)
    config = {"accounts": {"one": {"auth": "api"}}, "providers": {}}
    server = Publisher(100)
    server.publish(
        "openai",
        listing(
            MODEL,
            provider="openai",
            prices={"input": "2", "output": "8", "cache_read": "0"},
        ),
    )
    await server.sync(storage)
    async with AsyncSession(storage) as session, session.begin():
        snap = await session.get(db.InventorySnapshot, ("local", "one"))
        feeds = await insights.reference_feeds(session, config, {"one": snap})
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

    assert book(101)["output"] == (LABEL, 8)
    assert book(101)["cache_read"] == (LABEL, 0)
    partial = book(101, {"input_usd": 3})
    assert partial["input"] == ("Provider", 3)
    assert partial["output"] == (LABEL, 8)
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


def test_openrouter_benchmarks_are_scoped_to_the_discovered_account():
    row = {
        "benchmarks": {
            "artificial_analysis": {
                "intelligence_index": 56,
                "decision_index": float("nan"),
                "coding_agent_index": 44,
                "other": 100,
            }
        }
    }
    assert native(row, "openrouter") == {
        "intelligence_index": 56,
        "coding_agent_index": 44,
    }
    assert native(row, "openai") == {}
    assert (
        native({"benchmarks": {"artificial_analysis": "unknown"}}, "openrouter") == {}
    )

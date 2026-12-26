"""A cache hit is conditional on the current grant, route and stored generation."""

import json
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from caching.config import Cache, current
from caching.coordinator import Outcome
from caching.keys import Options
from caching.runtime import Exchange
from caching.store import Record
from fastapi.testclient import TestClient
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_alias_execution import DATA, make, provider
from test_aliases import ROOT, A, setup
from test_response_cache import BRIEF, ON, post


@pytest.mark.parametrize(
    "reason", ["capacity", "unavailable", "refresh_without_storage", "nested"]
)
async def test_cache_unavailable_or_deduplication_only_does_not_block_live_requests(
    storage, monkeypatch, reason
):
    aliases = {"test": BRIEF}
    deduplicate = {
        "targets": [A],
        "cache": {"response": {"policy": "on", "mode": "deduplicate"}},
    }
    if reason == "refresh_without_storage":
        aliases["test"] = deduplicate
    if reason == "nested":
        aliases = {"test": {**ROOT, "cache": ON}, "workers": deduplicate}
    await setup(storage, aliases)
    calls = []
    with TestClient(make(storage, provider(calls, "live"))) as client:
        cache = client.app.routes[-1].app.cache
        store = cache.stores["memory"]
        headers = {}
        with monkeypatch.context() as patch:
            if reason == "capacity":
                patch.setattr(cache.coordinator, "max_groups", 0)
            elif reason == "unavailable":
                patch.delitem(cache.stores, "memory")
            else:
                headers = {"x-ai-cache": "refresh"}
            response = post(client, "BYPASS", **headers)
        expected = "refresh_without_storage" if reason == "nested" else reason
        assert response.json()["routing"]["cache"]["reason"] == expected
        assert response.json()["choices"][0]["message"]["content"] == "live"
        assert len(calls) == 1
        assert not cache.coordinator.pending
        assert not store.entries


async def test_paused_token_between_settlement_and_publication_cannot_populate_cache(
    storage, monkeypatch
):
    await setup(storage, {"test": BRIEF})
    calls = []
    original = Exchange.pack_record

    async def revoke(exchange, generation):
        record = await original(exchange, generation)
        async with AsyncSession(storage) as session, session.begin():
            token = await session.get(db.ApiToken, exchange.run.meter.digest)
            token.policy = {**token.policy, "paused": True}
        return record

    monkeypatch.setattr(Exchange, "pack_record", revoke)
    with TestClient(make(storage, provider(calls, "delivered"))) as client:
        response = post(client, "MISS")
        assert response.json()["choices"][0]["message"]["content"] == "delivered"
        cache = client.app.routes[-1].app.cache
        assert not cache.stores["memory"].entries
        assert not cache.coordinator.pending
        assert len(calls) == 1


async def test_hit_accounting_failure_does_not_redispatch_a_paid_call(
    storage, monkeypatch
):
    await setup(storage, {"test": BRIEF})
    calls = []
    with TestClient(make(storage, provider(calls, "paid"))) as client:
        first = post(client, "MISS")
        cache = client.app.routes[-1].app.cache
        store = cache.stores["memory"]
        monkeypatch.setattr(
            store, "note_hit", AsyncMock(side_effect=OSError("private"))
        )
        hit = post(client, "HIT")
        assert hit.json()["choices"] == first.json()["choices"]
        assert "private" not in hit.text
        assert len(calls) == 1
        assert sum(a.errors for a in cache.activity.values()) == 1


@pytest.fixture
async def exchange(storage):
    await setup(storage, {"test": BRIEF})
    async with AsyncSession(storage) as session:
        config, catalog = await current(session, "local")
    scope = {"cache_token": SimpleNamespace(catalog_revision=catalog)}
    cache = Cache()
    async with cache.lifespan():
        yield Exchange(
            cache, config, Options(False, False, None, False, None), scope, None, DATA
        )


async def test_detached_exchange_cannot_share_or_store_an_incomplete_capture(exchange):
    with pytest.raises(RuntimeError, match="no active execution"):
        await exchange.pack_record(1)
    exchange.run = SimpleNamespace(report={})
    with pytest.raises(ValueError, match="Incomplete cache capture"):
        await exchange.pack_record(1)
    record = Record(b"private", 1)
    validate = AsyncMock()
    async with AsyncExitStack() as stack:
        assert await exchange.coordinate(None, validate, stack, True) is None
        assert await exchange.stored(validate, stack) is None
        assert (
            await exchange.follower_response(Outcome("ready", record), validate, stack)
            is None
        )
    validate.assert_not_awaited()
    assert exchange.status == "BYPASS"
    assert exchange.reason == "unshareable"
    assert not await exchange.owns_record()
    assert not await exchange.track("trace", 1)
    await exchange.discard_record(1)
    result = await exchange.store_record(None, record, exchange.limits)
    assert result.kind == "invalidated"
    assert not exchange.store.entries


async def test_late_publication_cannot_supersede_newer_generation(exchange):
    exchange.key = "key"
    claim = exchange.coordinator.acquire("key:fill", set())
    latest = Record(b"latest", claim.group.generation + 1)
    assert await exchange.store.publish("key", latest, 60, set(), exchange.limits)
    stale = Record(b"late", claim.group.generation)
    result = await exchange.store_record(claim.group, stale, exchange.limits)
    assert result.kind == "invalidated"
    assert (await exchange.store.read("key")).record == latest


@pytest.mark.parametrize("deletion_fails", [True, False])
async def test_tracking_failure_never_shares_result_with_followers(
    exchange, monkeypatch, deletion_fails
):
    exchange.key = "key"
    claim = exchange.coordinator.acquire("key:fill", set())
    claim.group.traces.add("trace")
    record = Record(b"private", claim.group.generation)
    store = exchange.store
    monkeypatch.setattr(store, "track", AsyncMock(side_effect=OSError("private")))
    if deletion_fails:
        monkeypatch.setattr(store, "delete", AsyncMock(side_effect=OSError("private")))
    result = await exchange.store_record(claim.group, record, exchange.limits)
    assert result.kind == "invalidated"
    assert result.record is None
    if deletion_fails:
        assert exchange.activity.errors == 2
    else:
        assert exchange.activity.errors == 1
        assert await store.read("key") is None


@pytest.mark.parametrize("change", ["invalidated", "pin", "deleted", "oversize"])
async def test_admission_rechecks_ownership_session_pin_and_limits(
    storage, exchange, change
):
    exchange.run = SimpleNamespace(pin_key=None)
    exchange.key = "key"
    exchange.record = Record(b"retained", 1)
    exchange.claim = exchange.coordinator.acquire("key:fill", {"alias"})
    assert await exchange.store.publish(
        "key", exchange.record, 60, set(), exchange.limits
    )
    async with AsyncSession(storage) as session, session.begin():
        assert await exchange.valid_for_admission(session)
        if change == "invalidated":
            exchange.coordinator.purge("alias")
        elif change == "pin":
            exchange.run.pin_key = "removed"
            exchange.run.pinned = "a/m"
        elif change == "deleted":
            row = await session.get(db.Workspace, "local")
            row.cache_config = {"local_removed": True}
            await session.flush()
        else:
            exchange.cache.settings.response_cache_max_entry_bytes = 1
        assert not await exchange.valid_for_admission(session)


@pytest.mark.parametrize(
    "code,expected", [("provider_timeout", "provider_timeout"), ("private", None)]
)
async def test_followers_only_receive_approved_failure_codes_after_dispatch(
    exchange, code, expected
):
    exchange.claim = leader = exchange.coordinator.acquire("fill", set())
    follower = exchange.coordinator.acquire("fill", set())
    exchange.run = SimpleNamespace(status=504)
    exchange.dispatched()
    exchange.capture_body(
        json.dumps({"error": {"code": code, "message": "hidden"}}).encode()
    )
    await exchange.finish(True)
    failure = await exchange.coordinator.wait(follower)
    assert failure.kind == "failed"
    assert failure.code == expected
    assert failure.status == (504 if expected else 503)
    assert not exchange.coordinator.current(leader)


@pytest.mark.parametrize("condition", ["benchmark", "not_installed"])
async def test_requests_without_response_caching_do_not_require_token_state(condition):
    from caching.runtime import prepare
    from fastapi import Request

    scope = {"type": "http"}
    if condition == "benchmark":
        scope.update(benchmark=True, cache_service=Cache())
    await prepare(Request(scope), DATA, None)
    assert "reuse" not in scope


@pytest.mark.parametrize("strategy", ["classification", "evaluation"])
async def test_router_decisions_require_live_execution_before_any_lookup(
    exchange, strategy
):
    alias = SimpleNamespace(
        decision=strategy == "classification", evaluator=strategy == "evaluation"
    )
    run = SimpleNamespace(alias=alias, report={})
    validate = AsyncMock()
    async with AsyncExitStack() as stack:
        result = await exchange.lookup(run, DATA, stack, validate, None)
    assert result is None
    assert run.report["cache"] == {"status": "BYPASS", "reason": strategy}
    assert not exchange.coordinator.pending
    validate.assert_not_awaited()

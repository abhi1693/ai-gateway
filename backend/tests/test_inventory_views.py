"""Public feed hygiene, private catalog refresh and conflict handling."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from catalog_sync import insights, private_refresh
from fastapi import HTTPException
from model_registry.schema import offering_id
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_metadata import CONFIG, KEY, MODEL, load, seed


def test_cached_public_endpoints_are_ignored_and_observed_windows_remain():
    now = 1_800_000_000
    endpoint = SimpleNamespace(checked=now, data={"Edge": {"uptime_5m": 99}})
    snapshot = db.InventorySnapshot(owner="local", name="one", data={}, checked=now - 1)
    measured = {"5m": {"requests": 2, "success_pct": 50}}
    result = insights.combine(
        "openai",
        False,
        MODEL,
        {"context": 123},
        snapshot,
        {"endpoint/" + KEY: endpoint},
        {},
        {("one", MODEL): measured},
        "one",
        now,
        CONFIG,
        False,
    )
    assert result["windows"] == measured
    assert result["values"] == {"context": 123}
    assert "endpoints" not in result
    assert "Endpoints" not in result["times"]


@pytest.mark.parametrize("has_facts", [True, False])
async def test_offline_inventory_hides_an_unimplemented_default(
    storage, monkeypatch, has_facts
):
    row = await seed(storage)
    async with AsyncSession(storage) as session, session.begin():
        snapshot = await session.get(db.InventorySnapshot, ("local", "one"))
        snapshot.data = {
            **snapshot.data,
            "defaults": [MODEL],
            "facts": snapshot.data["facts"] if has_facts else {},
        }
    key = offering_id("openai", True, MODEL)
    unsupported = insights.RegistryHint(
        key,
        "model",
        "openai",
        "subscription",
        MODEL,
        {},
        100,
        None,
        "transcription",
        ["unavailable"],
    )
    monkeypatch.setattr(
        insights, "registry_hints", AsyncMock(return_value={key: unsupported})
    )
    (item,) = await insights.enrich(
        storage, row, [{"source": "codex/one", "error": "offline"}], {}, CONFIG
    )
    assert MODEL not in item["models"]
    assert MODEL not in item["insights"]
    assert item["defaults"] == []


async def test_overlapping_rates_are_rejected_and_removal_restores_the_inventory(
    storage,
):
    async with AsyncSession(storage) as session, session.begin():
        workspace = await session.get(db.Workspace, "local")
        workspace.identity = "owner"
        workspace.registered_at = 1
    row = await seed(storage)
    user = {"owner": "local", "identity": "owner"}
    body = insights.OverrideInput.model_validate(
        {
            "model": MODEL,
            "revision": row.revision,
            "values": {"input_usd": 1, "rates": [{"direction": "input", "usd": 2}]},
        }
    )
    with pytest.raises(HTTPException) as conflict:
        await insights.save_override(storage, user, "one", body)
    assert conflict.value.status_code == 422
    assert "overlapping" in conflict.value.detail
    body.values = insights.Overrides(context=100)
    body.revision = await insights.save_override(storage, user, "one", body)
    items = [{"source": "codex/one", "models": {MODEL: "listed"}}]
    with pytest.raises(HTTPException) as stale:
        await insights.enrich(storage, row, items, {}, CONFIG)
    assert stale.value.status_code == 409
    body.values = insights.Overrides()
    revision = await insights.save_override(storage, user, "one", body)
    current = await load(storage)
    assert current.revision == revision
    (item,) = await insights.enrich(storage, current, items, {}, CONFIG)
    assert item["insights"][MODEL]["values"]["context"] == 12000
    assert item["insights"][MODEL]["overrides"] == {}


async def test_noninteractive_refresh_saves_the_inventory_without_a_response(storage):
    rpc = AsyncMock(return_value={"data": [{"id": MODEL}]})
    row = await load(storage)
    account = SimpleNamespace(name="one", rpc=rpc)
    assert await insights.refresh(storage, row, [account], interactive=False) is None
    async with AsyncSession(storage) as session:
        snapshot = await session.get(db.InventorySnapshot, ("local", "one"))
        assert MODEL in snapshot.data["models"]


async def test_background_refresh_starts_and_stops_both_jobs(monkeypatch):
    ready = asyncio.Event()
    running = set()
    stopped = set()

    async def cycle(job):
        running.add(job.label)
        if running == {"inventory", "quota"}:
            ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.add(job.label)

    monkeypatch.setattr(private_refresh.RefreshJob, "cycle", cycle)
    task = asyncio.create_task(private_refresh.background(None, {}))
    try:
        await asyncio.wait_for(ready.wait(), 5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stopped == {"inventory", "quota"}

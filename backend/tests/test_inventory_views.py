"""Public feed hygiene, private catalog refresh and conflict handling."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from catalog_sync import insights, model_facts, private_refresh
from fastapi import HTTPException
from model_registry.schema import offering_id
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_metadata import CONFIG, KEY, MODEL, load, seed


@pytest.mark.parametrize("parse", [model_facts.endpoints, model_facts.public_catalog])
def test_non_object_feeds_are_invalid(parse):
    with pytest.raises(TypeError, match="public feed object"):
        parse([])


def test_public_feeds_ignore_unusable_ids_and_distinguish_repeated_tiers():
    data = [
        {"id": value, "context_length": 512} for value in (None, "bad\nid", "", KEY)
    ]
    assert list(model_facts.public_catalog({"data": data})) == [KEY]
    endpoints = [
        {"name": "Edge", "tag": tier, "uptime_last_5m": 90 + index}
        for index, tier in enumerate(["standard", "fast", "fast", "bad\ntier"])
    ]
    feeds = model_facts.endpoints({"data": {"endpoints": endpoints}})
    assert {name: item["uptime_5m"] for name, item in feeds.items()} == {
        "Edge": 90,
        "Edge · fast": 91,
        "Edge · fast (2)": 92,
        "Edge · variant": 93,
    }


def test_endpoint_expires_independently_of_native_and_reviewed_sources():
    now = 1_800_000_000
    checked = now - CONFIG.metadata_endpoint_seconds
    endpoint = SimpleNamespace(checked=checked, data={"Edge": {"uptime_5m": 99}})
    feeds = {"endpoint/" + KEY: endpoint}
    snapshot = db.InventorySnapshot(owner="local", name="one", data={}, checked=now - 1)

    def view(at):
        return insights.combine(
            "openai",
            False,
            MODEL,
            {"context": 123},
            snapshot,
            feeds,
            {},
            {},
            "one",
            at,
            CONFIG,
            False,
        )

    assert "Endpoints" not in view(now - 1)["stale"]
    result = view(now)
    assert result["stale"] == ["Endpoints"]
    assert result["endpoints"] == endpoint.data
    assert result["times"]["Endpoints"] == checked
    assert result["values"]["context"] == 123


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

"""Metadata worker lifecycle, unavailable feeds and cross-process locking."""

import asyncio
import runpy
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import metadata_worker as worker
import pytest
from api import console
from catalog_sync.model_facts import GROK_FEED, GROK_STABLE
from config.settings import OPENAI_BASE
from identity.token_policy import Policy
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_metadata import CONFIG, KEY, MODEL
from test_routing import seed


def test_worker_entry_stops_cleanly_when_cancelled_during_startup(monkeypatch):
    engine = SimpleNamespace(dispose=AsyncMock())
    configure = Mock()
    check = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(console, "configure", configure)
    monkeypatch.setattr(db, "engine", lambda: engine)
    monkeypatch.setattr(db, "wait_current", check)
    runpy.run_module("metadata_worker", run_name="__main__")
    configure.assert_called_once()
    check.assert_awaited_once_with(engine)
    engine.dispose.assert_awaited_once()


async def test_worker_waits_for_schema_then_retries_without_logging_exception_details(
    monkeypatch, caplog
):
    checked = AsyncMock()
    sync = AsyncMock(side_effect=[TimeoutError("private feed"), asyncio.CancelledError])
    sleep = AsyncMock()
    clock = Mock()
    clock.monotonic.side_effect = [100, 157, 162]
    monkeypatch.setattr(worker, "time", clock)
    monkeypatch.setattr(worker, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(db, "wait_current", checked)
    monkeypatch.setattr(worker, "sync", sync)
    engine = object()
    with pytest.raises(asyncio.CancelledError):
        await worker.serve(engine)
    checked.assert_awaited_once_with(engine)
    assert sync.await_count == 2
    sleep.assert_awaited_once_with(5)
    assert "Sync failed (TimeoutError)" in caplog.text
    assert "private feed" not in caplog.text


@pytest.mark.parametrize("failure", ["acquire", "release"])
async def test_uncertain_session_lock_discards_connection(failure):
    conn = AsyncMock()
    conn.scalar.return_value = True
    connection = AsyncMock()
    connection.__aenter__.return_value = conn
    engine = SimpleNamespace(connect=Mock(return_value=connection))
    if failure == "acquire":
        conn.scalar.side_effect = ConnectionError
    else:
        conn.execute.side_effect = ConnectionError
    acquired = False
    lock = worker._sync_lock(engine)
    with pytest.raises(ConnectionError):
        async with lock:
            acquired = True
    assert acquired is (failure == "release")
    conn.invalidate.assert_awaited_once()


async def test_grok_version_feed_is_requested_only_when_needed_and_bounded(storage):
    async with AsyncSession(storage) as session, session.begin():
        workspace = await session.get(db.Workspace, "local")
        workspace.config = {**workspace.config, "providers": {"work": {"oauth": "xai"}}}
    now = int(time.time())
    settings = CONFIG.model_copy(update={"grok_client_version": ""})
    async with storage.connect() as conn:
        feeds = await worker._due_feeds(conn, now, settings)
        assert (GROK_FEED, GROK_STABLE, worker.grok_version) in feeds
        pinned = settings.model_copy(update={"grok_client_version": "1.2.3"})
        jobs = await worker._due_feeds(conn, now, pinned)
        assert GROK_FEED not in [key for key, _, _ in jobs]

    data = iter([b" 1.2.3\n", b"a" * 65])

    def handle(request):
        assert str(request.url) == GROK_STABLE
        return httpx.Response(200, content=next(data))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        assert await worker.download(client, GROK_STABLE) == "1.2.3"
        with pytest.raises(ValueError, match="oversized feed"):
            await worker.download(client, GROK_STABLE)


async def test_endpoint_updates_keep_last_good_snapshot_when_payload_has_no_object(
    storage, caplog
):
    now = int(time.time())
    await worker.save(storage, "openrouter", {KEY: {"context": 500}}, now)
    prior = {"service": {"uptime_5m": 99}}
    endpoint = "endpoint/" + KEY
    await worker.save(storage, endpoint, prior, now - 10000)
    async with AsyncSession(storage) as session, session.begin():
        workspace = await session.get(db.Workspace, "local")
        workspace.config = {
            **workspace.config,
            "providers": {"api": {"provider_id": "openai", "base_url": OPENAI_BASE}},
        }
        session.add(
            db.InventorySnapshot(
                owner="local",
                name="api",
                checked=now,
                data={"models": {MODEL: "listed", "private": "listed"}},
            )
        )
    assert await worker.pending(storage, now, CONFIG) == [KEY]

    def invalid(request):
        assert request.url.path.endswith("/" + KEY + "/endpoints")
        return httpx.Response(200, json={"data": ["private details"]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(invalid)) as client:
        await worker._Refresh(storage, client, CONFIG, now, {}).refresh_endpoints()
    assert "TypeError" in caplog.text
    assert "private details" not in caplog.text
    async with AsyncSession(storage) as session:
        latest = await session.get(db.PublicFeed, endpoint)
        assert latest.data == prior
        assert latest.checked == now - 10000


async def test_worker_reports_interrupted_inference_once(storage, caplog):
    await seed(storage, Policy())
    now = int(time.time())
    trace = "c" * 32
    async with AsyncSession(storage) as session, session.begin():
        session.add(
            db.RequestLog(
                owner="local",
                token_id="test",
                trace_id=trace,
                scope="x",
                requested="test",
                created=now - 8000,
                data={"outcome": "pending", "attempts": []},
            )
        )
        session.add(
            db.AdmissionLease(
                owner="local",
                trace_id=trace,
                project="app",
                created=now - 8000,
                expires=now - 300,
            )
        )
    offline = CONFIG.model_copy(update={"metadata_public_sync": False})
    await worker.sync(storage, offline)
    await worker.sync(storage, offline)
    assert caplog.text.count("Expired 1 unfinished request leases") == 1
    async with AsyncSession(storage) as session:
        row = await session.get(db.RequestLog, trace)
        assert row.data["outcome"] == "interrupted"

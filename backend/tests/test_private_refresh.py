"""Background metadata schedules, bounded work and failure isolation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from catalog_sync import private_refresh as jobs


@pytest.mark.parametrize("kind,limit", [("inventory", 2), ("quota", 8)])
async def test_bounded_cycle_isolates_failures(kind, limit):
    signals = Mock()
    job = (
        jobs.InventoryRefresh(None, {}, signals, 900)
        if kind == "inventory"
        else jobs.QuotaRefresh({}, signals, 900)
    )
    job.targets = AsyncMock(return_value=range(25))
    active = peak = 0
    seen = []

    async def refresh(target):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        seen.append(target)
        if target == 1:
            raise ValueError

    job.refresh = refresh
    await job.cycle()
    assert sorted(seen) == list(range(25))
    assert peak == limit
    signals.background_errors.labels.assert_called_once_with(kind)
    signals.background_errors.labels.return_value.inc.assert_called_once_with()


async def test_quota_discovery_retries_and_cancellation_stops_workers(monkeypatch):
    signals = Mock()
    account = SimpleNamespace(api=False)
    pool = SimpleNamespace(accounts=[account, SimpleNamespace(api=True)])
    job = jobs.QuotaRefresh({"local": pool}, signals, 900)
    assert job.delay(100) == 300
    targets = await job.targets()
    assert targets == [account]
    job.targets = AsyncMock(side_effect=[RuntimeError(), targets])
    job.delay = Mock(return_value=0)
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def read(target):
        assert target is account
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(jobs, "read_quota", read)
    task = asyncio.create_task(job.run())
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stopped.is_set()
    signals.background_errors.labels.assert_called_once_with("quota")
    assert job.targets.await_count == 2


async def test_inventory_refresh_checks_registration_before_provider_io(
    storage, monkeypatch
):
    from sqlmodel.ext.asyncio.session import AsyncSession
    from storage import database as db

    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        row.registered_at = 1
    refresh = AsyncMock()
    monkeypatch.setattr(jobs.insights, "refresh", refresh)
    job = jobs.InventoryRefresh(storage, {}, None, 900)
    assert job.delay(100) == 800
    assert job.delay(901) == 5
    assert "local" in await job.targets()
    await job.refresh("local")
    assert refresh.await_args.args[1].id == "local"
    assert refresh.await_args.kwargs == {"interactive": False}
    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        row.registered_at = None
    await job.refresh("local")
    refresh.assert_awaited_once()

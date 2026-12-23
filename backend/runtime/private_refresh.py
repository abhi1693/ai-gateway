"""Refresh workspace inventories and subscription quotas independently."""

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

import database as db
import insights
from connection_usage import read_quota
from model_facts import SyncSettings
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

if TYPE_CHECKING:
    from pool import Pool
    from telemetry import Signals

LOG = logging.getLogger(__name__)


class RefreshJob(ABC):
    label: str
    workers: int

    def __init__(self, pools, signals, interval):
        self.pools = pools
        self.signals = signals
        self.interval = interval

    @abstractmethod
    async def targets(self):
        """Snapshot the targets before any workers start."""

    @abstractmethod
    async def refresh(self, target):
        """Refresh one independent target."""

    def failed(self, exc):
        if self.signals:
            self.signals.background_errors.labels(self.label).inc()
        LOG.warning("Private %s refresh failed (%s)", self.label, type(exc).__name__)

    async def cycle(self):
        pending = iter(await self.targets())

        async def consume():
            for target in pending:
                try:
                    await self.refresh(target)
                except Exception as exc:  # noqa: BLE001 - isolate unrelated targets
                    self.failed(exc)

        # Bound the task count even with thousands of workspaces.
        async with asyncio.TaskGroup() as group:
            for _ in range(self.workers):
                group.create_task(consume())

    @abstractmethod
    def delay(self, elapsed):
        """Seconds to wait after the cycle completes."""

    async def run(self):
        while True:
            start = time.monotonic()
            try:
                await self.cycle()
            except Exception as exc:  # noqa: BLE001 - retry target discovery next cycle
                self.failed(exc)
            await asyncio.sleep(self.delay(time.monotonic() - start))


class InventoryRefresh(RefreshJob):
    label = "inventory"
    workers = 2

    def __init__(self, engine, pools, signals, interval):
        super().__init__(pools, signals, interval)
        self.engine = engine

    async def targets(self):
        async with AsyncSession(self.engine) as s:
            query = select(db.Workspace.id).where(
                db.Workspace.registered_at.is_not(None)
            )
            return (await s.exec(query)).all()

    async def refresh(self, owner):
        async with AsyncSession(self.engine) as s:
            row = await s.get(db.Workspace, owner)
        if row and row.registered_at:
            pool = self.pools.get(owner)
            await insights.refresh(
                self.engine, row, list(pool.accounts) if pool else [], interactive=False
            )

    def delay(self, elapsed):
        return max(5, self.interval - elapsed)


class QuotaRefresh(RefreshJob):
    label = "quota"
    workers = 8

    def delay(self, elapsed):
        return min(300, self.interval)

    async def targets(self):
        return [a for pool in self.pools.values() for a in pool.accounts if not a.api]

    async def refresh(self, account):
        await read_quota(account)


async def background(
    engine: AsyncEngine, pools: "dict[str,Pool]", signals: "Signals | None" = None
) -> None:
    interval = SyncSettings().metadata_catalog_seconds
    async with asyncio.TaskGroup() as group:
        group.create_task(InventoryRefresh(engine, pools, signals, interval).run())
        group.create_task(QuotaRefresh(pools, signals, interval).run())

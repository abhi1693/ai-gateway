"""Persistent configuration and router-owned driver lifecycle."""

import asyncio
import hashlib
import json
import secrets
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Iterable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal

from config.settings import CacheID, CachePolicy, Strict
from pydantic import Field, field_validator
from sqlalchemy import String, literal_column, select
from sqlmodel import col
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

from .coordinator import LocalCoordinator
from .policy import CacheSettings, Defaults, Effective, KiB, MiB, resolve
from .store import Drivers, ExactMatch, Limits, MemoryOptions, MemoryStore, Record


def tag(owner: str, kind: str = "workspace", value: str = "") -> str:
    return hashlib.sha256(json.dumps([owner, kind, value]).encode()).hexdigest()


class Connection(MemoryOptions):
    name: str = Field(min_length=1, max_length=64)
    driver: str = "memory"

    @field_validator("name", mode="before")
    @classmethod
    def trim(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("name")
    @classmethod
    def printable(cls, name: str) -> str:
        if not name.isprintable():
            raise ValueError("Invalid cache name")
        return name


class Configuration(Strict):
    defaults: Defaults = Field(default_factory=Defaults)
    connection_id: CacheID = "local"
    # Existing workspaces implicitly have this starter connection until removed.
    local_removed: bool = False
    connections: dict[CacheID, Connection] = Field(default_factory=dict, max_length=32)
    epoch: int = 1
    default_epoch: int = 1


@dataclass(frozen=True, slots=True)
class Snapshot:
    owner: str
    revision: int
    account_revision: int
    account: Defaults
    workspace: Configuration

    def effective(
        self,
        settings: CacheSettings,
        entry: CachePolicy | None = None,
        children: Iterable[CachePolicy] = (),
        ttl: int | None = None,
    ) -> Effective:
        return resolve(
            settings,
            self.account,
            self.workspace.defaults,
            entry,
            children,
            connection_id=self.workspace.connection_id,
            ttl=ttl,
        )

    @property
    def version(self) -> tuple[int, int, int]:
        return (self.revision, self.account_revision, self.workspace.epoch)


def snapshot(
    owner: str,
    revision: int,
    config: object,
    account_revision: int | None,
    account_config: object,
) -> Snapshot:
    return Snapshot(
        owner,
        revision,
        account_revision or 1,
        Defaults.model_validate(account_config or {}),
        Configuration.model_validate(config),
    )


async def current(
    session: AsyncSession, owner: str
) -> tuple[Snapshot | None, str | None]:
    w, a = db.Workspace, db.AccountProfile
    connection = await session.connection()
    row = (
        await connection.execute(
            select(
                col(w.id),
                col(w.revision),
                col(w.cache_config),
                col(a.cache_revision),
                col(a.cache_config),
                literal_column("(SELECT revision FROM catalogstate)", String),
            )
            .outerjoin(a, col(w.identity) == a.identity)
            .where(col(w.id) == owner)
        )
    ).first()
    return (snapshot(*row[:5]), row[5]) if row else (None, None)


@dataclass(slots=True)
class Activity:
    hits: int = 0
    misses: int = 0
    refreshes: int = 0
    coalesced: int = 0
    bypasses: dict[str, int] = field(default_factory=dict)
    errors: int = 0
    avoided_usd: Decimal = Decimal(0)
    unpriced: int = 0
    prompt_reads: int = 0
    prompt_writes: int = 0
    classifier_hits: int = 0


class Cache:
    def __init__(
        self, settings: CacheSettings | None = None, drivers: Drivers | None = None
    ) -> None:
        self.settings = settings or CacheSettings()
        self.drivers = drivers or Drivers()
        limit = self.settings.response_cache_max_bytes
        self.stores = {
            key: driver.create(limit) for key, driver in self.drivers.installed.items()
        }
        self.coordinator = LocalCoordinator(max_bytes=min(32 * MiB, limit))
        self.strategy = ExactMatch()
        self.activity: OrderedDict[str, Activity] = OrderedDict()

    def stats(self, bucket: str) -> Activity:
        value = self.activity.setdefault(bucket, Activity())
        self.activity.move_to_end(bucket)
        if len(self.activity) > 8192:
            self.activity.popitem(last=False)
        return value

    def local(self) -> Connection:
        return Connection(
            name="Local",
            memory_mib=max(1, self.settings.response_cache_max_bytes // MiB),
            entry_kib=max(1, self.settings.response_cache_max_entry_bytes // KiB),
        )

    def connection(self, config: Configuration, cid: str) -> Connection | None:
        if cid == "local":
            return None if config.local_removed else self.local()
        return config.connections.get(cid)

    def connections(self, config: Configuration) -> Iterator[tuple[str, Connection]]:
        if not config.local_removed:
            yield "local", self.local()
        yield from config.connections.items()

    def limits(self, owner: str, cid: str, connection: Connection) -> Limits:
        capacity = self.settings.response_cache_max_bytes
        entry = self.settings.response_cache_max_entry_bytes
        if cid != "local":
            capacity = min(capacity, connection.memory_mib * MiB)
            entry = min(entry, connection.entry_kib * KiB)
        return Limits(tag(owner, "connection", cid), capacity, min(capacity, entry))

    def valid(self, conn: Connection) -> bool:
        return (
            self.drivers.get(conn.driver) is not None
            and conn.memory_mib * MiB <= self.settings.response_cache_max_bytes
            and conn.entry_kib * KiB
            <= min(conn.memory_mib * MiB, self.settings.response_cache_max_entry_bytes)
        )

    async def available(self, connection: Connection) -> bool:
        store = self.stores.get(connection.driver)
        try:
            async with asyncio.timeout(0.5):
                return bool(store and await store.health())
        except (OSError, RuntimeError, ValueError):
            return False

    async def probe(self, conn: Connection) -> bool:
        # A disposable store cannot evict a customer entry or perturb LRU order.
        driver = self.drivers.get(conn.driver)
        if driver is None:
            return False
        key = secrets.token_hex(32)
        limits = Limits(
            key, min(conn.memory_mib * MiB, 4096), min(conn.entry_kib * KiB, 4096)
        )
        store = driver.create(limits.capacity)
        record = Record(secrets.token_bytes(32), time.time_ns())
        try:
            async with asyncio.timeout(2):
                if not await store.publish(key, record, 5, {key}, limits):
                    return False
                result = await store.read(key)
                return bool(
                    result
                    and result.record == record
                    and await store.delete(key, record.generation)
                    and not await store.read(key)
                )
        finally:
            await store.close()

    async def purge(self, owner: str, kind: str = "workspace", value: str = "") -> int:
        scope = tag(owner, kind, value)
        self.coordinator.purge(scope)
        count = 0
        for store in self.stores.values():
            count += await store.purge(scope)
        return count

    async def reject(self, trace: str) -> None:
        self.coordinator.reject(trace)
        for store in self.stores.values():
            await store.reject(trace)

    def expire(self) -> None:
        for store in self.stores.values():
            if isinstance(store, MemoryStore):
                store.expire()

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        async def cleanup() -> None:
            while True:
                await asyncio.sleep(30)
                self.expire()

        task = asyncio.create_task(cleanup())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.coordinator.close()
            await asyncio.gather(*(store.close() for store in self.stores.values()))
            self.activity.clear()

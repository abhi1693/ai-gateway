"""Portable response storage contracts and a router-wide bounded memory driver."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from dataclasses import asdict, dataclass, field
from heapq import heapify, heappop, heappush
from itertools import islice
from time import monotonic, time
from typing import TYPE_CHECKING, Protocol, override, runtime_checkable

from config.settings import Strict
from pydantic import Field

from .policy import CacheSettings, KiB, MiB

if TYPE_CHECKING:
    from inference.execution import Execution

    from .config import Connection, Snapshot
    from .keys import Options
    from .policy import Effective


@dataclass(frozen=True, slots=True)
class Limits:
    bucket: str
    capacity: int
    entry: int


@dataclass(frozen=True, slots=True)
class Origin:
    """Allowlisted routing metadata. Never retain the request or its credentials."""

    trace_id: str
    requested: str
    connection: str
    model: str
    streaming: bool
    chat_id: str | None
    turn: int | None


@dataclass(frozen=True, slots=True)
class Record:
    payload: bytes
    generation: int
    origin: Origin | None = None
    # Keep identity out of Origin, whose fields are sent to the browser.
    playground_author: str | None = field(default=None, repr=False)

    def visible_origin(self, member: str) -> Origin | None:
        if self.origin and self.origin.chat_id and self.playground_author != member:
            return None
        return self.origin


@dataclass(frozen=True, slots=True)
class CachedEntry(Origin):
    created: float
    expires: float
    hits: int
    size_bytes: int


@dataclass(frozen=True, slots=True)
class CachePage:
    items: list[CachedEntry]
    total: int


@runtime_checkable
class InspectableStore(Protocol):
    """Optional inspection capability. Neither read operation promotes an entry."""

    async def list_entries(
        self, bucket: str, offset: int, limit: int, search: str, *, member: str
    ) -> CachePage: ...

    async def peek(
        self, bucket: str, trace: str, *, member: str
    ) -> tuple[str, Record] | None: ...
    async def note_hit(self, key: str, generation: int) -> None: ...


@dataclass(frozen=True, slots=True)
class Read:
    record: Record
    remaining: float


class ResponseStore(Protocol):
    async def read(self, key: str) -> Read | None: ...
    async def publish(
        self, key: str, record: Record, ttl: int, tags: AbstractSet[str], limits: Limits
    ) -> bool: ...
    async def delete(self, key: str, generation: int) -> bool: ...
    async def purge(self, tag: str) -> int: ...
    async def track(self, trace: str, key: str, generation: int) -> bool: ...
    async def reject(self, trace: str) -> bool: ...
    async def health(self) -> bool: ...
    async def close(self) -> None: ...


class MatchStrategy(Protocol):
    capabilities: frozenset[str]

    def key(
        self,
        run: Execution,
        options: Options,
        snapshot: Snapshot,
        connection: Connection,
        effective: Effective,
        catalog_revision: str | None,
        body: str,
    ) -> str: ...

    async def lookup(self, store: ResponseStore, key: str) -> Read | None: ...
    async def write(
        self,
        store: ResponseStore,
        key: str,
        record: Record,
        ttl: int,
        tags: AbstractSet[str],
        limits: Limits,
    ) -> bool: ...


class ExactMatch:
    capabilities = frozenset({"exact"})

    def key(
        self,
        run: Execution,
        options: Options,
        snapshot: Snapshot,
        connection: Connection,
        effective: Effective,
        catalog_revision: str | None,
        body: str,
    ) -> str:
        from .keys import lookup_key

        return lookup_key(
            run, options, snapshot, connection, effective, catalog_revision, body
        )

    async def lookup(self, store: ResponseStore, key: str) -> Read | None:
        return await store.read(key)

    async def write(
        self,
        store: ResponseStore,
        key: str,
        record: Record,
        ttl: int,
        tags: AbstractSet[str],
        limits: Limits,
    ) -> bool:
        return await store.publish(key, record, ttl, tags, limits)


@dataclass(frozen=True, slots=True)
class Embedding:
    vector: tuple[float, ...]
    model_version: str
    dimensions: int
    input_tokens: int


class EmbeddingProvider(Protocol):
    async def embed(self, text: str) -> Embedding: ...


@dataclass(frozen=True, slots=True)
class Reference:
    partition: str
    key: str
    generation: int
    score: float


class VectorIndex(Protocol):
    async def upsert(
        self, partition: str, embedding: Embedding, key: str, generation: int, ttl: int
    ) -> None: ...
    async def search(
        self, partition: str, embedding: Embedding, limit: int
    ) -> list[Reference]: ...
    async def delete(self, partition: str, key: str, generation: int) -> None: ...
    async def purge(self, partition: str) -> None: ...


async def vector_candidates(
    store: ResponseStore,
    index: VectorIndex,
    partition: str,
    embedding: Embedding,
    *,
    limit: int,
    minimum: float,
) -> list[Reference]:
    """A candidate still requires the ordinary binding and admission checks."""
    valid = []
    for ref in (await index.search(partition, embedding, limit))[:limit]:
        if ref.partition == partition and minimum <= ref.score <= 1:
            result = await store.read(ref.key)
            if result and result.record.generation == ref.generation:
                valid.append(ref)
    return valid


@dataclass(slots=True)
class CacheUsage:
    size: int = 0
    entries: int = 0
    evictions: int = 0
    expirations: int = 0


@dataclass(slots=True)
class _Entry:
    record: Record
    expires: float
    tags: frozenset[str]
    bucket: str
    created: float
    ttl: int
    hits: int = 0
    traces: set[str] = field(default_factory=set)


class MemoryStore(ResponseStore, InspectableStore):
    """All buckets share one LRU. Operations are atomic on the router event loop."""

    def __init__(
        self,
        capacity: int,
        *,
        clock: Callable[[], float] = monotonic,
        max_entries: int = 32768,
        max_traces: int = 65536,
    ) -> None:
        self.capacity = capacity
        self.clock = clock
        self.max_entries = max_entries
        self.max_traces = max_traces
        self.size = 0
        self.entries: OrderedDict[str, _Entry] = OrderedDict()
        self.expiries: list[tuple[float, str]] = []
        self.buckets: dict[str, OrderedDict[str, None]] = {}
        self.stats: OrderedDict[str, CacheUsage] = OrderedDict()
        self.traces: dict[str, str] = {}
        self.closed = False

    def usage(self, bucket: str) -> CacheUsage:
        return self.stats.get(bucket, CacheUsage())

    @override
    async def list_entries(
        self, bucket: str, offset: int, limit: int, search: str, *, member: str
    ) -> CachePage:
        now = self.clock()
        needle = search.strip().casefold()
        items = []
        total = 0
        for key in reversed(self.buckets.get(bucket, {})):
            item = self.entries[key]
            origin = item.record.visible_origin(member)
            if (
                not origin
                or item.expires <= now
                or self.traces.get(origin.trace_id) != key
            ):
                continue
            if needle and not any(
                needle in field.casefold()
                for field in (
                    origin.requested,
                    origin.connection,
                    origin.model,
                    origin.trace_id,
                    "Playground" if origin.chat_id else "API",
                )
            ):
                continue
            if offset <= total < offset + limit:
                items.append(
                    CachedEntry(
                        **asdict(origin),
                        created=item.created,
                        expires=item.created + item.ttl,
                        hits=item.hits,
                        size_bytes=len(item.record.payload),
                    )
                )
            total += 1
        return CachePage(items, total)

    @override
    async def peek(
        self, bucket: str, trace: str, *, member: str
    ) -> tuple[str, Record] | None:
        key = self.traces.get(trace)
        if key is None:
            return None
        entry = self.entries[key]
        origin = entry.record.visible_origin(member)
        if (
            entry.bucket != bucket
            or entry.expires <= self.clock()
            or not origin
            or origin.trace_id != trace
        ):
            return None
        return key, entry.record

    @override
    async def note_hit(self, key: str, generation: int) -> None:
        entry = self.entries.get(key)
        if entry and entry.record.generation == generation:
            entry.hits += 1

    def _remove(self, key: str, *, evict: bool = False, expired: bool = False) -> None:
        value = self.entries.pop(key)
        for trace in value.traces:
            self.traces.pop(trace, None)
        size = len(value.record.payload)
        self.size -= size
        usage = self.stats[value.bucket]
        usage.size -= size
        usage.entries -= 1
        usage.evictions += int(evict)
        usage.expirations += int(expired)
        self.buckets[value.bucket].pop(key)
        if not usage.entries:
            del self.buckets[value.bucket]

    def expire(self) -> None:
        now = self.clock()
        # Different TTLs make expiry order independent of LRU. Avoid a full
        # scan on each write and ignore old deadlines after replacement.
        while self.expiries and self.expiries[0][0] <= now:
            deadline, key = heappop(self.expiries)
            item = self.entries.get(key)
            if item and item.expires == deadline:
                self._remove(key, expired=True)
        # Bound obsolete heap records left by purges, refreshes and evictions.
        if len(self.expiries) > 2 * len(self.entries) + 64:
            self.expiries = [(v.expires, k) for k, v in self.entries.items()]
            heapify(self.expiries)
        if len(self.stats) > self.max_entries:
            excess = len(self.stats) - self.max_entries
            unused = (bucket for bucket in self.stats if bucket not in self.buckets)
            evicted = tuple(islice(unused, excess))
            for bucket in evicted:
                del self.stats[bucket]

    def resize(self, limits: Limits) -> None:
        self.expire()
        bucket = limits.bucket
        keys = self.buckets.get(bucket)
        if not keys:
            return
        oversized = [
            key for key in keys if len(self.entries[key].record.payload) > limits.entry
        ]
        for key in oversized:
            self._remove(key, evict=True)
        self._trim(limits)

    def _trim(self, limits: Limits) -> None:
        while self.stats[limits.bucket].size > limits.capacity:
            self._remove(next(iter(self.buckets[limits.bucket])), evict=True)
        while self.size > self.capacity or len(self.entries) > self.max_entries:
            self._remove(next(iter(self.entries)), evict=True)

    @override
    async def read(self, key: str) -> Read | None:
        item = self.entries.get(key)
        if not item:
            return None
        remaining = item.expires - self.clock()
        if remaining <= 0:
            self._remove(key, expired=True)
            return None
        self.entries.move_to_end(key)
        self.buckets[item.bucket].move_to_end(key)
        return Read(item.record, remaining)

    @override
    async def publish(
        self, key: str, record: Record, ttl: int, tags: AbstractSet[str], limits: Limits
    ) -> bool:
        size = len(record.payload)
        if (
            self.closed
            or ttl <= 0
            or not 0 < size <= min(limits.entry, limits.capacity, self.capacity)
            or not self.max_entries
        ):
            return False
        self.expire()
        previous = self.entries.get(key)
        if previous:
            if previous.record.generation >= record.generation:
                return False
            self._remove(key)
        bucket = limits.bucket
        self.entries[key] = _Entry(
            record, self.clock() + ttl, frozenset(tags), bucket, time(), ttl
        )
        heappush(self.expiries, (self.entries[key].expires, key))
        self.buckets.setdefault(bucket, OrderedDict())[key] = None
        usage = self.stats.setdefault(bucket, CacheUsage())
        usage.entries += 1
        usage.size += size
        self.size += size
        self._trim(limits)
        return True

    @override
    async def delete(self, key: str, generation: int) -> bool:
        entry = self.entries.get(key)
        if not entry or entry.record.generation != generation:
            return False
        self._remove(key)
        return True

    @override
    async def purge(self, tag: str) -> int:
        keys = [key for key, item in self.entries.items() if tag in item.tags]
        for key in keys:
            self._remove(key)
        return len(keys)

    @override
    async def track(self, trace: str, key: str, generation: int) -> bool:
        if len(self.traces) >= self.max_traces:
            self.expire()
        entry = self.entries.get(key)
        if not entry or entry.record.generation != generation:
            return False
        if len(self.traces) >= self.max_traces:
            self._remove(key, evict=True)
            return False
        self.traces[trace] = key
        entry.traces.add(trace)
        return True

    @override
    async def reject(self, trace: str) -> bool:
        key = self.traces.get(trace)
        if key is None:
            return False
        return await self.delete(key, self.entries[key].record.generation)

    @override
    async def health(self) -> bool:
        return not self.closed

    @override
    async def close(self) -> None:
        self.closed = True
        self.entries.clear()
        self.expiries.clear()
        self.stats.clear()
        self.buckets.clear()
        self.traces.clear()
        self.size = 0


class MemoryOptions(Strict):
    memory_mib: int = Field(ge=1)
    entry_kib: int = Field(ge=1)

    @classmethod
    def maximum(cls, settings: CacheSettings) -> dict[str, int]:
        return {
            "memory_mib": settings.response_cache_max_bytes // MiB,
            "entry_kib": settings.response_cache_max_entry_bytes // KiB,
        }

    @classmethod
    def defaults(cls, settings: CacheSettings) -> dict[str, int]:
        limits = cls.maximum(settings)
        size = min(64, limits["memory_mib"])
        return {"memory_mib": size, "entry_kib": min(limits["entry_kib"], size * KiB)}


@dataclass(frozen=True)
class Driver:
    key: str
    create: Callable[[int], ResponseStore]
    capabilities: frozenset[str] = frozenset({"exact", "deduplicate"})
    options: type[MemoryOptions] = MemoryOptions
    label: str = "In memory · this router"


class Drivers:
    def __init__(self) -> None:
        self.installed: dict[str, Driver] = {}
        self.register(Driver("memory", MemoryStore))

    def register(self, driver: Driver) -> None:
        if (
            driver.key in self.installed
            or not ExactMatch.capabilities <= driver.capabilities
        ):
            raise ValueError("Duplicate or unsupported cache driver")
        self.installed[driver.key] = driver

    def get(self, key: str) -> Driver | None:
        return self.installed.get(key)

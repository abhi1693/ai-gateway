import asyncio
import json
from dataclasses import asdict

import pytest
from caching.coordinator import LocalCoordinator, Outcome
from caching.policy import CacheSettings, Defaults, resolve
from caching.store import (
    Driver,
    Drivers,
    Embedding,
    ExactMatch,
    Limits,
    MemoryStore,
    Origin,
    Record,
    Reference,
    ResponseStore,
    VectorIndex,
    vector_candidates,
)
from config.settings import CachePolicy
from pydantic import ValidationError


def test_cache_settings_ignore_environment(monkeypatch):
    # Policies come from the saved account, workspace and alias settings.
    for field in CacheSettings.model_fields:
        monkeypatch.setenv(field.upper(), "unexpected")
    defaults = CacheSettings()
    assert defaults.response_cache_policy == defaults.prompt_cache_policy == "opt_in"
    assert defaults.response_cache_ttl_seconds == 300
    assert defaults.response_cache_mode == "exact"


def test_cache_policy():
    operator = CacheSettings()
    assert not resolve(operator).response
    assert not resolve(operator).prompt
    entry = CachePolicy(
        response={"policy": "on", "ttl_seconds": 3600},
        prompt={"policy": "on", "allow_explicit_writes": True},
    )
    child = CachePolicy(
        response={"mode": "deduplicate", "ttl_seconds": 90},
        prompt={"allow_explicit_writes": False},
    )
    enabled = resolve(operator, entry=entry)
    assert enabled.response
    assert enabled.prompt
    assert enabled.writes
    assert enabled.ttl_seconds == 3600
    assert enabled.mode == "exact"
    assert enabled.connection_id == "local"
    result = resolve(operator, entry=entry, children=[child])
    assert result.mode == "deduplicate"
    assert result.ttl_seconds == 90
    assert result.prompt
    assert not result.writes
    assert not resolve(operator, children=[entry]).response
    account = Defaults(response="on", prompt="off", ttl_seconds=75)
    workspace = Defaults(response="on", prompt="on")
    result = resolve(operator, account, workspace)
    assert result.response
    assert not result.prompt
    assert result.ttl_seconds == 75
    assert not resolve(operator, account, workspace, entry).prompt
    blocked = CacheSettings(response_cache_policy="off")
    assert not resolve(blocked, account, workspace, entry).response
    assert not resolve(operator, account, Defaults(response="off"), entry).response
    other = CachePolicy(response={"connection_id": "a" * 32})
    assert not resolve(operator, entry=entry, children=[other]).response
    assert resolve(operator, entry=entry, ttl=30).ttl_seconds == 30
    assert resolve(operator, entry=entry, ttl=86400).ttl_seconds == 3600
    for invalid in (
        {"mode": "semantic"},
        {"policy": "true"},
        {"ttl_seconds": 0},
        {"ttl_seconds": 86401},
        {"ttl_seconds": True},
        {"url": "foo"},
    ):
        with pytest.raises(ValidationError):
            CachePolicy(response=invalid)
    with pytest.raises(ValidationError):
        CacheSettings(response_cache_max_entry_bytes=10**10)


class WireStore:
    """Substitute network boundary. No object or monotonic timestamp crosses it."""

    def __init__(self, clock):
        self.server = MemoryStore(2048, clock=clock)

    async def publish(self, key, record, ttl, tags, limits):
        encoded = json.dumps(
            [
                key,
                record.payload.hex(),
                record.generation,
                asdict(record.origin) if record.origin else None,
                record.playground_author,
                ttl,
                list(tags),
                asdict(limits),
            ]
        )
        key, payload, generation, origin, author, ttl, tags, limits = json.loads(
            encoded
        )
        return await self.server.publish(
            key,
            Record(
                bytes.fromhex(payload),
                generation,
                Origin(**origin) if origin else None,
                author,
            ),
            ttl,
            frozenset(tags),
            Limits(**limits),
        )

    async def read(self, key):
        return await self.server.read(key)

    async def delete(self, key, generation):
        return await self.server.delete(key, generation)

    async def purge(self, tag):
        return await self.server.purge(tag)

    async def track(self, trace, key, generation):
        return await self.server.track(trace, key, generation)

    async def reject(self, trace):
        return await self.server.reject(trace)

    async def health(self):
        return await self.server.health()

    async def close(self):
        await self.server.close()


@pytest.mark.parametrize(
    "factory", [lambda clock: MemoryStore(2048, clock=clock), WireStore]
)
async def test_cache_store_contract(factory):
    now = 0
    store: ResponseStore = factory(lambda: now)
    limits = Limits("one", 1024, 512)
    args = (10, frozenset({"token", "chat"}), limits)
    assert await store.health()
    origin = Origin("trace", "m", "provider", "m", False, "chat", 1)
    assert await store.publish("key", Record(b"old", 1, origin, "alice"), *args)
    now = 3
    result = await store.read("key")
    assert result.record.payload == b"old"
    assert result.record.visible_origin("alice") == origin
    assert result.record.visible_origin("bob") is None
    assert result.remaining == 7
    assert await store.publish("key", Record(b"new", 3), *args)
    assert not await store.publish("key", Record(b"late", 2), *args)
    assert not await store.delete("key", 1)
    assert (await store.read("key")).record.payload == b"new"
    assert await store.purge("other") == 0
    assert await store.purge("chat") == 1
    assert not await store.read("key")
    assert not await store.publish("big", Record(b"x" * 513, 4), *args)
    assert await store.publish("key", Record(b"final", 5), *args)
    now = 13
    assert not await store.read("key")
    await store.close()
    assert not await store.health()


async def test_cache_store_shared_lru_resize_and_generation_feedback():
    store = MemoryStore(1024)
    one = Limits("one", 900, 750)
    two = Limits("two", 900, 750)
    for key, size, limits in [("a", 400, one), ("b", 400, two)]:
        assert await store.publish(key, Record(b"x" * size, 1), 10, frozenset(), limits)
    await store.read("a")
    assert await store.publish("c", Record(b"c" * 300, 2), 10, frozenset(), one)
    assert not await store.read("b")
    store.resize(Limits("one", 600, 399))
    assert not await store.read("a")
    assert (await store.read("c")).record.generation == 2
    assert store.usage("one").size == 300
    assert await store.track("trace", "c", 2)
    assert await store.publish("c", Record(b"replacement", 3), 10, frozenset(), one)
    assert not await store.reject("trace")
    assert await store.track("hit", "c", 3)
    assert await store.reject("hit")
    assert store.usage("one").entries == 0


async def test_cache_coordinator():
    owner = LocalCoordinator(max_groups=1, max_followers=2, max_bytes=256)
    first = owner.acquire("key", {"root"})
    assert first.leader
    assert not owner.acquire("other", set())
    waiting = owner.acquire("key", {"root"})
    joining = owner.acquire("key", {"root"})
    assert not waiting.leader
    assert not owner.acquire("key", set())
    assert owner.reserve(first, 140)
    assert not owner.reserve(first, 120)
    task = asyncio.create_task(owner.wait(waiting))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    owner.dispatch(first)
    owner.finish(first, Outcome("ready", Record(b"answer", 1)))
    next_owner = owner.acquire("key", set())
    assert next_owner.leader
    owner.finish(first, Outcome("retry"))
    assert (await owner.wait(joining)).record.payload == b"answer"
    timed = owner.acquire("key", set())
    timeout_context = asyncio.timeout(0.001)
    with pytest.raises(TimeoutError):
        async with timeout_context:
            await owner.wait(timed)
    assert next_owner.leader
    assert owner.reserve(next_owner, 250)
    owner.finish(next_owner, Outcome("retry"))
    first = owner.acquire("key", {"alias"})
    waiting = owner.acquire("key", {"alias"})
    owner.purge("alias")
    assert (await owner.wait(waiting)).kind == "invalidated"
    assert not owner.current(first)


async def test_cache_probe_unavailable_driver():
    from caching.config import Cache, Connection

    cache = Cache()
    missing = Connection(
        name="Unavailable", driver="missing", memory_mib=1, entry_kib=1
    )
    async with cache.lifespan():
        assert not await cache.probe(missing)
        assert await cache.probe(cache.local())


async def test_cache_driver_and_vector_scope():
    drivers = Drivers()
    memory = drivers.get("memory")
    with pytest.raises(ValueError):
        drivers.register(memory)
    empty_driver = Driver("bad", MemoryStore, frozenset())
    with pytest.raises(ValueError):
        drivers.register(empty_driver)
    assert not drivers.get("redis")
    store = MemoryStore(4096)
    match = ExactMatch()
    limits = Limits("one", 1024, 512)
    assert await match.write(store, "key", Record(b"answer", 2), 10, {"one"}, limits)
    assert (await match.lookup(store, "key")).record.generation == 2

    class Embedder:
        async def embed(self, text):
            return Embedding((0.0, 1.0), "test-v1", 2, 1)

    class Index(VectorIndex):
        async def search(self, partition, embedding, limit):
            return [
                Reference("foreign", "key", 2, 1),
                Reference("one", "key", 1, 1),
                Reference("one", "key", 2, 0.4),
                Reference("one", "key", 2, 0.98),
            ][:limit]

    async def candidates():
        return await vector_candidates(
            store, Index(), "one", await Embedder().embed("text"), limit=4, minimum=0.9
        )

    assert [item.score for item in await candidates()] == [0.98]
    await store.purge("one")
    assert not await candidates()


@pytest.mark.parametrize(
    "pressure", ["resize", "bucket", "router", "entries", "traces"]
)
async def test_cache_store_expires_before_evicting_live_data(pressure):
    now = 0
    store = MemoryStore(
        8 if pressure == "router" else 16,
        clock=lambda: now,
        max_entries=2 if pressure == "entries" else 10,
        max_traces=2 if pressure == "traces" else 10,
    )
    bucket = Limits("one", 8 if pressure == "bucket" else 16, 4)
    more = Limits("two", 16, 4) if pressure == "router" else bucket
    assert await store.publish("keep", Record(b"live", 1), 60, set(), bucket)
    assert await store.track("source", "keep", 1)
    assert await store.publish("old", Record(b"soon", 2), 1, set(), bucket)
    assert await store.track("expired", "old", 2)
    now = 2
    if pressure == "resize":
        store.resize(Limits("one", 4, 4))
    elif pressure == "traces":
        assert await store.track("hit", "keep", 1)
    else:
        assert await store.publish("new", Record(b"more", 3), 60, set(), more)
    assert await store.read("keep")
    assert "expired" not in store.traces
    assert store.usage("one").expirations == 1
    assert store.usage("one").evictions == 0


async def test_cache_store_renewal_discards_stale_expiry_deadlines():
    now = 0
    store = MemoryStore(16, clock=lambda: now)
    limits = Limits("one", 16, 4)
    for generation in range(200):
        ttl = 60 if generation == 199 else 1
        assert await store.publish(
            "same", Record(b"data", generation), ttl, set(), limits
        )
    assert len(store.expiries) < 100
    now = 2
    store.expire()
    assert (await store.read("same")).record.generation == 199
    now = 60
    store.expire()
    assert not store.entries
    assert not store.expiries
    assert store.usage("one").expirations == 1


async def test_per_bucket_eviction_preserves_other_tenants_and_respects_recent_reads():
    store = MemoryStore(128)
    one = Limits("one", 6, 3)
    two = Limits("two", 6, 3)
    for key, limits in (("other", two), ("a", one), ("b", one)):
        assert await store.publish(key, Record(b"abc", 1), 30, set(), limits)
    assert await store.read("a")
    assert await store.publish("c", Record(b"new", 2), 30, set(), one)
    assert await store.read("b") is None
    assert (await store.read("a")).record.payload == b"abc"
    assert (await store.read("other")).record.payload == b"abc"
    assert store.usage("one").evictions == 1
    assert store.usage("two").evictions == 0
    assert store.usage("one").size == 6


async def test_expiry_bounds_inactive_bucket_statistics_without_losing_live_usage():
    store = MemoryStore(128, max_entries=2)
    for bucket in ("live", "old", "current"):
        assert await store.publish(
            bucket, Record(b"value", 1), 60, set(), Limits(bucket, 32, 16)
        )
        if bucket == "old":
            assert await store.delete(bucket, 1)
    store.expire()
    assert len(store.stats) == 2
    assert store.usage("live").entries == 1
    assert store.usage("current").size == 5


async def test_trace_capacity_prevents_untrackable_replays_without_evicting_other_generations():
    store = MemoryStore(128, max_traces=1)
    limits = Limits("one", 128, 64)
    for key in ("first", "second"):
        assert await store.publish(key, Record(b"value", 2), 30, set(), limits)
    assert not await store.track("old", "first", 1)
    assert await store.track("current", "first", 2)
    assert not await store.track("overflow", "second", 2)
    assert await store.read("second") is None
    assert await store.read("first")
    assert await store.reject("current")
    assert store.usage("one").entries == 0


async def test_coordinator_close_releases_waiters_and_retracts_undelivered_results():
    coordinator = LocalCoordinator(max_bytes=256)
    pending = coordinator.acquire("pending", set())
    waiting = coordinator.acquire("pending", set())
    ready = coordinator.acquire("ready", set())
    receiving = coordinator.acquire("ready", set())
    assert coordinator.reserve(pending, 128)
    assert coordinator.reserve(ready, 128)
    coordinator.finish(ready, Outcome("ready", Record(b"value", 1)))
    coordinator.close()
    assert not coordinator.current(pending)
    assert (await coordinator.wait(waiting)).kind == "invalidated"
    assert (await coordinator.wait(receiving)).kind == "invalidated"
    assert coordinator.reserved == 0


async def test_driver_failure_disables_cache_and_disposes_of_rejected_probe():
    from caching.config import Cache

    class Unavailable(MemoryStore):
        async def health(self):
            raise OSError("offline")

    probes = []

    def create(capacity):
        store = Unavailable(capacity, max_entries=0)
        probes.append(store)
        return store

    drivers = Drivers()
    drivers.register(Driver("offline", create))
    cache = Cache(drivers=drivers)
    connection = cache.local().model_copy(update={"driver": "offline"})
    async with cache.lifespan():
        assert not await cache.available(connection)
        assert not await cache.probe(connection)
        assert probes[1].closed
        assert not probes[0].closed
    assert probes[0].closed


def test_activity_retains_recently_used_buckets_at_capacity():
    from caching.config import Cache

    cache = Cache()
    cache.stats("active").hits = 7
    cache.stats("idle").misses = 9
    for key in range(8190):
        cache.stats(str(key))
    assert cache.stats("active").hits == 7
    cache.stats("new")
    assert cache.stats("idle").misses == 0
    assert cache.stats("active").hits == 7


async def test_cache_lifespan_expires_idle_records_without_a_subsequent_read(
    monkeypatch,
):
    from types import SimpleNamespace

    from caching import config

    cache = config.Cache()
    memory = cache.stores["memory"]
    now = 100
    memory.clock = lambda: now
    limits = Limits("idle", 100, 64)
    assert await memory.publish("key", Record(b"answer", 1), 10, set(), limits)
    expired = asyncio.Event()

    async def tick(seconds):
        nonlocal now
        if now == 100:
            now += seconds
            return
        expired.set()
        await asyncio.Future()

    monkeypatch.setattr(
        config,
        "asyncio",
        SimpleNamespace(
            sleep=tick, create_task=asyncio.create_task, gather=asyncio.gather
        ),
    )
    async with cache.lifespan():
        await asyncio.wait_for(expired.wait(), 2)
        assert memory.usage("idle").entries == 0
        assert memory.usage("idle").expirations == 1
    assert not await memory.health()

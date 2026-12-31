"""Shared public catalog sync. No provider credentials or private URLs."""

import asyncio
import json
import logging
import re
import signal
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from decimal import Decimal

import httpx
from catalog_sync import catalog_client, public_models
from catalog_sync.model_facts import (
    GROK_FEED,
    GROK_STABLE,
    SyncSettings,
    endpoints,
    grok_version,
    identity,
    public_catalog,
    public_id,
)
from concurrency.async_work import TLS, complete, compute, decode
from costs import journal
from model_registry.store import synchronize
from observability import rollups
from price_feeds import FEEDS
from protocols.router_json import unique_object
from sqlalchemy import Delete, delete, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession
from sqlmodel import col
from storage import database as db
from storage import job_store

import catalog

ENDPOINT_PREFIX = "endpoint/"

type Parser = Callable[[object], Mapping[str, object]]
type FeedJob = tuple[str, str, Parser]

REFRESH_ERRORS = (
    httpx.HTTPError,
    ValueError,
    TypeError,
    ArithmeticError,
    LookupError,
    AttributeError,
    TimeoutError,
    RecursionError,
    SQLAlchemyError,
)
BASE = "https://openrouter.ai/api/v1/models"
LOG = logging.getLogger("metadata")
PRICE_URLS = {feed.url for feed in FEEDS.values()}


async def download(client: httpx.AsyncClient, url: str) -> object:
    async with asyncio.timeout(30), client.stream("GET", url) as response:
        response.raise_for_status()
        buf = bytearray()
        limit = 64 if url == GROK_STABLE else 32 * 1024**2
        async for chunk in response.aiter_bytes():
            if len(buf) + len(chunk) > limit:
                raise ValueError("oversized feed")
            buf.extend(chunk)
        if url == GROK_STABLE:
            return buf.decode("ascii").strip()
        if url in PRICE_URLS:
            # Prevent a tiny nonzero JSON price from underflowing to a free rate.
            return await decode(
                buf, object_pairs_hook=unique_object, parse_float=Decimal
            )
        return await decode(buf)


async def save(
    engine: AsyncEngine, key: str, data: Mapping[str, object], now: int
) -> None:
    payload = await compute(json.dumps, data, allow_nan=False, separators=(",", ":"))
    async with engine.begin() as conn:
        await conn.execute(
            text("""
            INSERT INTO publicfeed (key, checked, data)
            VALUES (:key, :now, CAST(:payload AS json))
            ON CONFLICT (key) DO UPDATE SET checked = EXCLUDED.checked, data = EXCLUDED.data
            WHERE publicfeed.checked <= EXCLUDED.checked
        """),
            {"key": key, "now": now, "payload": payload},
        )


def _expired_minutes(now: int) -> Delete:
    return delete(db.ModelMinute).where(col(db.ModelMinute.minute) < now - 30 * 86400)


async def pending(engine: AsyncEngine, now: int, settings: SyncSettings) -> list[str]:
    async with AsyncSession(engine) as s, s.begin():
        await s.execute(_expired_minutes(now))
        await s.execute(
            delete(db.PublicFeed).where(
                col(db.PublicFeed.key).like("endpoint/%"),
                col(db.PublicFeed.checked) < now - 7 * 86400,
            )
        )
        times = dict(
            (
                await s.execute(
                    select(col(db.PublicFeed.key), col(db.PublicFeed.checked)).where(
                        col(db.PublicFeed.key).like("endpoint/%")
                    )
                )
            ).all()
        )
        ids = set(
            (
                await s.execute(
                    text(
                        "SELECT json_object_keys(data) FROM publicfeed WHERE key = 'openrouter'"
                    )
                )
            ).scalars()
        )
        if not ids:
            return []
        # Only request public IDs already in the shared feed, never private slugs.
        keys = set()
        async for name, models, providers in await s.stream(
            select(
                col(db.InventorySnapshot.name),
                col(db.InventorySnapshot.data)["models"],
                col(db.Workspace.config)["providers"],
            )
            .join(db.Workspace, col(db.Workspace.id) == col(db.InventorySnapshot.owner))
            .execution_options(yield_per=16)
        ):
            provider: str | None = "openai"
            if name in providers:
                provider, _ = identity({"providers": providers, "accounts": {}}, name)
            for model in catalog.visible_names(models):
                key = public_id(provider, model)
                if (
                    key is not None
                    and key in ids
                    and re.fullmatch(
                        r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.:-]*", key
                    )
                    and times.get(ENDPOINT_PREFIX + key, 0)
                    <= now - settings.metadata_endpoint_seconds
                ):
                    keys.add(key)
        return sorted(keys, key=lambda k: (times.get(ENDPOINT_PREFIX + k, 0), k))


async def prune(engine: AsyncEngine, now: int) -> None:
    async with engine.begin() as c:
        await c.execute(_expired_minutes(now))


@asynccontextmanager
async def _sync_lock(engine: AsyncEngine) -> AsyncIterator[AsyncConnection | None]:
    # Keep the session lock across HTTP without holding a database transaction.
    async with engine.connect() as conn:
        await conn.execution_options(isolation_level="AUTOCOMMIT")
        try:
            acquired = await conn.scalar(text("SELECT pg_try_advisory_lock(47201852)"))
        except BaseException:
            await conn.invalidate()
            raise
        if not acquired:
            yield None
            return
        try:
            yield conn
        finally:
            try:
                await complete(
                    conn.execute(text("SELECT pg_advisory_unlock(47201852)"))
                )
            except BaseException:
                await conn.invalidate()
                raise


async def _maintenance(engine: AsyncEngine, now: int) -> None:
    from costs import totals

    await job_store.cleanup(engine)
    interrupted = await journal.cleanup(engine, now)
    if interrupted:
        LOG.warning("Expired %d unfinished request leases", interrupted)
    tasks: tuple[tuple[str, Callable[[], Awaitable[object]]], ...] = (
        ("Monitoring", lambda: rollups.refresh(engine, now, interrupted)),
        ("Cost", lambda: totals.refresh(engine, now)),
    )
    for label, refresh in tasks:
        try:
            await refresh()
        except (SQLAlchemyError, ValueError, TypeError, KeyError) as exc:
            LOG.warning("%s refresh failed (%s)", label, type(exc).__name__)
    await synchronize(engine, now)


async def _due_feeds(
    conn: AsyncConnection, now: int, settings: SyncSettings
) -> list[FeedJob]:
    feed = db.PublicFeed
    times = dict(
        (
            await conn.execute(
                select(col(feed.key), col(feed.checked)).where(
                    col(feed.key).in_([GROK_FEED, "openrouter", *FEEDS])
                )
            )
        ).all()
    )
    jobs: list[FeedJob] = []
    # Fetch only the public release pointer for installations with Grok OAuth.
    if (
        not settings.grok_client_version
        and times.get(GROK_FEED, 0) <= now - 6 * 3600
        and await conn.scalar(text("""
            SELECT 1 FROM workspace
            WHERE jsonb_path_exists(config::jsonb, '$.providers.* ? (@.oauth == "xai")')
            LIMIT 1
        """))
    ):
        jobs.append((GROK_FEED, GROK_STABLE, grok_version))
    if times.get("openrouter", 0) <= now - settings.metadata_catalog_seconds:
        jobs.append(("openrouter", BASE, public_catalog))
    jobs.extend(
        (key, feed.url, feed.parse)
        for key, feed in FEEDS.items()
        if times.get(key, 0) <= now - settings.metadata_price_seconds
    )
    return jobs


class _Refresh:
    """One sync cycle, sharing the HTTP client and concurrency limit."""

    def __init__(
        self,
        engine: AsyncEngine,
        client: httpx.AsyncClient,
        settings: SyncSettings,
        now: int,
        retry_after: dict[str, int],
    ) -> None:
        self.engine = engine
        self.client = client
        self.settings = settings
        self.now = now
        self.retry_after = retry_after
        self.slots = asyncio.Semaphore(4)

    async def refresh_catalog(self, conn: AsyncConnection) -> None:
        origin = self.settings.model_catalog_url
        if not origin:
            return
        feed = db.PublicFeed
        key = public_models.SOURCE
        try:
            saved = (
                await conn.execute(
                    select(
                        col(feed.checked),
                        col(feed.data)[public_models.INDEX]["origin"].as_string(),
                    ).where(col(feed.key) == key)
                )
            ).first()
            if (
                saved
                and saved[1] == origin
                and saved[0] > self.now - self.settings.metadata_catalog_seconds
            ):
                return
            previous = (
                await conn.scalar(select(col(feed.data)).where(col(feed.key) == key))
                if saved
                else {}
            ) or {}
            async with self.slots:
                data = await catalog_client.refresh(
                    self.client, origin, previous, self.now
                )
            if data is previous:
                # A 304 updates the poll schedule, never the source checks.
                await conn.execute(
                    update(feed).where(col(feed.key) == key).values(checked=self.now)
                )
            else:
                await save(self.engine, key, data, self.now)
        except REFRESH_ERRORS as exc:
            LOG.warning("Catalog refresh failed (%s)", type(exc).__name__)

    async def fetch(self, key: str, url: str, parse: Parser) -> None:
        async with self.slots:
            endpoint = key.startswith(ENDPOINT_PREFIX)
            try:
                raw = await download(self.client, url)
                details = None
                if endpoint:
                    if not isinstance(raw, dict) or not isinstance(
                        raw.get("data"), dict
                    ):
                        raise TypeError("Expected endpoint metadata")
                    details = raw["data"]
                if details is not None and details["id"] != key[9:]:
                    # Aliases can resolve to another public release. Keep the last match.
                    delay = self.settings.metadata_endpoint_seconds
                    self.retry_after[key[9:]] = self.now + delay
                    LOG.warning(
                        "Ignored endpoint statistics for a different model ID. Retrying in %d seconds.",
                        delay,
                    )
                    return
                data = await compute(parse, raw)
                # Only an explicitly empty endpoint list is a valid empty snapshot.
                if not data and not (
                    details is not None and details["endpoints"] == []
                ):
                    raise ValueError("empty catalog")
                await save(self.engine, key, data, int(time.time()))
            except httpx.HTTPStatusError as exc:
                # Only public catalog IDs reach this path. Never log URLs or bodies.
                status = exc.response.status_code
                if endpoint and status in (404, 410):
                    delay = max(
                        self.settings.metadata_catalog_seconds,
                        self.settings.metadata_endpoint_seconds,
                    )
                    self.retry_after[key[9:]] = self.now + delay
                    LOG.info(
                        "OpenRouter endpoint statistics unavailable for %s (HTTP %d). Retrying in %d seconds.",
                        key[9:],
                        status,
                        delay,
                    )
                    return
                LOG.warning("Feed refresh failed (%s, HTTP %d)", key, status)
            except REFRESH_ERRORS as exc:
                LOG.warning("Feed refresh failed (%s, %s)", key, type(exc).__name__)

    async def refresh_endpoints(self) -> None:
        keys = [
            key
            for key in await pending(self.engine, self.now, self.settings)
            if key not in self.retry_after
        ]
        if not keys:
            return
        # Rotate failures too, avoiding starvation during partial outages.
        start = (self.now // 60 * 100) % len(keys)
        batch = (keys[start:] + keys[:start])[:100]
        for i in range(0, len(batch), 4):
            await asyncio.gather(
                *(
                    self.fetch(
                        ENDPOINT_PREFIX + key,
                        BASE + "/" + key + "/endpoints",
                        endpoints,
                    )
                    for key in batch[i : i + 4]
                )
            )
            await asyncio.sleep(0.35)


async def sync(
    engine: AsyncEngine,
    settings: SyncSettings,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    retry_after: dict[str, int] | None = None,
) -> None:
    now = int(time.time())
    if retry_after is None:
        retry_after = {}
    for name, due in retry_after.copy().items():
        if due <= now:
            del retry_after[name]
    async with _sync_lock(engine) as conn:
        if conn is None:
            return
        await _maintenance(engine, now)
        if not settings.metadata_public_sync:
            await prune(engine, now)
            return
        jobs = await _due_feeds(conn, now, settings)
        async with httpx.AsyncClient(
            transport=transport,
            verify=TLS,
            trust_env=False,
            follow_redirects=False,
            timeout=12,
        ) as client:
            cycle = _Refresh(engine, client, settings, now, retry_after)
            await asyncio.gather(
                cycle.refresh_catalog(conn), *(cycle.fetch(*job) for job in jobs)
            )
            await cycle.refresh_endpoints()


async def serve(engine: AsyncEngine) -> None:
    settings = SyncSettings()
    await db.wait_current(engine)
    LOG.info("Metadata worker ready")
    retry_after: dict[str, int] = {}
    while True:
        start = time.monotonic()
        try:
            await sync(engine, settings, retry_after=retry_after)
        except REFRESH_ERRORS as exc:
            LOG.warning("Sync failed (%s)", type(exc).__name__)
        await asyncio.sleep(max(5, 60 - time.monotonic() + start))


async def main() -> None:
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    if task is None:
        raise RuntimeError("Metadata worker requires a cancellable task")
    engine = db.engine()
    loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        await serve(engine)
    except asyncio.CancelledError:
        LOG.info("Stopping metadata worker")
        raise
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        await engine.dispose()


if __name__ == "__main__":
    from api import console

    console.configure()
    LOG.info("Metadata worker started")
    with suppress(asyncio.CancelledError):
        asyncio.run(main())

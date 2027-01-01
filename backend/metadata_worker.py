"""Shared public catalog sync. No provider credentials or private URLs."""

import asyncio
import json
import logging
import re
import signal
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress

import httpx
from catalog_sync import catalog_client, public_models
from catalog_sync.model_facts import (
    GROK_FEED,
    GROK_STABLE,
    SyncSettings,
    grok_version,
)
from concurrency.async_work import TLS, complete, compute
from costs import journal
from model_registry.store import synchronize
from observability import rollups
from sqlalchemy import Delete, delete, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlmodel import col
from storage import database as db
from storage import job_store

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
LOG = logging.getLogger("metadata")
CHANGE_INTERVAL = 300


async def grok_release(client: httpx.AsyncClient) -> dict[str, str]:
    async with asyncio.timeout(30), client.stream("GET", GROK_STABLE) as response:
        response.raise_for_status()
        buf = bytearray()
        async for chunk in response.aiter_bytes():
            if len(buf) + len(chunk) > 64:
                raise ValueError("oversized feed")
            buf.extend(chunk)
        return grok_version(buf.decode("ascii").strip())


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


async def _grok_due(conn: AsyncConnection, now: int, settings: SyncSettings) -> bool:
    # Only the CLI release pointer is needed for an unpinned Grok OAuth client.
    if settings.grok_client_version:
        return False
    checked = await conn.scalar(
        select(col(db.PublicFeed.checked)).where(col(db.PublicFeed.key) == GROK_FEED)
    )
    return (checked or 0) <= now - 6 * 3600 and bool(await conn.scalar(text("""
            SELECT 1 FROM workspace
            WHERE jsonb_path_exists(config::jsonb, '$.providers.* ? (@.oauth == "xai")')
            LIMIT 1
        """)))


async def _refresh_catalog(
    engine: AsyncEngine,
    conn: AsyncConnection,
    client: httpx.AsyncClient,
    settings: SyncSettings,
    now: int,
    retry_after: dict[str, int],
) -> None:
    origin = settings.model_catalog_url
    if not origin or origin in retry_after:
        return
    feed = db.PublicFeed
    match = col(feed.key) == public_models.SOURCE
    saved = (
        await conn.execute(
            select(
                col(feed.checked),
                col(feed.data)[public_models.INDEX]["origin"].as_string(),
                col(feed.data)[public_models.INDEX]["next_change"].as_integer(),
            ).where(match)
        )
    ).first()
    if (
        saved
        and saved[1] == origin
        and saved[0] > now - settings.metadata_catalog_seconds
        and not (saved[2] and saved[0] < saved[2] <= now)
    ):
        # Events can prompt an early poll. Even an empty event log cannot
        # postpone the full index check for source freshness or removals.
        changes = origin + "/v1/changes"
        if saved[0] > now - CHANGE_INTERVAL or changes in retry_after:
            return
        retry_after[changes] = now + CHANGE_INTERVAL
        if not await catalog_client.has_changes(client, origin, saved[0]):
            return
    previous = (
        await conn.scalar(select(col(feed.data)).where(match)) if saved else {}
    ) or {}
    data = await catalog_client.refresh(client, origin, previous, now)
    if data is previous:
        # A 304 updates the poll schedule, never the source checks.
        await conn.execute(update(feed).where(match).values(checked=now))
    else:
        await save(engine, public_models.SOURCE, data, now)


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
        await prune(engine, now)
        if not settings.metadata_public_sync:
            return
        async with httpx.AsyncClient(
            transport=transport,
            verify=TLS,
            trust_env=False,
            follow_redirects=False,
            timeout=12,
        ) as client:
            try:
                await _refresh_catalog(engine, conn, client, settings, now, retry_after)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 429:
                    delay = exc.response.headers.get("Retry-After", "")
                    seconds = int(delay) if re.fullmatch(r"[0-9]{1,10}", delay) else 60
                    retry_after[settings.model_catalog_url] = int(time.time()) + seconds
                LOG.warning("Catalog refresh failed (HTTP %d)", status)
            except REFRESH_ERRORS as exc:
                LOG.warning("Catalog refresh failed (%s)", type(exc).__name__)
            if await _grok_due(conn, now, settings):
                try:
                    await save(engine, GROK_FEED, await grok_release(client), now)
                except REFRESH_ERRORS as exc:
                    LOG.warning("Grok release check failed (%s)", type(exc).__name__)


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

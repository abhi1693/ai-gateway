"""Shared public catalog sync. No provider credentials or private URLs."""

import asyncio
import json
import logging
import re
import signal
import time
from decimal import Decimal

import database as db
import httpx
import job_store
import journal
import rollups
from async_work import TLS, complete, compute, decode
from model_facts import (
    GROK_FEED,
    GROK_STABLE,
    SyncSettings,
    endpoints,
    grok_version,
    identity,
    public_catalog,
    public_id,
)
from model_registry.store import synchronize
from price_feeds import FEEDS
from router_json import unique_object
from sqlalchemy import delete, text
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

BASE = "https://openrouter.ai/api/v1/models"
LOG = logging.getLogger("metadata")
PRICE_URLS = {feed.url for feed in FEEDS.values()}


async def download(client, url):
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


async def save(engine, key, data, now):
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


async def pending(engine, now, settings):
    async with AsyncSession(engine) as s, s.begin():
        await s.exec(
            delete(db.ModelMinute).where(db.ModelMinute.minute < now - 30 * 86400)
        )
        await s.exec(
            delete(db.PublicFeed).where(
                db.PublicFeed.key.like("endpoint/%"),
                db.PublicFeed.checked < now - 7 * 86400,
            )
        )
        times = dict(
            (await s.exec(select(db.PublicFeed.key, db.PublicFeed.checked))).all()
        )
        ids = set(
            (
                await s.exec(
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
                db.InventorySnapshot.name,
                db.InventorySnapshot.data["models"],
                db.Workspace.config["providers"],
            )
            .join(db.Workspace, db.Workspace.id == db.InventorySnapshot.owner)
            .execution_options(yield_per=16)
        ):
            provider = "openai"
            if name in providers:
                provider, _ = identity({"providers": providers, "accounts": {}}, name)
            for model in models:
                key = public_id(provider, model)
                if (
                    key in ids
                    and re.fullmatch(
                        r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.:-]*", key
                    )
                    and times.get("endpoint/" + key, 0)
                    <= now - settings.metadata_endpoint_seconds
                ):
                    keys.add(key)
        return sorted(keys, key=lambda k: (times.get("endpoint/" + k, 0), k))


async def prune(engine, now):
    async with engine.begin() as c:
        await c.execute(
            delete(db.ModelMinute).where(db.ModelMinute.minute < now - 30 * 86400)
        )


async def sync(engine, settings, transport=None, *, retry_after=None):
    now = int(time.time())
    if retry_after is None:
        retry_after = {}
    for name, due in list(retry_after.items()):
        if due <= now:
            del retry_after[name]
    # The metadata process owns its own pool. This session only coordinates
    # singleton refreshes and never holds an open transaction during HTTP.
    async with engine.connect() as conn:
        await conn.execution_options(isolation_level="AUTOCOMMIT")
        try:
            if not await conn.scalar(text("SELECT pg_try_advisory_lock(47201852)")):
                return
        except BaseException:
            await conn.invalidate()
            raise
        try:
            times = dict(
                (
                    await conn.execute(select(db.PublicFeed.key, db.PublicFeed.checked))
                ).all()
            )
            await job_store.cleanup(engine)
            if interrupted := await journal.cleanup(engine, now):
                LOG.warning("Expired %d unfinished request leases", interrupted)
            try:
                await rollups.refresh(engine, now, interrupted)
            except (SQLAlchemyError, ValueError, TypeError, KeyError) as exc:
                LOG.warning("Monitoring refresh failed (%s)", type(exc).__name__)
            from costs import totals

            try:
                await totals.refresh(engine, now)
            except (SQLAlchemyError, ValueError, TypeError, KeyError) as exc:
                LOG.warning("Cost refresh failed (%s)", type(exc).__name__)
            await synchronize(engine, now)
            if not settings.metadata_public_sync:
                await prune(engine, now)
                return
            async with httpx.AsyncClient(
                transport=transport,
                verify=TLS,
                trust_env=False,
                follow_redirects=False,
                timeout=12,
            ) as client:
                slots = asyncio.Semaphore(4)

                async def refresh(key, url, parse):
                    async with slots:
                        try:
                            raw = await download(client, url)
                            endpoint = key.startswith("endpoint/")
                            if endpoint and raw["data"]["id"] != key[9:]:
                                # An alias can resolve to another public release.
                                # Leave the last matching data and its timestamp alone.
                                retry_after[key[9:]] = (
                                    now + settings.metadata_endpoint_seconds
                                )
                                LOG.warning(
                                    "Ignored endpoint statistics for a different model ID. Retrying in %d seconds.",
                                    settings.metadata_endpoint_seconds,
                                )
                                return
                            data = await compute(parse, raw)
                            # A virtual model can have no individual endpoints.
                            # Cache that explicit answer for the usual interval.
                            # Invalid entries and empty model feeds stay failures.
                            if not data and not (
                                endpoint and raw["data"]["endpoints"] == []
                            ):
                                raise ValueError("empty catalog")
                            await save(engine, key, data, int(time.time()))
                        except (
                            httpx.HTTPError,
                            ValueError,
                            TypeError,
                            ArithmeticError,
                            LookupError,
                            AttributeError,
                            TimeoutError,
                            RecursionError,
                            SQLAlchemyError,
                        ) as exc:
                            LOG.warning(
                                "Feed refresh failed (%s, %s)",
                                key.split("/")[0],
                                type(exc).__name__,
                            )

                jobs = []
                # Only fetch a public release pointer for installations using
                # Grok OAuth. Never pass a user URL, account ID or access token.
                if (
                    not settings.grok_client_version
                    and times.get(GROK_FEED, 0) <= now - 6 * 3600
                    and await conn.scalar(
                        text("""
                        SELECT 1 FROM workspace
                        WHERE jsonb_path_exists(config::jsonb, '$.providers.* ? (@.oauth == "xai")')
                        LIMIT 1
                    """)
                    )
                ):
                    jobs.append(refresh(GROK_FEED, GROK_STABLE, grok_version))
                if (
                    times.get("openrouter", 0)
                    <= now - settings.metadata_catalog_seconds
                ):
                    jobs.append(refresh("openrouter", BASE, public_catalog))
                jobs.extend(
                    refresh(key, feed.url, feed.parse)
                    for key, feed in FEEDS.items()
                    if times.get(key, 0) <= now - settings.metadata_price_seconds
                )
                await asyncio.gather(*jobs)
                keys = [
                    key
                    for key in await pending(engine, now, settings)
                    if key not in retry_after
                ]
                # Rotate failures too, avoiding starvation during partial outages.
                if keys:
                    start = (now // 60 * 100) % len(keys)
                    batch = (keys[start:] + keys[:start])[:100]
                    for i in range(0, len(batch), 4):
                        await asyncio.gather(
                            *(
                                refresh(
                                    "endpoint/" + key,
                                    BASE + "/" + key + "/endpoints",
                                    endpoints,
                                )
                                for key in batch[i : i + 4]
                            )
                        )
                        await asyncio.sleep(0.35)
        finally:
            try:
                await complete(
                    conn.execute(text("SELECT pg_advisory_unlock(47201852)"))
                )
            except BaseException:
                await conn.invalidate()
                raise


async def serve(engine):
    settings = SyncSettings()
    await db.wait_current(engine)
    LOG.info("Metadata worker ready")
    retry_after = {}
    while True:
        start = time.monotonic()
        try:
            await sync(engine, settings, retry_after=retry_after)
        except (
            httpx.HTTPError,
            ValueError,
            TypeError,
            ArithmeticError,
            LookupError,
            AttributeError,
            TimeoutError,
            RecursionError,
            SQLAlchemyError,
        ) as exc:
            LOG.warning("Sync failed (%s)", type(exc).__name__)
        await asyncio.sleep(max(5, 60 - time.monotonic() + start))


async def main():
    engine = db.engine()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    try:
        await serve(engine)
    except asyncio.CancelledError:
        LOG.info("Stopping metadata worker")
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        await engine.dispose()


if __name__ == "__main__":
    import console

    console.configure()
    LOG.info("Metadata worker started")
    asyncio.run(main())

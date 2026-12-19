"""Shared public catalog sync. No provider credentials or private URLs."""

import asyncio
import json
import logging
import re
import signal
import time

import database as db
import httpx
import journal
import rollups
from model_facts import (
    SyncSettings,
    developer_catalog,
    endpoints,
    identity,
    public_catalog,
    public_id,
)
from sqlalchemy import delete, text
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

BASE = "https://openrouter.ai/api/v1/models"
LOG = logging.getLogger("metadata")


async def download(client, url):
    async with asyncio.timeout(30), client.stream("GET", url) as response:
        response.raise_for_status()
        buf = bytearray()
        async for chunk in response.aiter_bytes():
            if len(buf) + len(chunk) > 32 * 1024**2:
                raise ValueError("oversized catalog")
            buf.extend(chunk)
        return json.loads(buf)


def save(engine, key, data, now):
    if not data:
        raise ValueError("empty catalog")
    with Session(engine) as s, s.begin():
        s.merge(db.PublicFeed(key=key, checked=now, data=data))


def pending(engine, now, settings):
    with Session(engine) as s, s.begin():
        s.execute(
            delete(db.ModelMinute).where(db.ModelMinute.minute < now - 30 * 86400)
        )
        s.execute(
            delete(db.PublicFeed).where(
                db.PublicFeed.key.like("endpoint/%"),
                db.PublicFeed.checked < now - 7 * 86400,
            )
        )
        times = dict(s.exec(select(db.PublicFeed.key, db.PublicFeed.checked)).all())
        feed = s.get(db.PublicFeed, "openrouter")
        if not feed:
            return []
        # Only request public IDs already in the shared feed, never private slugs.
        keys = set()
        for snapshot, providers in s.exec(
            select(db.InventorySnapshot, db.Workspace.config["providers"]).join(
                db.Workspace, db.Workspace.id == db.InventorySnapshot.owner
            )
        ):
            provider = "openai"
            if snapshot.name in providers:
                provider, _ = identity(
                    {"providers": providers, "accounts": {}}, snapshot.name
                )
            for model in snapshot.data["models"]:
                key = public_id(provider, model)
                if (
                    key in feed.data
                    and re.fullmatch(
                        r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.:-]*", key
                    )
                    and times.get("endpoint/" + key, 0)
                    <= now - settings.metadata_endpoint_seconds
                ):
                    keys.add(key)
        return sorted(keys, key=lambda k: (times.get("endpoint/" + k, 0), k))


async def sync(engine, settings, transport=None):
    now = int(time.time())
    with engine.connect() as conn:
        if not conn.scalar(text("SELECT pg_try_advisory_lock(47201852)")):
            return
        try:
            times = dict(
                conn.execute(select(db.PublicFeed.key, db.PublicFeed.checked)).all()
            )
            conn.commit()
            if interrupted := await asyncio.to_thread(journal.cleanup, engine, now):
                LOG.warning("Expired %d unfinished request leases", interrupted)
            try:
                await asyncio.to_thread(rollups.refresh, engine, now, interrupted)
            except (SQLAlchemyError, ValueError, TypeError, KeyError) as exc:
                LOG.warning("Monitoring refresh failed (%s)", type(exc).__name__)
            if not settings.metadata_public_sync:
                with engine.begin() as c:
                    c.execute(
                        delete(db.ModelMinute).where(
                            db.ModelMinute.minute < now - 30 * 86400
                        )
                    )
                return
            async with httpx.AsyncClient(
                transport=transport, trust_env=False, follow_redirects=False, timeout=12
            ) as client:
                slots = asyncio.Semaphore(4)

                async def refresh(key, url, parse):
                    async with slots:
                        try:
                            raw = await download(client, url)
                            if (
                                key.startswith("endpoint/")
                                and raw["data"]["id"] != key[9:]
                            ):
                                raise ValueError("wrong endpoint")
                            data = await asyncio.to_thread(parse, raw)
                            await asyncio.to_thread(
                                save, engine, key, data, int(time.time())
                            )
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
                for key, url, parse, ttl in (
                    (
                        "openrouter",
                        BASE,
                        public_catalog,
                        settings.metadata_catalog_seconds,
                    ),
                    (
                        "models.dev",
                        "https://models.dev/api.json?type=all",
                        developer_catalog,
                        settings.metadata_models_dev_seconds,
                    ),
                ):
                    if times.get(key, 0) <= now - ttl:
                        jobs.append(refresh(key, url, parse))
                await asyncio.gather(*jobs)
                keys = await asyncio.to_thread(pending, engine, now, settings)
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
            conn.rollback()
            conn.execute(text("SELECT pg_advisory_unlock(47201852)"))


async def serve(engine):
    settings = SyncSettings()
    await db.wait_current(engine)
    LOG.info("Metadata worker ready")
    while True:
        start = time.monotonic()
        try:
            await sync(engine, settings)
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
        engine.dispose()


if __name__ == "__main__":
    import console

    console.configure()
    LOG.info("Metadata worker started")
    asyncio.run(main())

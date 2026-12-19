"""Join workspace inventory to shared reference data, outside the inference path."""

import asyncio
import logging
import time

import catalog
import database as db
import measurements
from connection_usage import read_quota
from fastapi import HTTPException
from model_facts import DEV_IDS, PRICES, SyncSettings, identity, public_id, reference_id
from pydantic import Field
from settings import Strict
from sqlalchemy import JSON, String, any_, cast, func, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlmodel import Session, select


class Overrides(Strict):
    context: int | None = Field(default=None, gt=0, le=10**10)
    output: int | None = Field(default=None, gt=0, le=10**10)
    input_usd: float | None = Field(default=None, ge=0, le=10**8, allow_inf_nan=False)
    output_usd: float | None = Field(default=None, ge=0, le=10**8, allow_inf_nan=False)


class OverrideInput(Strict):
    revision: int
    model: str = Field(min_length=1, max_length=256)
    values: Overrides


class Insight(Strict):
    reasoning_efforts: list[str] | None = None
    values: dict[str, float | bool]
    sources: dict[str, str]
    times: dict[str, int]
    expires: list[int] = Field(default_factory=list)
    stale: list[str]
    overrides: Overrides
    windows: dict[str, dict[str, float]]
    endpoints: dict[str, dict[str, float | bool]]
    subscription: bool


def save_override(engine, user, name, body):
    with Session(engine) as s, s.begin():
        row = s.get(db.Workspace, user["owner"], with_for_update=True)
        if (
            not row
            or row.identity != user["identity"]
            or not row.registered_at
            or row.revision != body.revision
        ):
            raise HTTPException(409, "Workspace changed. Refresh and retry.")
        snapshot = s.get(db.InventorySnapshot, (row.id, name))
        if not snapshot or body.model not in snapshot.data["models"]:
            raise HTTPException(404, "Refresh the model catalog.")
        values = body.values.model_dump(exclude_none=True)
        if identity(row.config, name)[1] and PRICES.intersection(values):
            raise HTTPException(400, "Subscription usage is quota based.")
        old = s.get(db.ModelOverride, (row.id, name, body.model))
        if values:
            s.merge(
                db.ModelOverride(
                    owner=row.id,
                    name=name,
                    model=body.model,
                    checked=int(time.time()),
                    data=values,
                )
            )
        elif old:
            s.delete(old)
        row.revision += 1
        return row.revision


def persist(engine, row, items, facts, now):
    with Session(engine) as s, s.begin():
        revision = s.exec(
            select(db.Workspace.revision)
            .where(db.Workspace.id == row.id)
            .with_for_update()
        ).first()
        if revision != row.revision:
            return
        for item in items:
            if "models" not in item:
                continue
            name = item["source"].split("/", 1)[1]
            visible = {k: v for k, v in item["models"].items() if v != "hidden"}
            data = {
                "models": visible,
                "defaults": item["defaults"],
                "facts": {k: facts.get(name, {}).get(k, {}) for k in visible},
            }
            old = s.get(db.InventorySnapshot, (row.id, name))
            if not old or old.checked <= now:
                s.merge(
                    db.InventorySnapshot(
                        owner=row.id, name=name, checked=now, data=data
                    )
                )


def reference_feeds(session, config, snapshots, ranking):
    """Project only trusted public keys. Never download feeds for private URLs."""
    providers = set()
    models = set()
    for name, snap in snapshots.items():
        provider, _ = identity(config, name)
        if not provider or not snap.data["models"]:
            continue
        providers.add(DEV_IDS.get(provider, provider))
        for model in snap.data["models"]:
            if key := public_id(provider, model):
                models.add(key)
    if not providers:
        return {}
    # These feeds are large JSON objects. Filter them in PostgreSQL before
    # transferring or deserializing them. Array binds keep query size bounded.
    feed = db.PublicFeed
    entry = func.json_each(feed.data).table_valued("key", "value")
    query = (
        select(
            feed.key,
            feed.checked,
            func.json_object_agg(entry.c.key, entry.c.value, type_=JSON).label("data"),
        )
        .select_from(feed)
        .join(entry, true())
        .where(
            (
                (feed.key == "models.dev")
                & (entry.c.key == any_(cast(sorted(providers), ARRAY(String))))
            )
            | (
                (feed.key == "openrouter")
                & (entry.c.key == any_(cast(sorted(models), ARRAY(String))))
            )
        )
        .group_by(feed.key, feed.checked)
    )
    feeds = {r.key: r for r in session.exec(query)}
    if not ranking and models:
        endpoints = ["endpoint/" + key for key in sorted(models)]
        rows = session.exec(
            select(feed).where(feed.key == any_(cast(endpoints, ARRAY(String))))
        )
        feeds.update((f.key, f) for f in rows)
    return feeds


def enrich(engine, row, items, quotas, settings, *, ranking=False):
    names = {item["source"].split("/", 1)[1] for item in items}
    now = int(time.time())
    with Session(engine) as s:
        # Ranking has just loaded a revision-checked workspace in snapshot().
        # Interactive refresh, on the other hand, awaited provider I/O first.
        if (
            not ranking
            and s.scalar(select(db.Workspace.revision).where(db.Workspace.id == row.id))
            != row.revision
        ):
            raise HTTPException(409, "Workspace changed. Refresh and retry.")
        snapshots = {
            x.name: x
            for x in s.exec(
                select(db.InventorySnapshot).where(
                    db.InventorySnapshot.owner == row.id,
                    db.InventorySnapshot.name.in_(names),
                )
            )
        }
        overrides = {
            (x.name, x.model): x
            for x in s.exec(
                select(db.ModelOverride).where(
                    db.ModelOverride.owner == row.id, db.ModelOverride.name.in_(names)
                )
            )
        }
        usage = {
            x.name: x.activity.get("quota")
            for x in s.exec(
                select(db.ConnectionUsage).where(
                    db.ConnectionUsage.owner == row.id,
                    db.ConnectionUsage.name.in_(names),
                )
            )
        }
        windows = measurements.summary(
            s, row.id, now, targets=names if ranking else None
        )
        feeds = (
            reference_feeds(s, row.config, snapshots, ranking)
            if settings.metadata_public_sync
            else {}
        )
    for item in items:
        name = item["source"].split("/", 1)[1]
        item["quota"] = quotas.get(name) or usage.get(name)
        snap = snapshots.get(name)
        if not snap:
            continue
        provider, sub = identity(row.config, name)
        item["checked"] = snap.checked
        if "error" in item:
            item["models"] = {
                m: ("disabled" if m in row.disabled.get(name, ()) else "listed")
                for m in snap.data["models"]
            }
            item["defaults"] = snap.data["defaults"]
        item["insights"] = {}
        for model, native in snap.data["facts"].items():
            item["insights"][model] = combine(
                provider,
                sub,
                model,
                native,
                snap,
                feeds,
                overrides,
                windows,
                name,
                now,
                settings,
                "error" in item,
            )
    return items


def combine(
    provider,
    sub,
    model,
    native,
    snap,
    feeds,
    overrides,
    windows,
    name,
    now,
    settings,
    failed,
):
    key = public_id(provider, model)
    facts = {}
    sources = {}
    times = {"Provider": snap.checked}
    stale = []
    expires = []

    def add(label, data, checked, ttl):
        if data or label == "Provider":
            times[label] = checked
            if ttl:
                expires.append(checked + ttl)
            if ttl and (now >= checked + ttl or (label == "Provider" and failed)):
                stale.append(label)
            for k, v in data.items():
                if sub and k in PRICES:
                    continue
                facts[k] = v
                sources[k] = label

    if provider and (dev := feeds.get("models.dev")):
        data = dev.data.get(DEV_IDS.get(provider, provider), {}).get(
            reference_id(provider, model), {}
        )
        add(
            "Models.dev",
            data,
            dev.checked,
            settings.metadata_models_dev_seconds,
        )
    if key and (feed := feeds.get("openrouter")):
        data = feed.data.get(key, {})
        if provider != "openrouter":
            data = {
                k: v
                for k, v in data.items()
                if k.endswith("_index")
                or (k in ("context", "output") and k not in facts)
            }
        add("OpenRouter", data, feed.checked, settings.metadata_catalog_seconds)
    endpoint = feeds.get("endpoint/" + key) if key else None
    if endpoint:
        times["Endpoints"] = endpoint.checked
        if now >= endpoint.checked + settings.metadata_endpoint_seconds:
            stale.append("Endpoints")
    native = dict(native)
    efforts = native.pop("reasoning_efforts", None)
    add("Provider", native, snap.checked, settings.metadata_catalog_seconds)
    over = overrides.get((name, model))
    if over:
        add("Override", over.data, over.checked, None)
    stats = windows.get((name, model), {})
    if all(k in facts and sources[k] not in stale for k in ("input_usd", "output_usd")):
        for metrics in stats.values():
            if metrics["samples"] == metrics["requests"]:
                metrics["estimate_usd"] = (
                    metrics["input_tokens"] * facts["input_usd"]
                    + metrics["output_tokens"] * facts["output_usd"]
                ) / 1e6
    return {
        "reasoning_efforts": efforts,
        "values": facts,
        "sources": sources,
        "times": times,
        "expires": expires,
        "stale": stale,
        "overrides": over.data if over else {},
        "windows": stats,
        "endpoints": endpoint.data if endpoint else {},
        "subscription": sub,
    }


async def refresh(engine, row, accounts, *, interactive=True, settings=None):
    facts = {}
    now = int(time.time())
    items = await catalog.inventory(db.configuration(row), row, accounts, engine, facts)
    await asyncio.to_thread(persist, engine, row, items, facts, now)
    if interactive:
        quotas = {
            a.name: a.usage_report for a in accounts if getattr(a, "usage_report", None)
        }
        return await asyncio.to_thread(
            enrich, engine, row, items, quotas, settings or SyncSettings()
        )
    return None


async def background(engine, pools):
    settings = SyncSettings()
    due = 0

    def owners():
        with Session(engine) as s:
            return s.exec(
                select(db.Workspace.id).where(db.Workspace.registered_at.is_not(None))
            ).all()

    def load(owner):
        with Session(engine) as s:
            return s.get(db.Workspace, owner)

    while True:
        try:
            for pool in list(pools.values()):
                for account in list(pool.accounts):
                    if not account.api:
                        await read_quota(account)
            if time.monotonic() >= due:
                registered = await asyncio.to_thread(owners)
                due = time.monotonic() + settings.metadata_catalog_seconds
                for owner in registered:
                    try:
                        row = await asyncio.to_thread(load, owner)
                        pool = pools.get(owner)
                        await refresh(
                            engine,
                            row,
                            list(pool.accounts) if pool else [],
                            interactive=False,
                        )
                    except Exception as exc:  # noqa: BLE001 - isolate workspace refresh failures from serving
                        logging.getLogger(__name__).warning(
                            "Inventory sync failed (%s)", type(exc).__name__
                        )
        except Exception as exc:  # noqa: BLE001 - isolate workspace refresh failures from serving
            logging.getLogger(__name__).warning(
                "Private metadata refresh failed (%s)", type(exc).__name__
            )
        await asyncio.sleep(min(300, max(5, due - time.monotonic())))

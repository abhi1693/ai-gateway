"""Join workspace inventory to shared reference data, outside the inference path."""

import asyncio
import json
import logging
import time

import database as db
import measurements
from async_work import compute
from connection_usage import read_quota
from costs.pricing import REVIEW_TTL, valid_private_rates
from fastapi import HTTPException
from model_facts import PRICES, SyncSettings, identity, public_id
from model_registry.resolve import adapter
from model_registry.schema import Price, offering_id
from price_feeds import FEEDS, select_prices
from price_feeds.rates import price_id
from providers import ImageProfile
from pydantic import Field
from settings import Strict
from sqlalchemy import JSON, String, any_, cast, func, or_, text, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

import catalog


class Overrides(Strict):
    context: int | None = Field(default=None, gt=0, le=10**10)
    output: int | None = Field(default=None, gt=0, le=10**10)
    input_usd: float | None = Field(default=None, ge=0, le=10**8, allow_inf_nan=False)
    output_usd: float | None = Field(default=None, ge=0, le=10**8, allow_inf_nan=False)
    rates: list[Price] | None = Field(default=None, min_length=1, max_length=32)


class OverrideInput(Strict):
    revision: int
    model: str = Field(min_length=1, max_length=256)
    values: Overrides


class PublicPrices(Strict):
    source: str
    expires: int
    rates: list[Price]


class Insight(Strict):
    public_prices: PublicPrices | None = None
    model_id: str | None = None
    image_profile: ImageProfile | None = None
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


async def save_override(engine, user, name, body):
    async with AsyncSession(engine) as s, s.begin():
        row = await s.get(db.Workspace, user["owner"], with_for_update=True)
        if (
            not row
            or row.identity != user["identity"]
            or not row.registered_at
            or row.revision != body.revision
        ):
            raise HTTPException(409, "Workspace changed. Refresh and retry.")
        snapshot = await s.get(db.InventorySnapshot, (row.id, name))
        if not snapshot or body.model not in snapshot.data["models"]:
            raise HTTPException(404, "Refresh the model catalog.")
        values = body.values.model_dump(exclude_none=True)
        rates = body.values.rates or []
        base = [
            Price(direction=d, usd=values[d + "_usd"])
            for d in ("input", "output")
            if d + "_usd" in values
        ]
        if not valid_private_rates([*base, *rates]):
            raise HTTPException(
                422,
                "Choose supported billing units and avoid overlapping rates with the same priority.",
            )
        if identity(row.config, name)[1] and (rates or PRICES.intersection(values)):
            raise HTTPException(400, "Subscription usage is quota based.")
        old = await s.get(db.ModelOverride, (row.id, name, body.model))
        if values:
            await s.merge(
                db.ModelOverride(
                    owner=row.id,
                    name=name,
                    model=body.model,
                    checked=int(time.time()),
                    data=values,
                )
            )
        elif old:
            await s.delete(old)
        row.revision += 1
        return row.revision


def inventory_payload(items, facts):
    snapshots = {}
    for item in items:
        if "models" not in item:
            continue
        name = item["source"].split("/", 1)[1]
        visible = {k: v for k, v in item["models"].items() if v != "hidden"}
        snapshots[name] = {
            "models": visible,
            "defaults": item["defaults"],
            "facts": {k: facts.get(name, {}).get(k, {}) for k in visible},
        }
    return (
        json.dumps(snapshots, allow_nan=False, separators=(",", ":"))
        if snapshots
        else None
    )


async def persist(engine, row, items, facts, now):
    # Serialize before checkout. One revision-guarded upsert updates the
    # successful catalogs, leaving concurrent newer snapshots untouched.
    payload = await compute(inventory_payload, items, facts)
    if payload is None:
        return
    async with engine.begin() as conn:
        await conn.execute(
            text("""
            WITH current_owner AS (
                SELECT id FROM workspace WHERE id = :owner AND revision = :revision FOR SHARE
            )
            INSERT INTO inventorysnapshot (owner, name, checked, data)
            SELECT id, key, :now, value FROM current_owner, json_each(CAST(:payload AS json))
            ORDER BY key
            ON CONFLICT (owner, name) DO UPDATE SET checked=EXCLUDED.checked, data=EXCLUDED.data
            WHERE inventorysnapshot.checked <= EXCLUDED.checked
        """),
            {"owner": row.id, "revision": row.revision, "now": now, "payload": payload},
        )


async def reference_feeds(session, config, snapshots, ranking):
    """Project only trusted public keys. Never download feeds for private URLs."""
    models = set()
    prices = set()
    for name, snap in snapshots.items():
        provider, sub = identity(config, name)
        for model in snap.data["models"]:
            if not sub and (key := price_id(provider, model)):
                prices.add(key)
            if key := public_id(provider, model):
                models.add(key)
    feeds = await projected_feeds(session, models, prices)
    if not ranking and models:
        feed = db.PublicFeed
        endpoints = ["endpoint/" + key for key in sorted(models)]
        rows = await session.exec(
            select(feed).where(feed.key == any_(cast(endpoints, ARRAY(String))))
        )
        feeds.update((f.key, f) for f in rows)
    return feeds


async def projected_feeds(session, models, prices):
    if not models and not prices:
        return {}
    # These feeds are large JSON objects. Filter them in PostgreSQL before
    # transferring or deserializing them. Array binds keep query size bounded.
    feed = db.PublicFeed
    entry = func.json_each(feed.data).table_valued("key", "value")
    filters = []
    if models:
        filters.append(
            (feed.key == "openrouter")
            & (entry.c.key == any_(cast(sorted(models), ARRAY(String))))
        )
    if prices:
        filters.append(
            feed.key.in_(tuple(FEEDS))
            & (entry.c.key == any_(cast(sorted(prices), ARRAY(String))))
        )
    query = (
        select(
            feed.key,
            feed.checked,
            func.json_object_agg(entry.c.key, entry.c.value, type_=JSON).label("data"),
        )
        .select_from(feed)
        .join(entry, true())
        .where(or_(*filters))
        .group_by(feed.key, feed.checked)
    )
    return {r.key: r for r in await session.exec(query)}


async def registry_hints(session, config, snapshots):
    def keys():
        ids = set()
        for name, snap in snapshots.items():
            provider, sub = identity(config, name)
            if provider:
                ids.update(
                    offering_id(provider, sub, model) for model in snap.data["models"]
                )
        return sorted(ids)

    ids = await compute(keys)
    if not ids:
        return {}
    rows = await session.exec(
        text("""
        SELECT id,model_id,provider,channel,upstream_id,hints,
            extract(epoch FROM reviewed::date::timestamp AT TIME ZONE 'UTC')::bigint AS checked,
            facts->'prices' AS prices,
            facts->>'operation' AS operation, facts->'protocols' AS protocols
        FROM catalogoffering WHERE revision=(SELECT revision FROM catalogstate) AND id=ANY(:ids)
    """),
        params={"ids": ids},
    )
    return {r.id: r for r in rows}


async def enrich(engine, row, items, quotas, settings, *, ranking=False):
    names = {item["source"].split("/", 1)[1] for item in items}
    now = int(time.time())
    async with AsyncSession(engine) as s:
        # Ranking has just loaded a revision-checked workspace in snapshot().
        # Interactive refresh, on the other hand, awaited provider I/O first.
        if (
            not ranking
            and await s.scalar(
                select(db.Workspace.revision).where(db.Workspace.id == row.id)
            )
            != row.revision
        ):
            raise HTTPException(409, "Workspace changed. Refresh and retry.")
        snapshots = {
            x.name: x
            for x in await s.exec(
                select(db.InventorySnapshot).where(
                    db.InventorySnapshot.owner == row.id,
                    db.InventorySnapshot.name.in_(names),
                )
            )
        }
        overrides = {
            (x.name, x.model): x
            for x in await s.exec(
                select(db.ModelOverride).where(
                    db.ModelOverride.owner == row.id, db.ModelOverride.name.in_(names)
                )
            )
        }
        usage = {
            x.name: x.activity.get("quota")
            for x in await s.exec(
                select(db.ConnectionUsage).where(
                    db.ConnectionUsage.owner == row.id,
                    db.ConnectionUsage.name.in_(names),
                )
            )
        }
        windows = await measurements.summary(
            s, row.id, now, targets=names if ranking else None
        )
        feeds = (
            await reference_feeds(s, row.config, snapshots, ranking)
            if settings.metadata_public_sync
            else {}
        )

        feeds["registry"] = await registry_hints(s, row.config, snapshots)

    def assemble():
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
                reg = (
                    feeds["registry"].get(offering_id(provider, sub, model))
                    if provider
                    else None
                )
                if reg and not adapter(
                    reg.provider,
                    reg.channel,
                    reg.upstream_id,
                    reg.operation,
                    reg.protocols,
                ):
                    item.get("models", {}).pop(model, None)
                    continue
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

    return await compute(assemble)


class _Projection:
    """Track a model's selected values together with their source and freshness."""

    def __init__(self, now, subscription, checked):
        self.now = now
        self.subscription = subscription
        self.values = {}
        self.sources = {}
        self.times = {"Provider": checked}
        self.stale = []
        self.expires = []

    def _track(self, label, checked, expiry, failed=False):
        self.times[label] = checked
        if expiry is not None:
            self.expires.append(expiry)
            if failed or self.now >= expiry:
                self.stale.append(label)

    def add(self, label, data, checked, ttl=None, *, failed=False):
        if not data and label != "Provider":
            return
        self._track(label, checked, checked + ttl if ttl else None, failed)
        for key, value in data.items():
            if key in PRICES:
                current = self.sources.get(key)
                if self.subscription or (
                    label in self.stale and current and current not in self.stale
                ):
                    continue
            self.values[key] = value
            self.sources[key] = label

    def has_native_prices(self):
        return all(
            self.sources.get(key) in ("Provider", "OpenRouter")
            and self.sources[key] not in self.stale
            for key in ("input_usd", "output_usd")
        )

    def add_public(self, public, checked):
        source = public["source"]
        self._track(source, checked, public["expires"])
        for key in PRICES & self.sources.keys():
            if self.sources[key] in self.stale:
                del self.sources[key], self.values[key]
        # Keep the entire table for billing, but compare only flat text prices.
        for rate in public["rates"]:
            if (
                rate["medium"] == "text"
                and rate["unit"] in ("token", "request")
                and not {"tier", "min_context", "max_context"}.intersection(rate)
            ):
                key = rate["direction"] + "_usd"
                if key not in self.sources:
                    self.values[key], self.sources[key] = rate["usd"], source


def _public_prices(projection, provider, model, feeds, entry, ttl):
    operation = entry.operation if entry else "chat"
    if projection.subscription or operation not in ("chat", "decision", "image"):
        return None
    key = price_id(provider, model)
    if not key:
        return None
    now = projection.now
    if not projection.has_native_prices():
        # Variable and decision rates may have no flat registry hints.
        reviewed = entry.prices if entry and entry.checked + REVIEW_TTL > now else ()
        table = select_prices(feeds, key, now, ttl, reviewed or (), operation=operation)
        if table or not reviewed:
            return table
    # Native or reviewed standard prices do not cover asynchronous Batch.
    if provider == "openai" and operation == "chat":
        table = select_prices(feeds, key, now, ttl)
        if table:
            rates = [r for r in table["rates"] if r.get("tier") == "batch"]
            if rates:
                return {**table, "rates": rates}
    return None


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
    projection = _Projection(now, sub, snap.checked)
    entry = (
        feeds.get("registry", {}).get(offering_id(provider, sub, model))
        if provider
        else None
    )
    if entry:
        projection.add("Registry", entry.hints, entry.checked, REVIEW_TTL)
    if key and (feed := feeds.get("openrouter")):
        data = feed.data.get(key, {})
        if provider != "openrouter":
            data = {
                k: v
                for k, v in data.items()
                if k.endswith("_index")
                or (k in ("context", "output") and k not in projection.values)
            }
        projection.add(
            "OpenRouter", data, feed.checked, settings.metadata_catalog_seconds
        )
    endpoint = feeds.get("endpoint/" + key) if key else None
    if endpoint:
        projection.times["Endpoints"] = endpoint.checked
        if now >= endpoint.checked + settings.metadata_endpoint_seconds:
            projection.stale.append("Endpoints")
    native = dict(native)
    efforts = native.pop("reasoning_efforts", None)
    image_profile = native.pop("image_profile", None)
    projection.add(
        "Provider",
        native,
        snap.checked,
        settings.metadata_catalog_seconds,
        failed=failed,
    )
    public = _public_prices(
        projection, provider, model, feeds, entry, settings.metadata_price_seconds
    )
    if public:
        projection.add_public(public, feeds[public["source"]].checked)
    over = overrides.get((name, model))
    if over:
        projection.add(
            "Override",
            {k: v for k, v in over.data.items() if k != "rates"},
            over.checked,
        )
    stats = windows.get((name, model), {})
    return {
        "model_id": entry.model_id if entry else None,
        "public_prices": public,
        "reasoning_efforts": efforts,
        "image_profile": image_profile,
        "values": projection.values,
        "sources": projection.sources,
        "times": projection.times,
        "expires": projection.expires,
        "stale": projection.stale,
        "overrides": over.data if over else {},
        "windows": stats,
        "endpoints": endpoint.data if endpoint else {},
        "subscription": sub,
    }


async def refresh(
    engine, row, accounts, *, interactive=True, settings=None, names=None
):
    facts = {}
    now = int(time.time())
    cfg = await compute(db.configuration, row)
    if names is not None and not names <= (cfg.providers.keys() | cfg.accounts.keys()):
        raise HTTPException(404, "Provider account not found.")
    items = await catalog.inventory(cfg, row, accounts, engine, facts, names=names)
    await persist(engine, row, items, facts, now)
    if interactive:
        quotas = {
            a.name: a.usage_report for a in accounts if getattr(a, "usage_report", None)
        }
        return await enrich(engine, row, items, quotas, settings or SyncSettings())
    return None


async def background(engine, pools, signals=None):
    settings = SyncSettings()
    log = logging.getLogger(__name__)

    async def bounded(values, fn, count):
        # Fixed workers, even with thousands of registered workspaces.
        pending = iter(values)

        async def consume():
            for value in pending:
                try:
                    await fn(value)
                except Exception as exc:  # noqa: BLE001 - isolate unrelated workspaces
                    if signals:
                        signals.background_errors.labels(
                            "quota" if fn is read_quota else "inventory"
                        ).inc()
                    log.warning("Private refresh failed (%s)", type(exc).__name__)

        async with asyncio.TaskGroup() as group:
            for _ in range(count):
                group.create_task(consume())

    async def owners():
        async with AsyncSession(engine) as s:
            return (
                await s.exec(
                    select(db.Workspace.id).where(
                        db.Workspace.registered_at.is_not(None)
                    )
                )
            ).all()

    async def inventory(owner):
        async with AsyncSession(engine) as s:
            row = await s.get(db.Workspace, owner)
        if row and row.registered_at:
            pool = pools.get(owner)
            await refresh(
                engine, row, list(pool.accounts) if pool else [], interactive=False
            )

    async def inventories():
        while True:
            start = time.monotonic()
            try:
                await bounded(await owners(), inventory, 2)
            except Exception as exc:  # noqa: BLE001 - the next refresh can recover
                if signals:
                    signals.background_errors.labels("inventory").inc()
                log.warning("Inventory sync failed (%s)", type(exc).__name__)
            await asyncio.sleep(
                max(5, settings.metadata_catalog_seconds - (time.monotonic() - start))
            )

    async def quotas():
        while True:
            accounts = [
                a for pool in pools.values() for a in pool.accounts if not a.api
            ]
            await bounded(accounts, read_quota, 8)
            await asyncio.sleep(min(300, settings.metadata_catalog_seconds))

    async with asyncio.TaskGroup() as group:
        group.create_task(inventories())
        group.create_task(quotas())

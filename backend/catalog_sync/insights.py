"""Join workspace inventory to shared reference data, outside the inference path."""

import json
import time
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, overload

from catalog_sync import public_models
from catalog_sync.model_facts import PRICES, SyncSettings, identity
from concurrency.async_work import compute
from config.settings import Strict
from costs.pricing import REVIEW_TTL, valid_private_rates
from fastapi import HTTPException
from model_registry.resolve import adapter
from model_registry.schema import Price, offering_id
from observability import measurements
from price_feeds import select_prices
from price_feeds.rates import price_id
from providers import ImageProfile
from providers.transport import FactMap
from pydantic import Field
from sqlalchemy import JSON, String, any_, cast, func, text, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession as SQLAlchemySession
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

import catalog

if TYPE_CHECKING:
    from inference.pool import Account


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


class Insight(Strict):
    catalog: public_models.CatalogDetails | None = None
    public_prices: public_models.PublicPrices | None = None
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
    subscription: bool


async def save_override(
    engine: AsyncEngine, user: dict[str, Any], name: str, body: OverrideInput
) -> int:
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
        if not snapshot or not catalog.is_visible(snapshot.data["models"], body.model):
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


type InventoryFacts = dict[str, FactMap]
type Snapshots = Mapping[str, db.InventorySnapshot]
type Windows = Mapping[tuple[str, str], Mapping[str, Mapping[str, int | float]]]


class RegistryHint(NamedTuple):
    id: str
    model_id: str
    provider: str
    channel: str
    upstream_id: str
    hints: dict[str, float | bool]
    checked: int
    prices: list[dict[str, Any]] | None
    operation: str
    protocols: list[str]


def inventory_payload(
    items: Sequence[catalog.InventoryItem], facts: InventoryFacts
) -> str | None:
    snapshots = {}
    for item in items:
        if "models" not in item:
            continue
        name = item["source"].split("/", 1)[1]
        models = item["models"]
        visible = {k: models[k] for k in catalog.visible_names(models)}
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


async def persist(
    engine: AsyncEngine,
    row: db.Workspace,
    items: Sequence[catalog.InventoryItem],
    facts: InventoryFacts,
    now: int,
) -> None:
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


async def reference_feeds(
    session: AsyncSession,
    config: Mapping[str, Any],
    snapshots: Snapshots,
) -> dict[str, Any]:
    """Project only exact, trusted API listings. Private slugs never leave PostgreSQL."""
    prices = set()
    for name, snap in snapshots.items():
        provider, sub = identity(config, name)
        if not sub:
            for model in catalog.visible_names(snap.data["models"]):
                if key := price_id(provider, model):
                    prices.add(key)
    return await projected_feeds(session, prices)


async def projected_feeds(session: AsyncSession, prices: set[str]) -> dict[str, Any]:
    if not prices:
        return {}
    # Filter the shared snapshot before transferring or deserializing it.
    feed = db.PublicFeed
    entry = func.json_each(col(feed.data)).table_valued("key", "value")
    keys = cast([public_models.INDEX, *sorted(prices)], ARRAY(String))
    query = (
        select(
            col(feed.key),
            col(feed.checked),
            func.json_object_agg(entry.c.key, entry.c.value, type_=JSON).label("data"),
        )
        .select_from(feed)
        .join(entry, true())
        .where(col(feed.key) == public_models.SOURCE, entry.c.key == any_(keys))
        .group_by(col(feed.key), col(feed.checked))
    )
    return {r[0]: r for r in await session.exec(query)}


async def registry_hints(
    session: AsyncSession, config: Mapping[str, Any], snapshots: Snapshots
) -> dict[str, RegistryHint]:
    def keys() -> list[str]:
        ids: set[str] = set()
        for name, snap in snapshots.items():
            provider, sub = identity(config, name)
            if provider:
                ids.update(
                    offering_id(provider, sub, model)
                    for model in catalog.visible_names(snap.data["models"])
                )
        return sorted(ids)

    ids = await compute(keys)
    if not ids:
        return {}
    rows = await SQLAlchemySession.execute(
        session,
        text("""
        SELECT id,model_id,provider,channel,upstream_id,hints,
            extract(epoch FROM reviewed::date::timestamp AT TIME ZONE 'UTC')::bigint AS checked,
            facts->'prices' AS prices,
            facts->>'operation' AS operation, facts->'protocols' AS protocols
        FROM catalogoffering WHERE revision=(SELECT revision FROM catalogstate) AND id=ANY(:ids)
    """),
        params={"ids": ids},
    )
    return {r.id: RegistryHint(*r) for r in rows}


def _visible_facts(
    item: dict[str, Any],
    snap: db.InventorySnapshot,
    row: db.Workspace,
    name: str,
    provider: str | None,
    sub: bool,
    registry: Mapping[str, RegistryHint],
) -> dict[str, dict[str, Any]]:
    """Apply current adapter support even to a previously saved default."""
    offline = "error" in item
    if offline:
        item["models"] = {
            m: ("disabled" if m in row.disabled.get(name, ()) else "listed")
            for m in catalog.visible_names(snap.data["models"])
        }
    models = item.get("models", {})
    facts = {}
    for model in catalog.visible_names(snap.data["models"]):
        reg = registry.get(offering_id(provider, sub, model)) if provider else None
        if reg and not adapter(
            reg.provider, reg.channel, reg.upstream_id, reg.operation, reg.protocols
        ):
            models.pop(model, None)
            continue
        if model in snap.data["facts"]:
            facts[model] = snap.data["facts"][model]
    if offline or "defaults" in item:
        defaults = snap.data["defaults"] if offline else item["defaults"]
        item["defaults"] = [m for m in defaults if m in models]
    return facts


async def enrich(
    engine: AsyncEngine,
    row: db.Workspace,
    items: list[dict[str, Any]],
    quotas: dict[str, Any],
    settings: SyncSettings,
    *,
    ranking: bool = False,
) -> list[dict[str, Any]]:
    names = {item["source"].split("/", 1)[1] for item in items}
    now = int(time.time())
    async with AsyncSession(engine) as s:
        # Ranking has just loaded a revision-checked workspace in snapshot().
        # Interactive refresh, on the other hand, awaited provider I/O first.
        if (
            not ranking
            and await s.scalar(
                select(col(db.Workspace.revision)).where(col(db.Workspace.id) == row.id)
            )
            != row.revision
        ):
            raise HTTPException(409, "Workspace changed. Refresh and retry.")
        snapshots = {
            x.name: x
            for x in await s.exec(
                select(db.InventorySnapshot).where(
                    col(db.InventorySnapshot.owner) == row.id,
                    col(db.InventorySnapshot.name).in_(names),
                )
            )
        }
        overrides = {
            (x.name, x.model): x
            for x in await s.exec(
                select(db.ModelOverride).where(
                    col(db.ModelOverride.owner) == row.id,
                    col(db.ModelOverride.name).in_(names),
                )
            )
        }
        usage = {
            x.name: x.activity.get("quota")
            for x in await s.exec(
                select(db.ConnectionUsage).where(
                    col(db.ConnectionUsage.owner) == row.id,
                    col(db.ConnectionUsage.name).in_(names),
                )
            )
        }
        windows = await measurements.summary(
            s, row.id, now, targets=names if ranking else None
        )
        feeds = (
            await reference_feeds(s, row.config, snapshots)
            if settings.metadata_public_sync and settings.model_catalog_url
            else {}
        )

        feeds["registry"] = await registry_hints(s, row.config, snapshots)

    def assemble() -> list[dict[str, Any]]:
        for item in items:
            name = item["source"].split("/", 1)[1]
            item["quota"] = quotas.get(name) or usage.get(name)
            snap = snapshots.get(name)
            if not snap:
                continue
            provider, sub = identity(row.config, name)
            item["checked"] = snap.checked
            item["insights"] = {}
            facts = _visible_facts(
                item, snap, row, name, provider, sub, feeds["registry"]
            )
            for model, native in facts.items():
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

    def __init__(self, now: int, subscription: bool, checked: int) -> None:
        self.now = now
        self.subscription = subscription
        self.values: dict[str, float | bool] = {}
        self.sources: dict[str, str] = {}
        self.times = {"Provider": checked}
        self.stale: list[str] = []
        self.expires: list[int] = []

    def _track(
        self, label: str, checked: int, expiry: int | None, failed: bool = False
    ) -> None:
        self.times[label] = checked
        if expiry is not None:
            self.expires.append(expiry)
            if failed or self.now >= expiry:
                self.stale.append(label)

    def add(
        self,
        label: str,
        data: Mapping[str, float | bool],
        checked: int,
        ttl: int | None = None,
        *,
        failed: bool = False,
    ) -> None:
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

    def has_native_prices(self) -> bool:
        return all(
            self.sources.get(key) == "Provider" and self.sources[key] not in self.stale
            for key in ("input_usd", "output_usd")
        )

    def add_public(self, public: Mapping[str, Any], checked: int) -> None:
        source = public["source"]
        self._track(source, checked, public["expires"])
        if all(r.get("tier") for r in public["rates"]):
            return
        for key in PRICES & self.sources.keys():
            if self.sources[key] in self.stale or self.sources[key] == "Registry":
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


def _public_prices(
    projection: _Projection,
    provider: str | None,
    entry: RegistryHint | None,
    reference: public_models.Reference,
) -> dict[str, Any] | None:
    operation = entry.operation if entry else "chat"
    reviewed = (
        entry.prices if entry and entry.checked + REVIEW_TTL > projection.now else ()
    )
    if not projection.has_native_prices():
        table = select_prices(
            reference, projection.now, reviewed or (), operation=operation
        )
        if table or not reviewed:
            return table
    # Native or reviewed standard prices do not cover asynchronous Batch.
    if provider == "openai" and operation == "chat":
        table = select_prices(reference, projection.now)
        if table and (rates := [r for r in table["rates"] if r.get("tier") == "batch"]):
            return {**table, "rates": rates}
    return None


def combine(
    provider: str | None,
    sub: bool,
    model: str,
    native: dict[str, Any],
    snap: db.InventorySnapshot,
    feeds: dict[str, Any],
    overrides: Mapping[tuple[str, str], db.ModelOverride],
    windows: Windows,
    name: str,
    now: int,
    settings: SyncSettings,
    failed: bool,
) -> dict[str, Any]:
    projection = _Projection(now, sub, snap.checked)
    entry: RegistryHint | None = (
        feeds.get("registry", {}).get(offering_id(provider, sub, model))
        if provider
        else None
    )
    if entry:
        projection.add("Registry", entry.hints, entry.checked, REVIEW_TTL)
    feed = feeds.get(public_models.SOURCE)
    reference = (
        None
        if sub or not feed
        else public_models.lookup(feed.data, price_id(provider, model), now, settings)
    )
    if reference:
        hints = {
            k: v
            for k, v in reference.facts.items()
            if k not in projection.values or projection.sources[k] in projection.stale
        }
        projection.add(
            public_models.SOURCE,
            hints,
            reference.checked,
            reference.expires - reference.checked,
        )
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
    public = (
        _public_prices(projection, provider, entry, reference) if reference else None
    )
    if public and reference:
        projection.add_public(public, reference.price_checked)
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
        "catalog": reference.details if reference else None,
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
        "subscription": sub,
    }


@overload
async def refresh(
    engine: AsyncEngine,
    row: db.Workspace,
    accounts: "list[Account]",
    *,
    interactive: Literal[True] = True,
    settings: SyncSettings | None = None,
    names: set[str] | None = None,
) -> list[dict[str, Any]]: ...


@overload
async def refresh(
    engine: AsyncEngine,
    row: db.Workspace,
    accounts: "list[Account]",
    *,
    interactive: Literal[False],
    settings: SyncSettings | None = None,
    names: set[str] | None = None,
) -> None: ...


async def refresh(
    engine: AsyncEngine,
    row: db.Workspace,
    accounts: "list[Account]",
    *,
    interactive: bool = True,
    settings: SyncSettings | None = None,
    names: set[str] | None = None,
) -> list[dict[str, Any]] | None:
    facts: InventoryFacts = {}
    now = int(time.time())
    cfg = await compute(db.configuration, row)
    if names is not None and not names.issubset(
        cfg.providers.keys() | cfg.accounts.keys()
    ):
        raise HTTPException(404, "Provider account not found.")
    items = await catalog.inventory(cfg, row, accounts, engine, facts, names=names)
    await persist(engine, row, items, facts, now)
    if interactive:
        quotas = {
            a.name: a.usage_report for a in accounts if getattr(a, "usage_report", None)
        }
        return await enrich(
            engine,
            row,
            [dict(item) for item in items],
            quotas,
            settings or SyncSettings(),
        )
    return None

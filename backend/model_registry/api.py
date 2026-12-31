"""Read the installation catalog and a separately authorized workspace overlay."""

import json
import time
from collections.abc import Sequence
from typing import Annotated, Any, NamedTuple, TypedDict

from catalog_sync import public_models
from catalog_sync.model_facts import SyncSettings
from concurrency.async_work import compute
from config.settings import Strict
from fastapi import FastAPI, Response
from fastapi.params import Depends
from models import MediaWorkflow
from price_feeds import select_prices
from price_feeds.rates import price_id
from providers import Method, ProviderChoice
from providers.profile import Profile
from pydantic import TypeAdapter
from sqlalchemy import Row, Text, cast, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import load_only
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

from .local import LocalModel, local_inventories, local_listings
from .measurements import Activity, workspace_activity
from .resolve import Binding, adapter, bindings
from .schema import Channel, Facts
from .store import provider_profiles
from .workflows import AccountModel, inventory_models, media_paths, private_access

JSON_MEDIA_TYPE = "application/json"

LOCAL_MODELS = TypeAdapter(list[LocalModel])


class AccountSession(TypedDict):
    identity: str


class WorkspaceSession(AccountSession):
    owner: str


class RegisteredProvider(Profile):
    id: str
    name: str
    methods: list[Method]


class PublishedOffering(Strict):
    id: str
    provider: str
    channel: Channel
    upstream_id: str
    source: str
    reviewed: str
    implemented: bool
    facts: Facts
    media: list[MediaWorkflow]
    catalog: public_models.CatalogDetails | None = None
    public_prices: public_models.PublicPrices | None = None


class RegisteredModel(Strict):
    id: str
    canonical_id: str
    creator: str
    name: str
    description: str
    family: str | None = None
    released: str | None = None
    offerings: list[PublishedOffering]


class ModelRegistry(Strict):
    revision: str
    published: int
    providers: list[RegisteredProvider]
    models: list[RegisteredModel]


class WorkspaceCatalog(Strict):
    revision: str
    accounts: dict[str, list[AccountModel]]
    activity: dict[str, list[Activity]]
    local_models: list[LocalModel]


type OfferingRow = Row[
    str,
    str,
    str | None,
    str,
    str | None,
    str,
    str,
    str,
    Channel,
    str,
    str,
    str,
    dict[str, Any],
]


class PublishedDocument(NamedTuple):
    revision: str
    checked: int | None
    expires: int | None
    body: bytes


def document(
    revision: str,
    published: int,
    profiles: Sequence[Row[str, str, dict[str, object]]],
    rows: Sequence[OfferingRow],
    choices: Sequence[ProviderChoice],
    settings: SyncSettings,
    checked: int | None,
    raw: str | None,
    now: int,
) -> PublishedDocument:
    snapshot_data = json.loads(raw) if raw else {}
    deadlines: list[int] = []
    methods = {p.id: p.methods for p in choices}
    providers = [
        RegisteredProvider(
            id=p.id, name=p.name, **p.profile, methods=methods.get(p.id, [])
        )
        for p in profiles
    ]
    models = {}
    for r in rows:
        if r.model_id not in models:
            models[r.model_id] = RegisteredModel(
                id=r.model_id,
                canonical_id=r.canonical_id,
                creator=r.canonical_id.partition("/")[0],
                name=r.name,
                description=r.description,
                family=r.family,
                released=r.released,
                offerings=[],
            )
        offer = PublishedOffering(
            id=r.id,
            provider=r.provider,
            channel=r.channel,
            upstream_id=r.upstream_id,
            source=r.source,
            reviewed=r.reviewed,
            facts=r.facts,
            media=[],
            implemented=adapter(
                r.provider,
                r.channel,
                r.upstream_id,
                r.facts["operation"],
                r.facts["protocols"],
            ),
        )
        if offer.implemented:
            offer.media = media_paths(offer)
        if snapshot_data and r.channel == "api":
            key = price_id(r.provider, r.upstream_id)
            if key and (
                entry := public_models.lookup(snapshot_data, key, now, settings)
            ):
                offer.catalog = public_models.CatalogDetails.model_validate(
                    entry.details
                )
                deadlines.append(entry.expires)
                table = select_prices(
                    {},
                    key,
                    now,
                    settings.metadata_price_seconds,
                    r.facts.get("prices") or (),
                    operation=offer.facts.operation,
                    reference=entry,
                )
                if table:
                    offer.public_prices = public_models.PublicPrices.model_validate(
                        table
                    )
                    deadlines.append(table["expires"])
        models[r.model_id].offerings.append(offer)
    body = (
        ModelRegistry(
            revision=revision,
            published=published,
            providers=providers,
            models=list(models.values()),
        )
        .model_dump_json(exclude_unset=True)
        .encode()
    )
    return PublishedDocument(revision, checked, min(deadlines, default=None), body)


async def snapshot(session: AsyncSession) -> Row[str, int]:
    conn = await session.connection()
    await conn.execute(
        text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    )
    return (await conn.execute(text("""
        SELECT id,published FROM catalogrevision WHERE id=(SELECT revision FROM catalogstate)
    """))).one()


def _account_models(
    row: db.Workspace,
    bound: dict[str, Binding],
    accounts: Sequence[tuple[str, int, str]],
) -> dict[str, list[AccountModel]]:
    items: dict[str, list[AccountModel]] = {}
    features = row.config.get("features", {})
    for name, checked, raw in accounts:
        binding = bound[name]
        for model, info, policy in inventory_models(raw, features.get(name, {})):
            link = binding.resolve(model)
            if link and link.implemented:
                items.setdefault(link.offering_id, []).append(
                    private_access(row, link, name, model, checked, info, policy)
                )
    return items


async def overlay(engine: AsyncEngine, owner: str) -> bytes:
    async with AsyncSession(engine) as session:
        revision, _ = await snapshot(session)
        row = await session.get(
            db.Workspace,
            owner,
            options=[
                load_only(
                    db.attribute(db.Workspace.identity),
                    db.attribute(db.Workspace.config),
                    db.attribute(db.Workspace.connection_ids),
                    db.attribute(db.Workspace.rules),
                )
            ],
        )
        if not row:
            raise db.WorkspaceMissing
        bound = await bindings(session, row, revision)
        public_names = [name for name, link in bound.items() if link.provider]
        accounts = (
            await session.exec(
                select(
                    db.InventorySnapshot.name,
                    db.InventorySnapshot.checked,
                    # Decode potentially large inventories off the event loop.
                    cast(db.InventorySnapshot.data, Text),
                ).where(
                    db.InventorySnapshot.owner == owner,
                    col(db.InventorySnapshot.name).in_(public_names),
                )
            )
        ).all()
        local = await local_inventories(session, row.identity, owner)
        metrics = await workspace_activity(session, owner, int(time.time()))

    def match() -> bytes:
        return (
            WorkspaceCatalog(
                revision=revision,
                accounts=_account_models(row, bound, accounts),
                activity=metrics,
                local_models=local_listings(local),
            )
            .model_dump_json()
            .encode()
        )

    return await compute(match)


def install(
    api: FastAPI,
    engine: AsyncEngine,
    account_session: Depends,
    workspace_session: Depends,
    choices: Sequence[ProviderChoice],
) -> None:
    headers = {"Cache-Control": "no-store"}
    # Only immutable, validated public bytes are shared, never inventory or activity.
    cached: PublishedDocument | None = None
    settings = SyncSettings()

    @api.get(
        "/api/account/catalog",
        operation_id="getModelRegistry",
        response_model=ModelRegistry,
    )
    async def catalog(user: Annotated[AccountSession, account_session]) -> Response:
        nonlocal cached
        async with AsyncSession(engine) as session:
            revision, published = await snapshot(session)
            now = int(time.time())
            feed = db.PublicFeed
            source = col(feed.key) == public_models.SOURCE
            checked = None
            if settings.metadata_public_sync and settings.model_catalog_url:
                checked = await session.scalar(select(col(feed.checked)).where(source))
            if (
                cached
                and cached.revision == revision
                and cached.checked == checked
                and (cached.expires is None or now < cached.expires)
            ):
                return Response(
                    cached.body, media_type=JSON_MEDIA_TYPE, headers=headers
                )
            raw = (
                await session.scalar(select(cast(col(feed.data), Text)).where(source))
                if checked
                else None
            )
            profiles = await provider_profiles(session)
            conn = await session.connection()
            rows = (
                await conn.execute(
                    text("""
                SELECT m.name,m.canonical_id,m.family,m.description,m.released,
                       o.id,o.model_id,o.provider,o.channel,o.upstream_id,o.source,o.reviewed,o.facts
                FROM catalogmodel m JOIN catalogoffering o
                    ON o.revision=m.revision AND m.id=o.model_id
                WHERE m.revision=:rev
                ORDER BY lower(m.name),m.id,o.provider,o.channel,o.upstream_id
            """),
                    parameters={"rev": revision},
                )
            ).all()
        cached = await compute(
            document,
            revision,
            published,
            profiles,
            rows,
            choices,
            settings,
            checked,
            raw,
            now,
        )
        return Response(cached.body, media_type=JSON_MEDIA_TYPE, headers=headers)

    @api.get(
        "/api/account/catalog/local",
        operation_id="getAccountLocalModels",
        response_model=list[LocalModel],
    )
    async def account_local(
        user: Annotated[AccountSession, account_session],
    ) -> Response:
        async with AsyncSession(engine) as session:
            inventories = await local_inventories(session, user["identity"])
        # Release the DB connection before decoding and serializing inventories.
        body = await compute(
            lambda: LOCAL_MODELS.dump_json(local_listings(inventories))
        )
        return Response(body, media_type=JSON_MEDIA_TYPE, headers=headers)

    @api.get(
        "/api/workspace/catalog",
        operation_id="getWorkspaceCatalog",
        response_model=WorkspaceCatalog,
    )
    async def workspace(
        user: Annotated[WorkspaceSession, workspace_session],
    ) -> Response:
        return Response(
            await overlay(engine, user["owner"]),
            media_type=JSON_MEDIA_TYPE,
            headers=headers,
        )

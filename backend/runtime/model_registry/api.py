"""Read the installation catalog and a separately authorized workspace overlay."""

import json
import time

import database as db
from async_work import compute
from fastapi import Response
from providers import Method
from pydantic import TypeAdapter
from settings import FeaturePolicy, Strict
from sqlalchemy import Text, cast, text
from sqlalchemy.orm import load_only

from .local import LocalModel, local_inventories, local_listings
from .measurements import Activity, workspace_activity
from .resolve import adapter, bindings
from .schema import Channel, Facts, Profile
from .workflows import AccountModel, MediaWorkflow, media_paths, private_access

LOCAL_MODELS = TypeAdapter(list[LocalModel])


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


class RegisteredModel(Strict):
    id: str
    canonical_id: str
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


def document(revision, published, profiles, rows, choices):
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
        models[r.model_id].offerings.append(offer)
    return (
        ModelRegistry(
            revision=revision,
            published=published,
            providers=providers,
            models=list(models.values()),
        )
        .model_dump_json(exclude_unset=True)
        .encode()
    )


async def snapshot(session):
    await session.exec(
        text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    )
    return (
        await session.exec(
            text("""
        SELECT id,published FROM catalogrevision WHERE id=(SELECT revision FROM catalogstate)
    """)
        )
    ).one()


async def overlay(engine, owner):
    async with db.AsyncSession(engine) as session:
        revision, _ = await snapshot(session)
        row = await session.get(
            db.Workspace,
            owner,
            options=[
                load_only(
                    db.Workspace.identity,
                    db.Workspace.config,
                    db.Workspace.connection_ids,
                    db.Workspace.rules,
                )
            ],
        )
        if not row:
            raise db.WorkspaceMissing
        bound = await bindings(session, row, revision)
        public_names = [name for name, link in bound.items() if link.provider]
        accounts = (
            await session.exec(
                db.select(
                    db.InventorySnapshot.name,
                    db.InventorySnapshot.checked,
                    # Decode potentially large inventories off the event loop.
                    cast(db.InventorySnapshot.data, Text),
                ).where(
                    db.InventorySnapshot.owner == owner,
                    db.InventorySnapshot.name.in_(public_names),
                )
            )
        ).all()
        local = await local_inventories(session, row.identity, owner)
        metrics = await workspace_activity(session, owner, int(time.time()))

    def match():
        items = {}
        for name, checked, raw in accounts:
            snapshot = json.loads(raw)
            policy = FeaturePolicy.model_validate(
                row.config.get("features", {}).get(name, {})
            )
            for model, status in snapshot["models"].items():
                link = bound[name].resolve(model)
                if status == "hidden" or not link or not link.implemented:
                    continue
                info = snapshot.get("facts", {}).get(model, {})
                items.setdefault(link.offering_id, []).append(
                    private_access(row, link, name, model, checked, info, policy)
                )
        return (
            WorkspaceCatalog(
                revision=revision,
                accounts=items,
                activity=metrics,
                local_models=local_listings(local),
            )
            .model_dump_json()
            .encode()
        )

    return await compute(match)


def install(api, engine, account_session, workspace_session, choices):
    headers = {"Cache-Control": "no-store"}
    # Only immutable, validated public bytes are shared, never inventory or activity.
    cached = None

    @api.get(
        "/api/account/catalog",
        operation_id="getModelRegistry",
        response_model=ModelRegistry,
    )
    async def catalog(user=account_session):
        nonlocal cached
        async with db.AsyncSession(engine) as session:
            revision, published = await snapshot(session)
            if cached and cached[0] == revision:
                return Response(
                    cached[1], media_type="application/json", headers=headers
                )
            profiles = (
                await session.exec(
                    text("""
                SELECT id,name,profile FROM catalogprovider
                WHERE revision=:rev ORDER BY lower(name)
            """),
                    params={"rev": revision},
                )
            ).all()
            rows = (
                await session.exec(
                    text("""
                SELECT m.name,m.canonical_id,m.family,m.description,m.released,
                       o.id,o.model_id,o.provider,o.channel,o.upstream_id,o.source,o.reviewed,o.facts
                FROM catalogmodel m JOIN catalogoffering o
                    ON o.revision=m.revision AND m.id=o.model_id
                WHERE m.revision=:rev
                ORDER BY lower(m.name),m.id,o.provider,o.channel,o.upstream_id
            """),
                    params={"rev": revision},
                )
            ).all()
        body = await compute(document, revision, published, profiles, rows, choices)
        cached = revision, body
        return Response(body, media_type="application/json", headers=headers)

    @api.get(
        "/api/account/catalog/local",
        operation_id="getAccountLocalModels",
        response_model=list[LocalModel],
    )
    async def account_local(user=account_session):
        async with db.AsyncSession(engine) as session:
            inventories = await local_inventories(session, user["identity"])
        # Release the DB connection before decoding and serializing inventories.
        body = await compute(
            lambda: LOCAL_MODELS.dump_json(local_listings(inventories))
        )
        return Response(body, media_type="application/json", headers=headers)

    @api.get(
        "/api/workspace/catalog",
        operation_id="getWorkspaceCatalog",
        response_model=WorkspaceCatalog,
    )
    async def workspace(user=workspace_session):
        return Response(
            await overlay(engine, user["owner"]),
            media_type="application/json",
            headers=headers,
        )

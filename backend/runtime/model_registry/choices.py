"""Catalog IDs visible to an account or a single workspace, without live discovery."""

from collections.abc import Iterable, Mapping
from typing import Any

import database as db
from providers.registry import connection_target
from sqlalchemy import func, text, true
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession


async def model_choices(
    s: AsyncSession,
    who: str,
    owner: str | None,
    *,
    configs: Iterable[tuple[str, Mapping[str, Any]]] | None = None,
) -> dict[str, list[str]]:
    # Use gateway provider IDs, not the model creator. Published offerings are
    # public. Unpublished names can only come from the caller's own inventory.
    owners = db.owned_workspaces(who)
    if owner:
        owners = owners.where(db.Workspace.id == owner)
    if configs is None:
        configs = await s.exec(
            select(db.Workspace.id, db.Workspace.config).where(
                col(db.Workspace.id).in_(owners)
            )
        )
    services = {}
    for wid, config in configs:
        for name in (*config["accounts"], *config["providers"]):
            services[wid, name] = connection_target(config, name).service
    found: dict[str, set[str]] = {}
    inventory = db.InventorySnapshot
    models = func.json_each_text(inventory.data["models"]).table_valued("key", "value")
    snapshots = await s.exec(
        select(inventory.owner, inventory.name, models.c.key)
        .join_from(inventory, models, true())
        .where(
            col(inventory.owner).in_(owners), models.c.value.is_distinct_from("hidden")
        )
    )
    for wid, name, model in snapshots:
        if provider := services.get((wid, name)):
            found.setdefault(provider, set()).add(model)
    conn = await s.connection()
    public = await conn.execute(
        text("""
        SELECT DISTINCT provider,upstream_id FROM catalogoffering
        WHERE revision=(SELECT revision FROM catalogstate)
    """)
    )
    for provider, model in public:
        found.setdefault(provider, set()).add(model)
    return {p: sorted(ids) for p, ids in found.items()}

"""Catalog IDs visible to an account or a single workspace, without live discovery."""

import database as db
from model_facts import identity
from sqlalchemy import func, text
from sqlmodel import select

from .resolve import service


async def model_choices(s, who, owner, *, configs=None):
    # Use gateway provider IDs, not the model creator. Published offerings are
    # public. Unpublished names can only come from the caller's own inventory.
    owners = db.owned_workspaces(who)
    if owner:
        owners = owners.where(db.Workspace.id == owner)
    if configs is None:
        configs = await s.exec(
            select(db.Workspace.id, db.Workspace.config).where(
                db.Workspace.id.in_(owners)
            )
        )
    services = {}
    for wid, config in configs:
        for name in (*config["accounts"], *config["providers"]):
            services[wid, name] = service(config, name, identity(config, name)[0])[0]
    found = {}
    snapshots = await s.exec(
        select(
            db.InventorySnapshot.owner,
            db.InventorySnapshot.name,
            func.json_object_keys(db.InventorySnapshot.data["models"]),
        ).where(db.InventorySnapshot.owner.in_(owners))
    )
    for wid, name, model in snapshots:
        if provider := services.get((wid, name)):
            found.setdefault(provider, set()).add(model)
    public = await s.exec(
        text("""
        SELECT DISTINCT provider,upstream_id FROM catalogoffering
        WHERE revision=(SELECT revision FROM catalogstate)
    """)
    )
    for provider, model in public:
        found.setdefault(provider, set()).add(model)
    return {p: sorted(ids) for p, ids in found.items()}

"""Private, connection-specific listings from the last successful inventory."""

from providers import BUILTINS, LocalId
from settings import Strict
from sqlalchemy import text

from .workflows import inventory_models, inventory_modes


class LocalModel(Strict):
    workspace_id: str
    workspace: str
    provider: LocalId
    account: str
    model: str
    checked: int
    enabled: bool
    context: int | None
    inputs: list[str] | None
    outputs: list[str] | None
    structured: bool | None
    reasoning: bool | None


def local_listings(rows):
    result = []
    for row in rows:
        rules = row.rules or {}
        for model, info, policy in inventory_models(row.inventory, row.features or {}):
            flags = policy.effective(model)
            result.append(
                LocalModel(
                    workspace_id=row.owner,
                    workspace=row.workspace,
                    provider=row.provider,
                    account=row.account,
                    model=model,
                    checked=row.checked,
                    enabled=rules.get(model, True),
                    context=info.get("context"),
                    inputs=inventory_modes(info, "input"),
                    outputs=inventory_modes(info, "output"),
                    structured=flags["structured_output"]
                    and info.get("structured_outputs"),
                    reasoning=flags["reasoning_effort"] and info.get("reasoning"),
                )
            )
    return sorted(result, key=lambda m: (m.model.casefold(), m.workspace, m.account))


async def local_inventories(session, identity, owner=None):
    # Match the configured service, never an endpoint hostname or a model ID.
    # Local IDs can coincide across owners, accounts and public offerings.
    return (
        await session.exec(
            text("""
            SELECT i.owner, w.name AS workspace, i.name AS account, i.checked,
                   w.config->'providers'->i.name->>'provider_id' AS provider,
                   w.config->'features'->i.name AS features, w.rules->i.name AS rules,
                   i.data::text AS inventory
              FROM workspace w JOIN inventorysnapshot i ON i.owner = w.id
             WHERE w.identity = :identity AND w.registered_at IS NOT NULL
               AND w.id = COALESCE(:owner, w.id)
               AND w.config->'providers'->i.name->>'provider_id' = ANY(:local_ids)
            """),
            params={
                "identity": identity,
                "owner": owner,
                "local_ids": [p.id for p in BUILTINS if p.local],
            },
        )
    ).all()

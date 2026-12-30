"""Resolve exact trusted provider paths. A public entry can never grant access."""

from collections.abc import Container
from dataclasses import dataclass
from typing import Any

from providers.registry import builtin, connection_target
from sqlalchemy import text
from sqlmodel.ext.asyncio.session import AsyncSession
from storage.database import Workspace

from .schema import Operation, offering_id


def adapter(
    provider: str, channel: str, model: str, operation: str, protocols: Container[str]
) -> bool:
    """Operation implemented for this service, before private inventory checks."""
    item = builtin(provider)
    return item is not None and item.supports_operation(
        channel, model, operation, protocols
    )


@dataclass(frozen=True, slots=True)
class Contract:
    revision: str
    provider: str
    model_id: str
    offering_id: str
    operation: Operation
    implemented: bool
    prices: tuple[dict[str, Any], ...] = ()
    reviewed: int = 0
    creator: str | None = None
    batch: bool | None = None
    dimensions: int | None = None


@dataclass(frozen=True, slots=True)
class Binding:
    connection_id: str | None
    provider: str | None
    subscription: bool
    index: dict[str, Contract]
    service: str | None = None
    local: bool = False
    unsupported: bool = False

    def resolve(self, model: str) -> Contract | None:
        if self.provider is None:
            return None
        return self.index.get(offering_id(self.provider, self.subscription, model))

    def compatible(self, model: str) -> bool:
        contract = self.resolve(model)
        return not contract or contract.implemented

    def attach(self, link: dict[str, Any], model: str, operation: str | None) -> None:
        if self.connection_id:
            link["connection_id"] = self.connection_id
        if contract := self.resolve(model):
            link.update(
                catalog_revision=contract.revision,
                provider_id=contract.provider,
                model_id=contract.model_id,
                offering_id=contract.offering_id,
                operation=operation or contract.operation,
            )


async def bindings(
    session: AsyncSession, row: Workspace, revision: str | None = None
) -> dict[str, Binding]:
    paths = {
        name: connection_target(row.config, name)
        for name in (*row.config["providers"], *row.config["accounts"])
    }
    known = sorted({path.provider for path in paths.values() if path.provider})
    index = {}
    if known:
        conn = await session.connection()
        result = await conn.execute(
            text("""
            SELECT o.revision,o.id,provider,channel,model_id,upstream_id,
                (facts->>'dimensions')::bigint AS dimensions,
                (facts->>'batch')::boolean AS batch, facts->>'operation' AS kind, facts->'protocols' AS protocols,
                facts->'prices' AS prices,split_part(m.canonical_id,'/',1) AS creator,
                extract(epoch FROM reviewed::date::timestamp AT TIME ZONE 'UTC')::bigint AS checked
            FROM catalogoffering o JOIN catalogmodel m ON m.revision=o.revision AND m.id=o.model_id
            WHERE o.revision=COALESCE(CAST(:revision AS text),(SELECT revision FROM catalogstate))
                AND provider=ANY(:providers)
        """),
            parameters={"providers": known, "revision": revision},
        )
        for r in result:
            index[r.id] = Contract(
                r.revision,
                r.provider,
                r.model_id,
                r.id,
                r.kind,
                adapter(r.provider, r.channel, r.upstream_id, r.kind, r.protocols),
                tuple(r.prices or ()),
                r.checked,
                r.creator,
                r.batch,
                r.dimensions,
            )
    # An untrusted endpoint never gains a trusted provider's rates or parser.
    return {
        name: Binding(
            connection_id=row.connection_ids.get(name),
            provider=path.provider,
            subscription=path.subscription,
            index=index,
            service=path.service,
            unsupported=bool(
                path.service == "custom"
                and (saved := row.config["providers"][name].get("provider_id"))
                and not saved.startswith("custom-")
                and builtin(saved) is None
            ),
            local=path.local_id is not None,
        )
        for name, path in paths.items()
    }

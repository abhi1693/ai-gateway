"""Resolve exact trusted provider paths. A public entry can never grant access."""

from dataclasses import dataclass

import openai_images
from model_facts import identity
from sqlalchemy import text

from .schema import offering_id


def adapter(provider, channel, model, operation, protocols):
    """Operation implemented for this service, before private inventory checks."""
    if channel == "subscription":
        return operation == "chat" and (
            (provider == "openai" and "codex" in protocols)
            or (provider == "xai" and "responses" in protocols)
        )
    if operation == "decision":
        return provider == "typesafe" and "systemone" in protocols
    if operation == "image":
        return "images" in protocols and (
            provider == "openrouter"
            or (
                provider == "openai"
                and openai_images.MODELS.fullmatch(model) is not None
            )
        )
    if operation == "video":
        return provider == "openrouter" and "videos" in protocols
    if operation in ("chat", "audio"):
        return "chat-completions" in protocols and provider != "typesafe"
    return False


@dataclass(frozen=True, slots=True)
class Contract:
    revision: str
    provider: str
    model_id: str
    offering_id: str
    operation: str
    implemented: bool
    prices: tuple = ()
    reviewed: int = 0
    creator: str | None = None
    batch: bool | None = None


@dataclass(frozen=True, slots=True)
class Binding:
    connection_id: str | None
    provider: str | None
    subscription: bool
    index: dict[str, Contract]
    service: str | None = None
    local: bool = False

    def resolve(self, model):
        if self.provider is None:
            return None
        return self.index.get(offering_id(self.provider, self.subscription, model))

    def compatible(self, model):
        contract = self.resolve(model)
        return not contract or contract.implemented

    def attach(self, link, model, operation):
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


def service(config, name, provider):
    from providers import definition

    p = config["providers"].get(name)
    item = definition(p["base_url"], p.get("provider_id")) if p else None
    local = bool(item and item.local)
    return provider or (item.id if local else "custom"), local


async def bindings(session, row, revision=None):
    paths = {
        name: identity(row.config, name)
        for name in (*row.config["providers"], *row.config["accounts"])
    }
    known = sorted({p for p, _ in paths.values() if p})
    index = {}
    if known:
        result = await session.exec(
            text("""
            SELECT o.revision,o.id,provider,channel,model_id,upstream_id,
                (facts->>'batch')::boolean AS batch, facts->>'operation' AS kind, facts->'protocols' AS protocols,
                facts->'prices' AS prices,split_part(m.canonical_id,'/',1) AS creator,
                extract(epoch FROM reviewed::date::timestamp AT TIME ZONE 'UTC')::bigint AS checked
            FROM catalogoffering o JOIN catalogmodel m ON m.revision=o.revision AND m.id=o.model_id
            WHERE o.revision=COALESCE(CAST(:revision AS text),(SELECT revision FROM catalogstate))
                AND provider=ANY(:providers)
        """),
            params={"providers": known, "revision": revision},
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
            )
    # An untrusted endpoint never gains a trusted provider's rates or parser.
    return {
        name: Binding(
            row.connection_ids.get(name),
            *path,
            index,
            *service(row.config, name, path[0]),
        )
        for name, path in paths.items()
    }

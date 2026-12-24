"""Local engines often report only IDs on their compatibility endpoints."""

from abc import ABC, abstractmethod

import httpx
from config.settings import Provider

from .base import Definition
from .transport import ERRORS, CapabilityMap, FactMap


class LocalDefinition(Definition, ABC):
    separate_vector_ids = True

    @abstractmethod
    async def vector_names(
        self, client: httpx.AsyncClient, base: str, models: dict[str, str]
    ) -> set[str]:
        """Return embedding IDs from this server's metadata, within the visible set."""

    def dedicated_embeddings(self, provider: Provider) -> bool:
        return provider.base_url.rstrip("/").endswith("/v1")

    async def supplemental_vectors(
        self, client: httpx.AsyncClient, provider: Provider, models: dict[str, str]
    ) -> set[str]:
        return await self.vector_names(
            client, provider.base_url.rstrip("/").removesuffix("/v1"), models
        )

    async def enrich_catalog(
        self,
        client: httpx.AsyncClient,
        provider: Provider,
        models: dict[str, str],
        discovered: CapabilityMap,
        facts: FactMap | None,
    ) -> None:
        if facts is None or not self.dedicated_embeddings(provider):
            return
        try:
            ids = await self.supplemental_vectors(client, provider, models)
        except ERRORS:
            return
        for name in ids:
            facts.setdefault(name, {})["output_embedding"] = True

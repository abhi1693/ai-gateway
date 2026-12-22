"""Local engines often report only IDs on their compatibility endpoints."""

from abc import ABC, abstractmethod

from .base import Definition
from .transport import ERRORS


class LocalDefinition(Definition, ABC):
    separate_vector_ids = True

    @abstractmethod
    async def vector_names(self, client, base, models):
        """Return embedding IDs from this server's metadata, within the visible set."""

    def dedicated_embeddings(self, provider):
        return provider.base_url.rstrip("/").endswith("/v1")

    async def supplemental_vectors(self, client, provider, models):
        return await self.vector_names(
            client, provider.base_url.rstrip("/").removesuffix("/v1"), models
        )

    async def enrich_catalog(self, client, provider, models, discovered, facts):
        if facts is None or not self.dedicated_embeddings(provider):
            return
        try:
            ids = await self.supplemental_vectors(client, provider, models)
        except ERRORS:
            return
        for name in ids:
            facts.setdefault(name, {})["output_embedding"] = True

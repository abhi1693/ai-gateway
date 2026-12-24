"""Identify native rerank endpoints without inferring support from chat model names."""

from typing import ClassVar

import httpx
from config.settings import Provider

from .transport import CatalogError, Payload


class RerankAdapter:
    rerank_models: ClassVar[tuple[str, ...]] = ()

    async def list_rerank(
        self, client: httpx.AsyncClient, provider: Provider
    ) -> dict[str, str]:
        raise CatalogError("This provider has no dedicated rerank catalog.")

    def dedicated_rerank(self, provider: Provider) -> bool:
        return False

    def is_reranker(self, row: Payload) -> bool:
        paths = row.get("supported_endpoints")
        caps = row.get("capabilities")
        return (
            row["id"] in self.rerank_models
            or any(
                row.get(key) in ("rerank", "reranker", "reranking", "text-ranking")
                for key in ("type", "task", "kind", "pipeline_tag")
            )
            or (isinstance(caps, dict) and caps.get("rerank") is True)
            or (
                isinstance(paths, list)
                and any(
                    isinstance(p, str) and p.rstrip("/").endswith("/rerank")
                    for p in paths
                )
            )
        )

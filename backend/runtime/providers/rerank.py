"""Identify native rerank endpoints without inferring support from chat model names."""

from typing import ClassVar


class RerankAdapter:
    rerank_models: ClassVar[tuple[str, ...]] = ()

    def dedicated_rerank(self, provider):
        return False

    def is_reranker(self, row):
        paths = row.get("supported_endpoints")
        caps = row.get("capabilities")
        return (
            row["id"] in self.rerank_models
            or any(
                row.get(key) in ("rerank", "reranker", "reranking", "text-ranking")
                for key in ("type", "task", "kind", "pipeline_tag")
            )
            or isinstance(caps, dict)
            and caps.get("rerank") is True
            or isinstance(paths, list)
            and any(
                isinstance(p, str) and p.rstrip("/").endswith("/rerank") for p in paths
            )
        )

from dataclasses import dataclass
from typing import ClassVar

from .base import ListDefinition
from .transport import Payload


@dataclass(frozen=True)
class Fireworks(ListDefinition):
    responses_api: ClassVar[bool] = True
    id: str = "fireworks"
    name: str = "Fireworks AI"
    url: str = "https://api.fireworks.ai/inference/v1"

    rerank_models: ClassVar[tuple[str, ...]] = tuple(
        prefix + name
        for prefix in ("accounts/fireworks/models/", "fireworks/")
        for name in (
            "voyage-rerank-2-5",
            "qwen3-reranker-8b",
            "qwen3-reranker-4b",
            "qwen3-reranker-0p6b",
        )
    )

    def is_embedding(self, row: Payload) -> bool:
        return (
            row.get("supports_embeddings") is True
            or row.get("supportsEmbeddings") is True
            or super().is_embedding(row)
        )

    def supports_chat(self, row: Payload) -> bool:
        if not super().supports_chat(row):
            return False
        return bool(row.get("supports_chat", row.get("supportsChat", True))) and (
            row.get("kind") or ""
        ).lower() not in ("embedding", "image", "audio")

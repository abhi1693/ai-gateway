"""Provider hooks for vector discovery, translation and response normalization."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol, override

import httpx
from concurrency.async_work import decode
from config.settings import Provider

from .transport import ERRORS, CapabilityMap, FactMap, Payload, bounded


async def metadata(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> Payload:
    async with client.stream(method, url, **kwargs) as response:
        response.raise_for_status()
        data = await decode(b"".join([chunk async for chunk in bounded(response)]))
        if not isinstance(data, dict):
            raise TypeError("Expected provider metadata object")
        return data


def vector_response(vectors: object, count: object) -> Payload:
    if not isinstance(vectors, list):
        raise TypeError
    return {
        "object": "list",
        "data": [
            {"object": "embedding", "index": i, "embedding": v}
            for i, v in enumerate(vectors)
        ],
        "usage": {"prompt_tokens": count, "total_tokens": count},
    }


@dataclass(frozen=True, slots=True, repr=False)
class EmbeddingExchange:
    adapter: "EmbeddingAdapter"
    original: Payload


class VectorDiscovery(Protocol):
    async def supplemental_vectors(
        self, client: httpx.AsyncClient, provider: Provider, models: dict[str, str]
    ) -> set[str]: ...


class EmbeddingAdapter(VectorDiscovery, ABC):
    """The default wire format is OpenAI-compatible. Subclasses override differences."""

    embeddings: ClassVar[bool] = True
    embedding_protocols: ClassVar[tuple[str, ...]] = ("embeddings",)
    text_inputs_only: ClassVar[bool] = False

    separate_vector_ids: ClassVar[bool] = False

    @abstractmethod
    async def list_models(
        self,
        client: httpx.AsyncClient,
        provider: Provider,
        *,
        capabilities: CapabilityMap | None = None,
        facts: FactMap | None = None,
    ) -> dict[str, str]:
        """Read the shared compatibility catalog before selecting vector models."""

    def dedicated_embeddings(self, provider: Provider) -> bool:
        return False

    async def list_embeddings(
        self, client: httpx.AsyncClient, provider: Provider
    ) -> dict[str, str]:
        caps: CapabilityMap = {}
        models = await self.list_models(client, provider, capabilities=caps)
        ids = {m for m, c in caps.items() if c.protocol == "embeddings" or c.embeddings}
        try:
            extra = await self.supplemental_vectors(client, provider, models)
            ids.update(extra.intersection(models))
        except ERRORS:
            # A proxy may expose only the compatibility API.
            pass
        return dict.fromkeys(ids, "listed")

    @override
    async def supplemental_vectors(
        self, client: httpx.AsyncClient, provider: Provider, models: dict[str, str]
    ) -> set[str]:
        return set()

    def also_chat(self, row: Payload) -> bool:
        caps = row.get("capabilities")
        return (
            row.get("supports_chat") is True
            or row.get("supportsChat") is True
            or (isinstance(caps, dict) and caps.get("completion_chat") is True)
            or (isinstance(caps, list) and "completion" in caps)
            or (
                isinstance(row.get("supported_tasks"), list)
                and "generate" in row["supported_tasks"]
            )
        )

    def is_embedding(self, row: Payload) -> bool:
        endpoints = row.get("supported_endpoints")
        if isinstance(endpoints, list) and any(
            isinstance(p, str) and p.rstrip("/").endswith("/embeddings")
            for p in endpoints
        ):
            return True
        caps = row.get("capabilities")
        if isinstance(caps, dict):
            for key in ("embedding", "embeddings", "embed"):
                if isinstance(flag := caps.get(key), bool):
                    return flag
        architecture = row.get("architecture") or {}
        outputs = (
            architecture.get("output_modalities")
            if isinstance(architecture, dict)
            else None
        )
        indicators = [row.get(key) for key in ("type", "task", "kind", "pipeline_tag")]
        for values in (
            caps,
            row.get("supported_tasks"),
            row.get("output_modalities"),
            outputs,
        ):
            if isinstance(values, list):
                indicators.extend(values)
        return any(
            isinstance(v, str)
            and v.lower()
            in (
                "embedding",
                "embeddings",
                "embed",
                "feature-extraction",
                "sentence-embedding",
            )
            for v in indicators
        ) or (
            isinstance(row.get("id"), str) and row["id"].startswith("text-embedding-")
        )

    def embedding_request(
        self, provider: Provider, data: Payload
    ) -> tuple[str, Payload]:
        return provider.base_url.rstrip("/") + "/embeddings", data

    def embedding_response(self, body: Payload) -> Payload:
        return body

"""Provider hooks for vector discovery, translation and response normalization."""

from dataclasses import dataclass
from typing import ClassVar

from async_work import decode

from .transport import ERRORS, bounded


async def metadata(client, method, url, **kwargs):
    async with client.stream(method, url, **kwargs) as response:
        response.raise_for_status()
        return await decode(b"".join([chunk async for chunk in bounded(response)]))


def vector_response(vectors, count):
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
    original: dict


class EmbeddingAdapter:
    """The default wire format is OpenAI-compatible. Subclasses override differences."""

    embeddings: ClassVar[bool] = True
    embedding_protocols: ClassVar[tuple[str, ...]] = ("embeddings",)
    text_inputs_only: ClassVar[bool] = False

    separate_vector_ids: ClassVar[bool] = False

    def dedicated_embeddings(self, provider):
        return False

    async def list_embeddings(self, client, provider):
        caps = {}
        models = await self.list_models(client, provider, capabilities=caps)
        ids = {m for m, c in caps.items() if c.protocol == "embeddings" or c.embeddings}
        try:
            extra = await self.supplemental_vectors(client, provider, models)
            ids.update(extra.intersection(models))
        except ERRORS:
            # A proxy may expose only the compatibility API.
            pass
        return dict.fromkeys(ids, "listed")

    async def supplemental_vectors(self, client, provider, models):
        return set()

    def also_chat(self, row):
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

    def is_embedding(self, row):
        endpoints = row.get("supported_endpoints")
        if isinstance(endpoints, list) and any(
            isinstance(p, str) and p.rstrip("/").endswith("/embeddings")
            for p in endpoints
        ):
            return True
        caps = row.get("capabilities")
        if isinstance(caps, dict):
            for key in ("embedding", "embeddings", "embed"):
                if isinstance(caps.get(key), bool):
                    return caps[key]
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

    def embedding_request(self, provider, data):
        return provider.base_url.rstrip("/") + "/embeddings", data

    def embedding_response(self, body):
        return body

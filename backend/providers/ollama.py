from dataclasses import dataclass
from typing import ClassVar

import httpx
from config.settings import Provider

from .embedding import metadata
from .local_embeddings import LocalDefinition
from .transport import Payload


@dataclass(frozen=True)
class Ollama(LocalDefinition):
    responses_api: ClassVar[bool] = True
    id: str = "ollama"
    name: str = "Ollama"
    url: str = "http://ollama:11434/v1"
    local: bool = True

    text_inputs_only: ClassVar[bool] = True

    async def vector_names(
        self, client: httpx.AsyncClient, base: str, models: dict[str, str]
    ) -> set[str]:
        import asyncio

        from .transport import ERRORS

        async def check(name: str) -> bool:
            try:
                row = await metadata(
                    client, "POST", base + "/api/show", json={"model": name}
                )
                return self.is_embedding({"capabilities": row.get("capabilities")})
            except ERRORS:
                return False

        names = list(models)
        found: set[str] = set()
        for start in range(0, len(names), 8):
            group = names[start : start + 8]
            results = await asyncio.gather(*(check(name) for name in group))
            found.update(name for name, ok in zip(group, results, strict=True) if ok)
        return found

    def embedding_request(
        self, provider: Provider, data: Payload
    ) -> tuple[str, Payload]:
        if not self.dedicated_embeddings(provider):
            return super().embedding_request(provider, data)
        payload: Payload = {
            k: data[k] for k in ("model", "input", "dimensions") if k in data
        }
        return provider.base_url.rstrip("/").removesuffix("/v1") + "/api/embed", {
            **payload,
            "truncate": False,
        }

    def embedding_response(self, body: Payload) -> Payload:
        from .embedding import vector_response

        if "embeddings" in body:
            return vector_response(body["embeddings"], body.get("prompt_eval_count"))
        return body

from dataclasses import dataclass
from typing import ClassVar

import httpx
from config.settings import Provider

from .embedding import metadata
from .local_embeddings import LocalDefinition
from .transport import ERRORS, CapabilityMap


@dataclass(frozen=True)
class VLLM(LocalDefinition):
    realtime_path: ClassVar[str | None] = "/realtime"
    responses_api: ClassVar[bool] = True
    id: str = "vllm"
    name: str = "vLLM"
    url: str = "http://vllm:8000/v1"
    local: bool = True

    def dedicated_transcriptions(self, provider: Provider) -> bool:
        return provider.base_url.rstrip("/").endswith("/v1")

    dedicated_translations = dedicated_transcriptions
    dedicated_rerank = dedicated_transcriptions

    async def list_rerank(
        self, client: httpx.AsyncClient, provider: Provider
    ) -> dict[str, str]:
        return await self._specialists(client, provider, "rerank", "/v1/rerank")

    async def list_translations(
        self, client: httpx.AsyncClient, provider: Provider
    ) -> dict[str, str]:
        return await self._specialists(
            client, provider, "translation", "/v1/audio/translations"
        )

    async def list_transcriptions(
        self, client: httpx.AsyncClient, provider: Provider
    ) -> dict[str, str]:
        return await self._specialists(
            client, provider, "transcription", "/v1/audio/transcriptions"
        )

    async def _specialists(
        self, client: httpx.AsyncClient, provider: Provider, operation: str, path: str
    ) -> dict[str, str]:
        discovered: CapabilityMap = {}
        models = await self.list_models(client, provider, capabilities=discovered)
        found = {
            name: models[name]
            for name, caps in discovered.items()
            if getattr(caps, operation) and name in models
        }
        if not found and models:
            base = provider.base_url.rstrip("/").removesuffix("/v1")
            try:
                if await self.only_endpoint(client, base, path):
                    return models
            except ERRORS:
                pass
        return found

    def dedicated_speech(self, provider: Provider) -> bool:
        return provider.base_url.rstrip("/").endswith("/v1")

    async def list_speech(
        self, client: httpx.AsyncClient, provider: Provider, capabilities: CapabilityMap
    ) -> dict[str, str]:
        discovered: CapabilityMap = {}
        models = await self.list_models(client, provider, capabilities=discovered)
        found = {
            name: caps.speech or caps
            for name, caps in discovered.items()
            if caps.speech or caps.protocol == "speech"
        }
        if not found and models:
            base = provider.base_url.rstrip("/").removesuffix("/v1")
            try:
                if await self.only_endpoint(client, base, "/v1/audio/speech"):
                    found = {
                        name: self.speech_capabilities({"id": name}) for name in models
                    }
            except ERRORS:
                pass
        capabilities.clear()
        capabilities.update(found)
        return {name: models[name] for name in found if name in models}

    @staticmethod
    async def only_endpoint(client: httpx.AsyncClient, base: str, path: str) -> bool:
        # A single-purpose server can expose several IDs for its served model.
        schema = await metadata(client, "GET", base + "/openapi.json")
        paths = schema["paths"]
        return "post" in paths.get(path, {}) and "/v1/chat/completions" not in paths

    async def vector_names(
        self, client: httpx.AsyncClient, base: str, models: dict[str, str]
    ) -> set[str]:
        return (
            set(models)
            if await self.only_endpoint(client, base, "/v1/embeddings")
            else set()
        )

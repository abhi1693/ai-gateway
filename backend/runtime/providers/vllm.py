from dataclasses import dataclass

from .embedding import metadata
from .local_embeddings import LocalDefinition
from .transport import ERRORS


@dataclass(frozen=True)
class VLLM(LocalDefinition):
    id: str = "vllm"
    name: str = "vLLM"
    url: str = "http://vllm:8000/v1"
    local: bool = True

    def dedicated_transcriptions(self, provider):
        return provider.base_url.rstrip("/").endswith("/v1")

    dedicated_translations = dedicated_transcriptions

    async def list_translations(self, client, provider):
        return await self._audio_models(client, provider, "translation")

    async def list_transcriptions(self, client, provider):
        return await self._audio_models(client, provider, "transcription")

    async def _audio_models(self, client, provider, operation):
        discovered = {}
        models = await self.list_models(client, provider, capabilities=discovered)
        found = {
            name: models[name]
            for name, caps in discovered.items()
            if getattr(caps, operation) and name in models
        }
        if not found and models:
            base = provider.base_url.rstrip("/").removesuffix("/v1")
            try:
                if await self.only_endpoint(client, base, f"/v1/audio/{operation}s"):
                    return models
            except ERRORS:
                pass
        return found

    def dedicated_speech(self, provider):
        return provider.base_url.rstrip("/").endswith("/v1")

    async def list_speech(self, client, provider, capabilities):
        discovered = {}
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
    async def only_endpoint(client, base, path):
        # A single-purpose server can expose several IDs for its served model.
        schema = await metadata(client, "GET", base + "/openapi.json")
        paths = schema["paths"]
        return "post" in paths.get(path, {}) and "/v1/chat/completions" not in paths

    async def vector_names(self, client, base, models):
        return (
            set(models)
            if await self.only_endpoint(client, base, "/v1/embeddings")
            else set()
        )

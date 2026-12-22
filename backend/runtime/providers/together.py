from dataclasses import dataclass

from .base import ListDefinition


@dataclass(frozen=True)
class Together(ListDefinition):
    id: str = "together"
    name: str = "Together AI"
    url: str = "https://api.together.ai/v1"
    speech_prefixes = ("hexgrad/Kokoro-", "canopylabs/orpheus-", "cartesia/sonic-")

    def embedding_request(self, provider, data):
        # Together returns floating point vectors. Encode them at delivery.
        body = dict(data)
        body.pop("encoding_format", None)
        return super().embedding_request(provider, body)

    def supports_chat(self, row):
        if not super().supports_chat(row):
            return False
        return (row.get("type") or "chat").lower() in (
            "chat",
            "language",
            "code",
            "multimodal",
            "chat-completion",
        )

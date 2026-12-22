from dataclasses import dataclass

from .base import ListDefinition


@dataclass(frozen=True)
class Together(ListDefinition):
    id: str = "together"
    name: str = "Together AI"
    url: str = "https://api.together.ai/v1"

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

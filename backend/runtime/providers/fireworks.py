from dataclasses import dataclass

from .base import ListDefinition


@dataclass(frozen=True)
class Fireworks(ListDefinition):
    id: str = "fireworks"
    name: str = "Fireworks AI"
    url: str = "https://api.fireworks.ai/inference/v1"

    def supports_chat(self, row):
        if not super().supports_chat(row):
            return False
        return row.get("supports_chat", row.get("supportsChat", True)) and (
            row.get("kind") or ""
        ).lower() not in ("embedding", "image", "audio")

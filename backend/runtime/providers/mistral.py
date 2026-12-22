from dataclasses import dataclass

from .base import Definition


@dataclass(frozen=True)
class Mistral(Definition):
    id: str = "mistral"
    name: str = "Mistral AI"
    url: str = "https://api.mistral.ai/v1"

    def supports_chat(self, row):
        if not super().supports_chat(row):
            return False
        return (row.get("capabilities") or {}).get("completion_chat") is not False

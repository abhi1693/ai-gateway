from dataclasses import dataclass

from .base import Definition


@dataclass(frozen=True)
class Groq(Definition):
    id: str = "groq"
    name: str = "Groq"
    url: str = "https://api.groq.com/openai/v1"
    token_field: str = "max_completion_tokens"

    def supports_chat(self, row):
        if not super().supports_chat(row):
            return False
        return row.get("active", True) and not row["id"].startswith(
            ("whisper-", "playai-tts", "canopylabs/orpheus-")
        )

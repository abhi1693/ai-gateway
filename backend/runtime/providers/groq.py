from dataclasses import dataclass
from typing import ClassVar, Literal

from .base import Definition
from .transport import Payload


@dataclass(frozen=True)
class Groq(Definition):
    responses_api: ClassVar[bool] = True
    id: str = "groq"
    name: str = "Groq"
    url: str = "https://api.groq.com/openai/v1"
    translation_models: ClassVar[tuple[str, ...]] = ("whisper-large-v3",)
    transcription_models: ClassVar[tuple[str, ...]] = (
        "whisper-large-v3",
        "whisper-large-v3-turbo",
        "distil-whisper-large-v3-en",
    )
    speech_prefixes: ClassVar[tuple[str, ...]] = ("canopylabs/orpheus-",)
    speech_formats: ClassVar[tuple[str, ...]] = ("wav",)

    token_field: Literal["max_completion_tokens"] = "max_completion_tokens"

    def preset_voices(self, model: str) -> tuple[str, ...]:
        return {
            "canopylabs/orpheus-v1-english": (
                "autumn",
                "diana",
                "hannah",
                "austin",
                "daniel",
                "troy",
            ),
            "canopylabs/orpheus-arabic-saudi": (
                "abdullah",
                "fahad",
                "sultan",
                "lulwa",
                "noura",
                "aisha",
            ),
        }.get(model, ())

    def supports_chat(self, row: Payload) -> bool:
        if not super().supports_chat(row):
            return False
        return row.get("active", True) and not row["id"].startswith(
            ("whisper-", "playai-tts", "canopylabs/orpheus-")
        )

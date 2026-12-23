from dataclasses import dataclass

from .base import Definition


@dataclass(frozen=True)
class Groq(Definition):
    responses_api = True
    id: str = "groq"
    name: str = "Groq"
    url: str = "https://api.groq.com/openai/v1"
    translation_models = ("whisper-large-v3",)
    transcription_models = (
        "whisper-large-v3",
        "whisper-large-v3-turbo",
        "distil-whisper-large-v3-en",
    )
    speech_prefixes = ("canopylabs/orpheus-",)
    speech_formats = ("wav",)

    token_field: str = "max_completion_tokens"

    def preset_voices(self, model):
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

    def supports_chat(self, row):
        if not super().supports_chat(row):
            return False
        return row.get("active", True) and not row["id"].startswith(
            ("whisper-", "playai-tts", "canopylabs/orpheus-")
        )

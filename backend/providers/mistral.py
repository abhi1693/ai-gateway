from dataclasses import dataclass
from typing import ClassVar

from config.settings import Provider

from .base import Definition
from .transport import Payload


@dataclass(frozen=True)
class Mistral(Definition):
    realtime_path: ClassVar[str | None] = "/audio/transcriptions/realtime"
    responses_api: ClassVar[bool] = True
    id: str = "mistral"
    name: str = "Mistral AI"
    url: str = "https://api.mistral.ai/v1"
    text_inputs_only: ClassVar[bool] = True
    moderation_prefixes: ClassVar[tuple[str, ...]] = ("mistral-moderation-",)
    transcription_models: ClassVar[tuple[str, ...]] = (
        "voxtral-mini-latest",
        "voxtral-mini-2507",
        "voxtral-mini-2602",
        "voxtral-mini-transcribe-26-02",
    )
    speech_prefixes: ClassVar[tuple[str, ...]] = ("voxtral-mini-tts",)

    def preset_voices(self, model: str) -> tuple[str, ...]:
        return (
            "en_paul_neutral",
            "en_paul_happy",
            "en_paul_cheerful",
            "en_paul_excited",
            "en_paul_confident",
            "en_paul_sad",
            "en_paul_frustrated",
            "en_paul_angry",
            "gb_jane_neutral",
            "gb_jane_confident",
            "gb_jane_curious",
            "gb_jane_confused",
            "gb_jane_sarcasm",
            "gb_jane_sad",
            "gb_jane_shameful",
            "gb_jane_jealousy",
            "gb_jane_frustrated",
            "gb_oliver_neutral",
            "gb_oliver_cheerful",
            "gb_oliver_excited",
            "gb_oliver_confident",
            "gb_oliver_curious",
            "gb_oliver_sad",
            "gb_oliver_angry",
            "fr_marie_neutral",
            "fr_marie_happy",
            "fr_marie_excited",
            "fr_marie_curious",
            "fr_marie_sad",
            "fr_marie_angry",
        )

    def speech_request(self, provider: Provider, body: Payload) -> tuple[str, Payload]:
        body["voice_id"] = body.pop("voice")
        return super().speech_request(provider, body)

    def embedding_request(
        self, provider: Provider, data: Payload
    ) -> tuple[str, Payload]:
        body = dict(data)
        if "dimensions" in body:
            body["output_dimension"] = body.pop("dimensions")
        body.pop("user", None)
        return super().embedding_request(provider, body)

    def supports_chat(self, row: Payload) -> bool:
        if not super().supports_chat(row):
            return False
        return (row.get("capabilities") or {}).get("completion_chat") is not False

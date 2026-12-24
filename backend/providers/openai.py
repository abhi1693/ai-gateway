import re
from dataclasses import dataclass, replace
from typing import ClassVar, Literal

from config.settings import OPENAI_BASE, Provider
from models import Model
from models.astra import Astra
from models.capabilities import Capabilities
from models.codex import CodexModel
from models.gpt import GPT
from models.gpt_image import GPTImage
from models.gpt_pro import GPT55Pro
from models.search import SearchGPT

from .base import Definition
from .transport import Payload


@dataclass(frozen=True)
class OpenAI(Definition):
    realtime_path: ClassVar[str | None] = "/realtime"
    responses_api: ClassVar[bool] = True
    id: str = "openai"
    name: str = "OpenAI"
    url: str = OPENAI_BASE
    moderation_prefixes: ClassVar[tuple[str, ...]] = (
        "omni-moderation-",
        "text-moderation-",
    )

    def moderation_inputs(self, row: Payload) -> tuple[str, ...]:
        if isinstance(row["id"], str) and row["id"].startswith("omni-moderation-"):
            return ("text", "image")
        return super().moderation_inputs(row)

    translation_models: ClassVar[tuple[str, ...]] = ("whisper-1",)
    transcription_models: ClassVar[tuple[str, ...]] = (
        "whisper-1",
        "gpt-transcribe",
        "gpt-4o-transcribe",
        "gpt-4o-mini-transcribe",
        "gpt-4o-transcribe-diarize",
    )
    speech_prefixes: ClassVar[tuple[str, ...]] = ("tts-1", "gpt-4o-mini-tts")
    speech_options: ClassVar[tuple[str, ...]] = ("instructions", "speed")

    oauth: Literal["subscription"] = "subscription"
    oauth_description: ClassVar[str | None] = "Use your ChatGPT subscription"
    token_field: Literal["max_completion_tokens"] = "max_completion_tokens"

    model_type: ClassVar[type[Model]] = GPT
    model_families: ClassVar[tuple[type[Model], ...]] = (
        GPTImage,
        Astra,
        SearchGPT,
        GPT55Pro,
    )
    subscription_model: ClassVar[type[Model] | None] = CodexModel

    def is_transcription(self, row: Payload) -> bool:
        return super().is_transcription(row) or bool(
            re.fullmatch(
                r"gpt-(?:4o-(?:mini-)?)?transcribe(?:-diarize)?-\d{4}-\d{2}-\d{2}",
                row["id"],
            )
        )

    def transcription_request(
        self, provider: Provider, body: Payload
    ) -> tuple[str, Payload]:
        if "transcribe-diarize" in body["model"]:
            body = {**body, "chunking_strategy": "auto"}
        return super().transcription_request(provider, body)

    def preset_voices(self, model: str) -> tuple[str, ...]:
        base = (
            "alloy",
            "ash",
            "coral",
            "echo",
            "fable",
            "onyx",
            "nova",
            "sage",
            "shimmer",
        )
        return (
            base
            if model.startswith("tts-1")
            else (*base, "ballad", "verse", "marin", "cedar")
        )

    def speech_capabilities(self, row: Payload) -> Capabilities:
        caps = super().speech_capabilities(row)
        return (
            replace(caps, speech_options=("speed",))
            if row["id"].startswith("tts-1")
            else caps
        )

    def model(self, name: str, *, provider: Provider | None = None) -> Model:
        # Never grant official model behavior by name on a compatible endpoint.
        if provider is not None and not provider.openai_api:
            return Model(name)
        return super().model(name, provider=provider)

    def capabilities(
        self, row: Payload, *, provider: Provider | None = None
    ) -> Capabilities:
        if provider is None:
            return Model(row.get("id", "")).capabilities(row)
        return super().capabilities(row, provider=provider)

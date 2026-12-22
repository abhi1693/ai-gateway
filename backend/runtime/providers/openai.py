from dataclasses import dataclass, replace
from typing import Literal

from models import Model
from models.astra import Astra
from models.codex import CodexModel
from models.gpt import GPT
from models.gpt_image import GPTImage
from models.gpt_pro import GPT55Pro
from models.search import SearchGPT
from settings import OPENAI_BASE

from .base import Definition


@dataclass(frozen=True)
class OpenAI(Definition):
    id: str = "openai"
    name: str = "OpenAI"
    url: str = OPENAI_BASE
    speech_prefixes = ("tts-1", "gpt-4o-mini-tts")
    speech_options = ("instructions", "speed")

    oauth: Literal["subscription"] = "subscription"
    oauth_description = "Use your ChatGPT subscription"
    token_field: str = "max_completion_tokens"

    model_type = GPT
    model_families = (GPTImage, Astra, SearchGPT, GPT55Pro)
    subscription_model = CodexModel

    def preset_voices(self, model):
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

    def speech_capabilities(self, row):
        caps = super().speech_capabilities(row)
        return (
            replace(caps, speech_options=("speed",))
            if row["id"].startswith("tts-1")
            else caps
        )

    def model(self, name, *, provider=None):
        # Never grant official model behavior by name on a compatible endpoint.
        if provider is not None and not provider.openai_api:
            return Model(name)
        return super().model(name, provider=provider)

    def capabilities(self, row, *, provider=None):
        if provider is None:
            return Model(row.get("id", "")).capabilities(row)
        return super().capabilities(row, provider=provider)

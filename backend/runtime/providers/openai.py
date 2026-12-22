from dataclasses import dataclass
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
    oauth: Literal["subscription"] = "subscription"
    oauth_description = "Use your ChatGPT subscription"
    token_field: str = "max_completion_tokens"

    model_type = GPT
    model_families = (GPTImage, Astra, SearchGPT, GPT55Pro)
    subscription_model = CodexModel

    def model(self, name, *, provider=None):
        # Never grant official model behavior by name on a compatible endpoint.
        if provider is not None and not provider.openai_api:
            return Model(name)
        return super().model(name, provider=provider)

    def capabilities(self, row, *, provider=None):
        if provider is None:
            return Model(row.get("id", "")).capabilities(row)
        return super().capabilities(row, provider=provider)

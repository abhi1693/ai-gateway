"""Built-in provider registration, endpoint resolution and connection choices."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Any, Literal
from urllib.parse import urlsplit

from config.settings import Environment, Provider
from pydantic import Field
from pydantic_settings import SettingsConfigDict

from .anthropic import Anthropic
from .base import Definition, ProviderChoice
from .cerebras import Cerebras
from .deepseek import DeepSeek
from .fireworks import Fireworks
from .gemini import Gemini
from .groq import Groq
from .lmstudio import LMStudio
from .mistral import Mistral
from .ollama import Ollama
from .openai import OpenAI
from .openrouter import OpenRouter
from .together import Together
from .typesafe import TypeSafe
from .vllm import VLLM
from .xai import XAI

LocalId = Literal["ollama", "vllm", "lmstudio"]


class LocalEndpoints(Environment):
    model_config = SettingsConfigDict(env_ignore_empty=True)
    local_provider_urls: dict[LocalId, str] = Field(default_factory=dict)


BUILTINS = (
    OpenAI(),
    Anthropic(),
    Cerebras(),
    Gemini(),
    XAI(),
    DeepSeek(),
    Groq(),
    Mistral(),
    OpenRouter(),
    Fireworks(),
    Together(),
    TypeSafe(),
    Ollama(),
    VLLM(),
    LMStudio(),
)
_BY_ID = {item.id: item for item in BUILTINS}
_BY_URL = {item.url: item for item in BUILTINS}
_BY_OAUTH = {item.id: item for item in BUILTINS if item.oauth_url}
_OAUTH_URLS = {item.oauth_url for item in _BY_OAUTH.values()}


def builtin(provider_id: str) -> Definition | None:
    return _BY_ID.get(provider_id)


def _configured_builtin(url: str, provider_id: str | None) -> Definition | None:
    return _BY_ID.get(provider_id) if provider_id else _BY_URL.get(url.rstrip("/"))


def definition(url: str, provider_id: str | None = None) -> Definition:
    item = _configured_builtin(url, provider_id)
    if item is not None:
        return item
    identifier = provider_id or "custom-" + sha256(url.encode()).hexdigest()[:16]
    return Definition(identifier, urlsplit(url).netloc, url)


@dataclass(frozen=True, slots=True)
class ConnectionTarget:
    """Only trusted origins have a public provider ID. Local services retain their billing label."""

    provider: str | None
    subscription: bool = False
    local_id: str | None = None

    @property
    def service(self) -> str:
        return self.provider or self.local_id or "custom"


def connection_target(config: Mapping[str, Any], name: str) -> ConnectionTarget:
    if name in config["accounts"]:
        account = config["accounts"][name]
        return ConnectionTarget("openai", account.get("auth", "chatgpt") == "chatgpt")

    settings = config["providers"][name]
    url = settings["base_url"].rstrip("/")
    provider_id = settings.get("provider_id")
    item = _configured_builtin(url, provider_id)
    if item and item.local:
        return ConnectionTarget(None, local_id=item.id)
    if oauth := _BY_OAUTH.get(settings.get("oauth")):
        if provider_id in (None, oauth.id) and url == oauth.oauth_url:
            return ConnectionTarget(oauth.id, subscription=True)
        return ConnectionTarget(None)
    if item and url == item.url.rstrip("/"):
        return ConnectionTarget(item.id)
    return ConnectionTarget(None)


def catalog_adapter(provider: Provider) -> Definition:
    # Some OAuth connections have a different catalog origin from their API.
    return _BY_OAUTH.get(provider.oauth or "") or definition(
        provider.base_url, provider.provider_id
    )


def catalog(
    *, google: bool = False
) -> tuple[dict[str, Definition], list[ProviderChoice]]:
    entries: dict[str, Definition] = {}
    overrides = LocalEndpoints().local_provider_urls
    for item in BUILTINS:
        if item.local and item.id in overrides:
            url = overrides[item.id].rstrip("/")
            if (
                any(p.id != item.id and p.url == url for p in BUILTINS)
                or url in _OAUTH_URLS
            ):
                raise ValueError("Local provider endpoints must be distinct")
            item = replace(item, url=url)
        Provider(base_url=item.url, allow_private_http=item.url.startswith("http://"))
        if any(p.id != item.id and p.url == item.url for p in entries.values()):
            raise ValueError("Duplicate provider endpoint")
        entries[item.id] = item
    oauth_clients = {"gemini"} if google else set()
    choices = [
        item.connection_choice(
            oauth_clients=oauth_clients,
            configured=item.id in overrides,
        )
        for item in entries.values()
    ]
    return entries, choices

"""Built-in provider registration, endpoint resolution and connection choices."""

from dataclasses import replace
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import SettingsConfigDict
from settings import Environment, Provider

from .base import Definition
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


def builtin(provider_id):
    return _BY_ID.get(provider_id)


def definition(url, provider_id=None):
    item = _BY_ID.get(provider_id) if provider_id else _BY_URL.get(url.rstrip("/"))
    if item is not None:
        return item
    identifier = provider_id or "custom-" + sha256(url.encode()).hexdigest()[:16]
    return Definition(identifier, urlsplit(url).netloc, url)


def catalog_adapter(provider):
    # Some OAuth connections have a different catalog origin from their API.
    return _BY_OAUTH.get(provider.oauth) or definition(
        provider.base_url, provider.provider_id
    )


def catalog(allowed, google=False):
    entries = {item.id: item for item in BUILTINS if item.oauth == "subscription"}
    overrides = LocalEndpoints().local_provider_urls
    enabled = set()
    for value in allowed:
        item = _BY_ID.get(value) or definition(value)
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
        enabled.add(item.id)
    oauth_clients = {"gemini"} if google else set()
    choices = [
        item.connection_choice(
            enabled=item.id in enabled,
            oauth_clients=oauth_clients,
            configured=item.id in overrides,
        )
        for item in entries.values()
    ]
    return entries, choices

"""Built-in provider registration, endpoint resolution and connection choices."""

from dataclasses import replace
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import SettingsConfigDict
from settings import Environment, Provider, Strict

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
from .xai import GROK_PROXY, XAI

Method = Literal["oauth", "api_key", "keyless"]
LocalId = Literal["ollama", "vllm", "lmstudio"]


class LocalEndpoints(Environment):
    model_config = SettingsConfigDict(env_ignore_empty=True)
    local_provider_urls: dict[LocalId, str] = Field(default_factory=dict)


class ProviderChoice(Strict):
    base_url: str | None = Field(
        description="Fixed API base URL for non-local providers, optional default for local providers."
    )
    id: str
    name: str
    methods: list[Method]
    local: bool = False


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
_BY_OAUTH = {item.catalog_oauth: item for item in BUILTINS if item.catalog_oauth}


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
                or url == GROK_PROXY
            ):
                raise ValueError("Local provider endpoints must be distinct")
            item = replace(item, url=url)
        Provider(base_url=item.url, allow_private_http=item.url.startswith("http://"))
        if any(p.id != item.id and p.url == item.url for p in entries.values()):
            raise ValueError("Duplicate provider endpoint")
        entries[item.id] = item
        enabled.add(item.id)
    choices = []
    for item in entries.values():
        methods = ["oauth"] if item.oauth and (item.oauth != "google" or google) else []
        if item.id in enabled:
            if item.url.startswith("https://") or item.local:
                methods.append("api_key")
            if item.local or item.id.startswith("custom-"):
                methods.append("keyless")
        choices.append(
            ProviderChoice(
                id=item.id,
                name=item.name,
                methods=methods,
                local=item.local,
                base_url=None if item.local and item.id not in overrides else item.url,
            )
        )
    return entries, choices

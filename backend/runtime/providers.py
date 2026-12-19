"""Provider catalog, endpoint defaults and protocol capabilities."""

import re
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import SettingsConfigDict
from settings import Environment, Provider, Strict

Method = Literal["oauth", "api_key", "keyless"]
LocalId = Literal["ollama", "vllm", "lmstudio"]


class LocalEndpoints(Environment):
    model_config = SettingsConfigDict(env_ignore_empty=True)
    local_provider_urls: dict[LocalId, str] = Field(default_factory=dict)


class ProviderChoice(Strict):
    base_url: str | None
    id: str
    name: str
    methods: list[Method]
    local: bool = False


def reasoning_levels(row):
    """Read explicit levels only. Missing metadata is distinct from an empty list."""
    caps = row.get("capabilities")
    raw = row.get("supportedReasoningEfforts", row.get("supported_reasoning_efforts"))
    if raw is None and isinstance(caps, dict):
        raw = caps.get("reasoning_efforts")
    if not isinstance(raw, list):
        return None
    levels = []
    for entry in raw:
        level = entry.get("reasoningEffort") if isinstance(entry, dict) else entry
        if (
            isinstance(level, str)
            and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", level)
            and level not in levels
        ):
            levels.append(level)
    return tuple(levels) if levels or not raw else None


@dataclass(frozen=True)
class Capabilities:
    efforts: tuple[str, ...] | None = None
    protocol: Literal["chat", "responses"] = "chat"
    streaming: bool | None = None
    web_search: bool | None = None
    structured: bool | None = None
    usage: bool | None = None

    def unsupported(self, request, budget):
        if (
            "reasoning_effort" in request
            and self.efforts is not None
            and request["reasoning_effort"] not in self.efforts
        ):
            return "unsupported_reasoning_effort"
        if self.web_search is False and "web_search_options" in request:
            return "web_search_not_supported"
        if self.streaming is False and request.get("stream"):
            return "streaming_not_supported"
        fmt = request.get("response_format")
        if (
            self.structured is False
            and isinstance(fmt, dict)
            and fmt.get("type") in ("json_schema", "json_object")
        ):
            return "structured_output_not_supported"
        if self.usage is False and budget:
            return "usage_reporting_unavailable"
        return None


@dataclass(frozen=True)
class Definition:
    id: str
    name: str
    url: str
    oauth: Literal["subscription", "device", "google", "pkce"] | None = None
    token_field: str = "max_tokens"
    local: bool = False
    models_path: str = "/models"

    def capabilities(self, row):
        # Preserve unknown support for providers without capability metadata.
        caps = row.get("capabilities")
        flags = caps if isinstance(caps, dict) else {}
        params = row.get("supported_parameters")
        if self.id == "openrouter" and isinstance(params, list):
            return Capabilities(
                efforts=reasoning_levels(row),
                structured="structured_outputs" in params
                or "response_format" in params,
            )
        return Capabilities(
            efforts=reasoning_levels(row),
            streaming=flags.get("streaming"),
            web_search=flags.get("web_search"),
            structured=flags.get("structured_outputs"),
            usage=flags.get("usage_reporting"),
        )

    def supports_chat(self, row):
        # Filter explicit non-chat capabilities. Model IDs remain provider-owned.
        if self.id == "mistral":
            return (row.get("capabilities") or {}).get("completion_chat") is not False
        if self.id == "openrouter":
            arch = row.get("architecture") or {}
            return all(
                "text" in arch.get(k, ["text"])
                for k in ("input_modalities", "output_modalities")
            )
        if self.id == "groq":
            return row.get("active", True) and not row["id"].startswith(
                ("whisper-", "playai-tts", "canopylabs/orpheus-")
            )
        if self.id == "together":
            return (row.get("type") or "chat").lower() in (
                "chat",
                "language",
                "code",
                "multimodal",
                "chat-completion",
            )
        if self.id == "fireworks":
            return row.get("supports_chat", row.get("supportsChat", True)) and (
                row.get("kind") or ""
            ).lower() not in ("embedding", "image", "audio")
        return True


GROK_PROXY = "https://cli-chat-proxy.grok.com/v1"
BUILTINS = (
    Definition(
        "openai",
        "OpenAI",
        "https://api.openai.com/v1",
        "subscription",
        "max_completion_tokens",
    ),
    Definition(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "google",
    ),
    Definition("xai", "xAI (Grok)", "https://api.x.ai/v1", "device"),
    Definition("deepseek", "DeepSeek", "https://api.deepseek.com"),
    Definition(
        "groq",
        "Groq",
        "https://api.groq.com/openai/v1",
        token_field="max_completion_tokens",
    ),
    Definition("mistral", "Mistral AI", "https://api.mistral.ai/v1"),
    Definition(
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        "pkce",
        models_path="/models/user",
    ),
    Definition("fireworks", "Fireworks AI", "https://api.fireworks.ai/inference/v1"),
    Definition("together", "Together AI", "https://api.together.ai/v1"),
    Definition("typesafe", "TypeSafe", "https://api.typesafe.ai/v1"),
    Definition("ollama", "Ollama", "http://ollama:11434/v1", local=True),
    Definition("vllm", "vLLM", "http://vllm:8000/v1", local=True),
    Definition(
        "lmstudio", "LM Studio", "http://host.docker.internal:1234/v1", local=True
    ),
)


def definition(url, provider_id=None):
    if provider_id:
        for item in BUILTINS:
            if item.id == provider_id:
                return item
        return Definition(provider_id, urlsplit(url).netloc, url)
    for item in BUILTINS:
        if item.url == url.rstrip("/"):
            return item
    host = urlsplit(url).netloc
    return Definition("custom-" + sha256(url.encode()).hexdigest()[:16], host, url)


def catalog(allowed, google=False):
    entries = {item.id: item for item in BUILTINS if item.oauth == "subscription"}
    keys = {item.id: item for item in BUILTINS}
    overrides = LocalEndpoints().local_provider_urls
    enabled = set()
    for value in allowed:
        item = keys.get(value) or definition(value)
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

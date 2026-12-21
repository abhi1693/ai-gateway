"""Provider catalog, endpoint defaults and protocol capabilities."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

import content_files
import image_inputs
import openai_images
import searxng
from pydantic import Field
from pydantic_settings import SettingsConfigDict
from settings import OPENAI_BASE, OPENROUTER_BASE, Environment, Provider, Strict

Method = Literal["oauth", "api_key", "keyless"]
LocalId = Literal["ollama", "vllm", "lmstudio"]
HOSTED_MIN_TOKENS = 16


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


class ImageProfile(Strict):
    """Capabilities of one delivery path, before workspace permission checks."""

    image_backend: (
        Literal["openai_images", "openai_responses_image", "openrouter_images"] | None
    )
    image_sizes: list[str]
    image_aspect_ratios: list[str] = Field(default_factory=list)
    image_qualities: list[str]
    image_min_inputs: int = 0
    image_max_inputs: int = content_files.MAX_FILES
    image_min_edge: int = 1
    image_max_pixels: int = image_inputs.MAX_PIXELS
    image_editing: bool
    image_references: bool
    image_mask: bool
    image_preserve_unmasked: bool = False


def reasoning_levels(row):
    """Read explicit levels only. Missing metadata is distinct from an empty list."""
    caps = row.get("capabilities")
    raw = row.get("supportedReasoningEfforts", row.get("supported_reasoning_efforts"))
    if raw is None and isinstance(caps, dict):
        raw = caps.get("reasoning_efforts")
        if raw is None and isinstance(reasoning := caps.get("reasoning"), dict):
            raw = reasoning.get("supported_efforts", reasoning.get("effort"))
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


def modalities(row, kind):
    """Read advertised media types only. A missing list means unconfirmed."""
    for source in (
        row.get("architecture"),
        row.get("modalities"),
        row.get("capabilities"),
        row,
    ):
        if not isinstance(source, dict):
            continue
        for key in (kind + "_modalities", kind + "Modalities", kind):
            values = source.get(key)
            if isinstance(values, list):
                values = [v.get("type") if isinstance(v, dict) else v for v in values]
                modes = tuple(
                    mode
                    for mode in ("text", "image", "audio", "video", "file")
                    if mode in values
                )
                if modes:
                    return modes
    return None


@dataclass(frozen=True)
class Capabilities:
    efforts: tuple[str, ...] | None = None
    protocol: Literal[
        "chat",
        "responses",
        "video",
        "openai_hosted",
        "openai_images",
        "openai_responses_image",
        "openrouter_images",
    ] = "chat"
    streaming: bool | None = None
    web_search: bool | None = None
    responses_search: bool = False
    search_only: bool = False
    structured: bool | None = None
    usage: bool | None = None

    pcm_audio: bool = False
    inputs: tuple[str, ...] | None = None
    outputs: tuple[str, ...] | None = None
    video_ratios: tuple[str, ...] = ()
    video_durations: tuple[int, ...] = ()
    image_sizes: tuple[str, ...] = ()
    image_ratios: tuple[str, ...] = ()
    image_qualities: tuple[str, ...] = ()
    image_min_inputs: int = 0
    image_max_inputs: int = content_files.MAX_FILES
    image_min_edge: int = 1
    image_max_pixels: int = image_inputs.MAX_PIXELS
    image_format: Literal["png", "jpeg", "webp"] | None = None
    # Some chat models have dedicated media workflows under the same model ID.
    image: Capabilities | None = None
    video: Capabilities | None = None

    @property
    def video_only(self):
        return self.protocol in ("video", "openai_hosted")

    @property
    def image_only(self):
        return self.protocol in (
            "openai_images",
            "openai_responses_image",
            "openrouter_images",
        )

    @property
    def accepts_mask(self):
        return self.protocol in ("openai_images", "openai_responses_image")

    @property
    def image_inputs(self):
        return "image" in (self.inputs or ()) and "image" in (self.outputs or ())

    def image_profile(self, flags):
        edit = self.image_inputs and flags["image_editing"]
        refs = self.image_inputs and flags["image_references"]
        mask = self.accepts_mask and edit and flags["image_mask"]
        return ImageProfile(
            image_backend=self.protocol if self.image_only else None,
            image_sizes=list(self.image_sizes),
            image_aspect_ratios=list(self.image_ratios),
            image_qualities=list(self.image_qualities),
            image_min_inputs=self.image_min_inputs,
            image_max_inputs=self.image_max_inputs if refs else int(edit),
            image_min_edge=self.image_min_edge,
            image_max_pixels=self.image_max_pixels,
            image_editing=edit,
            image_references=refs,
            image_mask=mask,
            image_preserve_unmasked=mask and bool(self.image_sizes),
        )

    def for_request(self, request):
        if self.image and "image" in request.get("modalities", ()):
            return self.image
        if self.video and "video" in request.get("modalities", ()):
            return self.video
        if (
            self.responses_search
            and request.get("web_search_options") == {}
            and self.protocol == "chat"
        ):
            return replace(self, protocol="responses")
        return self

    def unsupported(self, request, budget, *, max_tokens=None, dimensions=()):
        variant = self.for_request(request)
        if variant is not self:
            return variant.unsupported(
                request, budget, max_tokens=max_tokens, dimensions=dimensions
            )
        inputs, outputs = content_files.requirements(request)
        # Image and video generation require a confirmed delivery path.
        for media in ("image", "video"):
            if media in outputs and media not in (self.outputs or ()):
                return f"unsupported_{media}_output"
        if self.image_only and "image" not in outputs:
            return "image_request_required"
        if error := self._unsupported_image(request, dimensions):
            return error
        if self.image_only:
            if self.usage is False and budget:
                return "usage_reporting_unavailable"
            return image_inputs.unsupported_native(
                request,
                responses=self.protocol == "openai_responses_image",
                max_tokens=max_tokens,
            )
        return (
            self._unsupported_modalities(request, inputs, outputs)
            or self._unsupported_video(request, outputs, budget, max_tokens)
            or self._unsupported_options(request, budget)
        )

    def _unsupported_modalities(self, request, inputs, outputs):
        for kind, actual, available in (
            ("input", inputs, self.inputs),
            ("output", outputs, self.outputs),
        ):
            if available is not None:
                for mode in sorted(actual):
                    if mode not in available:
                        return f"unsupported_{mode}_{kind}"
        if (
            self.pcm_audio
            and "audio" in outputs
            and request["audio"]["format"] != "wav"
        ):
            return "unsupported_audio_format"
        return None

    def _unsupported_options(self, request, budget):
        if (
            "reasoning_effort" in request
            and self.efforts is not None
            and request["reasoning_effort"] not in self.efforts
        ):
            return "unsupported_reasoning_effort"
        if error := self._unsupported_search(request):
            return error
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

    def _unsupported_image(self, request, dimensions):
        if not (plan := image_inputs.layout(request)):
            return None
        if plan.edit and not self.image_inputs:
            return "unsupported_image_editing"
        if plan.references and not self.image_inputs:
            return "unsupported_image_references"
        if plan.mask and not self.accepts_mask:
            return "unsupported_image_mask"
        if plan.count < self.image_min_inputs:
            return "image_inputs_required"
        if plan.count > self.image_max_inputs:
            return "image_model_input_limit"
        if any(
            min(w, h) < self.image_min_edge or w * h > self.image_max_pixels
            for w, h in dimensions
        ):
            return "image_model_dimensions"
        return self._unsupported_image_options(request.get("image", {}))

    def _unsupported_image_options(self, options):
        if (
            "aspect_ratio" in options
            and options["aspect_ratio"] not in self.image_ratios
        ):
            return "unsupported_image_options"
        for key, supported in (
            ("size", self.image_sizes),
            ("quality", self.image_qualities),
        ):
            if key in options and (
                not supported or options[key] not in ("auto", *supported)
            ):
                return "unsupported_image_options"
        return None

    def _unsupported_video(self, request, outputs, budget, max_tokens):
        options = request.get("video")
        if options and (
            not self.video_only
            or (
                "aspect_ratio" in options
                and options["aspect_ratio"] not in self.video_ratios
            )
            or (
                "duration" in options
                and options["duration"] not in self.video_durations
            )
        ):
            return "unsupported_video_options"
        if self.video_only:
            if "video" not in outputs:
                return "video_request_required"
            messages = request.get("messages", [])
            allowed = {"messages", "model", "modalities", "stream", "video"}
            if self.protocol == "openai_hosted":
                if max_tokens is not None and max_tokens < HOSTED_MIN_TOKENS:
                    return "invalid_token_limit"
                allowed.update(("max_tokens", "max_completion_tokens"))
                for key in ("max_tokens", "max_completion_tokens"):
                    if key in request and (
                        type(request[key]) is not int
                        or request[key] < HOSTED_MIN_TOKENS
                    ):
                        return "invalid_token_limit"
            if (
                request.keys() - allowed
                or len(messages) != 1
                or messages[0].get("role") != "user"
                or not isinstance(messages[0].get("content"), str)
                or not messages[0]["content"].strip()
            ):
                return "unsupported_video_request"
            if budget and self.usage is False:
                return "video_budget_unsupported"
        return None

    def _unsupported_search(self, request):
        if self.search_only and "web_search_options" not in request:
            return "web_search_required"
        if searxng.requested(request):
            if self.search_only:
                return "web_search_not_supported"
            if not searxng.endpoint():
                return "searxng_unconfigured"
            if self.video_only or set(request.get("modalities", ())) - {"text"}:
                return "unsupported_search_output"
        elif self.web_search is False and "web_search_options" in request:
            return "web_search_not_supported"
        return None


OPENAI_IMAGE = Capabilities(
    protocol="openai_images",
    inputs=("text", "image"),
    outputs=("image",),
    image_sizes=openai_images.SIZES,
    image_qualities=openai_images.QUALITIES,
    streaming=False,
    web_search=False,
    structured=False,
    efforts=(),
    usage=True,
)
OPENAI_IMAGE_TOOL = replace(
    OPENAI_IMAGE,
    protocol="openai_responses_image",
    image_qualities=openai_images.EXTENDED_QUALITIES,
)


HOSTED_VIDEO = Capabilities(
    protocol="openai_hosted",
    inputs=("text",),
    outputs=("video",),
    video_ratios=("16:9", "9:16", "1:1"),
    video_durations=(3, 4, 5, 6, 8, 10, 12, 15, 20, 30),
    streaming=False,
    web_search=False,
    structured=False,
    efforts=(),
    usage=True,
)


@dataclass(frozen=True)
class Definition:
    id: str
    name: str
    url: str
    oauth: Literal["subscription", "device", "google", "pkce"] | None = None
    token_field: str = "max_tokens"
    local: bool = False
    models_path: str = "/models"

    def capabilities(self, row, *, provider=None):
        # Preserve unknown support for providers without capability metadata.
        caps = row.get("capabilities")
        flags = caps if isinstance(caps, dict) else {}
        modes = {
            "pcm_audio": self.id == "openrouter" and self.url == OPENROUTER_BASE,
            "inputs": modalities(row, "input"),
            "outputs": modalities(row, "output"),
        }
        # IDs come from the authenticated catalog. Never apply OpenAI's
        # endpoint translations to custom base URLs or other providers.
        if provider and provider.openai_api:
            name = row["id"]
            if openai_images.MODELS.fullmatch(name):
                if name.startswith(("gpt-image-2.5-", "gpt-image-2.6-")):
                    return replace(
                        OPENAI_IMAGE, image_qualities=openai_images.EXTENDED_QUALITIES
                    )
                return OPENAI_IMAGE
            astra = bool(re.fullmatch(r"gpt-6\.3-astra(?:-\d{4}-\d{2}-\d{2})?", name))
            shell = flags.get("hosted_shell", astra) is True
            # Chat Completions itself cannot return generated images.
            if modes["outputs"] and "image" in modes["outputs"]:
                modes["outputs"] = tuple(
                    m for m in modes["outputs"] if m != "image"
                ) or ("text",)
            if shell or astra:
                modes["inputs"] = modes["inputs"] or ("text", "image")
                modes["outputs"] = modes["outputs"] or ("text",)
            if astra and flags.get("image_generation") is not False:
                modes["image"] = OPENAI_IMAGE_TOOL
            if shell and provider.video_generation:
                modes["video"] = HOSTED_VIDEO
        params = row.get("supported_parameters")
        if self.id == "openrouter" and isinstance(params, list):
            return Capabilities(
                efforts=reasoning_levels(row),
                **modes,
                structured="structured_outputs" in params
                or "response_format" in params,
            )
        return Capabilities(
            efforts=reasoning_levels(row),
            **modes,
            streaming=flags.get("streaming"),
            web_search=flags.get("web_search"),
            structured=flags.get("structured_outputs"),
            usage=flags.get("usage_reporting"),
        )

    def supports_chat(self, row):
        # Filter explicit non-chat capabilities. Model IDs remain provider-owned.
        if row.get("type") in (
            "embedding",
            "transcription",
            "speech",
            "reranking",
            "realtime",
            "moderation",
            "extraction",
        ):
            return False
        if self.id == "mistral":
            return (row.get("capabilities") or {}).get("completion_chat") is not False
        if self.id == "openrouter":
            return all(
                "text" in (modalities(row, k) or ("text",)) for k in ("input", "output")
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
        OPENAI_BASE,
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
        OPENROUTER_BASE,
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

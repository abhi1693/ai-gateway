"""Resolve the request shapes exposed by model listings and OPTIONS."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, NamedTuple

from inference import policies, searxng
from inference.policies import LIMIT_FIELDS
from media import image_inputs
from protocols import claude_messages, codex_chat, grok_responses
from protocols.chat_protocol import FIELDS

from .capabilities import Capabilities, ImageProfile, Metadata

if TYPE_CHECKING:
    from config.settings import Alias, FeaturePolicy
    from identity.token_policy import Policy


@dataclass(frozen=True)
class RequestFields(ABC):
    caps: Capabilities
    image: ImageProfile

    @abstractmethod
    def select(self, params: set[str]) -> None:
        """Restrict request fields to this delivery path."""

    def parameters(self, codex: bool, alias: Alias | None) -> set[str]:
        caps = self.caps
        params = set(codex_chat.FIELDS if codex else FIELDS) - {
            "provider",
            "routing_task",
            "task_id",
        }
        params.update(
            ("output_file", "include_input", "store", "metadata", "context_management")
        )
        self._restrict_outputs(params)
        self.select(params)
        if caps.protocol == "messages":
            params -= claude_messages.UNSUPPORTED
        if not alias and (caps.protocol == "messages" or caps.chat_tools):
            params.update(claude_messages.TOOL_FIELDS)
        if caps.protocol == "responses":
            params -= grok_responses.UNSUPPORTED
        if not alias:
            params.difference_update(LIMIT_FIELDS)
            params.discard("validation_schema")
        else:
            params.update(LIMIT_FIELDS)
            if not (caps.video_only or caps.image_only):
                params.add("validation_schema")
            params.add("task_id")
        if alias and alias.decision:
            params.add("routing_task")
        return params

    def _restrict_outputs(self, params: set[str]) -> None:
        outputs = self.caps.outputs
        if outputs is None:
            return
        if "audio" not in outputs:
            params.discard("audio")
        if not set(outputs) & {"image", "audio", "video"}:
            params.discard("modalities")


class ChatFields(RequestFields):
    def select(self, params: set[str]) -> None:
        params.discard("video")
        if not (self.image.image_editing or self.image.image_references):
            params.discard("image")


class MediaFields(RequestFields):
    def select(self, params: set[str]) -> None:
        allowed = {"model", "messages", "modalities", "include_input"}
        if self.caps.image_only:
            allowed.add("image")
        params.intersection_update(allowed)
        if self.caps.media_min_tokens is not None:
            params.update(("max_tokens", "max_completion_tokens"))
        if self.caps.video_only and (
            self.caps.video_ratios or self.caps.video_durations
        ):
            params.add("video")


def _filter_features(
    params: set[str],
    flags: dict[str, bool],
    caps: Capabilities,
    facts: Metadata,
    codex: bool,
) -> list[str]:
    # A permitted field may still lack a provider declaration.
    unknown = []
    for flag, param, fact, advertised in (
        ("streaming", "stream", "streaming", caps.streaming),
        ("structured_output", "response_format", "structured_outputs", caps.structured),
        ("web_search", "web_search_options", "web_search", caps.web_search),
        (
            "reasoning_effort",
            "reasoning_effort",
            "reasoning",
            bool(caps.efforts) if caps.efforts is not None else None,
        ),
    ):
        if not flags[flag] or advertised is False or facts.get(fact) is False:
            params.discard(param)
        elif (
            param in params
            and advertised is None
            and facts.get(fact) is not True
            and not codex
        ):
            unknown.append(param)
    return unknown


def _search_engines(
    params: set[str],
    flags: dict[str, bool],
    caps: Capabilities,
    alias: Alias | None,
    codex: bool,
    search_provider: str | None,
) -> tuple[list[str], str | None]:
    engines = []
    forced: str | None = alias.search_provider if alias else None
    if search_provider is not None:
        if search_provider not in ("provider", "searxng") or (
            forced and forced != search_provider
        ):
            return [], search_provider
        forced = search_provider
    if (
        "web_search_options" in params
        and forced != "searxng"
        and (not alias or not alias.require_search or codex or caps.responses_search)
    ):
        engines.append("provider")
    if (
        flags["web_search"]
        and not (caps.video_only or caps.image_only or caps.search_only)
        and forced != "provider"
        and searxng.endpoint()
    ):
        engines.append("searxng")
    return engines, forced


def _allows_media(alias: Alias, caps: Capabilities) -> bool:
    return not (
        alias.evaluator
        or (alias.validate_output and alias.output_schema)
        or alias.checks
        or alias.reasoning_effort
        or (
            alias.max_output_tokens is not None
            and (
                caps.media_min_tokens is None
                or alias.max_output_tokens < caps.media_min_tokens
            )
        )
        or alias.max_cost_usd is not None
    )


def _allows_alias(
    alias: Alias, caps: Capabilities, params: set[str], codex: bool
) -> bool:
    if (caps.video_only or caps.image_only) and not _allows_media(alias, caps):
        return False
    if alias.max_output_tokens and codex:
        return False
    if (
        alias.require_search or alias.web_search == "enable"
    ) and "web_search_options" not in params:
        return False
    requires_format = alias.send_schema or (
        alias.structured_output == "require" and alias.output_schema is None
    )
    return not requires_format or "response_format" in params


class RequestProfile(NamedTuple):
    parameters: tuple[str, ...]
    engines: tuple[str, ...]
    custom_query: bool
    always_search: bool
    reasoning_efforts: tuple[str, ...] | None
    unconfirmed_features: tuple[str, ...]
    input_modalities: tuple[str, ...] | None
    output_modalities: tuple[str, ...] | None
    image_fields: tuple[tuple[str, str | bool | int | tuple[str, ...] | None], ...]
    video_ratios: tuple[str, ...]
    video_durations: tuple[int, ...]
    video_backend: str | None
    audio_formats: tuple[str, ...]
    speech_speed: tuple[float, float] | None = None
    speech_voices: tuple[str, ...] = ()


def _apply_search_options(
    params: set[str], unknown: list[str], engines: list[str]
) -> None:
    if "provider" not in engines and "web_search_options" in unknown:
        unknown.remove("web_search_options")
    if engines:
        params.add("web_search_options")
    else:
        params.discard("web_search_options")


def _advertised_efforts(
    caps: Capabilities, alias: Alias | None, params: set[str]
) -> tuple[str, ...] | None:
    if "reasoning_effort" not in params:
        return ()
    if not alias or alias.reasoning_effort is None or caps.efforts is None:
        return caps.efforts
    return tuple(e for e in caps.efforts if e == alias.reasoning_effort)


def _profile(
    flags: dict[str, bool],
    caps: Capabilities,
    facts: Metadata,
    *,
    codex: bool,
    alias: Alias | None,
    search_provider: str | None,
) -> RequestProfile | None:
    image = caps.image_profile(flags)
    fields = MediaFields if caps.image_only or caps.video_only else ChatFields
    params = fields(caps, image).parameters(codex, alias)
    unknown = _filter_features(params, flags, caps, facts, codex)
    engines, forced = _search_engines(
        params, flags, caps, alias, codex, search_provider
    )
    _apply_search_options(params, unknown, engines)
    if caps.search_only and not engines:
        return None
    if "stream" not in params:
        params.discard("stream_options")
    if alias and not _allows_alias(alias, caps, params, codex):
        return None
    efforts = _advertised_efforts(caps, alias, params)
    if alias and alias.reasoning_effort is not None and efforts == ():
        return None
    # Retain the whole image profile as one hashable unit. A union could
    # incorrectly offer a mask on the model that only accepts references.
    image_fields = tuple(
        (key, tuple(value) if isinstance(value, list) else value)
        for key, value in image
    )
    if image.image_min_inputs > image.image_max_inputs:
        return None
    return RequestProfile(
        tuple(sorted(params)),
        tuple(engines),
        bool(alias and alias.require_search_query),
        bool(alias and alias.web_search == "enable" and forced == "searxng"),
        efforts,
        tuple(sorted(unknown)),
        caps.inputs,
        caps.outputs,
        image_fields,
        caps.video_ratios,
        caps.video_durations,
        caps.protocol if caps.video_only else None,
        ("wav",) if caps.pcm_audio else ("wav", "mp3"),
    )


def _effective_flags(
    features: FeaturePolicy, model: str, alias: Alias | None
) -> dict[str, bool]:
    flags = features.effective(model)
    if alias:
        for feature in image_inputs.FEATURES:
            flags[feature] = flags[feature] and getattr(alias, feature)
        for feature, denied in (
            (
                "web_search",
                alias.web_search == "deny"
                or alias.max_web_operations == 0
                or alias.max_searches == 0,
            ),
            (
                "structured_output",
                alias.structured_output == "deny",
            ),
            ("streaming", not alias.streaming),
            ("reasoning_effort", not alias.allow_reasoning),
        ):
            if denied:
                flags[feature] = False
    return flags


def _without_image(caps: Capabilities, media: str | None) -> Capabilities | None:
    if media == "image" or caps.image_only:
        return None
    if not caps.outputs or "image" not in caps.outputs:
        return caps
    outputs = tuple(mode for mode in caps.outputs if mode != "image")
    return replace(caps, outputs=outputs) if outputs else None


def _select_variant(
    caps: Capabilities, alias: Alias | None, media: str | None, limit: int | None
) -> Capabilities | None:
    if policies.requires_text(alias):
        filtered = _without_image(caps, media)
        if filtered is None:
            return None
        caps = filtered
    if media:
        caps = caps.for_request({"modalities": [media]})
        if media not in (caps.outputs or ()):
            return None
        if (
            caps.media_min_tokens is not None
            and limit is not None
            and limit < caps.media_min_tokens
        ):
            return None
    return caps


def discover_profile(
    caps: Capabilities,
    features: FeaturePolicy,
    model: str,
    facts: Metadata,
    *,
    codex: bool,
    policy: Policy | None,
    alias: Alias | None,
    media: str | None = None,
    limit: int | None = None,
    search_provider: str | None = None,
) -> RequestProfile | None:
    """Apply connection and alias restrictions before advertising a variant."""
    selected = _select_variant(caps, alias, media, limit)
    if selected is None:
        return None
    caps = selected
    if caps.usage is False and (
        (policy and policy.budget)
        or (alias and (alias.max_tokens_per_call or alias.max_total_tokens))
    ):
        return None
    # A dedicated video variant can be available even on an image model.
    flags = _effective_flags(features, model, alias)
    if not flags["image_generation"] and "image" in (caps.outputs or ()):
        filtered = _without_image(caps, media)
        if filtered is None:
            return None
        caps = filtered
    if caps.image_only and not (flags["image_editing"] or flags["image_references"]):
        caps = replace(caps, inputs=("text",))
    return _profile(
        flags, caps, facts, codex=codex, alias=alias, search_provider=search_provider
    )

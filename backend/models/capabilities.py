"""Shared request capabilities and advertised model metadata."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, TypeGuard, get_args

from config.settings import Strict
from inference import searxng
from media import content_files, image_inputs
from pydantic import Field

ImageProtocol = Literal["openai_images", "openai_responses_image", "openrouter_images"]
VideoProtocol = Literal["video", "openai_hosted"]


# Only the upstream JSON payloads have provider-specific, open-ended fields.
type Metadata = Mapping[str, object]
type Request = Mapping[str, Any]
type Dimensions = Sequence[tuple[int, int]]


def is_image_protocol(value: str) -> TypeGuard[ImageProtocol]:
    return value in get_args(ImageProtocol)


def is_video_protocol(value: str) -> TypeGuard[VideoProtocol]:
    return value in get_args(VideoProtocol)


class ImageProfile(Strict):
    """Capabilities of one delivery path, before workspace permission checks."""

    image_backend: ImageProtocol | None
    image_output_formats: list[str] = Field(default_factory=list)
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


def reasoning_levels(row: Metadata) -> tuple[str, ...] | None:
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


def modalities(row: Metadata, kind: str) -> tuple[str, ...] | None:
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
            if not isinstance(values, list):
                continue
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
    protocol: (
        Literal[
            "chat",
            "responses",
            "messages",
            "embeddings",
            "speech",
            "transcription",
            "moderation",
            "rerank",
        ]
        | ImageProtocol
        | VideoProtocol
    ) = "chat"
    streaming: bool | None = None
    web_search: bool | None = None
    responses_search: bool = False
    search_only: bool = False
    chat_tools: bool = False
    automatic_stream_usage: bool = False
    forced_tools: bool | None = None
    structured: bool | None = None
    usage: bool | None = None

    rerank: bool = False
    moderation: tuple[str, ...] = ()
    transcription: bool = False
    translation: bool = False
    speech_speed: tuple[float, float] = (0.25, 4.0)
    speech_voices: tuple[str, ...] = ()
    speech_formats: tuple[str, ...] = ()
    speech_options: tuple[str, ...] = ()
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
    image_output_formats: tuple[str, ...] = ()
    embeddings: bool = False
    # Some chat models have dedicated media workflows under the same model ID.
    speech: Capabilities | None = None
    image: Capabilities | None = None
    video: Capabilities | None = None

    accepts_mask: bool = False
    media_min_tokens: int | None = None

    @property
    def video_only(self) -> bool:
        return is_video_protocol(self.protocol)

    @property
    def image_only(self) -> bool:
        return is_image_protocol(self.protocol)

    @property
    def image_inputs(self) -> bool:
        return "image" in (self.inputs or ()) and "image" in (self.outputs or ())

    def image_profile(self, flags: Mapping[str, bool]) -> ImageProfile:
        edit = self.image_inputs and flags["image_editing"]
        refs = self.image_inputs and flags["image_references"]
        mask = self.accepts_mask and edit and flags["image_mask"]
        return ImageProfile(
            image_backend=self.protocol if is_image_protocol(self.protocol) else None,
            image_output_formats=list(self.image_output_formats),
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

    @classmethod
    def transcriber(cls) -> Capabilities:
        return cls(
            protocol="transcription",
            transcription=True,
            usage=False,
            inputs=("audio",),
            outputs=("text",),
        )

    @classmethod
    def moderator(cls, inputs: tuple[str, ...]) -> Capabilities:
        return cls(
            protocol="moderation",
            moderation=inputs,
            inputs=inputs,
            outputs=("scores",),
            usage=False,
        )

    @classmethod
    def reranker(cls) -> Capabilities:
        return cls(
            protocol="rerank", rerank=True, inputs=("text",), outputs=("scores",)
        )

    def for_request(self, request: Request) -> Capabilities:
        if "_rerank" in request and self.rerank and self.protocol != "rerank":
            return self.reranker()
        if (
            "_moderation" in request
            and self.moderation
            and self.protocol != "moderation"
        ):
            return self.moderator(self.moderation)
        if (
            "_transcription" in request
            and self.protocol != "transcription"
            and self.transcription
        ):
            return self.transcriber()
        if self.speech and "_speech" in request:
            return self.speech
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

    def unsupported(
        self,
        request: Request,
        budget: int | None,
        *,
        max_tokens: int | None = None,
        dimensions: Dimensions = (),
    ) -> str | None:
        variant = self.for_request(request)
        if variant is not self:
            return variant.unsupported(
                request, budget, max_tokens=max_tokens, dimensions=dimensions
            )
        for operation in ("rerank", "moderation", "transcription"):
            if "_" + operation in request:
                return self._unsupported_operation(operation, request, budget)
            if self.protocol == operation:
                return operation + "_request_required"
        if "_speech" in request:
            return self._unsupported_speech(request, budget)
        if self.protocol == "speech":
            return "speech_request_required"
        return self._unsupported_generation(request, budget, max_tokens, dimensions)

    def _unsupported_operation(
        self, operation: str, request: Request, budget: int | None
    ) -> str | None:
        if self.protocol != operation:
            return "unsupported_" + operation
        if (
            operation == "moderation"
            and "image" not in self.moderation
            and any(isinstance(m["content"], list) for m in request["messages"])
        ):
            return "moderation_text_required"
        return "usage_reporting_unavailable" if budget else None

    def _unsupported_speech(self, request: Request, budget: int | None) -> str | None:
        if (
            self.protocol != "speech"
            or request["audio"]["format"] not in self.speech_formats
        ):
            return "unsupported_speech_format"
        if request["_speech"].keys() - set(self.speech_options):
            return "unsupported_speech_options"
        speed = request["_speech"].get("speed")
        if (
            speed is not None
            and not self.speech_speed[0] <= speed <= self.speech_speed[1]
        ):
            return "unsupported_speech_options"
        if budget and not self.usage:
            return "usage_reporting_unavailable"
        return None

    def _unsupported_generation(
        self,
        request: Request,
        budget: int | None,
        max_tokens: int | None,
        dimensions: Dimensions,
    ) -> str | None:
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
                min_tokens=self.media_min_tokens,
                max_tokens=max_tokens,
            )
        return (
            self._unsupported_modalities(request, inputs, outputs)
            or self._unsupported_video(request, outputs, budget, max_tokens)
            or self._unsupported_options(request, budget)
        )

    def _unsupported_modalities(
        self, request: Request, inputs: set[str], outputs: set[str]
    ) -> str | None:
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

    def _unsupported_options(self, request: Request, budget: int | None) -> str | None:
        choice = request.get("tool_choice")
        if self.forced_tools is False and (
            choice == "required" or isinstance(choice, dict)
        ):
            return "forced_tool_choice_not_supported"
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

    def _unsupported_image(
        self, request: Request, dimensions: Dimensions
    ) -> str | None:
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

    def _unsupported_image_options(self, options: Metadata) -> str | None:
        if (
            "output_format" in options
            and options["output_format"] not in self.image_output_formats
        ):
            return "unsupported_image_format"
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

    def _invalid_video_limit(self, request: Request, max_tokens: int | None) -> bool:
        minimum = self.media_min_tokens
        if minimum is None:
            return False
        if max_tokens is not None and max_tokens < minimum:
            return True
        return any(
            key in request and (type(request[key]) is not int or request[key] < minimum)
            for key in ("max_tokens", "max_completion_tokens")
        )

    def _supports_video_options(self, options: Metadata) -> bool:
        return (
            self.video_only
            and (
                "aspect_ratio" not in options
                or options["aspect_ratio"] in self.video_ratios
            )
            and (
                "duration" not in options or options["duration"] in self.video_durations
            )
        )

    def _unsupported_video(
        self,
        request: Request,
        outputs: set[str],
        budget: int | None,
        max_tokens: int | None,
    ) -> str | None:
        options = request.get("video")
        if options and not self._supports_video_options(options):
            return "unsupported_video_options"
        if not self.video_only:
            return None
        if "video" not in outputs:
            return "video_request_required"
        if self._invalid_video_limit(request, max_tokens):
            return "invalid_token_limit"
        messages = request.get("messages", [])
        allowed = {"messages", "model", "modalities", "stream", "video"}
        if self.media_min_tokens is not None:
            allowed.update(("max_tokens", "max_completion_tokens"))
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

    def _unsupported_search(self, request: Request) -> str | None:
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

"""Reviewed YAML profiles and bounded, non-executable public model facts."""

from collections.abc import Iterable
from datetime import date
from hashlib import sha256
from typing import Annotated, Literal, Self

from catalog_sync.model_facts import reference_id
from config.settings import Strict
from costs.rates import SELECTORS
from providers.profile import Description, Profile
from pydantic import Field, field_validator, model_validator

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_~][A-Za-z0-9_.~:/-]{0,255}$")]
Code = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_+./-]{0,63}$")]
Label = Annotated[str, Field(min_length=1, max_length=180)]
Limit = Annotated[int, Field(ge=1, le=10**10)]
Codes = Annotated[list[Code], Field(max_length=96)]
Channel = Literal["api", "subscription"]
Operation = Literal[
    "chat",
    "image",
    "video",
    "speech",
    "audio",
    "transcription",
    "realtime",
    "embedding",
    "reranking",
    "decision",
    "extraction",
    "moderation",
]


def stable_id(*parts: str) -> str:
    # Keep slashes, aliases, punctuation and case significant.
    return sha256("\0".join(parts).encode()).hexdigest()[:32]


def offering_id(provider: str, subscription: bool, model: str) -> str:
    return stable_id(
        provider,
        "subscription" if subscription else "api",
        reference_id(provider, model),
    )


class Profiles(Strict):
    schema_version: Literal[1] = Field(alias="schema")
    providers: dict[Code, Profile]


class Price(Strict):
    medium: Literal[
        "text", "image", "audio", "video", "web_search", "reasoning", "container"
    ] = "text"
    direction: Literal["input", "output", "cache_read", "cache_write", "request"]
    unit: Literal[
        "token",
        "character",
        "second",
        "minute",
        "hour",
        "image",
        "megapixel",
        "search",
        "request",
        "page",
    ] = "token"
    usd: float = Field(ge=0, le=10**9, allow_inf_nan=False)
    variable: bool = False
    starts: str | None = None
    ends: str | None = None
    min_context: int | None = Field(default=None, ge=0, le=10**10)
    max_context: Limit | None = None
    tier: Code | None = None
    resolution: Code | None = None
    quality: Code | None = None

    @property
    def conditional(self) -> bool:
        return any(getattr(self, key) is not None for key in SELECTORS)

    @model_validator(mode="after")
    def constraints(self) -> Self:
        for stamp in (self.starts, self.ends):
            if (
                stamp and date.fromisoformat(stamp).isoformat() != stamp
            ) or stamp == "":
                raise ValueError("Use an ISO date")
        if self.starts and self.ends and self.starts >= self.ends:
            raise ValueError("Rate ends before it starts")
        if (
            self.min_context is not None
            and self.max_context is not None
            and self.min_context > self.max_context
        ):
            raise ValueError("Invalid context range")
        return self

    def selector(self) -> tuple[object, ...]:
        return (
            self.medium,
            self.unit,
            self.direction,
            *(getattr(self, key) for key in SELECTORS),
        )


class Retirement(Strict):
    """A provider's notice applies to this listing only."""

    shutdown: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    source: str
    replacements: list[Identifier] = Field(default_factory=list, max_length=10)
    _source = field_validator("source")(Profile.public_link)

    @field_validator("shutdown")
    @classmethod
    def valid_day(cls, value: str) -> str:
        date.fromisoformat(value)
        return value


class Facts(Strict):
    name: Label
    description: Description
    family: Label | None = None
    tier: Code | None = None
    region: Code | None = None
    operation: Operation
    protocols: Codes = Field(min_length=1)
    inputs: Codes = Field(min_length=1)
    outputs: Codes = Field(min_length=1)
    context: Limit | None = None
    input_limit: Limit | None = None
    output_limit: Limit | None = None
    dimensions: Limit | None = None
    max_images: Limit | None = None
    durations: list[Limit] | None = Field(None, min_length=1, max_length=128)
    ratios: (
        list[Annotated[str, Field(pattern=r"^[1-9][0-9]{0,3}:[1-9][0-9]{0,3}$")]] | None
    ) = Field(None, min_length=1, max_length=128)
    reasoning: bool | None = None
    efforts: Codes | None = None
    structured: bool | None = None
    batch: bool | None = None
    edits: bool | None = None
    mask: bool | None = None
    references: bool | None = None
    open_weights: bool | None = None
    released: str | None = Field(None, pattern=r"^\d{4}-\d{2}(-\d{2})?$")
    notes: Description | None = None
    knowledge: str | None = Field(None, pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$")
    status: Code | None = None
    retirement: Retirement | None = None
    prices: list[Price] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def check(self) -> Self:
        if not self.name.isprintable() or "\x00" in self.description:
            raise ValueError("Invalid model text")
        for stamp in (self.released, self.knowledge):
            if stamp:
                date.fromisoformat(stamp + "-01" * (2 - stamp.count("-")))
        self._check_capabilities()
        if len({v.selector() for v in self.prices}) != len(self.prices):
            raise ValueError("Duplicate unit price")
        self._check_operation()
        return self

    def _check_capabilities(self) -> None:
        for values in (
            self.inputs,
            self.outputs,
            self.protocols,
            self.efforts,
            self.durations,
            self.ratios,
        ):
            if values and len(set(values)) != len(values):
                raise ValueError("Duplicate capability value")
        if not set(kinds(self.inputs)) <= {"text", "image", "audio", "video", "file"}:
            raise ValueError("Unknown input modality")
        if not set(kinds(self.outputs)) <= {
            "text",
            "image",
            "audio",
            "video",
            "file",
            "decision",
            "embedding",
            "scores",
        }:
            raise ValueError("Unknown output modality")
        if self.max_images and "image" not in kinds(self.inputs):
            raise ValueError("Image limit requires image input")
        if self.durations and self.operation not in {"video", "audio"}:
            raise ValueError("Duration requires video or audio generation")
        if self.ratios and self.operation not in {"video", "image"}:
            raise ValueError("Aspect ratios require video or image generation")
        if self.efforts and self.reasoning is False:
            raise ValueError("Reasoning efforts require reasoning")

    def _check_operation(self) -> None:
        expected = {
            "chat": "text",
            "decision": "decision",
            "image": "image",
            "video": "video",
            "speech": "audio",
            "transcription": "text",
            "embedding": "embedding",
            "audio": "audio",
            "extraction": "text",
            "moderation": "scores",
            "reranking": "scores",
        }
        if self.operation in expected and expected[self.operation] not in kinds(
            self.outputs
        ):
            raise ValueError("Output format does not match operation")
        if self.dimensions is not None and self.operation != "embedding":
            raise ValueError("Vector dimensions require embeddings")
        if self.operation == "embedding" and self.output_limit is not None:
            raise ValueError("Embedding size is measured in dimensions")
        if self.operation == "transcription" and "audio" not in kinds(self.inputs):
            raise ValueError("Transcription requires audio input")
        if (self.mask or self.references) and not self.edits:
            raise ValueError("Editing required")
        if self.edits and (
            self.operation != "image" or "image" not in kinds(self.inputs)
        ):
            raise ValueError("Image operation required")


class Offering(Strict):
    defines_model: bool = Field(default=True, exclude=True)
    provider: Code
    channel: Channel
    upstream_id: Identifier
    canonical_id: Identifier
    source: str
    reviewed: str
    _source = field_validator("source")(Profile.public_link)
    facts: Facts

    @property
    def id(self) -> str:
        return offering_id(
            self.provider, self.channel == "subscription", self.upstream_id
        )

    @property
    def model_id(self) -> str:
        return stable_id("release", self.canonical_id)


def kinds(modes: Iterable[str]) -> list[str]:
    return sorted(
        {"file" if s.startswith("application/") else s.split("/")[0] for s in modes}
    )

import re
from dataclasses import dataclass, replace
from typing import Literal

import openai_images
from settings import OPENAI_BASE

from .base import Definition
from .capabilities import Capabilities

HOSTED_MIN_TOKENS = 16

OPENAI_IMAGE = Capabilities(
    accepts_mask=True,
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
    media_min_tokens=HOSTED_MIN_TOKENS,
    image_qualities=openai_images.EXTENDED_QUALITIES,
)


HOSTED_VIDEO = Capabilities(
    protocol="openai_hosted",
    media_min_tokens=HOSTED_MIN_TOKENS,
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
class OpenAI(Definition):
    id: str = "openai"
    name: str = "OpenAI"
    url: str = OPENAI_BASE
    oauth: Literal["subscription"] = "subscription"
    oauth_description = "Use your ChatGPT subscription"
    token_field: str = "max_completion_tokens"

    subscription_protocol = "codex"

    def supports_operation(self, channel, model, operation, protocols):
        if channel != "subscription" and operation == "image":
            return (
                "images" in protocols
                and openai_images.MODELS.fullmatch(model) is not None
            )
        return super().supports_operation(channel, model, operation, protocols)

    def capabilities(self, row, *, provider=None):
        caps = super().capabilities(row, provider=provider)
        # Only official API connections can use hosted media endpoints.
        if not provider or not provider.openai_api:
            return caps
        name = row["id"]
        if openai_images.MODELS.fullmatch(name):
            if name.startswith(("gpt-image-2.5-", "gpt-image-2.6-")):
                return replace(
                    OPENAI_IMAGE, image_qualities=openai_images.EXTENDED_QUALITIES
                )
            return OPENAI_IMAGE
        flags = row.get("capabilities")
        if not isinstance(flags, dict):
            flags = {}
        astra = bool(re.fullmatch(r"gpt-6\.3-astra(?:-\d{4}-\d{2}-\d{2})?", name))
        shell = flags.get("hosted_shell", astra) is True
        inputs, outputs = caps.inputs, caps.outputs
        # Chat Completions itself cannot return generated images.
        if outputs and "image" in outputs:
            outputs = tuple(m for m in outputs if m != "image") or ("text",)
        if shell or astra:
            inputs = inputs or ("text", "image")
            outputs = outputs or ("text",)
        return replace(
            caps,
            inputs=inputs,
            outputs=outputs,
            image=OPENAI_IMAGE_TOOL
            if astra and flags.get("image_generation") is not False
            else None,
            video=HOSTED_VIDEO if shell and provider.video_generation else None,
        )

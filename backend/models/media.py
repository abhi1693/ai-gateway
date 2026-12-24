"""Delivery paths advertised by a model before workspace authorization."""

from typing import Literal

from config.settings import FEATURE_DEFAULTS, Strict

from .capabilities import (
    Capabilities,
    ImageProfile,
    is_image_protocol,
    is_video_protocol,
)


class MediaWorkflow(Strict):
    operation: Literal["image", "video"]
    method: Literal[
        "codex",
        "openai_images",
        "openai_responses_image",
        "openai_hosted",
        "openrouter_images",
        "video",
    ]
    image: ImageProfile | None = None
    ratios: list[str] | None = None
    durations: list[int] | None = None


def media_workflows(caps: Capabilities) -> list[MediaWorkflow]:
    paths = []
    image = caps if caps.image_only else caps.image
    if image and is_image_protocol(image.protocol):
        paths.append(
            MediaWorkflow(
                operation="image",
                method=image.protocol,
                image=image.image_profile(FEATURE_DEFAULTS.model_dump()),
            )
        )
    if (video := caps.video) and is_video_protocol(video.protocol):
        paths.append(
            MediaWorkflow(
                operation="video",
                method=video.protocol,
                ratios=list(video.video_ratios),
                durations=list(video.video_durations),
            )
        )
    return paths

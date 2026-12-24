import re
from dataclasses import replace
from typing import ClassVar

from media import openai_images

from .base import Model
from .capabilities import Capabilities, Metadata

HOSTED_MIN_TOKENS = 16

OPENAI_IMAGE = Capabilities(
    accepts_mask=True,
    protocol="openai_images",
    inputs=("text", "image"),
    outputs=("image",),
    image_output_formats=("png", "jpeg", "webp"),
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


class GPTImage(Model):
    pattern = re.compile(
        r"gpt-image-2(?:\.[56]-(?:flare|sunburst))?(?:-\d{4}-\d{2}-\d{2})?"
    )
    protocols: ClassVar[dict[str, str]] = {**Model.protocols, "image": "images"}

    def capabilities(
        self, row: Metadata, *, video_enabled: bool = False
    ) -> Capabilities:
        if self.id.startswith(("gpt-image-2.5-", "gpt-image-2.6-")):
            return replace(
                OPENAI_IMAGE,
                image_qualities=openai_images.EXTENDED_QUALITIES,
                image_output_formats=(
                    (*OPENAI_IMAGE.image_output_formats, "gif", "svg")
                    if self.id.startswith("gpt-image-2.6-")
                    else OPENAI_IMAGE.image_output_formats
                ),
            )
        return OPENAI_IMAGE

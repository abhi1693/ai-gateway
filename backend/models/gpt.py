import re
from dataclasses import replace
from datetime import date

from .base import Model
from .capabilities import Capabilities, Metadata
from .gpt_image import HOSTED_MIN_TOKENS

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


# The models endpoint does not always publish tool capabilities. Restrict
# fallback detection to known chat families on the official endpoint.
SEARCH_FAMILIES = (
    re.compile(r"gpt-6(?:\.\d+)?-(?:astra|sol|terra|luna)"),
    re.compile(r"gpt-5(?:\.\d+)?(?:-mini|-luna)?"),
    re.compile(r"gpt-4\.1(?:-mini)?"),
    re.compile(r"gpt-4o(?:-mini)?"),
)
SEARCH_DATE = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def _supports_search_fallback(model_id: str) -> bool:
    dated = SEARCH_DATE.search(model_id)
    if dated:
        try:
            date.fromisoformat(dated.group()[1:])
        except ValueError:
            return False
        model_id = model_id[: dated.start()]
    return any(family.fullmatch(model_id) for family in SEARCH_FAMILIES)


class GPT(Model):
    hosted_shell = False
    image_tool: Capabilities | None = None

    def capabilities(
        self, row: Metadata, *, video_enabled: bool = False
    ) -> Capabilities:
        caps = super().capabilities(row)
        flags = row.get("capabilities")
        if not isinstance(flags, dict):
            flags = {}
        shell = flags.get("hosted_shell", self.hosted_shell) is True
        inputs, outputs = caps.inputs, caps.outputs
        # Chat completions cannot return generated images directly.
        if outputs and "image" in outputs:
            outputs = tuple(m for m in outputs if m != "image") or ("text",)
        if shell or self.image_tool:
            inputs = inputs or ("text", "image")
            outputs = outputs or ("text",)
        return replace(
            caps,
            inputs=inputs,
            outputs=outputs,
            image=(
                self.image_tool if flags.get("image_generation") is not False else None
            ),
            video=HOSTED_VIDEO if shell and video_enabled else None,
        )

    def request_capabilities(self, caps: Capabilities) -> Capabilities:
        if caps.video_only or caps.image_only:
            return caps
        native = (
            caps.web_search
            if caps.web_search is not None
            else _supports_search_fallback(self.id)
        )
        return replace(caps, responses_search=native, web_search=native)

"""OpenAI GPT-5.5 Pro uses Responses even for ordinary text requests."""

import re
from dataclasses import replace

from .capabilities import Capabilities, Metadata
from .responses import ResponsesModel


class GPT55Pro(ResponsesModel):
    pattern = re.compile(r"gpt-5\.5-pro(?:-\d{4}-\d{2}-\d{2})?")

    def capabilities(
        self, row: Metadata, *, video_enabled: bool = False
    ) -> Capabilities:
        return replace(
            super().capabilities(row),
            streaming=False,
            efforts=("medium", "high", "xhigh"),
            structured=True,
            web_search=True,
            responses_search=True,
            usage=True,
        )

    def request_capabilities(self, caps: Capabilities) -> Capabilities:
        return caps if caps.protocol == "responses" else self.capabilities({})

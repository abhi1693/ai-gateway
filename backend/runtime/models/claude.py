"""Native Messages capabilities for Anthropic Claude models."""

import re
from typing import ClassVar

from .base import Model
from .capabilities import Capabilities, Metadata
from .facts import common_facts

# https://platform.claude.com/docs/en/agents-and-tools/tool-use/implement-tool-use
_NO_FORCED_TOOLS = re.compile(
    r"claude-(?:(?:fable|mythos)-5-[12]|(?:opus|sonnet)-5-[56])(?:-\d{8})?"
)


class Claude(Model):
    protocols: ClassVar[dict[str, str]] = {"chat": "messages"}

    def request_capabilities(self, caps: Capabilities) -> Capabilities:
        return caps if caps.protocol == "messages" else self.capabilities({})

    def capabilities(
        self, row: Metadata, *, video_enabled: bool = False
    ) -> Capabilities:
        flags = row.get("capabilities")
        if not isinstance(flags, dict):
            flags = {}
        image = flags.get("image_input") or {}
        thinking = (flags.get("thinking") or {}).get("types") or {}
        effort = flags.get("effort") or {}
        levels: tuple[str, ...] = ()
        if (thinking.get("adaptive") or {}).get("supported") and effort.get(
            "supported"
        ):
            levels = tuple(
                k
                for k in ("low", "medium", "high", "xhigh", "max")
                if (effort.get(k) or {}).get("supported") is True
            )
        if (thinking.get("disabled") or {}).get("supported") is True:
            levels = ("none", *levels)
        return Capabilities(
            protocol="messages",
            forced_tools=not _NO_FORCED_TOOLS.fullmatch(self.id),
            inputs=("text",) if image.get("supported") is False else ("text", "image"),
            outputs=("text",),
            efforts=levels,
            structured=(flags.get("structured_outputs") or {}).get("supported"),
            streaming=True,
            usage=True,
            web_search=False,
        )

    def model_facts(self, row: Metadata) -> dict[str, object]:
        caps = self.capabilities(row)
        info = common_facts(
            {
                "context_length": row.get("max_input_tokens"),
                "max_output_tokens": row.get("max_tokens"),
                "input_modalities": list(caps.inputs or ()),
                "output_modalities": list(caps.outputs or ()),
                "capabilities": {
                    "streaming": True,
                    "web_search": False,
                    "structured_outputs": caps.structured,
                },
            }
        )
        if caps.efforts:
            info.update(
                reasoning=any(level != "none" for level in caps.efforts),
                reasoning_efforts=list(caps.efforts),
            )
        return info

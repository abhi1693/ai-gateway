"""Expose only the Claude features available through Chat Completions."""

from typing import ClassVar

from .base import Model
from .capabilities import Capabilities
from .facts import common_facts


class Claude(Model):
    protocols: ClassVar = {"chat": "chat-completions"}

    def capabilities(self, row, *, video_enabled=False):
        flags = row.get("capabilities") or {}
        image = flags.get("image_input") or {}
        return Capabilities(
            inputs=("text",) if image.get("supported") is False else ("text", "image"),
            outputs=("text",),
            efforts=(),  # The compatibility endpoint ignores reasoning_effort.
            streaming=True,
            usage=True,
            web_search=False,
        )

    def model_facts(self, row):
        caps = self.capabilities(row)
        return common_facts(
            {
                "context_length": row.get("max_input_tokens"),
                "max_output_tokens": row.get("max_tokens"),
                "input_modalities": list(caps.inputs),
                "output_modalities": list(caps.outputs),
                "capabilities": {"streaming": True, "web_search": False},
            }
        )

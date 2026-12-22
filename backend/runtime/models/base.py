"""Behavior inherited by standard chat-completions models."""

from dataclasses import dataclass
from re import Pattern
from typing import ClassVar

from .capabilities import Capabilities, modalities, reasoning_levels
from .facts import common_facts
from .media import media_workflows


@dataclass(frozen=True, slots=True)
class Model:
    """An exact upstream ID scoped to its provider and access channel."""

    id: str
    protocols: ClassVar[dict[str, str]] = {
        "chat": "chat-completions",
        "audio": "chat-completions",
    }

    pattern: ClassVar[Pattern[str] | None] = None

    @classmethod
    def matches(cls, name):
        return cls.pattern is not None and cls.pattern.fullmatch(name) is not None

    def supports_operation(self, operation, protocols):
        required = self.protocols.get(operation)
        return required is not None and required in protocols

    def request_capabilities(self, caps):
        """Apply family defaults to the account's discovered capabilities."""
        return caps

    def media_paths(self, facts):
        return media_workflows(self.capabilities({}, video_enabled=True))

    def inventory_modes(self, info, inputs, outputs):
        caps = self.capabilities({})
        if inputs is None and caps.inputs is not None:
            inputs = list(caps.inputs)
        if outputs is None and caps.outputs is not None:
            outputs = list(caps.outputs)
        return inputs, outputs

    def model_facts(self, row):
        return common_facts(row)

    def capabilities(self, row, *, video_enabled=False):
        # Preserve unknown support for providers without capability metadata.
        caps = row.get("capabilities")
        flags = caps if isinstance(caps, dict) else {}
        return Capabilities(
            inputs=modalities(row, "input"),
            outputs=modalities(row, "output"),
            efforts=reasoning_levels(row),
            streaming=flags.get("streaming"),
            web_search=flags.get("web_search"),
            structured=flags.get("structured_outputs"),
            usage=flags.get("usage_reporting"),
        )

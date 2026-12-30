"""Text chat profiles keyed by the exact model IDs served by Cerebras."""

from dataclasses import dataclass
from typing import ClassVar

from .base import Model
from .capabilities import Capabilities, Dimensions, Metadata, Request


def _valid_tools(request: Request) -> bool:
    names: set[str] = set()
    for tool in request["tools"]:
        match tool:
            case {"type": "function", "function": {"name": str(name)}} if (
                name and name not in names
            ):
                names.add(name)
            case _:
                return False
    if not isinstance(request.get("parallel_tool_calls", True), bool):
        return False
    match request.get("tool_choice", "auto"):
        case "auto" | "none" | "required":
            return True
        case {"type": "function", "function": {"name": str(selected)}}:
            return selected in names
        case _:
            return False


@dataclass(frozen=True)
class CerebrasChat(Capabilities):
    output_limit: int | None = None

    def _unsupported_options(self, request: Request, budget: int | None) -> str | None:
        for field, lower, upper in (
            ("top_p", 0, 1),
            ("temperature", 0, 2),
            ("frequency_penalty", -2, 2),
            ("presence_penalty", -2, 2),
        ):
            if field in request and not lower <= request[field] <= upper:
                return "invalid_sampling_parameter"
        if isinstance(stop := request.get("stop"), list) and len(stop) > 4:
            return "invalid_stop"
        if "tools" in request and (
            not self.chat_tools
            or "response_format" in request
            or not _valid_tools(request)
        ):
            return "unsupported_tools"
        return super()._unsupported_options(request, budget)

    def _unsupported_generation(
        self,
        request: Request,
        budget: int | None,
        max_tokens: int | None,
        dimensions: Dimensions,
    ) -> str | None:
        # Account discovery does not disclose the customer's subscription tier.
        # Reject requests exceeding even the paid limit for reviewed models.
        limit = request.get(
            "max_tokens", request.get("max_completion_tokens", max_tokens)
        )
        if self.output_limit and limit and limit > self.output_limit:
            return "unsupported_token_limit"
        return super()._unsupported_generation(request, budget, max_tokens, dimensions)


class CerebrasModel(Model):
    protocols: ClassVar[dict[str, str]] = {"chat": "chat-completions"}

    def capabilities(
        self, row: Metadata, *, video_enabled: bool = False
    ) -> Capabilities:
        profiles = {
            "gpt-oss-120b": ("low", "medium", "high"),
            "qwen-3.8-27b": ("none", "low", "medium", "high"),
        }
        reviewed = self.id in profiles
        return CerebrasChat(
            inputs=("text",),
            outputs=("text",),
            streaming=True,
            web_search=False,
            efforts=profiles.get(self.id, ()),
            structured=reviewed,
            chat_tools=reviewed,
            output_limit=40960 if reviewed else None,
            usage=True,
            automatic_stream_usage=True,
        )

    def request_capabilities(self, caps: Capabilities) -> Capabilities:
        return caps if isinstance(caps, CerebrasChat) else self.capabilities({})

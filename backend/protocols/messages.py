from __future__ import annotations

import json

from providers.anthropic import Anthropic

from .base import COMMON, Payload, RequestAdapter, text


class Messages(RequestAdapter):
    name = "messages"
    fields = COMMON | {
        "max_tokens",
        "messages",
        "system",
        "thinking",
        "output_config",
        "stop_sequences",
    }
    count_path = "messages/count_tokens"
    count_fields = fields - {"max_tokens", "stop_sequences", "metadata", "stream"}
    input_key = "messages"
    instruction_key = "system"

    def generation(self, limit: int) -> Payload:
        return {"max_tokens": limit}

    def tool(self, tool: Payload) -> Payload:
        if (
            tool.get("type", "custom") != "custom"
            or "input_schema" not in tool
            or "cache_control" in tool
        ):
            raise ValueError
        return tool

    def options(
        self, body: Payload, view: Payload, version: str | None, count_only: bool
    ) -> tuple[Payload, str | None]:
        if version not in (
            None,
            "2023-06-01",
            Anthropic.catalog_headers["anthropic-version"],
        ):
            raise ValueError
        if not count_only:
            view["max_tokens"] = body["max_tokens"]
        if "tool_choice" in body:
            choice = body["tool_choice"]["type"]
            view["tool_choice"] = "required" if choice in ("any", "tool") else choice
        options = body.get("output_config", {})
        if "thinking" in body and body["thinking"]["type"] not in (
            "adaptive",
            "disabled",
            "enabled",
        ):
            raise ValueError
        if "stop_sequences" in body:
            view["stop"] = body["stop_sequences"]
        return options, options.get("effort")

    def part(self, block: Payload) -> Payload:
        kind = block["type"]
        if kind == "image":
            source = block["source"]
            if (
                source["type"] != "base64"
                or set(source) != {"type", "media_type", "data"}
                or set(block) != {"type", "source"}
            ):
                raise ValueError
            image = {"url": f"data:{source['media_type']};base64,{source['data']}"}
            return {"type": "image_url", "image_url": image}
        if kind in (
            "tool_use",
            "tool_result",
            "thinking",
            "redacted_thinking",
        ):
            if "cache_control" in block:
                raise ValueError
            if kind == "tool_result" and not isinstance(block.get("content", ""), str):
                text(block["content"], ("text",))
            value = json.dumps(block, ensure_ascii=False)
        else:
            value = text([block], ("text",))
        return {"type": "text", "text": value}

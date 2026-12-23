"""Native SDK payloads with a separate view for gateway policy and pricing."""

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from conversations import Conversation

from contracts import unique_object
from providers.anthropic import Anthropic
from providers.registry import definition

Protocol = Literal["messages", "responses"]
COMMON = {"model", "stream", "tools", "tool_choice", "metadata"}
FIELDS = {
    "messages": COMMON
    | {
        "max_tokens",
        "messages",
        "system",
        "thinking",
        "output_config",
        "stop_sequences",
    },
    "responses": COMMON
    | {
        "input",
        "instructions",
        "max_output_tokens",
        "reasoning",
        "text",
        "temperature",
        "top_p",
        "store",
        "parallel_tool_calls",
    },
}


COUNT_PATHS = {
    "messages": "messages/count_tokens",
    "responses": "responses/input_tokens",
}
COUNT_FIELDS = {
    "messages": FIELDS["messages"]
    - {"max_tokens", "stop_sequences", "metadata", "stream"},
    "responses": (
        FIELDS["responses"]
        - {"max_output_tokens", "temperature", "top_p", "store", "metadata", "stream"}
    )
    | {"truncation", "personality"},
}


def native_protocol(provider) -> Protocol | None:
    service = definition(provider.base_url, provider.provider_id)
    if provider.oauth in (None, "openrouter") and (
        service.responses_api
        or service.id == "custom"
        or service.id.startswith("custom-")
    ):
        return "responses"
    if provider.anthropic_api:
        return "messages"
    return None


def supports_count(provider):
    return provider.openai_api or provider.anthropic_api


@dataclass(frozen=True, slots=True, repr=False)
class Native:
    protocol: Protocol
    body: dict
    version: str | None
    count_only: bool = False
    conversation: "Conversation | None" = None
    previous_id: str | None = None

    @property
    def path(self):
        return COUNT_PATHS[self.protocol] if self.count_only else self.protocol

    def matches(self, provider):
        return self.protocol == native_protocol(provider) and (
            not self.count_only or supports_count(provider)
        )

    def outbound(self, model, limit):
        if self.count_only:
            return {**self.body, "model": model}
        if self.protocol == "messages":
            return {**self.body, "model": model, "max_tokens": limit}
        return {**self.body, "model": model, "max_output_tokens": limit, "store": False}


def _text(value, types):
    if isinstance(value, str):
        return value
    if not isinstance(value, list) or not value:
        raise ValueError
    parts = []
    for block in value:
        if block["type"] not in types or block.keys() - {
            "type",
            "text",
            "annotations",
            "logprobs",
        }:
            raise ValueError
        parts.append(block["text"])
    return "\n".join(parts)


def _image_part(part, claude):
    """Use the same inline image checks as Chat Completions."""
    if claude:
        source = part["source"]
        if (
            source["type"] != "base64"
            or set(source) != {"type", "media_type", "data"}
            or set(part) != {"type", "source"}
        ):
            raise ValueError
        image = {"url": f"data:{source['media_type']};base64,{source['data']}"}
    else:
        if part.keys() - {"type", "image_url", "detail"}:
            raise ValueError
        image = {"url": part["image_url"], "detail": part.get("detail", "auto")}
    return {"type": "image_url", "image_url": image}


def _content(content, claude):
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or not content:
        raise ValueError
    parts = []
    for block in content:
        kind = block["type"]
        if kind == ("image" if claude else "input_image"):
            parts.append(_image_part(block, claude))
            continue
        if claude and kind in (
            "tool_use",
            "tool_result",
            "thinking",
            "redacted_thinking",
        ):
            if "cache_control" in block:
                raise ValueError
            if kind == "tool_result" and not isinstance(block.get("content", ""), str):
                _text(block["content"], ("text",))
            value = json.dumps(block, ensure_ascii=False)
        else:
            value = _text(
                [block], ("text",) if claude else ("input_text", "output_text")
            )
        parts.append({"type": "text", "text": value})
    if all(p["type"] == "text" for p in parts):
        return "\n".join(p["text"] for p in parts)
    return parts


def _messages(body, claude):
    instructions = body.get("system" if claude else "instructions")
    if instructions is not None:
        yield {"role": "system", "content": _text(instructions, ("text",))}
    source = body["messages" if claude else "input"]
    if not claude and isinstance(source, str):
        yield {"role": "user", "content": source}
        return
    if not isinstance(source, list) or not source:
        raise ValueError
    for msg in source:
        kind = msg.get("type", "message")
        if not claude and kind in ("function_call", "function_call_output"):
            if not isinstance(
                msg.get("arguments" if kind == "function_call" else "output"), str
            ):
                raise ValueError
            yield {
                "role": "assistant" if kind == "function_call" else "user",
                "content": json.dumps(msg),
            }
            continue
        if kind != "message" or msg.keys() - {
            "type",
            "role",
            "content",
            "status",
            "phase",
        }:
            raise ValueError
        yield {"role": msg["role"], "content": _content(msg["content"], claude)}


def _options(body, claude, view):
    if "tools" in body:
        tools = body["tools"]
        if not isinstance(tools, list) or any(
            (
                t.get("type", "custom") != "custom"
                or "input_schema" not in t
                or "cache_control" in t
            )
            if claude
            else t.get("type") != "function"
            for t in tools
        ):
            raise ValueError
        if tools:
            view["tools"] = tools
    if "tool_choice" in body:
        choice = body["tool_choice"]
        if claude:
            choice = choice["type"]
            if choice in ("any", "tool"):
                choice = "required"
        view["tool_choice"] = choice
    if claude:
        options = body.get("output_config", {})
        if "thinking" in body and body["thinking"]["type"] not in (
            "adaptive",
            "disabled",
            "enabled",
        ):
            raise ValueError
        if "stop_sequences" in body:
            view["stop"] = body["stop_sequences"]
    else:
        if not isinstance(body.get("store", False), bool):
            raise ValueError
        options = body.get("text", {})
        for name in ("temperature", "top_p"):
            if name in body:
                view[name] = body[name]
    effort = (options if claude else body.get("reasoning", {})).get("effort")
    if effort is not None:
        view["reasoning_effort"] = effort
    if "format" in options:
        fmt = options["format"]
        view["response_format"] = (
            {"type": "json_schema", "json_schema": fmt}
            if fmt["type"] == "json_schema"
            else fmt
        )


def parse(raw, path, version, *, conversation=None, previous_id=None):
    protocol = path.split("/", 1)[0]
    count_only = path != protocol
    if count_only and path != COUNT_PATHS[protocol]:
        raise ValueError
    allowed = COUNT_FIELDS if count_only else FIELDS
    body = (
        raw
        if isinstance(raw, dict)
        else json.loads(raw, object_pairs_hook=unique_object)
    )
    if not isinstance(body, dict) or body.keys() - allowed[protocol]:
        raise ValueError
    claude = protocol == "messages"
    if claude and version not in (
        None,
        "2023-06-01",
        Anthropic.catalog_headers["anthropic-version"],
    ):
        raise ValueError
    view = {"model": body["model"], "messages": list(_messages(body, claude))}
    if "stream" in body:
        view["stream"] = body["stream"]
    if not count_only and (claude or "max_output_tokens" in body):
        view["max_tokens"] = body["max_tokens" if claude else "max_output_tokens"]
    _options(body, claude, view)
    return Native(protocol, body, version, count_only, conversation, previous_id), view

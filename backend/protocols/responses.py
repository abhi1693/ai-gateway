"""Normalize Responses input for gateway policy and provider adapters."""

from __future__ import annotations

import re
from collections.abc import Iterator

from fastapi import HTTPException

from .base import COMMON, Payload, RequestAdapter, nested_option, text


def allowed_functions(choice: Payload) -> set[str]:
    """Resolve a Responses function subset without modifying the native request."""
    tools = choice["tools"]
    if (
        set(choice) != {"type", "mode", "tools"}
        or choice["mode"] not in ("auto", "required")
        or not isinstance(tools, list)
        or not tools
    ):
        raise ValueError
    names = set()
    for tool in tools:
        if (
            not isinstance(tool, dict)
            or set(tool) != {"type", "name"}
            or tool["type"] != "function"
            or not isinstance(tool["name"], str)
            or tool["name"] in names
        ):
            raise ValueError
        names.add(tool["name"])
    return names


def select_tools(body: Payload, view: Payload) -> None:
    choice = body.get("tool_choice", "auto")
    names = {tool["name"] for tool in body.get("tools", [])}
    if len(names) != len(body.get("tools", [])):
        raise ValueError
    if not isinstance(choice, dict):
        if choice not in ("auto", "none", "required") or (
            choice == "required" and not names
        ):
            raise ValueError
        if not names:
            view.pop("tool_choice", None)
        return
    if choice.get("type") == "function":
        if set(choice) != {"type", "name"} or choice["name"] not in names:
            raise ValueError
        view["tool_choice"] = nested_option(choice)
        return
    if choice.get("type") != "allowed_tools":
        raise ValueError
    allowed = allowed_functions(choice)
    if not allowed <= names:
        raise ValueError
    view["tools"] = [t for t in view["tools"] if t["function"]["name"] in allowed]
    view["tool_choice"] = choice["mode"]


def text_options(options: object) -> Payload:
    if not isinstance(options, dict):
        raise TypeError
    if "format" not in options:
        return options
    fmt = options["format"]
    if not isinstance(fmt, dict) or fmt.get("type") not in (
        "text",
        "json_schema",
        "json_object",
    ):
        raise HTTPException(400, "invalid_response_format")
    if fmt["type"] == "json_schema" and (
        not isinstance(fmt.get("schema"), dict)
        or not isinstance(fmt.get("name"), str)
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", fmt["name"])
        or (fmt.get("strict") is not None and type(fmt["strict"]) is not bool)
        or ("description" in fmt and not isinstance(fmt["description"], str))
    ):
        raise HTTPException(400, "invalid_response_format")
    return options


class Responses(RequestAdapter):
    name = "responses"
    fields = COMMON | {
        "input",
        "instructions",
        "max_output_tokens",
        "reasoning",
        "text",
        "temperature",
        "top_p",
        "store",
        "parallel_tool_calls",
    }
    count_path = "responses/input_tokens"
    count_fields = (
        fields
        - {"max_output_tokens", "temperature", "top_p", "store", "metadata", "stream"}
    ) | {"truncation", "personality"}
    input_key = "input"
    accepts_string = True
    instruction_key = "instructions"

    @staticmethod
    def apply_options(body: Payload, data: Payload) -> None:
        """Overlay policy-selected chat controls without losing native options."""
        if effort := data.get("reasoning_effort"):
            body["reasoning"] = {**body.get("reasoning", {}), "effort": effort}
        if "response_format" in data and "format" not in body.get("text", {}):
            fmt = data["response_format"]
            if fmt["type"] == "json_schema":
                fmt = {**fmt["json_schema"], "type": "json_schema"}
            body["text"] = {**body.get("text", {}), "format": fmt}

    @staticmethod
    def translation_error(body: Payload, protocol: str, data: Payload) -> str | None:
        """Reject semantics the destination adapter would otherwise drop."""
        if protocol not in ("chat", "messages", "responses", "codex"):
            return "unsupported_responses_model"
        if (body.get("reasoning") or {}).keys() - {"effort"} or (
            body.get("text") or {}
        ).keys() - {"format"}:
            return "unsupported_responses_options"
        if protocol in ("codex", "responses") and (
            "tools" in data
            or any(m["role"] == "tool" or "tool_calls" in m for m in data["messages"])
        ):
            return "unsupported_tools"
        if any(
            tool.keys() - {"name", "type", "parameters", "description", "strict"}
            for tool in body.get("tools", ())
        ):
            return "unsupported_responses_options"
        fmt = body.get("text", {}).get("format", {})
        fields = (
            {"type", "schema", "name", "strict", "description"}
            if fmt.get("type") == "json_schema"
            else {"type"}
        )
        if fmt.keys() - fields:
            return "unsupported_responses_options"
        return None

    def generation(self, limit: int) -> Payload:
        return {"max_output_tokens": limit, "store": False}

    def tool(self, tool: Payload) -> Payload:
        if (
            tool.get("type") != "function"
            or not isinstance(tool.get("name"), str)
            or not tool["name"]
        ):
            raise ValueError
        return nested_option(tool)

    def options(
        self, body: Payload, view: Payload, version: str | None, count_only: bool
    ) -> tuple[Payload, str | None]:
        select_tools(body, view)
        if "parallel_tool_calls" in body:
            if type(body["parallel_tool_calls"]) is not bool:
                raise TypeError
            if "tools" in view:
                view["parallel_tool_calls"] = body["parallel_tool_calls"]
        if "max_output_tokens" in body:
            view["max_tokens"] = body["max_output_tokens"]
        if not isinstance(body.get("store", False), bool):
            raise TypeError
        options = text_options(body.get("text", {}))
        for name in ("temperature", "top_p"):
            if name in body:
                view[name] = body[name]
        return options, body.get("reasoning", {}).get("effort")

    def part(self, block: Payload) -> Payload:
        if block["type"] == "input_image":
            if block.keys() - {"type", "image_url", "detail"}:
                raise ValueError
            return {
                "type": "image_url",
                "image_url": {
                    "url": block["image_url"],
                    "detail": block.get("detail", "auto"),
                },
            }
        return {"type": "text", "text": text([block], ("input_text", "output_text"))}

    def messages(self, source: list[Payload]) -> Iterator[Payload]:
        """Consecutive calls belong to one assistant turn, even with reversed results."""
        calls = []
        for item in source:
            kind = item.get("type", "message")
            if kind == "function_call":
                calls.append(_call(item))
                continue
            if calls:
                yield {"role": "assistant", "content": "", "tool_calls": calls}
                calls = []
            if kind == "function_call_output":
                if not isinstance(item["output"], str):
                    raise ValueError
                yield {
                    "role": "tool",
                    "tool_call_id": _call_id(item),
                    "content": item["output"],
                }
            else:
                yield self.message(item)
        if calls:
            yield {"role": "assistant", "content": "", "tool_calls": calls}


def _call_id(item: Payload) -> str:
    value = item["call_id"]
    if not isinstance(value, str) or not value:
        raise ValueError
    return value


def _call(item: Payload) -> Payload:
    name = item["name"]
    arguments = item["arguments"]
    if not isinstance(name, str) or not name or not isinstance(arguments, str):
        raise ValueError
    return {
        "id": _call_id(item),
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }

"""Translate Chat Completions to Claude Messages without forwarding arbitrary fields."""

import json
import re
from typing import Any

from media import content_files
from protocols.contracts import unique_object

UNSUPPORTED = {"seed", "frequency_penalty", "presence_penalty", "temperature", "top_p"}
TOOL_FIELDS = {"tools", "tool_choice", "parallel_tool_calls"}


type Payload = dict[str, Any]


def _name(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value):
        raise ValueError
    return value


def _tool_definition(item: Payload) -> Payload:
    if item["type"] != "function" or item.keys() - {"type", "function"}:
        raise ValueError
    function = item["function"]
    name = _name(function["name"])
    schema = function.get("parameters", {"type": "object", "properties": {}})
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError
    tool: Payload = {"name": name, "input_schema": schema}
    for field, kind in (("description", str), ("strict", bool)):
        if field in function:
            if not isinstance(function[field], kind):
                raise ValueError
            tool[field] = function[field]
    return tool


def _tool_choice(data: Payload, names: set[str]) -> Payload:
    choice = data.get("tool_choice", "auto")
    if isinstance(choice, dict) and choice.get("type") == "function":
        name = choice["function"]["name"]
        if name not in names:
            raise ValueError
        selected: Payload = {"type": "tool", "name": name}
    elif choice in ("auto", "none", "required"):
        selected = {"type": "any" if choice == "required" else choice}
    else:
        raise ValueError
    if "parallel_tool_calls" in data:
        if type(data["parallel_tool_calls"]) is not bool:
            raise ValueError
        if selected["type"] != "none":
            selected["disable_parallel_tool_use"] = not data["parallel_tool_calls"]
    return selected


def _tools(data: Payload) -> Payload:
    tools = []
    names: set[str] = set()
    for item in data["tools"]:
        tool = _tool_definition(item)
        if tool["name"] in names:
            raise ValueError
        names.add(tool["name"])
        tools.append(tool)
    return {"tools": tools, "tool_choice": _tool_choice(data, names)}


def _part(part: Payload) -> Payload:
    if part["type"] == "text":
        return part
    if part["type"] != "image_url":
        raise ValueError
    ext, encoded = content_files.read_url(part["image_url"]["url"], "image")
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": content_files.MIME[ext],
            "data": encoded,
        },
    }


def _append_result(messages: list[Payload], msg: Payload, pending: set[str]) -> None:
    pending.remove(msg["tool_call_id"])
    block = {
        "type": "tool_result",
        "tool_use_id": msg["tool_call_id"],
        "content": msg["content"],
    }
    if messages[-1]["role"] == "user":
        messages[-1]["content"].append(block)
    else:
        messages.append({"role": "user", "content": [block]})


def _content(content: str | list[Payload]) -> list[Payload]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    return [_part(p) for p in content]


def _append_calls(blocks: list[Payload], msg: Payload, pending: set[str]) -> None:
    for call in msg.get("tool_calls", ()):
        if (
            call["type"] != "function"
            or call["id"] in pending
            or not isinstance(call["id"], str)
        ):
            raise ValueError
        pending.add(call["id"])
        fn = call["function"]
        args = json.loads(fn["arguments"], object_pairs_hook=unique_object)
        if not isinstance(args, dict):
            raise TypeError
        blocks.append(
            {
                "type": "tool_use",
                "id": call["id"],
                "name": _name(fn["name"]),
                "input": args,
            }
        )


def _messages(history: list[Payload]) -> tuple[list[Payload], list[Payload]]:
    system: list[Payload] = []
    messages: list[Payload] = []
    pending: set[str] = set()
    for msg in history:
        role, content = msg["role"], msg["content"]
        if role == "tool":
            _append_result(messages, msg, pending)
            continue
        if pending or "name" in msg:
            raise ValueError
        blocks = _content(content)
        if role in ("system", "developer"):
            if messages:
                raise ValueError
            system.extend(blocks)
            continue
        _append_calls(blocks, msg, pending)
        if not blocks:
            raise ValueError
        messages.append({"role": role, "content": blocks})
    if pending or not messages:
        raise ValueError
    return messages, system


def translate(data: Payload, token_field: str) -> Payload:
    if data.keys() & UNSUPPORTED:
        raise ValueError
    messages, system = _messages(data["messages"])
    body = {
        "model": data["model"],
        "max_tokens": data[token_field],
        "messages": messages,
    }
    if system:
        body["system"] = system
    if data.get("stream"):
        body["stream"] = True
    if "stop" in data:
        stop = data["stop"]
        body["stop_sequences"] = [stop] if isinstance(stop, str) else stop
    if "tools" in data:
        body.update(_tools(data))
    output: Payload = {}
    effort = data.get("reasoning_effort")
    if effort == "none":
        body["thinking"] = {"type": "disabled"}
    elif effort:
        body["thinking"] = {"type": "adaptive"}
        output["effort"] = effort
    fmt = data.get("response_format", {})
    if fmt.get("type") == "json_schema":
        output["format"] = {
            "type": "json_schema",
            "schema": fmt["json_schema"]["schema"],
        }
    elif fmt.get("type") == "json_object":
        raise ValueError
    if output:
        body["output_config"] = output
    return body

"""Shared gateway policy view of native requests."""

from abc import ABC, abstractmethod
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .capabilities import Protocol

type Payload = dict[str, Any]

MAX_MESSAGES = 1024
COMMON = frozenset({"model", "stream", "tools", "tool_choice", "metadata"})


class RequestAdapter(ABC):
    name: "Protocol"
    count_path: str
    fields: frozenset[str]
    count_fields: frozenset[str]
    input_key: str
    instruction_key: str
    accepts_string = False

    @abstractmethod
    def generation(self, limit: int) -> Payload: ...

    @abstractmethod
    def options(
        self, body: Payload, view: Payload, version: str | None, count_only: bool
    ) -> tuple[Payload, str | None]: ...

    @abstractmethod
    def part(self, block: Payload) -> Payload: ...

    @abstractmethod
    def tool(self, tool: Payload) -> Payload: ...

    def messages(self, source: list[Payload]) -> Iterator[Payload]:
        for item in source:
            yield self.message(item)

    def message(self, msg: Payload) -> Payload:
        if msg.get("type", "message") != "message" or msg.keys() - {
            "type",
            "role",
            "content",
            "status",
            "phase",
        }:
            raise ValueError
        content = msg["content"]
        if not isinstance(content, str):
            if not isinstance(content, list) or not content:
                raise ValueError
            parts = [self.part(block) for block in content]
            content = (
                "\n".join(p["text"] for p in parts)
                if all(p["type"] == "text" for p in parts)
                else parts
            )
        return {"role": msg["role"], "content": content}

    def _input_messages(self, body: Payload) -> list[Payload]:
        messages: list[Payload] = []
        instructions = body.get(self.instruction_key)
        if instructions is not None:
            messages.append(
                {"role": "system", "content": text(instructions, ("text",))}
            )
        source = body[self.input_key]
        if self.accepts_string and isinstance(source, str):
            messages.append({"role": "user", "content": source})
        else:
            if (
                not isinstance(source, list)
                or not source
                or len(source) + len(messages) > MAX_MESSAGES
            ):
                raise ValueError
            messages.extend(self.messages(source))
        return messages

    def view(self, body: object, version: str | None, count_only: bool) -> Payload:
        if not isinstance(body, dict) or body.keys() - (
            self.count_fields if count_only else self.fields
        ):
            raise ValueError
        messages = self._input_messages(body)
        view: Payload = {"model": body["model"], "messages": messages}
        if "stream" in body:
            view["stream"] = body["stream"]
        tools = body.get("tools", [])
        if not isinstance(tools, list):
            raise TypeError
        if tools:
            view["tools"] = [self.tool(item) for item in tools]
        if "tool_choice" in body:
            view["tool_choice"] = body["tool_choice"]
        options, effort = self.options(body, view, version, count_only)
        if effort is not None:
            view["reasoning_effort"] = effort
        if "format" in options:
            fmt = options["format"]
            view["response_format"] = (
                nested_option(fmt) if fmt["type"] == "json_schema" else fmt
            )

        return view


def text(value: object, types: tuple[str, ...]) -> str:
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


def nested_option(item: Payload) -> Payload:
    """Convert a flat typed option to its Chat Completions envelope."""
    kind = item["type"]
    return {"type": kind, kind: {k: v for k, v in item.items() if k != "type"}}

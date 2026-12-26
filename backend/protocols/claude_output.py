"""Convert Claude responses to public chat envelopes. Never relay thinking blocks."""

import json
from typing import TYPE_CHECKING, Any, Literal, NotRequired, TypedDict

import httpx
from concurrency.async_work import decode, encode
from inference import failover, searxng
from observability.usage import Usage, valid_count
from protocols.base import Payload
from protocols.chat_output import capture_usage, event_data, metadata, stream_error
from protocols.contracts import unique_object
from providers.base import model_id

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from identity.token_policy import Meter

FINISH = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "refusal": "content_filter",
    "tool_use": "tool_calls",
}
PRIVATE = {"thinking", "redacted_thinking"}


def capture_native_usage(
    raw: dict[str, Any] | None, meter: "Meter | None"
) -> dict[str, Any]:
    if not raw:
        return {}
    counts = {}
    if raw.get("input_tokens") is not None:
        read = raw.get("cache_read_input_tokens") or 0
        write = raw.get("cache_creation_input_tokens") or 0
        if not all(valid_count(n) for n in (read, write, raw["input_tokens"])):
            raise ValueError
        counts["prompt_tokens"] = raw["input_tokens"] + read + write
        if read or write:
            counts["prompt_tokens_details"] = {
                "cached_tokens": read,
                "cache_write_tokens": write,
            }
    if raw.get("output_tokens") is not None:
        if not valid_count(raw["output_tokens"]):
            raise ValueError
        counts["completion_tokens"] = raw["output_tokens"]
    return capture_usage({"usage": counts}, meter)


class _Function(TypedDict):
    name: str
    arguments: str


class _ToolCall(TypedDict):
    id: str
    type: Literal["function"]
    function: _Function
    index: NotRequired[int]


def _tool(block: Payload, data: Payload) -> _ToolCall:
    choice = data["tool_choice"]
    name = block["name"]
    if (
        not isinstance(name, str)
        or choice["type"] == "none"
        or choice.get("name", name) != name
        or name not in {t["name"] for t in data["tools"]}
        or not isinstance(block["id"], str)
    ):
        raise ValueError
    return {
        "id": block["id"],
        "type": "function",
        "function": {"name": name, "arguments": ""},
    }


def _finish(reason: str, tool_count: int) -> str:
    finish = FINISH[reason]
    if bool(tool_count) != (finish == "tool_calls"):
        raise ValueError
    return finish


def result(
    body: dict[str, Any], data: dict[str, Any], meter: "Meter|None"
) -> dict[str, Any]:
    usage = capture_native_usage(body.get("usage"), meter)
    if body["type"] != "message" or body["role"] != "assistant":
        raise ValueError
    texts: list[str] = []
    tools: list[_ToolCall] = []
    for block in body["content"]:
        kind = block["type"]
        if kind == "text":
            texts.append(block["text"])
        elif kind == "tool_use":
            tool = _tool(block, data)
            if not isinstance(block["input"], dict):
                raise ValueError
            tool["function"]["arguments"] = json.dumps(block["input"], allow_nan=False)
            tools.append(tool)
        elif kind not in PRIVATE:
            raise ValueError
    finish = _finish(body["stop_reason"], len(tools))
    if not texts and finish == "stop":
        raise ValueError
    message: Payload = {
        "role": "assistant",
        "content": "".join(texts) if texts else None,
    }
    if tools:
        message["tool_calls"] = tools
    response = {
        **metadata(model_id(body["model"])),
        "object": "chat.completion",
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
    }
    if usage:
        response["usage"] = usage
    return response


class MessagesStream:
    def __init__(self, data: Payload, model: str, meter: "Meter | None") -> None:
        self.data = data
        self.meta = {**metadata(model), "object": "chat.completion.chunk"}
        self.meter = meter
        self.started = False
        self.block: str | None = None
        self.index = 0
        self.tools = 0
        self.arguments: list[str] = []
        self.finish: str | None = None
        self.usage = Usage()

    def chunk(self, delta: Payload, finish: str | None = None) -> Payload:
        return {
            **self.meta,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }

    def text(self, value: object) -> Payload | None:
        if not isinstance(value, str):
            raise TypeError
        if value and self.meter:
            self.meter.observation.token()
            self.meter.observation.fragment(value)
        return self.chunk({"content": value}) if value else None

    def start_block(self, block: Payload) -> Payload | None:
        self.block = block["type"]
        if self.block == "text":
            return self.text(block["text"])
        if self.block in PRIVATE:
            return None
        if self.block != "tool_use":
            raise ValueError
        tool = _tool(block, self.data)
        tool["index"] = self.tools
        self.tools += 1
        self.arguments.clear()
        if self.meter:
            self.meter.observation.token()
        return self.chunk({"tool_calls": [tool]})

    def delta(self, delta: Payload) -> Payload | None:
        if self.block in PRIVATE:
            return None
        if self.block == "text" and delta["type"] == "text_delta":
            return self.text(delta["text"])
        if self.block == "tool_use" and delta["type"] == "input_json_delta":
            part = delta["partial_json"]
            if not isinstance(part, str):
                raise ValueError
            self.arguments.append(part)
            return self.argument_chunk(part)
        raise ValueError

    def argument_chunk(self, part: str) -> Payload:
        return self.chunk(
            {"tool_calls": [{"index": self.tools - 1, "function": {"arguments": part}}]}
        )

    def end_block(self) -> Payload | None:
        kind, self.block = self.block, None
        self.index += 1
        if kind == "tool_use":
            encoded = "".join(self.arguments)
            if not encoded:
                return self.argument_chunk("{}")
            if not isinstance(
                json.loads(encoded, object_pairs_hook=unique_object), dict
            ):
                raise ValueError
        return None

    def start_message(self, event: Payload) -> Payload:
        if event["type"] != "message_start" or event["message"]["role"] != "assistant":
            raise ValueError
        message = event["message"]
        self.started = True
        self.usage.update(capture_native_usage(message.get("usage"), self.meter))
        if self.meter:
            self.meter.observation.reported_model = model_id(message["model"])
        return self.chunk({"role": "assistant"})

    def accept_block(self, event: Payload) -> Payload | None:
        kind = event["type"]
        if type(event["index"]) is not int or event["index"] != self.index:
            raise ValueError
        if kind == "content_block_start" and self.block is None:
            return self.start_block(event["content_block"])
        if self.block is not None:
            if kind == "content_block_delta":
                return self.delta(event["delta"])
            if kind == "content_block_stop":
                return self.end_block()
        raise ValueError

    def accept(self, event: Payload) -> Payload | None:
        kind = event["type"]
        if kind == "ping":
            return None
        if kind == "error":
            if self.meter:
                failover.in_band(self.meter, event)
            raise ValueError
        if not self.started:
            return self.start_message(event)
        if self.finish:
            raise ValueError
        if kind == "message_delta" and self.block is None:
            self.usage.update(capture_native_usage(event.get("usage"), self.meter))
            self.finish = _finish(event["delta"]["stop_reason"], self.tools)
            return {**self.chunk({}, self.finish), **searxng.evidence(self.meter)}
        return self.accept_block(event)

    def stop_message(self, include_usage: bool) -> Payload | None:
        if not self.finish:
            raise ValueError
        if self.meter:
            self.meter.observation.completed()
        if include_usage and self.usage:
            return {**self.meta, "choices": [], "usage": self.usage.chat()}
        return None


async def stream(
    response: httpx.Response,
    data: dict[str, Any],
    model: str,
    meter: "Meter|None",
    include_usage: bool,
) -> "AsyncGenerator[str,None]":
    state = MessagesStream(data, model, meter)
    try:
        async for raw in event_data(response):
            event = await decode(raw, object_pairs_hook=unique_object)
            if event["type"] == "message_stop":
                if usage := state.stop_message(include_usage):
                    yield "data: " + json.dumps(usage) + "\n\n"
                yield "data: [DONE]\n\n"
                return
            if chunk := state.accept(event):
                yield "data: " + await encode(chunk, len(raw), allow_nan=False) + "\n\n"
    except (TimeoutError, httpx.TimeoutException):
        yield stream_error(meter, code="provider_timeout", status=504)
        return
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
        RecursionError,
    ):
        pass
    yield stream_error(meter)

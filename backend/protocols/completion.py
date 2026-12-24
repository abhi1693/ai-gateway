"""Build a non-streaming Responses envelope from a normalized chat completion."""

from __future__ import annotations

import secrets
import time
from collections.abc import Iterator, Sized

from observability.usage import Usage
from storage import response_store

from .base import Payload
from .responses import allowed_functions

INCOMPLETE = {"length": "max_output_tokens", "content_filter": "content_filter"}


def response_usage(raw: object) -> Payload | None:
    if not isinstance(raw, dict):
        return None
    counts = Usage()
    counts.update(raw)
    stats = counts.chat()
    if "prompt_tokens" not in stats or "completion_tokens" not in stats:
        return None
    details = stats.get("prompt_tokens_details", {})
    return {
        "input_tokens": stats["prompt_tokens"],
        "output_tokens": stats["completion_tokens"],
        "total_tokens": stats["total_tokens"],
        "input_tokens_details": {
            "cached_tokens": details.get("cached_tokens", 0),
            "cache_write_tokens": details.get("cache_write_tokens", 0),
        },
        "output_tokens_details": {
            "reasoning_tokens": stats.get("completion_tokens_details", {}).get(
                "reasoning_tokens", 0
            )
        },
    }


class FunctionCalls:
    """Validate call identities and tool policy once per response."""

    def __init__(self, request: Payload) -> None:
        self.names = {tool["name"] for tool in request.get("tools", [])}
        choice = request.get("tool_choice", "auto")
        if choice == "none":
            self.names.clear()
        elif isinstance(choice, dict):
            self.names &= (
                allowed_functions(choice)
                if choice.get("type") == "allowed_tools"
                else {choice["name"]}
            )
        self.parallel = request.get("parallel_tool_calls", True)
        self.seen: set[str] = set()

    def add(self, call: Payload, *, streaming: bool = False) -> Payload:
        key = call["id"]
        fn = call["function"]
        if (
            call["type"] != "function"
            or not isinstance(key, str)
            or not key
            or key in self.seen
            or (self.seen and not self.parallel)
            or fn["name"] not in self.names
            or not isinstance(fn["arguments"], str)
        ):
            raise ValueError
        self.seen.add(key)
        return {
            "id": "fc_" + secrets.token_hex(16),
            "type": "function_call",
            "call_id": key,
            "name": fn["name"],
            "arguments": fn["arguments"],
            "status": "in_progress" if streaming else "completed",
        }


def _items(message: Payload, status: str) -> Iterator[Payload]:
    if message.get("role", "assistant") != "assistant" or any(
        message.get(k)
        for k in ("audio", "images", "videos", "function_call", "annotations")
    ):
        raise ValueError
    parts = []
    for field in ("content", "refusal"):
        value = message.get(field)
        if value is None:
            continue
        if not isinstance(value, str):
            raise TypeError
        if value:
            parts.append(
                {"type": "refusal", "refusal": value}
                if field == "refusal"
                else {"type": "output_text", "text": value, "annotations": []}
            )
    if parts:
        yield {
            "id": "msg_" + secrets.token_hex(16),
            "type": "message",
            "role": "assistant",
            "content": parts,
            "status": status,
        }


def finish_reason(finish: str | None, calls: Sized) -> str | None:
    if (
        finish is None
        or finish not in ("stop", "tool_calls", *INCOMPLETE)
        or bool(calls) != (finish == "tool_calls")
    ):
        raise ValueError
    return INCOMPLETE.get(finish)


def from_chat(body: Payload, request: Payload, model: str) -> Payload:
    """Only public output items cross the protocol boundary."""
    if body.get("error") or len(body["choices"]) != 1:
        raise ValueError
    choice = body["choices"][0]
    message = choice["message"]
    finish = choice["finish_reason"]
    calls = message.get("tool_calls") or []
    reason = finish_reason(finish, calls)
    status = "incomplete" if reason else "completed"
    output = list(_items(message, status))
    if calls:
        functions = FunctionCalls(request)
        output.extend(functions.add(call) for call in calls)
    if not output and not reason:
        raise ValueError
    return {
        **envelope(request, model),
        "created_at": body.get("created", int(time.time())),
        "status": status,
        "incomplete_details": {"reason": reason} if reason else None,
        "output": output,
        "usage": response_usage(body.get("usage")),
    }


def envelope(request: Payload, model: str) -> Payload:
    return {
        "id": response_store.identifier(),
        "object": "response",
        "created_at": int(time.time()),
        "model": model,
        "status": "in_progress",
        "error": None,
        "incomplete_details": None,
        "output": [],
        "usage": None,
        "store": False,
        "parallel_tool_calls": request.get("parallel_tool_calls", True),
        "tools": request.get("tools", []),
        "tool_choice": request.get("tool_choice", "auto"),
        **{
            key: request[key]
            for key in (
                "instructions",
                "metadata",
                "max_output_tokens",
                "temperature",
                "top_p",
                "reasoning",
                "text",
            )
            if key in request
        },
    }

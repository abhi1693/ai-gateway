"""Build a non-streaming Responses envelope from a normalized chat completion."""

import secrets
import time

import response_store
from usage import Usage

INCOMPLETE = {"length": "max_output_tokens", "content_filter": "content_filter"}


def response_usage(raw):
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


def _calls(calls, request):
    names = {tool["name"] for tool in request.get("tools", [])}
    choice = request.get("tool_choice", "auto")
    if choice == "none" or (
        len(calls) > 1 and request.get("parallel_tool_calls") is False
    ):
        raise ValueError
    if isinstance(choice, dict):
        names &= {choice["name"]}
    seen = set()
    for call in calls:
        key = call["id"]
        fn = call["function"]
        if (
            call["type"] != "function"
            or not isinstance(key, str)
            or not key
            or key in seen
            or fn["name"] not in names
            or not isinstance(fn["arguments"], str)
        ):
            raise ValueError
        seen.add(key)
        yield {
            "id": "fc_" + secrets.token_hex(16),
            "type": "function_call",
            "call_id": key,
            "name": fn["name"],
            "arguments": fn["arguments"],
            "status": "completed",
        }


def _items(message, status):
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


def from_chat(body, request, model):
    """Only public output items cross the protocol boundary."""
    if body.get("error") or len(body["choices"]) != 1:
        raise ValueError
    choice = body["choices"][0]
    message = choice["message"]
    finish = choice["finish_reason"]
    calls = message.get("tool_calls") or []
    if finish not in ("stop", "tool_calls", *INCOMPLETE) or bool(calls) != (
        finish == "tool_calls"
    ):
        raise ValueError
    reason = INCOMPLETE.get(finish)
    status = "incomplete" if reason else "completed"
    output = list(_items(message, status))
    if calls:
        output.extend(_calls(calls, request))
    if not output and not reason:
        raise ValueError
    return {
        "id": response_store.identifier(),
        "object": "response",
        "created_at": body.get("created", int(time.time())),
        "model": model,
        "status": status,
        "error": None,
        "incomplete_details": {"reason": reason} if reason else None,
        "output": output,
        "usage": response_usage(body.get("usage")),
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

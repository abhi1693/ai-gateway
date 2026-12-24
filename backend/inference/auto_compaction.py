"""Pre-generation text compaction using the same route and grants as the answer."""

import hashlib
from typing import TYPE_CHECKING

from concurrency.async_work import compute, decode
from fastapi.responses import Response
from inference import compaction, execution, routing
from protocols.chat_protocol import failure
from protocols.router_json import render

if TYPE_CHECKING:
    from typing import Any

    from fastapi import Request
    from identity.token_policy import Meter
    from protocols.registry import Native
    from starlette.types import Scope


def options(body: "dict[str,Any]", scope: "Scope") -> None:
    config = body.pop("context_management")
    if (
        not isinstance(config, list)
        or len(config) != 1
        or not isinstance(config[0], dict)
    ):
        raise ValueError
    item = config[0]
    threshold = item.get("compact_threshold")
    if (
        item.keys() != {"type", "compact_threshold"}
        or item["type"] != "compaction"
        or type(threshold) is not int
        or threshold < 1
    ):
        raise ValueError
    scope["compact_threshold"] = threshold


def plan(
    data: "dict[str,Any]", threshold: int, native: "Native|None"
) -> tuple[int, int] | None:
    messages = data["messages"]
    if any(
        not isinstance(m.get("content"), str) or m.keys() - {"role", "content"}
        for m in messages
    ):
        raise ValueError
    if (
        native
        and isinstance(native.body["input"], list)
        and any(
            item.get("type", "message") != "message" for item in native.body["input"]
        )
    ):
        raise ValueError
    if routing.input_estimate(data) < threshold:
        return None
    # Only fold completed turns before the latest request. Never summarize
    # system or developer instructions into a lower-priority assistant turn.
    start = 0
    for i, m in enumerate(messages):
        if m["role"] in ("system", "developer"):
            start = i + 1
    end = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=-1)
    if end <= start or not any(m["role"] == "assistant" for m in messages[start:end]):
        return None
    return start, end


def apply(
    data: "dict[str,Any]",
    native: "Native|None",
    span: tuple[int, int],
    items: "list[dict[str,Any]]",
    meter: "Meter",
) -> bool:
    compaction.restore(items, meter)
    start, end = span
    original = data["messages"]
    updated = original[:start] + items + original[end:]
    if routing.input_estimate({"messages": updated}) >= routing.input_estimate(
        {"messages": original}
    ):
        return False
    if native:
        # Responses instructions have a separate field and are already in the view.
        offset = int(native.body.get("instructions") is not None)
        native.body["input"] = updated[offset:]
    data["messages"] = updated
    return True


async def run(
    request: "Request", data: "dict[str, Any]", target: str, preview: bool
) -> "Response | None":
    scope = request.scope
    native = scope.get("native_request")
    try:
        span = await compute(plan, data, scope["compact_threshold"], native)
    except (TypeError, ValueError):
        return failure(400, "unsupported_compaction_input")
    scope["compaction_status"] = "skipped"
    if not span or preview:
        return None
    scope["compaction_status"] = "failed"
    start, end = span
    payload = {"model": target, "input": data["messages"][start:end]}
    key = scope.get("job_dedupe") or execution.dedupe_key(
        scope["token_meter"], request.headers
    )
    if key:
        key = hashlib.sha256(("compact:" + key).encode()).hexdigest()
    reply = await scope["summarize"](await compute(render, payload), key)
    if reply.status_code != 200:
        return Response(
            reply.content,
            status_code=reply.status_code,
            media_type="application/json",
            headers={
                k: v
                for k, v in reply.headers.items()
                if k
                in ("retry-after", "cache-control", "x-should-retry", "x-ai-trace-id")
            },
        )
    result = await decode(reply.content)
    changed = await compute(
        apply, data, native, span, result["output"], scope["token_meter"]
    )
    scope["compaction_status"] = "applied" if changed else "unchanged"
    scope["compaction_usage"] = result["usage"].get("total_tokens")
    return None

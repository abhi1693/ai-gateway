"""Shared bounded response handling for score-based endpoints."""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx
from concurrency.async_work import compute, json_response
from fastapi import Response
from protocols.contracts import unique_object
from providers.transport import bounded

type Payload = dict[str, Any]

if TYPE_CHECKING:
    from providers.upstream import ProviderCall

    Convert = Callable[[Payload, Payload, ProviderCall], Payload]


def normalize(
    raw: bytes, data: Payload, call: "ProviderCall", convert: "Convert"
) -> tuple[Payload, object]:
    body = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(body, dict) or body.get("error"):
        raise ValueError
    return convert(body, data, call), body.get("usage")


async def receive(
    upstream: httpx.Response,
    mime: str,
    data: Payload,
    call: "ProviderCall",
    convert: "Convert",
) -> Response:
    from protocols.chat_output import capture_usage

    if mime != "application/json":
        raise ValueError
    raw = b"".join([part async for part in bounded(upstream)])
    body, usage = await compute(normalize, raw, data, call, convert)
    if call.meter:
        if usage is not None:
            capture_usage({"usage": usage}, call.meter)
        call.meter.observation.completed()
    return await json_response(
        body, headers={"Cache-Control": "no-store"}, size=len(raw)
    )

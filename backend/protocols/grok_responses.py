"""Translate Chat Completions for Responses-backed Grok and OpenAI calls."""

import json
from typing import TYPE_CHECKING, Any

import httpx
from concurrency.async_work import decode, encode
from inference import failover, openai_search, searxng
from protocols.chat_output import capture_usage, event_data, metadata, stream_error
from protocols.contracts import unique_object
from protocols.responses import Responses
from providers.base import model_id

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from identity.token_policy import Meter

UNSUPPORTED = {"stop", "seed", "frequency_penalty", "presence_penalty"}


def translate(data: dict[str, Any], token_field: str) -> dict[str, Any]:
    if data.keys() & UNSUPPORTED:
        raise ValueError
    items = []
    for msg in data["messages"]:
        value = msg["content"]
        if isinstance(value, list):
            parts = []
            for part in value:
                if part["type"] == "text":
                    parts.append({"type": "input_text", "text": part["text"]})
                elif part["type"] == "image_url":
                    image = part["image_url"]
                    parts.append(
                        {
                            "type": "input_image",
                            "image_url": image["url"],
                            "detail": image.get("detail", "auto"),
                        }
                    )
                else:
                    raise ValueError
            value = parts
        items.append({"role": msg["role"], "content": value})
    body: dict[str, Any] = {
        k: data[k] for k in ("model", "stream", "temperature", "top_p") if k in data
    }
    body.update(input=items, store=False, max_output_tokens=data[token_field])
    Responses.apply_options(body, data)
    if "web_search_options" in data:
        body["tools"] = [{"type": "web_search"}]
    return body


def result(
    response: dict[str, Any],
    model: str,
    *,
    openai: bool = False,
    meter: "Meter | None" = None,
) -> dict[str, Any]:
    try:
        if response.get("error") or response.get("status") not in (
            "completed",
            "incomplete",
        ):
            raise ValueError
        texts, refusals = [], []
        for item in response["output"]:
            if item["type"] == "message":
                for part in item["content"]:
                    if part["type"] == "output_text":
                        texts.append(part["text"])
                    elif part["type"] == "refusal":
                        refusals.append(part["refusal"])
            elif item["type"] == "function_call":
                raise ValueError
        if not texts and not refusals and response["status"] == "completed":
            if meter and not response["output"]:
                meter.observation.failure = "empty_response"
            raise ValueError
        message = {"role": "assistant", "content": "".join(texts) if texts else None}
        if refusals:
            message["refusal"] = "".join(refusals)
        reason = "length" if response["status"] == "incomplete" else "stop"
        out = {
            **metadata(model_id(response.get("model", model))),
            "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": reason}],
        }
        if openai:
            openai_search.annotate(response, out, meter)
        if usage := capture_usage(response, None):
            out["usage"] = usage
        return out
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError from exc


async def events(
    upstream: httpx.Response, model: str, meter: "Meter|None", *, openai: bool = False
) -> "AsyncGenerator[str|dict[str,Any],None]":
    async for raw in event_data(upstream):
        event = await decode(raw, object_pairs_hook=unique_object)
        if not isinstance(event, dict) or not event.get("type"):
            raise ValueError
        kind = event["type"]
        if kind in ("response.refusal.delta", "response.refusal.done"):
            # The completed response carries the full refusal. If the stream
            # breaks before that, the refusal still rules out a replay.
            if meter:
                meter.observation.failure = "rejected"
        elif kind == "response.output_text.delta":
            if not isinstance(event.get("delta"), str):
                raise ValueError
            if meter and event["delta"]:
                meter.observation.token()
            yield event["delta"]
        elif kind in ("response.completed", "response.incomplete"):
            response = event.get("response")
            if not isinstance(response, dict):
                raise ValueError
            capture_usage(response, meter)
            final = result(response, model, openai=openai, meter=meter)
            if meter:
                meter.observation.failure = None
                meter.observation.reported_model = final["model"]
                meter.observation.completed(
                    final["choices"][0]["message"].get("content")
                )
            yield final
            return
        elif kind in ("error", "response.failed"):
            if not meter or meter.observation.failure != "rejected":
                failover.in_band(meter, event.get("response") or event)
            capture_usage(event.get("response"), meter)
            raise ValueError
    if meter and not meter.observation.failure:
        meter.observation.failure = (
            "interrupted" if meter.observation.first else "empty_response"
        )
    raise ValueError


async def collect(
    upstream: httpx.Response, model: str, meter: "Meter|None", *, openai: bool = False
) -> dict[str, Any]:
    async for value in events(upstream, model, meter, openai=openai):
        if isinstance(value, dict):
            return value
    raise ValueError


async def stream(
    upstream: httpx.Response,
    model: str,
    meter: "Meter|None",
    include_usage: bool,
    *,
    public_model: str | None = None,
    openai: bool = False,
) -> "AsyncGenerator[str,None]":
    meta = {**metadata(public_model or model), "object": "chat.completion.chunk"}

    async def chunk(
        delta: dict[str, Any],
        finish: str | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> str:
        return (
            "data: "
            + await encode(
                {
                    **meta,
                    **(evidence or {}),
                    **(searxng.evidence(meter) if finish else {}),
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                },
                len(delta.get("content") or ""),
                allow_nan=False,
            )
            + "\n\n"
        )

    yield await chunk({"role": "assistant"})
    sent = []
    try:
        async for item in events(upstream, model, meter, openai=openai):
            if isinstance(item, str):
                sent.append(item)
                yield await chunk({"content": item})
                continue
            choice = item["choices"][0]
            message = choice["message"]
            final = message["content"] or ""
            previous = "".join(sent)
            if not final.startswith(previous):
                raise ValueError
            if len(final) > len(previous):
                yield await chunk({"content": final[len(previous) :]})
            evidence = (
                {k: v for k, v in item.items() if k.startswith("web_search_")}
                if openai
                else None
            )
            delta = {
                k: message[k] for k in ("annotations", "refusal") if message.get(k)
            }
            yield await chunk(delta, choice["finish_reason"], evidence)
            if include_usage and "usage" in item:
                yield (
                    "data: "
                    + json.dumps(
                        {**meta, "choices": [], "usage": item["usage"]}, allow_nan=False
                    )
                    + "\n\n"
                )
            yield "data: [DONE]\n\n"
            return
    except (TimeoutError, httpx.TimeoutException):
        yield stream_error(meter, code="provider_timeout", status=504)
    except (ValueError, RecursionError, httpx.HTTPError) as exc:
        if meter and not meter.observation.failure:
            meter.observation.failure = (
                "interrupted"
                if isinstance(exc, httpx.HTTPError)
                else "invalid_response"
            )
        yield stream_error(meter)

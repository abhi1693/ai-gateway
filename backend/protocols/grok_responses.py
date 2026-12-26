"""Translate Chat Completions for Responses-backed Grok and OpenAI calls."""

import json
from contextlib import aclosing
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


def _output_parts(output: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    texts, refusals = [], []
    for item in output:
        if item["type"] == "function_call":
            raise ValueError
        if item["type"] != "message":
            continue
        for part in item["content"]:
            if part["type"] == "output_text":
                texts.append(part["text"])
            elif part["type"] == "refusal":
                refusals.append(part["refusal"])
    return texts, refusals


def _message(response: dict[str, Any], meter: "Meter | None") -> dict[str, Any]:
    texts, refusals = _output_parts(response["output"])
    if not texts and not refusals and response["status"] == "completed":
        if meter and not response["output"]:
            meter.observation.failure = "empty_response"
        raise ValueError
    message = {"role": "assistant", "content": "".join(texts) if texts else None}
    if refusals:
        message["refusal"] = "".join(refusals)
    return message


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
        message = _message(response, meter)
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


def _terminal(
    response: dict[str, Any], model: str, meter: "Meter | None", openai: bool
) -> dict[str, Any]:
    capture_usage(response, meter)
    final = result(response, model, openai=openai, meter=meter)
    if meter:
        meter.observation.failure = None
        meter.observation.reported_model = final["model"]
        meter.observation.completed(final["choices"][0]["message"].get("content"))
    return final


def _provider_error(event: dict[str, Any], meter: "Meter | None") -> None:
    if not meter or meter.observation.failure != "rejected":
        failover.in_band(meter, event.get("response") or event)
    capture_usage(event.get("response"), meter)


def _event_value(
    event: dict[str, Any], model: str, meter: "Meter | None", openai: bool
) -> str | dict[str, Any] | None:
    kind = event["type"]
    if kind in ("response.refusal.delta", "response.refusal.done"):
        # The completed response carries the full refusal. If the stream
        # breaks before that, the refusal still rules out a replay.
        if meter:
            meter.observation.failure = "rejected"
    elif kind == "response.output_text.delta":
        delta = event.get("delta")
        if not isinstance(delta, str):
            raise ValueError
        if meter and delta:
            meter.observation.token()
        return delta
    elif kind in ("response.completed", "response.incomplete"):
        response = event.get("response")
        if not isinstance(response, dict):
            raise ValueError
        return _terminal(response, model, meter, openai)
    elif kind in ("error", "response.failed"):
        _provider_error(event, meter)
        raise ValueError
    return None


async def events(
    upstream: httpx.Response, model: str, meter: "Meter|None", *, openai: bool = False
) -> "AsyncGenerator[str|dict[str,Any],None]":
    async for raw in event_data(upstream):
        event = await decode(raw, object_pairs_hook=unique_object)
        if not isinstance(event, dict) or not event.get("type"):
            raise ValueError
        value = _event_value(event, model, meter, openai)
        if value is not None:
            yield value
        if isinstance(value, dict):
            return
    if meter and not meter.observation.failure:
        meter.observation.failure = (
            "interrupted" if meter.observation.first else "empty_response"
        )
    raise ValueError


async def collect(
    upstream: httpx.Response, model: str, meter: "Meter|None", *, openai: bool = False
) -> dict[str, Any]:
    # events yields a terminal response or raises if the stream breaks.
    async with aclosing(events(upstream, model, meter, openai=openai)) as chunks:
        while True:
            value = await anext(chunks)
            if isinstance(value, dict):
                return value


def _remaining_text(content: str | None, sent: list[str]) -> str:
    final = content or ""
    previous = "".join(sent)
    if not final.startswith(previous):
        raise ValueError
    return final[len(previous) :]


def _search_evidence(item: dict[str, Any], openai: bool) -> dict[str, Any] | None:
    if not openai:
        return None
    return {k: v for k, v in item.items() if k.startswith("web_search_")}


def _record_failure(meter: "Meter | None", exc: Exception) -> None:
    if meter and not meter.observation.failure:
        meter.observation.failure = (
            "interrupted" if isinstance(exc, httpx.HTTPError) else "invalid_response"
        )


async def _chunk(
    meta: dict[str, Any],
    meter: "Meter | None",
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

    yield await _chunk(meta, meter, {"role": "assistant"})
    sent = []
    try:
        async for item in events(upstream, model, meter, openai=openai):
            if isinstance(item, str):
                sent.append(item)
                yield await _chunk(meta, meter, {"content": item})
                continue
            choice = item["choices"][0]
            message = choice["message"]
            remaining = _remaining_text(message["content"], sent)
            if remaining:
                yield await _chunk(meta, meter, {"content": remaining})
            evidence = _search_evidence(item, openai)
            delta = {
                k: message[k] for k in ("annotations", "refusal") if message.get(k)
            }
            yield await _chunk(meta, meter, delta, choice["finish_reason"], evidence)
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
        _record_failure(meter, exc)
        yield stream_error(meter)

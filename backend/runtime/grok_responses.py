"""Translate Chat Completions for Grok models advertising the Responses backend."""

import asyncio
import json

import httpx
from catalog import bounded
from codex_chat import metadata


def translate(data, token_field):
    if data.keys() & {"stop", "seed", "frequency_penalty", "presence_penalty"}:
        raise ValueError
    items = [
        {"role": msg["role"], "content": msg["content"]} for msg in data["messages"]
    ]
    body = {
        k: data[k] for k in ("model", "stream", "temperature", "top_p") if k in data
    }
    body.update(input=items, store=False, max_output_tokens=data[token_field])
    if "reasoning_effort" in data:
        body["reasoning"] = {"effort": data["reasoning_effort"]}
    if "response_format" in data:
        fmt = data["response_format"]
        if fmt["type"] == "json_schema":
            fmt = {**fmt["json_schema"], "type": "json_schema"}
        body["text"] = {"format": fmt}
    if "web_search_options" in data:
        body["tools"] = [{"type": "web_search"}]
    return body


def result(response, model):
    try:
        if response.get("error") or response.get("status") not in (
            "completed",
            "incomplete",
        ):
            raise ValueError
        texts = []
        for item in response["output"]:
            if item["type"] == "message":
                texts.extend(
                    c["text"] for c in item["content"] if c["type"] == "output_text"
                )
            elif item["type"] == "function_call":
                raise ValueError
        if not texts and response["status"] == "completed":
            raise ValueError
        message = {"role": "assistant", "content": "".join(texts) if texts else None}
        reason = "length" if response["status"] == "incomplete" else "stop"
        out = {
            **metadata(model),
            "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": reason}],
        }
        usage = response.get("usage")
        if usage:
            inp, output = usage["input_tokens"], usage["output_tokens"]
            out["usage"] = {
                "prompt_tokens": inp,
                "completion_tokens": output,
                "total_tokens": usage.get("total_tokens", inp + output),
            }
        return out
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError from exc


async def events(upstream, model, meter):
    buf = bytearray()
    async with asyncio.timeout(300):
        async for chunk in bounded(upstream):
            buf.extend(chunk)
            while b"\n" in buf:
                line, _, buf = buf.partition(b"\n")
                if not line.startswith(b"data:"):
                    continue
                event = json.loads(line[5:])
                if not isinstance(event, dict) or not event.get("type"):
                    raise ValueError
                kind = event.get("type")
                if kind == "response.output_text.delta":
                    if not isinstance(event.get("delta"), str):
                        raise ValueError
                    if meter and event["delta"]:
                        meter.observation.token()
                    yield event["delta"]
                elif kind in ("response.completed", "response.incomplete"):
                    final = result(event.get("response"), model)
                    if meter:
                        meter.stats.update(final.get("usage", {}))
                        meter.observation.completed()
                    yield final
                    return
                elif kind in ("error", "response.failed"):
                    raise ValueError
    raise ValueError


async def collect(upstream, model, meter):
    async for value in events(upstream, model, meter):
        if isinstance(value, dict):
            return value
    raise ValueError


async def stream(upstream, model, meter, include_usage):
    meta = {**metadata(model), "object": "chat.completion.chunk"}

    def chunk(delta, finish=None):
        return (
            "data: "
            + json.dumps(
                {
                    **meta,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                },
                allow_nan=False,
            )
            + "\n\n"
        )

    yield chunk({"role": "assistant"})
    sent = False
    try:
        async for item in events(upstream, model, meter):
            if isinstance(item, str):
                sent = True
                yield chunk({"content": item})
                continue
            choice = item["choices"][0]
            message = choice["message"]
            if not sent and message["content"]:
                yield chunk({"content": message["content"]})
            yield chunk({}, choice["finish_reason"])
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
    except (ValueError, RecursionError, httpx.HTTPError, TimeoutError):
        yield 'data: {"error":{"message":"Upstream stream interrupted","type":"upstream_error"}}\n\n'

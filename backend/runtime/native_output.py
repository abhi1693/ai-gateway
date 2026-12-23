"""Deliver official SDK envelopes without exposing upstream HTTP headers or errors."""

import json
import re

import httpx
import response_store
from async_work import compute, decode, json_response
from chat_output import Stream, capture_usage, event_data
from claude_output import capture_native_usage
from contracts import unique_object
from providers.transport import bounded
from router_json import render
from usage import valid_count


def _observe(body, claude, meter):
    if not isinstance(body, dict):
        raise TypeError
    if claude:
        capture_native_usage(body.get("usage"), meter)
        if body.get("error"):
            raise ValueError
        if body.get("type") != "message" or body.get("role") != "assistant":
            raise ValueError
        parts = body["content"]
    else:
        capture_usage(body, meter)
        if (
            body.get("error")
            or body.get("object") != "response"
            or body.get("status")
            not in (
                "completed",
                "incomplete",
            )
        ):
            raise ValueError
        parts = [
            part
            for item in body["output"]
            if item.get("type") == "message"
            for part in item["content"]
        ]
    if not isinstance(parts, list):
        raise TypeError
    if meter:
        meter.observation.reported_model = body.get("model")
        meter.observation.completed(
            "".join(
                p["text"] for p in parts if p.get("type") in ("text", "output_text")
            )
        )


def _count(body, claude):
    if (
        not isinstance(body, dict)
        or body.get("error")
        or not valid_count(body.get("input_tokens"))
    ):
        raise ValueError
    result = {"input_tokens": body["input_tokens"]}
    if not claude:
        if body.get("object") != "response.input_tokens":
            raise ValueError
        result["object"] = "response.input_tokens"
    return result


async def receive(response, mime, data, native, meter, stack):
    claude = native.protocol == "messages"
    stored_id = response_store.identifier() if native.body.get("store") else None
    inputs = native.body["input"] if stored_id else None
    if data.get("stream"):
        if mime != "text/event-stream":
            raise ValueError
        return Stream(
            _events(response, native, meter, stored_id, inputs),
            stack,
        )
    if mime != "application/json":
        raise ValueError
    raw = b"".join([part async for part in bounded(response)])
    body = await decode(raw, object_pairs_hook=unique_object)
    if native.count_only:
        return await json_response(
            _count(body, claude), headers={"Cache-Control": "no-store"}
        )
    try:
        _observe(body, claude, meter)
    except (AttributeError, KeyError) as exc:
        raise ValueError from exc
    if native.previous_id:
        body["previous_response_id"] = native.previous_id
    if stored_id or native.conversation:
        error = await response_store.save(
            meter, body, stored_id, native.conversation, inputs
        )
        if error is not None:
            return error
    return await json_response(
        body, size=len(raw), headers={"Cache-Control": "no-store"}
    )


async def _events(response, native, meter, stored_id, inputs):
    claude = native.protocol == "messages"
    conversation = native.conversation
    obs = meter.observation if meter else None
    started = False
    try:
        async for raw in event_data(response):
            event = await decode(raw, object_pairs_hook=unique_object)
            kind = event["type"]
            if (
                not re.fullmatch(r"[a-z_][a-z0-9_.]{0,96}", kind)
                or event.get("error")
                or kind == "error"
            ):
                raise ValueError
            done = False
            if claude:
                if kind == "message_start":
                    msg = event["message"]
                    capture_native_usage(msg.get("usage"), meter)
                    started = True
                    if obs:
                        obs.reported_model = msg.get("model")
                elif kind == "message_delta":
                    capture_native_usage(event.get("usage"), meter)
                elif kind == "content_block_delta" and obs:
                    obs.token()
                    obs.fragment(event["delta"].get("text"))
                elif kind == "message_stop":
                    if not started:
                        raise ValueError
                    if obs:
                        obs.completed()
                    done = True
            else:
                nested = event.get("response") or {}
                if kind == "response.failed" or nested.get("error"):
                    capture_usage(nested, meter)
                    raise ValueError
                if not kind.startswith("response."):
                    raise ValueError
                if kind in ("response.completed", "response.incomplete"):
                    _observe(event["response"], False, meter)
                    done = True
                elif kind == "response.output_text.delta" and obs:
                    obs.token()
                if (stored_id or conversation or native.previous_id) and (
                    "response" in event or "response_id" in event
                ):
                    if stored_id and "response_id" in event:
                        event["response_id"] = stored_id
                    if "response" in event:
                        if stored_id:
                            nested.update(id=stored_id, store=True)
                        if native.previous_id:
                            nested["previous_response_id"] = native.previous_id
                        if conversation:
                            nested["conversation"] = {"id": conversation.row.id}
                    if (
                        done
                        and (stored_id or conversation)
                        and await response_store.save(
                            meter, nested, stored_id, conversation, inputs
                        )
                        is not None
                    ):
                        raise ValueError
                    raw = await compute(render, event)
            yield b"event: " + kind.encode() + b"\ndata: " + raw + b"\n\n"
            if done:
                return
    except (
        httpx.HTTPError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        RecursionError,
        TimeoutError,
    ):
        pass
    if obs:
        obs.failure = "interrupted"
        obs.status = 502
    error = (
        {
            "type": "error",
            "error": {"type": "api_error", "message": "Provider stream interrupted."},
        }
        if claude
        else {
            "type": "error",
            "code": "provider_stream_interrupted",
            "message": "Provider stream interrupted.",
            "param": None,
            "sequence_number": 0,
        }
    )
    yield "event: error\ndata: " + json.dumps(error) + "\n\n"

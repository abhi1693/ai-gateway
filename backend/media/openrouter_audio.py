"""Collect OpenRouter's streaming PCM16 chat audio into one downloadable WAV."""

import base64
from typing import TYPE_CHECKING, Any

import httpx
from concurrency.async_work import compute, decode
from media.audio_delivery import pcm_wav
from protocols.chat_output import capture_usage, event_data, metadata
from protocols.contracts import unique_object

if TYPE_CHECKING:
    from identity.token_policy import Meter


def wrap(parts: list[str]) -> str:
    return base64.b64encode(pcm_wav(parts)).decode("ascii")


async def collect(
    upstream: httpx.Response, model: str, meter: "Meter|None"
) -> dict[str, Any]:
    chunks: list[str] = []
    transcript: list[str] = []
    texts: list[str] = []
    usage: dict[str, Any] = {}
    stopped = False
    async for raw in event_data(upstream):
        if raw == b"[DONE]":
            break
        event = await decode(raw, object_pairs_hook=unique_object)
        if not isinstance(event, dict) or "error" in event:
            raise ValueError
        usage = capture_usage(event, meter) or usage
        choices = event.get("choices")
        if not choices and usage:
            continue
        if not isinstance(choices, list) or len(choices) != 1 or stopped:
            raise ValueError
        choice = choices[0]
        if not isinstance(choice, dict) or choice.get("index", 0) != 0:
            raise ValueError
        delta = choice.get("delta")
        if (
            not isinstance(delta, dict)
            or delta.get("tool_calls")
            or delta.get("refusal")
        ):
            raise ValueError
        audio = delta.get("audio") or {}
        if not isinstance(audio, dict):
            raise TypeError
        for value, dest in (
            (audio.get("data"), chunks),
            (audio.get("transcript"), transcript),
            (delta.get("content"), texts),
        ):
            if value is None:
                continue
            if not isinstance(value, str):
                raise TypeError
            if value:
                if meter:
                    meter.observation.token()
                dest.append(value)
        if choice.get("finish_reason") not in (None, "stop"):
            raise ValueError
        stopped = choice.get("finish_reason") == "stop"
    else:
        raise ValueError
    if not stopped:
        raise ValueError
    message: dict[str, Any] = {"role": "assistant", "content": "".join(texts) or None}
    if chunks:
        message["audio"] = {
            "format": "wav",
            "data": await compute(wrap, chunks),
            "transcript": "".join(transcript),
        }
    body = {
        **metadata(model),
        "object": "chat.completion",
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
    }
    if usage:
        body["usage"] = usage
    return body

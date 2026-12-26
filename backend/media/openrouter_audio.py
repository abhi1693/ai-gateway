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


def _choice(
    choices: object, stopped: bool, reported: dict[str, Any]
) -> dict[str, Any] | None:
    if reported and (choices is None or choices == []):
        return None
    if (
        stopped
        or not isinstance(choices, list)
        or len(choices) != 1
        or not isinstance(choices[0], dict)
    ):
        raise ValueError
    choice = choices[0]
    index = choice.get("index", 0)
    if (
        type(index) is not int
        or index != 0
        or choice.get("finish_reason") not in (None, "stop")
    ):
        raise ValueError
    return choice


def _append(parts: list[str], value: object, meter: "Meter | None") -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise TypeError
    if value:
        if meter:
            meter.observation.token()
        parts.append(value)


def _delta(delta: object) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(delta, dict) or delta.get("tool_calls") or delta.get("refusal"):
        raise ValueError
    audio = delta.get("audio")
    if audio is None:
        return delta, {}
    if not isinstance(audio, dict):
        raise TypeError
    return delta, audio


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
        reported = capture_usage(event, meter)
        usage = reported or usage
        choice = _choice(event.get("choices"), stopped, reported)
        if choice is None:
            continue
        delta, audio = _delta(choice.get("delta"))
        _append(chunks, audio.get("data"), meter)
        _append(transcript, audio.get("transcript"), meter)
        _append(texts, delta.get("content"), meter)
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

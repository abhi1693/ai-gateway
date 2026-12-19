"""Collect OpenRouter's streaming PCM16 chat audio into one downloadable WAV."""

import base64
import io
import wave

from async_work import compute, decode
from chat_output import capture_usage, event_data, metadata
from contracts import unique_object


def wrap(parts):
    # Providers split either the encoded string or individually encoded frames.
    try:
        raw = base64.b64decode("".join(parts), validate=True)
    except ValueError:
        raw = b"".join(base64.b64decode(p, validate=True) for p in parts)
    if not raw or len(raw) % 2:
        raise ValueError
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(raw)
    return base64.b64encode(out.getvalue()).decode("ascii")


async def collect(upstream, model, meter):
    chunks = []
    transcript = []
    texts = []
    usage = {}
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
    message = {"role": "assistant", "content": "".join(texts) or None}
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

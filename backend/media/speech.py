"""OpenAI speech requests and bounded binary delivery."""

import base64
import json
from typing import TYPE_CHECKING, Any

import httpx
from concurrency.async_work import compute
from fastapi.responses import Response
from media import content_files
from media.audio_delivery import finalize_wav
from protocols.contracts import unique_object
from providers.transport import bounded

if TYPE_CHECKING:
    from models.capabilities import Capabilities
    from models.discovery import RequestProfile
    from providers.upstream import ProviderCall

PATH = "/v1/audio/speech"


def _format(data: dict[str, Any]) -> str:
    if data.get("stream_format", "audio") != "audio":
        raise content_files.FileProblem("unsupported_speech_options")
    fmt = data.get("response_format", "mp3")
    if not isinstance(fmt, str) or fmt not in ("mp3", "wav"):
        raise content_files.FileProblem("unsupported_speech_format")
    return fmt


def parse(raw: bytes | bytearray) -> dict[str, Any]:
    data = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(data, dict) or data.keys() - {
        "model",
        "input",
        "voice",
        "response_format",
        "instructions",
        "speed",
        "stream_format",
    }:
        raise ValueError
    for key in ("model", "input", "voice"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError
    if len(data["model"]) > 512 or not data["model"].isprintable():
        raise ValueError
    if len(data["voice"]) > 256 or not data["voice"].isprintable():
        raise ValueError
    fmt = _format(data)
    if "instructions" in data and (
        not isinstance(data["instructions"], str) or not data["instructions"].strip()
    ):
        raise ValueError
    speed = data.get("speed", 1)
    if type(speed) not in (float, int) or not 0.25 <= speed <= 4:
        raise ValueError
    return {
        "model": data["model"],
        "messages": [{"role": "user", "content": data["input"]}],
        "modalities": ["audio"],
        "audio": {"voice": data["voice"], "format": fmt},
        "_speech": {key: data[key] for key in ("instructions", "speed") if key in data},
    }


def outbound(original: dict[str, Any]) -> dict[str, Any]:
    return {
        "model": original["model"],
        "input": original["messages"][0]["content"],
        "voice": original["audio"]["voice"],
        "response_format": original["audio"]["format"],
        **original["_speech"],
    }


async def receive(
    upstream: httpx.Response, mime: str, call: "ProviderCall"
) -> Response:
    if not call.delivery or not call.delivery.audio_format or not call.speech_adapter:
        raise ValueError
    fmt = call.delivery.audio_format
    raw = b"".join([part async for part in bounded(upstream)])
    raw = await call.speech_adapter.speech_audio(raw, mime, fmt, call.meter)
    if not raw or len(raw) > content_files.BYTES_LIMIT:
        raise ValueError
    if fmt == "wav":
        raw = await compute(finalize_wav, raw)
    encoded = await compute(base64.b64encode, raw)
    await content_files.worker(
        {"op": "extract", "files": [(fmt, encoded.decode("ascii"))]}
    )
    if call.meter:
        call.meter.observation.completed()
    return Response(
        raw,
        media_type=content_files.MEDIA[fmt],
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


def profile(caps: "Capabilities") -> "RequestProfile":
    from models.discovery import RequestProfile

    return RequestProfile(
        ("model", "input", "voice", "response_format", *caps.speech_options),
        (),
        False,
        False,
        (),
        (),
        ("text",),
        ("audio",),
        (),
        (),
        (),
        None,
        caps.speech_formats,
        caps.speech_speed if "speed" in caps.speech_options else None,
        caps.speech_voices,
    )

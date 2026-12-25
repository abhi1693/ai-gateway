"""Bounded speech-to-text uploads. Audio never enters chat messages or trace data."""

import re
from typing import TYPE_CHECKING, Any

import httpx
from concurrency.async_work import decode, json_response
from fastapi.responses import Response
from media import content_files
from protocols.contracts import unique_object
from providers.transport import bounded
from starlette.datastructures import FormData, UploadFile

if TYPE_CHECKING:
    from models.discovery import RequestProfile
    from providers.upstream import ProviderCall

MPEG_AUDIO_TYPE = "audio/mpeg"

PATH = "/v1/audio/transcriptions"
TRANSLATIONS = "/v1/audio/translations"
FORMATS = {
    "wav": "audio/wav",
    "mp3": MPEG_AUDIO_TYPE,
    "flac": "audio/flac",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "mpeg": MPEG_AUDIO_TYPE,
    "mpga": MPEG_AUDIO_TYPE,
    "ogg": "audio/ogg",
    "webm": "audio/webm",
    "aac": "audio/aac",
    "opus": "audio/opus",
}
MIME_EXTENSIONS = {v: k for k, v in reversed(FORMATS.items())} | {
    "audio/x-wav": "wav",
    "audio/x-m4a": "m4a",
    "audio/mp3": "mp3",
}


def _audio_extension(file: UploadFile) -> str:
    ext = (file.filename or "").lower().rpartition(".")[2]
    if ext not in FORMATS:
        ext = MIME_EXTENSIONS.get((file.content_type or "").lower(), "")
    if ext not in FORMATS:
        raise content_files.FileProblem("unsupported_audio_file")
    return ext


def fields(form: FormData) -> tuple[tuple[str, bytes, str], dict[str, Any]]:
    data = dict(form)
    if len(data) != len(form.multi_items()) or data.keys() - {
        "file",
        "model",
        "language",
        "response_format",
        "stream",
    }:
        raise content_files.FileProblem("unsupported_transcription_options")
    file = data.pop("file", None)
    if not isinstance(file, UploadFile) or not file.size:
        raise content_files.FileProblem("missing_audio_file")
    if file.size > content_files.BYTES_LIMIT:
        raise OverflowError
    ext = _audio_extension(file)
    model = data.get("model")
    if (
        not isinstance(model, str)
        or not model.strip()
        or len(model) > 512
        or not model.isprintable()
    ):
        raise ValueError
    if "language" in data and (
        not isinstance(data["language"], str)
        or not re.fullmatch("[a-z]{2,3}", data["language"])
    ):
        raise content_files.FileProblem("invalid_audio_language")
    fmt = data.pop("response_format", "json")
    if fmt not in ("json", "text") or data.pop("stream", "false") != "false":
        raise content_files.FileProblem("unsupported_transcription_options")
    return (
        ("audio." + ext, file.file.read(), FORMATS[ext]),
        {
            "model": model,
            "messages": [{"role": "user", "content": ""}],
            "_transcription": fmt,
            **({"language": data["language"]} if "language" in data else {}),
        },
    )


async def receive(
    upstream: httpx.Response, mime: str, call: "ProviderCall"
) -> Response:
    from protocols.chat_output import capture_usage

    if mime != "application/json":
        raise ValueError
    raw = b"".join([part async for part in bounded(upstream)])
    body = await decode(raw, object_pairs_hook=unique_object)
    if not isinstance(body, dict) or body.get("error"):
        raise ValueError
    if call.transcription_adapter is None:
        raise ValueError
    text = call.transcription_adapter.transcript(body)
    if not isinstance(text, str):
        raise TypeError
    capture_usage(body, call.meter)
    if call.meter:
        call.meter.observation.completed()
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if call.transcription_format == "text":
        return Response(text, media_type="text/plain", headers=headers)
    return await json_response({"text": text}, headers=headers, size=len(raw))


def profile(translation: bool = False) -> "RequestProfile":
    from models.discovery import RequestProfile

    return RequestProfile(
        (
            ("model", "file", "response_format")
            if translation
            else ("model", "file", "language", "response_format")
        ),
        (),
        False,
        False,
        (),
        (),
        ("audio",),
        ("text",),
        (),
        (),
        (),
        None,
        (),
    )

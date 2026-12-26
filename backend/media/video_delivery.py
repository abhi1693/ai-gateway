"""Bounded transport and file checks for authenticated video providers."""

import base64
import logging
from typing import TYPE_CHECKING, Any, Literal, overload

import httpx
from api import console
from concurrency.async_work import compute, decode
from media import content_files
from protocols.contracts import unique_object

if TYPE_CHECKING:
    from identity.token_policy import Meter

PATH = "/v1/videos"
LIMIT = 12 * 1024 * 1024
VIDEO_TYPES = {"video/mp4", "application/mp4", "application/octet-stream"}
CONTAINER_TYPES = VIDEO_TYPES | {"", "application/binary", "binary/octet-stream"}


class VideoError(Exception):
    def __init__(self, code: str, provider_status: int | None = None) -> None:
        self.code = code
        self.provider_status = provider_status


def _download_length(
    response: httpx.Response, mime: str, container_file: bool
) -> int | None:
    if mime not in (CONTAINER_TYPES if container_file else VIDEO_TYPES):
        console.event(
            logging.WARNING,
            event="video_delivery",
            stage="content_type",
            error="invalid_provider_file",
        )
        raise VideoError("invalid_provider_file")
    length = response.headers.get("content-length")
    if length is not None:
        if len(length) > 20 or not length.isdecimal():
            raise VideoError("invalid_provider_file")
        size = int(length)
        if size > LIMIT:
            raise VideoError("video_too_large")
        return size
    return None


async def _read_body(response: httpx.Response, *, download: bool) -> bytearray:
    body = bytearray()
    async for part in response.aiter_bytes():
        if len(body) + len(part) > (LIMIT if download else 256 * 1024):
            raise VideoError(
                "video_too_large" if download else "invalid_provider_response"
            )
        body.extend(part)
    return body


async def _download(
    response: httpx.Response, mime: str, container_file: bool, expected_size: int | None
) -> str:
    length = _download_length(response, mime, container_file)
    body = await _read_body(response, download=True)
    if (
        not body
        or (length is not None and len(body) != length)
        or (expected_size is not None and len(body) != expected_size)
    ):
        console.event(
            logging.WARNING,
            event="video_delivery",
            stage="length",
            size=len(body),
            error="invalid_provider_file",
        )
        raise VideoError("invalid_provider_file")
    console.event(
        logging.INFO, event="video_delivery", stage="received", size=len(body)
    )
    return await compute(lambda: base64.b64encode(body).decode("ascii"))


@overload
async def fetch(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    meter: "Meter|None",
    url: str,
    *,
    payload: bytes | None = None,
    download: Literal[False] = False,
    read_timeout: float = 90,
) -> dict[str, Any]: ...


@overload
async def fetch(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    meter: "Meter|None",
    url: str,
    *,
    download: Literal[True],
    container_file: bool = False,
    expected_size: int | None = None,
    read_timeout: float = 90,
) -> str: ...


async def fetch(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    meter: "Meter|None",
    url: str,
    *,
    payload: bytes | None = None,
    download: bool = False,
    container_file: bool = False,
    expected_size: int | None = None,
    read_timeout: float = 90,
) -> dict[str, Any] | str:
    # Always address the exact HTTPS provider URL. Never follow a redirect to
    # a CDN or send its bearer to a link supplied by a user or another origin.
    if meter and (error := await meter.recheck()):
        raise VideoError(error)
    client.cookies.clear()
    if meter and payload is not None and not meter.sent:
        meter.dispatch()
    async with client.stream(
        "POST" if payload is not None else "GET",
        url,
        content=payload,
        timeout=httpx.Timeout(read_timeout, connect=5),
        headers={
            **headers,
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        },
    ) as response:
        status = response.status_code
        if meter:
            meter.observation.provider_status = status
        if status not in ((200, 202) if payload is not None else (200,)):
            raise VideoError("provider_unavailable", status)
        if response.headers.get("content-encoding", "identity") != "identity":
            raise VideoError("unexpected_encoding")
        mime = (
            response.headers.get("content-type", "").partition(";")[0].strip().lower()
        )
        if download:
            return await _download(response, mime, container_file, expected_size)
        if mime != "application/json":
            raise VideoError("invalid_provider_response")
        body = await _read_body(response, download=False)
        data = await decode(body, object_pairs_hook=unique_object)
        if not isinstance(data, dict):
            raise VideoError("invalid_provider_response")
        return data


async def checked_clip(
    encoded: str, *, hosted: bool = False, options: dict[str, Any] | None = None
) -> dict[str, Any]:
    try:
        await content_files.worker(
            {"op": "check_video", "data": encoded, "options": options or {}}
            if hosted
            else {"op": "extract", "files": [["mp4", encoded]]}
        )
    except content_files.FileProblem as exc:
        console.event(
            logging.WARNING,
            event="video_delivery",
            stage="validation",
            error=console.label(str(exc)),
        )
        if str(exc) == "video_format_mismatch":
            raise VideoError(str(exc)) from None
        raise VideoError("invalid_provider_file") from None
    return await compute(content_files.media_part, "mp4", encoded)

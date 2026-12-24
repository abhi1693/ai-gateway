"""Opt-in native OpenRouter video generation, bound to the configured origin."""

import asyncio
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, TypedDict, TypeGuard

import httpx
from concurrency.async_work import compute
from config.settings import OPENROUTER_BASE as BASE
from media import content_files
from media.video_delivery import VideoError, checked_clip, fetch
from protocols.router_json import render

if TYPE_CHECKING:
    from identity.token_policy import Meter

VIDEOS = BASE + "/videos"
POLL_SECONDS = 15
PENDING = {"pending", "in_progress"}


def eligible(rows: Iterable[object]) -> Iterator[dict[str, Any]]:
    """The dedicated catalog also includes edit, upscale and audio-driven models."""

    def modes(items: object) -> list[object]:
        if not isinstance(items, list):
            return []
        return [i.get("type") if isinstance(i, dict) else i for i in items]

    for row in rows:
        if (
            isinstance(row, dict)
            and "text" in modes(row.get("input_modalities"))
            and "video" in modes(row.get("output_modalities"))
            and not any(
                mode != "text" for mode in row.get("required_input_modalities") or ()
            )
            and (not row.get("supported_tasks") or "generate" in row["supported_tasks"])
        ):
            yield row


class VideoControls(TypedDict):
    video_ratios: tuple[str, ...]
    video_durations: tuple[int, ...]


def controls(row: Mapping[str, object]) -> VideoControls:
    """Expose only typed, explicit choices. Drop provider-specific sentinel values."""

    def choices[T](key: str, valid: Callable[[object], TypeGuard[T]]) -> tuple[T, ...]:
        values = row.get(key)
        if not isinstance(values, list) or len(values) > 128:
            return ()
        return tuple(dict.fromkeys(v for v in values if valid(v)))

    return {
        "video_ratios": choices("supported_aspect_ratios", content_files.video_ratio),
        "video_durations": tuple(
            sorted(choices("supported_durations", content_files.video_duration))
        ),
    }


async def _poll_job(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    meter: "Meter|None",
    job_id: str,
    poll: str,
) -> dict[str, Any]:
    # The remote API only exposes status by GET. Space requests after each response.
    await asyncio.sleep(POLL_SECONDS)
    job = await fetch(client, headers, meter, poll)
    if job.get("id") != job_id or job.get("polling_url", poll) != poll:
        raise VideoError("invalid_provider_response")
    return job


async def generate(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    meter: "Meter|None",
    model: str,
    prompt: str,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Submit once. Only poll the provider-issued job and its authenticated content."""
    async with asyncio.timeout(900):
        body = {"model": model, "prompt": prompt}
        for key in ("aspect_ratio", "duration"):
            if options and key in options:
                body[key] = options[key]
        payload = await compute(render, body)
        job = await fetch(client, headers, meter, VIDEOS, payload=payload)
        job_id = job.get("id")
        if not isinstance(job_id, str) or not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,200}", job_id
        ):
            raise VideoError("invalid_provider_response")
        poll = VIDEOS + "/" + job_id
        if job.get("polling_url") != poll:
            raise VideoError("invalid_provider_response")
        while job.get("status") in PENDING:
            job = await _poll_job(client, headers, meter, job_id, poll)
        from protocols.chat_output import capture_usage

        capture_usage(job, meter)
        if job.get("status") != "completed":
            raise VideoError("video_generation_failed")
        if pricing := getattr(meter, "pricing", None):
            pricing.count("videos", 1)
            pricing.count("seconds", job.get("duration"))
        links = job.get("unsigned_urls")
        if (
            not isinstance(links, list)
            or not links
            or links[0] not in (poll + "/content?index=0", poll + "/content")
        ):
            raise VideoError("video_output_missing")
        encoded = await fetch(client, headers, meter, links[0], download=True)
        return await checked_clip(encoded)

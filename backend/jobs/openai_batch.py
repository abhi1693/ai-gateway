"""One isolated OpenAI Batch request per gateway job."""

import asyncio
import json
import re
import secrets
from contextlib import suppress
from typing import TYPE_CHECKING, Any

import httpx
from concurrency.async_work import compute, decode
from config.settings import OPENAI_BASE
from inference.execution import BATCH_TIMEOUT
from protocols.contracts import unique_object
from providers.transport import bounded

if TYPE_CHECKING:
    from identity.token_policy import Meter

ENDPOINT = "/v1/chat/completions"
POLL_SECONDS = 15


class BatchError(Exception):
    pass


def identifier(value: object, prefix: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        prefix + r"[-_][a-zA-Z0-9_-]{1,160}", value
    ):
        raise BatchError("invalid_batch_response")
    return value


async def generate(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    meter: "Meter",
    data: dict[str, Any],
) -> dict[str, Any]:
    async def request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        async with client.stream(
            method, OPENAI_BASE + path, headers=headers, **kwargs
        ) as response:
            response.raise_for_status()
            raw = b"".join([part async for part in bounded(response)])
            obj = await decode(raw, object_pairs_hook=unique_object)
            if not isinstance(obj, dict):
                raise BatchError("invalid_batch_response")
            return obj

    async def read(path: str) -> dict[str, Any]:
        # Retry only idempotent reads, bounded by the execution deadline.
        delay = POLL_SECONDS
        while True:
            try:
                return await request("GET", path)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429 and exc.response.status_code < 500:
                    raise
            except httpx.TransportError:
                pass
            await asyncio.sleep(delay)
            delay = min(120, 2 * delay)

    custom = secrets.token_hex(16)
    line = await compute(
        json.dumps,
        {"custom_id": custom, "method": "POST", "url": ENDPOINT, "body": data},
        allow_nan=False,
    )
    uploaded = await request(
        "POST",
        "/files",
        data={
            "purpose": "batch",
            "expires_after[anchor]": "created_at",
            "expires_after[seconds]": str(BATCH_TIMEOUT),
        },
        files={"file": ("job.jsonl", (line + "\n").encode(), "application/jsonl")},
    )
    file_id = identifier(uploaded.get("id"), "file")
    files = [file_id]
    batch_id = None
    terminal = False
    submitted = False
    try:
        if error := await meter.recheck():
            raise BatchError(error)
        meter.dispatch()
        submitted = True
        try:
            batch = await request(
                "POST",
                "/batches",
                json={
                    "input_file_id": file_id,
                    "completion_window": "24h",
                    "endpoint": ENDPOINT,
                    "output_expires_after": {
                        "anchor": "created_at",
                        "seconds": BATCH_TIMEOUT,
                    },
                },
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (400, 401, 403, 404, 413, 422, 429):
                submitted = False
                meter.sent = False
                raise BatchError("batch_rejected") from exc
            raise
        batch_id = identifier(batch.get("id"), "batch")
        meter.pricing.reference = batch_id
        while batch.get("status") in (
            "validating",
            "in_progress",
            "finalizing",
            "cancelling",
        ):
            await asyncio.sleep(POLL_SECONDS)
            batch = await read("/batches/" + batch_id)
            if batch.get("id") != batch_id:
                raise BatchError("invalid_batch_response")
        status = batch.get("status")
        if status not in ("completed", "failed", "expired", "cancelled"):
            raise BatchError("invalid_batch_response")
        terminal = True
        for key in ("output_file_id", "error_file_id"):
            if batch.get(key):
                files.append(identifier(batch[key], "file"))
        if status != "completed":
            raise BatchError("batch_" + status)
        if not batch.get("output_file_id"):
            raise BatchError("batch_failed")
        # A single JSON value also rejects additional output lines.
        result = await read("/files/" + batch["output_file_id"] + "/content")
        response = result.get("response")
        body = response.get("body") if isinstance(response, dict) else None
        if (
            result.get("custom_id") != custom
            or result.get("error")
            or not isinstance(response, dict)
            or response.get("status_code") != 200
            or not isinstance(body, dict)
        ):
            raise BatchError("invalid_batch_response")
        meter.observation.provider_status = 200
        return body
    finally:
        # Never replay creation or remove input while acceptance is uncertain.
        cleanup_errors = (
            httpx.HTTPError,
            ValueError,
            BatchError,
            RecursionError,
            OverflowError,
        )
        with suppress(TimeoutError):
            async with asyncio.timeout(5):
                if batch_id and not terminal:
                    with suppress(*cleanup_errors):
                        cancelled = await request(
                            "POST", "/batches/" + batch_id + "/cancel"
                        )
                        terminal = cancelled.get("status") == "cancelled"
                if terminal or not submitted:
                    for name in files:
                        with suppress(*cleanup_errors):
                            await request("DELETE", "/files/" + name)

"""One isolated OpenAI Batch request per gateway job."""

import asyncio
import json
import re
import secrets
from contextlib import suppress
from dataclasses import dataclass, field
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


@dataclass(slots=True, repr=False)
class _Batch:
    """Track one provider submission, including uncertain acceptance on cancellation."""

    client: httpx.AsyncClient
    headers: dict[str, str]
    files: list[str] = field(default_factory=list)
    batch_id: str | None = None
    submitted: bool = False
    terminal: bool = False

    async def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        async with self.client.stream(
            method, OPENAI_BASE + path, headers=self.headers, **kwargs
        ) as response:
            response.raise_for_status()
            raw = b"".join([part async for part in bounded(response)])
            obj = await decode(raw, object_pairs_hook=unique_object)
            if not isinstance(obj, dict):
                raise BatchError("invalid_batch_response")
            return obj

    async def read(self, path: str) -> dict[str, Any]:
        # Retry only idempotent reads, bounded by the execution deadline.
        delay = POLL_SECONDS
        while True:
            try:
                return await self.request("GET", path)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429 and exc.response.status_code < 500:
                    raise
            except httpx.TransportError:
                pass
            await asyncio.sleep(delay)
            delay = min(120, 2 * delay)

    async def upload(self, custom: str, data: dict[str, Any]) -> str:
        line = await compute(
            json.dumps,
            {"custom_id": custom, "method": "POST", "url": ENDPOINT, "body": data},
            allow_nan=False,
        )
        uploaded = await self.request(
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
        self.files.append(file_id)
        return file_id

    async def submit_and_wait(self, file_id: str, meter: "Meter") -> str:
        if error := await meter.recheck():
            raise BatchError(error)
        meter.dispatch()
        self.submitted = True
        try:
            batch = await self.request(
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
                self.submitted = False
                meter.sent = False
                raise BatchError("batch_rejected") from exc
            raise
        self.batch_id = identifier(batch.get("id"), "batch")
        meter.pricing.reference = self.batch_id
        return await self.wait_for_output(batch, self.batch_id)

    async def wait_for_output(self, batch: dict[str, Any], batch_id: str) -> str:
        while batch.get("status") in (
            "validating",
            "in_progress",
            "finalizing",
            "cancelling",
        ):
            await asyncio.sleep(POLL_SECONDS)
            batch = await self.read("/batches/" + batch_id)
            if batch.get("id") != batch_id:
                raise BatchError("invalid_batch_response")
        status = batch.get("status")
        if status not in ("completed", "failed", "expired", "cancelled"):
            raise BatchError("invalid_batch_response")
        self.terminal = True
        for key in ("output_file_id", "error_file_id"):
            if batch.get(key):
                self.files.append(identifier(batch[key], "file"))
        if status != "completed":
            raise BatchError("batch_" + status)
        output = batch.get("output_file_id")
        if not isinstance(output, str) or not output:
            raise BatchError("batch_failed")
        return output

    async def download(self, file_id: str, custom: str) -> dict[str, Any]:
        # A single JSON value also rejects additional output lines.
        result = await self.read("/files/" + file_id + "/content")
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
        return body

    async def cleanup(self) -> None:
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
                if self.batch_id and not self.terminal:
                    with suppress(*cleanup_errors):
                        cancelled = await self.request(
                            "POST", "/batches/" + self.batch_id + "/cancel"
                        )
                        self.terminal = cancelled.get("status") == "cancelled"
                if self.terminal or not self.submitted:
                    for name in self.files:
                        with suppress(*cleanup_errors):
                            await self.request("DELETE", "/files/" + name)


async def generate(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    meter: "Meter",
    data: dict[str, Any],
) -> dict[str, Any]:
    custom = secrets.token_hex(16)
    job = _Batch(client, headers)
    file_id = await job.upload(custom, data)
    try:
        output = await job.submit_and_wait(file_id, meter)
        body = await job.download(output, custom)
        meter.observation.provider_status = 200
        return body
    finally:
        await job.cleanup()

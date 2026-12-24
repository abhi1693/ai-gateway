"""Small helpers for cancellation-safe work and bounded CPU and local file I/O."""

import asyncio
import json
import site
import ssl
import sys
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any, TypedDict, Unpack

from anyio import CancelScope, CapacityLimiter, to_thread
from anyio.lowlevel import RunVar
from fastapi.responses import JSONResponse, Response
from protocols.router_json import DecodeOptions, loads, render

JSON_WORKERS = 2
if sys.version_info >= (3, 14):
    from concurrent.futures import InterpreterPoolExecutor

    # Each interpreter has its own GIL and import path. Start workers lazily.
    _json_pool = InterpreterPoolExecutor(
        JSON_WORKERS,
        initializer=site.addsitedir,
        initargs=(str(Path(__file__).resolve().parents[1]),),
        thread_name_prefix="router-json",
    )
else:
    from anyio import to_process

# Loading the trust store reads files. Do it once at process initialization.
TLS = ssl.create_default_context()
LARGE = 64 * 1024
ISOLATE = 2 * 1024**2


# DNS and asyncio's default executor remain available during bursts of schema
# validation or disk traffic. Limiters are independent for each event loop.
_limits: RunVar[dict[str, CapacityLimiter]] = RunVar("ai_gateway_limits")


def limits() -> dict[str, CapacityLimiter]:
    if (current := _limits.get(None)) is None:
        current = {
            "cpu": CapacityLimiter(4),
            "documents": CapacityLimiter(2),
            "file": CapacityLimiter(4),
            "json": CapacityLimiter(JSON_WORKERS),
        }
        _limits.set(current)
    return current


async def compute[T, **P](
    fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    return await to_thread.run_sync(
        partial(fn, *args, **kwargs), limiter=limits()["cpu"]
    )


async def sized_compute[T, **P](
    size: int | None, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run bounded JSON work inline when its wire size is known."""
    if size is not None and size < LARGE:
        return fn(*args, **kwargs)
    return await compute(fn, *args, **kwargs)


async def file_io[T, **P](
    fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    return await to_thread.run_sync(
        partial(fn, *args, **kwargs), limiter=limits()["file"]
    )


async def complete[T](operation: Awaitable[T]) -> T:
    """Propagate cancellation only after an irreversible operation has settled."""
    task = asyncio.ensure_future(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Defer repeated cancellation until the operation releases its resources.
        with CancelScope(shield=True):
            while not task.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(task)
        task.result()
        raise


async def _isolated[T, **P](
    fn: Callable[P, T], /, *args: P.args, **options: P.kwargs
) -> T:
    # Limit before serializing a multi-MiB argument. Keep the slot until
    # processing ends even when the caller disconnects.
    async with limits()["json"]:
        call = partial(fn, **options)
        if sys.version_info >= (3, 14):
            loop = asyncio.get_running_loop()
            return await complete(loop.run_in_executor(_json_pool, call, *args))
        else:
            return await complete(to_process.run_sync(call, *args))


async def decode(raw: bytes | str | bytearray, **options: Unpack[DecodeOptions]) -> Any:
    if len(raw) >= ISOLATE:
        return await _isolated(loads, raw, **options)
    return await sized_compute(len(raw), loads, raw, **options)


async def encode(value: object, size: int, *, allow_nan: bool = True) -> str:
    if size >= ISOLATE:
        return await _isolated(json.dumps, value, allow_nan=allow_nan)
    return await sized_compute(size, json.dumps, value, allow_nan=allow_nan)


class ResponseOptions(TypedDict, total=False):
    status_code: int
    headers: Mapping[str, str] | None


class Document(JSONResponse):
    """Keep parsed output for verification and tracing without a JSON round trip."""

    def __init__(
        self,
        data: object,
        *,
        encoded: bytes | None = None,
        **options: Unpack[ResponseOptions],
    ) -> None:
        self.data = data
        super().__init__(encoded if encoded is not None else data, **options)

    def render(self, content: object) -> bytes:
        if isinstance(content, bytes):
            return content
        return super().render(content)


async def json_response(
    data: object, *, size: int = 0, **options: Unpack[ResponseOptions]
) -> Document:
    if size >= ISOLATE:
        return Document(data, encoded=await _isolated(render, data), **options)
    return await compute(Document, data, **options)


async def unpack(response: Response) -> Any:
    if isinstance(response, Document):
        return response.data
    return await decode(bytes(response.body))

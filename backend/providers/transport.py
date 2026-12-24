"""Bounded provider response reads and recoverable discovery errors."""

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
from models.capabilities import Capabilities
from websockets.exceptions import WebSocketException

# Wire payloads vary by provider. Keep normalized catalog state separate.
type Payload = dict[str, Any]
type CapabilityMap = dict[str, Capabilities]
type FactMap = dict[str, dict[str, object]]
type Page = tuple[dict[str, str], object]

ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
    OSError,
    httpx.HTTPError,
    WebSocketException,
)


class CatalogError(ValueError):
    """Only locally defined messages may reach the workspace."""


async def bounded(
    response: httpx.Response, *, limit: int = 8 * 1024**2
) -> AsyncIterator[bytes]:
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise ValueError
        yield chunk


async def collect_pages(
    fetch: Callable[[str | None], Awaitable[Page]],
) -> dict[str, str]:
    """Merge validated pages and reject repeated or unbounded cursors."""
    models = {}
    cursor = None
    seen = set()
    for _ in range(100):
        batch, next_cursor = await fetch(cursor)
        models.update(batch)
        if not next_cursor:
            return models
        if not isinstance(next_cursor, str) or next_cursor in seen:
            raise ValueError
        cursor = next_cursor
        seen.add(cursor)
    raise ValueError

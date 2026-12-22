"""Bounded provider response reads and recoverable discovery errors."""

import httpx
from websockets.exceptions import WebSocketException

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


async def bounded(response, *, limit=8 * 1024**2):
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise ValueError
        yield chunk


async def collect_pages(fetch):
    """Merge validated pages and reject repeated or unbounded cursors."""
    models = {}
    cursor = None
    seen = set()
    for _ in range(100):
        batch, cursor = await fetch(cursor)
        models.update(batch)
        if not cursor:
            return models
        if not isinstance(cursor, str) or cursor in seen:
            raise ValueError
        seen.add(cursor)
    raise ValueError

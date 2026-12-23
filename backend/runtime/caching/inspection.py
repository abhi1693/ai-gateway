"""Owner-only inspection of retained responses, without going through replay."""

import asyncio
from contextlib import asynccontextmanager

import database as db
from async_work import compute
from fastapi import Depends, HTTPException, Path, Query, Request, Response
from settings import CacheID, Strict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from .config import Cache, Configuration
from .delivery import unpack
from .runtime import INVALID_RECORD, STORE_ERRORS
from .store import CachePage, InspectableStore

MISSING = "This cached response is no longer available."
UNAVAILABLE = "Cache inspection is unavailable."


class CachedAnswer(Strict):
    answers: list[str]


def answer_text(key, record, secret, trace):
    response, _ = unpack(record, key, secret)
    if response["source_trace"] != trace:
        raise ValueError("invalid_cache_reference")
    parts = {}
    for frame in response["frames"]:
        for choice in frame:
            part = choice["delta"] if "delta" in choice else choice["message"]
            parts.setdefault(choice["index"], []).append(part.get("content") or "")
    return CachedAnswer(answers=["".join(parts[i]) for i in sorted(parts)])


@asynccontextmanager
async def store_operation():
    try:
        async with asyncio.timeout(0.5):
            yield
    except STORE_ERRORS:
        raise HTTPException(503, UNAVAILABLE) from None


def install(api, require, engine, cache: Cache, path: str):
    session = Depends(require)

    async def inspector(s, owner, cid):
        row = await db.require_workspace(s, owner)
        connection = cache.connection(
            Configuration.model_validate(row.cache_config), cid
        )
        if not connection:
            raise HTTPException(404, "Cache not found.")
        store = cache.stores.get(connection.driver)
        if not isinstance(store, InspectableStore):
            raise HTTPException(503, UNAVAILABLE)
        return store, cache.limits(owner, cid, connection).bucket

    @api.get(path, operation_id="listCacheEntries")
    async def entries(
        cid: CacheID,
        response: Response,
        offset: int = Query(0, ge=0),
        limit: int = Query(10, ge=1, le=100),
        search: str = Query("", max_length=128),
        user=session,
    ) -> CachePage:
        response.headers["Cache-Control"] = "no-store"
        async with AsyncSession(engine) as s:
            store, bucket = await inspector(s, user["owner"], cid)
        async with store_operation():
            return await store.list_entries(bucket, offset, limit, search)

    @api.get(path + "/{trace}", operation_id="getCachedAnswer")
    async def answer(
        cid: CacheID,
        request: Request,
        response: Response,
        trace: str = Path(pattern=r"^[0-9a-f]{32}$"),
        user=session,
    ) -> CachedAnswer:
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        owner = user["owner"]
        async with AsyncSession(engine) as s:
            store, bucket = await inspector(s, owner, cid)
            async with store_operation():
                found = await store.peek(bucket, trace)
            if not found:
                raise HTTPException(404, MISSING)
            # Resolve the original signing key without storing it in the cache.
            secret = await s.scalar(
                select(db.ApiToken.digest)
                .join(db.RequestLog, db.RequestLog.token_id == db.ApiToken.id)
                .where(
                    db.RequestLog.trace_id == trace,
                    db.RequestLog.owner == owner,
                    db.ApiToken.owner == owner,
                    db.ApiToken.issued_to == user["identity"],
                )
            )
        if not secret:
            raise HTTPException(404, MISSING)
        try:
            key, record = found
            result = await compute(answer_text, key, record, secret, trace)
        except INVALID_RECORD:
            raise HTTPException(404, MISSING) from None
        # An entry can be cleared, replaced or expire while the answer is decoded.
        current = await require(request)
        if current["owner"] != owner or current["identity"] != user["identity"]:
            raise HTTPException(404, MISSING)
        async with store_operation():
            if await store.peek(bucket, trace) != found:
                raise HTTPException(404, MISSING)
        return result

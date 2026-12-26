"""Token-scoped batch membership and encrypted, short-lived input files."""

import hmac
import json
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, overload

from api import queue_pages
from concurrency.async_work import compute
from costs import journal
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import func, tuple_
from sqlalchemy.ext.asyncio import AsyncSession as SQLAlchemySession
from sqlalchemy.orm import defer
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar
from storage import database as db
from storage import job_store as store
from storage.database import BatchInput
from storage.database import InferenceJob as Job

if TYPE_CHECKING:
    from identity.token_policy import Meter


type Payload = dict[str, Any]
type BatchItem = tuple[str, Payload, str, dict[str, str]]


def file_binding(row: BatchInput) -> bytes:
    return json.dumps([row.id, row.scope, row.owner, row.token_id]).encode() + b"\n"


async def save_file(meter: "Meter", raw: bytes) -> BatchInput:
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await store.authorize(session, meter, read=False)
        return await add_file(session, meter, raw)


async def add_file(session: AsyncSession, meter: "Meter", raw: bytes) -> BatchInput:
    row = BatchInput(
        payload=b"",  # Bound to the new row below before it enters the session.
        size_bytes=len(raw),
        id="file-" + secrets.token_hex(16),
        owner=meter.owner,
        token_id=meter.identifier,
        scope=journal.scope(meter),
        created=time.time(),
    )
    row.payload = await compute(db.cipher().encrypt, file_binding(row) + raw)
    count = (
        await session.exec(
            select(func.count())
            .select_from(BatchInput)
            .where(
                col(BatchInput.owner) == meter.owner,
                col(BatchInput.created) > time.time() - store.RETENTION_SECONDS,
            )
        )
    ).one()
    if count >= 20:
        raise HTTPException(429, "batch_file_limit")
    session.add(row)
    return row


def file_id(identifier: str) -> str:
    if not re.fullmatch("file-[0-9a-f]{32}", identifier):
        raise HTTPException(404, "file_not_found")
    return identifier


def visible_files(meter: "Meter") -> SelectOfScalar[BatchInput]:
    return select(BatchInput).where(
        col(BatchInput.owner) == meter.owner,
        col(BatchInput.token_id) == meter.identifier,
        col(BatchInput.scope) == journal.scope(meter),
        col(BatchInput.created) > time.time() - store.RETENTION_SECONDS,
    )


async def find_file(
    session: AsyncSession, query: SelectOfScalar[BatchInput], identifier: str
) -> BatchInput:
    row = (
        await session.exec(query.where(col(BatchInput.id) == file_id(identifier)))
    ).first()
    if row is None:
        raise HTTPException(404, "file_not_found")
    return row


def describe_file(row: BatchInput, size: int) -> dict[str, Any]:
    return {
        "id": row.id,
        "object": "file",
        "purpose": "batch",
        "bytes": size,
        "filename": "batch.jsonl",
        "created_at": int(row.created),
        "expires_at": int(row.created + store.RETENTION_SECONDS),
        "status": "processed",
    }


async def file_metadata(
    meter: "Meter", params: Mapping[str, str], identifier: str | None = None
) -> Payload:
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await store.authorize(session, meter)
        query = visible_files(meter).options(defer(db.attribute(BatchInput.payload)))
        if identifier is not None:
            rows: Sequence[BatchInput] = [await find_file(session, query, identifier)]
            more = False
        else:
            if params.get("purpose", "batch") != "batch":
                raise HTTPException(400, "invalid_batch_file")
            rows, more = await queue_pages.page(
                session,
                query,
                BatchInput,
                params,
                identifier=file_id,
                missing="file_not_found",
                maximum=10000,
            )
    data = []
    for row in rows:
        size = row.size_bytes
        if size is None:
            # Pre-046 uploads expire naturally. Read only one legacy file at a time.
            size = len(await input_file(meter, row.id))
        data.append(describe_file(row, size))
    return data[0] if identifier is not None else queue_pages.listing(data, more)


@overload
async def input_file(
    meter: "Meter", identifier: str, *, remove: Literal[False] = False
) -> bytes: ...
@overload
async def input_file(
    meter: "Meter", identifier: str, *, remove: Literal[True]
) -> None: ...
async def input_file(
    meter: "Meter", identifier: str, *, remove: bool = False
) -> bytes | None:
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await store.authorize(session, meter, read=not remove)
        row = await find_file(session, visible_files(meter), identifier)
        if remove:
            await session.delete(row)
            return None
    try:
        plain = await compute(db.cipher().decrypt, row.payload)
    except InvalidToken:
        raise HTTPException(503, "batch_file_unavailable") from None
    prefix = file_binding(row)
    if not plain.startswith(prefix):
        raise HTTPException(503, "batch_file_unavailable")
    return plain[len(prefix) :]


def prepare(
    meter: "Meter",
    items: Sequence[BatchItem],
    key: str | None,
    ttl: float,
    file_id: str | None,
    *,
    prefix: str = "batch",
) -> list[Job]:
    group = prefix + "_" + secrets.token_hex(16)
    jobs = []
    for i, (custom, body, target, headers) in enumerate(items):
        dedupe = (
            hmac.digest(key.encode(), f"{prefix}:{i}".encode(), "sha256").hex()
            if key
            else None
        )
        job = store.prepare(meter, body, headers, dedupe, ttl, target)
        job.group_id = group
        meta = json.dumps([i, len(items), custom, file_id]).encode()
        job.group_item = store.encrypt(job, "group:" + group, meta)
        job.fingerprint = hmac.digest(
            meter.digest.encode(), job.fingerprint.encode() + meta, "sha256"
        ).hex()
        jobs.append(job)
    return jobs


def _group_query(
    meter: "Meter", identifier: str | None, prefix: str, *, write: bool
) -> SelectOfScalar[Job]:
    query = store.scoped(meter).where(
        col(Job.group_id).startswith(prefix + "_", autoescape=True)
    )
    if identifier is None:
        latest = (
            query.with_only_columns(col(Job.group_id))
            .group_by(col(Job.group_id))
            .order_by(func.max(col(Job.created)).desc())
            .limit(20)
        )
        query = query.where(col(Job.group_id).in_(latest))
    else:
        query = query.where(col(Job.group_id) == identifier)
    if write:
        query = query.with_for_update()
    return query.order_by(col(Job.created).desc())


def _apply_group_action(rows: list[Job], *, cancel: bool, remove: bool) -> None:
    if remove:
        if any(store.describe(job)["status"] in store.PENDING for job in rows):
            raise HTTPException(409, "batch_in_progress")
        for job in rows:
            store.cancel_or_erase(job, time.time())
            job.group_id = job.group_item = job.request = job.response = None
    if cancel:
        for job in rows:
            if job.status in store.PENDING:
                store.cancel_or_erase(job, time.time())


async def groups(
    meter: "Meter",
    identifier: str | None = None,
    *,
    cancel: bool = False,
    prefix: str = "batch",
    remove: bool = False,
) -> list[Job]:
    if identifier is not None and not re.fullmatch(
        prefix + "_[0-9a-f]{32}", identifier
    ):
        raise HTTPException(404, "batch_not_found")
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await store.authorize(session, meter, read=not (cancel or remove))
        query = _group_query(meter, identifier, prefix, write=cancel or remove)
        rows = list(await session.exec(query))
        if identifier and not rows:
            raise HTTPException(404, "batch_not_found")
        _apply_group_action(rows, cancel=cancel, remove=remove)
        return rows


def _batch_item(
    job: Job, group: str, now: float
) -> tuple[int, int, str | None, Payload]:
    if job.group_item is None:
        raise HTTPException(503, "batch_unavailable")
    try:
        metadata = json.loads(store.decrypt(job, "group:" + group, job.group_item))
    except (InvalidToken, ValueError):
        raise HTTPException(503, "batch_unavailable") from None
    if not isinstance(metadata, list) or len(metadata) != 4:
        raise HTTPException(503, "batch_unavailable")
    index, total, custom, file_id = metadata
    if (
        not isinstance(index, int)
        or isinstance(index, bool)
        or not isinstance(total, int)
        or isinstance(total, bool)
        or not 0 <= index < total
        or not isinstance(custom, str)
        or not (file_id is None or isinstance(file_id, str))
    ):
        raise HTTPException(503, "batch_unavailable")
    view = store.describe(job, now=now)
    item: Payload = {"custom_id": custom, "job_id": job.id, "status": view["status"]}
    if "error" in view:
        item["error"] = view["error"]
    elif view["status"] in ("cancelled", "expired"):
        item["error"] = {
            "code": "job_" + view["status"],
            "status": 409 if view["status"] == "cancelled" else 410,
        }
    return index, total, file_id, item


def describe(rows: Sequence[Job]) -> Payload:
    indexed: list[tuple[int, Payload]] = []
    now = time.time()
    if not rows or rows[0].group_id is None:
        raise HTTPException(503, "batch_unavailable")
    group = rows[0].group_id
    for job in rows:
        index, total, file_id, item = _batch_item(job, group, now)
        indexed.append((index, item))
    items = [item for _, item in sorted(indexed)]
    states = [item["status"] for item in items]
    completed = states.count("succeeded")
    pending = sum(s in store.PENDING for s in states)
    failed = total - completed - pending
    status = "completed"
    if "cancelling" in states:
        status = "cancelling"
    elif pending:
        status = "in_progress"
    elif "cancelled" in states:
        status = "cancelled"
    elif "expired" in states or len(items) < total:
        status = "expired"
    return {
        "id": group,
        "object": "batch",
        "endpoint": "/v1/chat/completions",
        "input_file_id": file_id,
        "status": status,
        "processing": "batch" if rows[0].batch else "standard",
        "created_at": int(min(j.created for j in rows)),
        "request_counts": {"total": total, "completed": completed, "failed": failed},
        "output_file_id": "file-out-" + group if not pending and completed else None,
        "error_file_id": (
            "file-err-" + group
            if not pending and any("error" in i for i in items)
            else None
        ),
        "items": items,
    }


async def page(
    meter: "Meter", prefix: str, limit: int, cursor: str | None, before: bool
) -> tuple[list[list[Job]], bool]:
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await store.authorize(session, meter)
        query = store.scoped(meter).where(
            col(Job.group_id).startswith(prefix + "_", autoescape=True)
        )
        stamp = func.max(col(Job.created))
        keys = query.with_only_columns(col(Job.group_id)).group_by(col(Job.group_id))
        if cursor:
            point = await session.scalar(
                query.with_only_columns(stamp).where(col(Job.group_id) == cursor)
            )
            if point is None:
                raise HTTPException(404, "batch_not_found")
            pair = tuple_(stamp, col(Job.group_id))
            keys = keys.having(
                pair > (point, cursor) if before else pair < (point, cursor)
            )
        order = (
            (stamp, col(Job.group_id))
            if before
            else (stamp.desc(), col(Job.group_id).desc())
        )
        page_keys = await SQLAlchemySession.execute(
            session, keys.order_by(*order).limit(limit + 1)
        )
        ids = page_keys.scalars().all()
        rows = await session.exec(query.where(col(Job.group_id).in_(ids[:limit])))
        groups: dict[str | None, list[Job]] = {key: [] for key in ids[:limit]}
        for row in rows:
            groups[row.group_id].append(row)
        values = [v for v in groups.values() if v]
        return (values[::-1] if before else values), len(ids) > limit

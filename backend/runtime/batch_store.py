"""Token-scoped batch membership and encrypted, short-lived input files."""

import hmac
import json
import re
import secrets
import time
from typing import TYPE_CHECKING, Any

import database as db
import job_store as store
import journal
import queue_pages
from async_work import compute
from cryptography.fernet import InvalidToken
from database import BatchInput
from database import InferenceJob as Job
from fastapi import HTTPException
from sqlalchemy import func, tuple_
from sqlalchemy.orm import defer
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar

if TYPE_CHECKING:
    from token_policy import Meter


def file_binding(row: BatchInput) -> bytes:
    return json.dumps([row.id, row.scope, row.owner, row.token_id]).encode() + b"\n"


async def save_file(meter, raw):
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await store.authorize(session, meter, read=False)
        return await add_file(session, meter, raw)


async def add_file(session: AsyncSession, meter: "Meter", raw: bytes) -> BatchInput:
    row = BatchInput(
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


def file_id(identifier):
    if not re.fullmatch("file-[0-9a-f]{32}", identifier):
        raise HTTPException(404, "file_not_found")
    return identifier


def visible_files(meter):
    return select(BatchInput).where(
        BatchInput.owner == meter.owner,
        BatchInput.token_id == meter.identifier,
        BatchInput.scope == journal.scope(meter),
        BatchInput.created > time.time() - store.RETENTION_SECONDS,
    )


async def find_file(session, query, identifier):
    row = (
        await session.exec(query.where(BatchInput.id == file_id(identifier)))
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


async def file_metadata(meter, params, identifier=None):
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await store.authorize(session, meter)
        query = visible_files(meter).options(defer(BatchInput.payload))
        if identifier is not None:
            rows = [await find_file(session, query, identifier)]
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


async def input_file(meter, identifier, *, remove=False):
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


def prepare(meter, items, key, ttl, file_id, *, prefix="batch"):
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


async def groups(meter, identifier=None, *, cancel=False, prefix="batch", remove=False):
    if identifier is not None and not re.fullmatch(
        prefix + "_[0-9a-f]{32}", identifier
    ):
        raise HTTPException(404, "batch_not_found")
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await store.authorize(session, meter, read=not (cancel or remove))
        query = store.scoped(meter).where(
            Job.group_id.startswith(prefix + "_", autoescape=True)
        )
        if identifier is None:
            latest = (
                query.with_only_columns(col(Job.group_id))
                .group_by(col(Job.group_id))
                .order_by(func.max(Job.created).desc())
                .limit(20)
            )
            query = query.where(Job.group_id.in_(latest))
        else:
            query = query.where(Job.group_id == identifier)
        if cancel or remove:
            query = query.with_for_update()
        rows = list(await session.exec(query.order_by(Job.created.desc())))
        if identifier and not rows:
            raise HTTPException(404, "batch_not_found")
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
        return rows


def describe(rows):
    items = []
    now = time.time()
    group = rows[0].group_id
    for job in rows:
        try:
            index, total, custom, file_id = json.loads(
                store.decrypt(job, "group:" + group, job.group_item)
            )
        except InvalidToken:
            raise HTTPException(503, "batch_unavailable") from None
        view = store.describe(job, now=now)
        item = {"custom_id": custom, "job_id": job.id, "status": view["status"]}
        if "error" in view:
            item["error"] = view["error"]
        elif view["status"] in ("cancelled", "expired"):
            item["error"] = {
                "code": "job_" + view["status"],
                "status": 409 if view["status"] == "cancelled" else 410,
            }
        items.append((index, item))
    items = [item for _, item in sorted(items)]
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
        "error_file_id": "file-err-" + group
        if not pending and any("error" in i for i in items)
        else None,
        "items": items,
    }


async def page(meter, prefix, limit, cursor, before):
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await store.authorize(session, meter)
        query = store.scoped(meter).where(
            Job.group_id.startswith(prefix + "_", autoescape=True)
        )
        stamp = func.max(Job.created)
        keys = query.with_only_columns(col(Job.group_id)).group_by(col(Job.group_id))
        if cursor:
            point = await session.scalar(
                query.with_only_columns(stamp).where(Job.group_id == cursor)
            )
            if point is None:
                raise HTTPException(404, "batch_not_found")
            pair = tuple_(stamp, Job.group_id)
            keys = keys.having(
                pair > (point, cursor) if before else pair < (point, cursor)
            )
        order = (stamp, Job.group_id) if before else (stamp.desc(), Job.group_id.desc())
        assert isinstance(keys, SelectOfScalar)
        ids = (await session.exec(keys.order_by(*order).limit(limit + 1))).all()
        rows = await session.exec(query.where(Job.group_id.in_(ids[:limit])))
        groups = {key: [] for key in ids[:limit]}
        for row in rows:
            groups[row.group_id].append(row)
        values = [v for v in groups.values() if v]
        return (values[::-1] if before else values), len(ids) > limit

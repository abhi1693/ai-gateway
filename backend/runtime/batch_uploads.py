"""Short-lived multipart JSONL uploads for the shared batch file store."""

import asyncio
import hashlib
import json
import re
import secrets
import time
from contextlib import asynccontextmanager

import batch_store
import database as db
import job_store
import response_store as store
import uploads
from async_work import compute
from chat_protocol import bounded_body, is_json_request
from content_files import WIRE_LIMIT
from contracts import unique_object
from cryptography.fernet import InvalidToken
from database import StoredResponse as Record
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func
from sqlmodel import select
from starlette.datastructures import UploadFile

PATH = "/v1/uploads"
RESOURCE = PATH + "/{upload_id}"
LIMIT = 65536


def require(ok):
    if not ok:
        raise HTTPException(400, "invalid_upload")


def result(data):
    return JSONResponse(data, headers=store.PRIVATE)


def part_data(form):
    part = form.get("data")
    require(len(form.multi_items()) == 1 and isinstance(part, UploadFile))
    raw = part.file.read()
    require(raw)
    return raw


async def read(request, *, part=False):
    try:
        async with asyncio.timeout(15):
            if part:
                require(
                    request.headers.get("content-type", "")
                    .split(";")[0]
                    .strip()
                    .lower()
                    == "multipart/form-data"
                )
                return await uploads.multipart(
                    request.headers,
                    bounded_body(request, WIRE_LIMIT),
                    part_data,
                    max_files=1,
                )
            require(is_json_request(request))
            raw = b"".join([chunk async for chunk in bounded_body(request, LIMIT)])
            data = json.loads(raw, object_pairs_hook=unique_object)
            require(isinstance(data, dict))
            return data
    except OverflowError:
        raise HTTPException(413, "request_too_large") from None
    except (ValueError, TimeoutError, RecursionError):
        raise HTTPException(400, "invalid_upload") from None


@asynccontextmanager
async def transaction(meter):
    async with (
        db.AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await job_store.authorize(session, meter, read=False)
        yield session


async def pending(session, meter, key):
    if not re.fullmatch("upload_[a-f0-9]{32}", key):
        raise HTTPException(404, "upload_not_found")
    row = await session.scalar(
        select(Record).where(*store.visible(meter, key)).with_for_update()
    )
    if row is None:
        raise HTTPException(404, "upload_not_found")
    try:
        return row, json.loads(store.decrypt(row))
    except InvalidToken:
        raise HTTPException(503, "upload_unavailable") from None


def assemble(rows, ids, expected, checksum, validate):
    try:
        chunks = {row.id: store.decrypt(row) for row in rows}
    except InvalidToken:
        raise HTTPException(503, "upload_unavailable") from None
    require(chunks.keys() == set(ids))
    raw = b"".join(chunks[key] for key in ids)
    require(len(raw) == expected)
    if checksum is not None:
        require(
            isinstance(checksum, str)
            and hashlib.md5(raw, usedforsecurity=False).hexdigest() == checksum.lower()
        )
    try:
        validate(raw)
    except (ValueError, RecursionError):
        raise HTTPException(400, "invalid_batch_file") from None
    return raw


def install(api, endpoint, validate):
    @api.post(PATH, max_body_size=LIMIT)
    @endpoint
    async def create(request: Request):
        data = await read(request)
        require(
            data.keys() == {"filename", "purpose", "bytes", "mime_type"}
            and data["purpose"] == "batch"
        )
        name = data["filename"]
        require(
            isinstance(name, str)
            and re.fullmatch(r"[^/\\\x00-\x1f]{1,249}\.jsonl", name, re.IGNORECASE)
        )
        require(
            data["mime_type"]
            in (
                "application/jsonl",
                "application/x-ndjson",
                "application/json",
                "text/jsonl",
                "text/plain",
                "application/octet-stream",
            )
        )
        require(type(data["bytes"]) is int and 0 < data["bytes"] <= WIRE_LIMIT)
        meter = request.scope["token_meter"]
        row = store.new_row(meter, "upload_" + secrets.token_hex(16))
        now = int(time.time())
        row.expires = now + 3600
        view = {
            "id": row.id,
            "object": "upload",
            "created_at": now,
            "expires_at": row.expires,
            "status": "pending",
            "filename": name,
            "purpose": "batch",
            "bytes": data["bytes"],
        }
        row.payload = store.encrypt(row, [view, {}])
        async with transaction(meter) as session:
            count = await session.scalar(
                select(func.count())
                .select_from(Record)
                .where(
                    Record.owner == meter.owner,
                    Record.id.startswith("upload_", autoescape=True),
                    Record.expires > now,
                )
            )
            if count >= 20:
                raise HTTPException(429, "upload_limit")
            session.add(row)
        return result(view)

    @api.post(RESOURCE + "/parts", max_body_size=WIRE_LIMIT)
    @endpoint
    async def add_part(request: Request, upload_id: str):
        raw = await read(request, part=True)
        meter = request.scope["token_meter"]
        part = store.new_row(meter, "part_" + secrets.token_hex(16))
        part.payload = await compute(db.cipher().encrypt, store.prefix(part) + raw)
        async with transaction(meter) as session:
            row, (view, parts) = await pending(session, meter, upload_id)
            require(
                len(parts) < 100 and sum(parts.values()) + len(raw) <= view["bytes"]
            )
            part.expires = row.expires
            session.add(part)
            parts[part.id] = len(raw)
            row.payload = store.encrypt(row, [view, parts])
        return result(
            {
                "id": part.id,
                "object": "upload.part",
                "created_at": int(time.time()),
                "upload_id": upload_id,
            }
        )

    @api.post(RESOURCE + "/complete", max_body_size=LIMIT)
    @api.post(RESOURCE + "/cancel", max_body_size=LIMIT)
    @endpoint
    async def finish(request: Request, upload_id: str):
        cancel = request.url.path.endswith("/cancel")
        data = None if cancel else await read(request)
        meter = request.scope["token_meter"]
        async with transaction(meter) as session:
            row, (view, parts) = await pending(session, meter, upload_id)
            if not cancel:
                ids = data.get("part_ids")
                require(
                    not data.keys() - {"part_ids", "md5"}
                    and isinstance(ids, list)
                    and len(ids) == len(parts)
                    and all(isinstance(i, str) for i in ids)
                    and set(ids) == parts.keys()
                )
                rows = (
                    await session.exec(
                        select(Record).where(Record.id.in_(parts.keys()))
                    )
                ).all()
                raw = await compute(
                    assemble, rows, ids, view["bytes"], data.get("md5"), validate
                )
                file = await batch_store.add_file(session, meter, raw)
                view["file"] = batch_store.describe_file(file, len(raw))
            await session.exec(delete(Record).where(Record.id.in_([row.id, *parts])))
            view["status"] = "cancelled" if cancel else "completed"
        return result(view)

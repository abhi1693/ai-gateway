"""Short-lived multipart JSONL uploads for the shared batch file store."""

import asyncio
import hashlib
import json
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from functools import partial
from typing import TYPE_CHECKING, Any

from concurrency.async_work import compute
from cryptography.fernet import InvalidToken
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from media import uploads
from media.content_files import WIRE_LIMIT
from protocols.chat_protocol import bounded_body, is_json_request, read_bounded_body
from protocols.contracts import unique_object
from sqlalchemy import delete, func
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.datastructures import FormData, UploadFile
from storage import batch_store
from storage import database as db
from storage import job_store
from storage import response_store as store
from storage.database import StoredResponse as Record

if TYPE_CHECKING:
    from identity.token_policy import Meter

type Payload = dict[str, Any]
type Validate = Callable[[bytes], object]
type Handler = Callable[..., Awaitable[Response]]

PATH = "/v1/uploads"
RESOURCE = PATH + "/{upload_id}"
LIMIT = 65536


def require(ok: object) -> None:
    if not ok:
        raise HTTPException(400, "invalid_upload")


def result(data: Payload) -> JSONResponse:
    return JSONResponse(data, headers=store.PRIVATE)


def part_data(form: FormData) -> bytes:
    part = form.get("data")
    if len(form.multi_items()) != 1 or not isinstance(part, UploadFile):
        raise HTTPException(400, "invalid_upload")
    raw = part.file.read()
    require(raw)
    return raw


async def read_part(request: Request) -> bytes:
    try:
        async with asyncio.timeout(15):
            require(
                request.headers.get("content-type", "").split(";")[0].strip().lower()
                == "multipart/form-data"
            )
            return await uploads.multipart(
                request.headers,
                bounded_body(request, WIRE_LIMIT),
                part_data,
                max_files=1,
            )
    except OverflowError:
        raise HTTPException(413, "request_too_large") from None
    except (ValueError, TimeoutError, RecursionError):
        raise HTTPException(400, "invalid_upload") from None


async def read_metadata(request: Request) -> bytes:
    # Cancellation ignores the payload, but the limit must be enforced before
    # the transaction deletes the upload and its parts.
    try:
        async with asyncio.timeout(15):
            return await read_bounded_body(request, LIMIT)
    except OverflowError:
        raise HTTPException(413, "request_too_large") from None
    except TimeoutError:
        raise HTTPException(400, "invalid_upload") from None


def parse_metadata(request: Request, raw: bytes) -> Payload:
    require(is_json_request(request))
    try:
        data = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise HTTPException(400, "invalid_upload") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "invalid_upload")
    return data


@asynccontextmanager
async def transaction(meter: "Meter") -> AsyncIterator[AsyncSession]:
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await job_store.authorize(session, meter, read=False)
        yield session


def _upload_state(row: Record) -> tuple[Payload, dict[str, int]]:
    try:
        view, parts = json.loads(store.decrypt(row))
    except (InvalidToken, ValueError, TypeError, RecursionError):
        raise HTTPException(503, "upload_unavailable") from None
    if (
        not isinstance(view, dict)
        or view.get("id") != row.id
        or type(view.get("bytes")) is not int
        or not 0 < view["bytes"] <= WIRE_LIMIT
        or not isinstance(parts, dict)
        or not all(
            re.fullmatch("part_[a-f0-9]{32}", key) and type(size) is int and size > 0
            for key, size in parts.items()
        )
    ):
        raise HTTPException(503, "upload_unavailable")
    return view, parts


async def pending(
    session: AsyncSession, meter: "Meter", key: str
) -> tuple[Record, tuple[Payload, dict[str, int]]]:
    if not re.fullmatch("upload_[a-f0-9]{32}", key):
        raise HTTPException(404, "upload_not_found")
    row = (
        await session.exec(
            select(Record).where(*store.visible(meter, key)).with_for_update()
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "upload_not_found")
    return row, _upload_state(row)


def ordered_part_ids(data: Payload, parts: dict[str, int]) -> list[str]:
    ids = data.get("part_ids")
    if (
        data.keys() - {"part_ids", "md5"}
        or not isinstance(ids, list)
        or len(ids) != len(parts)
        or not all(isinstance(i, str) for i in ids)
        or set(ids) != parts.keys()
    ):
        raise HTTPException(400, "invalid_upload")
    return ids


def assemble(
    rows: Sequence[Record],
    ids: list[str],
    expected: int,
    checksum: object,
    validate: Validate,
) -> bytes:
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


def install(
    api: FastAPI, endpoint: Callable[[Handler], Handler], validate: Validate
) -> None:
    # Only multipart part uploads need the larger wire limit.
    post_metadata = partial(api.post, max_body_size=LIMIT)
    post_part = partial(api.post, max_body_size=WIRE_LIMIT)

    oversized = {"description": "The request exceeds the upload size limit."}
    missing = {"description": "The pending upload was not found or has expired."}
    unavailable = {"description": "The stored upload is unavailable."}

    @post_metadata(
        PATH,
        responses={
            400: {"description": "Invalid batch upload metadata."},
            413: oversized,
            429: {"description": "The pending upload limit was reached."},
        },
    )
    @endpoint
    async def create(request: Request) -> JSONResponse:
        data = parse_metadata(request, await read_metadata(request))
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
        view: Payload = {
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
            count = (
                await session.exec(
                    select(func.count())
                    .select_from(Record)
                    .where(
                        col(Record.owner) == meter.owner,
                        col(Record.id).startswith("upload_", autoescape=True),
                        col(Record.expires) > now,
                    )
                )
            ).one()
            if count >= 20:
                raise HTTPException(429, "upload_limit")
            session.add(row)
        return result(view)

    @post_part(
        RESOURCE + "/parts",
        responses={
            404: missing,
            413: oversized,
            503: unavailable,
            400: {
                "description": "The file part is invalid or exceeds the declared upload size."
            },
        },
    )
    @endpoint
    async def add_part(request: Request, upload_id: str) -> JSONResponse:
        raw = await read_part(request)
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

    @post_metadata(
        RESOURCE + "/complete",
        responses={
            404: missing,
            413: oversized,
            503: unavailable,
            400: {"description": "The parts, checksum or batch file are invalid."},
        },
    )
    @post_metadata(
        RESOURCE + "/cancel", responses={404: missing, 413: oversized, 503: unavailable}
    )
    @endpoint
    async def finish(request: Request, upload_id: str) -> JSONResponse:
        cancel = request.url.path.endswith("/cancel")
        raw_metadata = await read_metadata(request)
        data = None if cancel else parse_metadata(request, raw_metadata)
        meter = request.scope["token_meter"]
        async with transaction(meter) as session:
            row, (view, parts) = await pending(session, meter, upload_id)
            if data is not None:
                ids = ordered_part_ids(data, parts)
                rows = (
                    await session.exec(
                        select(Record).where(col(Record.id).in_(parts.keys()))
                    )
                ).all()
                raw = await compute(
                    assemble, rows, ids, view["bytes"], data.get("md5"), validate
                )
                file = await batch_store.add_file(session, meter, raw)
                view["file"] = batch_store.describe_file(file, len(raw))
            await session.exec(
                delete(Record).where(col(Record.id).in_([row.id, *parts]))
            )
            view["status"] = "cancelled" if cancel else "completed"
        return result(view)

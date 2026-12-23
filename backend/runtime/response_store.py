"""Short-lived encrypted Responses API results, independent of provider storage."""

import json
import re
import secrets
import time

import database as db
import job_store
import journal
from async_work import compute
from chat_protocol import failure
from cryptography.fernet import InvalidToken
from database import StoredResponse
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from router_json import render
from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select

PRIVATE = {"Cache-Control": "no-store", "X-Should-Retry": "false"}


def identifier():
    return "resp_" + secrets.token_hex(16)


def prefix(row):
    return (
        json.dumps(["response", row.id, row.owner, row.token_id, row.scope]).encode()
        + b"\n"
    )


def encrypt(row, body):
    return db.cipher().encrypt(prefix(row) + render(body))


def decrypt(row):
    data = db.cipher().decrypt(row.payload)
    tag = prefix(row)
    if not data.startswith(tag):
        raise InvalidToken
    return data[len(tag) :]


async def save(meter, body):
    row = StoredResponse(
        id=body["id"],
        owner=meter.owner,
        token_id=meter.identifier,
        scope=journal.scope(meter),
        expires=time.time() + job_store.RETENTION_SECONDS,
    )
    row.payload = await compute(encrypt, row, body)
    try:
        async with db.AsyncSession(meter.engine) as session, session.begin():
            await job_store.authorize(session, meter, read=False)
            session.add(row)
    except (HTTPException, SQLAlchemyError):
        return False
    return True


def visible(meter, response_id):
    return (
        StoredResponse.id == response_id,
        StoredResponse.owner == meter.owner,
        StoredResponse.token_id == meter.identifier,
        StoredResponse.scope == journal.scope(meter),
        StoredResponse.expires > time.time(),
    )


def install(api, endpoint):
    @api.get("/v1/responses/{response_id}")
    @api.delete("/v1/responses/{response_id}")
    @endpoint
    async def resource(request: Request, response_id: str):
        if not re.fullmatch("resp_[a-f0-9]{32}", response_id):
            return failure(404, "response_not_found")
        if request.query_params:
            return failure(400, "unsupported_response_options")
        meter = request.scope["token_meter"]
        remove = request.method == "DELETE"
        async with (
            db.AsyncSession(meter.engine, expire_on_commit=False) as session,
            session.begin(),
        ):
            await job_store.authorize(session, meter, read=not remove)
            if remove:
                query = (
                    delete(StoredResponse)
                    .where(*visible(meter, response_id))
                    .returning(StoredResponse.id)
                )
                if not await session.scalar(query):
                    return failure(404, "response_not_found")
                return JSONResponse(
                    {"id": response_id, "object": "response.deleted", "deleted": True},
                    headers=PRIVATE,
                )
            row = await session.scalar(
                select(StoredResponse).where(*visible(meter, response_id))
            )
        if row is None:
            return failure(404, "response_not_found")
        try:
            data = await compute(decrypt, row)
        except InvalidToken:
            return failure(503, "response_unavailable")
        # Permissions, expiry and deletion may have changed during decryption.
        async with db.AsyncSession(meter.engine) as session, session.begin():
            await job_store.authorize(session, meter)
            if not await session.scalar(
                select(StoredResponse.id).where(*visible(meter, response_id))
            ):
                return failure(404, "response_not_found")
        return Response(data, media_type="application/json", headers=PRIVATE)

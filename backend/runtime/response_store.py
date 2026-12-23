"""Short-lived encrypted responses and conversations scoped to gateway credentials."""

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
from sqlalchemy import delete, update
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


def new_row(meter, key):
    return StoredResponse(
        id=key,
        owner=meter.owner,
        token_id=meter.identifier,
        scope=journal.scope(meter),
        expires=time.time() + job_store.RETENTION_SECONDS,
    )


async def commit(meter, body=None, conversation=None):
    if body is not None:
        saved = new_row(meter, body["id"])
        saved.payload = await compute(encrypt, saved, body)
    if conversation:
        row = conversation.row
        payload = await compute(conversation.pack)
    async with db.AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter, read=False)
        if conversation:
            if row.payload is None:
                row.payload = payload
                session.add(row)
            else:
                # Compare the encrypted snapshot without locking during inference.
                query = (
                    update(StoredResponse)
                    .where(
                        *visible(meter, row.id), StoredResponse.payload == row.payload
                    )
                    .values(
                        payload=payload,
                        expires=time.time() + job_store.RETENTION_SECONDS,
                    )
                    .returning(StoredResponse.id)
                )
                if not await session.scalar(query):
                    raise HTTPException(409, "conversation_changed")
        if body is not None:
            session.add(saved)


async def save(meter, body, stored_id, conversation):
    if stored_id:
        body.update(id=stored_id, store=True)
    try:
        if conversation:
            body["conversation"] = {"id": conversation.row.id}
            conversation.complete(body["output"])
        await commit(meter, body if stored_id else None, conversation)
    except HTTPException as exc:
        return failure(exc.status_code, exc.detail)
    except SQLAlchemyError:
        return failure(503, "response_storage_unavailable")
    return None


def visible(meter, response_id):
    return (
        StoredResponse.id == response_id,
        StoredResponse.owner == meter.owner,
        StoredResponse.token_id == meter.identifier,
        StoredResponse.scope == journal.scope(meter),
        StoredResponse.expires > time.time(),
    )


async def remove(meter, key, kind):
    async with db.AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter, read=False)
        query = (
            delete(StoredResponse)
            .where(*visible(meter, key))
            .returning(StoredResponse.id)
        )
        if not await session.scalar(query):
            raise HTTPException(404, kind + "_not_found")
    return JSONResponse(
        {"id": key, "object": kind + ".deleted", "deleted": True}, headers=PRIVATE
    )


async def load(meter, key, kind):
    async with (
        db.AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await job_store.authorize(session, meter)
        row = await session.scalar(select(StoredResponse).where(*visible(meter, key)))
    if row is None:
        raise HTTPException(404, kind + "_not_found")
    try:
        data = await compute(decrypt, row)
    except InvalidToken:
        raise HTTPException(503, kind + "_unavailable") from None
    # Permissions, expiry and deletion may have changed during decryption.
    async with db.AsyncSession(meter.engine) as session, session.begin():
        await job_store.authorize(session, meter)
        if not await session.scalar(
            select(StoredResponse.id).where(*visible(meter, key))
        ):
            raise HTTPException(404, kind + "_not_found")
    return row, data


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
        if request.method == "DELETE":
            return await remove(meter, response_id, "response")
        _, data = await load(meter, response_id, "response")
        return Response(data, media_type="application/json", headers=PRIVATE)

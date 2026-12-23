"""Workspace chat history. No prompt, attachment or title in the request journal."""

import hmac
import json
import time
from typing import Annotated, Literal

import database as db
from async_work import compute
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import Field
from router_json import render
from settings import EncryptionSettings, Strict
from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

Chat = db.PlaygroundChat
Turn = db.PlaygroundTurn
Message = db.PlaygroundMessage
Identifier = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Status = Literal["running", "completed", "failed", "cancelled", "interrupted"]
# A killed process cannot finish its turn. This exceeds the maximum alias deadline.
STALE = 3660


class ChatSummary(Strict):
    id: str
    title: str
    updated: float
    head: str
    turns: int


class ChatHistory(Strict):
    items: list[ChatSummary]
    more: bool


class TurnCache(Strict):
    status: Literal["HIT", "MISS", "COALESCED", "REFRESH", "BYPASS"]
    reason: str | None = None


class ChatDetail(Strict):
    chat: ChatSummary
    number: int
    token_id: str
    status: Status
    created: float
    duration_ms: int | None
    first_token_ms: int | None
    http_status: int | None
    request_id: str | None
    trace_id: str | None
    cache: TurnCache | None = None
    request: dict
    response: dict | None


class RenameChat(Strict):
    title: str = Field(min_length=1, max_length=120)


class SendChat(Strict):
    revision: int
    token_id: str = Field(min_length=1, max_length=80)
    turn_id: Identifier
    chat_id: Identifier | None = None
    head: Identifier | None = None
    request: dict
    validate_only: bool = False
    bypass_response_cache: bool = False


def binding(owner, chat, purpose, key):
    return render(["playground", owner, chat, purpose, key]) + b"\n"


def seal(cipher, owner, chat, purpose, key, value):
    return cipher.encrypt(binding(owner, chat, purpose, key) + render(value))


def unseal(cipher, owner, chat, purpose, key, value):
    raw = cipher.decrypt(value)
    prefix = binding(owner, chat, purpose, key)
    if not hmac.compare_digest(prefix, raw[: len(prefix)]):
        raise InvalidToken
    return json.loads(raw[len(prefix) :])


def title_for(messages):
    for message in messages:
        if message["role"] != "user":
            continue
        text = message["content"]
        if isinstance(text, list):
            text = " ".join(
                part.get("text", "") for part in text if part.get("type") == "text"
            )
        if text.strip():
            return " ".join(text.split())[:80]
    return "New chat"


def prepare(owner, chat, body):
    # Scope equality to this one chat. Re-sending a long thread should not
    # store another copy of all prior uploads with every new answer.
    key = EncryptionSettings().credential_encryption_key.get_secret_value().encode()
    cipher = db.cipher()
    ids = []
    blocks = {}
    field = "input" if "input" in body.request else "messages"
    for message in body.request[field]:
        raw = render(message)
        identifier = hmac.digest(
            key, binding(owner, chat, "lookup", "") + raw, "sha256"
        ).hex()
        ids.append(identifier)
        if identifier not in blocks:
            blocks[identifier] = {
                "id": identifier,
                "chat": chat,
                "content": cipher.encrypt(
                    binding(owner, chat, "message", identifier) + raw
                ),
            }
    request = seal(
        cipher,
        owner,
        chat,
        "request",
        [body.turn_id, body.token_id],
        {**body.request, field: ids},
    )
    title = seal(cipher, owner, chat, "title", "", title_for(body.request[field]))
    return request, list(blocks.values()), title


def summary(cipher, row):
    return ChatSummary(
        id=row.id,
        title=unseal(cipher, row.owner, row.id, "title", "", row.title),
        updated=row.updated,
        head=row.head,
        turns=row.turns,
    )


def owned(owner, identifier):
    return select(Chat).where(Chat.id == identifier, Chat.owner == owner)


async def get_chat(s, owner, identifier, *, lock=False):
    query = owned(owner, identifier)
    if lock:
        query = query.with_for_update()
    chat = (await s.exec(query)).first()
    if not chat:
        raise HTTPException(404, "Conversation not found.")
    return chat


async def start(engine, owner, body, request_id):
    # The browser can recover a first turn even if it disconnects before
    # receiving response headers. IDs never confer access to a conversation.
    chat_id = body.chat_id or body.turn_id
    request, blocks, title = await compute(prepare, owner, chat_id, body)
    now = time.time()
    try:
        async with AsyncSession(engine) as s, s.begin():
            if body.chat_id:
                chat = await get_chat(s, owner, chat_id, lock=True)
                if chat.head != body.head:
                    raise HTTPException(
                        409,
                        "This chat changed in another tab. Reopen it before sending.",
                    )
                current = (
                    await s.exec(
                        select(Turn.status, Turn.created).where(
                            Turn.chat == chat_id, Turn.id == chat.head
                        )
                    )
                ).one()
                if current.status == "running" and current.created + STALE > now:
                    raise HTTPException(
                        409, "This conversation already has a running request."
                    )
                chat.head = body.turn_id
                chat.turns += 1
                chat.updated = now
            else:
                if body.head:
                    raise HTTPException(400, "Select the conversation before sending.")
                chat = Chat(
                    id=chat_id,
                    owner=owner,
                    head=body.turn_id,
                    title=title,
                    turns=1,
                    updated=now,
                )
                s.add(chat)
            await s.flush()
            await s.exec(
                insert(Message)
                .values(blocks)
                .on_conflict_do_nothing(index_elements=["id"])
            )
            number = chat.turns
            s.add(
                Turn(
                    id=body.turn_id,
                    chat=chat_id,
                    number=number,
                    token_id=body.token_id,
                    created=now,
                    status="running",
                    request=request,
                    request_id=request_id,
                )
            )
    except IntegrityError:
        raise HTTPException(
            409,
            "This submission is already recorded or the workspace changed. Check chat history.",
        ) from None
    return chat_id, number


async def finish(engine, owner, chat, body, request_id, response, **fields):
    turn_id = body.id if isinstance(body, Turn) else body.turn_id

    def encrypt():
        return seal(
            db.cipher(),
            owner,
            chat,
            "response",
            [turn_id, body.token_id],
            response,
        )

    encrypted = await compute(encrypt) if response is not None else None
    async with AsyncSession(engine) as s, s.begin():
        # A tab can delete the chat before delivery finishes. The old response
        # must not attach to a new submission even if the client reuses its IDs.
        saved = await s.exec(
            update(Turn)
            .where(
                Turn.id == turn_id,
                Turn.chat == chat,
                Turn.request_id == request_id,
                Turn.status == "running",
                Turn.chat.in_(select(Chat.id).where(Chat.owner == owner)),
            )
            .values(response=encrypted, **fields)
            .returning(Turn.id)
        )
        return saved.first() is not None


async def history(engine, owner, offset, limit):
    async with AsyncSession(engine) as s:
        rows = (
            await s.exec(
                select(Chat)
                .where(Chat.owner == owner)
                .order_by(Chat.updated.desc(), Chat.id.desc())
                .offset(offset)
                .limit(limit + 1)
            )
        ).all()

    def read():
        cipher = db.cipher()
        return ChatHistory(
            items=[summary(cipher, c) for c in rows[:limit]], more=len(rows) > limit
        )

    return await compute(read)


async def job_duration(engine, owner, token_id, response_id):
    """Measure from enqueue through completion, independent of the next browser visit."""
    job = db.InferenceJob
    async with AsyncSession(engine) as session:
        seconds = await session.scalar(
            select(job.finished - job.created).where(
                job.id == response_id.removeprefix("resp_bg_"),
                job.group_id == response_id,
                job.owner == owner,
                job.token_id == token_id,
            )
        )
    return round(seconds * 1000) if seconds is not None else None


async def detail(engine, owner, identifier, number=None, *, refresh=None):
    async with AsyncSession(engine) as s:
        chat = await get_chat(s, owner, identifier)
        # Return only the cache decision for this turn. Old turns and chats
        # whose traces have expired remain readable without a journal entry.
        log = db.RequestLog
        row = (
            await s.exec(
                select(Turn, log.data["cache"])
                .outerjoin(
                    log,
                    (log.trace_id == Turn.trace_id)
                    & (log.owner == owner)
                    & (log.token_id == Turn.token_id),
                )
                .where(Turn.chat == chat.id, Turn.number == (number or chat.turns))
            )
        ).first()
        if not row:
            raise HTTPException(404, "Conversation turn not found.")
        turn, cache = row
        key = [turn.id, turn.token_id]
        request = await compute(
            lambda: unseal(db.cipher(), owner, chat.id, "request", key, turn.request)
        )
        field = "input" if "input" in request else "messages"
        pieces = (
            await s.exec(
                select(Message).where(
                    Message.chat == chat.id, Message.id.in_(request[field])
                )
            )
        ).all()

    response = (
        await compute(
            lambda: unseal(db.cipher(), owner, chat.id, "response", key, turn.response)
        )
        if turn.response
        else None
    )
    if refresh and turn.status == "running" and request.get("background") and response:
        response = await refresh(turn, response)

    def read():
        cipher = db.cipher()
        messages = {
            item.id: unseal(cipher, owner, chat.id, "message", item.id, item.content)
            for item in pieces
        }
        if not all(k in messages for k in request[field]):
            raise InvalidToken
        request[field] = [messages[k] for k in request[field]]

        status = turn.status
        if status == "running" and turn.created + STALE <= time.time():
            status = "interrupted"
        return render(
            ChatDetail(
                chat=summary(cipher, chat),
                token_id=turn.token_id,
                number=turn.number,
                created=turn.created,
                status=status,
                duration_ms=turn.duration_ms,
                first_token_ms=turn.first_token_ms,
                http_status=turn.http_status,
                request_id=turn.request_id,
                trace_id=turn.trace_id,
                cache=cache,
                request=request,
                response=response,
            ).model_dump()
        )

    return await compute(read)


async def rename(engine, owner, identifier, title):
    if not title.strip():
        raise HTTPException(422, "Enter a conversation title.")
    encrypted = await compute(
        lambda: seal(db.cipher(), owner, identifier, "title", "", title.strip())
    )
    async with AsyncSession(engine) as s, s.begin():
        chat = await get_chat(s, owner, identifier, lock=True)
        chat.title = encrypted


async def remove(engine, owner, identifier):
    async with AsyncSession(engine) as s, s.begin():
        item = await s.exec(
            delete(Chat)
            .where(Chat.owner == owner, Chat.id == identifier)
            .returning(Chat.id)
        )
        if item.first() is None:
            raise HTTPException(404, "Conversation not found.")

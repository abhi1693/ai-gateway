"""Workspace chat history. No prompt, attachment or title in the request journal."""

import hmac
import json
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal, Required, TypedDict, Unpack

from concurrency.async_work import compute
from config.settings import EncryptionSettings, Strict
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from protocols.router_json import render
from pydantic import Field, TypeAdapter
from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar
from storage import database as db

Chat = db.PlaygroundChat
Turn = db.PlaygroundTurn
Message = db.PlaygroundMessage
Identifier = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Status = Literal["running", "completed", "failed", "cancelled", "interrupted"]
_STATUS = TypeAdapter(Status)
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
    request: dict[str, Any]
    response: dict[str, Any] | None


class RenameChat(Strict):
    title: str = Field(min_length=1, max_length=120)


class SendChat(Strict):
    revision: int
    token_id: str = Field(min_length=1, max_length=80)
    turn_id: Identifier
    chat_id: Identifier | None = None
    head: Identifier | None = None
    request: dict[str, Any]
    validate_only: bool = False
    bypass_response_cache: bool = False


type Key = str | list[str]
type Payload = dict[str, Any]


def binding(owner: str, chat: str, purpose: str, key: Key) -> bytes:
    return render(["playground", owner, chat, purpose, key]) + b"\n"


def seal(
    cipher: Fernet, owner: str, chat: str, purpose: str, key: Key, value: object
) -> bytes:
    return cipher.encrypt(binding(owner, chat, purpose, key) + render(value))


def unseal(
    cipher: Fernet, owner: str, chat: str, purpose: str, key: Key, value: bytes
) -> Any:
    raw = cipher.decrypt(value)
    prefix = binding(owner, chat, purpose, key)
    if not hmac.compare_digest(prefix, raw[: len(prefix)]):
        raise InvalidToken
    return json.loads(raw[len(prefix) :])


def title_for(messages: list[Payload]) -> str:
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


def prepare(
    owner: str, chat: str, body: SendChat
) -> tuple[bytes, list[Payload], bytes]:
    # Scope equality to this one chat. Re-sending a long thread should not
    # store another copy of all prior uploads with every new answer.
    key = (
        EncryptionSettings.from_env()
        .credential_encryption_key.get_secret_value()
        .encode()
    )
    cipher = db.cipher()
    ids = []
    blocks: dict[str, Payload] = {}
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


def summary(cipher: Fernet, row: Chat) -> ChatSummary:
    return ChatSummary(
        id=row.id,
        title=unseal(cipher, row.owner, row.id, "title", "", row.title),
        updated=row.updated,
        head=row.head,
        turns=row.turns,
    )


def owned(owner: str, identifier: str, author: str | None) -> SelectOfScalar[Chat]:
    # An omitted author matches only chats that have none, never everyone's.
    return select(Chat).where(
        col(Chat.id) == identifier,
        col(Chat.owner) == owner,
        col(Chat.author).is_not_distinct_from(author),
    )


async def get_chat(
    s: AsyncSession,
    owner: str,
    identifier: str,
    *,
    author: str | None = None,
    lock: bool = False,
) -> Chat:
    query = owned(owner, identifier, author)
    if lock:
        query = query.with_for_update()
    chat = (await s.exec(query)).first()
    if not chat:
        raise HTTPException(404, "Conversation not found.")
    return chat


async def start(
    engine: AsyncEngine,
    owner: str,
    body: SendChat,
    request_id: str,
    *,
    author: str | None = None,
) -> tuple[str, int]:
    # The browser can recover a first turn even if it disconnects before
    # receiving response headers. IDs never confer access to a conversation.
    chat_id = body.chat_id or body.turn_id
    request, blocks, title = await compute(prepare, owner, chat_id, body)
    now = time.time()
    try:
        async with AsyncSession(engine) as s, s.begin():
            if body.chat_id:
                chat = await get_chat(s, owner, chat_id, author=author, lock=True)
                if chat.head != body.head:
                    raise HTTPException(
                        409,
                        "This chat changed in another tab. Reopen it before sending.",
                    )
                status, created = (
                    await s.exec(
                        select(Turn.status, Turn.created).where(
                            col(Turn.chat) == chat_id, col(Turn.id) == chat.head
                        )
                    )
                ).one()
                if status == "running" and created + STALE > now:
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
                    author=author,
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


class TurnFields(TypedDict, total=False):
    status: Required[Status]
    duration_ms: int | None
    first_token_ms: int | None
    trace_id: str | None
    http_status: int | None


async def finish(
    engine: AsyncEngine,
    owner: str,
    chat: str,
    body: SendChat | Turn,
    request_id: str | None,
    response: Payload | None,
    **fields: Unpack[TurnFields],
) -> bool:
    turn_id = body.id if isinstance(body, Turn) else body.turn_id

    def encrypt() -> bytes:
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
                col(Turn.id) == turn_id,
                col(Turn.chat) == chat,
                col(Turn.request_id) == request_id,
                col(Turn.status) == "running",
                col(Turn.chat).in_(select(Chat.id).where(col(Chat.owner) == owner)),
            )
            .values(response=encrypted, **fields)
            .returning(col(Turn.id))
        )
        return saved.first() is not None


async def history(
    engine: AsyncEngine,
    owner: str,
    offset: int,
    limit: int,
    *,
    author: str | None = None,
) -> ChatHistory:
    async with AsyncSession(engine) as s:
        rows = (
            await s.exec(
                select(Chat)
                .where(
                    col(Chat.owner) == owner,
                    col(Chat.author).is_not_distinct_from(author),
                )
                .order_by(col(Chat.updated).desc(), col(Chat.id).desc())
                .offset(offset)
                .limit(limit + 1)
            )
        ).all()

    def read() -> ChatHistory:
        cipher = db.cipher()
        return ChatHistory(
            items=[summary(cipher, c) for c in rows[:limit]], more=len(rows) > limit
        )

    return await compute(read)


async def job_duration(
    engine: AsyncEngine, owner: str, token_id: str, response_id: str
) -> int | None:
    """Measure from enqueue through completion, independent of the next browser visit."""
    job = db.InferenceJob
    async with AsyncSession(engine) as session:
        seconds = await session.scalar(
            select(col(job.finished) - col(job.created)).where(
                col(job.id) == response_id.removeprefix("resp_bg_"),
                col(job.group_id) == response_id,
                col(job.owner) == owner,
                col(job.token_id) == token_id,
            )
        )
    return round(seconds * 1000) if seconds is not None else None


async def detail(
    engine: AsyncEngine,
    owner: str,
    identifier: str,
    number: int | None = None,
    *,
    author: str | None = None,
    refresh: Callable[[Turn, Payload], Awaitable[Payload]] | None = None,
) -> bytes:
    async with AsyncSession(engine) as s:
        chat = await get_chat(s, owner, identifier, author=author)
        # Return only the cache decision for this turn. Old turns and chats
        # whose traces have expired remain readable without a journal entry.
        log = db.RequestLog
        row = (
            await s.exec(
                select(Turn, col(log.data)["cache"])
                .outerjoin(
                    log,
                    (col(log.trace_id) == Turn.trace_id)
                    & (col(log.owner) == owner)
                    & (col(log.token_id) == Turn.token_id),
                )
                .where(
                    col(Turn.chat) == chat.id,
                    col(Turn.number) == (number or chat.turns),
                )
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
                    col(Message.chat) == chat.id, col(Message.id).in_(request[field])
                )
            )
        ).all()

    encrypted = turn.response
    response = (
        await compute(
            lambda: unseal(db.cipher(), owner, chat.id, "response", key, encrypted)
        )
        if encrypted
        else None
    )
    if refresh and turn.status == "running" and request.get("background") and response:
        response = await refresh(turn, response)

    def read() -> bytes:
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
                status=_STATUS.validate_python(status),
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


async def rename(
    engine: AsyncEngine,
    owner: str,
    identifier: str,
    title: str,
    *,
    author: str | None = None,
) -> None:
    if not title.strip():
        raise HTTPException(422, "Enter a conversation title.")
    encrypted = await compute(
        lambda: seal(db.cipher(), owner, identifier, "title", "", title.strip())
    )
    async with AsyncSession(engine) as s, s.begin():
        chat = await get_chat(s, owner, identifier, author=author, lock=True)
        chat.title = encrypted


async def remove(
    engine: AsyncEngine, owner: str, identifier: str, *, author: str | None = None
) -> None:
    async with AsyncSession(engine) as s, s.begin():
        item = await s.exec(
            delete(Chat)
            .where(
                col(Chat.owner) == owner,
                col(Chat.id) == identifier,
                col(Chat.author).is_not_distinct_from(author),
            )
            .returning(col(Chat.id))
        )
        if item.first() is None:
            raise HTTPException(404, "Conversation not found.")

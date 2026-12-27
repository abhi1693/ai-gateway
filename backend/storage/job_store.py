"""PostgreSQL inference queue. Never hold a transaction while running a job."""

import hmac
import json
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy
from costs import journal
from costs import messages as cost_messages
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from media import content_files
from protocols.router_json import render
from sqlalchemy import case, delete, func, or_, tuple_, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.orm import aliased, defer
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar
from storage import database as db
from storage.database import InferenceJob as Job

if TYPE_CHECKING:
    from identity.token_policy import Meter

PENDING = ("queued", "running", "cancelling")
LEASE_SECONDS = 45
RETENTION_SECONDS = 86400
SUMMARY = select(Job).options(
    defer(db.attribute(Job.request)), defer(db.attribute(Job.response))
)


def binding(job: Job, purpose: str) -> bytes:
    fields = [
        "inference",
        purpose,
        job.owner,
        job.token_id,
        job.scope,
        job.id,
        job.dedupe,
    ]
    # Bind private results to the author without changing ordinary job payloads.
    if job.playground_author is not None:
        fields.append(job.playground_author)
    return json.dumps(fields).encode() + b"\n"


def encrypt(job: Job, purpose: str, data: bytes) -> bytes:
    return db.cipher().encrypt(binding(job, purpose) + data)


def decrypt(job: Job, purpose: str, value: bytes) -> bytes:
    prefix = binding(job, purpose)
    plain = db.cipher().decrypt(value)
    if not hmac.compare_digest(prefix, plain[: len(prefix)]):
        raise InvalidToken
    return plain[len(prefix) :]


def unpack(job: Job) -> tuple[dict[str, Any], bytes]:
    if job.request is None:
        raise InvalidToken
    headers, body = json.loads(decrypt(job, "request", job.request))
    return headers, json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


def is_response(job: Job) -> bool:
    return job.group_id == "resp_bg_" + job.id


def parse_result(raw: bytes) -> dict[str, Any]:
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise TypeError("Expected a stored response object")
    return body


def result_bytes(job: Job, encrypted: bytes) -> bytes:
    """Join the visible transcript at read time without duplicating sensitive input."""
    raw = decrypt(job, "response", encrypted)
    result = parse_result(raw)
    if not job.request or is_response(job):
        return raw
    try:
        _, body = json.loads(decrypt(job, "request", job.request))
    except InvalidToken:
        # Previously completed results may outlive readable restart input.
        return raw
    result["job_id"] = job.id
    result["requested_output"] = body.get("output_file", {}).get("format") or next(
        (kind for kind in body.get("modalities", []) if kind != "text"),
        "text" if "modalities" in body else "auto",
    )
    if body.get("include_input", True):
        result["input_messages"] = content_files.history(body["messages"], body)
        result["web_search_requested"] = "web_search_options" in body
    return render(result)


def _reply_message(result: object) -> dict[str, Any]:
    """Validate retained output before using it as input to another paid call."""
    match result:
        case {"choices": [{"message": dict() as message}, *_]}:
            audio = message.get("audio")
            if audio is None or isinstance(audio, dict):
                return message
    raise HTTPException(503, "job_input_unavailable")


def follow_up(
    job: Job, encrypted: bytes, content: str, search_query: str | None = None
) -> tuple[dict[str, Any], bytes]:
    """Rebuild context only under the same active token and current grants."""
    if is_response(job):
        raise HTTPException(400, "unsupported_job_operation")
    if not job.request:
        raise HTTPException(410, "job_input_unavailable")
    headers, body = json.loads(decrypt(job, "request", job.request))
    result = json.loads(decrypt(job, "response", encrypted))
    message = _reply_message(result)
    if (
        "image" in body.get("modalities", ())
        and message.get("images")
        and any(
            part.get("type") in ("image_url", "file")
            for turn in body["messages"]
            if isinstance(turn["content"], list)
            for part in turn["content"]
        )
    ):
        # A text follow-up would resend the previous source and omit the result.
        raise HTTPException(400, "image_edit_requires_new_job")
    text = message.get("content") or (message.get("audio") or {}).get("transcript")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(400, "job_reply_unavailable")
    options = body.get("web_search_options", {})
    if search_query is not None:
        if options.get("provider") != "searxng":
            raise HTTPException(400, "invalid_request")
        options["query"] = search_query
    elif "query" in options:
        raise HTTPException(400, "search_query_required")
    body["messages"].extend(
        [{"role": "assistant", "content": text}, {"role": "user", "content": content}]
    )
    return headers, render(body)


def prepare(
    meter: "Meter",
    body: dict[str, Any],
    headers: dict[str, Any],
    dedupe: str | None,
    ttl: float,
    target: str,
    restart_of: str | None = None,
) -> Job:
    # Never store the bearer, client idempotency key, cookies or arbitrary headers.
    canonical = json.dumps([headers, body], ensure_ascii=False, sort_keys=True).encode()
    now = time.time()
    job = Job(
        id=secrets.token_hex(16),
        owner=meter.owner,
        token_id=meter.identifier,
        playground_author=meter.playground_author,
        target=target,
        video_options=(
            body.get("video", {}) if "video" in body.get("modalities", ()) else None
        ),
        batch=headers.get("x-ai-processing") == "batch",
        restart_of=restart_of,
        scope=journal.scope(meter),
        dedupe=dedupe or secrets.token_hex(32),
        fingerprint=hmac.digest(meter.digest.encode(), canonical, "sha256").hex(),
        status="queued",
        created=now,
        deadline=now + ttl,
        available=now,
    )
    # Keep a stable conversation across follow-ups. Generate the default
    # after fingerprinting so idempotent submissions still match.
    if "/" not in target:
        headers = {"x-ai-session": job.id, **headers}
    raw = json.dumps(
        [headers, body], ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    job.request = encrypt(job, "request", raw)
    return job


def _error_view(job: Job) -> dict[str, Any]:
    error: dict[str, Any] = {"code": job.error_code, "status": job.http_status}
    error.update(cost_messages.explanation(job.error_code, job.cost_reason))
    if job.provider_status is not None:
        error["provider_status"] = job.provider_status
    if job.provider_error:
        error["provider_error"] = job.provider_error
    return error


def describe(job: Job, *, now: float | None = None) -> dict[str, Any]:
    if now is None:
        now = time.time()
    view: dict[str, Any] = {
        "id": job.id,
        "object": "inference.job",
        "status": job.status,
        "created_at": int(job.created),
        "start_by": int(job.deadline),
    }
    for key, value in (
        ("started_at", job.started),
        ("finished_at", job.finished),
        ("expires_at", job.expires),
    ):
        if value is not None:
            view[key] = int(value)
    if job.status == "queued" and job.deadline <= now:
        view.update(
            status="expired", error={"code": "job_queue_timeout", "status": 410}
        )
    if job.status == "succeeded" and (job.expires is None or job.expires <= now):
        view["status"] = "expired"
    if job.batch:
        view["processing"] = "batch"
    if job.trace_id:
        view["trace_id"] = job.trace_id
    if job.error_code and "error" not in view:
        view["error"] = _error_view(job)
    return view


async def authorize(
    session: AsyncSession, meter: "Meter", *, read: bool = True
) -> None:
    _, error = await meter.authorized(session, read=read)
    if error:
        raise HTTPException(409 if error == "workspace_changed" else 401, error)


async def enqueue(meter: "Meter", job: Job, limit: int) -> tuple[dict[str, Any], bool]:
    rows, created = await enqueue_many(meter, [job], limit)
    return describe(rows[0]), created


def _matches_replay(job: Job, old: Job) -> bool:
    return (
        old.scope == job.scope
        and old.token_id == job.token_id
        and old.owner == job.owner
        and old.playground_author == job.playground_author
        and (job.group_id is None or old.group_id is not None)
        and old.restart_of == job.restart_of
        and old.fingerprint == job.fingerprint
    )


async def _replay_or_expire(
    session: AsyncSession, jobs: list[Job], prior: dict[str, Job], now: float
) -> list[Job] | None:
    if not prior:
        return None
    if all(
        j.finished and j.finished <= now - RETENTION_SECONDS for j in prior.values()
    ):
        for old in prior.values():
            await session.delete(old)
        await session.flush()
        return None
    # Partial replay could charge the caller twice for a completed item.
    if len(prior) != len(jobs) or len({j.group_id for j in prior.values()}) != 1:
        raise HTTPException(409, "idempotency_conflict")
    for job in jobs:
        if not _matches_replay(job, prior[job.dedupe]):
            raise HTTPException(409, "idempotency_conflict")
    return [prior[job.dedupe] for job in jobs]


async def enqueue_many(
    meter: "Meter", jobs: list[Job], limit: int
) -> tuple[list[Job], bool]:
    # Serialize the entire admission across every token of this workspace.
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await authorize(session, meter, read=False)
        now = time.time()
        prior = {
            j.dedupe: j
            for j in await session.exec(
                SUMMARY.where(col(Job.dedupe).in_([j.dedupe for j in jobs]))
            )
        }
        if replayed := await _replay_or_expire(session, jobs, prior, now):
            return replayed, False
        await check_capacity(session, meter.owner, limit, len(jobs), now)
        session.add_all(jobs)
    return jobs, True


async def check_capacity(
    session: AsyncSession, owner: str, limit: int, size: int, now: float
) -> None:
    count = (
        await session.exec(
            select(func.count())
            .select_from(Job)
            .where(
                col(Job.owner) == owner,
                col(Job.finished).is_(None),
                or_(col(Job.status) != "queued", col(Job.deadline) > now),
            )
        )
    ).one()
    if count + size > limit:
        raise HTTPException(429, "job_queue_full")


def retained(now: float) -> sqlalchemy.ColumnElement[bool]:
    # Keep the logical history window even between cleanup passes.
    return or_(col(Job.finished).is_(None), col(Job.finished) > now - RETENTION_SECONDS)


def visible_to(author: str | None) -> sqlalchemy.ColumnElement[bool]:
    """A shared token or workspace grant does not grant access to private chats."""
    ordinary = col(Job.playground_author).is_(None)
    if author is None:
        return ordinary
    return or_(ordinary, col(Job.playground_author) == author)


def scoped(
    meter: "Meter", *, workspace: bool = False, include_input: bool = False
) -> SelectOfScalar[Job]:
    query = select(Job).where(
        col(Job.owner) == meter.owner,
        retained(time.time()),
        visible_to(meter.playground_author),
    )
    if not workspace:
        query = query.where(
            col(Job.token_id) == meter.identifier,
            col(Job.scope) == journal.scope(meter),
        )
    if not include_input:
        query = query.options(defer(db.attribute(Job.request)))
    return query.options(defer(db.attribute(Job.response)))


async def restart_source(
    meter: "Meter", identifier: str, *, workspace: bool = False
) -> Job:
    # Only the workspace session may select a replacement credential. API
    # clients have exactly the visibility they would have for a result read.
    async with AsyncSession(meter.engine, expire_on_commit=False) as s, s.begin():
        await authorize(s, meter)
        query = scoped(meter, workspace=workspace, include_input=True)
        job = (await s.exec(query.where(col(Job.id) == identifier))).first()
        if job is None:
            raise HTTPException(404, "job_not_found")
        if describe(job)["status"] in PENDING:
            raise HTTPException(409, "job_active")
        if is_response(job):
            raise HTTPException(400, "unsupported_job_operation")
        if job.request is None:
            raise HTTPException(410, "job_input_unavailable")
        return job


async def recent(meter: "Meter") -> list[dict[str, Any]]:
    async with AsyncSession(meter.engine) as session, session.begin():
        await authorize(session, meter)
        rows = await session.exec(
            scoped(meter)
            .order_by(col(Job.created).desc(), col(Job.id).desc())
            .limit(50)
        )
        return [describe(job) for job in rows]


def _lookup_query(
    meter: "Meter",
    identifier: str,
    *,
    result: bool,
    cancel: bool,
    video: bool,
    background: bool,
    inputs: bool,
    remove: bool,
) -> SelectOfScalar[Job]:
    query = scoped(meter, include_input=inputs or (result and not background)).where(
        col(Job.id) == identifier
    )
    if video:
        query = query.where(col(Job.video_options).is_not(None))
    if background:
        query = query.where(col(Job.group_id) == "resp_bg_" + identifier)
    if cancel or remove:
        query = query.with_for_update()
    return query


def _apply_lookup_action(
    job: Job, now: float, *, cancel: bool, remove: bool, background: bool
) -> None:
    if remove:
        if describe(job)["status"] in PENDING:
            raise HTTPException(409, "response_in_progress")
        job.group_id = job.request = job.response = None
        end(job, "expired", now)
    elif cancel and (not background or job.status in PENDING):
        cancel_or_erase(job, now)


async def lookup(
    meter: "Meter",
    identifier: str,
    *,
    result: bool = False,
    cancel: bool = False,
    video: bool = False,
    background: bool = False,
    inputs: bool = False,
    remove: bool = False,
) -> tuple[dict[str, Any], bytes | None, Job]:
    async with (
        AsyncSession(meter.engine, expire_on_commit=False) as session,
        session.begin(),
    ):
        await authorize(session, meter, read=not (cancel or remove))
        query = _lookup_query(
            meter,
            identifier,
            result=result,
            cancel=cancel,
            video=video,
            background=background,
            inputs=inputs,
            remove=remove,
        )
        job = (await session.exec(query)).first()
        if job is None:
            if background:
                raise HTTPException(404, "response_not_found")
            raise HTTPException(404, "video_not_found" if video else "job_not_found")
        now = time.time()
        _apply_lookup_action(
            job, now, cancel=cancel, remove=remove, background=background
        )
        view = describe(job, now=now)
        value = None
        if result and view["status"] == "succeeded":
            value = await session.scalar(
                select(col(Job.response)).where(col(Job.id) == job.id)
            )
        return view, value, job


async def cancel_pending(session: AsyncSession, owner: str, token_id: str) -> None:
    """Stop work authorized by a revoked token without deleting workspace results."""
    query = SUMMARY.where(
        col(Job.owner) == owner,
        col(Job.token_id) == token_id,
        col(Job.finished).is_(None),
    ).with_for_update()
    for job in await session.exec(query):
        cancel_or_erase(job, time.time())


def cancel_or_erase(job: Job, now: float) -> None:
    """Called with a row lock after the appropriate scope and action checks."""
    if job.status == "queued" and job.deadline <= now:
        end(job, "expired", now, error="job_queue_timeout", code=410)
    elif job.status == "queued":
        end(job, "cancelled", now)
    elif job.status == "running":
        job.status = "cancelling"
    elif job.status == "succeeded":
        end(job, "expired", now)


def end(
    job: Job,
    status: str,
    now: float,
    *,
    error: str | None = None,
    code: int | None = None,
    provider_status: int | None = None,
    provider_error: dict[str, Any] | None = None,
    cost_reason: str | None = None,
    response: bytes | None = None,
    ttl: float | None = None,
) -> None:
    if response is not None:
        if ttl is None:
            raise ValueError("A stored job result requires a retention period")
        job.expires = now + ttl
    elif status == "expired":
        job.expires = now
    job.finished = job.finished or now
    job.status = status
    job.ticket = job.lease_until = None
    job.error_code = error
    job.cost_reason = cost_messages.explanation(error, cost_reason).get("cost_reason")
    job.http_status = code
    job.provider_status = provider_status
    job.provider_error = provider_error
    job.response = response


@dataclass(frozen=True, slots=True)
class Claim:
    id: str
    ticket: str

    async def valid(self, session: AsyncSession, meter: "Meter", *, read: bool) -> bool:
        return bool(
            await session.scalar(
                select(col(Job.id))
                .where(
                    col(Job.id) == self.id,
                    col(Job.ticket) == self.ticket,
                    col(Job.status) == "running",
                    col(Job.lease_until) > time.time(),
                    col(Job.owner) == meter.owner,
                    col(Job.token_id) == meter.identifier,
                    col(Job.scope) == journal.scope(meter),
                )
                .with_for_update(read=read)
            )
        )


def budget_available(now: float) -> sqlalchemy.ColumnElement[bool]:
    # Budgeted tokens allow only one outstanding charge. Consider the oldest
    # eligible job even if another consumer is about to lock it. SKIP LOCKED
    # can then move on to other tokens without racing for the same budget.
    earlier = aliased(Job)
    blocked = (
        select(col(earlier.id))
        .where(
            col(earlier.owner) == col(Job.owner),
            col(earlier.token_id) == col(Job.token_id),
            col(earlier.finished).is_(None),
            or_(
                col(earlier.status).in_(("running", "cancelling")),
                (col(earlier.deadline) > now)
                & (
                    tuple_(
                        col(earlier.available), col(earlier.created), col(earlier.id)
                    )
                    < tuple_(col(Job.available), col(Job.created), col(Job.id))
                ),
            ),
        )
        .exists()
    )
    # An inline call can hold the same reservation. Ignore stale activity
    # across the UTC boundary used by Meter.begin, which still rechecks on admit.
    token = db.ApiToken
    day = datetime.fromtimestamp(now, UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    start = case(
        (col(token.policy)["period"].as_string() == "day", day.timestamp()),
        else_=day.replace(day=1).timestamp(),
    )
    pending = func.coalesce(col(token.activity)["pending"].as_float(), 0)
    return or_(
        col(token.policy)["budget"].as_string().is_(None), (pending < start) & ~blocked
    )


async def claim(engine: AsyncEngine, *, batch: bool | None = None) -> Job | None:
    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        now = time.time()
        job = (
            await session.exec(
                select(Job)
                .join(
                    db.ApiToken,
                    (col(db.ApiToken.id) == col(Job.token_id))
                    & (col(db.ApiToken.owner) == col(Job.owner)),
                )
                .where(
                    col(Job.finished).is_(None),
                    col(Job.status) == "queued",
                    col(Job.available) <= now,
                    True if batch is None else col(Job.batch) == batch,
                    col(Job.deadline) > now,
                    budget_available(now),
                )
                .order_by(col(Job.available), col(Job.created), col(Job.id))
                .limit(1)
                .with_for_update(of=Job, skip_locked=True)
            )
        ).first()
        if not job:
            return None
        job.started = now
        job.status = "running"
        job.ticket = secrets.token_hex(16)
        job.lease_until = now + LEASE_SECONDS
        return job


async def heartbeat(engine: AsyncEngine, job: Job) -> str | None:
    if job.ticket is None:
        return None
    async with AsyncSession(engine) as session, session.begin():
        now = time.time()
        return (
            await session.exec(
                update(Job)
                .where(
                    col(Job.id) == job.id,
                    col(Job.ticket) == job.ticket,
                    col(Job.lease_until) > now,
                    col(Job.status) == "running",
                )
                .values(lease_until=now + LEASE_SECONDS)
                .returning(col(Job.id))
            )
        ).scalar_one_or_none()


async def finish(
    engine: AsyncEngine,
    job: Job,
    *,
    status: str,
    meter: "Meter | None" = None,
    error: str | None = None,
    code: int | None = None,
    provider_status: int | None = None,
    provider_error: dict[str, Any] | None = None,
    cost_reason: str | None = None,
    response: bytes | None = None,
    ttl: float | None = None,
    retry: bool = False,
    delay: float = 0,
) -> str | None:
    """A cancellation or lost grant wins over a late inference response."""
    if job.ticket is None:
        return None
    async with AsyncSession(engine) as session, session.begin():
        denied = (
            (await meter.authorized(session, read=True))[1]
            if meter is not None
            else None
        )
        row = (
            await session.exec(
                SUMMARY.where(
                    col(Job.id) == job.id,
                    col(Job.ticket) == job.ticket,
                    col(Job.status).in_(("running", "cancelling")),
                ).with_for_update()
            )
        ).first()
        if row is None:
            return None
        now = time.time()
        if row.status == "cancelling":
            end(row, "cancelled", now)
        elif row.lease_until is None or row.lease_until <= now:
            end(row, "interrupted", now, error="job_interrupted", code=503)
        elif denied:
            end(row, "failed", now, error=denied, code=409)
        elif retry and row.trace_id is None and now + delay < row.deadline:
            # Only a pre-admission capacity rejection may return to the queue.
            row.status = "queued"
            row.started = row.ticket = row.lease_until = None
            row.available = now + delay
        else:
            end(
                row,
                status,
                now,
                error=error,
                code=code,
                provider_status=provider_status,
                provider_error=provider_error,
                cost_reason=cost_reason,
                response=response,
                ttl=ttl,
            )
        return row.status


async def stats(
    connection: AsyncConnection, now: float, *, owner: str | None = None
) -> dict[str, int]:
    query = sqlalchemy.select(
        func.count().filter(col(Job.status) == "queued"),
        func.count().filter(col(Job.status) == "running"),
        func.count().filter(col(Job.status) == "cancelling"),
        func.min(col(Job.created)).filter(col(Job.status) == "queued"),
        func.count().filter(col(Job.lease_until) <= now),
    ).where(col(Job.finished).is_(None))
    if owner is not None:
        query = query.where(col(Job.owner) == owner)
    queued, running, cancelling, oldest, overdue = (
        await connection.execute(query)
    ).one()
    return {
        "queued": queued,
        "running": running,
        "cancelling": cancelling,
        "oldest_seconds": max(0, int(now - oldest)) if oldest is not None else 0,
        "overdue": overdue,
    }


async def cleanup(engine: AsyncEngine) -> None:
    # Never retry an abandoned claim. A provider could already have charged it.
    now = time.time()
    pending = col(Job.finished).is_(None)
    expired_lease = col(Job.lease_until) <= now
    async with AsyncSession(engine) as session, session.begin():
        for condition, status, error, code in (
            (
                pending & (col(Job.status) == "queued") & (col(Job.deadline) <= now),
                "expired",
                "job_queue_timeout",
                410,
            ),
            (
                pending & (col(Job.status) == "running") & expired_lease,
                "interrupted",
                "job_interrupted",
                503,
            ),
            (
                pending & (col(Job.status) == "cancelling") & expired_lease,
                "cancelled",
                None,
                None,
            ),
            (
                col(Job.response).is_not(None) & (col(Job.expires) <= now),
                "expired",
                None,
                None,
            ),
        ):
            await session.exec(
                update(Job)
                .where(condition)
                .values(
                    status=status,
                    finished=func.coalesce(col(Job.finished), now),
                    ticket=None,
                    lease_until=None,
                    response=None,
                    error_code=error,
                    http_status=code,
                    provider_status=None,
                    provider_error=None,
                    cost_reason=None,
                )
            )
        await session.exec(
            delete(db.BatchInput).where(
                col(db.BatchInput.created) <= now - RETENTION_SECONDS
            )
        )
        await session.exec(
            delete(db.StoredResponse).where(col(db.StoredResponse.expires) <= now)
        )
        await session.exec(
            delete(Job).where(col(Job.finished) <= now - RETENTION_SECONDS)
        )

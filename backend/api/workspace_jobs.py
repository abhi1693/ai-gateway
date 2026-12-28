"""Session-authenticated access to the signed-in workspace's inference queue."""

import time
from typing import TYPE_CHECKING, Annotated, Any, Literal

from api.errors import error_response
from api.workspace_inference import WorkspaceInference
from concurrency.async_work import compute
from config.settings import Strict
from cryptography.fernet import InvalidToken
from fastapi import FastAPI, HTTPException, Path, Query, Request, Response, params
from jobs.job_submission import PRIVATE
from media import content_files
from protocols.chat_protocol import provider_hint
from providers.provider_errors import ProviderError
from pydantic import Field
from sqlalchemy import ColumnElement, Nullable, case, func, or_
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import defer
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import Select
from storage import database as db
from storage import job_store as store

if TYPE_CHECKING:
    from identity.auth import SessionDependency
    from inference.service import Router

Job = db.InferenceJob
JobId = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
Status = Literal[
    "queued",
    "running",
    "cancelling",
    "succeeded",
    "failed",
    "cancelled",
    "expired",
    "interrupted",
]


class WorkspaceJob(Strict):
    batch: bool = False
    id: str
    target: str | None
    token_id: str
    token_name: str | None
    input_available: bool
    restart_of: str | None
    status: Status
    as_of: float
    created_at: float
    start_by: float
    started_at: float | None
    finished_at: float | None
    expires_at: float | None
    trace_id: str | None
    error_code: str | None
    http_status: int | None
    provider_status: int | None
    provider_hint: str | None
    provider_error: ProviderError | None = None


class WorkspaceJobs(Strict):
    items: list[WorkspaceJob]
    counts: dict[str, int]


class RestartJob(Strict):
    batch: bool | None = None
    revision: int
    token_id: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(pattern=r"^[a-f0-9]{32}$")


class SubmittedJob(Strict):
    id: str


def summary(
    job: Job, token_name: str | None, input_available: bool, now: float
) -> WorkspaceJob:
    info = store.describe(job, now=now)
    error = info.get("error", {})
    return WorkspaceJob(
        id=job.id,
        target=job.target,
        batch=job.batch,
        token_id=job.token_id,
        token_name=token_name,
        input_available=input_available,
        restart_of=job.restart_of,
        status=info["status"],
        as_of=now,
        created_at=job.created,
        start_by=job.deadline,
        started_at=job.started,
        finished_at=job.finished,
        expires_at=job.expires,
        trace_id=job.trace_id,
        error_code=error.get("code"),
        http_status=error.get("status"),
        provider_status=job.provider_status,
        provider_error=(
            ProviderError.model_validate(job.provider_error)
            if job.provider_error is not None
            else None
        ),
        provider_hint=error.get("message")
        or content_files.FILE_ERRORS.get(error.get("code"))
        or (
            provider_hint(job.provider_status, job.provider_error)
            if job.provider_status is not None
            else None
        ),
    )


def owned(user: dict[str, Any], now: float) -> tuple[ColumnElement[bool], ...]:
    # The workspace comes exclusively from the authenticated browser session.
    # Keep token scope for /v1 and admission, never use it as ownership.
    return (
        col(Job.owner) == user["owner"],
        store.retained(now),
        store.visible_to(user.get("member")),
    )


def history(user: dict[str, Any], now: float) -> Select[Job, str | None, bool]:
    return (
        select(Job, Nullable(col(db.ApiToken.label)), col(Job.request).is_not(None))
        .outerjoin(
            db.ApiToken,
            (col(db.ApiToken.id) == col(Job.token_id))
            & (col(db.ApiToken.owner) == col(Job.owner)),
        )
        .where(*owned(user, now))
        .options(defer(db.attribute(Job.request)), defer(db.attribute(Job.response)))
    )


async def one(
    session: AsyncSession, user: dict[str, Any], job_id: str, *, lock: bool = False
) -> tuple[Job, str | None, bool]:
    query = history(user, time.time()).where(col(Job.id) == job_id)
    if lock:
        query = query.with_for_update(of=Job)
    row = (await session.exec(query)).first()
    if not row:
        raise HTTPException(404, "Job not found", headers=PRIVATE)
    return row


async def _change(
    engine: AsyncEngine,
    router: "Router | None",
    job_id: str,
    user: dict[str, Any],
    *,
    erase: bool,
) -> WorkspaceJob:
    async with AsyncSession(engine) as s, s.begin():
        job, label, input_available = await one(s, user, job_id, lock=True)
        now = time.time()
        # A stale cancel confirmation must never delete a newly finished answer.
        allowed = ("succeeded",) if erase else store.PENDING
        if job.status not in allowed:
            raise HTTPException(
                409, "Job status changed. Refresh and try again.", headers=PRIVATE
            )
        store.cancel_or_erase(job, now)
        item = summary(job, label, input_available, now)
    if item.status == "cancelling" and router:
        router.jobs.cancel(job_id)
    return item


async def _result(
    engine: AsyncEngine,
    require: "SessionDependency",
    request: Request,
    job_id: str,
    user: dict[str, Any],
) -> Response:
    async with AsyncSession(engine) as s:
        job = (
            await s.exec(
                select(Job).where(*owned(user, time.time()), col(Job.id) == job_id)
            )
        ).first()
    if not job:
        raise HTTPException(404, "Job not found", headers=PRIVATE)
    if (
        job.status != "succeeded"
        or not job.response
        or job.expires is None
        or job.expires <= time.time()
    ):
        raise HTTPException(
            410 if job.finished else 409, "No result is available.", headers=PRIVATE
        )
    try:
        body = await compute(store.result_bytes, job, job.response)
    except (InvalidToken, ValueError, TypeError, KeyError, IndexError, RecursionError):
        raise HTTPException(503, "Job result unavailable.", headers=PRIVATE) from None
    # Reauthorize after decryption and check for concurrent erasure.
    current = await require(request)
    async with AsyncSession(engine) as s:
        latest, _, _ = await one(s, current, job_id)
        if (
            latest.status != "succeeded"
            or latest.expires is None
            or latest.expires <= time.time()
        ):
            raise HTTPException(410, "The result has expired.", headers=PRIVATE)
    return Response(
        body,
        media_type="application/json",
        headers={**PRIVATE, "X-Content-Type-Options": "nosniff"},
    )


def install(
    api: FastAPI,
    session: params.Depends,
    engine: AsyncEngine,
    router: "Router | None",
    require: "SessionDependency",
) -> None:
    path = "/api/workspace/jobs"

    missing_job = error_response("Job not found.")

    @api.get(path, operation_id="listWorkspaceJobs")
    async def listing(
        response: Response,
        user: Annotated[dict[str, Any], session],
        status: Status | Literal["active"] | None = None,
        token_id: str | None = Query(None, min_length=1, max_length=80),
        q: str | None = Query(None, max_length=320),
        page: int = Query(1, ge=1, le=1000000),
        limit: int = Query(10, ge=1, le=100),
    ) -> WorkspaceJobs:
        response.headers.update(PRIVATE)
        now = time.time()
        # Match the logical expiry in store.describe even between cleanup passes.
        state = case(
            ((col(Job.status) == "queued") & (col(Job.deadline) <= now), "expired"),
            (
                (col(Job.status) == "succeeded")
                & (col(Job.expires).is_(None) | (col(Job.expires) <= now)),
                "expired",
            ),
            else_=col(Job.status),
        )
        filters = []
        if token_id:
            filters.append(col(Job.token_id) == token_id)
        if q and (term := q.strip()):
            filters.append(
                or_(
                    col(Job.id).istartswith(term, autoescape=True),
                    col(Job.trace_id).istartswith(term, autoescape=True),
                    col(Job.target).icontains(term, autoescape=True),
                )
            )
        query = history(user, now).where(*filters)
        if status:
            query = query.where(
                state.in_(store.PENDING) if status == "active" else state == status
            )
        async with AsyncSession(engine) as s:
            counts = (
                await s.exec(
                    select(state, func.count())
                    .select_from(Job)
                    .where(*owned(user, now), *filters)
                    .group_by(state)
                )
            ).all()
            rows = (
                await s.exec(
                    query.order_by(col(Job.created).desc(), col(Job.id).desc())
                    .offset((page - 1) * limit)
                    .limit(limit)
                )
            ).all()
        return WorkspaceJobs(
            items=[
                summary(job, label, available, now) for job, label, available in rows
            ],
            counts=dict(counts),
        )

    @api.get(
        path + "/{job_id}",
        operation_id="getWorkspaceJob",
        responses={
            404: missing_job,
        },
    )
    async def detail(
        response: Response, job_id: JobId, user: Annotated[dict[str, Any], session]
    ) -> WorkspaceJob:
        response.headers.update(PRIVATE)
        async with AsyncSession(engine) as s:
            job, label, available = await one(s, user, job_id)
            return summary(job, label, available, time.time())

    @api.post(
        path + "/{job_id}/restart",
        operation_id="restartWorkspaceJob",
        responses={
            400: error_response("The stored request or processing mode is invalid."),
            403: error_response(
                "Choose an active token with access to this job's target."
            ),
            404: error_response("The job or its target was not found."),
            409: error_response(
                "The job is active, the workspace changed or the submission conflicts."
            ),
            410: error_response("The original request is no longer available."),
            413: error_response("The stored request is too large."),
            429: error_response("The workspace queue or token limit was reached."),
            503: error_response("The queue or the stored request is unavailable."),
        },
        status_code=202,
        max_body_size=4096,
    )
    async def restart(
        response: Response,
        job_id: JobId,
        body: RestartJob,
        user: Annotated[dict[str, Any], session],
    ) -> SubmittedJob:
        response.headers.update(PRIVATE)
        job = await WorkspaceInference(engine, router, user, body.token_id).restart(
            body.revision,
            idempotency_key=body.idempotency_key,
            restart_of=job_id,
            batch=body.batch,
        )
        return SubmittedJob(id=job["id"])

    @api.post(
        path + "/{job_id}/cancel",
        operation_id="cancelWorkspaceJob",
        responses={
            409: error_response("The job status changed. Refresh before trying again."),
            404: missing_job,
        },
    )
    async def cancel(
        response: Response, job_id: JobId, user: Annotated[dict[str, Any], session]
    ) -> WorkspaceJob:
        response.headers.update(PRIVATE)
        return await _change(engine, router, job_id, user, erase=False)

    @api.delete(
        path + "/{job_id}/result",
        operation_id="eraseWorkspaceJobResult",
        responses={
            409: error_response("The job status changed. Refresh before trying again."),
            404: missing_job,
        },
    )
    async def erase(
        response: Response, job_id: JobId, user: Annotated[dict[str, Any], session]
    ) -> WorkspaceJob:
        response.headers.update(PRIVATE)
        return await _change(engine, router, job_id, user, erase=True)

    @api.get(
        path + "/{job_id}/result",
        operation_id="getWorkspaceJobResult",
        response_model=dict,
        responses={
            404: missing_job,
            409: error_response("The job has not finished."),
            503: error_response("The job result is unavailable."),
            410: error_response("The job result expired."),
        },
    )
    async def result(
        request: Request, job_id: JobId, user: Annotated[dict[str, Any], session]
    ) -> Response:
        return await _result(engine, require, request, job_id, user)

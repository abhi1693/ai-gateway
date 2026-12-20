"""Session-authenticated access to the signed-in workspace's inference queue."""

import time
from typing import Annotated, Literal

import content_files
import database as db
import httpx
import job_store as store
from async_work import compute, decode
from chat_protocol import provider_hint
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Path, Query, Request, Response
from jobs import PRIVATE
from provider_errors import ProviderError
from providers import ImageProfile
from pydantic import Field
from router_json import render
from service import resolve_workspace_token
from settings import Strict
from sqlalchemy import case, func, or_
from sqlalchemy.orm import defer
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from token_policy import Policy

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
    revision: int
    token_id: str = Field(min_length=1, max_length=80)
    idempotency_key: str = Field(pattern=r"^[a-f0-9]{32}$")


class ContinueJob(RestartJob):
    content: str = Field(min_length=1, max_length=content_files.TEXT_LIMIT)


class JobModalities(ImageProfile):
    input_modalities: list[str] | None
    output_modalities: list[str] | None
    video_aspect_ratios: list[str]
    video_durations: list[int]
    video_backend: Literal["openai_hosted", "openrouter"] | None
    audio_formats: list[str]
    web_search: bool


class JobCapabilities(Strict):
    max_files: int = content_files.MAX_FILES
    max_file_bytes: int = content_files.BYTES_LIMIT
    image_formats: list[str] = Field(
        default_factory=lambda: list(content_files.IMAGE_TYPES)
    )
    variants: list[JobModalities]
    max_output_tokens: int


class SubmitJob(RestartJob):
    target: str = Field(min_length=1, max_length=320)
    request: dict


class SubmittedJob(Strict):
    id: str


def summary(job, token_name, input_available, now):
    info = store.describe(job, now=now)
    error = info.get("error", {})
    return WorkspaceJob(
        id=job.id,
        target=job.target,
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
        provider_error=job.provider_error,
        provider_hint=content_files.FILE_ERRORS.get(error.get("code"))
        or (
            provider_hint(job.provider_status, job.provider_error)
            if job.provider_status is not None
            else None
        ),
    )


def owned(user, now):
    # The workspace comes exclusively from the authenticated browser session.
    # Keep token scope for /v1 and admission, never use it as ownership.
    return (
        Job.owner == user["owner"],
        store.retained(now),
    )


def history(user, now):
    return (
        select(Job, db.ApiToken.label, Job.request.is_not(None))
        .outerjoin(
            db.ApiToken,
            (db.ApiToken.id == Job.token_id) & (db.ApiToken.owner == Job.owner),
        )
        .where(*owned(user, now))
        .options(defer(Job.request), defer(Job.response))
    )


async def one(session, user, job_id, *, lock=False):
    query = history(user, time.time()).where(Job.id == job_id)
    if lock:
        query = query.with_for_update(of=Job)
    row = (await session.exec(query)).first()
    if not row:
        raise HTTPException(404, "Job not found", headers=PRIVATE)
    return row


async def authorized_call(
    engine,
    router,
    user,
    token_id,
    revision,
    submission=None,
    *,
    restart_of=None,
    previous=None,
    target=None,
    video=False,
    image=False,
    source=None,
):
    """Use the same discovery and submission handlers as the API without a bearer."""
    if router is None:
        raise HTTPException(503, "Inference unavailable")
    resolved = await resolve_workspace_token(engine, user["owner"], token_id)
    if not resolved:
        raise HTTPException(403, "Choose an active API token from this workspace.")
    token, workspace = resolved
    if (
        token.issued_to != user["identity"]
        or not Policy.model_validate(token.policy).active()
    ):
        raise HTTPException(403, "Choose an active API token from this workspace.")
    if workspace.revision != revision:
        raise HTTPException(409, "Workspace changed. Refresh before submitting.")

    async def dispatch(scope, receive, send):
        if restart_of is not None:
            # Only the authenticated session path supplies this ASGI scope.
            scope["workspace_job_owner"] = user["owner"]
        await router.dispatch(scope, receive, send, token, workspace)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=dispatch),
        base_url="http://internal",
        trust_env=False,
    ) as client:
        if target is not None:
            response = await client.options(
                "/v1/chat/completions", params={"model": target}
            )
        elif submission is None:
            if video and image:
                raise HTTPException(400, "Choose one output format.")
            purpose = "video" if video else "image" if image else None
            response = await client.get(
                "/v1/models",
                params={"purpose": purpose} if purpose else None,
                headers={"X-AI-Provider": source.removeprefix("provider/")}
                if source
                else None,
            )
        elif previous is not None:
            response = await client.post(
                f"/v1/jobs/{previous}/continue",
                content=await compute(render, {"content": submission.content}),
                headers={
                    "Idempotency-Key": "workspace-" + submission.idempotency_key,
                    "Content-Type": "application/json",
                },
            )
        elif restart_of is not None:
            response = await client.post(
                f"/v1/jobs/{restart_of}/restart",
                headers={"Idempotency-Key": "workspace-" + submission.idempotency_key},
            )
        else:
            if submission.request.keys() & {
                "model",
                "provider",
                "pool",
                "stream_options",
            } or submission.request.get("stream"):
                raise HTTPException(
                    400, "Select a target separately and disable streaming."
                )
            try:
                body = await compute(
                    render, {**submission.request, "model": submission.target}
                )
            except (ValueError, RecursionError, TypeError):
                raise HTTPException(400, "Check the request JSON.") from None
            response = await client.post(
                "/v1/jobs",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "Idempotency-Key": "workspace-" + submission.idempotency_key,
                },
            )
    data = await decode(response.content)
    if not response.is_success:
        code = data.get("error", {}).get("code")
        detail = {
            **content_files.FILE_ERRORS,
            "job_reply_unavailable": "Continue from a completed job with a text answer or audio transcript.",
            "job_not_found": "Job not found",
            "job_active": "Wait for the job to finish before restarting.",
            "job_input_unavailable": "The original request is unavailable. Start a new job and enter the input again.",
            "job_queue_full": "The workspace queue is full. Wait for a job to finish.",
            "job_queue_stopping": "The queue is stopping. Try again shortly.",
            "invalid_request": "Check the messages and other Chat Completions fields.",
            "request_too_large": "Keep text under 1 MiB and attachments under 5 MiB.",
            "model_catalog_unavailable": "The model catalog is unavailable. Check your connections or enter the target manually.",
            "route_required": "This token only allows named routes. Choose a route or another token.",
            "provider_not_found": "This token cannot use that connection or pool. Check access or choose another target.",
            "idempotency_conflict": "This submission changed. Check Jobs before submitting again.",
            "workspace_changed": "Workspace changed. Refresh and try again.",
        }.get(code, "Check the target and the selected token’s permissions.")
        raise HTTPException(
            403 if response.status_code == 401 else response.status_code,
            detail,
            headers=PRIVATE,
        )
    return data


def install(api, session, engine, router, require):
    path = "/api/workspace/jobs"

    @api.get(path, operation_id="listWorkspaceJobs", response_model=WorkspaceJobs)
    async def listing(
        response: Response,
        user=session,
        status: Status | Literal["active"] | None = None,
        token_id: str | None = Query(None, min_length=1, max_length=80),
        q: str | None = Query(None, max_length=320),
        page: int = Query(1, ge=1, le=1000000),
        limit: int = Query(10, ge=1, le=100),
    ):
        response.headers.update(PRIVATE)
        now = time.time()
        # Match the logical expiry in store.describe even between cleanup passes.
        state = case(
            ((Job.status == "queued") & (Job.deadline <= now), "expired"),
            ((Job.status == "succeeded") & (Job.expires <= now), "expired"),
            else_=Job.status,
        )
        filters = []
        if token_id:
            filters.append(Job.token_id == token_id)
        if q and (term := q.strip()):
            filters.append(
                or_(
                    Job.id.istartswith(term, autoescape=True),
                    Job.trace_id.istartswith(term, autoescape=True),
                    Job.target.icontains(term, autoescape=True),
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
                    query.order_by(Job.created.desc(), Job.id.desc())
                    .offset((page - 1) * limit)
                    .limit(limit)
                )
            ).all()
        return WorkspaceJobs(
            items=[summary(*row, now) for row in rows],
            counts=dict(counts),
        )

    @api.get(path + "/targets", operation_id="listJobTargets", response_model=list[str])
    async def targets(
        response: Response,
        revision: int,
        token_id: str = Query(min_length=1, max_length=80),
        video: bool = False,
        image: bool = False,
        source: str | None = Query(
            None, pattern=r"^(provider|pool)/[a-zA-Z0-9_-]{1,48}$"
        ),
        user=session,
    ):
        response.headers.update(PRIVATE)
        data = await authorized_call(
            engine,
            router,
            user,
            token_id,
            revision,
            video=video,
            image=image,
            source=source,
        )
        return [item["id"] for item in data["data"]]

    @api.get(
        path + "/capabilities",
        operation_id="getJobCapabilities",
        response_model=JobCapabilities,
    )
    async def capabilities(
        response: Response,
        revision: int,
        token_id: str = Query(min_length=1, max_length=80),
        target: str = Query(min_length=1, max_length=320),
        user=session,
    ):
        response.headers.update(PRIVATE)
        data = await authorized_call(
            engine, router, user, token_id, revision, target=target
        )
        project_limit = data["project_max_tokens"]
        route_limit = data.get("policy", {}).get("limits", {}).get("output_tokens")
        return JobCapabilities(
            max_output_tokens=min(project_limit, route_limit or project_limit),
            variants=[
                JobModalities(
                    **{k: v[k] for k in ImageProfile.model_fields},
                    input_modalities=v["input_modalities"],
                    output_modalities=v["output_modalities"],
                    video_aspect_ratios=v["video_aspect_ratios"],
                    video_durations=v["video_durations"],
                    video_backend=v["video_backend"],
                    audio_formats=v["audio_formats"],
                    web_search="web_search_options" in v["parameters"],
                )
                for v in data["variants"]
            ],
        )

    @api.post(
        path + "/{job_id}/continue",
        operation_id="continueWorkspaceJob",
        response_model=SubmittedJob,
        status_code=202,
        max_body_size=content_files.TEXT_LIMIT + 4096,
    )
    async def follow_up(
        response: Response, job_id: JobId, body: ContinueJob, user=session
    ):
        response.headers.update(PRIVATE)
        job = await authorized_call(
            engine, router, user, body.token_id, body.revision, body, previous=job_id
        )
        return SubmittedJob(id=job["id"])

    @api.post(
        path,
        operation_id="submitWorkspaceJob",
        response_model=SubmittedJob,
        status_code=202,
        # Bound the browser envelope before FastAPI parses it. The normal job
        # handler separately enforces file and text limits on the final chat request.
        max_body_size=content_files.WIRE_LIMIT + 4096,
    )
    async def submit(response: Response, body: SubmitJob, user=session):
        response.headers.update(PRIVATE)
        job = await authorized_call(
            engine, router, user, body.token_id, body.revision, body
        )
        return SubmittedJob(id=job["id"])

    @api.get(
        path + "/{job_id}", operation_id="getWorkspaceJob", response_model=WorkspaceJob
    )
    async def detail(response: Response, job_id: JobId, user=session):
        response.headers.update(PRIVATE)
        async with AsyncSession(engine) as s:
            return summary(*await one(s, user, job_id), time.time())

    async def change(job_id, user, *, erase):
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

    @api.post(
        path + "/{job_id}/restart",
        operation_id="restartWorkspaceJob",
        response_model=SubmittedJob,
        status_code=202,
        max_body_size=4096,
    )
    async def restart(
        response: Response, job_id: JobId, body: RestartJob, user=session
    ):
        response.headers.update(PRIVATE)
        job = await authorized_call(
            engine, router, user, body.token_id, body.revision, body, restart_of=job_id
        )
        return SubmittedJob(id=job["id"])

    @api.post(
        path + "/{job_id}/cancel",
        operation_id="cancelWorkspaceJob",
        response_model=WorkspaceJob,
    )
    async def cancel(response: Response, job_id: JobId, user=session):
        response.headers.update(PRIVATE)
        return await change(job_id, user, erase=False)

    @api.delete(
        path + "/{job_id}/result",
        operation_id="eraseWorkspaceJobResult",
        response_model=WorkspaceJob,
    )
    async def erase(response: Response, job_id: JobId, user=session):
        response.headers.update(PRIVATE)
        return await change(job_id, user, erase=True)

    @api.get(
        path + "/{job_id}/result",
        operation_id="getWorkspaceJobResult",
        response_model=dict,
    )
    async def result(request: Request, job_id: JobId, user=session):
        async with AsyncSession(engine) as s:
            job = (
                await s.exec(
                    select(Job).where(*owned(user, time.time()), Job.id == job_id)
                )
            ).first()
        if not job:
            raise HTTPException(404, "Job not found", headers=PRIVATE)
        if job.status != "succeeded" or not job.response or job.expires <= time.time():
            raise HTTPException(
                410 if job.finished else 409, "No result is available.", headers=PRIVATE
            )
        try:
            body = await compute(store.result_bytes, job, job.response)
        except InvalidToken:
            raise HTTPException(
                503, "Job result unavailable.", headers=PRIVATE
            ) from None
        # Reauthorize after decryption and check for concurrent erasure.
        current = await require(request)
        async with AsyncSession(engine) as s:
            latest, _, _ = await one(s, current, job_id)
            if latest.status != "succeeded" or latest.expires <= time.time():
                raise HTTPException(410, "The result has expired.", headers=PRIVATE)
        return Response(
            body,
            media_type="application/json",
            headers={**PRIVATE, "X-Content-Type-Options": "nosniff"},
        )

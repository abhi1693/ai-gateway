"""Authorize signed-in workspace access to token-metered inference."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, overload
from urllib.parse import quote

import content_files
import httpx
from async_work import decode
from fastapi import HTTPException, Response
from job_submission import PRIVATE
from service import resolve_workspace_token
from speech import PATH as SPEECH
from token_policy import Policy
from transcription import PATH as TRANSCRIPTIONS

if TYPE_CHECKING:
    from fastapi import Request
    from service import ResolvedToken, Router
    from sqlalchemy.ext.asyncio import AsyncEngine
    from starlette.types import Receive, Scope, Send

type Payload = dict[str, Any]


async def active_credential(
    engine: AsyncEngine, router: Router | None, user: Payload, token_id: str
) -> ResolvedToken:
    """Bind a browser request to an active token in the selected workspace."""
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
    return token, workspace


async def workspace_credential(
    engine: AsyncEngine,
    router: Router | None,
    user: Payload,
    token_id: str,
    revision: int,
) -> ResolvedToken:
    token, workspace = await active_credential(engine, router, user, token_id)
    if workspace.revision != revision:
        raise HTTPException(409, "Workspace changed. Refresh before submitting.")
    return token, workspace


@overload
async def authorized_call(
    engine: AsyncEngine,
    router: Router | None,
    user: Payload,
    token_id: str,
    revision: int,
    *,
    idempotency_key: str,
    upload: Request,
) -> Response: ...


@overload
async def authorized_call(
    engine: AsyncEngine,
    router: Router | None,
    user: Payload,
    token_id: str,
    revision: int,
    *,
    idempotency_key: str,
    speech_body: Payload,
) -> Response: ...


@overload
async def authorized_call(
    engine: AsyncEngine,
    router: Router | None,
    user: Payload,
    token_id: str,
    revision: None,
    *,
    background_id: str,
    cancel: bool = False,
) -> tuple[int, Payload]: ...


@overload
async def authorized_call(
    engine: AsyncEngine,
    router: Router | None,
    user: Payload,
    token_id: str,
    revision: int,
    *,
    idempotency_key: str,
    restart_of: str,
    batch: bool | None = None,
) -> Payload: ...


@overload
async def authorized_call(
    engine: AsyncEngine,
    router: Router | None,
    user: Payload,
    token_id: str,
    revision: int,
    *,
    target: str | None = None,
    video: bool = False,
    image: bool = False,
    speech: bool = False,
    transcription: bool = False,
    source: str | None = None,
) -> Payload: ...


async def authorized_call(
    engine: AsyncEngine,
    router: Router | None,
    user: Payload,
    token_id: str,
    revision: int | None,
    *,
    idempotency_key: str | None = None,
    restart_of: str | None = None,
    batch: bool | None = None,
    target: str | None = None,
    video: bool = False,
    image: bool = False,
    speech: bool = False,
    speech_body: Payload | None = None,
    transcription: bool = False,
    upload: Request | None = None,
    source: str | None = None,
    background_id: str | None = None,
    cancel: bool = False,
) -> Response | Payload | tuple[int, Payload]:
    """Run target discovery and restarts through the normal gateway without a browser secret."""
    if router is None:
        raise HTTPException(503, "Inference unavailable")
    if background_id is not None:
        # An existing job is bound to its original workspace revision by job_store.
        token, workspace = await active_credential(engine, router, user, token_id)
    else:
        assert revision is not None
        token, workspace = await workspace_credential(
            engine, router, user, token_id, revision
        )

    async def dispatch(scope: Scope, receive: Receive, send: Send) -> None:
        if target is not None and not speech:
            scope["playground_search"] = True
        if restart_of is not None:
            # Only the authenticated session path supplies this ASGI scope.
            scope["workspace_job_owner"] = user["owner"]
        await router.dispatch(scope, receive, send, token, workspace)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=dispatch),
        base_url="http://internal",
        trust_env=False,
    ) as client:
        if background_id is not None:
            path = "/v1/responses/" + quote(background_id, safe="")
            response = (
                await client.post(path + "/cancel")
                if cancel
                else await client.get(path)
            )
            return response.status_code, await decode(response.content)
        if speech_body is not None or upload is not None:
            assert idempotency_key is not None
            headers = {"Idempotency-Key": "playground-" + idempotency_key}
            if upload is not None:
                headers["Content-Type"] = upload.headers.get("content-type", "")
                response = await client.post(
                    TRANSCRIPTIONS, content=upload.stream(), headers=headers
                )
            else:
                response = await client.post(SPEECH, json=speech_body, headers=headers)
            return Response(
                response.content,
                status_code=response.status_code,
                headers={
                    **PRIVATE,
                    "X-Content-Type-Options": "nosniff",
                    **{
                        k: v
                        for k, v in response.headers.items()
                        if k in ("content-type", "x-ai-trace-id")
                    },
                },
            )
        if speech and target is not None:
            if any(part in (".", "..") for part in target.split("/")):
                raise HTTPException(400, "Invalid target.")
            response = await client.get(
                "/v1/models/" + quote(target, safe="/"), params={"purpose": "speech"}
            )
        elif target is not None:
            response = await client.options(
                "/v1/chat/completions", params={"model": target}
            )
        elif restart_of is None:
            purposes = [
                name
                for name, enabled in (
                    ("speech", speech),
                    ("video", video),
                    ("image", image),
                    ("transcription", transcription),
                )
                if enabled
            ]
            if len(purposes) > 1:
                raise HTTPException(400, "Choose one output format.")
            purpose = next(iter(purposes), None)
            response = await client.get(
                "/v1/models",
                params={"purpose": purpose} if purpose else None,
                headers={"X-AI-Provider": source} if source else None,
            )
        else:
            assert idempotency_key is not None
            response = await client.post(
                f"/v1/jobs/{restart_of}/restart",
                headers={
                    "Idempotency-Key": "workspace-" + idempotency_key,
                    **(
                        {"X-AI-Processing": "batch" if batch else "standard"}
                        if batch is not None
                        else {}
                    ),
                },
            )
    data: Payload = await decode(response.content)
    if not response.is_success:
        code = data.get("error", {}).get("code")
        detail = {
            **content_files.FILE_ERRORS,
            "job_not_found": "Job not found",
            "batch_unsupported": "Choose a direct OpenAI API chat model or a compatible alias.",
            "job_active": "Wait for the job to finish before restarting.",
            "job_input_unavailable": "The original request is unavailable. Re-enter the input in Playground.",
            "job_queue_full": "The workspace queue is full. Wait for a job to finish.",
            "job_queue_stopping": "The queue is stopping. Try again shortly.",
            "invalid_request": "Check the messages and other Chat Completions fields.",
            "request_too_large": "Keep text under 1 MiB and attachments under 5 MiB.",
            "model_catalog_unavailable": "The model catalog is unavailable. Check your provider accounts and try again.",
            "alias_required": "This token only allows named aliases. Choose an alias or another token.",
            "provider_not_found": "This token cannot use that provider account. Check access or choose another target.",
            "idempotency_conflict": "This submission changed. Check Jobs before submitting again.",
            "workspace_changed": "Workspace changed. Refresh and try again.",
        }.get(code, "Check the target and the selected token’s permissions.")
        raise HTTPException(
            403 if response.status_code == 401 else response.status_code,
            detail,
            headers=PRIVATE,
        )
    return data

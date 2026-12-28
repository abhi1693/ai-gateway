"""Authorize signed-in workspace access to token-metered inference."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx
from concurrency.async_work import decode
from fastapi import HTTPException, Response
from identity.token_policy import Policy
from inference.service import resolve_workspace_token
from jobs.job_submission import PRIVATE
from media import content_files
from media.speech import PATH as SPEECH
from media.transcription import PATH as TRANSCRIPTIONS

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import Request
    from inference.service import ResolvedToken, Router
    from sqlalchemy.ext.asyncio import AsyncEngine
    from starlette.types import Receive, Scope, Send

type Payload = dict[str, Any]


async def active_credential(
    engine: AsyncEngine, user: Payload, token_id: str
) -> ResolvedToken:
    """Bind a browser request to an active token in the selected workspace."""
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
    user: Payload,
    token_id: str,
    revision: int,
) -> ResolvedToken:
    token, workspace = await active_credential(engine, user, token_id)
    if workspace.revision != revision:
        raise HTTPException(409, "Workspace changed. Refresh before submitting.")
    return token, workspace


@dataclass(frozen=True)
class WorkspaceInference:
    """Use a signed-in workspace token without forwarding the browser's credentials."""

    engine: AsyncEngine
    router: Router | None
    user: Payload
    token_id: str

    @asynccontextmanager
    async def _client(
        self,
        revision: int | None,
        *,
        playground_search: bool = False,
        restart: bool = False,
    ) -> AsyncIterator[httpx.AsyncClient]:
        router = self.router
        if router is None:
            raise HTTPException(503, "Inference unavailable")
        if revision is None:
            # Existing background jobs are bound to the original revision in job_store.
            token, workspace = await active_credential(
                self.engine, self.user, self.token_id
            )
        else:
            token, workspace = await workspace_credential(
                self.engine, self.user, self.token_id, revision
            )

        async def dispatch(scope: Scope, receive: Receive, send: Send) -> None:
            if revision is None:
                # Polling or cancelling a private Playground response.
                scope["playground_author"] = self.user["member"]
            if playground_search:
                scope["playground_search"] = True
            if restart:
                scope["workspace_job_owner"] = self.user["owner"]
            await router.dispatch(scope, receive, send, token, workspace)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=dispatch),
            base_url="http://internal",
            trust_env=False,
        ) as client:
            yield client

    async def background(
        self, background_id: str, *, cancel: bool
    ) -> tuple[int, Payload]:
        async with self._client(None) as client:
            path = "/v1/responses/" + quote(background_id, safe="")
            response = (
                await client.post(path + "/cancel")
                if cancel
                else await client.get(path)
            )
            return response.status_code, await decode(response.content)

    async def transcribe(
        self, revision: int, idempotency_key: str, upload: Request
    ) -> Response:
        async with self._client(revision) as client:
            response = await client.post(
                TRANSCRIPTIONS,
                content=upload.stream(),
                headers={
                    "Idempotency-Key": "playground-" + idempotency_key,
                    "Content-Type": upload.headers.get("content-type", ""),
                },
            )
        return _media_response(response)

    async def synthesize(
        self, revision: int, idempotency_key: str, speech_body: Payload
    ) -> Response:
        async with self._client(revision) as client:
            response = await client.post(
                SPEECH,
                json=speech_body,
                headers={"Idempotency-Key": "playground-" + idempotency_key},
            )
        return _media_response(response)

    async def capabilities(
        self, revision: int, target: str, *, speech: bool = False
    ) -> Payload:
        async with self._client(revision, playground_search=not speech) as client:
            if speech:
                if any(part in (".", "..") for part in target.split("/")):
                    raise HTTPException(400, "Invalid target.")
                response = await client.get(
                    "/v1/models/" + quote(target, safe="/"),
                    params={"purpose": "speech"},
                )
            else:
                response = await client.options(
                    "/v1/chat/completions", params={"model": target}
                )
        return await _payload(response)

    async def targets(
        self,
        revision: int,
        *,
        video: bool,
        image: bool,
        speech: bool,
        transcription: bool,
        source: str | None,
    ) -> Payload:
        async with self._client(revision) as client:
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
        return await _payload(response)

    async def restart(
        self,
        revision: int,
        restart_of: str,
        idempotency_key: str,
        *,
        batch: bool | None,
    ) -> Payload:
        async with self._client(revision, restart=True) as client:
            restart_headers = {"Idempotency-Key": "workspace-" + idempotency_key}
            if batch is not None:
                restart_headers["X-AI-Processing"] = "batch" if batch else "standard"
            response = await client.post(
                f"/v1/jobs/{restart_of}/restart", headers=restart_headers
            )
        return await _payload(response)


def _media_response(response: httpx.Response) -> Response:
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


async def _payload(response: httpx.Response) -> Payload:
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

"""Prepare new, continued and restarted jobs for the same admission path."""

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from concurrency.async_work import compute
from config.settings import Settings
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from inference import affinity, alias_graph, intent, policies, routing
from inference.execution import dedupe_key
from media import content_files
from protocols.chat_protocol import (
    chat_target,
    failure,
    is_alias,
    is_json_request,
    parse,
    payload,
    qualified_model,
)
from protocols.contracts import unique_object
from starlette.datastructures import Headers
from storage import job_store as store

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Any

    from config.settings import Alias, Project
    from fastapi import Response
    from identity.token_policy import Policy

PRIVATE = {"Cache-Control": "no-store", "X-Should-Retry": "false"}


def forwarded(headers: Headers) -> dict[str, str]:
    result = {}
    if session := affinity.session(headers):
        result[affinity.HEADER] = session
    for name in ("x-ai-provider", "x-ai-cache", "x-ai-trace", "x-ai-evaluation"):
        if name in headers:
            value = headers[name]
            if (
                len(headers.getlist(name)) != 1
                or len(value) > 128
                or not value.isascii()
                or not value.isprintable()
            ):
                raise HTTPException(400, "invalid_request")
            result[name] = value
    return result


async def read_follow_up(request: Request) -> dict[str, str]:
    async with asyncio.timeout(15):
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > content_files.TEXT_LIMIT:
                raise OverflowError
            raw.extend(chunk)
    request_data = await compute(json.loads, raw, object_pairs_hook=unique_object)
    if (
        not isinstance(request_data, dict)
        or not {"content"} <= request_data.keys() <= {"content", "search_query"}
        or (
            "search_query" in request_data
            and not isinstance(request_data["search_query"], str)
        )
        or not isinstance(request_data["content"], str)
        or not request_data["content"].strip()
    ):
        raise ValueError
    return request_data


def batch_requested(headers: Headers, inherited: Headers) -> bool:
    """An explicit mode overrides that of a restarted or continued job."""
    modes = headers.getlist("x-ai-processing")
    if len(modes) > 1 or (modes and modes[0] not in ("batch", "standard")):
        raise HTTPException(400, "invalid_job_processing")
    return (modes[0] if modes else inherited.get("x-ai-processing")) == "batch"


@dataclass(frozen=True, slots=True, repr=False)
class JobSubmission:
    cfg: Settings
    selection: "Callable[[Project, Sequence[str], bool], dict[str, str]]"
    disabled: dict[str, list[str]]

    def target(
        self, request: "Request", headers: "Headers", body: "dict[str, Any]"
    ) -> "tuple[str, Alias | None]":
        cfg = self.cfg
        policy = request.scope["token_policy"]
        project = policy.narrow(
            cfg.projects[request.scope["router_project"]], cfg.accounts
        )
        model = body["model"]
        if is_alias(cfg, model, headers, body):
            if not policy.allows_alias(model):
                raise HTTPException(403, "alias_required")
            if "provider" in body or "x-ai-provider" in headers:
                raise HTTPException(400, "invalid_or_conflicting_routing_target")
            alias = cfg.published(model)
            if not alias:
                raise HTTPException(404, "alias_not_found")
            if not intent.permitted(
                alias, routing.grants(cfg, project), policy, self.disabled
            ):
                raise HTTPException(403, "decision_model_not_granted")
            return model, alias
        return self.direct_target(project, policy, headers, body), None

    def direct_target(
        self,
        project: "Project",
        policy: "Policy",
        headers: Headers,
        body: "dict[str, Any]",
    ) -> str:
        if policy.aliases is not None:
            raise HTTPException(403, "alias_required")
        data = body.copy()
        try:
            name = chat_target(data, headers)
        except ValueError:
            raise HTTPException(400, "invalid_or_conflicting_routing_target") from None
        if not name:
            raise HTTPException(400, "provider_or_alias_required")
        try:
            self.selection(project, [name], False)
        except ValueError:
            raise HTTPException(404, "provider_not_found") from None
        if policy.models is not None and data["model"] not in policy.models:
            raise HTTPException(404, "model_not_found")
        return qualified_model(name, data["model"])

    def supports_batch(
        self, body: "dict[str, Any]", alias: "Alias | None", requested: str
    ) -> bool:
        if "web_search_options" in body or set(body.get("modalities", ())) - {"text"}:
            return False
        if alias is None:
            names = {requested.split("/", 1)[0]}
        else:
            effective = alias.for_task(body.get("task_id") or body.get("routing_task"))
            if (
                effective.decision
                or effective.evaluator
                or effective.require_search
                or effective.web_search == "enable"
            ):
                return False
            names = {
                leaf.connection for leaf in alias_graph.leaves(self.cfg, effective)
            }
        return any(
            n in self.cfg.providers and self.cfg.providers[n].openai_api for n in names
        )

    async def submit(self, request: Request) -> JSONResponse:
        queue = request.scope["job_queue"]
        if queue.stopping:
            return failure(503, "job_queue_stopping")
        if not is_json_request(request):
            return failure(415, "expected_json")
        body = await payload(request)
        if isinstance(body, JSONResponse):
            return body
        return await self.enqueue(request, body, request.headers)

    async def follow_up(self, request: Request, job_id: str) -> JSONResponse:
        if request.scope["job_queue"].stopping:
            return failure(503, "job_queue_stopping")
        if forwarded(request.headers):
            return failure(400, "invalid_request")
        if not is_json_request(request):
            return failure(415, "expected_json")
        meter = request.scope["token_meter"]
        try:
            request_data = await read_follow_up(request)
            view, encrypted, job = await store.lookup(meter, job_id, result=True)
            if not encrypted:
                return (
                    failure(409, "job_active")
                    if view["status"] in store.PENDING
                    else failure(410, "job_reply_unavailable")
                )
            headers, raw = await compute(
                store.follow_up,
                job,
                encrypted,
                request_data["content"],
                request_data.get("search_query"),
            )
            body = await compute(parse, raw)
        except InvalidToken:
            return failure(503, "job_input_unavailable")
        except OverflowError:
            return failure(413, "request_too_large")
        except content_files.FileProblem as exc:
            return failure(400, content_files.problem_code(exc))
        except (TypeError, ValueError, RecursionError, TimeoutError):
            return failure(400, "invalid_request")
        current, _, _ = await store.lookup(meter, job_id)
        if (
            current["status"] != "succeeded"
            or job.expires is None
            or time.time() >= job.expires
        ):
            return failure(410, "job_expired")
        return await self.enqueue(request, body, Headers(headers))

    async def restart(self, request: Request, job_id: str) -> JSONResponse:
        if request.scope["job_queue"].stopping:
            return failure(503, "job_queue_stopping")
        # This action only replays an existing input. Do not silently accept
        # changes to the request or its routing options.
        if forwarded(request.headers):
            return failure(400, "invalid_request")
        try:
            async with asyncio.timeout(15):
                async for chunk in request.stream():
                    if chunk:
                        return failure(400, "invalid_request")
        except TimeoutError:
            return failure(400, "invalid_request")
        meter = request.scope["token_meter"]
        source = await store.restart_source(
            meter,
            job_id,
            workspace=request.scope.get("workspace_job_owner") == meter.owner,
        )
        try:
            headers, raw = await compute(store.unpack, source)
            if len(raw) > content_files.WIRE_LIMIT:
                return failure(413, "request_too_large")
            body = await compute(parse, raw)
        except content_files.FileProblem as exc:
            return failure(400, content_files.problem_code(exc))
        except (InvalidToken, ValueError, TypeError, RecursionError):
            return failure(503, "job_input_unavailable")
        return await self.enqueue(request, body, Headers(headers), restart_of=source.id)

    def validate(
        self, request: Request, body: "dict[str, Any]", headers: Headers
    ) -> tuple[str, dict[str, str]]:
        if body.get("stream"):
            raise HTTPException(400, "job_stream_unsupported")
        requested, alias = self.target(request, headers, body)
        policies.apply_search(
            body,
            alias,
            provider=policies.api_search_provider(request.scope, self.cfg, alias),
        )
        saved = forwarded(headers)
        if batch_requested(request.headers, headers):
            if not self.supports_batch(body, alias, requested):
                raise HTTPException(400, "batch_unsupported")
            saved["x-ai-processing"] = "batch"
        return requested, saved

    async def background(
        self, request: "Request", data: "dict[str, Any]"
    ) -> "Response":
        from jobs import background_responses

        if request.query_params:
            return failure(400, "unsupported_response_options")

        queue = request.scope.get("job_queue")
        if not queue or queue.stopping:
            return failure(503, "job_queue_stopping")
        target, _ = self.target(request, request.headers, data)
        native = request.scope["native_request"]
        headers: dict[str, str | bool] = {
            **forwarded(request.headers),
            "__responses": True,
        }
        if native.previous_id:
            headers["__previous_id"] = native.previous_id
        body = {**native.body, "store": False}
        if threshold := request.scope.get("compact_threshold"):
            body["context_management"] = [
                {"type": "compaction", "compact_threshold": threshold}
            ]
        view = await self.schedule(request, body, headers, target, background=True)
        return await background_responses.resource(request, "resp_bg_" + view["id"])

    async def create(
        self,
        request: Request,
        body: "dict[str, Any]",
        headers: Headers,
        *,
        restart_of: str | None = None,
    ) -> "dict[str, Any]":
        requested, saved = self.validate(request, body, headers)
        return await self.schedule(
            request, body, saved, requested, restart_of=restart_of
        )

    async def schedule(
        self,
        request: Request,
        body: "dict[str, Any]",
        saved: dict[str, str] | dict[str, str | bool],
        requested: str,
        *,
        restart_of: str | None = None,
        background: bool = False,
    ) -> "dict[str, Any]":
        queue = request.scope["job_queue"]
        meter = request.scope["token_meter"]
        job = await compute(
            store.prepare,
            meter,
            body,
            saved,
            dedupe_key(meter, request.headers),
            queue.settings.jobs_queue_ttl_seconds,
            requested,
            restart_of,
        )
        if background:
            job.group_id = "resp_bg_" + job.id
        try:
            view, created = await store.enqueue(
                meter, job, queue.settings.jobs_max_pending
            )
        except HTTPException as exc:
            if exc.detail == "job_queue_full":
                queue.record("full")
            raise
        queue.record("submitted" if created else "replayed")
        if created:
            queue.wake.set()
        return view

    async def enqueue(
        self,
        request: Request,
        body: "dict[str, Any]",
        headers: Headers,
        *,
        restart_of: str | None = None,
    ) -> JSONResponse:
        view = await self.create(request, body, headers, restart_of=restart_of)
        return JSONResponse(
            view,
            status_code=202 if view["status"] in store.PENDING else 200,
            headers={**PRIVATE, "Location": "/v1/jobs/" + view["id"]},
        )

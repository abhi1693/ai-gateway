"""Replay one curated case through the ordinary, metered authorization path."""

import time
from typing import TYPE_CHECKING, Any

import httpx
from concurrency.async_work import compute, decode
from config.settings import Strict
from fastapi import HTTPException, Request
from identity.token_policy import Policy
from inference import execution
from inference.policies import LIMIT_FIELDS
from inference.replay_checks import accepted, compile_checks
from protocols.contracts import Issue
from protocols.router_json import render
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.types import Receive, Scope, Send
from storage import database as db

if TYPE_CHECKING:
    from inference.service import Router
    from protocols.contracts import LocalValidator


class Trial(Strict):
    revision: int
    token_id: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=1, max_length=320)
    request: dict[str, Any]
    contains: list[str] = Field(default_factory=list, max_length=16)
    expected_json: dict[str, Any] | None = None
    require_search: bool = False
    execute: bool = False
    bypass_cache: bool = False


class Result(Strict):
    executed: bool
    status: int
    accepted: bool
    error: str | None = None
    model: str | None = None
    elapsed_ms: int
    tokens: int | None = None
    retries: int = 0
    usage_estimate_usd: float | None = None
    trace_id: str | None = None
    preflight: dict[str, Any] | None = None
    variant: str | None = None
    policy_id: str | None = None
    classifier_tokens: int | None = None
    evaluator_tokens: int | None = None
    searches: int = 0
    web_operations: int = 0


async def _trial_target(
    engine: AsyncEngine,
    user: dict[str, Any],
    name: str,
    case: Trial,
) -> tuple[db.Workspace, db.ApiToken]:
    async with AsyncSession(engine) as s:
        row = await s.get(db.Workspace, user["owner"])
        if not row or row.identity != user["identity"] or not row.registered_at:
            raise HTTPException(401, "Sign in again")
        if row.revision != case.revision:
            raise HTTPException(409, "Workspace changed. Refresh and retry.")
        cfg = db.configuration(row)
        if name not in cfg.aliases:
            raise HTTPException(404, "Unknown alias")
        token = (
            await s.exec(
                select(db.ApiToken).where(
                    db.ApiToken.owner == row.id,
                    db.ApiToken.id == case.token_id,
                    db.ApiToken.issued_to == row.identity,
                )
            )
        ).first()
        if (
            not token
            or token.project not in cfg.projects
            or not Policy.model_validate(token.policy).active()
        ):
            raise HTTPException(403, "Select an active token")
        return row, token


def _trial_payload(name: str, case: Trial) -> dict[str, Any]:
    payload = {**case.request, "model": case.target}
    if case.target != name:
        if case.request.keys() & LIMIT_FIELDS:
            raise HTTPException(400, "A direct baseline cannot enforce alias limits")
        for key in ("validation_schema", "task_id", "routing_task"):
            payload.pop(key, None)
    return payload


async def _result(
    response: httpx.Response,
    case: Trial,
    checks: "list[LocalValidator]",
    elapsed: int,
) -> Result:
    body = await decode(response.content)
    report = body.get("routing", {})
    if not case.execute and response.is_success:
        return Result(
            executed=False,
            status=response.status_code,
            accepted=body["valid"],
            elapsed_ms=elapsed,
            preflight=body,
            error=body.get("error"),
        )

    def tokens(role: str) -> int | None:
        counts = [
            a.get("tokens")
            for a in report.get("auxiliary", [])
            if a["role"] == role and a.get("dispatched")
        ]
        return sum(counts) if all(counts) else None

    costs = report.get("cost") or {}
    incomplete = any(costs.get(k) for k in ("unresolved", "subscription", "local"))
    return Result(
        executed=case.execute,
        variant=report.get("variant"),
        policy_id=report.get("policy_id"),
        classifier_tokens=tokens("classifier"),
        evaluator_tokens=tokens("evaluator"),
        searches=sum(a.get("searches", 0) for a in report.get("attempts", [])),
        web_operations=sum(
            a.get("web_operations", 0) for a in report.get("attempts", [])
        ),
        status=response.status_code,
        elapsed_ms=elapsed,
        error=(body.get("error") or {}).get("code"),
        model=body.get("model"),
        accepted=response.is_success and await compute(accepted, body, case, checks),
        tokens=report.get("total_tokens"),
        trace_id=response.headers.get("X-AI-Trace-ID"),
        retries=report.get("retries", 0),
        usage_estimate_usd=None if incomplete else report.get("usage_estimate_usd"),
    )


async def trial(
    engine: AsyncEngine,
    router: "Router | None",
    user: dict[str, Any],
    name: str,
    case: Trial,
    request: Request,
) -> Result:
    if not router:
        raise HTTPException(503, "Inference unavailable")
    if case.request.keys() & {
        "model",
        "provider",
        "stream",
        "stream_options",
    } or not (case.target == name or "/" in case.target):
        raise HTTPException(
            400, "Choose this alias or a fully qualified direct baseline"
        )

    row, token = await _trial_target(engine, user, name, case)
    start = time.monotonic()
    payload = _trial_payload(name, case)
    try:
        checks = await compute(compile_checks, case.request)
    except Issue as exc:
        return Result(
            executed=False,
            status=400,
            accepted=False,
            elapsed_ms=0,
            error="unsupported_evaluation_schema",
            preflight={"issue": exc.detail},
        )

    async def direct(scope: Scope, receive: Receive, send: Send) -> None:
        scope["benchmark"] = True
        await router.dispatch(scope, receive, send, token, row)

    headers = {"X-AI-Trace": "true", "Content-Type": "application/json"}
    if case.bypass_cache:
        headers["X-AI-Cache"] = "bypass"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=direct), base_url="http://internal"
    ) as client:
        path = "/v1/chat/completions" + ("" if case.execute else "/validate")
        request.scope["execution_deadline"] = start + 3600
        response = await execution.watched(
            request.scope,
            request.receive,
            client.post(path, content=await compute(render, payload), headers=headers),
        )
    elapsed = round(1000 * (time.monotonic() - start))
    return await _result(response, case, checks, elapsed)

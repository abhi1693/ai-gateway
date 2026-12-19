"""Personal workspace pages and APIs for signed-in users."""

from typing import Literal

import analytics
import database as db
import evaluation
import httpx
import insights as model_insights
import monitoring
import provider_oauth
import routing
from auth import Login, auth_routes
from connection_usage import ProviderUsage, Quota, get_usage
from endpoints import validate_destination
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from providers import ProviderChoice, catalog, definition
from pydantic import Field, SecretStr
from settings import (
    FEATURE_DEFAULTS,
    FeatureFlags,
    FeaturePolicy,
    Name,
    Provider,
    Route,
    Strict,
)
from subscriptions import routes
from telemetry import Observer
from token_policy import Policy
from web import mount_pages


class ProviderInput(Strict):
    base_url: str | None = Field(default=None, min_length=1, max_length=2048)
    provider_id: Name
    concurrency: int = Field(default=8, ge=1, le=256)
    method: Literal["api_key", "keyless"]
    api_key: SecretStr | None = None
    projects: list[Name] | None = None


class Switch(Strict):
    model: str
    enabled: bool


class Token(Strict):
    policy: Policy = Field(default_factory=Policy)
    name: str = Field(min_length=1, max_length=100)
    project: Name = "_personal"


class ProviderInfo(Strict):
    base_url: str
    provider_id: Name
    concurrency: int
    provider_name: str
    has_key: bool
    oauth: str | None


class TokenStatus(Strict):
    paused: bool


class TokenEdit(Token):
    project: Name
    policy: Policy


class TokenInfo(Strict):
    pending: bool
    policy: Policy
    requests: int
    last_used: int | None
    used: int
    unreported: int
    id: str
    name: str
    created: int
    project: str


class PoolChange(Strict):
    features: FeatureFlags | None = None
    revision: int
    members: list[Name] = Field(min_length=2, max_length=64)


class FeatureChange(Strict):
    revision: int
    model: str | None = None
    flags: FeatureFlags


class RouteChange(Strict):
    revision: int
    route: Route


class WorkspaceInfo(Strict):
    routes: dict[str, Route]
    pool_features: dict[str, FeatureFlags]
    pools: dict[str, list[str]]
    feature_defaults: FeatureFlags
    features: dict[str, FeaturePolicy]
    owner: str
    revision: int
    providers: dict[str, ProviderInfo]
    disabled: dict[str, list[str]]
    rules: dict[str, dict[str, bool]]
    projects: dict[str, list[str]]
    native_projects: list[str]
    pins: dict[str, str]
    tokens: list[TokenInfo]
    subscriptions: list[str]
    managed_accounts: list[str]
    codex: bool
    csrf_token: str
    provider_catalog: list[ProviderChoice]


class Catalog(Strict):
    insights: dict[str, model_insights.Insight] | None = None
    quota: Quota | None = None
    checked: int | None = None
    source: str
    defaults: list[str] = Field(default_factory=list)
    models: dict[str, str] | None = None
    error: str | None = None


class TokenSecret(Strict):
    id: str
    token: str


class TokenLabel(Strict):
    name: str = Field(min_length=1, max_length=100)


class ConnectionRename(Strict):
    name: Name
    revision: int
    subscription: bool


class Revision(Strict):
    revision: int


def workspace_app(
    engine, login=None, transport=None, *, pools=None, subscriptions=None, router=None
):
    from console import RequestLog, annotate, log
    from sqlalchemy.exc import SQLAlchemyError

    observer = Observer(engine)
    api = FastAPI(
        openapi_url=None, docs_url=None, redoc_url=None, lifespan=observer.lifespan
    )
    api.state.observer = observer
    api.add_middleware(RequestLog, observer=observer)
    login = login or Login.load()
    clients = provider_oauth.Clients()
    entries, choices = catalog(
        login.allowed_endpoints if login else [], clients.google_enabled
    )
    require = auth_routes(api, engine, login, transport)
    session = Depends(require)

    @api.exception_handler(Exception)
    async def unexpected(request, exc):
        # Starlette's outer error handler runs after the HTTP middleware.
        # Keep its generated ID even on an unhandled application error.
        clock = request.scope.get("timeline")
        headers = {"Cache-Control": "no-store", "X-Should-Retry": "false"}
        if clock:
            headers["X-Request-ID"] = clock.id
        return JSONResponse(
            {"detail": "Internal server error"}, status_code=500, headers=headers
        )

    @api.exception_handler(SQLAlchemyError)
    async def unavailable(request, exc):
        annotate(error="configuration_unavailable")
        log.warning("Database unavailable (%s)", type(exc).__name__)
        return JSONResponse(
            {"detail": "Workspace temporarily unavailable"},
            status_code=503,
            headers={"Cache-Control": "no-store", "X-Should-Retry": "false"},
        )

    @api.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        from contracts import Issue

        for error in exc.errors():
            problem = error.get("ctx", {}).get("error")
            if isinstance(problem, Issue):
                reason = problem.detail["code"].replace("_", " ")
                pointer = problem.detail["pointer"][:160] or "root"
                return JSONResponse(
                    {"detail": f"Output schema at {pointer} has an error ({reason})."},
                    422,
                )
        return JSONResponse({"detail": "Invalid input"}, 422)

    def run(user, action, **kw):
        try:
            result = db.mutate(engine, user["owner"], action, **kw)
        except db.ConnectionConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except (ValueError, OSError):
            raise HTTPException(400, "Invalid operation") from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    mount_pages(api, require)
    monitoring.install(api, session, engine, pools)
    routes(api, session, subscriptions)
    provider_oauth.routes(api, session, engine, entries, clients, transport)

    @api.get(
        "/api/workspace/providers/{name}/usage",
        operation_id="getProviderUsage",
        response_model=ProviderUsage,
    )
    async def provider_usage(name: Name, user=session):
        report = await get_usage(engine, pools, user["owner"], name)
        return JSONResponse(report.model_dump(), headers={"Cache-Control": "no-store"})

    @api.get(
        "/api/workspace/models",
        operation_id="listModels",
        response_model=list[Catalog],
    )
    async def models(response: Response, user=session):
        import asyncio

        def load():
            with db.Session(engine) as s:
                return s.get(db.Workspace, user["owner"])

        row = await asyncio.to_thread(load)
        pool = (pools or {}).get(row.id)
        response.headers["Cache-Control"] = "no-store"
        return await model_insights.refresh(
            engine, row, list(pool.accounts) if pool else []
        )

    @api.put(
        "/api/workspace/providers/{name}/metadata",
        operation_id="saveModelMetadata",
        response_model=Revision,
    )
    def override(name: Name, body: model_insights.OverrideInput, user=session):
        return Revision(revision=model_insights.save_override(engine, user, name, body))

    @api.get(
        "/api/workspace", operation_id="getWorkspace", response_model=WorkspaceInfo
    )
    def config(user=session):
        data = db.mutate(engine, user["owner"], "show")
        for provider in data["providers"].values():
            url = provider["base_url"]
            if provider["oauth"]:
                item = provider_oauth.destination(provider["oauth"])[0]
            else:
                item = definition(url, provider["provider_id"])
            provider.pop("token_field")
            provider.update(provider_id=item.id, provider_name=item.name)
        info = WorkspaceInfo(
            **data,
            feature_defaults=FEATURE_DEFAULTS,
            csrf_token=user["csrf"],
            provider_catalog=choices,
        )
        return JSONResponse(info.model_dump(), headers={"Cache-Control": "no-store"})

    @api.post(
        "/api/workspace/routes/{name}",
        operation_id="createRoute",
        response_model=Revision,
    )
    @api.put(
        "/api/workspace/routes/{name}",
        operation_id="updateRoute",
        response_model=Revision,
    )
    def save_route(request: Request, name: Name, body: RouteChange, user=session):
        return run(
            user,
            "create_route" if request.method == "POST" else "update_route",
            name=name,
            route=body.route,
            revision=body.revision,
        )

    @api.delete(
        "/api/workspace/routes/{name}",
        operation_id="deleteRoute",
        response_model=Revision,
    )
    def delete_route(name: Name, revision: int, user=session):
        return run(user, "delete_route", name=name, revision=revision)

    @api.get(
        "/api/workspace/routes/{name}/report",
        operation_id="getRouteReport",
        response_model=analytics.Report,
    )
    def route_report(
        name: Name, response: Response, days: int = Query(7, ge=1, le=30), user=session
    ):
        response.headers["Cache-Control"] = "no-store"
        return analytics.report(engine, user["owner"], name, days)

    @api.post(
        "/api/workspace/routes/{name}/evaluate",
        operation_id="evaluateRoute",
        response_model=evaluation.Result,
    )
    async def evaluate_route(
        name: Name,
        body: evaluation.Trial,
        request: Request,
        response: Response,
        user=session,
    ):
        response.headers["Cache-Control"] = "no-store"
        return await evaluation.trial(engine, router, user, name, body, request)

    @api.post(
        "/api/workspace/routes/{name}/simulate",
        operation_id="simulateRoute",
        response_model=list[routing.Candidate],
    )
    async def simulate(
        name: Name, body: routing.Simulation, response: Response, user=session
    ):
        response.headers["Cache-Control"] = "no-store"
        return await routing.simulate(
            engine, user["owner"], name, body, (pools or {}).get(user["owner"]), router
        )

    @api.post(
        "/api/workspace/pools/{name}",
        operation_id="createPool",
        response_model=Revision,
    )
    @api.put(
        "/api/workspace/pools/{name}",
        operation_id="updatePool",
        response_model=Revision,
    )
    def save_pool(request: Request, name: Name, body: PoolChange, user=session):
        return run(
            user,
            "create_pool" if request.method == "POST" else "update_pool",
            name=name,
            members=body.members,
            pool_features=body.features,
            revision=body.revision,
        )

    @api.delete(
        "/api/workspace/pools/{name}",
        operation_id="deletePool",
        response_model=Revision,
    )
    def delete_pool(name: Name, revision: int, user=session):
        return run(user, "delete_pool", name=name, revision=revision)

    @api.put(
        "/api/workspace/features/{name}",
        operation_id="saveFeatures",
        response_model=Revision,
    )
    def save_features(name: Name, body: FeatureChange, user=session):
        return run(user, "features", name=name, feature_change=body)

    @api.post(
        "/api/workspace/providers/{name}",
        operation_id="createProvider",
        response_model=Revision,
    )
    @api.put(
        "/api/workspace/providers/{name}",
        operation_id="updateProvider",
        response_model=Revision,
    )
    def save(request: Request, name: Name, body: ProviderInput, user=session):
        selected = next((p for p in choices if p.id == body.provider_id), None)
        if not selected or body.method not in selected.methods:
            raise HTTPException(403, "Provider or authentication method unavailable")
        item = entries[body.provider_id]
        key = body.api_key.get_secret_value() if body.api_key is not None else None
        if body.method == "keyless":
            if key:
                raise HTTPException(400, "This connection does not accept a key")
            key = ""
        elif key == "" or (request.method == "POST" and key is None):
            raise HTTPException(400, "An API key is required")
        url = body.base_url if body.base_url is not None else selected.base_url
        if not url:
            raise HTTPException(422, "Enter the API base URL.")
        url = url.rstrip("/")
        if body.method == "api_key" and not url.startswith("https://"):
            raise HTTPException(422, "API keys require HTTPS.")
        try:
            if url != item.url.rstrip("/"):
                validate_destination(url)
            provider = Provider(
                provider_id=item.id,
                base_url=url,
                allow_private_http=body.method == "keyless"
                and url.startswith("http://"),
                concurrency=body.concurrency,
                token_field=item.token_field,
            )
        except (ValueError, httpx.InvalidURL, OSError):
            raise HTTPException(
                422,
                "Use a reachable public HTTPS or approved private API base URL without credentials, queries or fragments.",
            ) from None
        return run(
            user,
            "add" if request.method == "POST" else "update",
            name=name,
            provider=provider,
            key=key,
            method=body.method,
            projects=body.projects,
        )

    @api.patch(
        "/api/workspace/connections/{name}",
        operation_id="renameConnection",
        response_model=Revision,
    )
    async def rename_connection(name: Name, body: ConnectionRename, user=session):
        import asyncio

        try:
            if subscriptions:
                revision = await subscriptions.rename(
                    user, name, body.name, body.revision, body.subscription
                )
            elif body.subscription:
                raise HTTPException(503, "Subscription worker unavailable.")
            else:
                revision = await asyncio.to_thread(
                    db.rename_connection,
                    engine,
                    user,
                    name,
                    body.name,
                    body.revision,
                    False,
                )
        except db.ConnectionConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError:
            raise HTTPException(409, "Could not rename connection.") from None
        return Revision(revision=revision)

    @api.delete(
        "/api/workspace/providers/{name}",
        operation_id="deleteProvider",
        response_model=Revision,
    )
    def remove(name: Name, user=session):
        return run(user, "remove", name=name)

    @api.put(
        "/api/workspace/providers/{name}/models",
        operation_id="saveModelRule",
        response_model=Revision,
    )
    def switch(name: Name, body: Switch, user=session):
        return run(
            user, "enable" if body.enabled else "disable", name=name, model=body.model
        )

    @api.delete(
        "/api/workspace/providers/{name}/models",
        operation_id="deleteModelRule",
        response_model=Revision,
    )
    def reset(name: Name, model: str, user=session):
        return run(user, "reset", name=name, model=model)

    @api.post(
        "/api/workspace/tokens", operation_id="createToken", response_model=TokenSecret
    )
    def create(body: Token, user=session):
        try:
            result = db.issue(engine, user, body.name, body.project, body.policy)
        except ValueError:
            raise HTTPException(
                400, "Check the name, expiration and connection selection"
            ) from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @api.put(
        "/api/workspace/tokens/{identifier}",
        operation_id="updateToken",
        response_model=dict[str, str],
    )
    def edit(identifier: str, body: TokenEdit, user=session):
        try:
            return db.manage_token(engine, user, identifier, body)
        except ValueError:
            raise HTTPException(
                400, "Check the token, expiration and selected connections."
            ) from None

    @api.put(
        "/api/workspace/tokens/{identifier}/status",
        operation_id="setTokenStatus",
        response_model=dict[str, str],
    )
    def status(identifier: str, body: TokenStatus, user=session):
        try:
            return db.manage_token(engine, user, identifier, paused=body.paused)
        except ValueError:
            raise HTTPException(404, "Token unavailable") from None

    @api.post(
        "/api/workspace/tokens/{identifier}/rotate",
        operation_id="rotateToken",
        response_model=TokenSecret,
    )
    def rotate(identifier: str, user=session):
        try:
            return JSONResponse(
                db.manage_token(engine, user, identifier),
                headers={"Cache-Control": "no-store"},
            )
        except ValueError:
            raise HTTPException(404, "Token unavailable") from None

    @api.patch(
        "/api/workspace/tokens/{identifier}",
        operation_id="renameToken",
        response_model=dict[str, str],
    )
    def rename(identifier: str, body: TokenLabel, user=session):
        return run(user, "rename", name=identifier, label=body.name)

    @api.delete(
        "/api/workspace/tokens/{identifier}",
        operation_id="revokeToken",
        response_model=dict[str, bool],
    )
    def revoke(identifier: str, user=session):
        return run(user, "revoke", name=identifier)

    return api

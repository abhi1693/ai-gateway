"""Account and workspace pages and APIs for signed-in users."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING, Annotated, Any, TypedDict, Unpack

import httpx
from api import (
    account_invitations,
    account_members,
    accounts,
    onboarding,
    playground,
    workspace_jobs,
)
from api.errors import BrowserRoute, error_response
from api.subscriptions import Subscriptions, routes
from api.web import mount_pages
from api.workspace_connections import (
    ConnectionReport,
    ConnectionTest,
    ProviderCredentials,
    ProviderInput,
    WorkspaceConnections,
)
from caching import api as cache_api
from caching.config import Cache
from catalog_sync import insights as model_insights
from concurrency.async_work import compute
from config.settings import (
    FEATURE_DEFAULTS,
    AccountDefaults,
    Alias,
    CircuitBreaker,
    FeatureFlags,
    FeaturePolicy,
    Name,
    Provider,
    QuotaCaps,
    Strict,
)
from costs import api as costs_api
from costs import totals
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, params
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from identity import provider_oauth
from identity.access import Role
from identity.auth import Login, auth_routes
from identity.token_policy import Policy, TokenState
from inference import evaluation, searxng
from inference.circuits import Health
from inference.pool import Pool
from media import content_files
from model_registry import api as registry_api
from observability import analytics, monitoring
from observability.connection_usage import ProviderUsage, Quota, get_usage
from observability.telemetry import Observer
from providers import ProviderChoice, catalog, definition
from providers.profile import Profile
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

if TYPE_CHECKING:
    from inference.service import Router


class Switch(Strict):
    model: str
    enabled: bool


class Token(Strict):
    policy: Policy = Field(default_factory=Policy)
    name: str = Field(min_length=1, max_length=100)
    project: Name = "_personal"


class VideoSetting(Strict):
    revision: int
    enabled: bool


class ProviderInfo(Strict):
    video_generation: bool | None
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
    status: TokenState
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


class FeatureChange(AccountDefaults):
    model: str | None = None


class AliasChange(Strict):
    revision: int
    alias: Alias


class WorkspaceInfo(Strict):
    quota_caps: dict[str, QuotaCaps]
    quota_tracking: dict[str, QuotaCaps]
    circuits: dict[str, list[Health]] = Field(default_factory=dict)
    searxng_configured: bool = False
    aliases: dict[str, Alias]
    feature_defaults: FeatureFlags
    features: dict[str, FeaturePolicy]
    owner: str
    revision: int
    providers: dict[str, ProviderInfo]
    connection_ids: dict[str, str]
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
    role: Role
    # Whether any request here has ever succeeded. Setup is over once it has.
    answered: bool
    provider_catalog: list[ProviderChoice]


ModelInsights = dict[str, model_insights.Insight]
INSIGHTS = TypeAdapter(ModelInsights)
INSIGHT_BATCH = 96


class Catalog(Strict):
    insights: ModelInsights | None = None
    quota: Quota | None = None
    checked: int | None = None
    source: str
    defaults: list[str] = Field(default_factory=list)
    models: dict[str, str] | None = None
    error: str | None = None


def catalog_bytes(item: dict[str, Any], *, separate: bool = False) -> bytes:
    if separate:
        metadata = Catalog.model_validate({**item, "insights": None})
        return metadata.model_dump_json(exclude={"insights"}).encode()
    return Catalog.model_validate(item).model_dump_json().encode()


def insight_bytes(batch: tuple[tuple[str, Any], ...]) -> bytes:
    return INSIGHTS.dump_json(INSIGHTS.validate_python(dict(batch), strict=True))


async def catalogs_response(items: list[dict[str, Any]]) -> Response:
    # Validate before sending any bytes. Large catalogs otherwise create and
    # discard thousands of nested Pydantic models in one event loop turn.
    parts = [b"["]
    for index, item in enumerate(items):
        if index:
            parts.append(b",")
        details = item.get("insights")
        if not isinstance(details, dict) or len(details) <= INSIGHT_BATCH:
            parts.append(await compute(catalog_bytes, item))
            continue
        # Only join object fragments produced by the typed serializers.
        # All keys, including provider-supplied model IDs, are JSON encoded.
        metadata = await compute(catalog_bytes, item, separate=True)
        parts.extend((metadata[:-1], b',"insights":{'))
        for i, batch in enumerate(batched(details.items(), INSIGHT_BATCH)):
            if i:
                parts.append(b",")
            encoded = await compute(insight_bytes, batch)
            parts.append(encoded[1:-1])
        parts.append(b"}}")
    parts.append(b"]")
    return Response(
        await compute(b"".join, parts),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


class TokenSecret(Strict):
    id: str
    token: str


class TokenLabel(Strict):
    name: str = Field(min_length=1, max_length=100)


class ConnectionChanges(TypedDict, total=False):
    defaults: FeatureFlags | None
    video_generation: bool | None
    circuit_breaker: CircuitBreaker | None
    provider: Provider
    key: str | None
    method: str


class ConnectionUpdate(Strict):
    circuit_breaker: CircuitBreaker | None = None
    name: Name
    revision: int
    subscription: bool
    settings: ProviderCredentials | None = None
    defaults: FeatureFlags | None = None
    video_generation: bool | None = None


class Revision(Strict):
    revision: int


class SubscriptionBudget(Revision):
    quota_caps: QuotaCaps
    quota_tracking: QuotaCaps = Field(default_factory=dict)


MUTATION_ERRORS: dict[int | str, dict[str, Any]] = {
    400: error_response("The workspace change is invalid."),
    404: error_response("The workspace or connection no longer exists."),
    409: error_response("The workspace or connection changed."),
    503: error_response("The workspace is temporarily unavailable."),
}


def _validation_message(action: str, exc: ValidationError) -> str:
    # Other configuration errors can contain credentials. Only expose
    # messages explicitly authored for the alias editor.
    from inference.alias_graph import GraphError

    if action in ("create_alias", "update_alias"):
        for error in exc.errors(include_input=False, include_url=False):
            problem = error.get("ctx", {}).get("error")
            if isinstance(problem, GraphError):
                return str(problem)
    return "Invalid operation"


@dataclass
class WorkspaceMutations:
    engine: AsyncEngine
    cache: Cache

    async def __call__(
        self,
        user: dict[str, Any],
        action: str,
        *,
        name: str,
        **changes: Unpack[db.WorkspaceChanges],
    ) -> JSONResponse:
        headers = {"Cache-Control": "no-store"}
        try:
            result = await db.mutate(
                self.engine, user["owner"], action, name=name, user=user, **changes
            )
        except db.WorkspaceMissing:
            raise
        except db.ConnectionConflict as exc:
            raise HTTPException(409, str(exc), headers=headers) from None
        except ValidationError as exc:
            raise HTTPException(
                400, _validation_message(action, exc), headers=headers
            ) from None
        except (ValueError, OSError):
            raise HTTPException(400, "Invalid operation", headers=headers) from None
        if action == "revoke":
            await self.cache.purge(user["owner"], "token", name)
        if action in ("delete_alias", "update_alias"):
            await self.cache.purge(user["owner"], "alias", name)
        return JSONResponse(result, headers=headers)


def _install_errors(api: FastAPI) -> None:
    from api.console import annotate, log
    from sqlalchemy.exc import SQLAlchemyError

    @api.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        # Starlette's outer error handler runs after the HTTP middleware.
        # Keep its generated ID even on an unhandled application error.
        clock = request.scope.get("timeline")
        headers = {"Cache-Control": "no-store", "X-Should-Retry": "false"}
        if clock:
            headers["X-Request-ID"] = clock.id
        return JSONResponse(
            {"detail": "Internal server error"}, status_code=500, headers=headers
        )

    @api.exception_handler(db.WorkspaceMissing)
    async def missing_workspace(
        request: Request, exc: db.WorkspaceMissing
    ) -> JSONResponse:
        return JSONResponse(
            {"detail": "Workspace not found"},
            status_code=404,
            headers={"Cache-Control": "no-store"},
        )

    @api.exception_handler(SQLAlchemyError)
    async def unavailable(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        annotate(error="configuration_unavailable")
        log.warning("Database unavailable (%s)", type(exc).__name__)
        return JSONResponse(
            {"detail": "Workspace temporarily unavailable"},
            status_code=503,
            headers={"Cache-Control": "no-store", "X-Should-Retry": "false"},
        )

    @api.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        from protocols.contracts import Issue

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


def workspace_response(
    data: dict[str, Any], user: dict[str, Any], choices: list[ProviderChoice]
) -> JSONResponse:
    by_id = {
        item.id: Profile.model_validate(item.profile)
        for item in data.pop("provider_profiles")
    }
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
        searxng_configured=bool(searxng.endpoint()),
        csrf_token=user["csrf"],
        role=user["role"],
        provider_catalog=[
            choice.model_copy(update={"profile": by_id.get(choice.id)})
            for choice in choices
        ],
    )
    return JSONResponse(info.model_dump(), headers={"Cache-Control": "no-store"})


def _provider_usage_routes(
    api: FastAPI,
    session: params.Depends,
    run: WorkspaceMutations,
    pools: dict[str, Pool] | None,
) -> None:
    engine = run.engine

    @api.put(
        "/api/workspace/providers/{name}/video",
        operation_id="setVideoGeneration",
        response_model=Revision,
        responses=MUTATION_ERRORS,
    )
    async def set_video(
        name: Name, body: VideoSetting, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        return await run(
            user,
            "enable_video" if body.enabled else "disable_video",
            name=name,
            revision=body.revision,
        )

    @api.put(
        "/api/workspace/providers/{name}/quota-budget",
        operation_id="setSubscriptionBudget",
        response_model=Revision,
        responses={
            **MUTATION_ERRORS,
            422: error_response("The input or subscription quota window is invalid."),
        },
    )
    async def subscription_budget(
        name: Name, body: SubscriptionBudget, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        if body.quota_caps.keys() & body.quota_tracking.keys():
            raise HTTPException(422, "Choose one policy per window")
        windows = body.quota_caps.keys() | body.quota_tracking.keys()
        if windows:
            report = await get_usage(engine, pools, user["owner"], name)
            if not report.subscription or not report.quota:
                raise HTTPException(422, "Subscription usage unavailable")
            supported = {
                str(w.minutes)
                for w in report.quota.windows
                if w.minutes and w.used_percent is not None
            }
            if windows - supported:
                raise HTTPException(422, "Choose a reported subscription window")
        return await run(
            user,
            "quota_caps",
            name=name,
            revision=body.revision,
            quota_caps=body.quota_caps,
            quota_tracking=body.quota_tracking,
        )

    @api.get(
        "/api/workspace/providers/{name}/usage",
        operation_id="getProviderUsage",
        response_model=ProviderUsage,
    )
    async def provider_usage(
        name: Name, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        report = await get_usage(engine, pools, user["owner"], name)
        return JSONResponse(report.model_dump(), headers={"Cache-Control": "no-store"})


def _catalog_routes(
    api: FastAPI,
    session: params.Depends,
    engine: AsyncEngine,
    pools: dict[str, Pool] | None,
    choices: list[ProviderChoice],
) -> None:
    @api.get(
        "/api/workspace/models",
        operation_id="listModels",
        response_model=list[Catalog],
    )
    async def models(
        user: Annotated[dict[str, Any], session],
        account: Annotated[
            list[Name] | None,
            Query(
                max_length=128,
                description="Only refresh these provider accounts in the current workspace.",
            ),
        ] = None,
    ) -> Response:
        async with AsyncSession(engine) as active:
            row = await db.require_workspace(active, user["owner"])
        pool = (pools or {}).get(row.id)
        items = await model_insights.refresh(
            engine,
            row,
            list(pool.accounts) if pool else [],
            names=set(account) if account is not None else None,
        )
        return await catalogs_response(items)

    @api.put(
        "/api/workspace/providers/{name}/metadata",
        operation_id="saveModelMetadata",
    )
    async def override(
        name: Name,
        body: model_insights.OverrideInput,
        user: Annotated[dict[str, Any], session],
    ) -> Revision:
        return Revision(
            revision=await model_insights.save_override(engine, user, name, body)
        )

    @api.get(
        "/api/workspace", operation_id="getWorkspace", response_model=WorkspaceInfo
    )
    async def config(user: Annotated[dict[str, Any], session]) -> JSONResponse:
        data = await db.mutate(engine, user["owner"], "show", include_profiles=True)
        data["answered"] = await totals.answered(engine, user["owner"])
        return await compute(workspace_response, data, user, choices)


def _alias_routes(
    api: FastAPI,
    session: params.Depends,
    run: WorkspaceMutations,
    router: "Router | None",
) -> None:
    engine = run.engine

    @api.post(
        "/api/workspace/aliases/{name}",
        operation_id="createAlias",
        response_model=Revision,
        responses={
            **MUTATION_ERRORS,
            400: error_response("The alias or its search provider is invalid."),
        },
    )
    @api.put(
        "/api/workspace/aliases/{name}",
        operation_id="updateAlias",
        response_model=Revision,
        responses={
            **MUTATION_ERRORS,
            400: error_response("The alias or its search provider is invalid."),
        },
    )
    async def save_alias(
        request: Request,
        name: Name,
        body: AliasChange,
        user: Annotated[dict[str, Any], session],
    ) -> JSONResponse:
        if body.alias.search_provider == "searxng" and not searxng.endpoint():
            raise HTTPException(400, "SearXNG is not configured.")
        return await run(
            user,
            "create_alias" if request.method == "POST" else "update_alias",
            name=name,
            alias=body.alias,
            revision=body.revision,
        )

    @api.delete(
        "/api/workspace/aliases/{name}",
        operation_id="deleteAlias",
        response_model=Revision,
        responses=MUTATION_ERRORS,
    )
    async def delete_alias(
        name: Name, revision: int, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        return await run(user, "delete_alias", name=name, revision=revision)

    @api.get(
        "/api/workspace/aliases/{name}/report",
        operation_id="getAliasReport",
    )
    async def alias_report(
        name: Name,
        response: Response,
        user: Annotated[dict[str, Any], session],
        days: Annotated[int, Query(ge=1, le=30)] = 7,
    ) -> analytics.Report:
        response.headers["Cache-Control"] = "no-store"
        return await analytics.report(engine, user["owner"], name, days)

    @api.post(
        "/api/workspace/aliases/{name}/evaluate",
        operation_id="evaluateAlias",
        max_body_size=content_files.WIRE_LIMIT + 4096,
    )
    async def evaluate_alias(
        name: Name,
        body: evaluation.Trial,
        request: Request,
        response: Response,
        user: Annotated[dict[str, Any], session],
    ) -> evaluation.Result:
        response.headers["Cache-Control"] = "no-store"
        return await evaluation.trial(engine, router, user, name, body, request)


async def _connection_changes(
    connections: WorkspaceConnections, body: ConnectionUpdate
) -> ConnectionChanges:
    changes: ConnectionChanges = {
        "defaults": body.defaults,
        "video_generation": body.video_generation,
        "circuit_breaker": body.circuit_breaker,
    }
    if body.settings is not None:
        if body.subscription:
            raise HTTPException(422, "Subscriptions use device login.")
        provider, key = await connections.prepare(body.settings, creating=False)
        changes["provider"] = provider
        changes["method"] = body.settings.method
        changes["key"] = key
    return changes


def _connection_routes(
    api: FastAPI,
    session: params.Depends,
    run: WorkspaceMutations,
    connections: WorkspaceConnections,
    subscriptions: Subscriptions | None,
) -> None:
    engine = run.engine

    @api.put(
        "/api/workspace/features/{name}",
        operation_id="saveFeatures",
        response_model=Revision,
        responses=MUTATION_ERRORS,
    )
    async def save_features(
        name: Name, body: FeatureChange, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        return await run(user, "features", name=name, feature_change=body)

    @api.post(
        "/api/workspace/connections/test",
        operation_id="testConnection",
    )
    async def test_connection(
        body: ConnectionTest,
        response: Response,
        user: Annotated[dict[str, Any], session],
    ) -> ConnectionReport:
        """Read the model catalog using a draft or an existing account. No inference."""
        response.headers["Cache-Control"] = "no-store"
        return await connections.test(user["owner"], body)

    @api.post(
        "/api/workspace/providers/{name}",
        operation_id="createProvider",
        response_model=Revision,
        responses=MUTATION_ERRORS,
    )
    @api.put(
        "/api/workspace/providers/{name}",
        operation_id="updateProvider",
        response_model=Revision,
        responses=MUTATION_ERRORS,
    )
    async def save(
        request: Request,
        name: Name,
        body: ProviderInput,
        user: Annotated[dict[str, Any], session],
    ) -> JSONResponse:
        provider, key = await connections.prepare(
            body, creating=request.method == "POST"
        )
        return await run(
            user,
            "add" if request.method == "POST" else "update",
            name=name,
            provider=provider,
            key=key,
            method=body.method,
            projects=body.projects,
            revision=body.revision,
            defaults=body.defaults,
            circuit_breaker=body.circuit_breaker,
            video_generation=body.video_generation,
        )

    @api.patch(
        "/api/workspace/connections/{name}",
        operation_id="updateConnection",
        responses={
            422: error_response(
                "The input is invalid or the subscription requires device login."
            ),
            400: error_response("The provider or permissions are invalid."),
            503: error_response("The subscription worker is unavailable."),
            409: error_response(
                "The update conflicts with the current connection state."
            ),
        },
    )
    async def update_connection(
        name: Name, body: ConnectionUpdate, user: Annotated[dict[str, Any], session]
    ) -> Revision:
        changes = await _connection_changes(connections, body)
        args = user, name, body.name, body.revision, body.subscription
        try:
            if subscriptions:
                revision = await subscriptions.update_connection(*args, **changes)
            elif body.subscription and name != body.name:
                raise HTTPException(503, "Subscription worker unavailable.")
            else:
                revision = await db.update_connection(engine, *args, **changes)
        except db.ConnectionConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError:
            raise HTTPException(
                400, "Check this account’s provider and permissions."
            ) from None
        return Revision(revision=revision)

    @api.delete(
        "/api/workspace/providers/{name}",
        operation_id="deleteProvider",
        response_model=Revision,
        responses=MUTATION_ERRORS,
    )
    async def remove(
        name: Name, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        return await run(user, "remove", name=name)

    @api.put(
        "/api/workspace/providers/{name}/models",
        operation_id="saveModelRule",
        response_model=Revision,
        responses=MUTATION_ERRORS,
    )
    async def switch(
        name: Name, body: Switch, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        return await run(
            user, "enable" if body.enabled else "disable", name=name, model=body.model
        )

    @api.delete(
        "/api/workspace/providers/{name}/models",
        operation_id="deleteModelRule",
        response_model=Revision,
        responses=MUTATION_ERRORS,
    )
    async def reset(
        name: Name, model: str, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        return await run(user, "reset", name=name, model=model)


def _token_routes(
    api: FastAPI, session: params.Depends, run: WorkspaceMutations
) -> None:
    engine = run.engine
    cache = run.cache

    @api.post(
        "/api/workspace/tokens",
        operation_id="createToken",
        response_model=TokenSecret,
        responses={
            400: error_response(
                "The token name, expiration or connection selection is invalid."
            )
        },
    )
    async def create(
        body: Token, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        try:
            result = await db.issue(engine, user, body.name, body.project, body.policy)
        except ValueError:
            raise HTTPException(
                400, "Check the name, expiration and connection selection"
            ) from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @api.put(
        "/api/workspace/tokens/{identifier}",
        operation_id="updateToken",
        responses={
            400: error_response(
                "The token, expiration or selected connections are invalid."
            )
        },
    )
    async def edit(
        identifier: str, body: TokenEdit, user: Annotated[dict[str, Any], session]
    ) -> dict[str, str]:
        try:
            result = await db.manage_token(engine, user, identifier, body)
            await cache.purge(user["owner"], "token", identifier)
            return result
        except ValueError:
            raise HTTPException(
                400, "Check the token, expiration and selected connections."
            ) from None

    @api.put(
        "/api/workspace/tokens/{identifier}/status",
        operation_id="setTokenStatus",
        responses={404: error_response("The token is unavailable.")},
    )
    async def status(
        identifier: str, body: TokenStatus, user: Annotated[dict[str, Any], session]
    ) -> dict[str, str]:
        try:
            result = await db.manage_token(engine, user, identifier, paused=body.paused)
            if body.paused:
                await cache.purge(user["owner"], "token", identifier)
            return result
        except ValueError:
            raise HTTPException(404, "Token unavailable") from None

    @api.post(
        "/api/workspace/tokens/{identifier}/rotate",
        operation_id="rotateToken",
        response_model=TokenSecret,
        responses={404: error_response("The token is unavailable.")},
    )
    async def rotate(
        identifier: str, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        try:
            result = await db.manage_token(engine, user, identifier)
            await cache.purge(user["owner"], "token", identifier)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except ValueError:
            raise HTTPException(404, "Token unavailable") from None

    @api.patch(
        "/api/workspace/tokens/{identifier}",
        operation_id="renameToken",
        response_model=dict[str, str],
        responses=MUTATION_ERRORS,
    )
    async def rename(
        identifier: str, body: TokenLabel, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        return await run(user, "rename", name=identifier, label=body.name)

    @api.delete(
        "/api/workspace/tokens/{identifier}",
        operation_id="revokeToken",
        response_model=dict[str, bool],
        responses=MUTATION_ERRORS,
    )
    async def revoke(
        identifier: str, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        return await run(user, "revoke", name=identifier)


def workspace_app(
    engine: AsyncEngine,
    login: Login | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    pools: dict[str, Pool] | None = None,
    subscriptions: Subscriptions | None = None,
    router: "Router | None" = None,
) -> FastAPI:
    from contextlib import asynccontextmanager

    from api.console import RequestLog

    observer = Observer(
        engine, background_engine=router.jobs.engine if router is not None else None
    )

    cache = router.cache if router is not None else Cache()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with observer.lifespan(app), cache.lifespan():
            if router is not None:
                async with router.jobs.lifespan(observer):
                    yield
            else:
                yield

    api = FastAPI(
        title="AI Gateway",
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    api.router.route_class = BrowserRoute
    api.state.observer = observer
    api.add_middleware(RequestLog, observer=observer)
    login = login or Login.load()
    clients = provider_oauth.Clients()
    entries, choices = catalog(google=clients.google_enabled)
    connections = WorkspaceConnections(engine, entries, choices, pools)
    account, require, person = auth_routes(api, engine, login, transport)
    account_session = Depends(account)
    session = Depends(require)

    _install_errors(api)
    accounts.install(api, account_session, engine, subscriptions, cache)
    onboarding.install(api, Depends(person), engine)
    account_members.install(api, Depends(person), engine)
    account_invitations.install(api, Depends(person), engine)
    cache_api.install(api, session, account_session, engine, cache, require)
    registry_api.install(api, engine, account_session, session, choices)
    mount_pages(api, account, require, login)
    monitoring.install(api, session, account_session, engine, pools)
    costs_api.install(api, session, account_session, engine)
    workspace_jobs.install(api, session, engine, router, require)
    playground.install(api, session, engine, router, require)
    routes(api, session, subscriptions)
    provider_oauth.routes(
        api, session, account_session, engine, entries, clients, transport
    )
    run = WorkspaceMutations(engine, cache)
    _provider_usage_routes(api, session, run, pools)
    _catalog_routes(api, session, engine, pools, choices)
    _alias_routes(api, session, run, router)
    _connection_routes(api, session, run, connections, subscriptions)
    _token_routes(api, session, run)
    return api

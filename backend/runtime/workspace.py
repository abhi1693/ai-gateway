"""Account and workspace pages and APIs for signed-in users."""

from itertools import batched
from time import monotonic
from typing import Annotated, Literal

import accounts
import analytics
import content_files
import database as db
import evaluation
import httpx
import insights as model_insights
import monitoring
import playground
import provider_oauth
import searxng
import workspace_jobs
from async_work import compute
from auth import Login, auth_routes
from caching import api as cache_api
from caching.config import Cache
from circuits import Health
from connection_usage import ProviderUsage, Quota, get_usage
from costs import api as costs_api
from endpoints import validate_destination
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from model_registry import api as registry_api
from model_registry.schema import Profile
from providers import ProviderChoice, catalog, definition
from pydantic import Field, SecretStr, TypeAdapter, ValidationError
from settings import (
    FEATURE_DEFAULTS,
    AccountDefaults,
    Alias,
    CircuitBreaker,
    FeatureFlags,
    FeaturePolicy,
    Name,
    Provider,
    Strict,
)
from subscriptions import routes
from telemetry import Observer
from token_policy import Policy, TokenState
from web import mount_pages

import catalog as discovery


class ProviderCredentials(Strict):
    base_url: str | None = Field(
        default=None,
        min_length=1,
        max_length=2048,
        description=(
            "Local providers accept a custom URL or their configured default. "
            "Omit this field for other providers. A different URL is rejected."
        ),
    )
    provider_id: Name
    concurrency: int = Field(default=8, ge=1, le=256)
    method: Literal["api_key", "keyless"]
    api_key: SecretStr | None = None


class ProviderInput(ProviderCredentials):
    circuit_breaker: CircuitBreaker | None = None
    projects: list[Name] | None = None
    revision: int | None = None
    defaults: FeatureFlags | None = None
    video_generation: bool | None = None


class ConnectionTest(Strict):
    account: Name | None = None
    settings: ProviderCredentials | None = None


class ConnectionReport(Strict):
    models: int
    duration_ms: int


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


def catalog_bytes(item, *, separate=False):
    if separate:
        metadata = Catalog.model_validate({**item, "insights": None})
        return metadata.model_dump_json(exclude={"insights"}).encode()
    return Catalog.model_validate(item).model_dump_json().encode()


def insight_bytes(batch):
    return INSIGHTS.dump_json(INSIGHTS.validate_python(dict(batch), strict=True))


async def catalogs_response(items):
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


def workspace_app(
    engine, login=None, transport=None, *, pools=None, subscriptions=None, router=None
):
    from contextlib import asynccontextmanager

    from console import RequestLog, annotate, log
    from sqlalchemy.exc import SQLAlchemyError

    observer = Observer(
        engine, background_engine=router.jobs.engine if router is not None else None
    )

    cache = router.cache if router is not None else Cache()

    @asynccontextmanager
    async def lifespan(app):
        async with observer.lifespan(app), cache.lifespan():
            if router is not None and engine is not None:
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
    api.state.observer = observer
    api.add_middleware(RequestLog, observer=observer)
    login = login or Login.load()
    clients = provider_oauth.Clients()
    entries, choices = catalog(
        login.allowed_endpoints if login else [], clients.google_enabled
    )
    account, require = auth_routes(api, engine, login, transport)
    account_session = Depends(account)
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

    @api.exception_handler(db.WorkspaceMissing)
    async def missing_workspace(request, exc):
        return JSONResponse(
            {"detail": "Workspace not found"},
            status_code=404,
            headers={"Cache-Control": "no-store"},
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

    async def run(user, action, **kw):
        try:
            result = await db.mutate(engine, user["owner"], action, **kw)
        except db.WorkspaceMissing:
            raise
        except db.ConnectionConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValidationError as exc:
            # A configuration error can contain credentials. Only expose
            # messages explicitly authored for the alias editor.
            from alias_graph import GraphError

            if action in ("create_alias", "update_alias"):
                for error in exc.errors(include_input=False, include_url=False):
                    problem = error.get("ctx", {}).get("error")
                    if isinstance(problem, GraphError):
                        raise HTTPException(400, str(problem)) from None
            raise HTTPException(400, "Invalid operation") from None
        except (ValueError, OSError):
            raise HTTPException(400, "Invalid operation") from None
        if action == "revoke":
            await cache.purge(user["owner"], "token", kw["name"])
        if action in ("delete_alias", "update_alias"):
            await cache.purge(user["owner"], "alias", kw["name"])
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    accounts.install(api, account_session, engine, subscriptions, cache)
    cache_api.install(api, session, account_session, engine, cache, require)
    registry_api.install(api, engine, account_session, session, choices)
    mount_pages(api, account, require)
    monitoring.install(api, session, account_session, engine, pools)
    costs_api.install(api, session, account_session, engine)
    workspace_jobs.install(api, session, engine, router, require)
    playground.install(api, session, engine, router, require)
    routes(api, session, subscriptions)
    provider_oauth.routes(
        api, session, account_session, engine, entries, clients, transport
    )

    @api.put(
        "/api/workspace/providers/{name}/video",
        operation_id="setVideoGeneration",
        response_model=Revision,
    )
    async def set_video(name: Name, body: VideoSetting, user=session):
        return await run(
            user,
            "enable_video" if body.enabled else "disable_video",
            name=name,
            revision=body.revision,
        )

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
    async def models(
        user=session,
        account: Annotated[
            list[Name] | None,
            Query(
                max_length=128,
                description="Only refresh these provider accounts in the current workspace.",
            ),
        ] = None,
    ):
        async with db.AsyncSession(engine) as session:
            row = await db.require_workspace(session, user["owner"])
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
        response_model=Revision,
    )
    async def override(name: Name, body: model_insights.OverrideInput, user=session):
        return Revision(
            revision=await model_insights.save_override(engine, user, name, body)
        )

    @api.get(
        "/api/workspace", operation_id="getWorkspace", response_model=WorkspaceInfo
    )
    async def config(user=session):
        data = await db.mutate(engine, user["owner"], "show", include_profiles=True)
        return await compute(workspace_response, data, user["csrf"])

    def workspace_response(data, csrf):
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
            csrf_token=csrf,
            provider_catalog=[
                choice.model_copy(update={"profile": by_id.get(choice.id)})
                for choice in choices
            ],
        )
        return JSONResponse(info.model_dump(), headers={"Cache-Control": "no-store"})

    @api.post(
        "/api/workspace/aliases/{name}",
        operation_id="createAlias",
        response_model=Revision,
    )
    @api.put(
        "/api/workspace/aliases/{name}",
        operation_id="updateAlias",
        response_model=Revision,
    )
    async def save_alias(request: Request, name: Name, body: AliasChange, user=session):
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
    )
    async def delete_alias(name: Name, revision: int, user=session):
        return await run(user, "delete_alias", name=name, revision=revision)

    @api.get(
        "/api/workspace/aliases/{name}/report",
        operation_id="getAliasReport",
        response_model=analytics.Report,
    )
    async def alias_report(
        name: Name, response: Response, days: int = Query(7, ge=1, le=30), user=session
    ):
        response.headers["Cache-Control"] = "no-store"
        return await analytics.report(engine, user["owner"], name, days)

    @api.post(
        "/api/workspace/aliases/{name}/evaluate",
        operation_id="evaluateAlias",
        response_model=evaluation.Result,
        max_body_size=content_files.WIRE_LIMIT + 4096,
    )
    async def evaluate_alias(
        name: Name,
        body: evaluation.Trial,
        request: Request,
        response: Response,
        user=session,
    ):
        response.headers["Cache-Control"] = "no-store"
        return await evaluation.trial(engine, router, user, name, body, request)

    @api.put(
        "/api/workspace/features/{name}",
        operation_id="saveFeatures",
        response_model=Revision,
    )
    async def save_features(name: Name, body: FeatureChange, user=session):
        return await run(user, "features", name=name, feature_change=body)

    async def prepare_provider(body: ProviderCredentials, *, creating: bool):
        selected = next((p for p in choices if p.id == body.provider_id), None)
        if not selected or body.method not in selected.methods:
            raise HTTPException(403, "Provider or authentication method unavailable")
        item = entries[body.provider_id]
        url = body.base_url if body.base_url is not None else selected.base_url
        if not url:
            raise HTTPException(422, "Enter the API base URL.")
        url = url.rstrip("/")
        if not selected.local and url != item.url.rstrip("/"):
            raise HTTPException(422, "The API base URL is fixed for this provider.")
        key = body.api_key.get_secret_value() if body.api_key is not None else None
        if body.method == "keyless":
            if key:
                raise HTTPException(400, "This connection does not accept a key")
            key = ""
        elif key == "" or (creating and key is None):
            raise HTTPException(400, "An API key is required")
        if key and (not key.isascii() or not key.isprintable() or " " in key):
            raise HTTPException(422, "Enter a valid API key without spaces.")
        if body.method == "api_key" and not url.startswith("https://"):
            raise HTTPException(422, "API keys require HTTPS.")
        try:
            if selected.local and url != selected.base_url:
                await validate_destination(url)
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
                "Use a public HTTPS or approved private URL without credentials, queries or fragments. "
                "For a private server, check that its host and port are approved in "
                "PROVIDER_PRIVATE_HOSTS. Restart Compose Watch after changing .env.",
            ) from None
        return provider, key

    @api.post(
        "/api/workspace/connections/test",
        operation_id="testConnection",
        response_model=ConnectionReport,
    )
    async def test_connection(body: ConnectionTest, response: Response, user=session):
        """Read the model catalog using a draft or an existing account. No inference."""
        response.headers["Cache-Control"] = "no-store"
        name, settings = body.account, body.settings
        async with db.AsyncSession(engine) as db_session:
            row = await db.require_workspace(db_session, user["owner"])
        existing = row.config["providers"].get(name)
        subscription = name in row.config["accounts"]
        if name and not (existing or subscription):
            raise HTTPException(404, "Provider account not found.")
        if settings:
            if name and (
                not existing
                or existing.get("oauth")
                or existing["provider_id"] != settings.provider_id
            ):
                raise HTTPException(
                    409, "Provider account changed. Reload before testing."
                )
            provider, key = await prepare_provider(settings, creating=name is None)
            if key is None:
                # A masked key never travels through the form or to a replacement host.
                if (
                    not existing
                    or existing["base_url"] != provider.base_url
                    or name not in row.credentials
                ):
                    raise HTTPException(422, "Enter a new API key for this URL.")
                key = await compute(db.read_key, row, name)
        elif existing:
            provider = Provider.model_validate(existing)
            key = await compute(provider_oauth.credential, engine, row, name)
        elif not subscription:
            raise HTTPException(422, "Provide connection settings or a saved account.")
        start = monotonic()
        try:
            if subscription:
                pool = (pools or {}).get(row.id)
                account = (
                    next((a for a in pool.accounts if a.name == name), None)
                    if pool
                    else None
                )
                if not account:
                    raise HTTPException(
                        503, "This account is unavailable. Reconnect it and try again."
                    )
                models = await discovery.codex_models(account)
            else:
                credentials = discovery.connection(provider, key or None)
                models = await discovery.http_models(provider, credentials=credentials)
        except discovery.CatalogError as exc:
            raise HTTPException(422, str(exc)) from None
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 403):
                hint = "Check the credentials and model listing permissions."
            elif status == 429:
                hint = "Rate limit reached. Try again later."
            else:
                hint = "Check the API base URL and model listing endpoint."
            raise HTTPException(
                502, f"Provider returned HTTP {status}. {hint}"
            ) from None
        except (TimeoutError, httpx.TimeoutException):
            raise HTTPException(
                504, "The provider timed out. Check connectivity and try again."
            ) from None
        except discovery.ERRORS:
            raise HTTPException(
                502,
                "Could not read the model catalog. Check the endpoint, credentials and network access.",
            ) from None
        return ConnectionReport(
            models=sum(1 for _ in discovery.visible_names(models)),
            duration_ms=round((monotonic() - start) * 1000),
        )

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
    async def save(request: Request, name: Name, body: ProviderInput, user=session):
        provider, key = await prepare_provider(body, creating=request.method == "POST")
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
        response_model=Revision,
    )
    async def update_connection(name: Name, body: ConnectionUpdate, user=session):
        changes = {
            "defaults": body.defaults,
            "video_generation": body.video_generation,
            "circuit_breaker": body.circuit_breaker,
        }
        if body.settings is not None:
            if body.subscription:
                raise HTTPException(422, "Subscriptions use device login.")
            provider, key = await prepare_provider(body.settings, creating=False)
            changes.update(provider=provider, method=body.settings.method, key=key)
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
    )
    async def remove(name: Name, user=session):
        return await run(user, "remove", name=name)

    @api.put(
        "/api/workspace/providers/{name}/models",
        operation_id="saveModelRule",
        response_model=Revision,
    )
    async def switch(name: Name, body: Switch, user=session):
        return await run(
            user, "enable" if body.enabled else "disable", name=name, model=body.model
        )

    @api.delete(
        "/api/workspace/providers/{name}/models",
        operation_id="deleteModelRule",
        response_model=Revision,
    )
    async def reset(name: Name, model: str, user=session):
        return await run(user, "reset", name=name, model=model)

    @api.post(
        "/api/workspace/tokens", operation_id="createToken", response_model=TokenSecret
    )
    async def create(body: Token, user=session):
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
        response_model=dict[str, str],
    )
    async def edit(identifier: str, body: TokenEdit, user=session):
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
        response_model=dict[str, str],
    )
    async def status(identifier: str, body: TokenStatus, user=session):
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
    )
    async def rotate(identifier: str, user=session):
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
    )
    async def rename(identifier: str, body: TokenLabel, user=session):
        return await run(user, "rename", name=identifier, label=body.name)

    @api.delete(
        "/api/workspace/tokens/{identifier}",
        operation_id="revokeToken",
        response_model=dict[str, bool],
    )
    async def revoke(identifier: str, user=session):
        return await run(user, "revoke", name=identifier)

    return api

"""Delegated HTTP credentials. Workspace sign-in and provider grants are independent."""

import asyncio
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Annotated, Any, Literal, TypedDict, Unpack
from urllib.parse import urlencode, urlsplit

import httpx
from api import console
from api.errors import error_response
from catalog_sync.model_facts import (
    GROK_BASELINE,
    GROK_FEED,
    SyncSettings,
    grok_version,
)
from concurrency.async_work import TLS, complete, decode
from config.settings import AccountDefaults, Environment, Name, Provider, Strict
from cryptography.fernet import InvalidToken
from fastapi import FastAPI, HTTPException, Request, params
from fastapi.responses import JSONResponse, RedirectResponse
from identity.access import MANAGERS
from identity.oidc import challenge
from providers.base import Definition
from providers.registry import builtin
from pydantic import Field, SecretStr
from sqlalchemy import delete, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import audit
from storage import database as db

AUTHORIZATION_EXPIRED = "Authorization expired. Start again."

# Shared public device client used by Grok Build integrations.
XAI_CLIENT = "b1a00492-073a-47ea-816f-4c329264a828"
XAI_DEVICE = "https://auth.x.ai/oauth2/device/code"
TOKEN = {
    "xai": "https://auth.x.ai/oauth2/token",
    "gemini": "https://oauth2.googleapis.com/token",
}
CALLBACK = "/auth/providers/gemini/callback"
OPENROUTER_CALLBACK = "/auth/providers/openrouter/callback"
PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
ERRORS = (
    TimeoutError,
    ValueError,
    TypeError,
    KeyError,
    OverflowError,
    httpx.HTTPError,
    InvalidToken,
    SQLAlchemyError,
)


type OAuthKind = Literal["gemini", "xai", "openrouter"]
type RefreshKind = Literal["gemini", "xai"]


class OpenRouterKey(TypedDict):
    kind: Literal["openrouter"]
    access: str


class RefreshToken(TypedDict):
    kind: RefreshKind
    project: str
    access: str
    refresh: str
    until: int


type Credential = OpenRouterKey | RefreshToken


class ExchangeBody(TypedDict, total=False):
    data: dict[str, str]
    json: dict[str, str]


class Clients(Environment):
    gemini_oauth_client_id: str = ""
    gemini_oauth_client_secret: SecretStr = SecretStr("")

    @property
    def google_enabled(self) -> bool:
        return bool(
            self.gemini_oauth_client_id
            and self.gemini_oauth_client_secret.get_secret_value()
        )

    def fields(self, kind: RefreshKind) -> dict[str, str]:
        if kind == "xai":
            return {"client_id": XAI_CLIENT}
        if kind != "gemini" or not self.google_enabled:
            raise ValueError
        return {
            "client_id": self.gemini_oauth_client_id,
            "client_secret": self.gemini_oauth_client_secret.get_secret_value(),
        }


class GoogleProject(Strict):
    preferences: AccountDefaults | None = None
    project: str = Field(pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")


class Authorization(Strict):
    url: str


class OpenRouterAuthorization(Authorization):
    # Only code entry needs a local handle. Redirects use OAuth state instead.
    attempt: str | None = None


class OpenRouterAttempt(Strict):
    attempt: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")


class OpenRouterCode(OpenRouterAttempt):
    code: SecretStr = Field(min_length=1, max_length=1024)


def destination(kind: OAuthKind) -> tuple[Definition, str]:
    if kind not in TOKEN and kind != "openrouter":
        raise ValueError
    item = builtin(kind)
    if item is None:
        raise ValueError("Unknown OAuth provider")
    return item, item.oauth_url or item.url


async def exchange(
    url: str, transport: httpx.AsyncBaseTransport | None, **params: Unpack[ExchangeBody]
) -> dict[str, Any]:
    async with (
        asyncio.timeout(8),
        httpx.AsyncClient(
            timeout=8,
            trust_env=False,
            verify=TLS,
            transport=transport,
            follow_redirects=False,
        ) as client,
        client.stream("POST", url, **params) as response,
    ):
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > 1024**2:
                raise ValueError
            body.extend(chunk)
        result = await decode(body)
        if not isinstance(result, dict):
            raise TypeError
        if (
            response.status_code == 400
            and "data" in params
            and result.get("error")
            in (
                "authorization_pending",
                "slow_down",
            )
        ):
            return {"error": result["error"]}
        response.raise_for_status()
        return result


async def post(
    url: str, data: dict[str, str], transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    return await exchange(url, transport, data=data)


def clean(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or not value.isprintable()
        or " " in value
    ):
        raise ValueError
    return value


def tokens(
    data: dict[str, Any], kind: RefreshKind, project: str, previous: str | None = None
) -> RefreshToken:
    lifetime = int(data["expires_in"])
    if lifetime <= 0 or str(data.get("token_type", "Bearer")).lower() != "bearer":
        raise ValueError
    return {
        "kind": kind,
        "project": project,
        "access": clean(data["access_token"]),
        "refresh": clean(data.get("refresh_token", previous)),
        "until": int(time.time()) + lifetime,
    }


def credential(
    engine: AsyncEngine | None, row: db.Workspace, name: str
) -> str | Callable[[], Awaitable[dict[str, str]]] | None:
    kind = row.config["providers"][name].get("oauth")
    if kind:
        if engine is None:
            raise ValueError("OAuth credentials require a database engine")
        return partial(oauth_headers, engine, row.id, row.revision, name, kind)
    key = db.read_key(row, name)
    if isinstance(key, dict):
        raise TypeError("Unexpected OAuth credential")
    return key


def current(
    row: db.Workspace, revision: int, name: str, kind: OAuthKind, url: str
) -> Credential:
    provider = row.config["providers"][name]
    if (
        row.revision != revision
        or provider.get("oauth") != kind
        or provider["base_url"] != url
    ):
        raise ValueError
    key = db.read_key(row, name)
    if not isinstance(key, dict) or key["kind"] != kind:
        raise ValueError
    if kind == "openrouter":
        return {"kind": kind, "access": clean(key["access"])}
    if type(key["until"]) is not int or not isinstance(key["project"], str):
        raise ValueError
    return {
        "kind": kind,
        "access": clean(key["access"]),
        "refresh": clean(key["refresh"]),
        "until": key["until"],
        "project": key["project"],
    }


async def client_version(session: AsyncSession) -> str:
    settings = SyncSettings()
    if settings.grok_client_version:
        return settings.grok_client_version
    if settings.metadata_public_sync:
        feed = await session.get(db.PublicFeed, GROK_FEED)
        if feed and isinstance(feed.data, dict):
            try:
                return grok_version(feed.data.get("version"))["version"]
            except ValueError:
                pass
    return GROK_BASELINE


async def claim(
    engine: AsyncEngine,
    owner: str,
    revision: int,
    name: str,
    kind: OAuthKind,
    url: str,
    ticket: str,
) -> tuple[Credential | None, str | None, str | None]:
    async with AsyncSession(engine) as session, session.begin():
        row = await session.get(db.Workspace, owner)
        if not row:
            raise ValueError
        key = current(row, revision, name, kind, url)
        version = await client_version(session) if kind == "xai" else None
        if key["kind"] == "openrouter" or key["until"] > time.time() + 60:
            return key, None, version
        # Serialize the claim with credential replacement and rename. Re-read
        # after locking because a competing rotation may have just completed.
        await session.refresh(row, with_for_update=True)
        key = current(row, revision, name, kind, url)
        if key["kind"] == "openrouter" or key["until"] > time.time() + 60:
            return key, None, version
        lease = db.OAuthRefresh
        expires = func.clock_timestamp() + timedelta(seconds=30)
        stmt = insert(lease).values(
            owner=owner, name=name, ticket=ticket, expires=expires
        )
        claimed = await session.scalar(
            stmt.on_conflict_do_update(
                index_elements=[col(lease.owner), col(lease.name)],
                set_={"ticket": ticket, "expires": expires},
                where=col(lease.expires) <= func.clock_timestamp(),
            ).returning(col(lease.ticket))
        )
        if claimed is None:
            return None, None, None
        return key, row.credentials[name], version


async def abandon(engine: AsyncEngine, owner: str, name: str, ticket: str) -> None:
    # A cancellation may land after COMMIT but before claim() returned.
    lease = db.OAuthRefresh
    async with AsyncSession(engine) as session, session.begin():
        await session.exec(
            delete(lease).where(
                col(lease.owner) == owner,
                col(lease.name) == name,
                col(lease.ticket) == ticket,
            )
        )


async def release(
    engine: AsyncEngine,
    owner: str,
    revision: int,
    name: str,
    url: str,
    ticket: str,
    original: str,
    replacement: RefreshToken | None,
) -> bool:
    async with AsyncSession(engine) as session, session.begin():
        row = await db.require_workspace(session, owner, lock=True)
        lease = db.OAuthRefresh
        released = await session.scalar(
            delete(lease)
            .where(
                col(lease.owner) == owner,
                col(lease.name) == name,
                col(lease.ticket) == ticket,
            )
            .returning(col(lease.ticket))
        )
        if not released or row.credentials.get(name) != original:
            return False
        if replacement:
            # An unrelated policy edit invalidates this request, but the
            # rotated refresh token still belongs to this same credential.
            row.credentials = {
                **row.credentials,
                name: db.seal(owner, name, url, dict(replacement)),
            }
        return row.revision == revision


async def rotate(
    engine: AsyncEngine,
    owner: str,
    revision: int,
    name: str,
    url: str,
    key: Credential,
    ticket: str,
    original: str,
    transport: httpx.AsyncBaseTransport | None,
) -> RefreshToken:
    if key["kind"] == "openrouter":
        raise ValueError("Permanent keys cannot be refreshed")
    kind = key["kind"]
    replacement = None
    try:
        data = await post(
            TOKEN[kind],
            {
                **Clients().fields(kind),
                "grant_type": "refresh_token",
                "refresh_token": key["refresh"],
            },
            transport,
        )
        replacement = tokens(data, kind, key["project"], key["refresh"])
    finally:
        valid = await release(
            engine, owner, revision, name, url, ticket, original, replacement
        )
    if not valid:
        raise ValueError
    return replacement


def authorization_headers(key: Credential, version: str | None) -> dict[str, str]:
    headers = {
        "Accept-Encoding": "identity",
        "Authorization": "Bearer " + key["access"],
    }
    if key["kind"] == "gemini":
        headers["X-Goog-User-Project"] = GoogleProject(project=key["project"]).project
    elif key["kind"] == "xai":
        if version is None:
            raise ValueError("Grok requires a client version")
        headers["X-Grok-Client-Version"] = version
    return headers


async def oauth_headers(
    engine: AsyncEngine,
    owner: str,
    revision: int,
    name: str,
    kind: OAuthKind,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, str]:
    try:
        url = destination(kind)[1]
        ticket = secrets.token_hex(16)
        async with asyncio.timeout(12):
            delay = 0.05
            while True:
                try:
                    key, original, version = await claim(
                        engine, owner, revision, name, kind, url, ticket
                    )
                except asyncio.CancelledError:
                    await complete(abandon(engine, owner, name, ticket))
                    raise
                if key is not None:
                    break
                await asyncio.sleep(delay)
                delay = min(0.4, delay * 2)
            if original:
                # A refresh may consume a single-use token. Let it finish
                # persisting even if the requesting client has gone away.
                with console.phase("oauth_refresh"):
                    key = await complete(
                        rotate(
                            engine,
                            owner,
                            revision,
                            name,
                            url,
                            key,
                            ticket,
                            original,
                            transport,
                        )
                    )
        return authorization_headers(key, version)
    except ERRORS:
        raise ValueError("Provider reauthorization required") from None


@dataclass
class Attempt:
    name: str
    csrf: str
    revision: int
    secret: str
    project: str = ""
    interval: int = 5
    after: float = 0
    polling: bool = False
    manual: bool = False
    preferences: AccountDefaults | None = None


def validate(row: db.Workspace, name: str, kind: OAuthKind) -> None:
    old = row.config["providers"].get(name)
    if (
        name == "codex"
        or name in row.config["accounts"]
        or (old and old.get("oauth") != kind)
    ):
        raise HTTPException(409, "Connection name already in use")


async def save(
    engine: AsyncEngine,
    user: dict[str, Any],
    attempt: Attempt,
    kind: OAuthKind,
    data: dict[str, Any],
) -> str:
    key: Credential = (
        {"kind": kind, "access": clean(data["key"])}
        if kind == "openrouter"
        else tokens(data, kind, attempt.project)
    )
    url = destination(kind)[1]
    async with AsyncSession(engine) as session, session.begin():
        row = await db.require_workspace(session, user["owner"], lock=True)
        if (
            row.revision != attempt.revision
            or row.identity != user["identity"]
            or not row.registered_at
        ):
            raise ValueError
        validate(row, attempt.name, kind)
        await db.clear_quota(session, row.id, attempt.name)
        providers = dict(row.config["providers"])
        previous = providers.get(attempt.name, {})
        providers[attempt.name] = Provider(
            base_url=url,
            oauth=kind,
            video_generation=bool(
                kind == "openrouter"
                and (not previous or previous.get("video_generation"))
            ),
        ).model_dump()
        row.config = {**row.config, "providers": providers}
        if attempt.preferences:
            db.set_preferences(row.config, attempt.name, attempt.preferences)
            if attempt.preferences.video_generation is not None:
                db.set_video(
                    row.config, attempt.name, attempt.preferences.video_generation
                )
        row.credentials = {
            **row.credentials,
            attempt.name: db.seal(row.id, attempt.name, url, dict(key)),
        }
        db.configuration(row)
        row.revision += 1
        await audit.workspace(
            session, user, "provider_saved", attempt.name, attempt.name
        )
    return "reconnected" if previous else "connected"


async def exchange_openrouter(
    code: str, verifier: str, transport: httpx.AsyncBaseTransport | None
) -> dict[str, Any]:
    return await exchange(
        destination("openrouter")[1] + "/auth/keys",
        transport,
        json={
            "code": code,
            "code_verifier": verifier,
            "code_challenge_method": "S256",
        },
    )


class AuthorizationAttempts:
    """One browser-bound grant per workspace and provider, local to the app."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self._pending: dict[tuple[str, OAuthKind], tuple[str, Attempt]] = {}

    async def revision(self, owner: str, name: str, kind: OAuthKind) -> int:
        async with AsyncSession(self.engine) as s:
            row = await s.get(db.Workspace, owner)
            if not row:
                raise HTTPException(404, "Workspace not found")
            validate(row, name, kind)
            return row.revision

    async def callback_user(
        self, account: dict[str, Any], kind: OAuthKind, state: str | None
    ) -> dict[str, Any]:
        # Redirects cannot carry the workspace header. Only the initiating
        # session and the one-time state can select the original workspace.
        for (owner, provider), (expected, attempt) in self._pending.items():
            if (
                provider == kind
                and state == expected
                and attempt.csrf == account["csrf"]
            ):
                async with AsyncSession(self.engine) as s:
                    # The role may have changed since authorization started.
                    organization = await s.scalar(
                        select(db.Organization)
                        .join(
                            db.Workspace,
                            col(db.Workspace.identity) == col(db.Organization.id),
                        )
                        .join(
                            db.Membership,
                            col(db.Membership.organization)
                            == col(db.Workspace.identity),
                        )
                        .where(
                            db.Workspace.id == owner,
                            col(db.Workspace.registered_at).is_not(None),
                            db.Membership.identity == account["member"],
                            col(db.Membership.role).in_(MANAGERS),
                        )
                    )
                    if organization:
                        return {
                            **account,
                            "identity": organization.id,
                            "account": organization.public_id,
                            "owner": owner,
                        }
                break
        raise HTTPException(404, AUTHORIZATION_EXPIRED)

    async def begin(
        self,
        user: dict[str, Any],
        name: str,
        kind: OAuthKind,
        secret: str,
        ttl: int,
        *,
        preferences: AccountDefaults | None = None,
        project: str = "",
        interval: int = 5,
        after: float = 0.0,
        manual: bool = False,
    ) -> str:
        owner = user["owner"]
        current = await self.revision(owner, name, kind)
        if preferences:
            if preferences.revision != current:
                raise HTTPException(409, "Workspace changed. Reload before connecting.")
            if preferences.video_generation is not None and kind != "openrouter":
                raise HTTPException(422, "Video is unavailable for this connection.")
        flow = Attempt(
            name,
            user["csrf"],
            current,
            secret,
            preferences=preferences,
            project=project,
            interval=interval,
            after=after,
            manual=manual,
        )
        state = secrets.token_urlsafe(32)
        key = (owner, kind)
        self._pending[key] = (state, flow)

        asyncio.get_running_loop().call_later(ttl, self.discard, owner, kind, state)
        return state

    async def finish_openrouter(
        self,
        user: dict[str, Any],
        flow: Attempt,
        code: str,
        transport: httpx.AsyncBaseTransport | None,
    ) -> str:
        # Avoid minting a key for a stale form. save() also checks under lock.
        if await self.revision(user["owner"], flow.name, "openrouter") != flow.revision:
            raise HTTPException(409, "Workspace changed. Start authorization again.")
        try:
            data = await exchange_openrouter(code, flow.secret, transport)
        except ERRORS as exc:
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (
                400,
                401,
                403,
            ):
                raise HTTPException(
                    400, "OpenRouter rejected the code. Start again to get a new code."
                ) from None
            raise HTTPException(
                502, "OpenRouter could not complete authorization. Try again later."
            ) from None
        try:
            return await save(self.engine, user, flow, "openrouter", data)
        except ERRORS:
            raise HTTPException(
                502,
                "Could not save the connection. Check OpenRouter for unused keys and start again.",
            ) from None

    def discard(self, owner: str, kind: OAuthKind, state: str) -> None:
        # Late timers and failed polls must never remove a replacement attempt.
        key = (owner, kind)
        pending = self._pending.get(key)
        if pending and pending[0] == state:
            self._pending.pop(key)

    def find(self, user: dict[str, Any], kind: OAuthKind, state: str | None) -> Attempt:
        key = (user["owner"], kind)
        current, flow = self._pending.get(key, (None, None))
        if not flow or current != state or flow.csrf != user["csrf"]:
            raise HTTPException(404, AUTHORIZATION_EXPIRED)
        return flow

    def take(
        self,
        user: dict[str, Any],
        kind: OAuthKind,
        state: str | None,
        *,
        manual: bool = False,
    ) -> Attempt:
        flow = self.find(user, kind, state)
        if flow.manual != manual:
            raise HTTPException(404, AUTHORIZATION_EXPIRED)
        # Claim before yielding so a code cannot be submitted twice.
        self._pending.pop((user["owner"], kind))
        return flow


def routes(
    api: FastAPI,
    session: params.Depends,
    account_session: params.Depends,
    engine: AsyncEngine,
    entries: dict[str, Definition],
    clients: Clients,
    transport: httpx.AsyncBaseTransport | None,
) -> None:

    attempts = AuthorizationAttempts(engine)
    _openrouter_routes(api, session, account_session, attempts, entries, transport)
    _google_routes(api, session, account_session, attempts, entries, clients, transport)
    _grok_routes(api, session, attempts, entries, transport)


MISSING_WORKSPACE = error_response("Workspace not found.")
EXPIRED_ATTEMPT = error_response("The authorization attempt expired or was not found.")
CONFLICT = error_response("The workspace changed or the connection name is in use.")


def _openrouter_grant(
    origin: str, state: str, verifier: str, manual: bool
) -> dict[str, str]:
    params = {
        "code_challenge_method": "S256",
        "code_challenge": challenge(verifier),
        "key_label": "AI Gateway",
    }
    if not manual:
        params.update(callback_url=origin + OPENROUTER_CALLBACK, state=state)
    result = {"url": "https://openrouter.ai/auth?" + urlencode(params)}
    if manual:
        result["attempt"] = state
    return result


def openrouter_denial_path(organization: str) -> str:
    """Only a public organization ID can form the denial return path."""
    if not re.fullmatch(r"[a-f0-9]{32}", organization):
        raise HTTPException(400, "Invalid organization ID")
    # Serialize the 128-bit value at its original width, including leading zeros.
    public_id = int(organization, 16)
    return f"/o/{public_id:032x}/workspaces?oauth=openrouter_failed"


def _openrouter_routes(
    api: FastAPI,
    session: params.Depends,
    account_session: params.Depends,
    attempts: AuthorizationAttempts,
    entries: dict[str, Definition],
    transport: httpx.AsyncBaseTransport | None,
) -> None:
    from api.subscriptions import Progress

    @api.post(
        "/api/workspace/openrouter/{name}/login",
        response_model=OpenRouterAuthorization,
        operation_id="startOpenRouter",
        responses={
            404: MISSING_WORKSPACE,
            409: CONFLICT,
            403: error_response("OpenRouter authorization is unavailable."),
            422: error_response("The input is invalid or video is unavailable."),
        },
    )
    async def openrouter(
        name: Name,
        user: Annotated[dict[str, Any], session],
        preferences: AccountDefaults | None = None,
    ) -> JSONResponse:
        if "openrouter" not in entries:
            raise HTTPException(403, "OpenRouter authorization unavailable")
        # OpenRouter accepts HTTPS callbacks and two local HTTP hosts. A LAN
        # browser cannot follow a localhost callback to a remote router.
        origin = urlsplit(user["origin"])
        manual = origin.scheme != "https" and origin.hostname not in (
            "localhost",
            "127.0.0.1",
        )
        verifier = secrets.token_urlsafe(48)
        state = await attempts.begin(
            user,
            name,
            "openrouter",
            verifier,
            600,
            manual=manual,
            preferences=preferences,
        )
        grant = _openrouter_grant(user["origin"], state, verifier, manual)
        return JSONResponse(grant, headers=PRIVATE)

    @api.post(
        "/api/workspace/openrouter/cancel",
        operation_id="cancelOpenRouter",
        responses={
            404: EXPIRED_ATTEMPT,
        },
    )
    async def cancel_openrouter(
        body: OpenRouterAttempt, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        attempts.take(user, "openrouter", body.attempt, manual=True)
        return JSONResponse({"cancelled": True}, headers=PRIVATE)

    @api.post(
        "/api/workspace/openrouter/complete",
        response_model=Progress,
        operation_id="completeOpenRouter",
        responses={
            400: error_response("OpenRouter rejected the authorization code."),
            404: error_response(
                "The authorization attempt expired or the workspace was not found."
            ),
            409: CONFLICT,
            502: error_response(
                "OpenRouter authorization could not be completed or saved."
            ),
            422: error_response("The input or one-time authorization code is invalid."),
        },
    )
    async def complete_openrouter(
        body: OpenRouterCode, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        code = body.code.get_secret_value().strip()
        try:
            clean(code)
            if "://" in code or code.startswith("sk-or-"):
                raise ValueError
        except ValueError:
            raise HTTPException(
                422, "Paste only the one-time authorization code from OpenRouter."
            ) from None
        flow = attempts.take(user, "openrouter", body.attempt, manual=True)
        await attempts.finish_openrouter(user, flow, code, transport)
        return JSONResponse({"status": "connected"}, headers=PRIVATE)

    @api.get(OPENROUTER_CALLBACK, include_in_schema=False)
    async def openrouter_callback(
        request: Request, account: Annotated[dict[str, Any], account_session]
    ) -> RedirectResponse:
        query = request.query_params
        # OpenRouter omits state on denial. Never consume another pending grant.
        if not query.get("state"):
            return RedirectResponse(
                openrouter_denial_path(account["account"]),
                303,
                headers=PRIVATE,
            )
        user = await attempts.callback_user(account, "openrouter", query["state"])
        prefix = f"/o/{user['account']}/w/{user['owner']}"
        flow = attempts.take(user, "openrouter", query.get("state"), manual=False)
        try:
            outcome = await attempts.finish_openrouter(
                user, flow, clean(query.get("code")), transport
            )
        except (ValueError, HTTPException, SQLAlchemyError):
            return RedirectResponse(
                prefix + "/providers/connections?oauth=openrouter_failed",
                303,
                headers=PRIVATE,
            )
        return RedirectResponse(
            prefix
            + "/providers/connections/provider-"
            + flow.name
            + "?oauth="
            + outcome,
            303,
            headers=PRIVATE,
        )


def _google_routes(
    api: FastAPI,
    session: params.Depends,
    account_session: params.Depends,
    attempts: AuthorizationAttempts,
    entries: dict[str, Definition],
    clients: Clients,
    transport: httpx.AsyncBaseTransport | None,
) -> None:
    @api.post(
        "/api/workspace/gemini/{name}/login",
        response_model=Authorization,
        operation_id="startGemini",
        responses={
            422: error_response(
                "The input is invalid or this connection does not support video."
            ),
            404: MISSING_WORKSPACE,
            409: CONFLICT,
            403: error_response("Google authorization is unavailable."),
        },
    )
    async def google(
        name: Name, body: GoogleProject, user: Annotated[dict[str, Any], session]
    ) -> JSONResponse:
        if "gemini" not in entries or not clients.google_enabled:
            raise HTTPException(403, "Google authorization unavailable")
        verifier = secrets.token_urlsafe(48)
        state = await attempts.begin(
            user,
            name,
            "gemini",
            verifier,
            600,
            project=body.project,
            preferences=body.preferences,
        )
        params = {
            "client_id": clients.gemini_oauth_client_id,
            "redirect_uri": user["origin"] + CALLBACK,
            "response_type": "code",
            "state": state,
            "code_challenge_method": "S256",
            "code_challenge": challenge(verifier),
            "scope": "https://www.googleapis.com/auth/cloud-platform",
            "access_type": "offline",
            "prompt": "consent select_account",
        }
        return JSONResponse(
            {
                "url": "https://accounts.google.com/o/oauth2/v2/auth?"
                + urlencode(params)
            },
            headers=PRIVATE,
        )

    @api.get(CALLBACK, include_in_schema=False)
    async def callback(
        request: Request, account: Annotated[dict[str, Any], account_session]
    ) -> RedirectResponse:
        query = request.query_params
        user = await attempts.callback_user(account, "gemini", query.get("state"))
        prefix = f"/o/{user['account']}/w/{user['owner']}"
        flow = attempts.take(user, "gemini", query.get("state"))
        try:
            data = await post(
                TOKEN["gemini"],
                {
                    **clients.fields("gemini"),
                    "code": clean(query.get("code")),
                    "redirect_uri": user["origin"] + CALLBACK,
                    "grant_type": "authorization_code",
                    "code_verifier": flow.secret,
                },
                transport,
            )
            outcome = await save(attempts.engine, user, flow, "gemini", data)
        except ERRORS:
            return RedirectResponse(
                prefix + "/providers/connections?oauth=failed", 303, headers=PRIVATE
            )
        return RedirectResponse(
            prefix
            + "/providers/connections/provider-"
            + flow.name
            + "?oauth="
            + outcome,
            303,
            headers=PRIVATE,
        )


def _grok_device_code(data: dict[str, Any]) -> tuple[str, str, int, int]:
    url = clean(data["verification_uri"])
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc not in ("auth.x.ai", "accounts.x.ai", "x.ai", "grok.com")
        or "\\" in url
    ):
        raise ValueError
    code = clean(data["user_code"])
    interval = max(1, int(data.get("interval", 5)))
    ttl = min(900, int(data["expires_in"]))
    if ttl <= 0 or len(code) > 64:
        raise ValueError
    return url, code, interval, ttl


def _grok_routes(
    api: FastAPI,
    session: params.Depends,
    attempts: AuthorizationAttempts,
    entries: dict[str, Definition],
    transport: httpx.AsyncBaseTransport | None,
) -> None:
    from api.subscriptions import Challenge, Progress

    @api.post(
        "/api/workspace/xai/{name}/login",
        response_model=Challenge,
        operation_id="startGrok",
        responses={
            422: error_response(
                "The input is invalid or this connection does not support video."
            ),
            404: MISSING_WORKSPACE,
            409: CONFLICT,
            403: error_response("Grok authorization is unavailable."),
            502: error_response("The provider could not start Grok authorization."),
        },
    )
    async def grok(
        name: Name,
        user: Annotated[dict[str, Any], session],
        preferences: AccountDefaults | None = None,
    ) -> JSONResponse:
        if "xai" not in entries:
            raise HTTPException(403, "Grok authorization unavailable")
        try:
            data = await post(
                XAI_DEVICE,
                {
                    "client_id": XAI_CLIENT,
                    "scope": "openid profile email offline_access grok-cli:access api:access",
                },
                transport,
            )
            url, code, interval, ttl = _grok_device_code(data)
            state = await attempts.begin(
                user,
                name,
                "xai",
                clean(data["device_code"]),
                ttl,
                preferences=preferences,
                interval=interval,
                after=time.monotonic() + interval,
            )
            return JSONResponse(
                {"attempt": state, "code": code, "verification_url": url},
                headers=PRIVATE,
            )
        except ERRORS:
            raise HTTPException(502, "Could not start Grok authorization") from None

    @api.delete(
        "/api/workspace/xai/device/{attempt}",
        operation_id="cancelGrok",
        responses={
            404: EXPIRED_ATTEMPT,
        },
        response_model=None,
    )
    async def cancel(
        attempt: str, user: Annotated[dict[str, Any], session]
    ) -> dict[str, bool]:
        attempts.take(user, "xai", attempt)
        return {"cancelled": True}

    @api.post(
        "/api/workspace/xai/device/{attempt}",
        operation_id="checkGrok",
        responses={
            404: EXPIRED_ATTEMPT,
            400: error_response("Grok authorization failed. Restart authorization."),
            409: CONFLICT,
        },
    )
    async def check(attempt: str, user: Annotated[dict[str, Any], session]) -> Progress:
        flow = attempts.find(user, "xai", attempt)
        if flow.polling or time.monotonic() < flow.after:
            return Progress(status="waiting")
        flow.polling = True
        try:
            data = await post(
                TOKEN["xai"],
                {
                    "client_id": XAI_CLIENT,
                    "device_code": flow.secret,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
                transport,
            )
            attempts.find(user, "xai", attempt)
            if data.get("error") in ("slow_down", "authorization_pending"):
                if data["error"] == "slow_down":
                    flow.interval += 5
                return Progress(status="waiting")
            attempts.discard(user["owner"], "xai", attempt)
            await save(attempts.engine, user, flow, "xai", data)
            return Progress(status="connected")
        except ERRORS:
            attempts.discard(user["owner"], "xai", attempt)
            raise HTTPException(
                400, "Grok authorization failed. Start again."
            ) from None
        finally:
            flow.polling = False
            flow.after = time.monotonic() + flow.interval

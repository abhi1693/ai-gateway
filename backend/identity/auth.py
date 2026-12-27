"""Browser sign-in using OIDC with S256 PKCE or a verified Clerk session."""

import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
import jwt
from api.errors import OrganizationRequired, error_response
from config.settings import Environment, Strict
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from identity import access
from identity import browser_sessions as sessions
from identity.adapters import ADAPTERS, Clerk, clerk_issuer
from identity.browser_sessions import FLOW, cookie
from identity.oidc import HostedOIDC, endpoint
from pydantic import AfterValidator, Field, SecretStr
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

CALLBACK_PATH = "/auth/callback"
SIGN_IN_UNAVAILABLE = "Sign-in not configured"
WORKSPACE_MISSING = "Workspace not found"

# OAuth 2.0 scope-token (RFC 6749, section 3.3).
Scope = Annotated[str, Field(pattern=r"^[\x21\x23-\x5B\x5D-\x7E]+$")]


DEFAULT_PROVIDER = "zitadel"


def _known_provider(name: str) -> str:
    if name not in ADAPTERS:
        raise ValueError("Set AUTH_PROVIDER to one of " + ", ".join(ADAPTERS))
    return name


Provider = Annotated[str, AfterValidator(_known_provider)]


class IdentitySettings(Environment):
    auth_provider: Provider = DEFAULT_PROVIDER
    next_public_clerk_publishable_key: str = ""
    clerk_secret_key: SecretStr = SecretStr("")
    better_auth_session_socket: str = ""
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")
    oidc_origin: str = "http://localhost:4501"
    oidc_additional_origins: list[str] = Field(default_factory=list)
    oidc_extra_scopes: list[Scope] = Field(default_factory=list)


class Login(Strict):
    embedded_clerk: bool = False
    provider: Provider = DEFAULT_PROVIDER
    better_auth_session_socket: str = ""
    issuer: str = Field(min_length=1)
    client_id: str = Field(pattern=r"\S")
    origin: str = Field(min_length=1)
    additional_origins: list[str] = Field(default_factory=list)
    extra_scopes: list[Scope] = Field(default_factory=list)
    secret: SecretStr = SecretStr("")

    @property
    def avatar_origin(self) -> str:
        if self.provider == "clerk":
            return "https://img.clerk.com"
        return "https://" + urlsplit(self.issuer).netloc

    @property
    def scopes(self) -> list[str]:
        return list(dict.fromkeys(["openid", "profile", "email", *self.extra_scopes]))

    @classmethod
    def load(cls) -> "Login | None":
        env = IdentitySettings()
        if env.auth_provider == "clerk" and (
            env.next_public_clerk_publishable_key or env.clerk_secret_key
        ):
            key = env.next_public_clerk_publishable_key
            if (
                not key
                or not env.clerk_secret_key
                or env.oidc_client_id
                or env.oidc_client_secret
            ):
                raise ValueError("Configure only the Clerk key pair for in-app sign-in")
            return cls(
                provider="clerk",
                embedded_clerk=True,
                issuer=clerk_issuer(key),
                client_id=key,
                secret=env.clerk_secret_key,
                origin=env.oidc_origin,
                additional_origins=env.oidc_additional_origins,
            )
        if not (env.oidc_issuer or env.oidc_client_id or env.oidc_client_secret):
            return None
        return cls(
            provider=env.auth_provider,
            issuer=env.oidc_issuer,
            better_auth_session_socket=(
                env.better_auth_session_socket
                if env.auth_provider == "better-auth"
                else ""
            ),
            extra_scopes=env.oidc_extra_scopes,
            client_id=env.oidc_client_id,
            origin=env.oidc_origin,
            additional_origins=env.oidc_additional_origins,
            secret=env.oidc_client_secret,
        )


def session_policy(cfg: Login) -> str:
    # The exact callback origin is checked independently on every request.
    return db.digest(
        json.dumps(
            [
                "session",
                cfg.provider,
                cfg.issuer,
                cfg.client_id,
                bool(cfg.secret),
                sorted(cfg.scopes),
            ],
            separators=(",", ":"),
        )
    )


class AuthRequest(Strict):
    intent: Literal["login", "register"]
    invitation: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class ClerkRequest(AuthRequest):
    token: SecretStr = Field(min_length=1, max_length=16384)


class AuthRedirect(Strict):
    redirect: str


def _landing(state: db.LoginState, invitation: str | None) -> str:
    if state == "unknown":
        return "/?registration=required" + (
            f"&invitation={invitation}" if invitation else ""
        )
    if state == "onboarding":
        return "/onboarding" + (f"?invitation={invitation}" if invitation else "")
    return f"/?invitation={invitation}" if invitation else "/"


type SessionDependency = Callable[[Request], Awaitable[dict[str, Any]]]


_PROVIDER_ERRORS = (
    httpx.HTTPError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    OSError,
    jwt.PyJWTError,
)


def _clear_flow(response: Response, origin: str) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.delete_cookie(
        cookie(origin, FLOW), secure=origin.startswith("https://"), httponly=True
    )


def redirect(origin: str, path: str) -> RedirectResponse:
    response = RedirectResponse(path, 303)
    _clear_flow(response, origin)
    return response


def _failed_login(
    request: Request, origin: str, flow: dict[str, Any] | None = None
) -> RedirectResponse:
    if "text/html" not in request.headers.get("accept", ""):
        detail = "Sign-in failed" if flow else "Login expired"
        raise HTTPException(400, detail) from None
    if not flow:
        return redirect(origin, "/?auth=expired")
    # Only a validated flow can choose the return page or carry an invitation.
    page = "/register" if flow["register"] else "/"
    denied = request.query_params.getlist("error") == ["access_denied"]
    status = "cancelled" if denied else "failed"
    public = flow.get("invitation")
    suffix = f"&invitation={public}" if public else ""
    return redirect(origin, f"{page}?auth={status}{suffix}")


def _origins(cfg: Login) -> dict[str, str]:
    origins = {}
    for value in (cfg.origin, *cfg.additional_origins):
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.port == 0
            or parsed.netloc.endswith(":")
            or parsed.username is not None
            or value != f"{parsed.scheme}://{parsed.netloc}"
            or parsed.netloc in origins
            or "\\" in value
        ):
            raise ValueError("Invalid or ambiguous OIDC origin")
        origins[parsed.netloc] = value
    endpoint(cfg.issuer)
    return origins


def _workspace_id(request: Request) -> str:
    """Use the page's workspace or one explicit header on an API request."""
    workspace_id = request.path_params.get("workspace_id")
    if workspace_id is None:
        ids = request.headers.getlist("x-workspace-id")
        if len(ids) != 1:
            raise HTTPException(400, "Select a workspace")
        workspace_id = ids[0]
    if not isinstance(workspace_id, str) or not re.fullmatch(
        r"[0-9a-f]{32}", workspace_id
    ):
        raise HTTPException(404, WORKSPACE_MISSING)
    return workspace_id


class BrowserAuth:
    """Bind the identity provider and browser session policy to one application."""

    def __init__(
        self,
        engine: AsyncEngine,
        cfg: Login | None,
        transport: httpx.AsyncBaseTransport | None,
    ) -> None:
        self.engine = engine
        self.adapter = ADAPTERS[cfg.provider](cfg, transport) if cfg else None
        self.origins = _origins(cfg) if cfg else {}
        # Pending OIDC exchanges retain their stricter, full configuration binding.
        self.policy = db.digest(cfg.model_dump_json()) if cfg else ""
        self.session_binding = session_policy(cfg) if cfg else ""

    def _login_context(self, request: Request) -> tuple[HostedOIDC, str]:
        if not self.adapter:
            raise HTTPException(503, SIGN_IN_UNAVAILABLE)
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or hosts[0] not in self.origins:
            raise HTTPException(400, "Unrecognized sign-in host")
        return self.adapter, self.origins[hosts[0]]

    def request_origin(self, request: Request) -> str:
        return self._login_context(request)[1]

    async def browser(self, request: Request) -> db.Browser:
        adapter, origin = self._login_context(request)
        # Release the database connection before the provider round trip.
        async with AsyncSession(self.engine) as s:
            row = await sessions.load(s, request, origin, self.session_binding)
        try:
            active = await adapter.active_session(row)
        except _PROVIDER_ERRORS:
            raise HTTPException(503, "Sign-in temporarily unavailable") from None
        if not active:
            async with AsyncSession(self.engine) as s, s.begin():
                await s.exec(
                    delete(db.Browser).where(col(db.Browser.digest) == row.digest)
                )
            raise HTTPException(401, "Sign in required")
        return row

    async def _grant(
        self, s: AsyncSession, request: Request, who: str, *, scoped: bool
    ) -> dict[str, Any]:
        """Resolve the organization and role behind this request."""
        workspace, member, org = db.Workspace, db.Membership, db.Organization
        query = (
            select(workspace.id, org, member.role)
            .join(member, col(member.organization) == col(workspace.identity))
            .join(org, col(org.id) == col(member.organization))
            .where(member.identity == who, col(workspace.registered_at).is_not(None))
        )
        public_id = request.path_params.get("organization_id")
        ids = request.headers.getlist("x-account-id")
        spaces = request.headers.getlist("x-workspace-id")
        if len(ids) > 1 or len(spaces) > 1:
            raise HTTPException(400, "Select one account")
        if public_id is not None and ids and public_id != ids[0]:
            raise HTTPException(404, "Account not found")
        if public_id is None and ids:
            public_id = ids[0]
        if public_id is not None:
            query = query.where(org.public_id == public_id)
        if scoped:
            query = query.where(workspace.id == _workspace_id(request))
            missing = HTTPException(404, WORKSPACE_MISSING)
        else:
            query = query.where(workspace.is_default)
            if spaces and public_id is None:
                query = query.where(
                    col(org.id).in_(
                        select(workspace.identity).where(workspace.id == spaces[0])
                    )
                )
                missing = HTTPException(404, WORKSPACE_MISSING)
            elif public_id is not None:
                missing = HTTPException(404, "Account not found")
            else:
                query = query.order_by(
                    col(member.created),
                    col(member.organization),
                ).limit(1)
                missing = HTTPException(401, "Sign in required")
        row = (await s.exec(query)).one_or_none()
        if row is None:
            if not await db.has_organization(s, who):
                raise OrganizationRequired()
            raise missing
        owner, organization, role = row
        path = getattr(request.scope.get("route"), "path", None)
        if not access.permits(role, request.method, path):
            raise HTTPException(403, "Your role does not allow this action.")
        grant = {
            "identity": organization.id,
            "role": role,
            "account": organization.public_id,
        }
        return {**grant, "owner": owner} if scoped else grant

    async def person(self, request: Request) -> dict[str, Any]:
        """Authenticate the person without selecting an organization."""
        row = await self.browser(request)
        profile: sessions.Profile = row.data["account"]
        return {**profile, "member": profile["identity"], "csrf": row.data["csrf"]}

    async def authenticate(self, request: Request, *, scoped: bool) -> dict[str, Any]:
        row = await self.browser(request)
        async with AsyncSession(self.engine) as s, s.begin():
            profile: sessions.Profile = row.data["account"]
            who = profile["identity"]
            return {
                **profile,
                "member": who,
                "csrf": row.data["csrf"],
                "origin": row.data["origin"],
                **await self._grant(s, request, who, scoped=scoped),
            }

    async def require(self, request: Request) -> dict[str, Any]:
        return await self.authenticate(request, scoped=True)

    async def account(self, request: Request) -> dict[str, Any]:
        return await self.authenticate(request, scoped=False)

    @staticmethod
    async def _prune_expired(s: AsyncSession) -> None:
        await s.exec(
            delete(db.Browser).where(col(db.Browser.expires) <= int(time.time()))
        )

    async def start(
        self, request: Request, response: Response, data: AuthRequest
    ) -> AuthRedirect:
        adapter, origin = self._login_context(request)
        if request.headers.getlist("origin") != [origin]:
            raise HTTPException(403, "Invalid sign-in origin")
        if adapter.config.embedded_clerk:
            raise HTTPException(400, "Use in-app sign-in")
        register = data.intent == "register"
        flow_cookie, state = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        try:
            destination, proof = await adapter.authorize(
                origin + CALLBACK_PATH, state, register=register
            )
        except _PROVIDER_ERRORS:
            raise HTTPException(503, "Identity provider unavailable") from None
        async with AsyncSession(self.engine) as s, s.begin():
            await self._prune_expired(s)
            s.add(
                db.Browser(
                    digest=db.digest(flow_cookie),
                    expires=int(time.time()) + 300,
                    data={
                        "register": register,
                        "invitation": data.invitation,
                        "started": int(time.time()),
                        "state": state,
                        "proof": proof,
                        "policy": self.policy,
                        "origin": origin,
                    },
                )
            )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.set_cookie(
            cookie(origin, FLOW),
            flow_cookie,
            max_age=300,
            secure=origin.startswith("https://"),
            httponly=True,
            samesite="lax",
        )
        return AuthRedirect(redirect=destination)

    async def _take_flow(self, request: Request, origin: str) -> dict[str, Any] | None:
        async with AsyncSession(self.engine) as s, s.begin():
            record = await s.get(
                db.Browser,
                db.digest(request.cookies.get(cookie(origin, FLOW), "")),
                with_for_update=True,
            )
            if (
                not record
                or record.expires <= time.time()
                or "state" not in record.data
            ):
                return None
            flow = record.data
            await s.delete(record)
        return flow

    async def callback(self, request: Request) -> RedirectResponse:
        adapter, origin = self._login_context(request)
        if adapter.config.embedded_clerk:
            raise HTTPException(400, "Use in-app sign-in")
        issuer = adapter.config.issuer
        flow = await self._take_flow(request, origin)
        if not flow:
            return _failed_login(request, origin)
        q = request.query_params
        if (
            flow.get("policy") != self.policy
            or flow.get("origin") != origin
            or q.getlist("state") != [flow["state"]]
            or q.getlist("iss") not in ([], [issuer])
            or type(flow.get("register")) is not bool
        ):
            raise HTTPException(400, "Sign-in failed")
        try:
            if len(q.getlist("code")) != 1 or not q["code"] or "error" in q:
                raise ValueError
            claims, userinfo = await adapter.exchange(
                origin + CALLBACK_PATH, q["code"], flow["proof"], flow["started"]
            )
        except _PROVIDER_ERRORS:
            return _failed_login(request, origin, flow)
        response = redirect(origin, "/")
        response.headers["location"] = await self._complete(
            request, response, origin, flow, claims, adapter.config, userinfo
        )
        return response

    async def clerk_session(
        self, request: Request, response: Response, data: ClerkRequest
    ) -> AuthRedirect:
        adapter, origin = self._login_context(request)
        if not isinstance(adapter, Clerk) or not adapter.config.embedded_clerk:
            raise HTTPException(400, "In-app sign-in is disabled")
        if request.headers.getlist("origin") != [origin]:
            raise HTTPException(403, "Invalid sign-in origin")
        try:
            claims = await adapter.session(data.token.get_secret_value(), origin)
        except (httpx.HTTPError, OSError):
            raise HTTPException(503, "Identity provider unavailable") from None
        except _PROVIDER_ERRORS:
            raise HTTPException(401, "Invalid Clerk session") from None
        flow = {"register": data.intent == "register", "invitation": data.invitation}
        path = await self._complete(
            request, response, origin, flow, claims, adapter.config
        )
        return AuthRedirect(redirect=path)

    async def _complete(
        self,
        request: Request,
        response: Response,
        origin: str,
        flow: dict[str, Any],
        claims: dict[str, Any],
        login: Login,
        userinfo: tuple[str, str] | None = None,
    ) -> str:
        now = int(time.time())
        provider_session = (
            claims.get("sid") if login.better_auth_session_socket else None
        )
        if login.better_auth_session_socket and (
            not isinstance(provider_session, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", provider_session)
        ):
            raise HTTPException(400, "Missing or invalid provider session")
        until = min(now + 28800, claims["exp"])
        if until <= now:
            raise HTTPException(400, "Sign-in expired")
        async with AsyncSession(self.engine) as s, s.begin():
            # Embedded sign-ins skip the hosted authorization start.
            await self._prune_expired(s)
            current = await s.get(
                db.Browser, sessions.session_key(request, origin), with_for_update=True
            )
            who = db.identity(login.issuer, claims["sub"])
            identity = _profile(who, claims)
            picture = claims.get("picture")
            if (
                isinstance(picture, str)
                and picture.startswith(login.avatar_origin + "/")
                and len(picture) <= 2048
                and picture.isprintable()
            ):
                identity["avatar_url"] = picture
            state = await db.login_state(s, who, register=flow["register"])
            profile = identity if state != "unknown" else None
            if state == "active":
                await db.remember_member(s, who, identity)
            # Keep the public invitation ID in our bound login flow only.
            # No redirect URL or invitation code may be supplied by the caller.
            destination = _landing(state, flow.get("invitation"))
            if (
                profile
                and isinstance(self.adapter, Clerk)
                and self.adapter.config.embedded_clerk
            ):
                profile["clerk_session"] = claims["sid"]
            await sessions.replace(
                s,
                response,
                origin,
                self.session_binding,
                current,
                profile,
                until,
                provider_session=provider_session,
                userinfo=None if provider_session else userinfo,
            )
            return destination

    async def logout(self, request: Request, response: Response) -> None:
        origin = self.request_origin(request)
        async with AsyncSession(self.engine) as s, s.begin():
            current = await sessions.load(
                s, request, origin, self.session_binding, lock=True
            )
            sid = current.data["account"].get("clerk_session")
            await sessions.replace(
                s, response, origin, self.session_binding, current, None
            )
        _clear_flow(response, origin)
        if sid and isinstance(self.adapter, Clerk):
            try:
                await self.adapter.revoke(sid)
            except _PROVIDER_ERRORS:
                # Local logout must complete even during a provider outage.
                return


def _profile(who: str, claims: dict[str, Any]) -> sessions.Profile:
    name = claims.get("name") or claims.get("preferred_username")
    email = claims.get("email")
    display_name = name.strip() if isinstance(name, str) else ""
    return {
        "identity": who,
        "name": (
            display_name[:120] if display_name and display_name.isprintable() else None
        ),
        "email": (
            email
            if claims.get("email_verified") is True
            and isinstance(email, str)
            and 0 < len(email) <= 254
            and email.isprintable()
            else None
        ),
    }


def auth_routes(
    api: FastAPI,
    engine: AsyncEngine,
    cfg: Login | None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[SessionDependency, SessionDependency, SessionDependency]:
    auth = BrowserAuth(engine, cfg, transport)
    origin_errors: dict[int | str, dict[str, Any]] = {
        400: error_response("The sign-in host is not recognized."),
        503: error_response("Sign-in is unavailable."),
    }
    api.post(
        "/auth/start",
        operation_id="startAuthentication",
        responses={
            **origin_errors,
            403: error_response("The sign-in origin is invalid."),
        },
    )(auth.start)
    api.post(
        "/auth/clerk",
        operation_id="createClerkSession",
        responses={
            **origin_errors,
            401: error_response("Invalid Clerk session."),
            403: error_response("Invalid sign-in origin."),
        },
    )(auth.clerk_session)
    api.get(CALLBACK_PATH, include_in_schema=False, responses=origin_errors)(
        auth.callback
    )
    api.post(
        "/auth/logout", operation_id="signOut", status_code=204, responses=origin_errors
    )(auth.logout)
    return auth.account, auth.require, auth.person

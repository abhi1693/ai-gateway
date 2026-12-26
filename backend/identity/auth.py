"""OpenID Connect authorization code flow with browser binding and S256 PKCE."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal
from urllib.parse import quote_plus, urlencode, urlsplit

import httpx
import jwt
from api.errors import error_response
from concurrency.async_work import TLS, compute, decode
from config.settings import Environment, Strict
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from identity import browser_sessions as sessions
from identity.browser_sessions import FLOW, cookie
from pydantic import Field, SecretStr
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

CALLBACK_PATH = "/auth/callback"
SIGN_IN_UNAVAILABLE = "Sign-in not configured"

ALGS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "EdDSA"]


# OAuth 2.0 scope-token (RFC 6749, section 3.3).
Scope = Annotated[str, Field(pattern=r"^[\x21\x23-\x5B\x5D-\x7E]+$")]


class IdentitySettings(Environment):
    oidc_extra_scopes: list[Scope] = Field(default_factory=list)
    oidc_registration_prompt: Literal["auto", "create", "login"] = "auto"
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")
    oidc_origin: str = "http://localhost:4501"
    oidc_additional_origins: list[str] = Field(default_factory=list)
    oidc_auth_method: Literal["none", "client_secret_basic", "client_secret_post"] = (
        "none"
    )


class Login(Strict):
    extra_scopes: list[Scope] = Field(default_factory=list)
    registration_prompt: Literal["auto", "create", "login"] = "auto"
    issuer: str = Field(min_length=1)
    client_id: str = Field(min_length=1)
    origin: str = Field(min_length=1)
    additional_origins: list[str] = Field(default_factory=list)
    method: Literal["none", "client_secret_basic", "client_secret_post"] = "none"
    secret: SecretStr = SecretStr("")

    @classmethod
    def load(cls) -> "Login | None":
        env = IdentitySettings()
        if not env.oidc_issuer and not env.oidc_client_id:
            return None
        if (
            env.oidc_auth_method != "none"
            and not env.oidc_client_secret.get_secret_value()
        ):
            raise ValueError("OIDC_CLIENT_SECRET required")
        return cls(
            issuer=env.oidc_issuer,
            extra_scopes=env.oidc_extra_scopes,
            registration_prompt=env.oidc_registration_prompt,
            client_id=env.oidc_client_id,
            origin=env.oidc_origin,
            additional_origins=env.oidc_additional_origins,
            method=env.oidc_auth_method,
            secret=env.oidc_client_secret,
        )


def endpoint(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
        or "\\" in url
    ):
        raise ValueError
    return url


def challenge(verifier: str) -> str:
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )


def user_claims(
    token: str, keys: dict[str, Any], config: Login, nonce: str
) -> dict[str, Any]:
    # Use the header only for key selection. No claims are read until verification.
    header = jwt.get_unverified_header(token)
    alg = header["alg"]
    if alg not in ALGS:
        raise ValueError
    matches = [
        k
        for k in keys["keys"]
        if k.get("use", "sig") == "sig"
        and k.get("alg", alg) == alg
        and ("kid" not in header or header["kid"] == k.get("kid"))
        and k.get("kty") in ("RSA", "EC", "OKP")
    ]
    if len(matches) != 1:
        raise ValueError
    key = jwt.PyJWK.from_dict(matches[0], algorithm=alg)
    claims = jwt.decode(
        token,
        key,
        algorithms=ALGS,
        audience=config.client_id,
        issuer=config.issuer,
        options={
            "verify_signature": True,
            "require": ["iss", "aud", "sub", "iat", "exp", "nonce"],
        },
    )
    aud = claims["aud"]
    if (
        not claims["sub"]
        or not hmac.compare_digest(claims["nonce"], nonce)
        or claims.get("azp", config.client_id) != config.client_id
        or (isinstance(aud, list) and len(aud) > 1 and "azp" not in claims)
        or type(claims["iat"]) is not int
        or type(claims["exp"]) is not int
    ):
        raise ValueError
    return claims


def session_policy(cfg: Login) -> str:
    # The exact callback origin is checked independently on every request.
    return db.digest(
        json.dumps(
            [
                "session-v1",
                cfg.issuer,
                cfg.client_id,
                cfg.method,
                sorted({"openid", *cfg.extra_scopes}),
            ],
            separators=(",", ":"),
        )
    )


class Registration(Strict):
    redirect: str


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


def return_path(row: db.Browser, event: str) -> str:
    # An expired or removed active account leaves the public chooser as
    # the only page that can show the result of an add-account attempt.
    path = "/account/workspaces" if sessions.SignIns(row).active else "/"
    return f"{path}?account={event}"


def redirect(origin: str, path: str) -> RedirectResponse:
    response = RedirectResponse(
        path,
        303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    response.delete_cookie(
        cookie(origin, FLOW), secure=origin.startswith("https://"), httponly=True
    )
    return response


def _origins(cfg: Login) -> dict[str, str]:
    origins = {}
    for value in (cfg.origin, *cfg.additional_origins):
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or value != f"{parsed.scheme}://{parsed.netloc}"
            or parsed.netloc in origins
            or "\\" in value
        ):
            raise ValueError("Invalid or ambiguous OIDC origin")
        origins[parsed.netloc] = value
    if urlsplit(endpoint(cfg.issuer)).query:
        raise ValueError("Invalid OIDC issuer")
    return origins


class BrowserAuth:
    """Bind the OIDC provider and browser session policy to one application."""

    def __init__(
        self,
        engine: AsyncEngine,
        cfg: Login | None,
        transport: httpx.AsyncBaseTransport | None,
    ) -> None:
        self.engine = engine
        self.cfg = cfg
        self.transport = transport
        self.origins = _origins(cfg) if cfg else {}
        # Pending OIDC exchanges retain their stricter, full configuration binding.
        self.policy = db.digest(cfg.model_dump_json()) if cfg else ""
        self.session_binding = session_policy(cfg) if cfg else ""

    def _login_context(self, request: Request) -> tuple[Login, str]:
        if not self.cfg:
            raise HTTPException(503, SIGN_IN_UNAVAILABLE)
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or hosts[0] not in self.origins:
            raise HTTPException(400, "Unrecognized sign-in host")
        return self.cfg, self.origins[hosts[0]]

    def request_origin(self, request: Request) -> str:
        return self._login_context(request)[1]

    async def browser(
        self, s: AsyncSession, request: Request, *, lock: bool = False
    ) -> db.Browser:
        origin = self.request_origin(request)
        return await sessions.load(
            s, request, origin, self.session_binding, self.policy, lock=lock
        )

    async def authenticate(self, request: Request, *, scoped: bool) -> dict[str, Any]:
        async with AsyncSession(self.engine) as s, s.begin():
            row = await self.browser(s, request)
            profile = sessions.available(row).get(row.data["active"])
            if not profile:
                raise HTTPException(401, "Select an account")
            owned = db.owned_workspaces(profile["identity"])
            user = {**profile, "csrf": row.data["csrf"], "origin": row.data["origin"]}
            if scoped:
                # Each tab selects its own workspace inside the current account.
                workspace_id = request.path_params.get("workspace_id")
                if workspace_id is None:
                    ids = request.headers.getlist("x-workspace-id")
                    if len(ids) != 1:
                        raise HTTPException(400, "Select a workspace")
                    workspace_id = ids[0]
                if not re.fullmatch(
                    r"[0-9a-f]{32}", workspace_id
                ) or not await s.scalar(owned.where(db.Workspace.id == workspace_id)):
                    raise HTTPException(404, "Workspace not found")
                user["owner"] = workspace_id
            elif not await s.scalar(owned.where(db.Workspace.is_default)):
                raise HTTPException(401, "Sign in required")
            else:
                user["browser"] = sessions.SignIns(row)
            return user

    async def require(self, request: Request) -> dict[str, Any]:
        return await self.authenticate(request, scoped=True)

    async def account(self, request: Request) -> dict[str, Any]:
        return await self.authenticate(request, scoped=False)

    async def get_json(
        self,
        method: Literal["GET", "POST"],
        url: str,
        *,
        data: dict[str, str] | None = None,
        auth: httpx.BasicAuth | None = None,
    ) -> dict[str, Any]:
        async with (
            asyncio.timeout(8),
            httpx.AsyncClient(
                verify=TLS,
                transport=self.transport,
                trust_env=False,
                follow_redirects=False,
                timeout=8,
            ) as client,
            client.stream(method, endpoint(url), data=data, auth=auth) as response,
        ):
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 1024**2:
                    raise ValueError
            document = await decode(body)
            if not isinstance(document, dict):
                raise TypeError("Expected an identity provider JSON object")
            return document

    async def metadata(self, config: Login) -> dict[str, Any]:
        doc = await self.get_json(
            "GET", config.issuer.rstrip("/") + "/.well-known/openid-configuration"
        )
        for field in (
            "prompt_values_supported",
            "code_challenge_methods_supported",
            "token_endpoint_auth_methods_supported",
        ):
            if field in doc and not isinstance(doc[field], list):
                raise ValueError
        if (
            doc["issuer"] != config.issuer
            or "S256" not in doc.get("code_challenge_methods_supported", ["S256"])
            or config.method
            not in doc.get("token_endpoint_auth_methods_supported", [config.method])
        ):
            raise ValueError
        for key in ["authorization_endpoint", "token_endpoint", "jwks_uri"]:
            endpoint(doc[key])
        return doc

    async def login(self, request: Request) -> Response:
        return await self.start(request, register=False)

    async def register_account(self, request: Request) -> Response:
        if request.headers.get("origin") != self.request_origin(request):
            raise HTTPException(403, "Invalid registration origin")
        return await self.start(request, register=True)

    async def browser_accounts(
        self, request: Request, response: Response
    ) -> sessions.BrowserAccounts:
        response.headers["Cache-Control"] = "no-store"
        async with AsyncSession(self.engine) as s, s.begin():
            row = await self.browser(s, request)
            result = await sessions.SignIns(row).choices(s)
            if result.active_account:
                identity = row.data["accounts"][result.active_account]["identity"]
                if not await s.scalar(
                    db.owned_workspaces(identity).where(db.Workspace.is_default)
                ):
                    result.active_account = None
            return result

    async def add_account(
        self, request: Request, body: sessions.AccountLogin
    ) -> Response:
        async with AsyncSession(self.engine) as s, s.begin():
            previous = (await self.browser(s, request)).digest
        return await self.start(
            request, register=body.create_account, previous=previous
        )

    async def start(
        self, request: Request, *, register: bool, previous: str | None = None
    ) -> Response:
        cfg, origin = self._login_context(request)
        try:
            doc = await self.metadata(cfg)
        except _PROVIDER_ERRORS:
            raise HTTPException(503, "Identity provider unavailable") from None
        flow_cookie, state, nonce, verifier = [
            secrets.token_urlsafe(32) for _ in range(4)
        ]
        supported = doc.get("prompt_values_supported", [])
        prompt = "login"
        if register and (
            cfg.registration_prompt == "create"
            or (cfg.registration_prompt == "auto" and "create" in supported)
        ):
            prompt = "create"
        elif previous and "select_account" in supported:
            prompt = "login select_account"
        params = urlencode(
            {
                "prompt": prompt,
                "max_age": 0,
                "client_id": cfg.client_id,
                "redirect_uri": origin + CALLBACK_PATH,
                "response_type": "code",
                "scope": " ".join(dict.fromkeys(["openid", *cfg.extra_scopes])),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge(verifier),
                "code_challenge_method": "S256",
            }
        )
        async with AsyncSession(self.engine) as s, s.begin():
            await s.exec(
                delete(db.Browser).where(col(db.Browser.expires) <= int(time.time()))
            )
            s.add(
                db.Browser(
                    digest=db.digest(flow_cookie),
                    expires=int(time.time()) + 300,
                    data={
                        "register": register,
                        "previous": previous,
                        "started": int(time.time()),
                        "state": state,
                        "nonce": nonce,
                        "verifier": verifier,
                        "policy": self.policy,
                        "origin": origin,
                    },
                )
            )
        url = doc["authorization_endpoint"]
        destination = url + ("&" if "?" in url else "?") + params
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        response = (
            JSONResponse({"redirect": destination}, headers=headers)
            if register or previous
            else RedirectResponse(destination, 303, headers=headers)
        )
        response.set_cookie(
            cookie(origin, FLOW),
            flow_cookie,
            max_age=300,
            secure=origin.startswith("https://"),
            httponly=True,
            samesite="lax",
        )
        return response

    async def _take_flow(self, request: Request, origin: str) -> dict[str, Any]:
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
                raise HTTPException(400, "Login expired")
            flow = record.data
            await s.delete(record)
        return flow

    async def _exchange(
        self, cfg: Login, code: str, origin: str, flow: dict[str, Any]
    ) -> dict[str, Any]:
        doc = await self.metadata(cfg)
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": flow["verifier"],
            "redirect_uri": origin + CALLBACK_PATH,
        }
        auth = None
        secret = cfg.secret.get_secret_value() if cfg.method != "none" else ""
        if cfg.method == "client_secret_basic":
            auth = httpx.BasicAuth(quote_plus(cfg.client_id), quote_plus(secret))
        else:
            data["client_id"] = cfg.client_id
            if cfg.method == "client_secret_post":
                data["client_secret"] = secret
        tokens = await self.get_json(
            "POST", doc["token_endpoint"], data=data, auth=auth
        )
        claims = await compute(
            user_claims,
            tokens["id_token"],
            await self.get_json("GET", doc["jwks_uri"]),
            cfg,
            flow["nonce"],
        )
        # A new token's iat alone says nothing about the age of the login.
        authenticated = claims.get("auth_time")
        if (
            type(flow["register"]) is not bool
            or type(authenticated) is not int
            or not flow["started"] <= authenticated <= claims["iat"]
        ):
            raise ValueError
        return claims

    async def callback(self, request: Request) -> RedirectResponse:
        cfg, origin = self._login_context(request)
        flow = await self._take_flow(request, origin)
        try:
            q = request.query_params
            previous = flow.get("previous")
            if (
                flow["policy"] != self.policy
                or flow.get("origin") != origin
                or q.getlist("state") != [flow["state"]]
                or q.get("iss", cfg.issuer) != cfg.issuer
                or (previous and previous != sessions.session_key(request, origin))
            ):
                raise ValueError
            if previous and "error" in q:
                async with AsyncSession(self.engine) as s:
                    existing = await self.browser(s, request)
                    return redirect(origin, return_path(existing, "cancelled"))
            if len(q.getlist("code")) != 1 or not q["code"] or "error" in q:
                raise ValueError
            claims = await self._exchange(cfg, q["code"], origin, flow)
        except _PROVIDER_ERRORS:
            raise HTTPException(400, "Sign-in failed") from None
        return await self._complete(request, origin, flow, claims, cfg.issuer)

    async def _complete(
        self,
        request: Request,
        origin: str,
        flow: dict[str, Any],
        claims: dict[str, Any],
        issuer: str,
    ) -> RedirectResponse:
        previous = flow.get("previous")
        now = int(time.time())
        until = min(now + 28800, claims["exp"])
        if until <= now:
            raise HTTPException(400, "Sign-in expired")
        async with AsyncSession(self.engine) as s, s.begin():
            current: db.Browser | None
            profiles: dict[str, sessions.Profile] = {}
            # Explicit add flows must still have the initiating browser session
            # after the external token exchange.
            initiating = await self.browser(s, request, lock=True) if previous else None
            if initiating is not None:
                current = initiating
                profiles = sessions.available(initiating)
            else:
                current = await s.get(
                    db.Browser,
                    sessions.session_key(request, origin),
                    with_for_update=True,
                )
            who = db.identity(issuer, claims["sub"])
            user = await db.workspace_for_login(s, who, register=flow["register"])
            if user is None:
                if initiating is not None:
                    return redirect(
                        origin, return_path(initiating, "registration-required")
                    )
                response = redirect(origin, "/?registration=required")
                await sessions.replace(
                    s, response, origin, self.session_binding, current, {}, None
                )
                return response
            key = _add_profile(profiles, who, claims, until)
            response = redirect(
                origin, "/account/workspaces?account=connected" if previous else "/"
            )
            await sessions.replace(
                s, response, origin, self.session_binding, current, profiles, key
            )
            return response

    async def change(self, request: Request, key: str, *, remove: bool) -> Response:
        origin = self.request_origin(request)
        response = Response(status_code=204)
        async with AsyncSession(self.engine) as s, s.begin():
            current = await self.browser(s, request, lock=True)
            profiles = sessions.available(current)
            if key not in profiles:
                raise HTTPException(404, "This account is no longer signed in.")
            if remove:
                del profiles[key]
                active = current.data["active"]
                if active not in profiles:
                    active = None
            else:
                if not await s.scalar(
                    db.owned_workspaces(profiles[key]["identity"]).where(
                        db.Workspace.is_default
                    )
                ):
                    raise HTTPException(404, "Account unavailable")
                active = key
            await sessions.replace(
                s, response, origin, self.session_binding, current, profiles, active
            )
        return response

    async def label_account(
        self, request: Request, account_id: str, body: sessions.AccountLabel
    ) -> Response:
        async with AsyncSession(self.engine) as s, s.begin():
            current = await self.browser(s, request, lock=True)
            profiles = sessions.available(current)
            if account_id not in profiles:
                raise HTTPException(404, "This account is no longer signed in.")
            await sessions.save_label(s, profiles[account_id]["identity"], body.label)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    async def switch_account(
        self, request: Request, body: sessions.AccountSelection
    ) -> Response:
        return await self.change(request, body.account_id, remove=False)

    async def remove_account(
        self, request: Request, body: sessions.AccountSelection
    ) -> Response:
        return await self.change(request, body.account_id, remove=True)

    async def logout(self, request: Request) -> RedirectResponse:
        origin = self.request_origin(request)
        response = redirect(origin, "/")
        async with AsyncSession(self.engine) as s, s.begin():
            current = await self.browser(s, request, lock=True)
            await sessions.replace(
                s, response, origin, self.session_binding, current, {}, None
            )
        return response


def _add_profile(
    profiles: dict[str, sessions.Profile], who: str, claims: dict[str, Any], until: int
) -> str:
    key = next(
        (key for key, p in profiles.items() if p["identity"] == who), None
    ) or secrets.token_hex(16)
    prior = profiles.get(key)
    profiles[key] = {
        "identity": who,
        "label": prior.get("label") if prior else None,
        "name": (claims["name"][:120] if isinstance(claims.get("name"), str) else None),
        "email": (
            claims["email"][:254]
            if claims.get("email_verified") is True
            and isinstance(claims.get("email"), str)
            else None
        ),
        "expires": until,
    }
    return key


def auth_routes(
    api: FastAPI,
    engine: AsyncEngine,
    cfg: Login | None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[SessionDependency, SessionDependency]:
    auth = BrowserAuth(engine, cfg, transport)
    origin_errors: dict[int | str, dict[str, Any]] = {
        400: error_response("The sign-in host is not recognized."),
        503: error_response("Sign-in is unavailable."),
    }
    account_errors: dict[int | str, dict[str, Any]] = {
        **origin_errors,
        404: error_response("The account is no longer signed in."),
    }
    api.get("/auth/login", include_in_schema=False, responses=origin_errors)(auth.login)
    api.post(
        "/auth/register",
        operation_id="registerAccount",
        response_model=Registration,
        responses={
            **origin_errors,
            403: error_response("The registration origin is invalid."),
        },
    )(auth.register_account)
    api.get(
        "/auth/accounts",
        operation_id="getBrowserAccounts",
        responses=origin_errors,
    )(auth.browser_accounts)
    api.post(
        "/auth/accounts/add",
        operation_id="addAccount",
        responses=origin_errors,
        response_model=Registration,
    )(auth.add_account)
    api.get(CALLBACK_PATH, include_in_schema=False, responses=origin_errors)(
        auth.callback
    )
    api.put(
        "/auth/accounts/{account_id}",
        operation_id="labelAccount",
        status_code=204,
        responses=account_errors,
    )(auth.label_account)
    api.post(
        "/auth/accounts/switch",
        operation_id="switchAccount",
        responses=account_errors,
        status_code=204,
    )(auth.switch_account)
    api.post(
        "/auth/accounts/remove",
        operation_id="removeAccount",
        responses=account_errors,
        status_code=204,
    )(auth.remove_account)
    api.post("/auth/logout", operation_id="signOut", responses=origin_errors)(
        auth.logout
    )
    return auth.account, auth.require

"""OpenID Connect authorization code flow with browser binding and S256 PKCE."""

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Annotated, Literal
from urllib.parse import quote_plus, urlencode, urlsplit

import database as db
import httpx
import jwt
from async_work import TLS, compute, decode
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import Field, SecretStr
from settings import Environment, Strict
from sqlalchemy import delete
from sqlmodel.ext.asyncio.session import AsyncSession

COOKIE = "__Host-router-session"
FLOW = "__Host-router-flow"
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
    provider_endpoint_allowlist: list[str] = Field(default_factory=list)


class Login(Strict):
    extra_scopes: list[Scope] = Field(default_factory=list)
    registration_prompt: Literal["auto", "create", "login"] = "auto"
    issuer: str = Field(min_length=1)
    client_id: str = Field(min_length=1)
    origin: str = Field(min_length=1)
    additional_origins: list[str] = Field(default_factory=list)
    method: Literal["none", "client_secret_basic", "client_secret_post"] = "none"
    secret: SecretStr = SecretStr("")
    allowed_endpoints: list[str] = Field(default_factory=list)

    @classmethod
    def load(cls):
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
            allowed_endpoints=env.provider_endpoint_allowlist,
        )


def endpoint(url):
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


def challenge(verifier):
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )


def user_claims(token, keys, config, nonce):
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
        algorithms=[alg],
        audience=config.client_id,
        issuer=config.issuer,
        options={"require": ["iss", "aud", "sub", "iat", "exp", "nonce"]},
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


def session_policy(cfg):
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


def auth_routes(api, engine, cfg, transport=None):
    origins = {}
    if cfg:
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
        # Pending OIDC exchanges retain their stricter, full configuration binding.
        policy = db.digest(cfg.model_dump_json())
        session_binding = session_policy(cfg)

    def request_origin(request):
        if not cfg:
            raise HTTPException(503, "Sign-in not configured")
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or hosts[0] not in origins:
            raise HTTPException(400, "Unrecognized sign-in host")
        return origins[hosts[0]]

    def cookie(origin, name):
        if origin.startswith("https://"):
            return name
        return name.replace("__Host-router-", "router-http-")

    async def require(request: Request):
        if not cfg:
            raise HTTPException(503, "Sign-in not configured")
        origin = request_origin(request)
        async with AsyncSession(engine) as s:
            row = await s.get(
                db.Browser, db.digest(request.cookies.get(cookie(origin, COOKIE), ""))
            )
            if (
                not row
                or row.expires <= time.time()
                or row.data.get("policy") not in (session_binding, policy)
                or row.data.get("origin") != origin
                or "owner" not in row.data
                or not row.data.get("identity")
            ):
                raise HTTPException(401, "Sign in required")
            owner = await s.get(db.Workspace, row.data["owner"])
            if (
                not owner
                or owner.registered_at is None
                or owner.identity != row.data["identity"]
            ):
                raise HTTPException(401, "Sign in required")
            if request.method != "GET" and (
                request.headers.get("origin") != origin
                or not hmac.compare_digest(
                    request.headers.get("x-csrf-token", "").encode(),
                    row.data["csrf"].encode(),
                )
            ):
                raise HTTPException(403, "CSRF check failed")
            # Upgrade existing sessions only after all checks, without extending expiry.
            data = row.data
            if data["policy"] == policy:
                data = {**data, "policy": session_binding}
                row.data = data
                await s.commit()
            return data

    async def get_json(method, url, **kw):
        async with (
            asyncio.timeout(8),
            httpx.AsyncClient(
                verify=TLS,
                transport=transport,
                trust_env=False,
                follow_redirects=False,
                timeout=8,
            ) as client,
            client.stream(method, endpoint(url), **kw) as response,
        ):
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 1024**2:
                    raise ValueError
            return await decode(body)

    async def metadata():
        if not cfg:
            raise HTTPException(503, "Sign-in not configured")
        doc = await get_json(
            "GET", cfg.issuer.rstrip("/") + "/.well-known/openid-configuration"
        )
        for field in (
            "prompt_values_supported",
            "code_challenge_methods_supported",
            "token_endpoint_auth_methods_supported",
        ):
            if field in doc and not isinstance(doc[field], list):
                raise ValueError
        if (
            doc["issuer"] != cfg.issuer
            or "S256" not in doc.get("code_challenge_methods_supported", ["S256"])
            or cfg.method
            not in doc.get("token_endpoint_auth_methods_supported", [cfg.method])
        ):
            raise ValueError
        for key in ["authorization_endpoint", "token_endpoint", "jwks_uri"]:
            endpoint(doc[key])
        return doc

    errors = (
        httpx.HTTPError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        jwt.PyJWTError,
    )

    @api.get("/auth/login", include_in_schema=False)
    async def login(request: Request):
        return await start(request, register=False)

    @api.post(
        "/auth/register", operation_id="registerAccount", response_model=Registration
    )
    async def register_account(request: Request):
        if request.headers.get("origin") != request_origin(request):
            raise HTTPException(403, "Invalid registration origin")
        return await start(request, register=True)

    async def start(request: Request, *, register: bool):
        origin = request_origin(request)
        try:
            doc = await metadata()
        except errors:
            raise HTTPException(503, "Identity provider unavailable") from None
        browser, state, nonce, verifier = [secrets.token_urlsafe(32) for _ in range(4)]
        params = urlencode(
            {
                "prompt": "create"
                if register
                and (
                    cfg.registration_prompt == "create"
                    or (
                        cfg.registration_prompt == "auto"
                        and "create" in doc.get("prompt_values_supported", [])
                    )
                )
                else "login",
                "max_age": 0,
                "client_id": cfg.client_id,
                "redirect_uri": origin + "/auth/callback",
                "response_type": "code",
                "scope": " ".join(dict.fromkeys(["openid", *cfg.extra_scopes])),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge(verifier),
                "code_challenge_method": "S256",
            }
        )
        async with AsyncSession(engine) as s, s.begin():
            await s.exec(
                delete(db.Browser).where(db.Browser.expires <= int(time.time()))
            )
            s.add(
                db.Browser(
                    digest=db.digest(browser),
                    expires=int(time.time()) + 300,
                    data={
                        "register": register,
                        "started": int(time.time()),
                        "state": state,
                        "nonce": nonce,
                        "verifier": verifier,
                        "policy": policy,
                        "origin": origin,
                    },
                )
            )
        url = doc["authorization_endpoint"]
        destination = url + ("&" if "?" in url else "?") + params
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        response = (
            JSONResponse({"redirect": destination}, headers=headers)
            if register
            else RedirectResponse(destination, 303, headers=headers)
        )
        response.set_cookie(
            cookie(origin, FLOW),
            browser,
            max_age=300,
            secure=origin.startswith("https://"),
            httponly=True,
            samesite="lax",
        )
        return response

    @api.get("/auth/callback", include_in_schema=False)
    async def callback(request: Request):
        origin = request_origin(request)
        if not cfg:
            raise HTTPException(503, "Sign-in not configured")
        async with AsyncSession(engine) as s, s.begin():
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
        try:
            q = request.query_params
            if (
                flow["policy"] != policy
                or flow.get("origin") != origin
                or q.getlist("state") != [flow["state"]]
                or len(q.getlist("code")) != 1
                or not q["code"]
                or "error" in q
                or q.get("iss", cfg.issuer) != cfg.issuer
            ):
                raise ValueError
            doc = await metadata()
            data = {
                "grant_type": "authorization_code",
                "code": q["code"],
                "code_verifier": flow["verifier"],
                "redirect_uri": origin + "/auth/callback",
            }
            auth = None
            secret = cfg.secret.get_secret_value() if cfg.method != "none" else ""
            if cfg.method == "client_secret_basic":
                auth = httpx.BasicAuth(quote_plus(cfg.client_id), quote_plus(secret))
            else:
                data["client_id"] = cfg.client_id
                if cfg.method == "client_secret_post":
                    data["client_secret"] = secret
            tokens = await get_json("POST", doc["token_endpoint"], data=data, auth=auth)
            claims = await compute(
                user_claims,
                tokens["id_token"],
                await get_json("GET", doc["jwks_uri"]),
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
        except errors:
            raise HTTPException(400, "Sign-in failed") from None
        sid = secrets.token_urlsafe(32)
        ttl = min(28800, claims["exp"] - int(time.time()))
        async with AsyncSession(engine) as s, s.begin():
            who = db.identity(cfg.issuer, claims["sub"])
            user = await db.workspace_for_login(s, who, register=flow["register"])
            await s.exec(
                delete(db.Browser).where(
                    db.Browser.digest
                    == db.digest(request.cookies.get(cookie(origin, COOKIE), ""))
                )
            )
            if user is None:
                response = RedirectResponse(
                    "/?registration=required",
                    303,
                    headers={
                        "Cache-Control": "no-store",
                        "Referrer-Policy": "no-referrer",
                    },
                )
                for name in (FLOW, COOKIE):
                    response.delete_cookie(
                        cookie(origin, name),
                        secure=origin.startswith("https://"),
                        httponly=True,
                    )
                return response
            s.add(
                db.Browser(
                    digest=db.digest(sid),
                    expires=int(time.time()) + ttl,
                    data={
                        "owner": user.id,
                        "identity": user.identity,
                        "csrf": secrets.token_urlsafe(32),
                        "policy": session_binding,
                        "origin": origin,
                    },
                )
            )
        response = RedirectResponse(
            "/",
            303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
        response.delete_cookie(
            cookie(origin, FLOW), secure=origin.startswith("https://"), httponly=True
        )
        response.set_cookie(
            cookie(origin, COOKIE),
            sid,
            max_age=ttl,
            secure=origin.startswith("https://"),
            httponly=True,
            samesite="lax",
        )
        return response

    @api.post("/auth/logout", operation_id="signOut")
    async def logout(request: Request):
        origin = (await require(request))["origin"]
        async with AsyncSession(engine) as s, s.begin():
            await s.exec(
                delete(db.Browser).where(
                    db.Browser.digest
                    == db.digest(request.cookies[cookie(origin, COOKIE)])
                )
            )
        response = RedirectResponse("/", 303)
        response.delete_cookie(
            cookie(origin, COOKIE), secure=origin.startswith("https://"), httponly=True
        )
        return response

    return require

"""Delegated HTTP credentials. Workspace sign-in and provider grants are independent."""

import asyncio
import secrets
import time
from dataclasses import dataclass
from functools import partial
from urllib.parse import urlencode, urlsplit

import database as db
import httpx
from auth import challenge
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from providers import BUILTINS, GROK_PROXY
from pydantic import Field, SecretStr
from settings import Environment, Name, Provider, Strict
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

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
    ValueError,
    TypeError,
    KeyError,
    OverflowError,
    httpx.HTTPError,
    InvalidToken,
    SQLAlchemyError,
)


class Clients(Environment):
    gemini_oauth_client_id: str = ""
    gemini_oauth_client_secret: SecretStr = SecretStr("")

    @property
    def google_enabled(self):
        return bool(
            self.gemini_oauth_client_id
            and self.gemini_oauth_client_secret.get_secret_value()
        )

    def fields(self, kind):
        if kind == "xai":
            return {"client_id": XAI_CLIENT}
        if kind != "gemini" or not self.google_enabled:
            raise ValueError
        return {
            "client_id": self.gemini_oauth_client_id,
            "client_secret": self.gemini_oauth_client_secret.get_secret_value(),
        }


class GoogleProject(Strict):
    project: str = Field(pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")


class Authorization(Strict):
    url: str


def destination(kind):
    if kind not in TOKEN and kind != "openrouter":
        raise ValueError
    item = next(p for p in BUILTINS if p.id == kind)
    return item, GROK_PROXY if kind == "xai" else item.url


def post(url, data, transport=None):
    with httpx.Client(
        timeout=8, trust_env=False, transport=transport, follow_redirects=False
    ) as client:
        response = client.post(url, data=data)
        result = response.json()
        if not isinstance(result, dict):
            raise TypeError
        if response.status_code == 400 and result.get("error") in (
            "authorization_pending",
            "slow_down",
        ):
            return {"error": result["error"]}
        response.raise_for_status()
        return result


def clean(value):
    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or not value.isprintable()
        or " " in value
    ):
        raise ValueError
    return value


def tokens(data, kind, project, previous=None):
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


def locked(session, owner):
    return session.exec(
        select(db.Workspace).where(db.Workspace.id == owner).with_for_update()
    ).one()


def credential(engine, row, name):
    kind = row.config["providers"][name].get("oauth")
    if kind:
        return partial(oauth_headers, engine, row.id, row.revision, name, kind)
    return db.read_key(row, name)


def oauth_headers(engine, owner, revision, name, kind, transport=None):
    # Serialize rotating refresh tokens across processes. A stale router must
    # never send a replacement account's token to an old connection.
    try:
        url = destination(kind)[1]
        with Session(engine) as session, session.begin():
            row = locked(session, owner)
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
            # OpenRouter exchanges the code for a user-controlled API key,
            # with no refresh grant. Reauthorization replaces it explicitly.
            if kind != "openrouter" and key["until"] <= time.time() + 60:
                data = post(
                    TOKEN[kind],
                    {
                        **Clients().fields(kind),
                        "grant_type": "refresh_token",
                        "refresh_token": key["refresh"],
                    },
                    transport,
                )
                key = tokens(data, kind, key["project"], key["refresh"])
                row.credentials = {
                    **row.credentials,
                    name: db.seal(owner, name, url, key),
                }
            headers = {
                "Accept-Encoding": "identity",
                "Authorization": "Bearer " + clean(key["access"]),
            }
            if kind == "gemini":
                headers["X-Goog-User-Project"] = GoogleProject(
                    project=key["project"]
                ).project
            elif kind == "xai":
                headers["X-Grok-Client-Version"] = "0.2.16"
            return headers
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


def validate(row, name, kind):
    old = row.config["providers"].get(name)
    if (
        name == "codex"
        or name in row.config["accounts"]
        or (old and old.get("oauth") != kind)
    ):
        raise HTTPException(409, "Connection name already in use")


def save(engine, user, attempt, kind, data):
    key = (
        {"kind": kind, "access": clean(data["key"])}
        if kind == "openrouter"
        else tokens(data, kind, attempt.project)
    )
    url = destination(kind)[1]
    with Session(engine) as session, session.begin():
        row = locked(session, user["owner"])
        if (
            row.revision != attempt.revision
            or row.identity != user["identity"]
            or not row.registered_at
        ):
            raise ValueError
        validate(row, attempt.name, kind)
        db.clear_quota(session, row.id, attempt.name)
        providers = dict(row.config["providers"])
        providers[attempt.name] = Provider(base_url=url, oauth=kind).model_dump()
        row.config = {**row.config, "providers": providers}
        row.credentials = {
            **row.credentials,
            attempt.name: db.seal(row.id, attempt.name, url, key),
        }
        db.configuration(row)
        row.revision += 1


def exchange_openrouter(code, verifier, transport):
    with httpx.Client(
        timeout=8, trust_env=False, transport=transport, follow_redirects=False
    ) as client:
        response = client.post(
            destination("openrouter")[1] + "/auth/keys",
            json={
                "code": code,
                "code_verifier": verifier,
                "code_challenge_method": "S256",
            },
        )
        response.raise_for_status()
        return response.json()


def routes(api, session, engine, entries, clients, transport):
    from subscriptions import Challenge, Progress

    # One short-lived authorization per provider per workspace, bound to
    # the initiating browser. Restarting only discards incomplete attempts.
    pending = {}

    def revision(owner, name, kind):
        with Session(engine) as s:
            row = s.get(db.Workspace, owner)
            validate(row, name, kind)
            return row.revision

    async def begin(user, name, kind, secret, ttl, **kwargs):
        owner = user["owner"]
        current = await asyncio.to_thread(revision, owner, name, kind)
        flow = Attempt(name, user["csrf"], current, secret, **kwargs)
        state = secrets.token_urlsafe(32)
        key = (owner, kind)
        pending[key] = (state, flow)

        def expire():
            if pending.get(key, (None,))[0] == state:
                pending.pop(key)

        asyncio.get_running_loop().call_later(ttl, expire)
        return state

    def find(user, kind, state):
        key = (user["owner"], kind)
        current, flow = pending.get(key, (None, None))
        if not flow or current != state or flow.csrf != user["csrf"]:
            raise HTTPException(404, "Authorization expired. Start again.")
        return key, flow

    @api.post(
        "/api/workspace/openrouter/{name}/login",
        response_model=Authorization,
        operation_id="startOpenRouter",
    )
    async def openrouter(name: Name, user=session):
        if "openrouter" not in entries:
            raise HTTPException(403, "OpenRouter authorization unavailable")
        verifier = secrets.token_urlsafe(48)
        state = await begin(user, name, "openrouter", verifier, 600)
        params = {
            "callback_url": user["origin"] + OPENROUTER_CALLBACK,
            "state": state,
            "code_challenge_method": "S256",
            "code_challenge": challenge(verifier),
            "key_label": "AI Router",
        }
        return JSONResponse(
            {"url": "https://openrouter.ai/auth?" + urlencode(params)}, headers=PRIVATE
        )

    @api.get(OPENROUTER_CALLBACK, include_in_schema=False)
    async def openrouter_callback(request: Request, user=session):
        query = request.query_params
        failure = RedirectResponse(
            "/providers/connections?oauth=openrouter_failed", 303, headers=PRIVATE
        )
        # OpenRouter omits state on denial. Never consume another pending grant.
        if not query.get("state"):
            return failure
        key, flow = find(user, "openrouter", query.get("state"))
        pending.pop(key)
        try:
            data = await asyncio.to_thread(
                exchange_openrouter, clean(query.get("code")), flow.secret, transport
            )
            await asyncio.to_thread(save, engine, user, flow, "openrouter", data)
        except ERRORS:
            return failure
        return RedirectResponse("/models", 303, headers=PRIVATE)

    @api.post(
        "/api/workspace/gemini/{name}/login",
        response_model=Authorization,
        operation_id="startGemini",
    )
    async def google(name: Name, body: GoogleProject, user=session):
        if "gemini" not in entries or not clients.google_enabled:
            raise HTTPException(403, "Google authorization unavailable")
        verifier = secrets.token_urlsafe(48)
        state = await begin(user, name, "gemini", verifier, 600, project=body.project)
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
    async def callback(request: Request, user=session):
        query = request.query_params
        key, flow = find(user, "gemini", query.get("state"))
        pending.pop(key)
        try:
            data = await asyncio.to_thread(
                post,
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
            await asyncio.to_thread(save, engine, user, flow, "gemini", data)
        except ERRORS:
            return RedirectResponse(
                "/providers/connections?oauth=failed", 303, headers=PRIVATE
            )
        return RedirectResponse("/models", 303, headers=PRIVATE)

    @api.post(
        "/api/workspace/xai/{name}/login",
        response_model=Challenge,
        operation_id="startGrok",
    )
    async def grok(name: Name, user=session):
        if "xai" not in entries:
            raise HTTPException(403, "Grok authorization unavailable")
        try:
            data = await asyncio.to_thread(
                post,
                XAI_DEVICE,
                {
                    "client_id": XAI_CLIENT,
                    "scope": "openid profile email offline_access grok-cli:access api:access",
                },
                transport,
            )
            url = clean(data["verification_uri"])
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or parsed.netloc
                not in ("auth.x.ai", "accounts.x.ai", "x.ai", "grok.com")
                or "\\" in url
            ):
                raise ValueError
            code = clean(data["user_code"])
            interval = max(1, int(data.get("interval", 5)))
            ttl = min(900, int(data["expires_in"]))
            if ttl <= 0 or len(code) > 64:
                raise ValueError
            state = await begin(
                user,
                name,
                "xai",
                clean(data["device_code"]),
                ttl,
                interval=interval,
                after=time.monotonic() + interval,
            )
            return JSONResponse(
                {"attempt": state, "code": code, "verification_url": url},
                headers=PRIVATE,
            )
        except ERRORS:
            raise HTTPException(502, "Could not start Grok authorization") from None

    @api.delete("/api/workspace/xai/device/{attempt}", operation_id="cancelGrok")
    async def cancel(attempt: str, user=session):
        key, _ = find(user, "xai", attempt)
        pending.pop(key)
        return {"cancelled": True}

    @api.post(
        "/api/workspace/xai/device/{attempt}",
        operation_id="checkGrok",
        response_model=Progress,
    )
    async def check(attempt: str, user=session):
        key, flow = find(user, "xai", attempt)
        if flow.polling or time.monotonic() < flow.after:
            return Progress(status="waiting")
        flow.polling = True
        try:
            data = await asyncio.to_thread(
                post,
                TOKEN["xai"],
                {
                    "client_id": XAI_CLIENT,
                    "device_code": flow.secret,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
                transport,
            )
            find(user, "xai", attempt)
            if data.get("error") in ("slow_down", "authorization_pending"):
                if data["error"] == "slow_down":
                    flow.interval += 5
                return Progress(status="waiting")
            pending.pop(key)
            await asyncio.to_thread(save, engine, user, flow, "xai", data)
            return Progress(status="connected")
        except ERRORS:
            if pending.get(key, (None,))[0] == attempt:
                pending.pop(key)
            raise HTTPException(
                400, "Grok authorization failed. Start again."
            ) from None
        finally:
            flow.polling = False
            flow.after = time.monotonic() + flow.interval

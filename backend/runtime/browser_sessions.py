"""One rotating browser cookie, independent lifetimes for verified OIDC sign-ins."""

import hmac
import secrets
import time

import database as db
from fastapi import HTTPException, Request, Response
from pydantic import Field, field_validator
from settings import Strict
from sqlmodel.ext.asyncio.session import AsyncSession

COOKIE = "__Host-router-session"
FLOW = "__Host-router-flow"


def cookie(origin: str, name: str):
    if origin.startswith("https://"):
        return name
    return name.replace("__Host-router-", "router-http-")


def session_key(request: Request, origin: str):
    return db.digest(request.cookies.get(cookie(origin, COOKIE), ""))


class SignedInAccount(Strict):
    id: str
    label: str | None
    name: str | None
    email: str | None
    expires: int


class BrowserAccounts(Strict):
    accounts: list[SignedInAccount]
    active_account: str | None
    csrf_token: str


class AccountSelection(Strict):
    account_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class AccountLogin(Strict):
    create_account: bool = False


class AccountLabel(Strict):
    label: str = Field(max_length=50)

    @field_validator("label")
    @classmethod
    def clean(cls, value: str):
        if not value.isprintable():
            raise ValueError("Enter a single-line label")
        return value.strip()


def available(row: db.Browser):
    now = int(time.time())
    return {
        key: profile
        for key, profile in row.data.get("accounts", {}).items()
        if profile["expires"] > now
    }


def choices(row: db.Browser):
    # Handles are local to one browser. Neither the OIDC subject nor the
    # persistent database identity is an account selector.
    profiles = available(row)
    active = row.data["active"]
    return BrowserAccounts(
        accounts=[
            SignedInAccount(
                id=key,
                label=profile.get("label"),
                name=profile.get("name"),
                email=profile.get("email"),
                expires=profile["expires"],
            )
            for key, profile in profiles.items()
        ],
        active_account=active if active in profiles else None,
        csrf_token=row.data["csrf"],
    )


async def load(
    s: AsyncSession,
    request: Request,
    origin: str,
    binding: str,
    policy: str,
    *,
    lock=False,
):
    row = await s.get(db.Browser, session_key(request, origin), with_for_update=lock)
    if (
        not row
        or row.expires <= time.time()
        or row.data.get("policy") not in (binding, policy)
        or row.data.get("origin") != origin
        or not row.data.get("csrf")
        or not available(row)
    ):
        raise HTTPException(401, "Sign in required")
    tokens = request.headers.getlist("x-csrf-token")
    matches = len(tokens) == 1 and hmac.compare_digest(
        tokens[0].encode(), row.data["csrf"].encode()
    )
    if request.method != "GET":
        if request.headers.getlist("origin") != [origin] or not matches:
            raise HTTPException(403, "CSRF check failed")
    elif tokens and not matches:
        # Polling from a previously opened tab cannot read a different
        # account's summary after another tab switches the shared cookie.
        raise HTTPException(401, "Sign-in changed")
    if row.data["policy"] == policy:
        row.data = {**row.data, "policy": binding}
    return row


async def replace(
    s: AsyncSession,
    response: Response,
    origin: str,
    binding: str,
    previous: db.Browser | None,
    profiles: dict,
    active: str | None,
):
    """Called under the old session's row lock. Never renew another sign-in."""
    if previous is not None:
        await s.delete(previous)
    secure = origin.startswith("https://")
    response.headers["Cache-Control"] = "no-store"
    if not profiles:
        response.delete_cookie(cookie(origin, COOKIE), secure=secure, httponly=True)
        return
    expires = max(p["expires"] for p in profiles.values())
    sid = secrets.token_urlsafe(32)
    s.add(
        db.Browser(
            digest=db.digest(sid),
            expires=expires,
            data={
                "accounts": profiles,
                "active": active,
                "origin": origin,
                "policy": binding,
                "csrf": secrets.token_urlsafe(32),
            },
        )
    )
    response.set_cookie(
        cookie(origin, COOKIE),
        sid,
        max_age=max(0, expires - int(time.time())),
        secure=secure,
        httponly=True,
        samesite="lax",
    )

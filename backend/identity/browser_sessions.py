"""One rotating browser cookie for one verified browser sign-in."""

import hmac
import secrets
import time
from typing import NotRequired, TypedDict

from fastapi import HTTPException, Request, Response
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

COOKIE = "__Host-router-session"
FLOW = "__Host-router-flow"


def cookie(origin: str, name: str) -> str:
    if origin.startswith("https://"):
        return name
    return name.replace("__Host-router-", "router-http-")


def session_key(request: Request, origin: str) -> str:
    return db.digest(request.cookies.get(cookie(origin, COOKIE), ""))


class Profile(TypedDict):
    clerk_session: NotRequired[str]
    avatar_url: NotRequired[str]
    identity: str
    name: str | None
    email: str | None


async def load(
    s: AsyncSession,
    request: Request,
    origin: str,
    binding: str,
    *,
    lock: bool = False,
) -> db.Browser:
    row = await s.get(db.Browser, session_key(request, origin), with_for_update=lock)
    if (
        not row
        or row.expires <= time.time()
        or row.data.get("policy") != binding
        or row.data.get("origin") != origin
        or not row.data.get("csrf")
        or not row.data.get("account")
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
        # person's data after another tab signs in again.
        raise HTTPException(401, "Sign-in changed")
    return row


async def replace(
    s: AsyncSession,
    response: Response,
    origin: str,
    binding: str,
    previous: db.Browser | None,
    profile: Profile | None,
    expires: int = 0,
) -> None:
    """Called under the old session's row lock."""
    if previous is not None:
        await s.delete(previous)
    secure = origin.startswith("https://")
    response.headers["Cache-Control"] = "no-store"
    if profile is None:
        response.delete_cookie(cookie(origin, COOKIE), secure=secure, httponly=True)
        return
    sid = secrets.token_urlsafe(32)
    s.add(
        db.Browser(
            digest=db.digest(sid),
            expires=expires,
            data={
                "account": profile,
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

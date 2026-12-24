"""One rotating browser cookie, independent lifetimes for verified OIDC sign-ins."""

import hmac
import secrets
import time
from typing import NotRequired, TypedDict

from config.settings import Strict
from fastapi import HTTPException, Request, Response
from pydantic import Field, field_validator
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import col, select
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
    def clean(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("Enter a single-line label")
        return value.strip()


class Profile(TypedDict):
    identity: str
    expires: int
    label: NotRequired[str | None]
    name: NotRequired[str | None]
    email: NotRequired[str | None]


def available(row: db.Browser) -> dict[str, Profile]:
    now = int(time.time())
    return {
        key: profile
        for key, profile in row.data.get("accounts", {}).items()
        if profile["expires"] > now
    }


class SignIns:
    """Resolve display names only when rendering the account list."""

    def __init__(self, row: db.Browser) -> None:
        self.profiles = available(row)
        active = row.data["active"]
        self.active = active if active in self.profiles else None
        self.csrf = row.data["csrf"]

    async def choices(self, s: AsyncSession) -> BrowserAccounts:
        identities = [p["identity"] for p in self.profiles.values()]
        query = select(db.AccountProfile.identity, db.AccountProfile.label).where(
            col(db.AccountProfile.identity).in_(identities)
        )
        labels = dict((await s.exec(query)).all())
        # Only browser-local handles leave the server. Legacy labels stay local
        # to their original sign-in until a name is explicitly saved or reset.
        return BrowserAccounts(
            accounts=[
                SignedInAccount(
                    id=key,
                    label=labels.get(profile["identity"], profile.get("label")),
                    name=profile.get("name"),
                    email=profile.get("email"),
                    expires=profile["expires"],
                )
                for key, profile in self.profiles.items()
            ],
            active_account=self.active,
            csrf_token=self.csrf,
        )


async def save_label(s: AsyncSession, identity: str, label: str) -> None:
    stmt = insert(db.AccountProfile).values(identity=identity, label=label or None)
    await s.exec(
        stmt.on_conflict_do_update(
            index_elements=[db.AccountProfile.identity],
            set_={"label": stmt.excluded.label},
        )
    )


async def load(
    s: AsyncSession,
    request: Request,
    origin: str,
    binding: str,
    policy: str,
    *,
    lock: bool = False,
) -> db.Browser:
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
    profiles: dict[str, Profile],
    active: str | None,
) -> None:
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

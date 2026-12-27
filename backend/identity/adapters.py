"""Server-selected login providers. Browser input never chooses an adapter."""

import asyncio
import base64
import re
import time
from typing import Any

import httpx
from concurrency.async_work import compute
from fastapi import HTTPException
from identity.oidc import HostedOIDC, blocked, verified_claims
from storage import database as db


class Zitadel(HostedOIDC):
    # ZITADEL supports prompt=create even when its discovery omits prompts.
    default_prompts = ("login", "create")

    def userinfo_url(self, doc: dict[str, Any]) -> str:
        return (
            super().userinfo_url(doc)
            or self.config.issuer.rstrip("/") + "/oidc/v1/userinfo"
        )


def clerk_issuer(key: str) -> str:
    if not re.fullmatch(r"pk_(test|live)_[A-Za-z0-9_-]+={0,2}", key):
        raise ValueError("Invalid Clerk publishable key")
    domain = base64.urlsafe_b64decode(key.split("_", 2)[2] + "===").decode("ascii")
    if not re.fullmatch(r"[a-z0-9-]+(?:[.][a-z0-9-]+)+[$]", domain):
        raise ValueError("Invalid Clerk domain")
    return "https://" + domain[:-1]


def _verified_session(
    token: str, keys: dict[str, Any], issuer: str, origin: str
) -> tuple[str, str]:
    claims = verified_claims(
        token,
        keys,
        algorithms=["RS256"],
        issuer=issuer,
        required=["exp", "iat", "nbf", "iss", "azp", "sub", "sid"],
    )
    if (
        claims["azp"] != origin
        or claims.get("sts", "active") != "active"
        or "act" in claims
        or not re.fullmatch("user_[a-zA-Z0-9]+", claims["sub"])
        or not re.fullmatch("sess_[a-zA-Z0-9]+", claims["sid"])
    ):
        raise ValueError
    return claims["sub"], claims["sid"]


class Clerk(HostedOIDC):
    async def _backend(self, path: str, *, revoke: bool = False) -> dict[str, Any]:
        return await self._json(
            "POST" if revoke else "GET",
            "https://api.clerk.com/v1/" + path,
            headers={
                "Authorization": "Bearer " + self.config.secret.get_secret_value()
            },
        )

    async def revoke(self, sid: str) -> None:
        await self._backend(f"sessions/{sid}/revoke", revoke=True)

    async def session(self, token: str, origin: str) -> dict[str, Any]:
        keys = await self._json("GET", self.config.issuer + "/.well-known/jwks.json")
        user_id, sid = await compute(
            _verified_session, token, keys, self.config.issuer, origin
        )
        result = await self._active_user(sid, db.identity(self.config.issuer, user_id))
        if result is None:
            raise ValueError
        user, expires = result
        primary = user.get("primary_email_address_id")
        email = next(
            (
                entry["email_address"]
                for entry in user["email_addresses"]
                if primary
                and entry["id"] == primary
                and (entry.get("verification") or {}).get("status") == "verified"
            ),
            None,
        )
        name = " ".join(
            part for part in (user.get("first_name"), user.get("last_name")) if part
        )
        return {
            "sub": user_id,
            "sid": sid,
            "exp": expires,
            "name": name or user.get("username"),
            "picture": user.get("image_url"),
            "email": email,
            "email_verified": bool(email),
        }

    async def _active_user(
        self, sid: str, identity: str
    ) -> tuple[dict[str, Any], int] | None:
        try:
            session = await self._backend("sessions/" + sid)
            user_id = session["user_id"]
            if (
                session["id"] != sid
                or session["status"] != "active"
                or not re.fullmatch("user_[a-zA-Z0-9]+", user_id)
                or db.identity(self.config.issuer, user_id) != identity
            ):
                return None
            expires = int(session["expire_at"]) // 1000
            if expires <= time.time():
                return None
            user = await self._backend("users/" + user_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise
        if user["id"] != user_id or blocked(user):
            return None
        return user, expires

    async def active_session(self, row: db.Browser) -> bool:
        if not self.config.embedded_clerk:
            return await super().active_session(row)
        profile = row.data["account"]
        sid = profile.get("clerk_session")
        if not sid:
            return False
        return await self._active_user(sid, profile["identity"]) is not None

    def prompts(self, doc: dict[str, Any], register: bool) -> dict[str, str]:
        # Clerk's hosted sign-in offers sign-up according to its instance policy.
        # It supports prompt=login, but does not define max_age.
        return {"prompt": super().prompts(doc, register)["prompt"]}

    def userinfo_url(self, doc: dict[str, Any]) -> str:
        # Clerk documents this route separately from OpenID discovery.
        return (
            super().userinfo_url(doc)
            or self.config.issuer.rstrip("/") + "/oauth/userinfo"
        )

    def _verify_login(self, claims: dict[str, Any], started: int) -> None:
        # Clerk enforces the prompt. Require a newly issued, nonce-bound ID
        # token and check the authentication timestamp whenever it is present.
        if "auth_time" in claims:
            super()._verify_login(claims, started)
        elif claims["iat"] < started:
            raise ValueError


class BetterAuth(HostedOIDC):
    async def active_session(self, row: db.Browser) -> bool:
        socket = self.config.better_auth_session_socket
        if not socket:
            return await super().active_session(row)
        sid = row.data.get("provider_session")
        identity: str = row.data["account"]["identity"]
        if not sid:
            return False
        try:
            async with (
                asyncio.timeout(2),
                httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=socket, trust_env=False),
                    timeout=1.5,
                    trust_env=False,
                ) as client,
            ):
                response = await client.get(
                    "http://better-auth/session", headers={"X-Session-ID": sid}
                )
        except (TimeoutError, httpx.HTTPError):
            raise HTTPException(503, "Sign-in temporarily unavailable") from None
        if response.status_code == 401:
            return False
        if response.status_code != 200 or not response.text:
            raise HTTPException(503, "Sign-in temporarily unavailable")
        return db.identity(self.config.issuer, response.text) == identity

    # The OAuth Provider plugin sends profile and email to UserInfo for code
    # grants. Its issuer can include a base path such as /api/auth.
    def userinfo_url(self, doc: dict[str, Any]) -> str:
        url = super().userinfo_url(doc)
        if not url:
            raise ValueError("Better Auth UserInfo endpoint required")
        return url


ADAPTERS: dict[str, type[HostedOIDC]] = {
    "zitadel": Zitadel,
    "clerk": Clerk,
    "better-auth": BetterAuth,
}

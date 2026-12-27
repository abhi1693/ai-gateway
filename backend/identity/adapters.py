"""Server-selected login providers. Browser input never chooses an adapter."""

import base64
import re
from typing import Any

import jwt
from concurrency.async_work import compute
from identity.oidc import HostedOIDC, signing_key


class Zitadel(HostedOIDC):
    # ZITADEL supports prompt=create even when its discovery omits prompts.
    default_prompts = ("login", "create")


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
    algorithms = ["RS256"]
    claims = jwt.decode(
        token,
        signing_key(token, keys, algorithms),
        algorithms=algorithms,
        issuer=issuer,
        options={"require": ["exp", "iat", "nbf", "iss", "azp", "sub", "sid"]},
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
        session = await self._backend("sessions/" + sid)
        if (
            session["id"] != sid
            or session["user_id"] != user_id
            or session["status"] != "active"
        ):
            raise ValueError
        user = await self._backend("users/" + user_id)
        if user["id"] != user_id or user.get("banned") or user.get("locked"):
            raise ValueError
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
            "exp": int(session["expire_at"]) // 1000,
            "name": name or user.get("username"),
            "picture": user.get("image_url"),
            "email": email,
            "email_verified": bool(email),
        }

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

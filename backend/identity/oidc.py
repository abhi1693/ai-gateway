"""Authorization code and PKCE for the gateway's hosted identity providers."""

import asyncio
import base64
import hashlib
import hmac
import secrets
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote_plus, urlencode, urlsplit

import httpx
import jwt
from concurrency.async_work import TLS, compute, decode
from identity.browser_sessions import userinfo_credentials
from storage import database as db

if TYPE_CHECKING:
    from identity.auth import Login

ALGS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "EdDSA"]


def endpoint(url: str) -> str:
    if not isinstance(url, str) or not url.isascii() or not url.isprintable():
        raise ValueError
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.port == 0
        or parsed.netloc.endswith(":")
        or "?" in url
        or "#" in url
        or "\\" in url
        or " " in url
    ):
        raise ValueError
    # Validate browser destinations against the same URL limits as back-channel
    # requests, before adding our own authorization parameters.
    try:
        httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise ValueError("Invalid identity provider URL") from exc
    return url


def challenge(verifier: str) -> str:
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )


def verified_claims(
    token: str,
    keys: dict[str, Any],
    *,
    algorithms: list[str],
    issuer: str,
    required: list[str],
    audience: str | None = None,
) -> dict[str, Any]:
    # Only the key ID is needed before verification. The provider configuration
    # and the issuer's signing key constrain the accepted algorithms.
    kid = jwt.get_unverified_header(token).get("kid")
    matches = [
        k
        for k in keys["keys"]
        if k.get("use", "sig") == "sig"
        and (kid is None or kid == k.get("kid"))
        and k.get("kty") in ("RSA", "EC", "OKP")
    ]
    if len(matches) != 1:
        raise ValueError
    jwk = matches[0]
    if "alg" in jwk and jwk["alg"] not in algorithms:
        raise ValueError
    key = jwt.PyJWK.from_dict(jwk)
    return jwt.decode(
        token,
        key if "alg" in jwk else key.key,
        algorithms=algorithms,
        audience=audience,
        issuer=issuer,
        options={"verify_signature": True, "require": required},
    )


def user_claims(
    token: str, keys: dict[str, Any], config: "Login", nonce: str
) -> dict[str, Any]:
    claims = verified_claims(
        token,
        keys,
        algorithms=ALGS,
        audience=config.client_id,
        issuer=config.issuer,
        required=["iss", "aud", "sub", "iat", "exp", "nonce"],
    )
    aud = claims["aud"]
    if (
        not isinstance(claims["sub"], str)
        or not claims["sub"].strip()
        or not hmac.compare_digest(claims["nonce"], nonce)
        or claims.get("azp", config.client_id) != config.client_id
        or (isinstance(aud, list) and len(aud) > 1 and "azp" not in claims)
        or type(claims["iat"]) is not int
        or type(claims["exp"]) is not int
    ):
        raise ValueError
    return claims


def _client_method(config: "Login", methods: list[str] | None) -> str:
    # An operator providing a secret must never get a public-client exchange.
    allowed = (
        ("client_secret_basic", "client_secret_post") if config.secret else ("none",)
    )
    for method in allowed:
        if methods is None or method in methods:
            return method
    raise ValueError("Incompatible OIDC client authentication")


def blocked(user: dict[str, Any]) -> bool:
    return any(user.get(key) for key in ("banned", "locked", "deleted", "disabled"))


class HostedOIDC:
    """One configured issuer for sign-in and ongoing UserInfo checks."""

    default_prompts: tuple[str, ...] = ("login",)

    def __init__(
        self, config: "Login", transport: httpx.AsyncBaseTransport | None
    ) -> None:
        self.config = config
        self.transport = transport

    async def _json(
        self,
        method: Literal["GET", "POST"],
        url: str,
        *,
        headers: dict[str, str] | None = None,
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
            client.stream(
                method, endpoint(url), data=data, auth=auth, headers=headers
            ) as response,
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

    async def _discover(self) -> tuple[dict[str, Any], str]:
        issuer = self.config.issuer
        doc = await self._json(
            "GET", issuer.rstrip("/") + "/.well-known/openid-configuration"
        )
        for field in (
            "prompt_values_supported",
            "code_challenge_methods_supported",
            "token_endpoint_auth_methods_supported",
        ):
            if field in doc and (
                not isinstance(doc[field], list)
                or not all(isinstance(v, str) for v in doc[field])
            ):
                raise ValueError
        if doc["issuer"] != issuer or "S256" not in doc.get(
            "code_challenge_methods_supported", ["S256"]
        ):
            raise ValueError
        # These providers serve all browser and back-channel endpoints under
        # the configured issuer. Never send a secret to a discovered third party.
        keys = ["authorization_endpoint", "token_endpoint", "jwks_uri"]
        if info := self.userinfo_url(doc):
            doc["userinfo_endpoint"] = info
        if "userinfo_endpoint" in doc:
            keys.append("userinfo_endpoint")
        for key in keys:
            parsed = urlsplit(endpoint(doc[key]))
            if parsed.netloc != urlsplit(issuer).netloc:
                raise ValueError
        return doc, _client_method(
            self.config, doc.get("token_endpoint_auth_methods_supported")
        )

    def prompts(self, doc: dict[str, Any], register: bool) -> dict[str, str]:
        supported = doc.get("prompt_values_supported", self.default_prompts)
        create = register and "create" in supported
        return {"prompt": "create" if create else "login", "max_age": "0"}

    def userinfo_url(self, doc: dict[str, Any]) -> str | None:
        return doc.get("userinfo_endpoint")

    async def authorize(
        self, redirect_uri: str, state: str, *, register: bool
    ) -> tuple[str, dict[str, str]]:
        doc, method = await self._discover()
        nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        params = urlencode(
            {
                **self.prompts(doc, register),
                "client_id": self.config.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(self.config.scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge(verifier),
                "code_challenge_method": "S256",
            }
        )
        return f"{doc['authorization_endpoint']}?{params}", {
            "nonce": nonce,
            "verifier": verifier,
            "method": method,
            "token_endpoint": doc["token_endpoint"],
        }

    def _verify_login(self, claims: dict[str, Any], started: int) -> None:
        # A new token's iat alone says nothing about the age of the login.
        authenticated = claims.get("auth_time")
        if (
            type(authenticated) is not int
            or not started <= authenticated <= claims["iat"]
        ):
            raise ValueError

    async def exchange(
        self, redirect_uri: str, code: str, proof: dict[str, str], started: int
    ) -> tuple[dict[str, Any], tuple[str, str]]:
        doc, method = await self._discover()
        if (
            method != proof["method"]
            or doc["token_endpoint"] != proof["token_endpoint"]
        ):
            raise ValueError
        cfg = self.config
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": proof["verifier"],
            "redirect_uri": redirect_uri,
        }
        auth = None
        secret = cfg.secret.get_secret_value()
        if method == "client_secret_basic":
            auth = httpx.BasicAuth(quote_plus(cfg.client_id), quote_plus(secret))
        else:
            data["client_id"] = cfg.client_id
            if method == "client_secret_post":
                data["client_secret"] = secret
        tokens = await self._json("POST", doc["token_endpoint"], data=data, auth=auth)
        claims = await compute(
            user_claims,
            tokens["id_token"],
            await self._json("GET", doc["jwks_uri"]),
            cfg,
            proof["nonce"],
        )
        self._verify_login(claims, started)
        url = doc["userinfo_endpoint"]
        await self._profile(url, tokens, claims)
        return claims, (url, tokens["access_token"])

    async def active_session(self, row: db.Browser) -> bool:
        credentials = userinfo_credentials(row)
        if not credentials:
            return False
        url, token = credentials
        try:
            info = await self._json(
                "GET",
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Cache-Control": "no-cache",
                },
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403):
                return False
            raise
        subject = info["sub"]
        return (
            isinstance(subject, str)
            and db.identity(self.config.issuer, subject)
            == row.data["account"]["identity"]
            and not blocked(info)
        )

    async def _profile(
        self, url: str, tokens: dict[str, Any], claims: dict[str, Any]
    ) -> None:
        token = tokens["access_token"]
        if (
            not isinstance(token, str)
            or not token
            or tokens["token_type"].lower() != "bearer"
        ):
            raise ValueError
        info = await self._json(
            "GET", url, headers={"Authorization": f"Bearer {token}"}
        )
        if info["sub"] != claims["sub"] or blocked(info):
            raise ValueError
        # Only take profile attributes. Never mix an address from one
        # assertion with a verification flag from the other.
        if "email" in info:
            claims["email"] = info["email"]
            claims["email_verified"] = info.get("email_verified") is True
        for field in ("name", "preferred_username", "picture"):
            if field in info:
                claims[field] = info[field]

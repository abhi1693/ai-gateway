"""Prepare workspace provider credentials and probe catalogs without inference."""

from collections.abc import Awaitable, Callable
from time import monotonic
from typing import TYPE_CHECKING, Literal

import httpx
from concurrency.async_work import compute
from config.settings import CircuitBreaker, FeatureFlags, Name, Provider, Strict
from fastapi import HTTPException
from identity import provider_oauth
from providers import ProviderChoice
from providers.base import Definition
from providers.endpoints import validate_destination
from providers.transport import ERRORS, CatalogError
from pydantic import Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

import catalog as discovery

if TYPE_CHECKING:
    from inference.pool import Account, Pool


type Credential = str | Callable[[], Awaitable[dict[str, str]]]


class ProviderCredentials(Strict):
    base_url: str | None = Field(
        default=None,
        min_length=1,
        max_length=2048,
        description=(
            "Local providers accept a custom URL or their configured default. "
            "Omit this field for other providers. A different URL is rejected."
        ),
    )
    provider_id: Name
    concurrency: int = Field(default=8, ge=1, le=256)
    method: Literal["api_key", "keyless"]
    api_key: SecretStr | None = None


class ProviderInput(ProviderCredentials):
    circuit_breaker: CircuitBreaker | None = None
    projects: list[Name] | None = None
    revision: int | None = None
    defaults: FeatureFlags | None = None
    video_generation: bool | None = None


class ConnectionTest(Strict):
    account: Name | None = None
    settings: ProviderCredentials | None = None


class ConnectionReport(Strict):
    models: int
    duration_ms: int


class WorkspaceConnections:
    def __init__(
        self,
        engine: AsyncEngine,
        entries: dict[str, Definition],
        choices: list[ProviderChoice],
        pools: "dict[str, Pool] | None",
    ) -> None:
        self.engine = engine
        self.entries = entries
        self.choices = {choice.id: choice for choice in choices}
        self.pools = pools if pools is not None else {}

    @staticmethod
    def api_key(body: ProviderCredentials, url: str, creating: bool) -> str | None:
        key = body.api_key.get_secret_value() if body.api_key is not None else None
        if body.method == "keyless":
            if key:
                raise HTTPException(400, "This connection does not accept a key")
            key = ""
        elif key == "" or (creating and key is None):
            raise HTTPException(400, "An API key is required")
        if key and (not key.isascii() or not key.isprintable() or " " in key):
            raise HTTPException(422, "Enter a valid API key without spaces.")
        if body.method == "api_key" and not url.startswith("https://"):
            raise HTTPException(422, "API keys require HTTPS.")
        return key

    async def prepare(
        self, body: ProviderCredentials, *, creating: bool
    ) -> tuple[Provider, str | None]:
        selected = self.choices.get(body.provider_id)
        if not selected or body.method not in selected.methods:
            raise HTTPException(403, "Provider or authentication method unavailable")
        item = self.entries[body.provider_id]
        url = body.base_url if body.base_url is not None else selected.base_url
        if not url:
            raise HTTPException(422, "Enter the API base URL.")
        url = url.rstrip("/")
        if not selected.local and url != item.url.rstrip("/"):
            raise HTTPException(422, "The API base URL is fixed for this provider.")
        key = self.api_key(body, url, creating)
        try:
            if selected.local and url != selected.base_url:
                await validate_destination(url)
            provider = Provider(
                provider_id=item.id,
                base_url=url,
                allow_private_http=body.method == "keyless"
                and url.startswith("http://"),
                concurrency=body.concurrency,
                token_field=item.token_field,
            )
        except (ValueError, httpx.InvalidURL, OSError):
            raise HTTPException(
                422,
                "Use a public HTTPS or approved private URL without credentials, queries or fragments. "
                "For a private server, check that its host and port are approved in "
                "PROVIDER_PRIVATE_HOSTS. Restart Compose Watch after changing .env.",
            ) from None
        return provider, key

    async def _draft(
        self, row: db.Workspace, name: str | None, settings: ProviderCredentials
    ) -> tuple[Provider, str | None]:
        existing = row.config["providers"].get(name)
        if name and (
            not existing
            or existing.get("oauth")
            or existing["provider_id"] != settings.provider_id
        ):
            raise HTTPException(409, "Provider account changed. Reload before testing.")
        provider, key = await self.prepare(settings, creating=name is None)
        if key is None:
            # A masked key never travels through the form or to a replacement host.
            if (
                name is None
                or not existing
                or existing["base_url"] != provider.base_url
                or name not in row.credentials
            ):
                raise HTTPException(422, "Enter a new API key for this URL.")
            saved_key = await compute(db.read_key, row, name)
            if isinstance(saved_key, dict):
                raise HTTPException(
                    409, "Provider account changed. Reload before testing."
                )
            key = saved_key
        return provider, key

    async def resolve(
        self, row: db.Workspace, name: str | None, settings: ProviderCredentials | None
    ) -> tuple[Provider, Credential | None] | None:
        """Return HTTP settings and credentials, or None for a subscription."""
        existing = row.config["providers"].get(name)
        subscription = name in row.config["accounts"]
        if name and not (existing or subscription):
            raise HTTPException(404, "Provider account not found.")
        if settings:
            return await self._draft(row, name, settings)
        if name is not None and existing:
            provider = Provider.model_validate(existing)
            key = await compute(provider_oauth.credential, self.engine, row, name)
            return provider, key
        if subscription:
            return None
        raise HTTPException(422, "Provide connection settings or a saved account.")

    def account(self, owner: str, name: str) -> "Account":
        pool = self.pools.get(owner)
        account = (
            next((a for a in pool.accounts if a.name == name), None) if pool else None
        )
        if not account:
            raise HTTPException(
                503, "This account is unavailable. Reconnect it and try again."
            )
        return account

    async def test(self, owner: str, body: ConnectionTest) -> ConnectionReport:
        async with AsyncSession(self.engine) as session:
            row = await db.require_workspace(session, owner)
        connection = await self.resolve(row, body.account, body.settings)
        start = monotonic()
        try:
            if connection is None:
                assert body.account is not None
                models = await discovery.codex_models(
                    self.account(row.id, body.account)
                )
            else:
                provider, key = connection
                credentials = discovery.connection(provider, key or None)
                models = await discovery.http_models(provider, credentials=credentials)
        except CatalogError as exc:
            raise HTTPException(422, str(exc)) from None
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 403):
                hint = "Check the credentials and model listing permissions."
            elif status == 429:
                hint = "Rate limit reached. Try again later."
            else:
                hint = "Check the API base URL and model listing endpoint."
            raise HTTPException(
                502, f"Provider returned HTTP {status}. {hint}"
            ) from None
        except (TimeoutError, httpx.TimeoutException):
            raise HTTPException(
                504, "The provider timed out. Check connectivity and try again."
            ) from None
        except ERRORS:
            raise HTTPException(
                502,
                "Could not read the model catalog. Check the endpoint, credentials and network access.",
            ) from None
        return ConnectionReport(
            models=sum(1 for _ in discovery.visible_names(models)),
            duration_ms=round((monotonic() - start) * 1000),
        )

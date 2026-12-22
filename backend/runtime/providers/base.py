"""Default behavior for OpenAI-compatible catalogs and custom endpoints."""

from dataclasses import dataclass
from typing import ClassVar, Literal

from async_work import compute, decode
from models import Model
from models.capabilities import Capabilities, reasoning_levels
from pydantic import Field
from settings import FEATURE_DEFAULTS, Strict

from .profile import Profile
from .transport import bounded, collect_pages

Method = Literal["oauth", "api_key", "keyless"]


class ProviderChoice(Strict):
    base_url: str | None = Field(
        description="Fixed API base URL for non-local providers, optional default for local providers."
    )
    id: str
    name: str
    methods: list[Method]
    icon: str = Field(description="Bundled provider icon key. Never a remote URL.")
    oauth_description: str | None = None
    profile: Profile | None = None
    local: bool = False


def model_id(value):
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or value.startswith("/")
        or not 1 <= len(value) <= 256
    ):
        raise ValueError
    return value


def image_facts(info, caps):
    path = caps.image or caps
    if "image" not in (path.outputs or ()):
        return
    info["output_image"] = True
    info["input_text"] = "text" in (path.inputs or ("text",))
    info["output_text"] = "text" in (caps.outputs or ())
    info["input_image"] = path.image_inputs
    info["image_profile"] = path.image_profile(
        FEATURE_DEFAULTS.model_dump()
    ).model_dump()


@dataclass(frozen=True)
class Definition:
    id: str
    name: str
    url: str
    oauth: Literal["subscription", "device", "google", "pkce"] | None = None
    token_field: str = "max_tokens"
    local: bool = False
    models_path: str = "/models"

    cursor_param: ClassVar[str] = "after"
    catalog_headers: ClassVar[dict[str, str] | None] = None
    oauth_url: ClassVar[str | None] = None
    requires_oauth_client: ClassVar[bool] = False
    model_type: ClassVar[type[Model]] = Model
    model_families: ClassVar[tuple[type[Model], ...]] = ()
    subscription_model: ClassVar[type[Model] | None] = None
    decision_only: ClassVar[bool] = False
    embeddings: ClassVar[bool] = True
    embedding_models_path: ClassVar[str | None] = None
    oauth_description: ClassVar[str | None] = None

    def connection_choice(self, *, oauth_clients, configured):
        methods = []
        if self.oauth and (not self.requires_oauth_client or self.id in oauth_clients):
            methods.append("oauth")
        if self.url.startswith("https://") or self.local:
            methods.append("api_key")
        if self.local or self.id.startswith("custom-"):
            methods.append("keyless")
        return ProviderChoice(
            id=self.id,
            name=self.name,
            icon="server" if self.id.startswith("custom-") else self.id,
            methods=methods,
            oauth_description=self.oauth_description if "oauth" in methods else None,
            local=self.local,
            base_url=None if self.local and not configured else self.url,
        )

    def model(self, name, *, provider=None):
        for family in self.model_families:
            if family.matches(name):
                return family(name)
        return self.model_type(name)

    def listing(self, name, channel):
        if channel == "subscription":
            return self.subscription_model(name) if self.subscription_model else None
        return self.model(name)

    def supports_operation(self, channel, model, operation, protocols):
        if operation == "embedding":
            return (
                channel != "subscription"
                and "embeddings" in protocols
                and self.embeddings
                and not self.decision_only
            )
        listing = self.listing(model, channel)
        return listing is not None and listing.supports_operation(operation, protocols)

    async def list_embeddings(self, client, provider, facts=None):
        async with client.stream(
            "GET", provider.base_url.rstrip("/") + self.embedding_models_path
        ) as response:
            await self.check_access(response)
            data = await decode(b"".join([part async for part in bounded(response)]))
        found = {}
        for row in data["data"]:
            if row.get("active") is False:
                continue
            name = model_id(row["id"])
            found[name] = "listed"
            if facts is not None:
                facts[name] = self.model_facts(row)
        return found

    async def list_models(self, client, provider, *, capabilities=None, facts=None):
        """List models through an authenticated client bound to this connection."""
        discovered = {}
        collect = capabilities is not None or facts is not None

        async def fetch(cursor):
            async with client.stream(
                "GET",
                provider.base_url.rstrip("/") + self.models_path,
                headers=self.catalog_headers,
                params={self.cursor_param: cursor} if cursor else {},
            ) as response:
                await self.check_access(response)
                data = await decode(
                    b"".join([part async for part in bounded(response)])
                )
            return await compute(
                self._index_page, data, provider, discovered if collect else None, facts
            )

        models = await collect_pages(fetch)
        await self.enrich_catalog(client, provider, models, discovered, facts)
        if capabilities is not None:
            capabilities.clear()
            capabilities.update(discovered)
        return models

    def _index_page(self, data, provider, discovered, facts):
        page = self.parse_page(data, provider, discovered, facts)
        rows = page["data"]
        models = {model_id(row["id"]): "listed" for row in rows}
        cursor = None
        if page.get("has_more"):
            cursor = (page.get("last_id") or rows[-1]["id"]) if rows else None
            if not cursor:
                raise ValueError
        return models, cursor

    def model_facts(self, row):
        return self.model(row.get("id", "")).model_facts(row)

    def capabilities(self, row, *, provider=None):
        return self.model(row.get("id", ""), provider=provider).capabilities(
            row, video_enabled=bool(provider and provider.video_generation)
        )

    def supports_chat(self, row):
        # Filter explicit non-chat capabilities. Model IDs remain provider-owned.
        return row.get("type") not in (
            "embedding",
            "transcription",
            "speech",
            "reranking",
            "realtime",
            "moderation",
            "extraction",
        )

    async def check_access(self, response):
        response.raise_for_status()

    async def enrich_catalog(self, client, provider, models, discovered, facts):
        """Optionally add metadata or models from dedicated provider endpoints."""

    def parse_page(self, data, provider, discovered, facts):
        """Filter one catalog page while retaining the provider's pagination cursor."""
        rows = data["data"]
        if not isinstance(rows, list):
            raise TypeError
        # The last provider row may be filtered out of the chat catalog.
        if rows and data.get("has_more") and not data.get("last_id"):
            data["last_id"] = rows[-1]["id"]
        supported = []
        for row in rows:
            if row.get("type") == "embedding" or (
                isinstance(row.get("id"), str)
                and row["id"].startswith("text-embedding-")
            ):
                if (
                    discovered is not None
                    and row.get("active") is not False
                    and self.embeddings
                    and not self.decision_only
                ):
                    name = model_id(row["id"])
                    discovered[name] = Capabilities(
                        protocol="embeddings", inputs=("text",), outputs=("embedding",)
                    )
                    if facts is not None:
                        facts[name] = self.model_facts(row)
                        supported.append({"id": name})
                continue
            if not self.supports_chat(row):
                continue
            name = model_id(row["id"])
            supported.append({"id": name})
            if discovered is None:
                continue
            caps = self.capabilities(row, provider=provider)
            discovered[name] = caps
            if facts is not None:
                info = facts[name] = self.model_facts(row)
                if (levels := reasoning_levels(row)) is not None:
                    info["reasoning_efforts"] = list(levels)
                image_facts(info, caps)
                if caps.video:
                    info["output_video"] = True
        return {**data, "data": supported}


class ListDefinition(Definition):
    """Some compatible endpoints also return an unwrapped list of models."""

    def parse_page(self, data, provider, discovered, facts):
        if isinstance(data, list):
            data = {"data": data}
        return super().parse_page(data, provider, discovered, facts)

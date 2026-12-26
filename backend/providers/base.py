"""Default behavior for OpenAI-compatible catalogs and custom endpoints."""

from collections.abc import Container
from dataclasses import dataclass, replace
from typing import Any, ClassVar, Literal, Protocol, override

import httpx
from concurrency.async_work import compute, decode
from config.settings import FEATURE_DEFAULTS, Provider, Strict
from models import Model
from models.capabilities import Capabilities, reasoning_levels
from pydantic import Field

from .embedding import EmbeddingAdapter
from .moderation import ModerationAdapter
from .profile import Profile
from .rerank import RerankAdapter
from .speech import SpeechAdapter
from .transcription import TranscriptionAdapter
from .transport import CapabilityMap, FactMap, Page, Payload, bounded, collect_pages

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


def model_id(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or value.startswith("/")
        or not 1 <= len(value) <= 256
    ):
        raise ValueError
    return value


def image_facts(info: dict[str, object], caps: Capabilities) -> None:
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


@dataclass(frozen=True, slots=True)
class _Operations:
    """Specialist endpoints advertised for a single catalog row."""

    moderation: tuple[str, ...]
    rerank: bool
    translation: bool
    transcription: bool
    synthesis: bool
    vector: bool

    @property
    def audio(self) -> bool:
        return self.translation or self.transcription or self.synthesis

    @property
    def specialized(self) -> bool:
        return bool(self.moderation or self.rerank or self.audio or self.vector)

    def with_chat(
        self, chat: Capabilities, speech: Capabilities | None, embeddings: bool
    ) -> Capabilities:
        if self.specialized:
            chat = replace(
                chat,
                rerank=self.rerank or chat.rerank,
                moderation=self.moderation or chat.moderation,
                transcription=self.transcription or chat.transcription,
                translation=self.translation or chat.translation,
                speech=speech or chat.speech,
                embeddings=embeddings or chat.embeddings,
            )
        return chat

    def dedicated(
        self, speech: Capabilities | None, embeddings: bool
    ) -> Capabilities | None:
        if self.rerank:
            return Capabilities.reranker()
        if self.moderation:
            return Capabilities.moderator(self.moderation)
        if self.audio:
            if speech or self.transcription or self.translation:
                speech = replace(
                    speech or Capabilities.transcriber(),
                    transcription=self.transcription,
                    translation=self.translation,
                )
            return speech
        if embeddings:
            return Capabilities(
                protocol="embeddings", inputs=("text",), outputs=("embedding",)
            )
        return None


class AccessCheck(Protocol):
    async def check_access(self, response: httpx.Response) -> None: ...


@dataclass(frozen=True)
class Definition(
    AccessCheck,
    EmbeddingAdapter,
    SpeechAdapter,
    TranscriptionAdapter,
    ModerationAdapter,
    RerankAdapter,
):
    id: str
    name: str
    url: str
    oauth: Literal["subscription", "device", "google", "pkce"] | None = None
    token_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    local: bool = False
    models_path: str = "/models"

    responses_api: ClassVar[bool] = False
    realtime_path: ClassVar[str | None] = None
    cursor_param: ClassVar[str] = "after"
    catalog_headers: ClassVar[dict[str, str] | None] = None
    oauth_url: ClassVar[str | None] = None
    requires_oauth_client: ClassVar[bool] = False
    model_type: ClassVar[type[Model]] = Model
    model_families: ClassVar[tuple[type[Model], ...]] = ()
    subscription_model: ClassVar[type[Model] | None] = None
    decision_only: ClassVar[bool] = False
    oauth_description: ClassVar[str | None] = None

    def connection_choice(
        self, *, oauth_clients: set[str], configured: bool
    ) -> ProviderChoice:
        methods: list[Method] = []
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

    def model(self, name: str, *, provider: Provider | None = None) -> Model:
        for family in self.model_families:
            if family.matches(name):
                return family(name)
        return self.model_type(name)

    def listing(self, name: str, channel: str) -> Model | None:
        if channel == "subscription":
            return self.subscription_model(name) if self.subscription_model else None
        return self.model(name)

    def supports_operation(
        self, channel: str, model: str, operation: str, protocols: Container[str]
    ) -> bool:
        if operation == "realtime":
            return (
                channel == "api"
                and self.realtime_path is not None
                and "realtime" in protocols
            )
        if operation == "reranking":
            return (
                channel != "subscription"
                and not self.decision_only
                and "rerank" in protocols
            )
        if operation == "moderation":
            return (
                channel != "subscription"
                and not self.decision_only
                and "moderations" in protocols
            )
        if operation == "transcription":
            return (
                channel != "subscription"
                and not self.decision_only
                and "transcriptions" in protocols
            )
        if operation == "speech":
            return (
                channel != "subscription"
                and not self.decision_only
                and any(p in protocols for p in self.speech_protocols)
            )
        if operation == "embedding":
            return (
                channel != "subscription"
                and any(p in protocols for p in self.embedding_protocols)
                and self.embeddings
                and not self.decision_only
            )
        listing = self.listing(model, channel)
        return listing is not None and listing.supports_operation(operation, protocols)

    async def list_models(
        self,
        client: httpx.AsyncClient,
        provider: Provider,
        *,
        capabilities: CapabilityMap | None = None,
        facts: FactMap | None = None,
    ) -> dict[str, str]:
        """List models through an authenticated client bound to this connection."""
        discovered: CapabilityMap = {}
        pending_facts: FactMap | None = {} if facts is not None else None
        collect = capabilities is not None or facts is not None

        async def fetch(cursor: str | None) -> Page:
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
                self._index_page,
                data,
                provider,
                discovered if collect else None,
                pending_facts,
            )

        models = await collect_pages(fetch)
        await self.enrich_catalog(client, provider, models, discovered, pending_facts)
        if facts is not None and pending_facts:
            facts.update(pending_facts)
        if capabilities is not None:
            capabilities.clear()
            capabilities.update(discovered)
        return models

    def _index_page(
        self,
        data: Payload | list[Payload],
        provider: Provider,
        discovered: CapabilityMap | None,
        facts: FactMap | None,
    ) -> Page:
        page = self.parse_page(data, provider, discovered, facts)
        rows = page["data"]
        models = {model_id(row["id"]): "listed" for row in rows}
        cursor = None
        if page.get("has_more"):
            cursor = (page.get("last_id") or rows[-1]["id"]) if rows else None
            if not cursor:
                raise ValueError
        return models, cursor

    def model_facts(self, row: dict[str, Any]) -> dict[str, object]:
        return self.model(row.get("id", "")).model_facts(row)

    def capabilities(
        self, row: Payload, *, provider: Provider | None = None
    ) -> Capabilities:
        return self.model(row.get("id", ""), provider=provider).capabilities(
            row, video_enabled=bool(provider and provider.video_generation)
        )

    def supports_chat(self, row: Payload) -> bool:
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

    @override
    async def check_access(self, response: httpx.Response) -> None:
        response.raise_for_status()

    async def enrich_catalog(
        self,
        client: httpx.AsyncClient,
        provider: Provider,
        models: dict[str, str],
        discovered: CapabilityMap,
        facts: FactMap | None,
    ) -> None:
        """Optionally add metadata or models from dedicated provider endpoints."""

    def _operations(self, row: Payload) -> _Operations:
        return _Operations(
            moderation=() if self.decision_only else self.moderation_inputs(row),
            rerank=not self.decision_only and self.is_reranker(row),
            translation=not self.decision_only and self.is_translation(row),
            transcription=not self.decision_only and self.is_transcription(row),
            synthesis=not self.decision_only and self.is_speech(row),
            vector=self.is_embedding(row),
        )

    def _catalog_facts(
        self, row: Payload, caps: Capabilities, chat: bool
    ) -> dict[str, object]:
        info = self.model_facts(row)
        if chat:
            if (levels := reasoning_levels(row)) is not None:
                info["reasoning_efforts"] = list(levels)
            image_facts(info, caps)
            if caps.video:
                info["output_video"] = True
        else:
            if caps.transcription or caps.translation:
                info.update(input_audio=True, output_text=True)
            if caps.protocol == "speech":
                info.update(input_text=True, output_audio=True)
        return info

    def _catalog_capabilities(
        self, row: Payload, provider: Provider, operations: _Operations, chat: bool
    ) -> Capabilities | None:
        speech = self.speech_capabilities(row) if operations.synthesis else None
        if speech and not speech.speech_formats:
            speech = None
        vector = operations.vector and self.embeddings and not self.decision_only
        return (
            operations.with_chat(
                self.capabilities(row, provider=provider), speech, vector
            )
            if chat
            else operations.dedicated(speech, vector)
        )

    def _catalog_row(
        self,
        row: Payload,
        provider: Provider,
        discovered: CapabilityMap | None,
        facts: FactMap | None,
    ) -> str | None:
        operations = self._operations(row)
        if operations.specialized and row.get("active") is False:
            return None
        chat = (
            not operations.specialized or self.also_chat(row)
        ) and self.supports_chat(row)
        if chat and discovered is None:
            return model_id(row["id"])
        caps = self._catalog_capabilities(row, provider, operations, chat)
        if caps is None:
            return None
        name = model_id(row["id"])
        if discovered is not None:
            discovered[name] = caps
        if facts is not None:
            facts[name] = self._catalog_facts(row, caps, chat)
        # Vector-only listings belong in inventory, not in the chat model selector.
        if caps.protocol == "embeddings" and facts is None:
            return None
        return name

    def parse_page(
        self,
        data: Payload | list[Payload],
        provider: Provider,
        discovered: CapabilityMap | None,
        facts: FactMap | None,
    ) -> Payload:
        """Filter one catalog page while retaining the provider's pagination cursor."""
        if not isinstance(data, dict):
            raise TypeError
        rows = data["data"]
        if not isinstance(rows, list):
            raise TypeError
        # The last provider row may be filtered out of the chat catalog.
        if rows and data.get("has_more") and not data.get("last_id"):
            data["last_id"] = rows[-1]["id"]
        supported = []
        for row in rows:
            name = self._catalog_row(row, provider, discovered, facts)
            if name is not None:
                supported.append({"id": name})
        return {**data, "data": supported}


class ListDefinition(Definition):
    """Some compatible endpoints also return an unwrapped list of models."""

    def parse_page(
        self,
        data: Payload | list[Payload],
        provider: Provider,
        discovered: CapabilityMap | None,
        facts: FactMap | None,
    ) -> Payload:
        if isinstance(data, list):
            data = {"data": data}
        return super().parse_page(data, provider, discovered, facts)

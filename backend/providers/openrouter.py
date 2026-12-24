import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import ClassVar, Literal

import httpx
from concurrency.async_work import compute, decode
from config.settings import OPENROUTER_BASE, Provider
from costs.rates import decimal
from media import openrouter_images, openrouter_video
from models import Model
from models.capabilities import Capabilities, modalities
from models.openrouter import OpenRouterModel

from .base import Definition, image_facts, model_id
from .billing import ReportedBilling
from .transport import ERRORS, CapabilityMap, FactMap, Payload, bounded


@dataclass(frozen=True)
class OpenRouter(Definition, ReportedBilling):
    realtime_path: ClassVar[str | None] = "/api/alpha/realtime"
    responses_api: ClassVar[bool] = True
    id: str = "openrouter"
    name: str = "OpenRouter"
    url: str = OPENROUTER_BASE

    oauth: Literal["pkce"] = "pkce"
    oauth_description: ClassVar[str | None] = "Authorize a new key on OpenRouter"
    models_path: str = "/models/user"
    embedding_models_path: ClassVar[str] = "/embeddings/models"

    model_type: ClassVar[type[Model]] = OpenRouterModel

    charge_basis: ClassVar[str] = "OpenRouter credits"

    def dedicated_transcriptions(self, provider: Provider) -> bool:
        return provider.openrouter_api

    dedicated_rerank = dedicated_transcriptions

    async def list_rerank(
        self, client: httpx.AsyncClient, provider: Provider
    ) -> dict[str, str]:
        return await self._specialists(client, provider, "/rerank/models")

    async def list_transcriptions(
        self, client: httpx.AsyncClient, provider: Provider
    ) -> dict[str, str]:
        return await self._specialists(client, provider, "/audio/transcriptions/models")

    async def _specialists(
        self, client: httpx.AsyncClient, provider: Provider, path: str
    ) -> dict[str, str]:
        from .embedding import metadata

        page = await metadata(
            client,
            "GET",
            provider.base_url.rstrip("/") + path,
        )
        return {
            model_id(row["id"]): "listed"
            for row in page["data"]
            if row.get("active") is not False
        }

    def dedicated_speech(self, provider: Provider) -> bool:
        return provider.openrouter_api

    async def list_speech(
        self,
        client: httpx.AsyncClient,
        provider: Provider,
        capabilities: CapabilityMap,
        facts: FactMap | None = None,
    ) -> dict[str, str]:
        from .embedding import metadata

        page = await metadata(
            client, "GET", provider.base_url.rstrip("/") + "/audio/speech/models"
        )
        found = {}
        for row in page["data"]:
            if row.get("active") is False:
                continue
            name = model_id(row["id"])
            caps = self.speech_capabilities(row)
            if caps.speech_formats:
                found[name] = caps
                if facts is not None:
                    facts[name] = {
                        **self.model_facts(row),
                        "input_text": True,
                        "output_audio": True,
                    }
        capabilities.clear()
        capabilities.update(found)
        return dict.fromkeys(found, "listed")

    def dedicated_embeddings(self, provider: Provider) -> bool:
        return provider.openrouter_api

    async def list_embeddings(
        self,
        client: httpx.AsyncClient,
        provider: Provider,
        facts: FactMap | None = None,
    ) -> dict[str, str]:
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

    def reported_usd(self, usage: Payload, options: Payload) -> Decimal | None:
        if usage.get("is_byok") is True:
            options["external_billing"] = True
        return decimal(usage.get("cost"))

    def supports_chat(self, row: Payload) -> bool:
        if not super().supports_chat(row):
            return False
        return all(
            "text" in (modalities(row, k) or ("text",)) for k in ("input", "output")
        )

    async def enrich_catalog(
        self,
        client: httpx.AsyncClient,
        provider: Provider,
        models: dict[str, str],
        discovered: CapabilityMap,
        facts: FactMap | None,
    ) -> None:
        # Never send credentials to dedicated endpoints for a custom origin.
        if not provider.openrouter_api:
            return
        if facts is not None:
            try:
                models.update(await self.list_embeddings(client, provider, facts))
            except ERRORS:
                pass
            try:
                speech: CapabilityMap = {}
                models.update(await self.list_speech(client, provider, speech, facts))
                for name, caps in speech.items():
                    discovered.setdefault(name, caps)
            except ERRORS:
                pass
        await _images(client, models, discovered, facts)
        if provider.video_generation:
            await _videos(client, models, discovered, facts)


async def _media_models[T](
    client: httpx.AsyncClient,
    endpoint: str,
    parse: Callable[[list[Payload]], list[tuple[str, T]]],
) -> list[tuple[str, T]]:
    # A dedicated catalog failure must not break regular chat or expand grants.
    try:
        async with (
            asyncio.timeout(4),
            client.stream("GET", endpoint + "/models") as response,
        ):
            response.raise_for_status()
            payload = await decode(b"".join([part async for part in bounded(response)]))
        return await compute(parse, payload["data"])
    except ERRORS:
        return []


async def _images(
    client: httpx.AsyncClient,
    models: dict[str, str],
    discovered: CapabilityMap,
    facts: FactMap | None,
) -> None:
    def parse(rows: list[Payload]) -> list[tuple[str, Capabilities]]:
        return [
            (model_id(row["id"]), caps)
            for row in rows
            if isinstance(row, dict) and (caps := openrouter_images.capability(row))
        ]

    names = await _media_models(client, openrouter_images.IMAGES, parse)
    for name, caps in names:
        if name in models:
            chat = discovered.get(name, Capabilities())
            # Preserve the model's existing text path under the same ID.
            outputs = tuple(x for x in (chat.outputs or ()) if x != "image")
            caps = replace(chat, outputs=outputs or ("text",), image=caps)
        else:
            models[name] = "listed"
        discovered[name] = caps
        if facts is not None:
            info = facts.setdefault(name, {})
            if caps.image_only:
                info.update(
                    streaming=False,
                    structured_outputs=False,
                    web_search=False,
                    reasoning=False,
                )
            image_facts(info, caps)


async def _videos(
    client: httpx.AsyncClient,
    models: dict[str, str],
    discovered: CapabilityMap,
    facts: FactMap | None,
) -> None:
    def parse(rows: list[Payload]) -> list[tuple[str, openrouter_video.VideoControls]]:
        return [
            (model_id(row["id"]), openrouter_video.controls(row))
            for row in openrouter_video.eligible(rows)
        ]

    names = await _media_models(client, openrouter_video.VIDEOS, parse)
    for name, controls in names:
        if name in models:
            continue
        models[name] = "listed"
        discovered[name] = Capabilities(
            protocol="video",
            **controls,
            inputs=("text",),
            outputs=("video",),
            streaming=False,
            web_search=False,
            structured=False,
            efforts=(),
            usage=False,
        )
        if facts is not None:
            facts[name] = {
                "input_text": True,
                "output_text": False,
                "output_video": True,
                "streaming": False,
                "structured_outputs": False,
                "web_search": False,
                "reasoning": False,
            }

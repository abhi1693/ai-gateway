import asyncio
from dataclasses import dataclass, replace
from typing import Literal

import openrouter_images
import openrouter_video
from async_work import compute, decode
from settings import OPENROUTER_BASE

from .base import Definition, image_facts, model_id
from .capabilities import Capabilities, modalities, reasoning_levels
from .facts import clean, number
from .transport import ERRORS, bounded


@dataclass(frozen=True)
class OpenRouter(Definition):
    id: str = "openrouter"
    name: str = "OpenRouter"
    url: str = OPENROUTER_BASE
    oauth: Literal["pkce"] = "pkce"
    oauth_description = "Authorize a new key on OpenRouter"
    models_path: str = "/models/user"

    def model_facts(self, row):
        info = super().model_facts(row)
        params = row.get("supported_parameters")
        if isinstance(params, list):
            info.update(
                reasoning="reasoning" in params or "reasoning_effort" in params,
                web_search="web_search_options" in params,
                structured_outputs="structured_outputs" in params,
            )
        top = row.get("top_provider")
        if isinstance(top, dict) and type(top.get("max_completion_tokens")) is int:
            info.setdefault("output", top["max_completion_tokens"])
        prices = row.get("pricing")
        if isinstance(prices, dict):
            # A model may publish zero token prices and bill per request.
            fee = number(prices.get("request", 0))
            if fee is None:
                return clean(info)
            if fee:
                info["request_usd"] = fee
            for k, field in zip(
                ("input_usd", "output_usd", "cache_read_usd", "cache_write_usd"),
                ("prompt", "completion", "input_cache_read", "input_cache_write"),
                strict=True,
            ):
                info[k] = number(prices.get(field), 1000000)
        return clean(info)

    def supports_operation(self, channel, model, operation, protocols):
        if channel != "subscription" and operation in ("image", "video"):
            return {"image": "images", "video": "videos"}[operation] in protocols
        return super().supports_operation(channel, model, operation, protocols)

    def supports_chat(self, row):
        if not super().supports_chat(row):
            return False
        return all(
            "text" in (modalities(row, k) or ("text",)) for k in ("input", "output")
        )

    def capabilities(self, row, *, provider=None):
        pcm_audio = self.url == OPENROUTER_BASE
        params = row.get("supported_parameters")
        if isinstance(params, list):
            return Capabilities(
                efforts=reasoning_levels(row),
                inputs=modalities(row, "input"),
                outputs=modalities(row, "output"),
                pcm_audio=pcm_audio,
                structured="structured_outputs" in params
                or "response_format" in params,
            )
        return replace(
            super().capabilities(row, provider=provider), pcm_audio=pcm_audio
        )

    async def enrich_catalog(self, client, provider, models, discovered, facts):
        # Never send credentials to dedicated endpoints for a custom origin.
        if not provider.openrouter_api:
            return
        await _images(client, models, discovered, facts)
        if provider.video_generation:
            await _videos(client, models, discovered, facts)


async def _media_models(client, endpoint, parse):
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


async def _images(client, models, discovered, facts):
    def parse(rows):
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


async def _videos(client, models, discovered, facts):
    def parse(rows):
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

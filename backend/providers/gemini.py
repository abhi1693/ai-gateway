import asyncio
import base64
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Literal
from urllib.parse import quote

import httpx
from concurrency.async_work import compute, decode
from config.settings import Provider
from media.audio_delivery import pcm_wav

from .base import Definition, model_id
from .transport import ERRORS, CapabilityMap, CatalogError, FactMap, Payload, bounded

if TYPE_CHECKING:
    from identity.token_policy import Meter

MODEL_PREFIX = "models/"
OPENAI_SUFFIX = "/openai"


@dataclass(frozen=True)
class Gemini(Definition):
    id: str = "gemini"
    name: str = "Google Gemini"
    url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    speech_protocols: ClassVar[tuple[str, ...]] = ("generate-content",)
    speech_formats: ClassVar[tuple[str, ...]] = ("wav",)

    oauth: Literal["google"] = "google"
    requires_oauth_client: ClassVar[bool] = True
    oauth_description: ClassVar[str | None] = (
        "Sign in with Google using your Cloud project"
    )

    embedding_protocols: ClassVar[tuple[str, ...]] = ("embed-content", "embeddings")
    text_inputs_only: ClassVar[bool] = True
    separate_vector_ids: ClassVar[bool] = True

    def preset_voices(self, model: str) -> tuple[str, ...]:
        return (
            "Zephyr",
            "Puck",
            "Charon",
            "Kore",
            "Fenrir",
            "Leda",
            "Orus",
            "Aoede",
            "Callirrhoe",
            "Autonoe",
            "Enceladus",
            "Iapetus",
            "Umbriel",
            "Algieba",
            "Despina",
            "Erinome",
            "Algenib",
            "Rasalgethi",
            "Laomedeia",
            "Achernar",
            "Alnilam",
            "Schedar",
            "Gacrux",
            "Pulcherrima",
            "Achird",
            "Zubenelgenubi",
            "Vindemiatrix",
            "Sadachbia",
            "Sadaltager",
            "Sulafat",
        )

    def is_transcription(self, row: Payload) -> bool:
        return row["id"].removeprefix(MODEL_PREFIX) in (
            "gemini-transcribe-1",
            "gemini-3.5-transcribe",
        ) or super().is_transcription(row)

    def transcription_request(
        self, provider: Provider, body: Payload
    ) -> tuple[str, Payload]:
        return (
            provider.base_url.rstrip("/").removesuffix(OPENAI_SUFFIX) + "/interactions",
            body,
        )

    def transcription_options(
        self,
        provider: Provider,
        data: Payload,
        file: tuple[str, bytes, str],
        headers: dict[str, str],
    ) -> Payload:
        _, raw, mime = file
        body = {
            "model": data["model"].removeprefix(MODEL_PREFIX),
            "store": False,
            "input": [
                {
                    "type": "audio",
                    "mime_type": mime,
                    "data": base64.b64encode(raw).decode("ascii"),
                }
            ],
        }
        if "language" in data:
            body["generation_config"] = {
                "transcription_config": {"language_codes": [data["language"]]}
            }
        return {
            "content": json.dumps(body).encode(),
            "headers": {
                **self.speech_headers(provider, headers),
                "Content-Type": "application/json",
            },
        }

    def transcript(self, body: Payload) -> object:
        if body.get("status") != "completed":
            raise ValueError
        try:
            texts = [
                part["text"]
                for step in body["steps"]
                if step["type"] == "model_output"
                for part in step["content"]
                if part["type"] == "text"
            ]
            if not texts:
                raise ValueError
            return "".join(texts)
        except (KeyError, TypeError) as exc:
            raise ValueError from exc

    def is_speech(self, row: Payload) -> bool:
        return bool(
            re.fullmatch(
                r"(?:models/)?gemini-[a-zA-Z0-9._-]+-tts(?:-preview)?", row["id"]
            )
        ) or super().is_speech(row)

    def speech_headers(
        self, provider: Provider, headers: dict[str, str]
    ) -> dict[str, str]:
        if provider.oauth:
            return headers
        headers = dict(headers)
        for key in headers.copy():
            if key.lower() == "authorization":
                headers["x-goog-api-key"] = headers.pop(key).removeprefix("Bearer ")
        return headers

    async def speech_audio(
        self, raw: bytes, mime: str, fmt: str, meter: "Meter | None"
    ) -> bytes:
        from protocols.chat_output import capture_usage

        if mime != "application/json":
            raise ValueError
        body = await decode(raw)
        try:
            (candidate,) = body["candidates"]
            if candidate.get("finishReason") != "STOP":
                raise ValueError
            parts = candidate["content"]["parts"]
            chunks = []
            for part in parts:
                inline = part["inlineData"]
                if inline["mimeType"].lower() not in (
                    "audio/l16;codec=pcm;rate=24000",
                    "audio/l16;rate=24000",
                ):
                    raise ValueError
                chunks.append(inline["data"])
            usage = body.get("usageMetadata", {})
            capture_usage(
                {
                    "usage": {
                        "input_tokens": usage.get("promptTokenCount"),
                        "output_tokens": usage.get("candidatesTokenCount"),
                    }
                },
                meter,
            )
        except (KeyError, AttributeError, TypeError) as exc:
            raise ValueError from exc
        return await compute(pcm_wav, chunks)

    def speech_request(self, provider: Provider, body: Payload) -> tuple[str, Payload]:
        model = quote(body["model"].removeprefix(MODEL_PREFIX), safe="")
        return provider.base_url.rstrip("/").removesuffix(
            OPENAI_SUFFIX
        ) + "/models/" + model + ":generateContent", {
            "contents": [{"parts": [{"text": body["input"]}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": body["voice"]}}
                },
            },
        }

    def is_embedding(self, row: Payload) -> bool:
        methods = row.get("supportedGenerationMethods") or ()
        name = str(row.get("id", "")).removeprefix(MODEL_PREFIX)
        return (
            "embedContent" in methods
            or name.startswith("gemini-embedding-")
            or super().is_embedding(row)
        )

    def dedicated_embeddings(self, provider: Provider) -> bool:
        return provider.base_url.rstrip("/") == self.url

    async def supplemental_vectors(
        self, client: httpx.AsyncClient, provider: Provider, models: dict[str, str]
    ) -> set[str]:
        found: set[str] = set()
        await _google_limits(client, provider, models, {}, found)
        return found

    def embedding_request(
        self, provider: Provider, data: Payload
    ) -> tuple[str, Payload]:
        body = dict(data)
        if self.dedicated_embeddings(provider):
            body["model"] = body["model"].removeprefix(MODEL_PREFIX)
            body.pop("encoding_format", None)
            body.pop("user", None)
        return super().embedding_request(provider, body)

    async def check_access(self, response: httpx.Response) -> None:
        if response.status_code not in (400, 401, 403):
            response.raise_for_status()
            return
        # Never forward upstream messages or metadata, which may contain identifiers.
        body = await decode(b"".join([part async for part in bounded(response)]))
        reasons = {
            item.get("reason")
            for item in body.get("error", {}).get("details", [])
            if isinstance(item, dict)
        }
        if "API_KEY_SERVICE_BLOCKED" in reasons:
            raise CatalogError(
                "Google blocked model listing for this key (API_KEY_SERVICE_BLOCKED). Check that the key allows the Generative Language API, or replace it in Providers with a Gemini API key from Google AI Studio."
            )
        if "SERVICE_DISABLED" in reasons:
            raise CatalogError(
                "Enable the Generative Language API in the Google Cloud project for this connection, then refresh."
            )
        if "API_KEY_INVALID" in reasons:
            raise CatalogError(
                "Google rejected this API key. Update the Gemini connection in Providers."
            )
        response.raise_for_status()

    async def enrich_catalog(
        self,
        client: httpx.AsyncClient,
        provider: Provider,
        models: dict[str, str],
        discovered: CapabilityMap,
        facts: FactMap | None,
    ) -> None:
        if facts is None or provider.base_url.rstrip("/") != self.url:
            return
        try:
            await _google_limits(client, provider, models, facts)
        except ERRORS:
            # Some keys are restricted to the compatibility endpoint.
            pass


async def _google_page(
    client: httpx.AsyncClient, provider: Provider, params: dict[str, int | str]
) -> Payload:
    auth = client.headers.get("authorization", "")
    request = client.build_request(
        "GET",
        provider.base_url.rstrip("/").removesuffix(OPENAI_SUFFIX) + "/models",
        params=params,
    )
    if not provider.oauth and auth.startswith("Bearer "):
        del request.headers["authorization"]
        request.headers["x-goog-api-key"] = auth[7:]
    response = await client.send(request, stream=True)
    try:
        response.raise_for_status()
        body = await decode(b"".join([c async for c in bounded(response)]))
    finally:
        await response.aclose()
    if not isinstance(body, dict):
        raise TypeError
    return body


def _record_limits(
    row: Payload, models: dict[str, str], facts: FactMap, vectors: set[str] | None
) -> None:
    name = model_id(row["name"])
    if name not in models:
        name = name.removeprefix(MODEL_PREFIX)
    if name not in models:
        return
    if vectors is not None and "embedContent" in row.get(
        "supportedGenerationMethods", ()
    ):
        vectors.add(name)
    for key, field in (("input", "inputTokenLimit"), ("output", "outputTokenLimit")):
        value = row.get(field)
        if type(value) is int and 0 < value <= 10**10:
            facts.setdefault(name, {})[key] = value


async def _google_limits(
    client: httpx.AsyncClient,
    provider: Provider,
    models: dict[str, str],
    facts: FactMap,
    vectors: set[str] | None = None,
) -> None:
    # The compatibility catalog owns availability. Only enrich its exact resource
    # names on Google's own host, never a user-supplied compatible destination.
    params: dict[str, int | str] = {"pageSize": 1000}
    async with asyncio.timeout(5):
        for _ in range(10):
            body = await _google_page(client, provider, params)
            for row in body["models"]:
                _record_limits(row, models, facts, vectors)
            token = body.get("nextPageToken")
            if not isinstance(token, str) or not token or len(token) > 2048:
                return
            params["pageToken"] = token

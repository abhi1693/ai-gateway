"""Discover explicitly advertised file transcription APIs, independently of chat audio."""

from typing import ClassVar

import httpx
from config.settings import Provider

from .transport import CatalogError, Payload


class TranscriptionAdapter:
    transcription_models: ClassVar[tuple[str, ...]] = ()
    transcription_path: ClassVar[str] = "/audio/transcriptions"

    translation_models: ClassVar[tuple[str, ...]] = ()

    def is_translation(self, row: Payload) -> bool:
        paths = row.get("supported_endpoints")
        caps = row.get("capabilities")
        return (
            row["id"] in self.translation_models
            or (
                isinstance(paths, list)
                and any(
                    isinstance(path, str)
                    and path.rstrip("/").endswith("/audio/translations")
                    for path in paths
                )
            )
            or (isinstance(caps, dict) and caps.get("audio_translation") is True)
            or row.get("type") == "audio_translation"
        )

    async def list_translations(
        self, client: httpx.AsyncClient, provider: Provider
    ) -> dict[str, str]:
        raise CatalogError("This provider has no dedicated translations catalog.")

    def dedicated_translations(self, provider: Provider) -> bool:
        return False

    def translation_request(
        self, provider: Provider, body: Payload
    ) -> tuple[str, Payload]:
        return provider.base_url.rstrip("/") + "/audio/translations", body

    def is_transcription(self, row: Payload) -> bool:
        if row["id"] in self.transcription_models:
            return True
        outputs = row.get("output_modalities")
        if isinstance(outputs, list) and any(
            item == "transcription"
            or (isinstance(item, dict) and item.get("type") == "transcription")
            for item in outputs
        ):
            return True
        caps = row.get("capabilities")
        if isinstance(caps, dict) and any(
            caps.get(k) is True
            for k in ("transcription", "audio_transcription", "speech_to_text")
        ):
            return True
        paths = row.get("supported_endpoints")
        if isinstance(paths, list) and any(
            isinstance(path, str) and path.rstrip("/").endswith("/audio/transcriptions")
            for path in paths
        ):
            return True
        return any(
            str(row.get(k, "")).lower().replace("-", "_")
            in (
                "transcription",
                "speech_to_text",
                "automatic_speech_recognition",
                "asr",
            )
            for k in ("type", "kind", "task", "pipeline_tag")
        )

    async def list_transcriptions(
        self, client: httpx.AsyncClient, provider: Provider
    ) -> dict[str, str]:
        raise CatalogError("This provider has no dedicated transcriptions catalog.")

    def dedicated_transcriptions(self, provider: Provider) -> bool:
        return False

    def transcription_options(
        self,
        provider: Provider,
        data: Payload,
        file: tuple[str, bytes, str],
        headers: dict[str, str],
    ) -> Payload:
        return {"data": data, "files": {"file": file}, "headers": headers}

    def transcript(self, body: Payload) -> object:
        return body.get("text")

    def transcription_request(
        self, provider: Provider, body: Payload
    ) -> tuple[str, Payload]:
        return provider.base_url.rstrip("/") + self.transcription_path, body

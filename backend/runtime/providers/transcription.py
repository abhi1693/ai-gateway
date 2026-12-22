"""Discover explicitly advertised file transcription APIs, independently of chat audio."""

from typing import ClassVar


class TranscriptionAdapter:
    transcription_models: ClassVar[tuple[str, ...]] = ()
    transcription_path = "/audio/transcriptions"

    def is_transcription(self, row):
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

    def dedicated_transcriptions(self, provider):
        return False

    def transcription_options(self, provider, data, file, headers):
        return {"data": data, "files": {"file": file}, "headers": headers}

    def transcript(self, body):
        return body.get("text")

    def transcription_request(self, provider, body):
        return provider.base_url.rstrip("/") + self.transcription_path, body

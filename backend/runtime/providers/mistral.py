from dataclasses import dataclass

from .base import Definition


@dataclass(frozen=True)
class Mistral(Definition):
    id: str = "mistral"
    name: str = "Mistral AI"
    url: str = "https://api.mistral.ai/v1"
    text_inputs_only = True
    speech_prefixes = ("voxtral-mini-tts",)

    def speech_request(self, provider, body):
        body["voice_id"] = body.pop("voice")
        return super().speech_request(provider, body)

    def embedding_request(self, provider, data):
        body = dict(data)
        if "dimensions" in body:
            body["output_dimension"] = body.pop("dimensions")
        body.pop("user", None)
        return super().embedding_request(provider, body)

    def supports_chat(self, row):
        if not super().supports_chat(row):
            return False
        return (row.get("capabilities") or {}).get("completion_chat") is not False

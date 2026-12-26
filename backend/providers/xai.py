from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar, Literal

from config.settings import Provider
from models import Model
from models.capabilities import Capabilities
from models.responses import ResponsesModel

from .base import Definition, image_facts, model_id
from .billing import ReportedBilling
from .transport import CapabilityMap, FactMap, Payload

GROK_PROXY = "https://cli-chat-proxy.grok.com/v1"


@dataclass(frozen=True)
class XAI(Definition, ReportedBilling):
    realtime_path: ClassVar[str | None] = "/realtime"
    responses_api: ClassVar[bool] = True
    id: str = "xai"
    name: str = "xAI (Grok)"
    url: str = "https://api.x.ai/v1"
    transcription_path: ClassVar[str] = "/stt"
    transcription_models: ClassVar[tuple[str, ...]] = (
        "grok-voice-transcribe-2.0",
        "grok-voice-transcribe",
        "grok-stt",
    )
    speech_prefixes: ClassVar[tuple[str, ...]] = ("grok-tts",)

    oauth: Literal["device"] = "device"
    oauth_description: ClassVar[str | None] = "Use your Grok subscription"

    oauth_url: ClassVar[str | None] = GROK_PROXY
    subscription_model: ClassVar[type[Model] | None] = ResponsesModel

    charge_basis: ClassVar[str] = "xAI usage"

    def preset_voices(self, model: str) -> tuple[str, ...]:
        return (
            "altair",
            "zenith",
            "perseus",
            "helios",
            "lux",
            "kepler",
            "rigel",
            "cosmo",
            "celeste",
            "ursa",
            "sirius",
            "lumen",
            "castor",
            "naksh",
            "atlas",
            "aurora",
            "liora",
            "ara",
            "eve",
            "leo",
            "rex",
            "sal",
        )

    def speech_request(self, provider: Provider, body: Payload) -> tuple[str, Payload]:
        return provider.base_url.rstrip("/") + "/tts", {
            "text": body["input"],
            "voice_id": body["voice"],
            "output_format": {"codec": body["response_format"]},
        }

    def reported_usd(self, usage: Payload, options: Payload) -> Decimal | None:
        ticks = usage.get("cost_in_usd_ticks")
        if type(ticks) is not int or not 0 <= ticks <= 10**20:
            return None
        return Decimal(ticks) / 10**10

    def _subscription_model(self, row: Payload) -> Model | None:
        backend = (
            row.get("api_backend")
            or row.get("apiBackend")
            or row.get("backend")
            or "chat"
        ).lower()
        if backend not in {"chat", "language", "responses"}:
            return None
        name = model_id(row.get("id") or row.get("model"))
        return ResponsesModel(name) if backend == "responses" else self.model(name)

    @staticmethod
    def _record_model(
        name: str,
        caps: Capabilities,
        discovered: CapabilityMap | None,
        facts: FactMap | None,
    ) -> None:
        if discovered is not None and caps != Capabilities():
            discovered[name] = caps
        if facts is None or (
            caps.efforts is None and "image" not in (caps.outputs or ())
        ):
            return
        info = facts.setdefault(name, {})
        image_facts(info, caps)
        if caps.efforts is not None:
            info["reasoning_efforts"] = list(caps.efforts)

    def parse_page(
        self,
        data: Payload | list[Payload],
        provider: Provider,
        discovered: CapabilityMap | None,
        facts: FactMap | None,
    ) -> Payload:
        if provider.oauth != "xai":
            return super().parse_page(data, provider, discovered, facts)
        rows = data if isinstance(data, list) else data.get("models", data.get("data"))
        if not isinstance(rows, list):
            raise TypeError
        supported = []
        for row in rows:
            model = self._subscription_model(row)
            if model is None:
                continue
            self._record_model(model.id, model.capabilities(row), discovered, facts)
            supported.append({"id": model.id})
        return {**(data if isinstance(data, dict) else {}), "data": supported}

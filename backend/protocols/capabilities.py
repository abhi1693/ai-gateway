"""Native passthrough and input counting are independent capabilities."""

from dataclasses import dataclass
from typing import Literal

from config.settings import Provider
from providers.registry import definition

Protocol = Literal["messages", "responses"]


@dataclass(frozen=True, slots=True)
class ProtocolCapabilities:
    native: Protocol | None
    count: Protocol | None

    def supports(self, protocol: str, *, count_only: bool = False) -> bool:
        return self.native == protocol and (not count_only or self.count == protocol)


def count_protocol(provider: Provider) -> Protocol | None:
    if provider.openai_api:
        return "responses"
    if provider.anthropic_api:
        return "messages"
    return None


def resolve(provider: Provider) -> ProtocolCapabilities:
    native: Protocol | None
    service = definition(provider.base_url, provider.provider_id)
    if provider.oauth in (None, "openrouter") and (
        service.responses_api
        or service.id == "custom"
        or service.id.startswith("custom-")
    ):
        native = "responses"
    elif provider.anthropic_api:
        native = "messages"
    else:
        native = None
    return ProtocolCapabilities(native, count_protocol(provider))

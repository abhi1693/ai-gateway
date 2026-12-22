from dataclasses import dataclass
from typing import Literal

from .base import Definition, image_facts, model_id
from .capabilities import Capabilities, reasoning_levels

GROK_PROXY = "https://cli-chat-proxy.grok.com/v1"


@dataclass(frozen=True)
class XAI(Definition):
    id: str = "xai"
    name: str = "xAI (Grok)"
    url: str = "https://api.x.ai/v1"
    oauth: Literal["device"] = "device"
    oauth_description = "Use your Grok subscription"

    oauth_url = GROK_PROXY
    subscription_protocol = "responses"

    def parse_page(self, data, provider, discovered, facts):
        if provider.oauth != "xai":
            return super().parse_page(data, provider, discovered, facts)
        rows = data if isinstance(data, list) else data.get("models", data.get("data"))
        supported = []
        for row in rows:
            backend = (
                row.get("api_backend")
                or row.get("apiBackend")
                or row.get("backend")
                or "chat"
            ).lower()
            if backend not in {"chat", "language", "responses"}:
                continue
            name = model_id(row.get("id") or row.get("model"))
            levels = reasoning_levels(row)
            caps = self.capabilities(row)
            if backend == "responses":
                caps = Capabilities(
                    protocol="responses",
                    efforts=levels,
                    inputs=tuple(
                        m
                        for m in ("text", "image")
                        if caps.inputs is None or m in caps.inputs
                    ),
                    outputs=("text",),
                )
            if discovered is not None and caps != Capabilities():
                discovered[name] = caps
            if facts is not None and (
                levels is not None or "image" in (caps.outputs or ())
            ):
                info = facts.setdefault(name, {})
                image_facts(info, caps)
                if levels is not None:
                    info["reasoning_efforts"] = list(levels)
            supported.append({"id": name})
        return {**(data if isinstance(data, dict) else {}), "data": supported}

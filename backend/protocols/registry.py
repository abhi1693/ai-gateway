"""Native SDK payloads with a separate view for gateway policy and pricing."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from config.settings import Provider
from protocols.contracts import unique_object

from .base import Payload, RequestAdapter
from .capabilities import Protocol, resolve
from .messages import Messages
from .responses import Responses

if TYPE_CHECKING:
    from storage.conversations import Conversation


ADAPTERS: MappingProxyType[str, RequestAdapter] = MappingProxyType(
    {a.name: a for a in (Messages(), Responses())}
)
COUNT_PATHS = MappingProxyType({key: a.count_path for key, a in ADAPTERS.items()})


def paths(provider: Provider) -> Iterator[str]:
    caps = resolve(provider)
    if caps.native:
        yield caps.native
        if caps.supports(caps.native, count_only=True):
            yield COUNT_PATHS[caps.native]


@dataclass(frozen=True, slots=True, repr=False)
class Native:
    protocol: Protocol
    body: Payload
    version: str | None
    count_only: bool = False
    conversation: Conversation | None = None
    previous_id: str | None = None
    translated: bool = False

    @property
    def path(self) -> str:
        return COUNT_PATHS[self.protocol] if self.count_only else self.protocol

    def matches(self, provider: Provider) -> bool:
        return resolve(provider).supports(self.protocol, count_only=self.count_only)

    def for_attempt(self, provider: Provider | None, data: Payload) -> Native:
        """Bind branch policy to one attempt. Only the winner can persist state."""
        streaming = bool(data.get("stream"))
        body = {
            **self.body,
            "store": streaming and self.body.get("store", False),
            "stream": streaming,
        }
        Responses.apply_options(body, data)
        return Native(
            self.protocol,
            body,
            None,
            conversation=self.conversation if streaming else None,
            previous_id=self.previous_id if streaming else None,
            translated=provider is None or not self.matches(provider),
        )

    def outbound(self, model: str, limit: int) -> Payload:
        controls = {} if self.count_only else ADAPTERS[self.protocol].generation(limit)
        return {**self.body, "model": model, **controls}


def parse(
    raw: Payload | str | bytes | bytearray,
    path: str,
    version: str | None,
    *,
    conversation: Conversation | None = None,
    previous_id: str | None = None,
) -> tuple[Native, Payload]:
    protocol = path.split("/", 1)[0]
    count_only = path != protocol
    adapter = ADAPTERS.get(protocol)
    if adapter is None or (count_only and path != adapter.count_path):
        raise ValueError
    body = (
        raw
        if isinstance(raw, dict)
        else json.loads(raw, object_pairs_hook=unique_object)
    )
    view = adapter.view(body, version, count_only)
    return (
        Native(adapter.name, body, version, count_only, conversation, previous_id),
        view,
    )

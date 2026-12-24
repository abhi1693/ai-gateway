"""Optional provider input estimates, between two atomic admission attempts."""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
from typing import TYPE_CHECKING

import httpx
from concurrency.async_work import compute, unpack
from protocols import grok_responses
from protocols.capabilities import count_protocol
from protocols.registry import ADAPTERS, Native
from providers.upstream import ProviderCall

if TYPE_CHECKING:
    from typing import Any

    from config.settings import Provider
    from protocols.base import Payload

    from .dispatch import PreparedHTTP


def supported(
    provider: "Provider | None", protocol: str, data: "dict[str, Any]"
) -> bool:
    if provider is None or data.get("web_search_options") is not None:
        return False
    return count_protocol(provider) == ("responses" if protocol == "chat" else protocol)


def count_request(http: "PreparedHTTP", data: "Payload") -> Native:
    """Count the prepared prompt, excluding output and generation controls."""
    body = http.payload(data, external_search=False)
    protocol = http.support.protocol
    if protocol == "chat":
        # OpenAI counts Responses inputs. Preserve message order and text.
        if any("name" in m for m in body["messages"]):
            raise ValueError
        body = grok_responses.translate(
            {k: v for k, v in body.items() if k not in grok_responses.UNSUPPORTED},
            http.token_field,
        )
        protocol = "responses"
    if protocol != "responses" and protocol != "messages":
        raise ValueError("Unsupported counting protocol")
    fields = ADAPTERS[protocol].count_fields
    return Native(
        protocol, {k: v for k, v in body.items() if k in fields}, None, count_only=True
    )


async def count_input(
    http: "PreparedHTTP",
    data: "Payload",
    headers: dict[str, str],
    provider: "Provider",
    transport: httpx.AsyncBaseTransport | None,
) -> int | None:
    """Keep the transport and usage meter separate from the actual generation."""
    try:
        async with asyncio.timeout(5), AsyncExitStack() as stack:
            native = await compute(count_request, http, data)
            call = ProviderCall(data["model"], None, None, stack, native=native)
            response = await call.http(
                native.body,
                url=provider.base_url.rstrip("/") + "/" + native.path,
                headers=headers,
                tls=http.tls,
                source_name=None,
                provider=provider,
                support=replace(http.support, protocol=native.protocol),
                sockets=None,
                transport=transport,
                decision=False,
                include_usage=False,
                policy=None,
            )
            if response.status_code == 200:
                count = (await unpack(response))["input_tokens"]
                if type(count) is int and count >= 0:
                    return count
    except (
        TimeoutError,
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ):
        pass
    return None

"""Public price downloads, in fallback order. Each has an independent snapshot."""

from collections.abc import Sequence
from typing import Any

from .base import Feed
from .genai import GenAIPrices
from .litellm import LiteLLM
from .llm_prices import LLMPrices
from .models_dev import ModelsDev
from .portkey import PROVIDERS, Portkey
from .rates import Block, Rate, effective

FEEDS: dict[str, Feed] = {
    "genai-prices": GenAIPrices(),
    "litellm": LiteLLM(),
    "models.dev": ModelsDev(),
    **{"portkey-" + provider: Portkey(provider) for provider in PROVIDERS},
    "llm-prices": LLMPrices(),
}


def covers_variable_prices(
    blocks: list[Block], rates: list[Rate], reviewed: Sequence[dict[str, Any]]
) -> bool:
    if any("date" in b or "window" in b for b in blocks if "tier" not in b):
        return True
    # A context tier on a different unit (e.g. cached input) cannot
    # establish the price of a variable output token.
    tiered = {
        (r["medium"], r["direction"], r["unit"])
        for r in rates
        if "max_context" in r and "tier" not in r
    }
    return all(
        (r.get("medium", "text"), r["direction"], r.get("unit", "token")) in tiered
        for r in reviewed
    )


def select_prices(
    feeds: dict[str, Any],
    key: str,
    now: float,
    ttl: int,
    reviewed: Sequence[dict[str, Any]] = (),
    *,
    operation: str = "chat",
) -> dict[str, Any] | None:
    """Take one whole table, preferring fresh data. No blending across vendors."""
    if any(not r.get("variable") for r in reviewed):
        return None
    # Decisions use the ordinary text token table. Image-only rates may be
    # used only when the reviewed listing confirms the image operation.
    scope = "chat" if operation == "decision" else operation
    stale = None
    for source in FEEDS:
        feed = feeds.get(source)
        if not feed or not isinstance(blocks := feed.data.get(key), list) or not blocks:
            continue
        if blocks[0].get("operation", "chat") != scope:
            continue
        rates, expires = effective(blocks, now, feed.checked + ttl)
        if reviewed and not covers_variable_prices(blocks, rates, reviewed):
            continue
        result = {"source": source, "rates": rates, "expires": expires}
        if now < expires:
            return result
        stale = stale or result
    return stale

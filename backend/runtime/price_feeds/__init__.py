"""Public price downloads, in fallback order. Each has an independent snapshot."""

from collections.abc import Callable
from functools import partial
from typing import NamedTuple

from . import genai, portkey, sources
from .rates import effective


class Feed(NamedTuple):
    url: str
    parse: Callable[[dict], dict]


FEEDS = {
    "genai-prices": Feed(
        "https://raw.githubusercontent.com/pydantic/genai-prices/main/prices/new_data/v3/data.json",
        genai.parse,
    ),
    "litellm": Feed(
        "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json",
        sources.litellm,
    ),
    "models.dev": Feed("https://models.dev/api.json", sources.models_dev),
    **{
        "portkey-" + provider: Feed(
            f"https://configs.portkey.ai/pricing/{slug}.json",
            partial(portkey.parse, provider),
        )
        for provider, slug in portkey.PROVIDERS.items()
    },
    "llm-prices": Feed(
        "https://www.llm-prices.com/current-v1.json", sources.llm_prices
    ),
}


def covers_variable_prices(blocks, rates, reviewed):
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


def select_prices(feeds, key, now, ttl, reviewed=(), *, operation="chat"):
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

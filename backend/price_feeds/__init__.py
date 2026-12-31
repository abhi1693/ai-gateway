"""Public price downloads, in fallback order. Each has an independent snapshot."""

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from catalog_sync import public_models

from .base import Feed
from .genai import GenAIPrices
from .litellm import LiteLLM
from .llm_prices import LLMPrices
from .models_dev import ModelsDev
from .portkey import PROVIDERS, Portkey
from .rates import Block, Rate, complete, effective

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
    reference: public_models.Reference | None = None,
) -> dict[str, Any] | None:
    """Take one whole table, preferring fresh data. No blending across vendors."""
    if (
        reference
        and reference.blocks
        and reference.blocks[0].get("operation", "chat") == operation
    ):
        rates, expires = effective(reference.blocks, now, reference.price_expires)
        variable = [r for r in reviewed if r.get("variable")]
        if now < expires and covers_variable_prices(reference.blocks, rates, variable):
            return {
                "source": public_models.SOURCE,
                "rates": rates,
                "expires": expires,
                "operation": operation,
            }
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


def supplemental_tiers(
    feeds: dict[str, Any],
    key: str | None,
    now: float,
    ttl: int,
    primary: dict[str, Any],
) -> list[dict[str, Any]]:
    """Fill missing service tiers with complete, independently expiring tables."""
    if (
        not key
        or primary["source"] != public_models.SOURCE
        or primary["operation"] != "chat"
    ):
        return []
    provider = key.partition("/")[0]
    covered = {r.get("tier") for r in primary["rates"]}
    remaining = 96 - len(primary["rates"])
    extra = []
    for source in FEEDS:
        feed = feeds.get(source)
        if not feed or feed.checked + ttl <= now or not (blocks := feed.data.get(key)):
            continue
        if blocks[0].get("operation", "chat") != "chat" or not any(
            b.get("tier") for b in blocks
        ):
            continue
        rows, expires = effective(blocks, now, feed.checked + ttl)
        groups: defaultdict[str, list[Rate]] = defaultdict(list)
        for row in rows:
            if (tier := row.get("tier")) and tier not in covered:
                groups[tier].append(row)
        rates = []
        for tier, group in groups.items():
            if len(group) <= remaining and complete(provider, group):
                rates.extend(group)
                remaining -= len(group)
                covered.add(tier)
        if rates:
            extra.append(
                {
                    "source": source,
                    "operation": "chat",
                    "rates": rates,
                    "expires": expires,
                }
            )
    return extra

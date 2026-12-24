"""Public OpenRouter-style prices from the gateway's active default rate card."""

from __future__ import annotations

from typing import Any

from .quotes import QuoteCalculator
from .rates import DIVISOR, NON_METERED, rate_amount, rates_for

_FIELDS = {
    ("text", "input"): ("prompt", "token"),
    ("text", "output"): ("completion", "token"),
    ("text", "cache_read"): ("input_cache_read", "token"),
    ("text", "cache_write"): ("input_cache_write", "token"),
    ("reasoning", "output"): ("internal_reasoning", "token"),
    ("text", "request"): ("request", "request"),
    ("web_search", "request"): ("web_search", "search"),
    ("image", "input"): ("image", "image"),
}


def _prices_at(book: QuoteCalculator, inputs: int) -> dict[str, str]:
    result = {}
    for key, rate in rates_for(book.rates, book.day, inputs, book.options).items():
        if not rate or key not in _FIELDS:
            continue
        field, unit = _FIELDS[key]
        if rate["unit"] == unit:
            value = rate_amount(rate["usd"]) / DIVISOR.get(unit, 1)
            result[field] = format(value.normalize(), "f")
    return result


def _price_tiers(
    book: QuoteCalculator, context: int | None
) -> list[tuple[int, dict[str, str]]]:
    boundaries = {1}
    for rate in book.rates:
        if rate.get("min_context"):
            boundaries.add(rate["min_context"])
        if rate.get("max_context") is not None:
            boundaries.add(rate["max_context"] + 1)
    tiers = [
        (n, _prices_at(book, n))
        for n in sorted(boundaries)
        if not context or n <= context
    ]
    return tiers


def catalog_pricing(
    book: QuoteCalculator, context: int | None = None, *, provider_search: bool = True
) -> dict[str, Any] | None:
    """Publish only fields priced across all reachable prompt lengths."""
    if book.operation == "embedding" and book.channel in NON_METERED:
        return {"prompt": "0"}
    if book.channel in NON_METERED:
        return {"prompt": "0", "completion": "0"}
    tiers = _price_tiers(book, context)
    # A missing tier cannot be expressed as a fallback to the base price.
    common = set.intersection(*(set(prices) for _, prices in tiers))
    if book.operation == "embedding":
        common.intersection_update({"prompt", "request"})
    if not provider_search:
        common.discard("web_search")
    if not common:
        return None
    base = {k: tiers[0][1][k] for k in sorted(common)}
    previous = base
    overrides = []
    for start, prices in tiers[1:]:
        current = {k: prices[k] for k in base}
        if current != previous:
            overrides.append({"min_prompt_tokens": start, **current})
            previous = current
    return {**base, "overrides": overrides} if overrides else base

"""Read Pydantic genai-prices v3. Do not execute matchers or usage extractors."""

import re
from collections.abc import Iterator
from datetime import date, time
from typing import Any

from .base import Feed
from .rates import (
    HOSTED,
    Block,
    Entry,
    Rate,
    amount,
    complete,
    context_rates,
    media_token_fields,
    rate,
)

# Only dimensions the gateway can measure. Other units cannot be treated as
# ordinary tokens. File search is not an available gateway tool.
TOKENS = {
    "input_tokens": ("text", "input"),
    "output_tokens": ("text", "output"),
    "cache_read_tokens": ("text", "cache_read"),
    "cache_write_tokens": ("text", "cache_write"),
    "output_reasoning_tokens": ("reasoning", "output"),
    **media_token_fields("{side}_{medium}_tokens", "cache_{medium}_read_tokens"),
}
REQUESTS = {
    "web_searches": {"family": "tool_calls", "tool_type": "web_search"},
    "storage_searches": {"family": "tool_calls", "tool_type": "storage_search"},
    "requests": {"family": "requests"},
}


def _token_dimensions(name: str) -> dict[str, str]:
    medium, direction = TOKENS[name]
    expected = {
        "family": "tokens",
        "direction": "input" if direction.startswith("cache") else direction,
    }
    if medium == "reasoning":
        expected["token_type"] = "reasoning"
    elif medium != "text":
        expected["modality"] = medium
    if direction.startswith("cache"):
        expected["token_type"] = direction
    return expected


def units(registry: dict[str, dict[str, Any]]) -> dict[str, str]:
    result = {}
    for name, unit in registry.items():
        key = unit.get("price_key", name)
        if key in result:
            raise ValueError("Ambiguous unit")
        dimensions = unit["dimensions"]
        if name in TOKENS:
            if dimensions != _token_dimensions(name) or unit["per"] != 1_000_000:
                raise ValueError("Unexpected token dimensions")
        elif name in REQUESTS and (dimensions != REQUESTS[name] or unit["per"] != 1000):
            raise ValueError("Unexpected request unit")
        result[key] = name
    return result


def _token_rates(name: str, value: Any) -> list[Rate]:
    medium, direction = TOKENS[name]
    if isinstance(value, dict):
        if value.keys() != {"base", "tiers"}:
            raise ValueError("Unknown context selector")
        steps = [(t["start"], t["price"]) for t in value["tiers"]]
        return context_rates(direction, value["base"], steps, medium)
    return [rate(direction, amount(value), medium)]


def rates(prices: dict[str, Any], registry: dict[str, str]) -> list[Rate]:
    rows = []
    for key, value in prices.items():
        name = registry.get(key)
        if name is None:
            raise ValueError("Unsupported billing unit")
        if name in TOKENS:
            rows.extend(_token_rates(name, value))
        elif name == "web_searches":
            rows.append(rate("request", amount(value), "web_search", "search"))
        elif name == "requests":
            rows.append(rate("request", amount(value, 0.001), "text", "request"))
        elif name != "storage_searches":
            raise ValueError("Unsupported billing unit")
    return rows


def seconds(value: str) -> int:
    stamp = time.fromisoformat(value)
    if stamp.utcoffset() or stamp.microsecond:
        raise ValueError("Expected a UTC clock time")
    return stamp.hour * 3600 + stamp.minute * 60 + stamp.second


def block(item: dict[str, Any], registry: dict[str, str]) -> Block:
    result: Block = {"rates": rates(item["prices"], registry)}
    if "constraint" in item:
        condition = item["constraint"]
        if condition.keys() == {"start_date"}:
            result["date"] = date.fromisoformat(condition["start_date"]).isoformat()
        elif condition.keys() == {"start_time", "end_time"}:
            start, end = (
                seconds(condition["start_time"]),
                seconds(condition["end_time"]),
            )
            if start == end:
                raise ValueError("Empty price window")
            result["window"] = [start, end]
        else:
            raise ValueError("Unknown price constraint")
    return result


def _optional_variant(
    provider: str, item: dict[str, Any], registry: dict[str, str]
) -> Block | None:
    when = item["when"]
    if provider == "openai" and when == {"processing": "batch"}:
        variant = block(item, registry)
        return (
            {**variant, "tier": "batch"}
            if complete(provider, variant["rates"])
            else None
        )
    if when.keys() != {"service_tier"} or not item["prices"]:
        return None
    tier = when["service_tier"]
    if tier == "batch":
        return None
    if not re.fullmatch("[a-z0-9][a-z0-9_.-]{0,47}", tier):
        raise ValueError("Invalid service tier")
    return {**block(item, registry), "tier": tier}


def tables(
    provider: str, model: dict[str, Any], registry: dict[str, str]
) -> list[Block]:
    standard = model["prices"]
    if isinstance(standard, dict):
        standard = [{"prices": standard}]
    if not standard or "constraint" in standard[0]:
        raise ValueError("No standard rate")
    blocks = [block(item, registry) for item in standard]
    if not all(complete(provider, b["rates"]) for b in blocks):
        raise ValueError("Incomplete rate table")
    for item in model.get("price_variants") or []:
        # A malformed optional tier must not suppress the standard table.
        try:
            variant = _optional_variant(provider, item, registry)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if variant is not None:
            blocks.append(variant)
    return blocks


def _model_entries(
    provider: str, model: dict[str, Any], registry: dict[str, str]
) -> Iterator[Entry]:
    try:
        blocks = tables(provider, model, registry)
        match = model["match"]
        names = {model["id"]}
        for clause in match.get("or", [match]):
            if clause.keys() == {"equals"}:
                names.add(clause["equals"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return
    for name in names:
        yield provider, name, blocks


class GenAIPrices(Feed):
    url = "https://raw.githubusercontent.com/pydantic/genai-prices/main/prices/new_data/v3/data.json"

    def entries(self, body: dict[str, Any]) -> Iterator[Entry]:
        registry = units(body["units"])
        for source in body["providers"]:
            slug = source["id"]
            provider = {"google": "gemini", "x-ai": "xai"}.get(slug, slug)
            if provider not in HOSTED:
                continue
            for model in source["models"]:
                yield from _model_entries(provider, model, registry)

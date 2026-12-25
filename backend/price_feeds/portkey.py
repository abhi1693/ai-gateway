"""Portkey's public provider files. Only read prices, never calculation expressions."""

import re
from collections.abc import Iterator
from typing import Any

from .base import PairedFeed
from .rates import Block, Part, Rate, amount, complete, rate

type Payload = dict[str, Any]

PROVIDERS = {
    "anthropic": "anthropic",
    "openai": "openai",
    "gemini": "google",
    "xai": "x-ai",
    "deepseek": "deepseek",
    "groq": "groq",
    "mistral": "mistral-ai",
    "together": "together-ai",
    "fireworks": "fireworks-ai",
    "openrouter": "openrouter",
    "typesafe": "typesafe",
}

TOKENS = {
    "request_token": ("text", "input"),
    "response_token": ("text", "output"),
    "cache_write_input_token": ("text", "cache_write"),
    "cache_read_input_token": ("text", "cache_read"),
    "reasoning_token": ("reasoning", "output"),
    "thinking_token": ("reasoning", "output"),
    **{
        f"{field}_{medium}_token": (medium, direction)
        for field, direction in (("request", "input"), ("response", "output"))
        for medium in ("text", "audio", "image", "video")
    },
    **{
        f"{field}_{medium}_input_token": (medium, "cache_read")
        for field in ("cache_read", "cached")
        for medium in ("text", "audio", "image", "video")
    },
}


def prices(config: Payload, currency: str) -> Payload:
    if config.get("currency", currency) != "USD" or "calculate" in config:
        raise ValueError("Unsupported currency or calculation")
    pay = config["pay_as_you_go"]
    if not isinstance(pay, dict):
        raise TypeError("Invalid price table")
    return pay


def token_rates(pay: Payload, **bounds: int) -> list[Rate]:
    # Portkey uses cents per token or tool call. The gateway stores USD
    # per million tokens and USD per thousand searches.
    tokens: dict[tuple[str, str], float] = {}
    extra = pay.get("additional_units", {})
    for fields in (pay, extra):
        for name, field in fields.items():
            if key := TOKENS.get(name):
                price = amount(field["price"], 10_000)
                if tokens.setdefault(key, price) != price:
                    raise ValueError("Conflicting token prices")
    rows = [
        rate(direction, price, medium, "token", **bounds)
        for (medium, direction), price in tokens.items()
    ]
    if "web_search" in extra:
        rows.append(
            rate(
                "request",
                amount(extra["web_search"]["price"], 10),
                "web_search",
                "search",
                **bounds,
            )
        )
    return rows


def context_bounds(
    mapping: dict[str, str], tiers: dict[str, Payload]
) -> Iterator[tuple[Payload, dict[str, int]]]:
    # The numeric map alone doesn't say which side includes the boundary.
    # Portkey labels both < / >= and <= / > pairs.
    low = mapping["0"]
    match = re.fullmatch(r"(?a)(lt|lte)-([1-9]\d{0,6})k", low)
    if not match:
        raise ValueError("Unsupported context selector")
    size = int(match[2]) * 1000
    inclusive = match[1] == "lte"
    high = ("gt-" if inclusive else "gte-") + match[2] + "k"
    if mapping not in ({"0": low}, {"0": low, str(size): high}):
        raise ValueError("Inconsistent context map")
    if low not in tiers or tiers.keys() - set(mapping.values()):
        raise ValueError("Invalid context table")
    maximum = size if inclusive else size - 1
    yield tiers[low], {"max_context": maximum}
    if high in tiers:
        yield tiers[high], {"min_context": maximum + 1}


def _mode_block(
    provider: str, mode: str, entry: Payload, custom: Payload, currency: str
) -> Block:
    cards = (
        context_bounds(custom["context_tier_map"], entry["context_tiers"])
        if "context_tier_map" in custom
        else [(entry, {})]
    )
    rows = []
    for card, bounds in cards:
        unit_prices = prices(card["pricing_config"], currency)
        part = token_rates(unit_prices, **bounds)
        if not complete(provider, part):
            raise ValueError("Incomplete execution mode")
        rows.extend(part)
    block: Block = {"rates": rows}
    if mode != "standard":
        block["tier"] = mode
    return block


def _custom_blocks(
    provider: str, config: Payload, custom: Payload, currency: str
) -> list[Block]:
    modes = custom["regions"]["default"]["execution_modes"]
    blocks = []
    for mode in ("standard", "priority", "flex", "fast", "ultrafast"):
        if mode != "standard" and mode not in modes:
            continue
        try:
            block = _mode_block(
                provider, mode, modes[mode], custom, config.get("currency", currency)
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            if mode == "standard":
                raise
            continue
        blocks.append(block)
    return blocks


def tables(provider: str, model: str, row: Payload, currency: str) -> list[Block]:
    config = row["pricing_config"]
    pay = prices(config, currency)
    # Media-only models can have placeholder zero text rates. Only an
    # explicitly free OpenRouter model can use a zero/zero token table.
    if (
        provider == "openai"
        and "response_image_token" in pay
        and "request_text_token" in pay
    ):
        return [{"operation": "image", "rates": token_rates(pay)}]
    if not any(
        pay.get(k, {}).get("price")
        for k in (
            "request_token",
            "response_token",
            "request_text_token",
            "response_text_token",
        )
    ) and not (provider == "openrouter" and model.endswith(":free")):
        return []
    if "custom_pricing" not in row:
        rows = token_rates(pay)
        if provider == "typesafe":
            # Decision responses report input usage only. A placeholder
            # zero output rate must not require a missing output counter.
            rows = [r for r in rows if r["direction"] != "output" or r["usd"]]
        return [{"rates": rows}]

    # Only default-region synchronous modes are comparable to gateway calls.
    # Portkey doesn't supply a UTC schedule for the off_peak mode.
    return _custom_blocks(provider, config, row["custom_pricing"], currency)


def _model_parts(
    provider: str, model: str, row: Payload, currency: str
) -> Iterator[Part]:
    try:
        blocks = tables(provider, model, row, currency)
    except (ValueError, TypeError, KeyError, AttributeError):
        return
    if not blocks:
        return
    threshold, high = 0, False
    if match := re.fullmatch(r"(?a)(.+)-(lte|gt)-([1-9]\d{0,6})k", model):
        if "context_tier_map" in row.get("custom_pricing", {}):
            return
        model, high, threshold = (
            match[1],
            match[2] == "gt",
            int(match[3]) * 1000,
        )
    yield provider, model, blocks, threshold, high
    # Fireworks publishes short names for its own serverless models.
    # Never expand other accounts, provider paths or size-based defaults.
    if provider == "fireworks" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", model):
        yield (
            provider,
            "accounts/fireworks/models/" + model,
            blocks,
            threshold,
            high,
        )


class Portkey(PairedFeed):
    def __init__(self, provider: str) -> None:
        self.provider = provider
        self.url = f"https://configs.portkey.ai/pricing/{PROVIDERS[provider]}.json"

    def parts(self, body: dict[str, Payload]) -> Iterator[Part]:
        provider = self.provider
        currency = (
            body.get("default", {}).get("pricing_config", {}).get("currency", "USD")
        )
        for model, row in body.items():
            if model == "default" or (
                provider == "fireworks" and re.fullmatch(r"\d+b", model)
            ):
                continue
            yield from _model_parts(provider, model, row, currency)

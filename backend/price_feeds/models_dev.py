"""Models.dev model tables with explicit context tiers."""

from collections.abc import Iterator
from typing import Any, ClassVar

from .base import Feed
from .rates import Block, Entry, context_rates

MODEL_FIELDS = {
    "input": ("text", "input"),
    "output": ("text", "output"),
    "cache_read": ("text", "cache_read"),
    "cache_write": ("text", "cache_write"),
    "reasoning": ("reasoning", "output"),
    "input_audio": ("audio", "input"),
    "output_audio": ("audio", "output"),
}


def model_table(cost: dict[str, Any]) -> list[Block]:
    prices = cost.keys() & MODEL_FIELDS.keys()
    if cost.keys() - prices - {"tiers", "context_over_200k"}:
        return []
    # context_over_200k is a legacy projection of the first high tier.
    # Use the explicit size, which can be different from 200k.
    tiers = cost.get("tiers", [])
    if not isinstance(tiers, list) or ("context_over_200k" in cost and not tiers):
        return []
    try:
        for step in tiers:
            if (
                step.keys() != prices | {"tier"}
                or step["tier"].keys() != {"type", "size"}
                or step["tier"]["type"] != "context"
            ):
                return []
        rows = []
        for key, (medium, direction) in MODEL_FIELDS.items():
            if key in prices:
                steps = [(t["tier"]["size"], t[key]) for t in tiers]
                rows.extend(context_rates(direction, cost[key], steps, medium))
        return [{"rates": rows}]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


class ModelsDev(Feed):
    url = "https://models.dev/api.json"
    providers: ClassVar = {
        "anthropic": "anthropic",
        "openai": "openai",
        "gemini": "google",
        "groq": "groq",
        "mistral": "mistral",
        "xai": "xai",
        "deepseek": "deepseek",
        "fireworks": "fireworks-ai",
        "together": "togetherai",
        "openrouter": "openrouter",
    }

    def entries(self, body: dict[str, Any]) -> Iterator[Entry]:
        return (
            (provider, model, model_table(cost))
            for provider, slug in self.providers.items()
            for model, row in body.get(slug, {}).get("models", {}).items()
            if isinstance(row, dict)
            and row.get("id") == model
            and isinstance(cost := row.get("cost"), dict)
            # A zero token cost for media can hide a separate per-result fee.
            and (
                cost.get("input")
                or cost.get("output")
                or row.get("modalities", {}).get("output", ["text"]) == ["text"]
            )
        )

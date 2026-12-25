"""LiteLLM token prices and provider-qualified aliases."""

import re
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

from .base import Feed
from .rates import HOSTED, Block, Entry, Rate, context_rates, media_token_fields

LITE_FIELDS = {
    "input_cost_per_token": ("text", "input"),
    "output_cost_per_token": ("text", "output"),
    "cache_read_input_token_cost": ("text", "cache_read"),
    "cache_creation_input_token_cost": ("text", "cache_write"),
    "output_cost_per_reasoning_token": ("reasoning", "output"),
    **media_token_fields(
        "{side}_cost_per_{medium}_token", "cache_read_input_{medium}_token_cost"
    ),
}
LITE_KEY = re.compile(
    "("
    + "|".join(LITE_FIELDS)
    + r")(?:_above_([1-9][0-9]{0,6})k_tokens)?(?:_(priority|flex|ultrafast|fast))?"
)


def lite_tables(row: dict[str, Any]) -> list[Block]:
    # Some media generators are tagged as chat with placeholder token rates.
    if row.get("output_cost_per_image"):
        raise ValueError("Separate per-result fee")
    prices: defaultdict[tuple[str | None, str], dict[int, object]] = defaultdict(dict)
    for key, value in row.items():
        if match := LITE_KEY.fullmatch(key):
            field, threshold, tier = match.groups()
            prices[tier, field][int(threshold or 0) * 1000] = value
        elif (
            key.startswith(tuple(LITE_FIELDS))
            and "_above_" in key
            and not key.endswith(("_batches", "_decisions"))
        ):
            raise ValueError("Unsupported price threshold")
    tables: defaultdict[str | None, list[Rate]] = defaultdict(list)
    for (tier, field), amounts in prices.items():
        medium, direction = LITE_FIELDS[field]
        base = amounts.pop(0)
        tables[tier].extend(
            context_rates(direction, base, sorted(amounts.items()), medium, 1_000_000)
        )
    standard = tables.pop(None, [])
    return [
        {"rates": standard},
        *({"tier": tier, "rates": rows} for tier, rows in tables.items()),
    ]


def namespace(name: str) -> str:
    return name.partition("/")[0] if "/" in name else "openai"


def resolved_row(
    name: str, row: dict[str, Any], body: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    if row.keys() != {"alias_of"}:
        return row
    target = row["alias_of"]
    if not isinstance(target, str) or namespace(name) != namespace(target):
        return {}
    return body.get(target, {})


class LiteLLM(Feed):
    url = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"

    def entries(self, body: dict[str, dict[str, Any]]) -> Iterator[Entry]:
        for name, row in body.items():
            # Only follow a single explicit alias in the same provider namespace.
            row = resolved_row(name, row, body)
            slug = row.get("litellm_provider")
            if not isinstance(slug, str):
                continue
            provider = {"together_ai": "together", "fireworks_ai": "fireworks"}.get(
                slug, slug
            )
            if provider not in HOSTED or row.get("mode") not in (
                "chat",
                "responses",
                "decisions",
            ):
                continue
            if provider != "openai" and not name.startswith(slug + "/"):
                continue
            model = name.removeprefix(slug + "/")
            try:
                yield provider, model, lite_tables(row)
            except (ValueError, KeyError):
                continue

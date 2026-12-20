"""Provider-qualified adapters. Source identifiers are never provider credentials."""

import re
from collections import defaultdict

from .rates import HOSTED, amount, collect, context_rates, paired, rate

MODEL_FIELDS = {
    "input": ("text", "input"),
    "output": ("text", "output"),
    "cache_read": ("text", "cache_read"),
    "cache_write": ("text", "cache_write"),
    "reasoning": ("reasoning", "output"),
    "input_audio": ("audio", "input"),
    "output_audio": ("audio", "output"),
}


def flat(values, fields, scale=1):
    try:
        return [
            {
                "rates": [
                    rate(direction, amount(values[key], scale))
                    for key, direction in fields.items()
                    if key in values
                ]
            }
        ]
    except ValueError:
        return []


def model_table(cost):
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


def models_dev(body):
    providers = {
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
    return collect(
        (provider, model, model_table(cost))
        for provider, slug in providers.items()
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


def llm_prices(body):
    fields = {"input": "input", "output": "output", "input_cached": "cache_read"}
    vendors = {
        "google": "gemini",
        "openai": "openai",
        "xai": "xai",
        "mistral": "mistral",
        "deepseek": "deepseek",
        "typesafe": "typesafe",
    }

    def entries():
        for row in body["prices"]:
            if row.get("vendor") not in vendors:
                continue
            model = row["id"]
            name = row.get("name", "")
            threshold, high = 0, False
            if match := re.search(r" (≤|>)([1-9][0-9]{0,6})k$", name):
                threshold = int(match[2]) * 1000
                high = match[1] == ">"
                if high:
                    suffix = "-" + match[2] + "k"
                    if not model.endswith(suffix):
                        continue
                    model = model.removesuffix(suffix)
            elif any(
                k in name for k in ("≤", ">", "<", "≥", "image tokens", "text tokens")
            ):
                continue
            data = {k: v for k, v in row.items() if v is not None}
            yield vendors[row["vendor"]], model, flat(data, fields), threshold, high

    return collect(paired(entries()))


LITE_FIELDS = {
    "input_cost_per_token": ("text", "input"),
    "output_cost_per_token": ("text", "output"),
    "cache_read_input_token_cost": ("text", "cache_read"),
    "cache_creation_input_token_cost": ("text", "cache_write"),
    "output_cost_per_reasoning_token": ("reasoning", "output"),
    **{
        f"{side}_cost_per_{medium}_token": (medium, side)
        for medium in ("image", "audio", "video")
        for side in ("input", "output")
    },
    **{
        f"cache_read_input_{m}_token_cost": (m, "cache_read")
        for m in ("image", "audio", "video")
    },
}
LITE_KEY = re.compile(
    "("
    + "|".join(LITE_FIELDS)
    + r")(?:_above_([1-9][0-9]{0,6})k_tokens)?(?:_(priority|flex|ultrafast|fast))?"
)


def lite_tables(row):
    # Some media generators are tagged as chat with placeholder token rates.
    if row.get("output_cost_per_image"):
        raise ValueError("Separate per-result fee")
    prices = defaultdict(dict)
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
    tables = defaultdict(list)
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


def litellm(body):
    def namespace(name):
        return name.partition("/")[0] if "/" in name else "openai"

    def entries():
        for name, row in body.items():
            # Only follow a single explicit alias in the same provider namespace.
            if row.keys() == {"alias_of"}:
                target = row["alias_of"]
                if not isinstance(target, str) or namespace(name) != namespace(target):
                    continue
                row = body.get(target, {})
            slug = row.get("litellm_provider")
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

    return collect(entries())

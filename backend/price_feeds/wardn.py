"""Only import catalog tariffs that the gateway can quote and settle exactly."""

from decimal import Decimal
from typing import Any

from costs.rates import decimal

from .models_dev import MODEL_FIELDS, model_table
from .rates import Block, Rate, amount, complete, context_rates, rate


def _value(raw: object) -> Decimal:
    if (
        not isinstance(raw, str)
        or not raw.isascii()
        or "_" in raw
        or raw.strip() != raw
    ):
        raise ValueError("Expected a decimal price string")
    value = decimal(raw)
    if value is None or Decimal(str(float(value))) != value:
        raise ValueError("Unsupported catalog price precision")
    return value


def _prices(row: dict[str, Any]) -> dict[str, Any]:
    if row.keys() - MODEL_FIELDS.keys():
        raise ValueError("Unsupported price field")
    return {k: _value(v) for k, v in row.items() if v is not None}


def _summary(prices: dict[str, Any]) -> list[Rate]:
    raw = prices.copy()
    tiers = raw.pop("tiers", [])
    table = _prices(raw)
    steps = []
    for item in tiers:
        step = item.copy()
        threshold = step.pop("above_tokens")
        steps.append({**_prices(step), "tier": {"type": "context", "size": threshold}})
    table["tiers"] = steps
    blocks = model_table(table)
    if not blocks or not {"input", "output"} <= table.keys():
        raise ValueError("Incomplete token prices")
    rows: list[Rate] = blocks[0]["rates"]
    return rows


def _components(
    item: dict[str, Any], medium: str, side: str
) -> dict[tuple[str, str], Decimal]:
    values = {(medium, side): _value(item["price"])}
    cache = item.get("cache") or {}
    if cache.keys() - {"read", "write"} or (cache and side != "input"):
        raise ValueError("Unsupported cache policy")
    for name, value in cache.items():
        values[medium, "cache_" + name] = _value(value)
    if item.get("reasoning") is not None:
        if (medium, side) != ("text", "output"):
            raise ValueError("Unsupported reasoning charge")
        values["reasoning", "output"] = _value(item["reasoning"])
    return values


def _unit(item: dict[str, Any]) -> list[Rate]:
    medium, side = item["modality"], item["direction"]
    if item.keys() - {
        "modality",
        "direction",
        "unit",
        "quantity",
        "price",
        "cache",
        "reasoning",
        "overrides",
        "source",
    }:
        raise ValueError("Unsupported charge")
    if (medium, side, item["unit"], item["quantity"]) == (
        "web_search",
        "request",
        "search",
        1000,
    ):
        if (
            item.get("cache")
            or item.get("overrides")
            or item.get("reasoning") is not None
        ):
            raise ValueError("Variable search charge")
        return [rate("request", amount(_value(item["price"])), medium, "search")]
    if (
        medium not in {"text", "image", "audio", "video"}
        or side not in {"input", "output"}
        or item["unit"] != "token"
        or item["quantity"] != 1_000_000
    ):
        raise ValueError("Unsupported billing unit")
    base = _components(item, medium, side)
    steps: list[tuple[int, dict[tuple[str, str], Decimal]]] = []
    for override in item.get("overrides", []):
        when = override["when"]
        if (
            override.keys() - {"when", "price", "cache", "reasoning"}
            or when.keys() != {"context"}
            or when["context"].keys() not in ({"gt"}, {"gte"})
        ):
            raise ValueError("Unsupported price condition")
        values = _components(override, medium, side)
        if values.keys() != base.keys():
            raise ValueError("Incomplete context tariff")
        op, size = next(iter(when["context"].items()))
        if type(size) is not int:
            raise ValueError("Invalid context threshold")
        steps.append((size - 1 if op == "gte" else size, values))
    return [
        row
        for key, price in base.items()
        for row in context_rates(
            key[1], price, [(size, v[key]) for size, v in steps], key[0]
        )
    ]


def _groups(rows: list[Rate]) -> dict[tuple[str, str], list[Rate]]:
    groups: dict[tuple[str, str], list[Rate]] = {}
    for row in rows:
        groups.setdefault((row["medium"], row["direction"]), []).append(row)
    return groups


def _schedule(summary: list[Rate], units: list[dict[str, Any]]) -> list[Rate]:
    # A direct provider may supply only the text table, with the directory
    # adding prices for other modalities. Two text tables must agree.
    selected = _groups(summary)
    details: dict[tuple[str, str], list[Rate]] = {}
    for item in units:
        charges = _groups(_unit(item))
        if charges.keys() & details.keys():
            raise ValueError("Duplicate catalog charge")
        details.update(charges)
    text = {key for key in details if key[0] in ("text", "reasoning")}
    if text and text != {key for key in selected if key[0] in ("text", "reasoning")}:
        raise ValueError("Incomplete detailed text rates")
    for key, schedule in details.items():
        if key in selected and selected[key] != schedule:
            # An inclusive (>=) boundary can be absent from the summary.
            # Only expand a flat charge if its base agrees with the tariff.
            base = {k: v for k, v in schedule[0].items() if k != "max_context"}
            if selected[key] != [base]:
                raise ValueError("Inconsistent token schedules")
        selected[key] = schedule
    return [row for group in selected.values() for row in group]


def _variant(rule: dict[str, Any], rows: list[Rate]) -> Block:
    if rule.keys() != {"when", "factor"}:
        raise ValueError("Unsupported rate modifier")
    when = rule["when"]
    if when == {"batch": {"equals": True}} and when["batch"]["equals"] is True:
        tier = "batch"
    else:
        tier = when["service_tier"]["equals"]
        if when != {"service_tier": {"equals": tier}} or tier not in {
            "priority",
            "scale",
            "flex",
            "fast",
            "ultrafast",
        }:
            raise ValueError("Unsupported rate multiplier")
    factor = rule["factor"]
    if isinstance(factor, dict) and (
        not factor or factor.keys() - {row["medium"] for row in rows}
    ):
        raise ValueError("Unknown multiplier unit")
    variants = []
    for row in rows:
        medium = "text" if row["medium"] == "reasoning" else row["medium"]
        value = factor.get(medium, "1") if isinstance(factor, dict) else factor
        multiple = (
            _value(str(value)) if type(value) in (int, Decimal) else _value(value)
        )
        if not multiple:
            raise ValueError("Invalid rate multiplier")
        adjusted = Decimal(str(row["usd"])) * multiple
        variants.append({**row, "usd": amount(_value(str(adjusted)))})
    return {"tier": tier, "rates": variants}


def _tariff(row: dict[str, Any]) -> dict[str, Any]:
    details: dict[str, Any] = row.get("details") or {}
    if row.get("current_rates") or row.get("applied_rules"):
        raise ValueError("Request-specific prices")
    tariff = row.get("tariff")
    if tariff is None:
        return details
    if (
        details.get("rates")
        or details.get("multipliers")
        or tariff.keys() - {"rates", "multipliers", "notes"}
        or not tariff["rates"]
    ):
        raise ValueError("Unsupported or ambiguous tariff")
    return dict(tariff)


def token_blocks(row: dict[str, Any]) -> list[Block]:
    operation = row.get("model_type")
    if (
        operation not in ("chat", "embedding", "decision")
        or row.get("outputs") != (["decision"] if operation == "decision" else ["text"])
        or not (prices := row.get("prices"))
        or row["status"] in {"retired", "missing"}
    ):
        return []
    try:
        details = _tariff(row)
        rows = _schedule(_summary(prices), details.get("rates", []))
        if not complete(row["provider"], rows):
            return []
        if not any(r["usd"] for r in rows) and not (
            row["provider"] == "openrouter" and row["upstream_id"].endswith(":free")
        ):
            return []
        if operation == "embedding" and any(
            r["direction"] == "output" and r["usd"] != 0 for r in rows
        ):
            return []
        multipliers = details.get("multipliers", [])
        if len(rows) * (1 + len(multipliers)) > 96:
            return []
        variants = [_variant(rule, rows) for rule in multipliers]
        if len({v["tier"] for v in variants}) != len(variants):
            return []
        return [{"operation": operation, "rates": rows}, *variants]
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return []

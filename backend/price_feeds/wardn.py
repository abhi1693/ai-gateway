"""Only import catalog tariffs that the gateway can quote and settle exactly."""

from decimal import Decimal
from typing import Any

from costs.rates import decimal

from .rates import Block, Rate, amount, complete, context_rates, rate

MAX_ROWS = 96
OUTPUTS = {
    "chat": (["text"],),
    "decision": (["decision"],),
    "embedding": (["embedding"], ["text"]),
    "image": (["image"],),
    "video": (["video"],),
    "speech": (["speech"], ["audio"]),
    "transcription": (["transcription"], ["text"]),
}

MODEL_FIELDS = {
    "input": ("text", "input"),
    "output": ("text", "output"),
    "cache_read": ("text", "cache_read"),
    "cache_write": ("text", "cache_write"),
    "reasoning": ("reasoning", "output"),
    "input_audio": ("audio", "input"),
    "output_audio": ("audio", "output"),
}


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
    if len(tiers) > 16 or not {"input", "output"} <= table.keys():
        raise ValueError("Incomplete token prices")
    steps = []
    for item in tiers:
        step = item.copy()
        threshold = step.pop("above_tokens")
        fields = _prices(step)
        if fields.keys() != table.keys():
            raise ValueError("Incomplete context tier")
        steps.append((threshold, fields))
    return [
        row
        for key, (medium, side) in MODEL_FIELDS.items()
        if key in table
        for row in context_rates(
            side, table[key], [(size, v[key]) for size, v in steps], medium
        )
    ]


def _cache_rates(raw: dict[str, Any]) -> dict[str, Any]:
    cache = raw.copy()
    # Storage is a separate token-hour meter, never part of call usage.
    if "storage" in cache:
        _value(cache.pop("storage"))
    # Gateway usage distinguishes reads and writes but not cache kind.
    explicit = cache.pop("explicit", None)
    if explicit is not None and explicit != cache:
        raise ValueError("Ambiguous cache price")
    if cache.keys() - {"read", "write"}:
        raise ValueError("Unsupported cache policy")
    return cache


def _components(
    item: dict[str, Any], medium: str, side: str
) -> dict[tuple[str, str], Decimal]:
    values = {(medium, side): _value(item["price"])}
    cache = _cache_rates(item.get("cache") or {})
    if cache and side != "input":
        raise ValueError("Unsupported cache policy")
    for name, value in cache.items():
        if name == "write" and isinstance(value, dict):
            if not value or value.keys() - {"5m", "1h", "30m", "12h"}:
                raise ValueError("Unknown cache duration")
            for price in value.values():
                _value(price)
            # An aggregate cache-write count does not identify its duration.
            # Leave that counter unpriced, even if only one TTL is published.
            continue
        values[medium, "cache_" + name] = _value(value)
    if item.get("reasoning") is not None:
        if (medium, side) != ("text", "output"):
            raise ValueError("Unsupported reasoning charge")
        values["reasoning", "output"] = _value(item["reasoning"])
    return values


def _tier(when: dict[str, Any]) -> str:
    if (
        when.keys() == {"batch"}
        and when["batch"].keys() == {"equals"}
        and when["batch"]["equals"] is True
    ):
        return "batch"
    tier = when["service_tier"]["equals"]
    if when != {"service_tier": {"equals": tier}} or tier not in {
        "priority",
        "scale",
        "flex",
        "fast",
        "ultrafast",
    }:
        raise ValueError("Unsupported price condition")
    return str(tier)


def _override(base: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    if change.keys() - {
        "when",
        "price",
        "cache",
        "reasoning",
        "replace_cache",
        "replace_reasoning",
    } or any(
        type(change.get(k, False)) is not bool
        for k in ("replace_cache", "replace_reasoning")
    ):
        raise ValueError("Unsupported rate override")
    result = base.copy()
    if "price" in change:
        result["price"] = change["price"]
    if change.get("replace_reasoning") or "reasoning" in change:
        result["reasoning"] = change.get("reasoning")
    cache = change.get("cache") or {}
    if not change.get("replace_cache"):
        cache = {**(base.get("cache") or {}), **cache}
    result["cache"] = cache
    return result


def _context(when: dict[str, Any]) -> int:
    context = when["context"]
    if context.keys() not in ({"gt"}, {"gte"}):
        raise ValueError("Unsupported context condition")
    op, size = next(iter(context.items()))
    if type(size) is not int:
        raise ValueError("Invalid context threshold")
    return size - 1 if op == "gte" else size


def _unit(item: dict[str, Any], tier: str | None) -> list[Rate]:
    medium, side = item["modality"], item["direction"]
    # A provider's remaining free search allowance isn't in a call receipt.
    # Omit that meter. If a search occurs, the receipt reports a missing rate.
    if (
        medium in {"web_search", "maps_search"}
        and side == "request"
        and item["unit"] in {"search", "grounded_prompt"}
        and item.keys() & {"included_daily", "included_monthly"}
    ):
        return []
    if (
        item.keys()
        - {
            "modality",
            "direction",
            "unit",
            "quantity",
            "price",
            "cache",
            "reasoning",
            "overrides",
            "source",
        }
        or type(item["quantity"]) is not int
        or ("source" in item and not isinstance(item["source"], str))
        or len(item.get("overrides", [])) > MAX_ROWS
    ):
        raise ValueError("Unsupported charge")
    if (medium, side, item["unit"], item["quantity"]) in {
        ("web_search", "request", "search", 1000),
        ("image", "input", "image", 1),
        ("image", "output", "image", 1),
        ("audio", "input", "second", 1),
        ("audio", "input", "minute", 1),
        ("audio", "input", "hour", 1),
        ("video", "output", "second", 1),
        ("text", "input", "character", 1_000_000),
    }:
        if (
            item.get("cache")
            or item.get("overrides")
            or item.get("reasoning") is not None
        ):
            raise ValueError("Variable non-token charge")
        return [rate(side, amount(_value(item["price"])), medium, item["unit"])]
    if (
        medium not in {"text", "image", "audio", "video"}
        or side not in {"input", "output"}
        or item["unit"] != "token"
        or item["quantity"] != 1_000_000
    ):
        raise ValueError("Unsupported billing unit")
    return _token_schedule(item, tier)


def _token_schedule(item: dict[str, Any], tier: str | None) -> list[Rate]:
    # Apply matching changes in publication order at each context boundary.
    changes = []
    thresholds = set()
    for change in item.get("overrides", []):
        when = change["when"].copy()
        size = _context(when) if "context" in when else None
        when.pop("context", None)
        if when and _tier(when) != tier:
            continue
        if size is not None:
            thresholds.add(size)
        elif not when:
            raise ValueError("Missing price condition")
        changes.append((size, change))
    if len(thresholds) > 16:
        raise ValueError("Too many context tiers")

    gaps: set[int] = set()

    def components(limit: int) -> dict[tuple[str, str], Decimal]:
        active = item
        selectors: list[set[str]] = []
        for size, change in changes:
            if size is not None and limit <= size:
                continue
            active = _override(active, change)
            if change.get("price") is not None:
                selectors.append(set(change["when"]))
        # Separate absolute prices for a long prompt and a service tier
        # cannot establish their combined price. Keep the other intervals.
        if selectors and set.union(*selectors) not in selectors:
            gaps.add(limit)
        return _components(active, item["modality"], item["direction"])

    base = components(0)
    steps = [(size, components(size + 1)) for size in sorted(thresholds)]
    if any(values.keys() != base.keys() for _, values in steps):
        raise ValueError("Incomplete context tariff")
    return [
        row
        for key, price in base.items()
        for row in context_rates(
            key[1], price, [(size, v[key]) for size, v in steps], key[0]
        )
        if row.get("min_context", 0) not in gaps
    ]


def _groups(rows: list[Rate]) -> dict[tuple[str, str], list[Rate]]:
    groups: dict[tuple[str, str], list[Rate]] = {}
    for row in rows:
        groups.setdefault((row["medium"], row["direction"]), []).append(row)
    return groups


def _schedule(
    summary: list[Rate], units: list[dict[str, Any]], tier: str | None = None
) -> list[Rate]:
    # A direct provider may supply only the text table, with the directory
    # adding prices for other modalities. Two text tables must agree.
    selected = _groups(summary)
    details: dict[tuple[str, str], list[Rate]] = {}
    for item in units:
        charges = _groups(_unit(item, tier))
        if charges.keys() & details.keys():
            raise ValueError("Duplicate catalog charge")
        details.update(charges)
    text = {key for key in details if key[0] in ("text", "reasoning")}
    if (
        summary
        and text
        and text != {key for key in selected if key[0] in ("text", "reasoning")}
    ):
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


def _base_charge(row: Rate) -> tuple[str, str]:
    if row["medium"] == "reasoning":
        return "text", "output"
    side = row["direction"]
    return row["medium"], "input" if side.startswith("cache_") else side


def _variant(
    rule: dict[str, Any], rows: list[Rate], independent: set[tuple[str, str]]
) -> Block:
    if rule.keys() != {"when", "factor"}:
        raise ValueError("Unsupported rate modifier")
    tier = _tier(rule["when"])
    factor = rule["factor"]
    if isinstance(factor, dict) and (
        not factor or factor.keys() - {_base_charge(row)[0] for row in rows}
    ):
        raise ValueError("Unknown multiplier unit")
    variants = []
    for row in rows:
        # A rate with its own source belongs to a separate price sheet.
        # Neither its base price nor its cache and reasoning charges inherit
        # the primary provider's multiplier.
        charge = _base_charge(row)
        if charge in independent:
            variants.append(row)
            continue
        value = factor.get(charge[0], "1") if isinstance(factor, dict) else factor
        multiple = (
            _value(str(value)) if type(value) in (int, Decimal) else _value(value)
        )
        if not multiple:
            raise ValueError("Invalid rate multiplier")
        adjusted = Decimal(str(row["usd"])) * multiple
        variants.append({**row, "usd": amount(_value(str(adjusted)))})
    return {"tier": tier, "rates": variants}


def _regional(when: dict[str, Any]) -> bool:
    # The account's default origin uses the global route. Explicit regional
    # payloads cannot use a public table (see costs.ledger.calculator).
    if when == {"not": {"region": {"equals": "global"}}}:
        return True
    if when.keys() != {"region"}:
        return False
    test = when["region"]
    if test.keys() == {"equals"}:
        regions = [test["equals"]]
    elif test.keys() == {"in"} and isinstance(test["in"], list):
        regions = test["in"]
    else:
        return False
    return bool(regions) and all(
        isinstance(r, str) and r and r != "global" for r in regions
    )


def _clock_rule(rule: dict[str, Any]) -> bool:
    for key, value in rule.items():
        if key in {"any", "all"}:
            if not value or not all(_clock_rule(child) for child in value):
                return False
        elif key == "not":
            if not _clock_rule(value):
                return False
        elif key not in {"date", "utc_days", "utc_hours", "holiday"}:
            return False
    return bool(rule)


def _resolved(item: dict[str, Any]) -> dict[str, Any]:
    # A resolved unit may retain its original modifiers as evidence.
    # Time rules are already applied. Regional and tier offers are outside
    # this global, standard price. Other conditions may affect the request.
    current = item.copy()
    for rule in current.pop("multipliers", []):
        when = rule["when"]
        if not _clock_rule(when) and not _regional(when):
            _tier(when)
    return current


def _timed_charges(rates: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    """Only a clock-dependent base price can resolve a reviewed variable rate."""
    charges = []
    for item in rates:
        changes = item.get("overrides", [])
        if not all(_clock_rule(change["when"]) for change in changes):
            continue
        if any(change.get("price") is not None for change in changes):
            charges.append((item["modality"], item["direction"], item["unit"]))
    return charges


def _tariff(row: dict[str, Any]) -> dict[str, Any]:
    details: dict[str, Any] = row.get("details") or {}
    tariff = row.get("tariff")
    if tariff is None:
        if row.get("current_rates") is not None or row.get("applied_rules"):
            raise ValueError("Unverified schedule")
        return details
    if (
        details.get("rates")
        or details.get("multipliers")
        or tariff.get("currency") != "USD"
        or tariff.keys() - {"rates", "multipliers", "notes", "currency"}
        or not tariff["rates"]
    ):
        raise ValueError("Unsupported or ambiguous tariff")
    current = row.get("current_rates")
    if current is not None or row.get("applied_rules"):
        # A shard's current_rates is the resolved standard schedule. It
        # cannot be combined with multipliers from the original price sheet.
        if (
            not current
            or not row.get("valid_until")
            or not all(_clock_rule(rule) for rule in row.get("applied_rules", []))
        ):
            raise ValueError("Unsupported current schedule")
        fields = ("modality", "direction", "unit", "quantity", "source")
        if [tuple(r.get(k) for k in fields) for r in current] != [
            tuple(r.get(k) for k in fields) for r in tariff["rates"]
        ]:
            raise ValueError("Inconsistent current rates")
        return {"rates": [_resolved(item) for item in current]}
    return {
        "rates": tariff["rates"],
        "multipliers": [
            r for r in tariff.get("multipliers", []) if not _regional(r["when"])
        ],
    }


def _overridden_tiers(units: list[dict[str, Any]]) -> set[str]:
    tiers = set()
    for item in units:
        for change in item.get("overrides", []):
            when = change["when"].copy()
            when.pop("context", None)
            if when:
                tiers.add(_tier(when))
    return tiers


def _variants(
    rows: list[Rate], units: list[dict[str, Any]], multipliers: list[dict[str, Any]]
) -> list[Block]:
    tiers = _overridden_tiers(units)
    if len(rows) * (1 + len(multipliers)) > MAX_ROWS:
        raise ValueError("Too many service tiers")
    independent = {(r["modality"], r["direction"]) for r in units if r.get("source")}
    variants = []
    for rule in multipliers:
        tier = _tier(rule["when"])
        values = rows
        if tier in tiers:
            values = _schedule([], units, tier)
            tiers.remove(tier)
        variants.append(_variant(rule, values, independent))
    for tier in sorted(tiers):
        variants.append({"tier": tier, "rates": _schedule([], units, tier)})
    if len({v["tier"] for v in variants}) != len(variants):
        raise ValueError("Ambiguous service tier")
    return variants


def _usable(row: dict[str, Any], rows: list[Rate], operation: str) -> bool:
    if not complete(row["provider"], rows, operation):
        return False
    if not any(r["usd"] for r in rows):
        return row["provider"] == "openrouter" and str(row["upstream_id"]).endswith(
            ":free"
        )
    if operation == "embedding":
        return not any(r["direction"] == "output" and r["usd"] for r in rows)
    return True


def price_blocks(row: dict[str, Any]) -> list[Block]:
    operation = row.get("model_type")
    if (
        not isinstance(operation, str)
        or row.get("outputs") not in OUTPUTS.get(operation, ())
        or row["status"] in {"retired", "missing"}
        or row.get("pricing_status") != "complete"
        or row.get("has_rates") is not True
        or row.get("missing_components")
    ):
        return []
    try:
        details = _tariff(row)
        prices = row.get("prices")
        units = details.get("rates", [])
        if len(units) > MAX_ROWS or (not prices and not row.get("tariff")):
            return []
        rows = _schedule(_summary(prices) if prices else [], units)
        if not _usable(row, rows, operation):
            return []
        variants = _variants(rows, units, details.get("multipliers", []))
        if len(rows) + sum(len(v["rates"]) for v in variants) > MAX_ROWS:
            return []
        if any(not _usable(row, v["rates"], operation) for v in variants):
            return []
        standard: Block = {"operation": operation, "rates": rows}
        if row.get("current_rates"):
            standard["timed"] = _timed_charges(row["tariff"]["rates"])
        return [standard, *variants]
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return []

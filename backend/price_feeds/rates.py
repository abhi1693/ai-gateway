"""Small, non-executable rate cards shared by public pricing adapters."""

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from catalog_sync.model_facts import reference_id
from costs.rates import decimal
from providers import BUILTINS

type Rate = dict[str, Any]
type Block = dict[str, Any]
type Entry = tuple[str, str, list[Block]]
type Part = tuple[str, str, list[Block], int, bool]

HOSTED = {p.id for p in BUILTINS if not p.local}


def media_token_fields(token: str, cached: str) -> dict[str, tuple[str, str]]:
    """Map source field names to the same billable media counters."""
    fields = {}
    for medium in ("image", "audio", "video"):
        for side in ("input", "output"):
            fields[token.format(side=side, medium=medium)] = (medium, side)
        fields[cached.format(medium=medium)] = (medium, "cache_read")
    return fields


def price_id(provider: str | None, model: str) -> str | None:
    if provider is not None and provider in HOSTED:
        return provider + "/" + reference_id(provider, model)
    return None


def amount(value: object, scale: float = 1) -> float:
    if type(value) not in (int, float, Decimal) or (n := decimal(value)) is None:
        raise ValueError("Invalid rate")
    n *= Decimal(str(scale))
    if n > 10**9 or decimal(n) is None:
        raise ValueError("Rate outside supported range")
    return float(n)


def rate(
    direction: str,
    usd: float,
    medium: str = "text",
    unit: str = "token",
    **selectors: object,
) -> Rate:
    return dict(medium=medium, direction=direction, unit=unit, usd=usd, **selectors)


def context_rates(
    direction: str,
    base: object,
    steps: Sequence[tuple[object, object]],
    medium: str = "text",
    scale: float = 1,
) -> list[Rate]:
    """The rate after a threshold applies to the whole request, including output."""
    if len(steps) > 16:
        raise ValueError("Too many context tiers")
    rows = []
    low: dict[str, int] = {}
    previous = 0
    for threshold, value in steps:
        if type(threshold) is not int or not previous < threshold < 10**10:
            raise ValueError("Invalid context threshold")
        rows.append(
            rate(
                direction,
                amount(base, scale),
                medium,
                "token",
                max_context=threshold,
                **low,
            )
        )
        base = value
        low = {"min_context": threshold + 1}
        previous = threshold
    rows.append(rate(direction, amount(base, scale), medium, "token", **low))
    return rows


def complete(provider: str, rows: list[Rate], operation: str | None = None) -> bool:
    if operation == "image":
        tokens = {(r["medium"], r["direction"]) for r in rows if r["unit"] == "token"}
        return {("text", "input"), ("image", "output")} <= tokens
    directions = {
        r["direction"] for r in rows if r["medium"] == "text" and r["unit"] == "token"
    }
    return "input" in directions and (provider == "typesafe" or "output" in directions)


def _tier_rates(blocks: list[Block]) -> dict[str | None, list[Rate]] | None:
    tiers: dict[str | None, list[Rate]] = {}
    for block in blocks:
        tier = block.get("tier")
        rows = block["rates"]
        if tier in tiers and tiers[tier] != rows:
            return None
        tiers[tier] = rows
    return tiers


def _paired_table(
    provider: str, threshold: int, parts: dict[bool, list[Block]]
) -> list[Block] | None:
    if not parts.get(False) or not parts.get(True):
        return None
    low = _tier_rates(parts[False])
    high = _tier_rates(parts[True])
    if low is None or high is None or low.keys() != high.keys():
        return None
    if not all(
        complete(provider, rows) for side in (low, high) for rows in side.values()
    ):
        return None
    table = []
    for tier, rows in low.items():
        rates = [{**r, "max_context": threshold} for r in rows]
        rates.extend({**r, "min_context": threshold + 1} for r in high[tier])
        table.append({"rates": rates, **({"tier": tier} if tier else {})})
    return table


def paired(entries: Iterable[Part]) -> Iterator[Entry]:
    """Join matching low/high records for each mode. Never emit tier IDs as models."""
    pairs: defaultdict[tuple[str, str, int], dict[bool, list[Block]]] = defaultdict(
        dict
    )
    for provider, model, table, threshold, is_high in entries:
        if not threshold:
            yield provider, model, table
        elif table:
            parts = pairs[provider, model, threshold]
            if parts.setdefault(is_high, table) != table:
                parts[is_high] = []
    for (provider, model, threshold), parts in pairs.items():
        if joined := _paired_table(provider, threshold, parts):
            yield provider, model, joined


def collect(entries: Iterable[Entry]) -> dict[str, list[Block]]:
    """Keep complete, exact keys. Conflicting aliases within one feed are ambiguous."""
    result: dict[str, list[Block] | None] = {}
    total = 0
    for provider, model, blocks in entries:
        if (
            not isinstance(model, str)
            or not 0 < len(model) <= 256
            or model == "default"
            or not model.isprintable()
            or model.split() != [model]
            or not (key := price_id(provider, model))
            or not blocks
            or not complete(provider, blocks[0]["rates"], blocks[0].get("operation"))
            or (count := sum(len(b["rates"]) for b in blocks)) > 96
        ):
            continue
        # A small wire payload can expand to many copies of the same rate
        # table through aliases. Bound the serialized snapshot as well.
        if key not in result:
            total += count
            if total > 100_000:
                raise ValueError("Oversized price table")
        if result.setdefault(key, blocks) != blocks:
            result[key] = None
    return {k: v for k, v in result.items() if v}


def _active_block(
    block: Block, day: str, seconds: int, midnight: int, expires: float
) -> tuple[bool, float]:
    if "date" in block:
        expires = min(expires, midnight + 86400)
        if day < block["date"]:
            return False, expires
    if "window" in block:
        start, end = block["window"]
        for boundary in (start, end):
            expires = min(
                expires, midnight + boundary + (86400 if seconds >= boundary else 0)
            )
        active = (
            start <= seconds < end if start < end else seconds >= start or seconds < end
        )
        if not active:
            return False, expires
    return True, expires


def _record_variant(
    block: Block,
    tier: str,
    variants: dict[tuple[str, tuple[str, str]], list[Rate]],
) -> None:
    groups: defaultdict[tuple[str, str], list[Rate]] = defaultdict(list)
    for row in block["rates"]:
        groups[row["medium"], row["direction"]].append({**row, "tier": tier})
    for key, rows in groups.items():
        variants.setdefault((tier, key), rows)


def effective(
    blocks: list[Block], now: float, expires: float
) -> tuple[list[Rate], float]:
    """Select the last active standard table and first matching variant per unit."""
    if len(blocks) == 1 and not any(
        key in blocks[0] for key in ("date", "window", "tier")
    ):
        return blocks[0]["rates"], expires
    stamp = datetime.fromtimestamp(now, UTC)
    day = stamp.date().isoformat()
    seconds = int(now) % 86400
    midnight = int(now) - seconds
    standard: list[Rate] = []
    variants: dict[tuple[str, tuple[str, str]], list[Rate]] = {}
    for block in blocks:
        active, expires = _active_block(block, day, seconds, midnight, expires)
        if not active:
            continue
        if tier := block.get("tier"):
            _record_variant(block, tier, variants)
        else:
            standard = block["rates"]
    return standard + [r for rows in variants.values() for r in rows], expires

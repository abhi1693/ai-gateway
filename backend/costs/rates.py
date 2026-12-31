"""Monetary precision, rate snapshots and selector precedence."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from decimal import ROUND_CEILING, Decimal, InvalidOperation, localcontext
from itertools import combinations
from typing import TYPE_CHECKING, Any, overload

if TYPE_CHECKING:
    from model_registry.resolve import Contract
    from model_registry.schema import Price

type Rate = dict[str, Any]
type Prices = dict[tuple[str, str], Rate | None]


ZERO = Decimal(0)
UNIT = Decimal("0.000000000001")
DIVISOR = {"token": 1_000_000, "character": 1_000_000, "search": 1000}
SECONDS_PER_UNIT = {"hour": 3600, "minute": 60, "second": 1}
PRICE_FIELDS = ("input", "output", "cache_read", "cache_write", "request")
REVIEW_TTL = 30 * 86400
COMPLETE = {"reported", "estimated", "free"}
NON_METERED = {"local", "subscription"}


def decimal(value: object) -> Decimal | None:
    if type(value) not in (int, float, str, Decimal) or len(str(value)) > 64:
        return None
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 <= n <= 10**12 and (not n or n >= UNIT):
            return n if n else ZERO
    except (ValueError, InvalidOperation):
        pass
    return None


def image_megapixels(size: object) -> Decimal | None:
    """Use the same positive dimensions for admission and final billing."""
    if not isinstance(size, str) or not re.fullmatch(
        r"(?a)[1-9]\d{0,4}x[1-9]\d{0,4}", size
    ):
        return None
    width, height = map(int, size.split("x"))
    return Decimal(width * height) / 1_000_000


def rate_amount(value: object) -> Decimal:
    """Arithmetic requires an already validated rate. Never price missing data as zero."""
    amount = decimal(value)
    if amount is None:
        raise ValueError("Invalid rate amount")
    return amount


def usd(value: Decimal, *, upper: bool = False) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 40
        return value.quantize(UNIT, rounding=ROUND_CEILING if upper else ctx.rounding)


@overload
def money(value: Decimal | int) -> str: ...
@overload
def money(value: None) -> None: ...
def money(value: Decimal | int | None) -> str | None:
    return format(value, "f") if value is not None else None


def private_rates(override: dict[str, Any]) -> dict[str, Any]:
    return {
        "values": override,
        "sources": dict.fromkeys(override, "Override"),
        "overrides": override,
    }


def reviewed_rates(contract: Contract | None, at: float) -> tuple[Rate, ...]:
    if contract and contract.reviewed + REVIEW_TTL > at:
        return contract.prices
    return ()


def _provider_rates(
    contract: Contract | None, insight: dict[str, Any]
) -> Iterable[Rate]:
    public = insight.get("public_prices")
    for direction in PRICE_FIELDS:
        key = direction + "_usd"
        source = insight.get("sources", {}).get(key)
        value = insight.get("values", {}).get(key)
        if (
            value is None
            or source in insight.get("stale", ())
            or (public and source == public["source"])
            or (source == "Registry" and contract)
        ):
            continue
        if decimal(value) is not None:
            yield {
                "medium": "text",
                "direction": direction,
                "unit": "request" if direction == "request" else "token",
                "usd": value,
                "source": source or "Provider",
                "checked": insight.get("times", {}).get(source),
            }


def price_book(
    contract: Contract | None,
    insight: dict[str, Any],
    at: float,
    operation: str | None = None,
) -> list[Rate]:
    """Keep a small, immutable copy. Stale/missing metadata grants no rate."""
    rows = [
        {**r, "source": "Registry", "checked": contract.reviewed}
        for r in reviewed_rates(contract, at)
        if contract is not None
    ]
    primary = insight.get("public_prices")
    for public in (primary, *insight.get("tier_prices", ())):
        if (
            not public
            or at >= public["expires"]
            or public["source"] in insight.get("stale", ())
            or (
                operation
                and public.get("operation")
                and public["operation"] != operation
            )
        ):
            continue
        source = public["source"]
        for r in public["rates"]:
            snapshot = {**r, "source": source, "checked": insight["times"][source]}
            if r.get("tier"):
                snapshot["variant"] = True
                if primary and primary is not public:
                    snapshot["replaces"] = primary["source"]
            rows.append(snapshot)
    rows.extend(_provider_rates(contract, insight))
    rows.extend(
        {**r, "source": "Override", "checked": insight.get("times", {}).get("Override")}
        for r in (insight.get("overrides") or {}).get("rates") or []
    )
    return rows


# Order determines which missing option a quote reports first.
OPTION_SELECTORS = ("tier", "quality", "resolution")
SELECTORS = ("starts", "ends", "min_context", "max_context", *OPTION_SELECTORS)


def in_range(rate: Rate, day: str, inputs: int | None) -> bool:
    if (rate.get("starts") or "") > day or (rate.get("ends") and rate["ends"] <= day):
        return False
    low, high = rate.get("min_context"), rate.get("max_context")
    if low is not None and (inputs is None or inputs < low):
        return False
    return high is None or (inputs is not None and inputs <= high)


def applies(rate: Rate, day: str, inputs: int | None, options: dict[str, Any]) -> bool:
    return in_range(rate, day, inputs) and all(
        not rate.get(key) or rate[key] == options.get(key) for key in OPTION_SELECTORS
    )


TOKEN_UNITS = {"input": ("token",), "output": ("token",), "cache_read": ("token",)}
TIME_UNITS = tuple(SECONDS_PER_UNIT)
PRIVATE_UNITS: dict[str, dict[str, tuple[str, ...]]] = {
    "text": {**TOKEN_UNITS, "cache_write": ("token",), "request": ("request",)},
    "image": {
        **TOKEN_UNITS,
        "input": ("token", "image"),
        "output": ("token", "image", "megapixel"),
        "request": ("request", "image"),
    },
    "audio": {**TOKEN_UNITS, "output": ("token", *TIME_UNITS)},
    "video": {**TOKEN_UNITS, "output": TIME_UNITS, "request": ("request",)},
    "reasoning": {"output": ("token",)},
    "web_search": {"request": ("search",)},
    "container": {"request": ("request",)},
}


def specificity(r: Rate) -> int:
    return sum(r.get(k) is not None for k in SELECTORS)


def overlap(a: Rate, b: Rate) -> bool:
    if any(a.get(k) and b.get(k) and a[k] != b[k] for k in OPTION_SELECTORS):
        return False
    for low, high in ((a, b), (b, a)):
        if low.get("starts") and high.get("ends") and low["starts"] >= high["ends"]:
            return False
        if (
            low.get("min_context") is not None
            and high.get("max_context") is not None
            and low["min_context"] > high["max_context"]
        ):
            return False
    return True


def _conflict(a: Rate, b: Rate) -> bool:
    if a["medium"] != b["medium"]:
        return False
    if a["direction"] == b["direction"]:
        return specificity(a) == specificity(b) and overlap(a, b)
    # Request and output prices would charge for the same generated media.
    return (
        a["medium"] in ("image", "video")
        and {a["direction"], b["direction"]} == {"request", "output"}
        and overlap(a, b)
    )


def valid_private_rates(prices: Iterable[Price]) -> bool:
    rows = []
    for price in prices:
        units = PRIVATE_UNITS[price.medium].get(price.direction, ())
        if price.variable or price.unit not in units:
            return False
        rows.append(price.model_dump(exclude_none=True))
    return not any(_conflict(a, b) for a, b in combinations(rows, 2))


# Synced feeds rank between reviewed registry prices and OpenRouter.
_SOURCE_PRIORITY = {"Registry": 0, "OpenRouter": 2, "Provider": 3, "Override": 4}


def rates_for(
    rows: Sequence[Rate], day: str, inputs: int | None, options: dict[str, Any]
) -> Prices:
    """A more specific selector wins within a source. Fail closed on ambiguity."""
    rates: Prices = {}
    order: dict[tuple[str, str], tuple[int, int]] = {}
    # A published tier replaces a whole unit's schedule. If the provider
    # omits a long-context price, don't silently apply the standard tier.
    replaced = {
        (r["source"], r["medium"], r["direction"])
        for r in rows
        if r.get("variant") and r.get("tier") == options.get("tier")
    }
    # A separately sourced tier replaces the whole standard public table,
    # including its context selectors. Private and provider evidence still win.
    superseded = {
        r["replaces"]
        for r in rows
        if "replaces" in r and r.get("tier") == options.get("tier")
    }
    for r in rows:
        if r["source"] in superseded or not applies(r, day, inputs, options):
            continue
        key = (r["medium"], r["direction"])
        if not r.get("variant") and (r["source"], *key) in replaced:
            continue
        weight = (_SOURCE_PRIORITY.get(r["source"], 1), specificity(r))
        previous = order.get(key)
        if previous is not None and weight < previous:
            continue
        order[key] = weight
        # A tie or an unusable winning rate must block lower-priority fallbacks.
        if weight == previous or r.get("variable") or decimal(r.get("usd")) is None:
            rates[key] = None
        else:
            rates[key] = r
    return rates


# Receipt keys are persisted. Only the image count uses a plural name.
MEDIA_COUNTS = {"image": "images", "audio": "audio", "video": "video"}


def token_sides(operation: str, prices: Prices) -> tuple[str, ...]:
    # A decision can be input-only. An ambiguous output rate still needs checking.
    input_only = operation == "embedding" or (
        operation == "decision" and ("text", "output") not in prices
    )
    return ("input",) if input_only else ("input", "output")

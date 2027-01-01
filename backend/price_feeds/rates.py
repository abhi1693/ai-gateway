"""Small, non-executable rate cards for the Wardn catalog."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from catalog_sync.model_facts import reference_id
from costs.rates import decimal
from providers import BUILTINS

type Rate = dict[str, Any]
type Block = dict[str, Any]
HOSTED = {p.id for p in BUILTINS if not p.local}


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


def complete(provider: str, rows: list[Rate], operation: str) -> bool:
    charges = {(r["medium"], r["direction"], r["unit"]) for r in rows}
    if operation == "speech":
        return charges == {("text", "input", "character")}
    if operation == "transcription":
        return (
            len(charges) == 1
            and ("audio", "input", rows[0]["unit"]) in charges
            and rows[0]["unit"] in ("second", "minute", "hour")
        )
    if operation == "video":
        return charges == {("video", "output", "second")}
    if operation == "image":
        return ("image", "output", "image") in charges and charges <= {
            ("image", "output", "image"),
            ("image", "input", "image"),
        }
    if any(unit not in ("token", "image", "search") for _, _, unit in charges):
        return False
    return ("text", "input", "token") in charges and (
        operation == "embedding"
        or (operation == "decision" and provider == "typesafe")
        or ("text", "output", "token") in charges
    )

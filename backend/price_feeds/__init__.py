"""Select an operation-specific, unexpired Wardn rate table."""

from collections.abc import Sequence
from typing import Any

from catalog_sync import public_models

from .rates import Block


def covers_variable_prices(standard: Block, reviewed: Sequence[dict[str, Any]]) -> bool:
    # Match the exact charge for both context tiers and time-limited prices.
    # A deadline alone could describe a review or retirement.
    covered = {
        (r["medium"], r["direction"], r["unit"])
        for r in standard["rates"]
        if "max_context" in r
    }
    covered.update(tuple(charge) for charge in standard.get("timed", []))
    return all(
        (r.get("medium", "text"), r["direction"], r.get("unit", "token")) in covered
        for r in reviewed
        if r.get("variable")
    )


def select_prices(
    reference: public_models.Reference,
    now: float,
    reviewed: Sequence[dict[str, Any]] = (),
    *,
    operation: str = "chat",
) -> dict[str, Any] | None:
    if not reference.blocks or now >= reference.price_expires:
        return None
    standard, *tiers = reference.blocks
    if standard["operation"] != operation or not covers_variable_prices(
        standard, reviewed
    ):
        return None
    rates = [*standard["rates"]]
    for tier in tiers:
        rates.extend({**r, "tier": tier["tier"]} for r in tier["rates"])
    return {
        "source": public_models.SOURCE,
        "rates": rates,
        "expires": reference.price_expires,
        "operation": operation,
    }

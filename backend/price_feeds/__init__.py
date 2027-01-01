"""Select an operation-specific, unexpired Wardn rate table."""

from collections.abc import Sequence
from typing import Any

from catalog_sync import public_models

from .rates import Rate


def covers_variable_prices(
    rates: list[Rate], reviewed: Sequence[dict[str, Any]]
) -> bool:
    # A context tier on a different unit (e.g. cached input) cannot
    # establish the price of a variable output token.
    tiered = {
        (r["medium"], r["direction"], r["unit"])
        for r in rates
        if "max_context" in r and "tier" not in r
    }
    return all(
        (r.get("medium", "text"), r["direction"], r.get("unit", "token")) in tiered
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
        standard["rates"], reviewed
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

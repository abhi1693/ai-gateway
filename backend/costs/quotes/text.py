from __future__ import annotations

from decimal import Decimal
from itertools import product

from ..rates import DIVISOR, ZERO, Prices, rate_amount, token_sides
from .base import QuoteStrategy, Unavailable

_EXTRA_TOKEN_RATES = {
    "input": (("text", "cache_read"), ("text", "cache_write")),
    "output": (("reasoning", "output"),),
}


class TextQuote(QuoteStrategy):
    def bound(
        self,
        inputs: int,
        outputs: int,
        tiers: set[str | None],
        require_cache_write: bool,
    ) -> Decimal:
        # Any threshold along the input interval can change the cost of all tokens.
        points = {0, inputs}
        for rate in self.rates:
            for k in ("max_context", "min_context"):
                if (n := rate.get(k)) is not None:
                    points.update(x for x in (n - 1, n, n + 1) if 0 <= x <= inputs)
        upper = ZERO
        for n, tier in product(points, tiers):
            prices = self.prices(n, tier)
            total = self._text_cost(prices, n, outputs, require_cache_write)
            upper = max(total, upper)
        return upper

    def _text_cost(
        self, prices: Prices, inputs: int, outputs: int, require_cache_write: bool
    ) -> Decimal:
        if require_cache_write:
            # An explicit write needs priced reads and writes in every
            # applicable tier, even if the ordinary text price is known.
            for name in ("input", "cache_write", "cache_read"):
                rate = prices.get(("text", name))
                if (
                    not rate
                    or rate.get("source") in (None, "Override")
                    or rate["unit"] != "token"
                ):
                    raise Unavailable("missing_cache_price")
        total = ZERO
        for direction in token_sides(self.operation, prices):
            quantity = inputs if direction == "input" else outputs
            token_rate = self._max_token_rate(prices, direction)
            total += token_rate * quantity / DIVISOR["token"]
        if ("text", "request") in prices:
            fixed = prices["text", "request"]
            if not fixed or fixed["unit"] != "request":
                raise Unavailable("variable_rate")
            total += rate_amount(fixed["usd"])
        return total

    def _max_token_rate(self, prices: Prices, direction: str) -> Decimal:
        key = ("text", direction)
        if key not in prices:
            if not any(("text", k) in prices for k in ("input", "output")):
                raise Unavailable("missing_prices")
            raise Unavailable(f"missing_{direction}_price")
        rates = [prices[key]]
        rates.extend(prices[k] for k in _EXTRA_TOKEN_RATES[direction] if k in prices)
        if any(not rate or rate["unit"] != "token" for rate in rates):
            raise Unavailable("variable_rate")
        return max(rate_amount(rate["usd"]) for rate in rates if rate is not None)

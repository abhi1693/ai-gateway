"""Conservative upper bounds for admission and budget reservations."""

import re
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import product

from .rates import (
    DIVISOR,
    NON_METERED,
    OPTION_SELECTORS,
    SECONDS_PER_UNIT,
    ZERO,
    decimal,
    in_range,
    rates_for,
    token_sides,
    usd,
)

_EXTRA_TOKEN_RATES = {
    "input": (("text", "cache_read"), ("text", "cache_write")),
    "output": (("reasoning", "output"),),
}


@dataclass
class QuoteCalculator:
    channel: str
    provider: str | None
    operation: str
    rates: list
    options: dict
    day: str
    issue: str | None = field(default=None, init=False)

    def unavailable(self, issue):
        self.issue = issue

    def quote(self, inputs, outputs, *, unbounded=False, require_cache_write=False):
        """Upper estimate for bounded operations. Never quote unmeasured tools."""
        self.issue = None
        if self.channel in NON_METERED:
            return ZERO
        if issue := self._quote_issue(inputs, outputs, unbounded):
            return self.unavailable(issue)
        tiers = self._quote_tiers(inputs)
        if tiers is None:
            return None
        if self.operation == "image" and self.options.get("native_image"):
            return self._quote_image(inputs)
        if self.operation == "video":
            return self._quote_video(inputs)
        if self.operation in ("audio", "image"):
            return self.unavailable(self.operation + "_output")
        if self.options.get("images"):
            return self.unavailable("image_input")
        if self.operation not in ("chat", "decision"):
            return self.unavailable(None)
        return self._quote_text(inputs, outputs, tiers, require_cache_write)

    def _quote_issue(self, inputs, outputs, unbounded):
        o = self.options
        if (
            type(outputs) is not int
            or outputs < 0
            or type(inputs) is not int
            or inputs < 0
        ):
            return "output_limit"
        for key in ("search", "audio", "video", "hosted", "external_billing"):
            if o.get(key):
                return "media_input" if key in ("audio", "video") else key
        if unbounded:
            return "codex"
        return None

    def _quote_tiers(self, inputs):
        o = self.options
        # Synced variants have a standard fallback. Bound every published
        # tier if the provider can choose one. Private selectors and automatic
        # media sizes still need explicit values.
        tiers = {None}
        for r in self.rates:
            if (
                self.operation in ("chat", "decision")
                and o.get("tier") in (None, "auto")
                and r.get("variant")
            ):
                tiers.add(r["tier"])
                continue
            if in_range(r, self.day, inputs):
                for key in OPTION_SELECTORS:
                    if r.get(key) and o.get(key) in (None, "auto"):
                        return self.unavailable(key)
        return tiers

    def _quote_image(self, inputs):
        o = self.options
        # One output and a known number of inputs. Token-priced images have no bound here.
        prices = rates_for(self.rates, self.day, inputs, o)
        rate = prices.get(("image", "output")) or prices.get(("image", "request"))
        if (
            not rate
            or rate["unit"] not in ("image", "request", "megapixel")
            or any(k[0] == "text" for k in prices)
        ):
            return self.unavailable("image_output")
        price = decimal(rate["usd"])
        if rate["unit"] == "megapixel":
            size = o.get("resolution", "")
            if not re.fullmatch(r"[1-9][0-9]{0,4}x[1-9][0-9]{0,4}", size):
                return self.unavailable("resolution")
            w, h = map(int, size.split("x"))
            price *= Decimal(w * h) / 1_000_000
        if count := o.get("images"):
            source = prices.get(("image", "input"))
            if not source or source["unit"] != "image":
                return self.unavailable("image_input")
            price += decimal(source["usd"]) * count
        return usd(price, upper=True)

    def _quote_video(self, inputs):
        o = self.options
        prices = rates_for(self.rates, self.day, inputs, o)
        rate = prices.get(("video", "output")) or prices.get(("video", "request"))
        if not rate or o.get("images") or any(k[0] == "text" for k in prices):
            return self.unavailable("video_output")
        scale = SECONDS_PER_UNIT.get(rate["unit"])
        if scale and o.get("duration"):
            return usd(decimal(rate["usd"]) * o["duration"] / scale, upper=True)
        if rate["unit"] == "request":
            return usd(decimal(rate["usd"]), upper=True)
        return self.unavailable("duration" if scale else "video_output")

    def _quote_text(self, inputs, outputs, tiers, require_cache_write):
        o = self.options
        # Any threshold along the input interval can change the cost of all tokens.
        points = {0, inputs}
        for rate in self.rates:
            for k in ("max_context", "min_context"):
                if (n := rate.get(k)) is not None:
                    points.update(x for x in (n - 1, n, n + 1) if 0 <= x <= inputs)
        upper = ZERO
        for n, tier in product(points, tiers):
            options = {**o, "tier": tier} if tier else o
            prices = rates_for(self.rates, self.day, n, options)
            total = self._text_cost(prices, n, outputs, require_cache_write)
            if total is None:
                return None
            upper = max(total, upper)
        return usd(upper, upper=True)

    def _text_cost(self, prices, inputs, outputs, require_cache_write):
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
                    return self.unavailable("missing_cache_price")
        total = ZERO
        for direction in token_sides(self.operation, prices):
            quantity = inputs if direction == "input" else outputs
            rate = self._max_token_rate(prices, direction)
            if rate is None:
                return None
            total += rate * quantity / DIVISOR["token"]
        if ("text", "request") in prices:
            fixed = prices["text", "request"]
            if not fixed or fixed["unit"] != "request":
                return self.unavailable("variable_rate")
            total += decimal(fixed["usd"])
        return total

    def _max_token_rate(self, prices, direction):
        key = ("text", direction)
        if key not in prices:
            if not any(("text", k) in prices for k in ("input", "output")):
                return self.unavailable("missing_prices")
            return self.unavailable(f"missing_{direction}_price")
        rates = [prices[key]]
        rates.extend(prices[k] for k in _EXTRA_TOKEN_RATES[direction] if k in prices)
        if any(not rate or rate["unit"] != "token" for rate in rates):
            return self.unavailable("variable_rate")
        return max(decimal(rate["usd"]) for rate in rates)

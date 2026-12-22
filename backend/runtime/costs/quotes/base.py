"""Strategies return unrounded bounds or explain why no safe bound exists."""

from abc import ABC, abstractmethod

from ..rates import rates_for


class Unavailable(Exception):
    """A quote cannot be bounded with the available usage and rates."""

    def __init__(self, issue: str | None):
        super().__init__(issue)
        self.issue = issue


class QuoteStrategy(ABC):
    def __init__(self, calculator):
        self.operation = calculator.operation
        self.options = calculator.options
        self.rates = calculator.rates
        self.day = calculator.day

    def prices(self, inputs, tier=None):
        options = {**self.options, "tier": tier} if tier else self.options
        return rates_for(self.rates, self.day, inputs, options)

    @abstractmethod
    def bound(self, inputs, outputs, tiers, require_cache_write):
        """Compute the maximum charge for the admitted request."""


class MediaQuote(QuoteStrategy):
    def bound(self, inputs, outputs, tiers, require_cache_write):
        prices = self.prices(inputs)
        rate = prices.get((self.operation, "output")) or prices.get(
            (self.operation, "request")
        )
        if not rate or any(medium == "text" for medium, _ in prices):
            raise Unavailable(self.operation + "_output")
        return self.media_cost(rate, prices)

    @abstractmethod
    def media_cost(self, rate, prices):
        """Price one media generation using its effective rates."""

"""Strategies return unrounded bounds or explain why no safe bound exists."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import TYPE_CHECKING

from ..rates import Prices, Rate, rates_for

if TYPE_CHECKING:
    from . import QuoteCalculator


class Unavailable(Exception):
    """A quote cannot be bounded with the available usage and rates."""

    def __init__(self, issue: str | None) -> None:
        super().__init__(issue)
        self.issue = issue


class QuoteStrategy(ABC):
    def __init__(self, calculator: QuoteCalculator) -> None:
        self.operation = calculator.operation
        self.options = calculator.options
        self.rates = calculator.rates
        self.day = calculator.day

    def prices(self, inputs: int, tier: str | None = None) -> Prices:
        options = {**self.options, "tier": tier} if tier else self.options
        return rates_for(self.rates, self.day, inputs, options)

    @abstractmethod
    def bound(
        self,
        inputs: int,
        outputs: int,
        tiers: set[str | None],
        require_cache_write: bool,
    ) -> Decimal:
        """Compute the maximum charge for the admitted request."""


class MediaQuote(QuoteStrategy):
    def bound(
        self,
        inputs: int,
        outputs: int,
        tiers: set[str | None],
        require_cache_write: bool,
    ) -> Decimal:
        prices = self.prices(inputs)
        rate = prices.get((self.operation, "output")) or prices.get(
            (self.operation, "request")
        )
        if not rate or any(medium == "text" for medium, _ in prices):
            raise Unavailable(self.operation + "_output")
        return self.media_cost(rate, prices)

    @abstractmethod
    def media_cost(self, rate: Rate, prices: Prices) -> Decimal:
        """Price one media generation using its effective rates."""

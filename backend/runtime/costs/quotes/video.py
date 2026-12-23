from __future__ import annotations

from decimal import Decimal

from ..rates import SECONDS_PER_UNIT, Prices, Rate, rate_amount
from .base import MediaQuote, Unavailable


class VideoQuote(MediaQuote):
    def media_cost(self, rate: Rate, prices: Prices) -> Decimal:
        if self.options.get("images"):
            raise Unavailable("video_output")
        if rate["unit"] == "request":
            return rate_amount(rate["usd"])
        scale = SECONDS_PER_UNIT.get(rate["unit"])
        if not scale:
            raise Unavailable("video_output")
        duration: int | None = self.options.get("duration")
        if not duration:
            raise Unavailable("duration")
        return rate_amount(rate["usd"]) * duration / scale

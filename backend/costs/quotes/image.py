from __future__ import annotations

from decimal import Decimal

from ..rates import Prices, Rate, image_megapixels, rate_amount
from .base import MediaQuote, Unavailable


class ImageQuote(MediaQuote):
    def media_cost(self, rate: Rate, prices: Prices) -> Decimal:
        if rate["unit"] not in ("image", "request", "megapixel"):
            raise Unavailable("image_output")
        price = rate_amount(rate["usd"])
        if rate["unit"] == "megapixel":
            megapixels = image_megapixels(self.options.get("resolution"))
            if megapixels is None:
                raise Unavailable("resolution")
            price *= megapixels
        if count := self.options.get("images"):
            source = prices.get(("image", "input"))
            if not source or source["unit"] != "image":
                raise Unavailable("image_input")
            price += rate_amount(source["usd"]) * count
        return price

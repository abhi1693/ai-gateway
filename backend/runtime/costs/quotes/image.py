from __future__ import annotations

import re
from decimal import Decimal

from ..rates import Prices, Rate, rate_amount
from .base import MediaQuote, Unavailable


class ImageQuote(MediaQuote):
    def media_cost(self, rate: Rate, prices: Prices) -> Decimal:
        if rate["unit"] not in ("image", "request", "megapixel"):
            raise Unavailable("image_output")
        price = rate_amount(rate["usd"])
        if rate["unit"] == "megapixel":
            size = self.options.get("resolution", "")
            if not re.fullmatch(r"[1-9][0-9]{0,4}x[1-9][0-9]{0,4}", size):
                raise Unavailable("resolution")
            w, h = map(int, size.split("x"))
            price *= Decimal(w * h) / 1_000_000
        if count := self.options.get("images"):
            source = prices.get(("image", "input"))
            if not source or source["unit"] != "image":
                raise Unavailable("image_input")
            price += rate_amount(source["usd"]) * count
        return price

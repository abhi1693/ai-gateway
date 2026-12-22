"""Itemized charges from observed usage and effective rates."""

import re
from dataclasses import dataclass, field
from decimal import Decimal

from .rates import (
    DIVISOR,
    MEDIA_COUNTS,
    SECONDS_PER_UNIT,
    ZERO,
    decimal,
    money,
    rates_for,
    token_sides,
    usd,
)


@dataclass
class Receipt:
    state: str
    amount: Decimal | None
    details: dict
    savings: Decimal | None = None

    def summary(self):
        return {
            "state": self.state,
            "usd": money(self.amount),
            "basis": self.details.get("basis"),
            "reason": self.details.get("reason"),
        }


def estimate(operation, details, interrupted):
    units = details["units"]
    options = details["options"]
    prices = rates_for(details["rates"], details["day"], units.get("input"), options)
    charges = _UsageCharges(prices, operation, options, units)
    charges.add_tokens()
    charges.add_requests_and_media()
    return charges.receipt(details, interrupted)


@dataclass
class _UsageCharges:
    """Accumulate one receipt at full precision, rounding only for display and settlement."""

    prices: dict
    operation: str
    options: dict
    units: dict
    lines: list = field(default_factory=list, init=False)
    missing: list = field(default_factory=list, init=False)
    total: Decimal = field(default=ZERO, init=False)
    savings: Decimal | None = field(default=None, init=False)

    def add(self, medium, direction, n, unit="token"):
        if n == 0:
            return
        rate = self.prices.get((medium, direction))
        label = medium + " " + direction.replace("_", " ")
        if n is None or n < 0:
            self.missing.append("Missing " + label + " quantity")
            return
        if not rate or rate["unit"] != unit:
            self.missing.append("Missing " + label + " rate")
            return
        charge = Decimal(n) * decimal(rate["usd"]) / DIVISOR.get(unit, 1)
        self.total += charge
        self.lines.append(
            {
                "item": label,
                "unit": unit,
                "quantity": str(n),
                "rate": str(rate["usd"]),
                "usd": money(usd(charge)),
                "source": rate["source"],
                "checked": rate.get("checked"),
            }
        )

    def duration(self, medium, side, seconds):
        rate = self.prices.get((medium, side))
        unit = rate["unit"] if rate else "second"
        scale = SECONDS_PER_UNIT.get(unit)
        self.add(
            medium,
            side,
            Decimal(seconds) / scale if scale and seconds is not None else None,
            unit,
        )

    def picture(self, side, n):
        rate = self.prices.get(("image", side))
        if not rate and side == "output" and ("image", "request") in self.prices:
            side = "request"
            rate = self.prices.get(("image", side))
        if rate and rate["unit"] == "megapixel":
            size = self.options.get("resolution", "")
            if re.fullmatch(r"[0-9]{1,5}x[0-9]{1,5}", size) and side != "input" and n:
                w, h = map(int, size.split("x"))
                self.add("image", side, Decimal(w * h * n) / 1_000_000, "megapixel")
            else:
                self.missing.append("Missing image dimensions")
        elif rate and rate["unit"] == "request":
            self.add("image", side, 1 if n else None, "request")
        else:
            self.add("image", side, n, "image")

    def add_tokens(self):
        # Some native media endpoints charge per result, without token charges.
        native = (
            self.options.get("native_image")
            or self.operation == "video"
            and not self.options.get("hosted")
        )
        text_priced = any(
            k[0] == "text" and k[1] in ("input", "output") for k in self.prices
        )
        token_media = any(
            r and r["unit"] == "token" and k[0] in ("image", "video", "audio")
            for k, r in self.prices.items()
        )
        if not native or text_priced or token_media:
            for side in token_sides(self.operation, self.prices):
                self._token_side(
                    side, require_media_breakdown=not native or token_media
                )

    def _token_side(self, side, *, require_media_breakdown):
        tokens = self.units.get(side)
        if side == "input" and tokens is None and self.operation == "decision":
            tokens = self.units.get("decision_input")
        cache = self.units.get("cache_read", 0) if side == "input" else 0
        written = self.units.get("cache_write", 0) if side == "input" else 0
        tokens, cache, unclassified = self._media_tokens(
            side, tokens, cache, require_media_breakdown
        )
        if tokens is None and self.units.get("text_" + side) is not None:
            tokens = self.units["text_" + side]
        if unclassified:
            return
        if tokens is None:
            self.missing.append("Missing " + side + " usage")
            return
        if side == "output" and ("reasoning", "output") in self.prices:
            tokens = self._reasoning_tokens(tokens)
            if tokens is None:
                return
        self._charge_text(side, tokens, cache, written)

    def _charge_text(self, side, tokens, cache, written):
        if cache < 0 or tokens < cache + written:
            self.missing.append("Inconsistent token breakdown")
            return
        self.add("text", side, tokens - cache - written)
        if cache:
            self.add("text", "cache_read", cache)
            ordinary = self.prices.get(("text", "input"))
            discounted = self.prices.get(("text", "cache_read"))
            if ordinary and discounted:
                self.savings = usd(
                    max(
                        ZERO,
                        decimal(ordinary["usd"]) - decimal(discounted["usd"]),
                    )
                    * cache
                    / 1_000_000
                )
        self.add("text", "cache_write", written)

    def _media_tokens(self, side, tokens, cache, require_media_breakdown):
        unclassified = False
        for medium in ("audio", "image", "video"):
            part = self.units.get(medium + "_" + side)
            rate = self.prices.get((medium, side))
            if rate and rate["unit"] != "token":
                # A fixed per-file price replaces its media-token price.
                # Exclude the provider's media counter from text tokens too.
                if part and tokens is not None:
                    tokens -= part
                if side == "input":
                    cache -= self.units.get(medium + "_cached", 0)
                continue
            expected = (
                side == "output"
                and medium == self.operation
                and not self.options.get("hosted")
            ) or (side == "input" and self.options.get(MEDIA_COUNTS[medium]))
            if not part and expected and require_media_breakdown:
                self.missing.append("Missing " + medium + " " + side + " breakdown")
                unclassified = True
            if part:
                cached = self.units.get(medium + "_cached", 0) if side == "input" else 0
                if tokens is not None:
                    tokens -= part
                if cached > cache or cached > part:
                    self.missing.append("Invalid cached media breakdown")
                    unclassified = True
                    continue
                cache -= cached
                self.add(medium, side, part - cached)
                self.add(medium, "cache_read", cached)
        return tokens, cache, unclassified

    def _reasoning_tokens(self, tokens):
        reason = self.units.get("reasoning")
        ordinary = self.prices.get(("text", "output"))
        reasoning = self.prices["reasoning", "output"]
        if (
            reason is None
            and ordinary
            and reasoning
            and ordinary["unit"] == reasoning["unit"] == "token"
            and ordinary["usd"] == reasoning["usd"]
        ):
            # The reported output total is sufficient at identical rates.
            self.add("text", "output", tokens)
            return None
        if reason is None or reason > tokens:
            self.missing.append("Missing reasoning breakdown")
            return None
        tokens -= reason
        self.add("reasoning", "output", reason)
        return tokens

    def add_requests_and_media(self):
        if ("text", "request") in self.prices:
            self.add("text", "request", 1, "request")
        self._add_images()
        if self.operation == "audio":
            rate = self.prices.get(("audio", "output"))
            if rate and rate["unit"] in ("minute", "hour", "second"):
                self.duration("audio", "output", self.units.get("seconds"))
        if self.operation == "video" and not self.options.get("hosted"):
            side = "request" if ("video", "request") in self.prices else "output"
            rate = self.prices.get(("video", side))
            if rate and rate["unit"] == "request":
                self.add(
                    "video", side, 1 if self.units.get("videos") else None, "request"
                )
            elif not rate or rate["unit"] != "token":
                self.duration("video", side, self.units.get("seconds"))
        if self.options.get("hosted"):
            self.add("container", "request", self.units.get("containers"), "request")
        if self.options.get("search") or self.units.get("searches"):
            self.add("web_search", "request", self.units.get("searches"), "search")

    def _add_images(self):
        for side, n in (
            ("output", self.units.get("images")),
            ("input", self.options.get("images")),
        ):
            rate = self.prices.get(("image", side))
            if (n or (side == "output" and self.operation == "image")) and (
                (rate and rate["unit"] != "token")
                or (not rate and not self.units.get("image_" + side))
            ):
                self.picture(side, n)

    def receipt(self, details, interrupted):
        if interrupted:
            self.missing.append("Interrupted before final usage")
        if not self.lines:
            self.missing.append("No priceable usage")
        details.update(lines=self.lines, basis="Usage × effective rates")
        if self.missing:
            details["reason"] = " · ".join(dict.fromkeys(self.missing))
        state = "partial" if self.missing else "estimated" if self.total else "free"
        return Receipt(
            state if self.lines else "unknown",
            usd(self.total) if self.lines else None,
            details,
            self.savings,
        )

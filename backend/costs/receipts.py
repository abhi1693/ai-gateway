"""Itemized charges from observed usage and effective rates."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .rates import (
    DIVISOR,
    MEDIA_COUNTS,
    SECONDS_PER_UNIT,
    ZERO,
    Prices,
    image_megapixels,
    money,
    rate_amount,
    rates_for,
    token_sides,
    usd,
)

MISSING_PREFIX = "Missing "


@dataclass
class Receipt:
    state: str
    amount: Decimal | None
    details: dict[str, Any]
    savings: Decimal | None = None

    def summary(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "usd": money(self.amount),
            "basis": self.details.get("basis"),
            "reason": self.details.get("reason"),
        }


def estimate(operation: str, details: dict[str, Any], interrupted: bool) -> Receipt:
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

    prices: Prices
    operation: str
    options: dict[str, Any]
    units: dict[str, Any]
    lines: list[dict[str, Any]] = field(default_factory=list, init=False)
    missing: list[str] = field(default_factory=list, init=False)
    total: Decimal = field(default=ZERO, init=False)
    savings: Decimal | None = field(default=None, init=False)

    def add(
        self, medium: str, direction: str, n: int | Decimal | None, unit: str = "token"
    ) -> None:
        if n == 0:
            return
        rate = self.prices.get((medium, direction))
        label = medium + " " + direction.replace("_", " ")
        if n is None or n < 0:
            self.missing.append(MISSING_PREFIX + label + " quantity")
            return
        if not rate or rate["unit"] != unit:
            self.missing.append(MISSING_PREFIX + label + " rate")
            return
        charge = Decimal(n) * rate_amount(rate["usd"]) / DIVISOR.get(unit, 1)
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

    def _add_timed_media(self, medium: str) -> None:
        side = "input" if self.operation == "transcription" else "output"
        if medium == "video" and ("video", "request") in self.prices:
            side = "request"
        rate = self.prices.get((medium, side))
        unit = rate["unit"] if rate else None
        if medium == "video" and unit == "request":
            self.add(medium, side, 1 if self.units.get("videos") else None, unit)
            return
        if unit == "token" or (medium == "audio" and unit not in SECONDS_PER_UNIT):
            return
        seconds = self.units.get("seconds")
        unit = unit or "second"
        scale = SECONDS_PER_UNIT.get(unit)
        quantity = Decimal(seconds) / scale if scale and seconds is not None else None
        self.add(medium, side, quantity, unit)

    def picture(self, side: str, n: int | None) -> None:
        rate = self.prices.get(("image", side))
        if not rate and side == "output" and ("image", "request") in self.prices:
            side = "request"
            rate = self.prices.get(("image", side))
        if rate and rate["unit"] == "megapixel":
            megapixels = image_megapixels(self.options.get("resolution"))
            if megapixels is not None and side != "input" and n:
                self.add("image", side, megapixels * n, "megapixel")
            else:
                self.missing.append("Missing image dimensions")
        elif rate and rate["unit"] == "request":
            self.add("image", side, 1 if n else None, "request")
        else:
            self.add("image", side, n, "image")

    def add_tokens(self) -> None:
        text = self.prices.get(("text", "input"))
        if self.operation == "audio" and text and text["unit"] == "character":
            self.add("text", "input", self.units.get("characters"), "character")
            return
        # Some native media endpoints charge per result, without token charges.
        native = (
            (self.operation == "transcription" and ("audio", "input") in self.prices)
            or self.options.get("native_image")
            or (self.operation == "video" and not self.options.get("hosted"))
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

    def _token_side(self, side: str, *, require_media_breakdown: bool) -> None:
        tokens = self.units.get(side)
        if side == "input" and tokens is None and self.operation == "decision":
            tokens = self.units.get("decision_input")
        cache = self.units.get("cache_read", 0) if side == "input" else 0
        written = self.units.get("cache_write", 0) if side == "input" else 0
        remaining = self._media_tokens(side, tokens, cache, require_media_breakdown)
        if remaining is None:
            return
        tokens, cache = remaining
        if tokens is None:
            tokens = self.units.get("text_" + side)
        if tokens is None:
            self.missing.append(MISSING_PREFIX + side + " usage")
            return
        if side == "output" and ("reasoning", "output") in self.prices:
            tokens = self._reasoning_tokens(tokens)
            if tokens is None:
                return
        self._charge_text(side, tokens, cache, written)

    def _charge_text(self, side: str, tokens: int, cache: int, written: int) -> None:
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
                        rate_amount(ordinary["usd"]) - rate_amount(discounted["usd"]),
                    )
                    * cache
                    / 1_000_000
                )
        self.add("text", "cache_write", written)

    def _expects_media(self, medium: str, side: str) -> bool:
        if side == "input":
            return bool(self.options.get(MEDIA_COUNTS[medium]))
        return medium == self.operation and not self.options.get("hosted")

    def _missing_media_breakdown(self, medium: str, side: str, required: bool) -> bool:
        if not required or not self._expects_media(medium, side):
            return False
        self.missing.append(f"Missing {medium} {side} breakdown")
        return True

    def _media_tokens(
        self, side: str, tokens: int | None, cache: int, require_media_breakdown: bool
    ) -> tuple[int | None, int] | None:
        """Return the remaining text counters, or None if they cannot be separated."""
        unclassified = False
        for medium in ("audio", "image", "video"):
            part = self.units.get(medium + "_" + side)
            cached = self.units.get(medium + "_cached", 0) if side == "input" else 0
            rate = self.prices.get((medium, side))
            # Both fixed-price and token-priced media are excluded from text.
            if part and tokens is not None:
                tokens -= part
            if rate and rate["unit"] != "token":
                cache -= cached
                continue
            if not part:
                unclassified |= self._missing_media_breakdown(
                    medium, side, require_media_breakdown
                )
                continue
            if cached > cache or cached > part:
                self.missing.append("Invalid cached media breakdown")
                unclassified = True
                continue
            cache -= cached
            self.add(medium, side, part - cached)
            self.add(medium, "cache_read", cached)
        return None if unclassified else (tokens, cache)

    def _reasoning_tokens(self, tokens: int) -> int | None:
        reason: int | None = self.units.get("reasoning")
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

    def add_requests_and_media(self) -> None:
        if ("text", "request") in self.prices:
            self.add("text", "request", 1, "request")
        self._add_images()
        if self.operation == "transcription":
            self._add_timed_media("audio")
        if self.operation == "audio" or (
            self.operation == "video" and not self.options.get("hosted")
        ):
            self._add_timed_media(self.operation)
        if self.options.get("hosted"):
            self.add("container", "request", self.units.get("containers"), "request")
        if self.options.get("search") or self.units.get("searches"):
            self.add("web_search", "request", self.units.get("searches"), "search")

    def _add_images(self) -> None:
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

    def receipt(self, details: dict[str, Any], interrupted: bool) -> Receipt:
        if interrupted:
            self.missing.append("Interrupted before final usage")
        if not self.lines:
            self.missing.append("No priceable usage")
        details.update(lines=self.lines, basis="Usage × effective rates")
        if self.missing:
            details["reason"] = " · ".join(dict.fromkeys(self.missing))
        if self.missing:
            state = "partial"
        else:
            state = "estimated" if self.total else "free"
        return Receipt(
            state if self.lines else "unknown",
            usd(self.total) if self.lines else None,
            details,
            self.savings,
        )

"""Conservative upper bounds for admission and budget reservations."""

from dataclasses import dataclass, field

from ..rates import NON_METERED, OPTION_SELECTORS, ZERO, in_range, usd
from .base import Unavailable
from .image import ImageQuote
from .text import TextQuote
from .video import VideoQuote


@dataclass
class QuoteCalculator:
    channel: str
    provider: str | None
    operation: str
    rates: list
    options: dict
    day: str
    issue: str | None = field(default=None, init=False)

    def quote(self, inputs, outputs, *, unbounded=False, require_cache_write=False):
        """Upper estimate for bounded operations. Never quote unmeasured tools."""
        self.issue = None
        if self.channel in NON_METERED:
            return ZERO
        try:
            if issue := self._quote_issue(inputs, outputs, unbounded):
                raise Unavailable(issue)
            tiers = self._quote_tiers(inputs)
            strategy = self._strategy()
            amount = strategy.bound(inputs, outputs, tiers, require_cache_write)
            return usd(amount, upper=True)
        except Unavailable as exc:
            self.issue = exc.issue
            return None

    def _strategy(self):
        if self.operation == "image" and self.options.get("native_image"):
            return ImageQuote(self)
        if self.operation == "video":
            return VideoQuote(self)
        if self.operation in ("audio", "image"):
            raise Unavailable(self.operation + "_output")
        if self.options.get("images"):
            raise Unavailable("image_input")
        if self.operation in ("chat", "decision", "embedding"):
            return TextQuote(self)
        raise Unavailable(None)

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
                        raise Unavailable(key)
        return tiers

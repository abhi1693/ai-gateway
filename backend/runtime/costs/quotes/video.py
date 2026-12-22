from ..rates import SECONDS_PER_UNIT, decimal
from .base import MediaQuote, Unavailable


class VideoQuote(MediaQuote):
    def media_cost(self, rate, prices):
        if self.options.get("images"):
            raise Unavailable("video_output")
        if rate["unit"] == "request":
            return decimal(rate["usd"])
        scale = SECONDS_PER_UNIT.get(rate["unit"])
        if not scale:
            raise Unavailable("video_output")
        duration = self.options.get("duration")
        if not duration:
            raise Unavailable("duration")
        return decimal(rate["usd"]) * duration / scale

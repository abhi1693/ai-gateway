"""Capture billing evidence and select the receipt basis for each call."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from inference import searxng
from media import content_files
from observability.usage import valid_count
from providers import BUILTINS
from providers.billing import ReportedBilling

from .quotes import QuoteCalculator
from .rates import (
    COMPLETE,
    MEDIA_COUNTS,
    NON_METERED,
    REVIEW_TTL,
    ZERO,
    decimal,
    money,
    price_book,
    usd,
    valid_private_rates,
)
from .receipts import Receipt, estimate

__all__ = [
    "COMPLETE",
    "NON_METERED",
    "REVIEW_TTL",
    "ZERO",
    "Pricing",
    "Receipt",
    "conditions",
    "day_at",
    "decimal",
    "money",
    "price_book",
    "usd",
    "valid_private_rates",
]


_REPORTERS = {p.id: p for p in BUILTINS if isinstance(p, ReportedBilling)}


def _count_media(data: dict[str, Any], options: dict[str, Any]) -> None:
    for part in content_files.message_parts(data):
        medium = content_files.INPUT_MODES.get(part.get("type", ""))
        if medium is not None and (count_key := MEDIA_COUNTS.get(medium)):
            options[count_key] = options.get(count_key, 0) + 1


def conditions(data: dict[str, Any], protocol: str | None) -> dict[str, Any]:
    """Only allowlisted options and counts. Never copy the request into a receipt."""
    image = data["image"] if isinstance(data.get("image"), dict) else {}
    video = data["video"] if isinstance(data.get("video"), dict) else {}
    options: dict[str, Any] = {"audio": 1} if protocol == "transcription" else {}
    for key, value in (
        ("resolution", image.get("size") or video.get("resolution")),
        ("quality", image.get("quality")),
        ("tier", "batch" if protocol == "openai_batch" else data.get("service_tier")),
    ):
        if isinstance(value, str) and re.fullmatch(r"[a-z0-9_.-]{1,48}", value):
            options[key] = value
    if "web_search_options" in data and not searxng.requested(data):
        options["search"] = True
    if type(duration := video.get("duration")) is int and duration > 0:
        options["duration"] = duration
    _count_media(data, options)
    if protocol == "openai_hosted":
        options["hosted"] = True
    if protocol in ("openai_images", "openrouter_images"):
        options["native_image"] = True
    return options


@dataclass
class Pricing(QuoteCalculator):
    counts: dict[str, int] = field(default_factory=dict)
    reported: Decimal | None = None
    basis: str | None = None
    reference: str | None = None
    host: str | None = None
    rejected: bool = False

    def count(self, key: str, value: object) -> None:
        if valid_count(value):
            self.counts[key] = max(self.counts.get(key, 0), value)

    def capture(self, body: dict[str, Any]) -> None:
        self._capture_metadata(body)
        usage = body.get("usage")
        if not isinstance(usage, dict):
            return
        self._capture_charge(usage)
        for side, fields in (
            ("input", ("prompt_tokens_details", "input_tokens_details")),
            ("output", ("completion_tokens_details", "output_tokens_details")),
        ):
            for key in fields:
                detail = usage.get(key)
                if isinstance(detail, dict):
                    self._capture_tokens(side, detail)
        tool = usage.get("server_tool_use")
        if isinstance(tool, dict):
            self.count("searches", tool.get("web_search_requests"))
        self.count("searches", usage.get("web_search_calls"))
        self.count("seconds", usage.get("seconds"))
        self.count("characters", usage.get("characters"))
        if self.operation == "decision":
            self.count(
                "decision_input", usage.get("input_tokens", usage.get("prompt_tokens"))
            )

    def _capture_metadata(self, body: dict[str, Any]) -> None:
        if self.provider in ("openrouter", "openai", "xai"):
            ref = body.get("id")
            if isinstance(ref, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", ref):
                self.reference = ref
        tier = None if self.options.get("tier") == "batch" else body.get("service_tier")
        if self.provider in (
            "openai",
            "openrouter",
            "xai",
            "gemini",
            "fireworks",
            "groq",
        ) and tier in (
            "default",
            "priority",
            "scale",
            "standard",
            "flex",
            "fast",
            "ultrafast",
        ):
            self.options["tier"] = tier
        if self.provider == "openrouter":
            host = body.get("provider")
            if isinstance(host, str) and re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,79}", host
            ):
                self.host = host

    def _capture_charge(self, usage: dict[str, Any]) -> None:
        reporter = _REPORTERS.get(self.provider or "")
        if reporter is None:
            return
        charge = reporter.reported_usd(usage, self.options)
        # Streaming reports are cumulative and may arrive out of order.
        if charge is not None and (self.reported is None or charge >= self.reported):
            self.reported = charge
            self.basis = reporter.charge_basis

    def _capture_tokens(self, side: str, detail: dict[str, Any]) -> None:
        for medium in ("image", "audio", "video", "text"):
            self.count(medium + "_" + side, detail.get(medium + "_tokens"))
        if side != "input":
            return
        self.count("cache_write", detail.get("cache_write_tokens"))
        self.count("cache_write", detail.get("cache_creation_tokens"))
        cached = detail.get("cached_tokens_details")
        if isinstance(cached, dict):
            for medium in ("audio", "image", "video"):
                self.count(medium + "_cached", cached.get(medium + "_tokens"))

    def units(self, usage: dict[str, Any]) -> dict[str, int]:
        counts = dict(self.counts)
        for name, v in (
            ("input", usage.get("prompt_tokens", usage.get("input_tokens"))),
            ("output", usage.get("completion_tokens", usage.get("output_tokens"))),
            (
                "cache_read",
                (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            ),
            (
                "reasoning",
                (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
            ),
        ):
            if valid_count(v):
                counts[name] = v
        return counts

    def receipt(self, usage: dict[str, Any], *, interrupted: bool = False) -> Receipt:
        units = self.units(usage)
        if (
            self.rejected
            and self.channel == "api"
            and not interrupted
            and not usage
            and not units
            and self.reported is None
            and not self.reference
            and not self.options.get("external_billing")
        ):
            return Receipt(
                "free",
                ZERO,
                {"basis": "Provider rejected request", "units": {}, "lines": []},
            )
        return self.calculate(units, interrupted=interrupted)

    def _non_metered_receipt(
        self, c: dict[str, int], details: dict[str, Any], interrupted: bool
    ) -> Receipt:
        internal = [r for r in self.rates if r.get("source") == "Override"]
        if self.channel == "local" and internal:
            bill = Pricing(
                "api", None, self.operation, internal, self.options, self.day
            ).calculate(c, interrupted=interrupted)
            details.update(bill.details, basis="Local allocation")
            if bill.state in COMPLETE:
                details["internal_usd"] = money(bill.amount)
        else:
            details = {"basis": self.channel, "units": c}
        return Receipt(self.channel, None, details)

    def calculate(self, c: dict[str, int], *, interrupted: bool = False) -> Receipt:
        details: dict[str, Any] = {
            "units": c,
            "options": self.options,
            "rates": self.rates,
            "day": self.day,
        }
        if self.reference:
            details["reference"] = self.reference
        if self.host:
            details["host"] = self.host
        if self.channel in NON_METERED:
            return self._non_metered_receipt(c, details, interrupted)
        if self.reported is not None:
            details["basis"] = self.basis
            state = "reported" if self.reported else "free"
            if self.options.get("external_billing"):
                details["reason"] = "External BYOK charge not included"
                state = "partial"
            if interrupted:
                details["reason"] = "Interrupted before final usage"
                state = "partial"
            return Receipt(state, usd(self.reported), details)
        if self.options.get("external_billing"):
            details["reason"] = "External BYOK charges not reported"
            return Receipt("unknown", None, details)
        return estimate(self.operation, details, interrupted)


def day_at(now: float) -> str:
    return datetime.fromtimestamp(now, UTC).date().isoformat()

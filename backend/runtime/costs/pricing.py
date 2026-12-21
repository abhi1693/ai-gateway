"""One narrow, deterministic calculator shared by quotes, receipts and corrections."""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation, localcontext
from itertools import combinations, product

import searxng
from usage import valid_count

ZERO = Decimal(0)
UNIT = Decimal("0.000000000001")
DIVISOR = {"token": 1_000_000, "character": 1_000_000, "search": 1000}
SECONDS_PER_UNIT = {"hour": 3600, "minute": 60, "second": 1}
PRICE_FIELDS = ("input", "output", "cache_read", "cache_write", "request")
REVIEW_TTL = 30 * 86400
COMPLETE = {"reported", "estimated", "free"}
NON_METERED = {"local", "subscription"}


def decimal(value):
    if type(value) not in (int, float, str, Decimal) or len(str(value)) > 64:
        return None
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 <= n <= 10**12 and (not n or n >= UNIT):
            return n if n else ZERO
    except (ValueError, InvalidOperation):
        pass
    return None


def usd(value, *, upper=False):
    with localcontext() as ctx:
        ctx.prec = 40
        return value.quantize(UNIT, rounding=ROUND_CEILING if upper else ctx.rounding)


def money(value):
    return format(value, "f") if value is not None else None


def price_book(contract, insight, at):
    """Keep a small, immutable copy. Stale/missing metadata grants no rate."""
    rows = []
    if contract and contract.reviewed + REVIEW_TTL > at:
        rows.extend(
            {**r, "source": "Registry", "checked": contract.reviewed}
            for r in contract.prices
        )
    public = insight.get("public_prices")
    if (
        public
        and at < public["expires"]
        and public["source"] not in insight.get("stale", ())
    ):
        source = public["source"]
        for r in public["rates"]:
            snapshot = {**r, "source": source, "checked": insight["times"][source]}
            if r.get("tier"):
                snapshot["variant"] = True
            rows.append(snapshot)
    for direction in PRICE_FIELDS:
        key = direction + "_usd"
        source = insight.get("sources", {}).get(key)
        value = insight.get("values", {}).get(key)
        if (
            value is None
            or source in insight.get("stale", ())
            or (public and source == public["source"])
            or (source == "Registry" and contract)
        ):
            continue
        if decimal(value) is not None:
            rows.append(
                {
                    "medium": "text",
                    "direction": direction,
                    "unit": "request" if direction == "request" else "token",
                    "usd": value,
                    "source": source or "Provider",
                    "checked": insight.get("times", {}).get(source),
                }
            )
    rows.extend(
        {**r, "source": "Override", "checked": insight.get("times", {}).get("Override")}
        for r in (insight.get("overrides") or {}).get("rates") or []
    )
    return rows


def applies(rate, day, inputs, options):
    if (rate.get("starts") or "") > day or (rate.get("ends") and rate["ends"] <= day):
        return False
    for selector in ("tier", "resolution", "quality"):
        if rate.get(selector) and rate[selector] != options.get(selector):
            return False
    low, high = rate.get("min_context"), rate.get("max_context")
    if low is not None and (inputs is None or inputs < low):
        return False
    return high is None or (inputs is not None and inputs <= high)


SELECTORS = (
    "starts",
    "ends",
    "min_context",
    "max_context",
    "tier",
    "resolution",
    "quality",
)
TOKEN_UNITS = {"input": ("token",), "output": ("token",), "cache_read": ("token",)}
TIME_UNITS = ("second", "minute", "hour")
PRIVATE_UNITS = {
    "text": {**TOKEN_UNITS, "cache_write": ("token",), "request": ("request",)},
    "image": {
        **TOKEN_UNITS,
        "input": ("token", "image"),
        "output": ("token", "image", "megapixel"),
        "request": ("request", "image"),
    },
    "audio": {**TOKEN_UNITS, "output": ("token", *TIME_UNITS)},
    "video": {**TOKEN_UNITS, "output": TIME_UNITS, "request": ("request",)},
    "reasoning": {"output": ("token",)},
    "web_search": {"request": ("search",)},
    "container": {"request": ("request",)},
}


def specificity(r):
    return sum(r.get(k) is not None for k in SELECTORS)


def overlap(a, b):
    if any(
        a.get(k) and b.get(k) and a[k] != b[k]
        for k in ("resolution", "tier", "quality")
    ):
        return False
    for low, high in ((a, b), (b, a)):
        if low.get("starts") and high.get("ends") and low["starts"] >= high["ends"]:
            return False
        if (
            low.get("min_context") is not None
            and high.get("max_context") is not None
            and low["min_context"] > high["max_context"]
        ):
            return False
    return True


def valid_private_rates(prices):
    rows = [p.model_dump(exclude_none=True) for p in prices]
    if any(
        r.get("variable")
        or r["unit"] not in PRIVATE_UNITS[r["medium"]].get(r["direction"], ())
        for r in rows
    ):
        return False
    for a, b in combinations(rows, 2):
        if a["medium"] != b["medium"] or not overlap(a, b):
            continue
        if a["direction"] == b["direction"] and specificity(a) == specificity(b):
            return False
        if a["medium"] in ("image", "video") and {a["direction"], b["direction"]} == {
            "request",
            "output",
        }:
            return False
    return True


def rates_for(rows, day, inputs, options):
    """A more specific selector wins within a source. Fail closed on ambiguity."""
    rates = {}
    order = {}
    # A published tier replaces a whole unit's schedule. If the provider
    # omits a long-context price, don't silently apply the standard tier.
    replaced = {
        (r["source"], r["medium"], r["direction"])
        for r in rows
        if r.get("variant") and r.get("tier") == options.get("tier")
    }
    for r in rows:
        if not applies(r, day, inputs, options):
            continue
        key = (r["medium"], r["direction"])
        if not r.get("variant") and (r["source"], *key) in replaced:
            continue
        weight = (
            {"Registry": 0, "OpenRouter": 2, "Provider": 3, "Override": 4}.get(
                r["source"], 1
            ),
            specificity(r),
        )
        if key in order and weight < order[key]:
            continue
        if weight == order.get(key):
            rates[key] = None
        else:
            rates[key] = (
                None if r.get("variable") or decimal(r.get("usd")) is None else r
            )
        order[key] = weight
    return rates


def conditions(data, protocol):
    """Only allowlisted options and counts. Never copy the request into a receipt."""
    image = data.get("image") if isinstance(data.get("image"), dict) else {}
    video = data.get("video") if isinstance(data.get("video"), dict) else {}
    options = {}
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
    for message in data.get("messages", ()):
        if isinstance(message.get("content"), list):
            for part in message["content"]:
                kind = {
                    "image_url": "images",
                    "input_audio": "audio",
                    "video_url": "video",
                }.get(part.get("type"))
                if kind:
                    options[kind] = options.get(kind, 0) + 1
    if protocol == "openai_hosted":
        options["hosted"] = True
    if protocol in ("openai_images", "openrouter_images"):
        options["native_image"] = True
    return options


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


@dataclass
class Pricing:
    channel: str
    provider: str | None
    operation: str
    rates: list
    options: dict
    day: str
    counts: dict = field(default_factory=dict)
    reported: Decimal | None = None
    basis: str | None = None
    reference: str | None = None
    host: str | None = None
    issue: str | None = field(default=None, init=False)

    def count(self, key, value):
        if valid_count(value):
            self.counts[key] = max(self.counts.get(key, 0), value)

    def capture(self, body):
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

    def _capture_metadata(self, body):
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

    def _capture_charge(self, usage):
        if self.provider == "openrouter":
            if usage.get("is_byok") is True:
                self.options["external_billing"] = True
            charge = decimal(usage.get("cost"))
            basis = "OpenRouter credits"
        elif self.provider == "xai":
            ticks = usage.get("cost_in_usd_ticks")
            if type(ticks) is not int or not 0 <= ticks <= 10**20:
                return
            charge = Decimal(ticks) / 10**10
            basis = "xAI usage"
        else:
            return
        # Streaming reports are cumulative and may arrive out of order.
        if charge is not None and (self.reported is None or charge >= self.reported):
            self.reported = charge
            self.basis = basis

    def _capture_tokens(self, side, detail):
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

    def units(self, usage):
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

    def unavailable(self, issue):
        self.issue = issue

    def quote(self, inputs, outputs, *, unbounded=False, require_cache_write=False):
        """Upper estimate for bounded operations. Never quote unmeasured tools."""
        self.issue = None
        if self.channel in NON_METERED:
            return ZERO
        if issue := self._quote_issue(inputs, outputs, unbounded):
            return self.unavailable(issue)
        tiers = self._quote_tiers(inputs)
        if tiers is None:
            return None
        if self.operation == "image" and self.options.get("native_image"):
            return self._quote_image(inputs)
        if self.operation == "video":
            return self._quote_video(inputs)
        if self.operation in ("audio", "image"):
            return self.unavailable(self.operation + "_output")
        if self.options.get("images"):
            return self.unavailable("image_input")
        if self.operation not in ("chat", "decision"):
            return self.unavailable(None)
        return self._quote_text(inputs, outputs, tiers, require_cache_write)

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
        selectors = ("tier", "quality", "resolution")
        for r in self.rates:
            if (
                self.operation in ("chat", "decision")
                and o.get("tier") in (None, "auto")
                and r.get("variant")
            ):
                tiers.add(r["tier"])
                continue
            if applies(r, self.day, inputs, {**o, **{k: r.get(k) for k in selectors}}):
                for key in selectors:
                    if r.get(key) and o.get(key) in (None, "auto"):
                        return self.unavailable(key)
        return tiers

    def _quote_image(self, inputs):
        o = self.options
        # One output and a known number of inputs. Token-priced images have no bound here.
        prices = rates_for(self.rates, self.day, inputs, o)
        rate = prices.get(("image", "output")) or prices.get(("image", "request"))
        if (
            not rate
            or rate["unit"] not in ("image", "request", "megapixel")
            or any(k[0] == "text" for k in prices)
        ):
            return self.unavailable("image_output")
        price = decimal(rate["usd"])
        if rate["unit"] == "megapixel":
            size = o.get("resolution", "")
            if not re.fullmatch(r"[1-9][0-9]{0,4}x[1-9][0-9]{0,4}", size):
                return self.unavailable("resolution")
            w, h = map(int, size.split("x"))
            price *= Decimal(w * h) / 1_000_000
        if count := o.get("images"):
            source = prices.get(("image", "input"))
            if not source or source["unit"] != "image":
                return self.unavailable("image_input")
            price += decimal(source["usd"]) * count
        return usd(price, upper=True)

    def _quote_video(self, inputs):
        o = self.options
        prices = rates_for(self.rates, self.day, inputs, o)
        rate = prices.get(("video", "output")) or prices.get(("video", "request"))
        if not rate or o.get("images") or any(k[0] == "text" for k in prices):
            return self.unavailable("video_output")
        scale = SECONDS_PER_UNIT.get(rate["unit"])
        if scale and o.get("duration"):
            return usd(decimal(rate["usd"]) * o["duration"] / scale, upper=True)
        if rate["unit"] == "request":
            return usd(decimal(rate["usd"]), upper=True)
        return self.unavailable("duration" if scale else "video_output")

    def _quote_text(self, inputs, outputs, tiers, require_cache_write):
        o = self.options
        # Any threshold along the input interval can change the cost of all tokens.
        points = {0, inputs}
        for rate in self.rates:
            for k in ("max_context", "min_context"):
                if (n := rate.get(k)) is not None:
                    points.update(x for x in (n - 1, n, n + 1) if 0 <= x <= inputs)
        upper = ZERO
        for n, tier in product(points, tiers):
            options = {**o, "tier": tier} if tier else o
            prices = rates_for(self.rates, self.day, n, options)
            total = self._text_cost(prices, n, outputs, require_cache_write)
            if total is None:
                return None
            upper = max(total, upper)
        return usd(upper, upper=True)

    def _text_cost(self, prices, inputs, outputs, require_cache_write):
        if require_cache_write:
            # An explicit write needs priced reads and writes in every
            # applicable tier, even if the ordinary text price is known.
            for name in ("input", "cache_write", "cache_read"):
                rate = prices.get(("text", name))
                if (
                    not rate
                    or rate.get("source") in (None, "Override")
                    or rate["unit"] != "token"
                ):
                    return self.unavailable("missing_cache_price")
        total = ZERO
        for direction, quantity in (("input", inputs), ("output", outputs)):
            if (
                direction == "output"
                and self.operation == "decision"
                and ("text", direction) not in prices
            ):
                continue
            rate = self._max_token_rate(prices, direction)
            if rate is None:
                return None
            total += rate * quantity / DIVISOR["token"]
        if ("text", "request") in prices:
            fixed = prices["text", "request"]
            if not fixed or fixed["unit"] != "request":
                return self.unavailable("variable_rate")
            total += decimal(fixed["usd"])
        return total

    def _max_token_rate(self, prices, direction):
        key = ("text", direction)
        rate = prices.get(key)
        if key not in prices:
            if not any(("text", k) in prices for k in ("input", "output")):
                return self.unavailable("missing_prices")
            return self.unavailable(f"missing_{direction}_price")
        if not rate or rate["unit"] != "token":
            return self.unavailable("variable_rate")
        values = [decimal(rate["usd"])]
        for extra in (
            (("text", "cache_read"), ("text", "cache_write"))
            if direction == "input"
            else (("reasoning", "output"),)
        ):
            if extra in prices:
                if not prices[extra] or prices[extra]["unit"] != "token":
                    return self.unavailable("variable_rate")
                values.append(decimal(prices[extra]["usd"]))
        return max(values)

    def receipt(self, usage, *, interrupted=False):
        return self.calculate(self.units(usage), interrupted=interrupted)

    def calculate(self, c, *, interrupted=False):
        details = {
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
        prices = rates_for(self.rates, self.day, c.get("input"), self.options)
        charges = _UsageCharges(prices, self.operation, self.options, c)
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
            for side in ("input", "output"):
                self._token_side(
                    side, require_media_breakdown=not native or token_media
                )

    def _token_side(self, side, *, require_media_breakdown):
        if (
            side == "output"
            and self.operation == "decision"
            and ("text", "output") not in self.prices
        ):
            return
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
            ) or (
                side == "input"
                and self.options.get(medium + "s" if medium == "image" else medium)
            )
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


def day_at(now):
    return datetime.fromtimestamp(now, UTC).date().isoformat()

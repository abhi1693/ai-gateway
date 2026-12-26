"""Mergeable workspace totals. Only terminal executions contribute to rates."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from math import ceil
from typing import Any, TypedDict

from config.settings import Strict
from observability.timeline import recorded_steps

PHASE_PREFIX = "phase."


class FailoverMetrics(Strict):
    requests: int
    primary_calls: int
    primary_failures: int
    fallback_requests: int
    switched: int
    recovered: int
    session_hits: int
    extra_ms: int
    extra_usd: float | None
    unknown_costs: int
    reasons: dict[str, int]


class Metrics(Strict):
    failover: FailoverMetrics | None = None
    requests: int
    completed: int
    retries: int
    recovered: int
    timed_out: int
    cancelled: int
    checked: int
    invalid: int
    unchecked: int
    rated: int
    accepted: int
    p50_ms: int | None
    p95_ms: int | None
    p99_ms: int | None
    p95_router_ms: int | None
    decision_hits: int
    response_hits: int = 0
    response_misses: int = 0
    response_refreshes: int = 0
    response_coalesced: int = 0
    response_bypasses: int = 0
    unknown_usage: int
    tokens: int
    cached_input_tokens: int
    reasoning_tokens: int
    classifier_tokens: int
    evaluator_tokens: int
    web_operations: int
    searches: int
    usage_estimate_usd: float | None
    tokens_per_accepted: float | None
    usd_per_accepted: float | None


class MonitoringTotals(Metrics):
    pending: int
    failed: int
    interrupted: int
    calls: int
    classifiers: int
    evaluators: int
    lookup_count: int
    unknown_prices: int
    final_checked: int
    final_valid: int
    final_unchecked: int
    sent: int
    unobserved_writes: int
    first_provider_ms: int | None
    first_output_ms: int | None
    failure_p95_ms: int | None
    phase_p95_ms: dict[str, int]
    outcomes: dict[str, int]


class Latencies(Strict):
    samples: int
    p50_ms: int | None
    p95_ms: int | None
    p99_ms: int | None


class Totals(dict[str, int | float]):
    """Add counts and fractional costs without rounding or dropping zero values."""

    def __missing__(self, key: str) -> int:
        return 0

    def add(self, values: Mapping[str, int | float]) -> None:
        for key, value in values.items():
            self[key] += value


class ActivityData(TypedDict):
    total: Mapping[str, int | float]
    models: Mapping[str, Mapping[str, int | float]]
    tokens: Mapping[str, Mapping[str, int | float]]


def quantile(bins: Mapping[int, int], fraction: float) -> int | None:
    threshold = ceil(sum(bins.values()) * fraction)
    for upper in sorted(bins):
        threshold -= bins[upper]
        if threshold <= 0:
            return upper
    return None


def last_connection(monitor: dict[str, Any] | None) -> str | None:
    return next(
        (
            x.get("connection")
            for x in reversed((monitor or {}).get("calls", []))
            if x["role"] == "answer"
        ),
        None,
    )


def terminal(data: dict[str, Any], delivery: dict[str, Any] | None) -> str:
    # A final ASGI write can fail after successful settlement. Delivery
    # observations can never settle a pending lease or replace worker recovery.
    outcome: str = data["outcome"]
    if outcome == "completed" and delivery:
        outcome = delivery.get("outcome") or outcome
    return outcome


class Aggregate:
    def __init__(self) -> None:
        self.counts = Totals()
        self.bins: defaultdict[str, Counter[int]] = defaultdict(Counter)

    def measure(self, name: str, ms: float | None) -> None:
        if ms is not None:
            # Keep small integer millisecond samples exact. Larger bins span
            # at most 1/64 of their lower bound. Merge counts, never quantiles.
            ms = max(0, int(ms))
            width = 1 << max(0, ms.bit_length() - 7)
            self.bins[name][((ms + width - 1) // width) * width] += 1

    def add(
        self,
        row: dict[str, Any],
        monitor: dict[str, Any] | None = None,
        delivery: dict[str, Any] | None = None,
    ) -> None:
        c = self.counts
        outcome = terminal(row, delivery)
        c[outcome] += 1
        if outcome == "pending":
            return
        c["requests"] += 1
        c["timed_out"] += int(row.get("status") == 504)
        c["retries"] += row.get("retries", 0)
        self._record_routing(row, outcome)
        self._record_cost(row)
        c["unobserved_writes"] += int(delivery is None)
        c["sent"] += int(
            bool(delivery and delivery.get("sent") and outcome == "completed")
        )
        duration = (delivery or {}).get("elapsed_ms", row.get("elapsed_ms"))
        self.measure("outcome." + outcome, duration)
        upstream: float = 0
        attempts = row.get("attempts", [])
        for call in attempts + row.get("auxiliary", []):
            if not call.get("dispatched"):
                continue
            upstream += self._record_call(call)
        phases: Counter[str] = Counter()
        for step in recorded_steps(monitor, delivery):
            phases[step["name"]] += step["duration_ms"]
        for name, ms in (phases or row.get("phases_ms", {})).items():
            self.measure(PHASE_PREFIX + name, ms)
        if outcome != "completed":
            self.measure("failure", duration)
            return
        self.measure("latency", duration)
        if duration is not None:
            self.measure("router", duration - upstream)
        self.measure("first_output", (delivery or {}).get("first_ms"))
        self._record_completion(row, attempts)

    def _record_routing(self, row: dict[str, Any], outcome: str) -> None:
        c = self.counts
        status = row.get("cache", {}).get("status")
        counter = {
            "HIT": "response_hits",
            "MISS": "response_misses",
            "REFRESH": "response_refreshes",
            "COALESCED": "response_coalesced",
            "BYPASS": "response_bypasses",
        }.get(status)
        if counter:
            c[counter] += 1
        if status not in {"HIT", "COALESCED"} and (info := row.get("failover")):
            c["fo_requests"] += 1
            c["fo_primary_calls"] += int(info["primary_attempted"])
            c["fo_primary_failures"] += int(info["primary_failed"])
            c["fo_fallback_requests"] += int(info["used_fallback"])
            c["fo_session_hits"] += int(info["session_hit"])
            if info["switches"]:
                c["fo_switched"] += 1
                c["fo_recovered"] += int(outcome == "completed")
                c["fo_extra_ms"] += info["extra_ms"]
                c["fo_unknown_costs"] += int(info["extra_usd"] is None)
                c["fo_extra_usd"] += info["extra_usd"] or 0
            for reason in info["reasons"]:
                c["reason." + reason] += 1
        c["decision_hits"] += int(row.get("decision_cache") == "hit")
        c["lookup_count"] += int(row.get("decision_cache") in ("hit", "miss"))

    def _record_cost(self, row: dict[str, Any]) -> None:
        c = self.counts
        c["unknown_usage"] += int(row.get("total_tokens") is None)
        price = row.get("usage_estimate_usd")
        summary = row.get("cost") or {}
        c["unknown_prices"] += int(price is None or bool(summary.get("unresolved")))
        c["known_prices"] += int(price is not None)
        c["unmetered"] += int(bool(summary.get("subscription") or summary.get("local")))
        c["cost"] += price or 0

    def _record_call(self, call: dict[str, Any]) -> float:
        c = self.counts
        role = call.get("role", "answer")
        tokens = call.get("tokens") or 0
        c["tokens"] += tokens
        c["calls"] += 1
        if role in ("classifier", "evaluator"):
            c[role + "s"] += 1
            c[role + "_tokens"] += tokens
        else:
            c["web_operations"] += call.get("web_operations", 0)
            c["searches"] += call.get("searches", 0)
            if call.get("schema_valid") is not None:
                c["checked"] += 1
                c["invalid"] += int(not call["schema_valid"])
            elif call.get("structured"):
                c["unchecked"] += 1
        usage = call.get("usage") or {}
        prompt = usage.get("prompt_tokens_details") or {}
        completion = usage.get("completion_tokens_details") or {}
        c["cached_input_tokens"] += prompt.get("cached_tokens") or 0
        c["reasoning_tokens"] += completion.get("reasoning_tokens") or 0
        if "dispatch_ms" not in call:
            return 0
        if role == "answer" and "first_ms" in call:
            self.measure("first_provider", call["first_ms"] - call["dispatch_ms"])
        return max(0, call["latency_ms"] - call["dispatch_ms"])

    def _record_completion(
        self, row: dict[str, Any], attempts: list[dict[str, Any]]
    ) -> None:
        c = self.counts
        c["recovered"] += int(bool(row.get("retries")))
        if feedback := row.get("feedback"):
            c["rated"] += 1
            c["accepted"] += int(feedback["accepted"])
        last = attempts[-1] if attempts else {}
        if last.get("schema_valid") is not None:
            c["final_checked"] += 1
            c["final_valid"] += int(last["schema_valid"])
        elif last.get("structured"):
            c["final_unchecked"] += 1

    def merge(self, raw: dict[str, Any]) -> None:
        self.counts.add(raw["counts"])
        for name, values in raw["bins"].items():
            self.bins[name].update({int(k): v for k, v in values.items()})

    def dump(self) -> dict[str, Any]:
        return {
            "counts": dict(self.counts),
            "bins": {name: dict(v) for name, v in self.bins.items()},
        }

    def latencies(self) -> dict[str, Latencies]:
        result = {}
        for key, counts in self.bins.items():
            if counts and key.startswith(("outcome.", PHASE_PREFIX, "first_")):
                result[key] = Latencies(
                    samples=sum(counts.values()),
                    p50_ms=quantile(counts, 0.50),
                    p95_ms=quantile(counts, 0.95),
                    p99_ms=quantile(counts, 0.99),
                )
        return result

    def totals(self) -> MonitoringTotals:
        c = self.counts
        price = (
            c["cost"]
            if c["requests"] and (c["known_prices"] or not c["unknown_prices"])
            else None
        )
        complete = (
            c["accepted"] and c["rated"] == c["completed"] and not c["unknown_usage"]
        )
        q = self.bins
        failover = None
        if c["fo_requests"]:
            failover = {
                **{k: c["fo_" + k] for k in FailoverMetrics.model_fields},
                "extra_usd": None if c["fo_unknown_costs"] else c["fo_extra_usd"],
                "reasons": {k[7:]: v for k, v in c.items() if k.startswith("reason.")},
            }
        return MonitoringTotals.model_validate(
            {
                **{k: c[k] for k in MonitoringTotals.model_fields},
                "failover": failover,
                "p50_ms": quantile(q["latency"], 0.50),
                "p95_ms": quantile(q["latency"], 0.95),
                "p99_ms": quantile(q["latency"], 0.99),
                "p95_router_ms": quantile(q["router"], 0.95),
                "failure_p95_ms": quantile(q["failure"], 0.95),
                "first_output_ms": quantile(q["first_output"], 0.95),
                "first_provider_ms": quantile(q["first_provider"], 0.95),
                "phase_p95_ms": {
                    k[6:]: quantile(v, 0.95)
                    for k, v in q.items()
                    if k.startswith(PHASE_PREFIX)
                },
                "outcomes": {
                    k: c[k]
                    for k in (
                        "completed",
                        "failed",
                        "deadline",
                        "cancelled",
                        "interrupted",
                    )
                },
                "tokens_per_accepted": (
                    c["tokens"] / c["accepted"] if complete else None
                ),
                "usd_per_accepted": (
                    price / c["accepted"]
                    if complete
                    and price is not None
                    and not c["unknown_prices"]
                    and not c["unmetered"]
                    else None
                ),
                "usage_estimate_usd": price,
            }
        )

    def metrics(self) -> Metrics:
        return Metrics(**self.totals().model_dump(include=set(Metrics.model_fields)))


def _call_usage(item: dict[str, Any]) -> dict[str, int | float]:
    usage = item.get("usage") or {}
    cost = item.get("usage_estimate_usd")
    state = (item.get("cost") or {}).get("state")
    sub = state == "subscription" or bool(item.get("subscription"))
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    return {
        "calls": 1,
        "tokens": item.get("tokens") or 0,
        "reported": int(item.get("tokens") is not None),
        "priced": int(
            cost is not None and not sub and state not in ("partial", "local")
        ),
        "partial": int(state == "partial"),
        "local": int(state == "local"),
        "cost": cost or 0,
        "subscriptions": int(sub),
        "input_tokens": prompt or 0,
        "output_tokens": usage.get("completion_tokens", usage.get("output_tokens"))
        or 0,
        "cached_tokens": cached or 0,
        "cache_input": (prompt or 0) if cached is not None else 0,
    }


class Breakdown:
    """Additive activity counters for hourly rollups and unsummarized periods."""

    def __init__(self) -> None:
        self.total = Totals()
        self.models: defaultdict[str, Totals] = defaultdict(Totals)
        self.tokens: defaultdict[str, Totals] = defaultdict(Totals)

    def add(
        self, token_id: str, data: dict[str, Any], delivery: dict[str, Any] | None
    ) -> None:
        outcome = terminal(data, delivery)
        if outcome == "pending":
            return
        request = Totals(
            requests=1,
            completed=int(outcome == "completed"),
            retries=data.get("retries", 0),
            decision_hits=int(data.get("decision_cache") == "hit"),
            lookups=int(data.get("decision_cache") in ("hit", "miss")),
        )
        # Charge calls to their own model (including retries and classifiers).
        # Count the original request once, at the last dispatched answer.
        last = None
        for item in data.get("attempts", []) + data.get("auxiliary", []):
            if not item.get("dispatched"):
                continue
            model = item.get("reported_model") or item["model"]
            if item.get("role", "answer") == "answer":
                last = model
            measure = _call_usage(item)
            request.add(measure)
            self.models[model].add(measure)
        if last:
            self.models[last]["requests"] += 1
            self.models[last]["completed"] += int(outcome == "completed")
        self.total.add(request)
        self.tokens[token_id].add(request)

    def dump(self) -> ActivityData:
        return {
            "total": dict(self.total),
            "models": dict(self.models),
            "tokens": dict(self.tokens),
        }

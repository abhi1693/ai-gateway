"""Read-only provider limits and per-connection Chat Completions activity."""

import re
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

from config.settings import Strict
from fastapi import HTTPException
from identity.token_policy import update_usage, usage
from inference.pool import READ
from providers.transport import ERRORS
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

if TYPE_CHECKING:
    from identity.token_policy import Meter
    from inference.pool import Account, Pool

_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1, "ms": 0.001}
_DURATION_PART = re.compile(r"(?a)(\d+(?:\.\d+)?)(ms|[dhms])")


def reset_time(value: str, now: float) -> int | None:
    if not value or len(value) > 48:
        return None
    parts = []
    offset = 0
    while offset < len(value):
        match = _DURATION_PART.match(value, offset)
        if not match:
            return None
        parts.append(float(match[1]) * _SECONDS[match[2]])
        offset = match.end()
    seconds = sum(parts)
    return int(now + seconds) if seconds <= 366 * 86400 else None


def _header_count(value: str) -> int | None:
    return int(value) if re.fullmatch(r"(?a)\d{1,15}", value) else None


class UsageWindow(Strict):
    label: str
    minutes: int | None = None
    used_percent: int | None = None
    resets_at: int | None = None
    limit: int | None = None
    remaining: int | None = None

    @classmethod
    def from_headers(
        cls, headers: Mapping[str, str], unit: str, now: float
    ) -> "UsageWindow|None":
        limit = _header_count(headers.get(f"x-ratelimit-limit-{unit}", ""))
        remaining = _header_count(headers.get(f"x-ratelimit-remaining-{unit}", ""))
        reset = reset_time(headers.get(f"x-ratelimit-reset-{unit}", ""), now)
        if limit is None and remaining is None and reset is None:
            return None
        return cls(
            label=unit.title(), limit=limit, remaining=remaining, resets_at=reset
        )

    @classmethod
    def from_subscription(cls, label: str, item: Mapping[str, object]) -> "UsageWindow":
        return cls(
            label=label,
            minutes=number(item.get("windowDurationMins")),
            used_percent=number(item.get("usedPercent")),
            resets_at=number(item.get("resetsAt")),
        )


class Quota(Strict):
    source: Literal["subscription", "headers"]
    checked_at: int
    windows: list[UsageWindow]
    plan: str | None = None
    model: str | None = None
    reset_credits: int | None = None
    ordinary_usage_allowed: bool | None = None


class Totals(Strict):
    requests: int = 0
    tokens: int = 0
    unreported: int = 0


class ProviderUsage(Strict):
    day: Totals
    month: Totals
    last_used: int | None
    subscription: bool
    quota: Quota | None


def number(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 2**53 else None


def subscription_quota(result: Mapping[str, Any]) -> Quota:
    main = result.get("rateLimits") or {}
    buckets = dict(result.get("rateLimitsByLimitId") or {})
    if main:
        buckets.setdefault(main.get("limitId") or "codex", main)
    windows = [
        UsageWindow.from_subscription(bucket.get("limitName") or key, item)
        for key, bucket in buckets.items()
        for slot in ("primary", "secondary")
        if (item := bucket.get(slot))
    ]
    reset = result.get("rateLimitResetCredits") or {}
    return Quota(
        source="subscription",
        checked_at=int(time.time()),
        windows=windows,
        plan=(buckets.get("codex") or {}).get("planType") or main.get("planType"),
        reset_credits=number(reset.get("availableCount")),
        ordinary_usage_allowed=result.get("ordinaryUsageAllowed"),
    )


def cache_quota(account: "Account", report: Quota | None) -> None:
    account.usage_report = report
    account.usage_until = time.monotonic() + (15 if report else 5)


async def read_quota(account: "Account") -> Quota | None:
    # Separate from routing observations and the reset-credit ledger.
    async with account.usage_lock:
        if time.monotonic() >= account.usage_until:
            try:
                report = subscription_quota(await account.rpc(READ))
            except ERRORS:
                report = None
            cache_quota(account, report)
        return account.usage_report


def header_quota(headers: Mapping[str, str], model: str) -> dict[str, Any] | None:
    now = time.time()
    windows = [
        window
        for unit in ("requests", "tokens")
        if (window := UsageWindow.from_headers(headers, unit, now))
    ]
    if windows:
        return Quota(
            source="headers", checked_at=int(now), model=model, windows=windows
        ).model_dump()
    return None


def activity_update(
    meter: "Meter", previous: dict[str, Any] | None, total: int
) -> dict[str, Any]:
    """Merge connection counters while settlement holds the workspace lock."""
    a = dict(previous or {})
    if meter.report and meter.report["checked_at"] >= a.get("quota", {}).get(
        "checked_at", 0
    ):
        a["quota"] = meter.report
    if meter.sent:
        a["last_used"] = max(int(meter.started), a.get("last_used", 0))
        update_usage(a, meter, total, count_request=True)
    return a


async def get_usage(
    engine: AsyncEngine, pools: "dict[str, Pool] | None", owner: str, name: str
) -> ProviderUsage:
    async def load() -> tuple[bool, dict[str, Any]]:
        async with AsyncSession(engine) as s:
            row = await db.require_workspace(s, owner)
            subscription = (
                row.config["accounts"].get(name, {}).get("auth", "chatgpt") == "chatgpt"
                and name in row.config["accounts"]
            )
            if (
                name not in row.config["accounts"]
                and name not in row.config["providers"]
            ):
                raise HTTPException(404, "Unknown connection")
            data = await s.get(db.ConnectionUsage, (owner, name))
            return subscription, data.activity if data else {}

    subscription, activity = await load()
    quota = activity.get("quota")
    if subscription:
        pool = (pools or {}).get(owner)
        account = (
            next((a for a in pool.accounts if a.name == name), None) if pool else None
        )
        quota = await read_quota(account) if account and not account.api else None
    now = time.time()

    def totals(period: str) -> Totals:
        current = usage(activity, period, now)
        return Totals(**{k: current.get(k, 0) for k in Totals.model_fields})

    return ProviderUsage(
        day=totals("day"),
        month=totals("month"),
        last_used=activity.get("last_used"),
        subscription=subscription,
        quota=quota,
    )

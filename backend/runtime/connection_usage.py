"""Read-only provider limits and per-connection Chat Completions activity."""

import asyncio
import re
import time
from typing import Literal

import catalog
import database as db
from fastapi import HTTPException
from pool import READ
from settings import Strict
from token_policy import usage, window


class UsageWindow(Strict):
    label: str
    minutes: int | None = None
    used_percent: int | None = None
    resets_at: int | None = None
    limit: int | None = None
    remaining: int | None = None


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


def number(value):
    return value if type(value) is int and 0 <= value < 2**53 else None


def subscription_quota(result):
    main = result.get("rateLimits") or {}
    buckets = dict(result.get("rateLimitsByLimitId") or {})
    if main:
        buckets.setdefault(main.get("limitId") or "codex", main)
    windows = []
    for key, bucket in buckets.items():
        for slot in ("primary", "secondary"):
            item = bucket.get(slot)
            if item:
                windows.append(
                    UsageWindow(
                        label=bucket.get("limitName") or key,
                        minutes=number(item.get("windowDurationMins")),
                        used_percent=number(item.get("usedPercent")),
                        resets_at=number(item.get("resetsAt")),
                    )
                )
    credits = result.get("rateLimitResetCredits") or {}
    return Quota(
        source="subscription",
        checked_at=int(time.time()),
        windows=windows,
        plan=(buckets.get("codex") or {}).get("planType") or main.get("planType"),
        reset_credits=number(credits.get("availableCount")),
        ordinary_usage_allowed=result.get("ordinaryUsageAllowed"),
    )


async def read_quota(account):
    # Separate from routing observations and the reset-credit ledger.
    async with account.usage_lock:
        if time.monotonic() >= account.usage_until:
            try:
                account.usage_report = subscription_quota(await account.rpc(READ))
            except catalog.ERRORS:
                account.usage_report = None
            account.usage_until = time.monotonic() + (15 if account.usage_report else 5)
        return account.usage_report


def reset_time(value, now):
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1, "ms": 0.001}
    if len(value) > 48 or not re.fullmatch(
        r"(?:[0-9]+(?:\.[0-9]+)?(?:ms|[dhms]))+", value
    ):
        return None
    seconds = sum(
        float(n) * units[u] for n, u in re.findall(r"([0-9.]+)(ms|[dhms])", value)
    )
    return int(now + seconds) if seconds <= 366 * 86400 else None


def header_quota(headers, model):
    now = time.time()
    windows = []
    for unit in ("requests", "tokens"):

        def count(field, unit=unit):
            value = headers.get(f"x-ratelimit-{field}-{unit}", "")
            return int(value) if re.fullmatch("[0-9]{1,15}", value) else None

        limit, remaining = count("limit"), count("remaining")
        reset = reset_time(headers.get(f"x-ratelimit-reset-{unit}", ""), now)
        if any(v is not None for v in (limit, remaining, reset)):
            windows.append(
                UsageWindow(
                    label=unit.title(),
                    limit=limit,
                    remaining=remaining,
                    resets_at=reset,
                )
            )
    if windows:
        return Quota(
            source="headers", checked_at=int(now), model=model, windows=windows
        ).model_dump()
    return None


def record(session, meter, total):
    # Serialize with rename/deletion. Never charge a replacement with the same name.
    revision = session.exec(
        db.select(db.Workspace.revision)
        .where(db.Workspace.id == meter.owner)
        .with_for_update()
    ).first()
    if revision != meter.revision:
        return
    from measurements import record as measure

    measure(session, meter)
    row = session.get(db.ConnectionUsage, (meter.owner, meter.connection))
    if not row:
        row = db.ConnectionUsage(owner=meter.owner, name=meter.connection)
        session.add(row)
    a = dict(row.activity)
    if meter.report and meter.report["checked_at"] >= a.get("quota", {}).get(
        "checked_at", 0
    ):
        a["quota"] = meter.report
    if meter.sent:
        now = time.time()
        a["last_used"] = max(int(meter.started), a.get("last_used", 0))
        for period in ("day", "month"):
            if window(period, meter.started) != window(period, now):
                continue
            old = usage(a, period, now)
            a[period] = {
                "window": window(period, now),
                "requests": old.get("requests", 0) + 1,
                "tokens": old.get("tokens", 0) + total,
                "unreported": old.get("unreported", 0) + int(not total),
            }
    row.activity = a


async def get_usage(engine, pools, owner, name):
    def load():
        with db.Session(engine) as s:
            row = s.get(db.Workspace, owner)
            subscription = (
                row.config["accounts"].get(name, {}).get("auth", "chatgpt") == "chatgpt"
                and name in row.config["accounts"]
            )
            if (
                name not in row.config["accounts"]
                and name not in row.config["providers"]
            ):
                raise HTTPException(404, "Unknown connection")
            data = s.get(db.ConnectionUsage, (owner, name))
            return subscription, data.activity if data else {}

    subscription, activity = await asyncio.to_thread(load)
    quota = activity.get("quota")
    if subscription:
        pool = (pools or {}).get(owner)
        account = (
            next((a for a in pool.accounts if a.name == name), None) if pool else None
        )
        quota = await read_quota(account) if account and not account.api else None
    now = time.time()

    def totals(period):
        current = usage(activity, period, now)
        return Totals(**{k: current.get(k, 0) for k in Totals.model_fields})

    return ProviderUsage(
        day=totals("day"),
        month=totals("month"),
        last_used=activity.get("last_used"),
        subscription=subscription,
        quota=quota,
    )

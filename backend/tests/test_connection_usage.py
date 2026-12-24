"""Provider quota normalization and read-only cache behavior."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from inference.pool import READ, Account
from observability import connection_usage as usage


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0s", 100),
        ("500ms", 101),
        ("1h2m3.5s", 3824),
        ("366d", 100 + 366 * 86400),
        ("366d1ms", None),
        ("1m 30s", None),
        ("1s!", None),
        ("1.2.3s", None),
        ("0s" * 25, None),
        ("", None),
    ],
)
def test_reset_duration(value, expected):
    assert usage.reset_time(value, 100.5) == expected


def test_partial_header_windows_preserve_zero_and_skip_invalid_counts():
    headers = {
        "x-ratelimit-remaining-requests": "0",
        "x-ratelimit-limit-requests": "-1",
        "x-ratelimit-limit-tokens": "1" * 16,
        "x-ratelimit-reset-tokens": "invalid",
    }
    (window,) = usage.header_quota(headers, "m")["windows"]
    assert window["label"] == "Requests"
    assert window["remaining"] == 0
    assert window["limit"] is None
    del headers["x-ratelimit-remaining-requests"]
    assert usage.header_quota(headers, "m") is None


async def test_routing_and_usage_reads_share_quota_expiry(monkeypatch):
    now = 100
    monkeypatch.setattr(
        usage, "time", SimpleNamespace(time=lambda: now, monotonic=lambda: now)
    )
    account = Account("personal", "ws://unused")
    account.rpc = AsyncMock(
        return_value={"rateLimits": {"primary": {"usedPercent": 0}}}
    )
    await account._refresh()
    assert account.usage_until == 115
    assert await usage.read_quota(account) is account.usage_report
    account.rpc.assert_awaited_once_with(READ)
    now = 115
    account.rpc.side_effect = TimeoutError
    assert await asyncio.gather(
        usage.read_quota(account), usage.read_quota(account)
    ) == [None, None]
    assert account.rpc.await_count == 2
    assert account.usage_until == 120

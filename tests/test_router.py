import asyncio
import sqlite3
import time
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from gateway import configure, gateway, health, token
from pool import CONSUME, READ, Account, Limits, Pool
from pydantic import ValidationError
from settings import Settings
from starlette.testclient import WebSocketDenialResponse


def quota(usage=100, wait=7200, credits=2):
    return {
        "rateLimits": {
            "primary": {"usedPercent": usage, "resetsAt": int(time.time()) + wait}
        },
        "rateLimitResetCredits": {"availableCount": credits},
    }


def worker(name, data, outcome="reset"):
    a = Account(name, "ws://localhost:0")

    async def rpc(method, params=None):
        if method == READ:
            return data
        assert method == CONSUME and params["idempotencyKey"]
        if outcome == "timeout":
            raise TimeoutError
        return {"outcome": outcome}

    a.budget_id = lambda: name
    a.rpc = AsyncMock(side_effect=rpc)
    return a


def spends(a):
    return sum(c.args[0] == CONSUME for c in a.rpc.await_args_list)


async def test_shared_balance_pin_and_exhaustion(tmp_path):
    a, b = worker("a", quota(2)), worker("b", quota(3))
    pool = Pool([a, b], tmp_path / "db", True)
    assert await pool.acquire(None) is a
    assert await pool.acquire(None) is b
    assert await pool.acquire("a") is a
    b.limits = Limits(True)
    assert await pool.acquire(None) is a
    assert await pool.acquire("missing") is None
    assert not spends(a) and not spends(b)


@pytest.mark.parametrize(
    "other",
    [
        quota(99),
        quota(wait=3600),
        quota(wait=0),
        {},
        {"rateLimits": {}},
        {"rateLimits": {"primary": {"usedPercent": 100}}},
    ],
)
async def test_no_reset_when_any_account_has_capacity_is_unknown_or_resets_soon(
    tmp_path, other
):
    a, b = worker("a", quota()), worker("b", other)
    await Pool([a, b], tmp_path / "db", True).before_turn(a, None)
    assert spends(a) == 0


@pytest.mark.parametrize(
    "credits,enabled", [(1, True), (0, True), (None, True), (4, False)]
)
async def test_reserve_and_switch(tmp_path, credits, enabled):
    a = worker("a", quota(credits=credits))
    await Pool([a], tmp_path / "db", enabled).before_turn(a, None)
    assert spends(a) == 0


@pytest.mark.parametrize(
    "outcome", ["reset", "alreadyRedeemed", "nothingToReset", "noCredit", "timeout"]
)
async def test_one_durable_attempt_even_on_timeout(tmp_path, outcome):
    a, b = worker("a", quota(), outcome), worker("b", quota(2))
    db = tmp_path / "ledger"
    pool = Pool([a, b], db, True)
    await asyncio.gather(*(pool.before_turn(a, "a") for _ in range(5)))
    await Pool([a, b], db, True).before_turn(a, "a")
    assert spends(a) == 1
    assert a.rpc.await_args_list[-1].args[0] == READ
    with sqlite3.connect(db) as conn:
        assert conn.execute("select outcome from attempts").fetchone()[0] == (
            "unknown" if outcome == "timeout" else outcome
        )
        conn.execute("update attempts set at=at-86401")
    await pool.before_turn(a, "a")
    assert spends(a) == 2


async def test_refresh_before_use(tmp_path):
    a = worker("a", quota(2))
    a.checked = time.monotonic()
    a.limits = Limits(True, int(time.time()) + 7200, 3)
    await Pool([a], tmp_path / "db", True).before_turn(a, None)
    assert spends(a) == 0


def test_multi_bucket_and_secondary():
    data = quota(1)
    data["rateLimitsByLimitId"] = {
        "codex": {
            "primary": {"usedPercent": 10},
            "secondary": {"usedPercent": 100, "resetsAt": 400},
        }
    }
    assert Limits.parse(data) == Limits(True, 400, 2)


def test_private_health_and_denial():
    account = Account("x", "ws://127.0.0.1:1")
    with TestClient(health([account], False)) as client:
        assert client.get("/readyz").status_code == 503
        assert client.get("/openapi.json").status_code == 404
    cfg = Settings(
        cert="cert",
        key="key",
        accounts={"a": {}},
        projects={"app": {"token_file": "token", "codex": True}},
    )
    with TestClient(gateway(cfg, {token("x" * 32): "app"}, pool=object())) as client:
        for headers in ({}, {"authorization": "Bearer bad"}):
            with (
                pytest.raises(WebSocketDenialResponse) as error,
                client.websocket_connect("/", headers=headers),
            ):
                pytest.fail()
            assert error.value.status_code == 401
    with pytest.raises(ValueError):
        token("short")


def test_settings_and_persistent_login(tmp_path):
    params = {
        "cert": "cert",
        "key": "key",
        "accounts": {"a": {"api_key_file": "optional"}},
        "projects": {"web": {"token_file": "t", "codex": True}},
    }
    assert Settings(**params).accounts["a"].auth == "chatgpt"
    for changes in (
        {"accounts": {"..": {}}},
        {"accounts": {"b": {"auth": "api"}}},
        {"projects": {"foo": {"pin": "absent", "token_file": "t"}}},
    ):
        with pytest.raises(ValidationError):
            Settings(**(params | changes))
    home = tmp_path / "a"
    configure(home)
    (home / "auth.json").write_text("fixture")
    configure(home)
    assert (home / "auth.json").read_text() == "fixture"
    assert (home / "config.toml").stat().st_mode & 0o777 == 0o600


def test_same_login_cannot_reset_again_under_an_alias(tmp_path):
    first = Account("first", "ws://localhost", home=tmp_path)
    second = Account("second", "ws://localhost", home=tmp_path)
    assert first.budget_id() is None
    (tmp_path / "auth.json").write_text('{"tokens":{"account_id":"synthetic"}}')
    assert first.budget_id() == second.budget_id()
    assert first.budget_id() and "synthetic" not in first.budget_id()

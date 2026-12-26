import asyncio
import json
import time
from unittest.mock import AsyncMock, Mock

import pytest
from config.settings import Settings
from fastapi.testclient import TestClient
from gateway import configure, gateway, health
from inference.pool import CONSUME, READ, Account, Limits, Pool
from pydantic import ValidationError
from starlette.testclient import WebSocketDenialResponse
from storage import database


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
        assert method == CONSUME
        assert params["idempotencyKey"]
        if outcome == "timeout":
            raise TimeoutError
        return {"outcome": outcome}

    a.budget_id = lambda: name
    a.rpc = AsyncMock(side_effect=rpc)
    return a


def spends(a):
    return sum(c.args[0] == CONSUME for c in a.rpc.await_args_list)


async def test_shared_balance_pin_and_exhaustion(ledger):
    a, b = worker("a", quota(2)), worker("b", quota(3))
    pool = Pool([a, b], ledger, True)
    assert await pool.acquire(None) is a
    assert await pool.acquire(None) is b
    assert await pool.acquire("a") is a
    b.limits = Limits(True)
    assert await pool.acquire(None) is a
    assert await pool.acquire("missing") is None
    assert not spends(a)
    assert not spends(b)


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
    ledger, other
):
    a, b = worker("a", quota()), worker("b", other)
    await Pool([a, b], ledger, True).before_turn(a, None)
    assert spends(a) == 0


@pytest.mark.parametrize(
    "credits,enabled", [(1, True), (0, True), (None, True), (4, False)]
)
async def test_reserve_and_switch(ledger, credits, enabled):
    a = worker("a", quota(credits=credits))
    await Pool([a], ledger, enabled).before_turn(a, None)
    assert spends(a) == 0


@pytest.mark.parametrize(
    "outcome", ["reset", "alreadyRedeemed", "nothingToReset", "noCredit", "timeout"]
)
async def test_one_durable_attempt_even_on_timeout(ledger, outcome):
    a, b = worker("a", quota(), outcome), worker("b", quota(2))
    pool = Pool([a, b], ledger, True)
    await asyncio.gather(*(pool.before_turn(a, "a") for _ in range(5)))
    await Pool([a, b], ledger, True).before_turn(a, "a")
    assert spends(a) == 1
    assert a.rpc.await_args_list[-1].args[0] == READ
    async with database.AsyncSession(ledger.engine) as session, session.begin():
        attempt = (await session.exec(database.select(database.ResetAttempt))).one()
        assert attempt.outcome == ("unknown" if outcome == "timeout" else outcome)
        attempt.at -= 86401
    await pool.before_turn(a, "a")
    assert spends(a) == 2


async def test_refresh_before_use(ledger):
    a = worker("a", quota(2))
    a.checked = time.monotonic()
    a.limits = Limits(True, int(time.time()) + 7200, 3)
    await Pool([a], ledger, True).before_turn(a, None)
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


def test_private_health_and_denial(storage):
    account = Account("x", "ws://127.0.0.1:1")
    with TestClient(health([account], storage)) as client:
        assert client.get("/readyz").status_code == 503
        assert client.get("/openapi.json").status_code == 404
    cfg = Settings(
        accounts={"a": {}},
        projects={"app": {"codex": True}},
    )
    with TestClient(gateway(cfg, pool=object())) as client:
        for headers in ({}, {"authorization": "Bearer bad"}):
            with (
                pytest.raises(WebSocketDenialResponse) as error,
                client.websocket_connect("/", headers=headers),
            ):
                pytest.fail()
            assert error.value.status_code == 401


def test_settings_and_persistent_login(tmp_path):
    params = {
        "accounts": {"a": {}},
        "projects": {"web": {"codex": True}},
    }
    assert Settings(**params).accounts["a"].auth == "chatgpt"
    for changes in (
        {"accounts": {"..": {}}},
        {"accounts": {"b": {"auth": "unknown"}}},
        {"projects": {"foo": {"pin": "absent"}}},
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
    assert first.budget_id()
    assert "synthetic" not in first.budget_id()


async def test_reset_finish_requires_a_reservation(ledger):
    with pytest.raises(ValueError, match="Reset attempt not found"):
        await ledger.finish("unknown", "reset")
    assert await ledger.recent() == set()


async def test_reset_reservation_is_atomic_across_pools(storage):
    first, second = [database.ResetLedger(storage, "local") for _ in range(2)]
    results = await asyncio.gather(
        first.reserve("shared", "a"),
        second.reserve("shared", "b"),
    )
    assert sorted(results) == [False, True]
    assert await first.recent() == {"shared"}
    async with database.AsyncSession(storage) as s, s.begin():
        s.add(database.Workspace(id="other", config={}))
    other = database.ResetLedger(storage, "other")
    assert await other.recent() == set()
    assert await other.reserve("shared", "a")


async def test_readiness_tracks_restored_schema_and_drain(storage):
    from sqlalchemy import text

    stopping = asyncio.Event()
    with TestClient(health([], storage, stopping)) as client:
        assert client.get("/livez").status_code == 200
        assert client.get("/readyz").status_code == 200
        async with storage.begin() as conn:
            head = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            await conn.execute(text("UPDATE alembic_version SET version_num='stale'"))
        assert client.get("/livez").status_code == 200
        assert client.get("/readyz").status_code == 503
        async with storage.begin() as conn:
            await conn.execute(
                text("UPDATE alembic_version SET version_num=:head"), {"head": head}
            )
        assert client.get("/readyz").status_code == 200
        stopping.set()
        assert client.get("/livez").status_code == 200
        assert client.get("/readyz").status_code == 503


async def test_reset_reservation_rechecks_nearest_window_under_lock(ledger):
    now = int(time.time())
    assert not await ledger.reserve("account", "late", reset_at=now + 3600)
    assert not await ledger.recent()
    assert await ledger.reserve("account", "eligible", reset_at=now + 7200)


async def test_reset_skips_changed_subscription_identity(ledger):
    account = worker("a", quota())
    identities = iter(("original", "replacement"))
    account.budget_id = lambda: next(identities)
    await Pool([account], ledger, True).before_turn(account, None)
    assert not spends(account)
    assert not await ledger.recent()


async def test_acquire_rechecks_pool_after_refresh(ledger):
    removed, current = worker("a", quota(1)), worker("b", quota(1))
    pool = Pool([removed, current], ledger, True)

    async def remove_during_refresh():
        removed.limits = Limits(False)
        pool.accounts.remove(removed)

    removed.refresh = remove_during_refresh
    assert await pool.acquire(frozenset({"a", "b"})) is current
    assert removed.active == 0
    assert current.active == 1


async def test_acquire_prefers_reset_eligible_account_before_load(ledger):
    exhausted = worker("a", quota(credits=1))
    eligible = worker("b", quota())
    eligible.active = 2
    pool = Pool([exhausted, eligible], ledger, True)
    assert await pool.acquire(None) is eligible
    assert not spends(eligible)
    assert await pool.acquire("a") is exhausted


@pytest.mark.parametrize("case", ["reset", "api", "exhausted"])
async def test_direct_account_keeps_required_checks(case):
    a = worker("a", quota())
    a.supports = AsyncMock(return_value=True)
    if case == "api":
        a.api = True
        a.rpc = AsyncMock(return_value={"account": {"type": "apiKey"}})
    if case == "exhausted":
        a.limits = Limits(True)
    pool = Pool([a], None, case == "reset")
    if case == "reset":
        a.rpc = AsyncMock(return_value=quota(10))
    assert await pool.acquire_direct("a", "model") is a
    assert a.active == 1
    assert a.limits.exhausted == (case == "exhausted")
    if case == "api":
        a.rpc.assert_awaited_once_with("account/read", {"refreshToken": False})
    else:
        a.rpc.assert_awaited_once_with(READ)


async def test_direct_account_must_still_list_model_and_remain_available():
    from inference.pool import ModelMissing

    a = worker("a", quota())
    pool = Pool([a], None, False)
    assert await pool.acquire_direct("missing", "model") is None
    a.supports = AsyncMock(return_value=False)
    with pytest.raises(ModelMissing):
        await pool.acquire_direct("a", "model")
    a.supports = AsyncMock(return_value=None)
    assert await pool.acquire_direct("a", "model") is None

    async def removed(model):
        pool.accounts.clear()
        return True

    a.supports = removed
    assert await pool.acquire_direct("a", "model") is None
    a.rpc.assert_not_awaited()
    assert a.active == 0


def test_subscription_budget_requires_fresh_matching_windows(monkeypatch):
    from inference.pool import quota_delay

    monkeypatch.setattr("inference.pool.time.time", lambda: 1000)
    report = {
        "source": "subscription",
        "checked_at": 990,
        "windows": [{"minutes": 45, "used_percent": 79, "resets_at": 1100}],
    }
    assert quota_delay({"45": 80}, report) is None
    assert quota_delay({"45": 79}, report) == 100
    assert quota_delay({"300": 90}, report) == 20
    assert quota_delay({"45": 80}, dict(report, checked_at=950)) == 20
    assert quota_delay({"45": 80}, None) == 20
    report["windows"].append({"minutes": 45, "used_percent": 90, "resets_at": 1400})
    assert quota_delay({"45": 79}, report) == 400
    report["windows"][1]["resets_at"] = 999
    assert quota_delay({"45": 95}, report) == 20


@pytest.mark.parametrize("binary", [False, True])
async def test_relay_forwards_worker_json_as_text(binary: bool, ledger) -> None:
    from fastapi import FastAPI, WebSocket
    from gateway import relay

    api = FastAPI()
    account = Account("a", "ws://local")
    pool = Pool([account], ledger, False)
    payload = '{"method":"turn/started","params":{"threadId":"t"}}'

    async def frames():
        yield payload.encode() if binary else payload

    @api.websocket("/")
    async def socket(ws: WebSocket):
        await ws.accept()
        await relay(ws, frames(), pool, account, None)
        await ws.close()

    with TestClient(api) as client, client.websocket_connect("/") as ws:
        assert ws.receive_text() == payload


async def test_device_login_without_home_discarded(storage, tmp_path, monkeypatch):
    from api.subscriptions import Pending, Subscriptions
    from fastapi import HTTPException
    from gateway import Workers

    workers = Workers(tmp_path, storage)
    manager = Subscriptions(storage, workers)
    account = Account("a", "ws://local")
    monkeypatch.setattr(workers, "alive", lambda account: True)
    stop = AsyncMock()
    monkeypatch.setattr(workers, "stop", stop)
    login = asyncio.create_task(asyncio.sleep(0))
    await login
    expiry = asyncio.get_running_loop().call_later(
        900, manager.schedule_expiry, "owner", "attempt"
    )
    manager.pending["owner"] = Pending(
        "a", "session", "attempt", account, login, expiry
    )
    with pytest.raises(HTTPException) as error:
        await manager.poll({"owner": "owner", "csrf": "session"}, "attempt")
    assert error.value.status_code == 400
    assert expiry.cancelled()
    assert not manager.pending
    stop.assert_awaited_once_with(account)


async def test_device_login_requires_home_before_connecting(monkeypatch):
    from api import subscriptions

    connect = Mock()
    monkeypatch.setattr(subscriptions, "connect", connect)
    challenge = asyncio.get_running_loop().create_future()
    with pytest.raises(ValueError, match="account home"):
        await subscriptions.authorize(Account("a", "ws://local"), challenge)
    connect.assert_not_called()
    assert not challenge.done()


@pytest.mark.parametrize(
    "invalid", [None, "login", "account", "refused", "missing_file", "wrong_kind"]
)
async def test_device_login_worker_replies(tmp_path, monkeypatch, invalid):
    from api import subscriptions

    worker = AsyncMock()
    monkeypatch.setattr(subscriptions, "connect", Mock(return_value=worker))
    socket = worker.__aenter__.return_value
    url = "https://auth.openai.com/codex/device"
    login = {
        "loginId": "current",
        "userCode": "FAKE-1234",
        "verificationUrl": url,
        "type": "chatgptDeviceCode",
    }
    socket.recv.side_effect = [
        json.dumps(message)
        for message in (
            {"id": 1, "result": {}},
            {"id": 2, "result": [] if invalid == "login" else login},
            {"method": "account/updated"},
            {
                "method": "account/login/completed",
                "params": {"loginId": "other", "success": False},
            },
            {
                "method": "account/login/completed",
                "params": {"loginId": "current", "success": invalid != "refused"},
            },
            {
                "id": 3,
                "result": {
                    "account": (
                        []
                        if invalid == "account"
                        else {
                            "type": "apiKey" if invalid == "wrong_kind" else "chatgpt"
                        }
                    )
                },
            },
        )
    ]
    if invalid != "missing_file":
        (tmp_path / "auth.json").write_text("{}")
    account = Account("a", "ws://local", home=tmp_path)
    challenge = asyncio.get_running_loop().create_future()
    if invalid in ("refused", "wrong_kind", "missing_file"):
        with pytest.raises(
            ValueError, match="refused" if invalid == "refused" else "incomplete"
        ):
            await subscriptions.authorize(account, challenge)
    elif invalid:
        with pytest.raises(TypeError, match="Invalid"):
            await subscriptions.authorize(account, challenge)
    else:
        await subscriptions.authorize(account, challenge)
    if invalid == "login":
        assert not challenge.done()
    else:
        assert challenge.result() == (url, "FAKE-1234")

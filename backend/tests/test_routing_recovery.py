"""Prove admission, recovery, and affinity use current state after I/O."""

import json
import time
from unittest.mock import AsyncMock

import pytest
from config.settings import CircuitBreaker
from fastapi import Request
from identity.token_policy import Meter, Policy
from inference import affinity, circuits
from inference.execution import Execution
from inference.pool import READ, Account, Limits, Pool, quota_delay
from storage import database as db
from test_router import quota, worker
from test_routing import DATA, seed
from websockets.asyncio.server import serve


@pytest.fixture
async def run(storage):
    revision = await seed(storage, Policy())
    async with db.AsyncSession(storage) as session:
        token = await session.get(db.ApiToken, db.digest("air_test"))
        meter = Meter(storage, token, revision)
    request = Request({"type": "http", "headers": [], "token_meter": meter})
    result = Execution(request, None, DATA, None, None)
    meter.run = result
    meter.circuit_key = ("local", "a", "m")
    return result


async def test_revoked_token_cannot_recreate_an_affinity_pin_after_a_fallback(run):
    run.pin_key = affinity.digest(run.meter, "test", None, None, "session")
    run.pin_target = "secondary"
    run.fallback = True
    run.report["outcome"] = "completed"
    async with db.AsyncSession(run.meter.engine) as session, session.begin():
        token = await session.get(db.ApiToken, run.meter.digest)
        await session.delete(token)
    async with db.AsyncSession(run.meter.engine) as session, session.begin():
        await affinity.save(session, run)
        assert await session.get(db.SessionPin, run.pin_key) is None


async def test_disabled_breaker_preserves_open_state_but_admits_traffic(run):
    meter = run.meter
    now = time.time()
    meter.breaker = CircuitBreaker(enabled=False)
    row = db.ProviderCircuit(
        owner=meter.owner,
        connection="a",
        model="m",
        revision=meter.revision,
        retry_at=now + 60,
        reason="timeout",
        failures=3,
        updated=now,
    )
    async with db.AsyncSession(meter.engine) as session, session.begin():
        session.add(row)
        await session.flush()
        assert circuits.delay(row, meter.breaker, now) == 0
        assert await circuits.admit(session, meter, now) is None
        assert meter.probe is None
        meter.breaker = None
        meter.observation.finished = now
        await circuits.observe(session, meter, row)
        await session.flush()
        health = await circuits.describe(session, meter.owner, meter.revision)
        assert health["a"][0]["state"] == "open"
        assert health["a"][0]["failures"] == 3


async def test_late_recovery_cannot_close_a_breaker_after_its_probe_was_replaced(run):
    meter = run.meter
    meter.breaker = CircuitBreaker()
    now = time.time()
    row = db.ProviderCircuit(
        owner=meter.owner,
        connection="a",
        model="m",
        revision=meter.revision,
        retry_at=now - 60,
        reason="timeout",
        failures=3,
        updated=now,
    )
    async with db.AsyncSession(meter.engine) as session, session.begin():
        session.add(row)
        await session.flush()
        assert await circuits.admit(session, meter, now) is None
        assert meter.probe is row
        row.probes = {"replacement": now + 60}
        meter.observation.finished = now
        await circuits.observe(session, meter, row)
        await session.flush()
        health = await circuits.describe(session, meter.owner, meter.revision)
        assert health["a"][0]["state"] == "half_open"
        assert row.probes == {"replacement": now + 60}


def test_unknown_limit_without_a_blocked_window_is_not_evidence_of_capacity():
    data = quota(usage=50)
    data["rateLimits"]["rateLimitReachedType"] = "unknown"
    with pytest.raises(ValueError, match="Unknown limit"):
        Limits.parse(data)
    assert quota_delay({}, None) is None


@pytest.mark.parametrize("account_id", [None, "   ", 100])
def test_unidentified_account_has_no_reset_budget(tmp_path, account_id):
    account = Account("personal", "ws://local", home=tmp_path)
    (tmp_path / "auth.json").write_text(
        json.dumps({"tokens": {"account_id": account_id}})
    )
    assert account.budget_id() is None
    assert Account("unbound", "ws://local").budget_id() is None


@pytest.mark.parametrize("close", [False, True])
async def test_missing_worker_result_cannot_admit_a_budgeted_request(close):
    async def handler(socket):
        first = json.loads(await socket.recv())
        await socket.send(json.dumps({"id": first["id"], "result": {}}))
        await socket.recv()
        call = json.loads(await socket.recv())
        assert call["method"] == READ
        if not close:
            await socket.send(json.dumps({"id": call["id"], "result": []}))

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        account = Account("a", f"ws://127.0.0.1:{port}")
        assert await account.budget_delay({"60": 90}) == 20
        assert account.limits is None
        assert account.usage_report is None


async def test_recovery_while_reading_reset_credits_invalidates_the_spend(ledger):
    account = worker("a", quota())
    await account.refresh()
    assert account.limits.exhausted

    async def recovered():
        account.limits = Limits(False)
        return set()

    ledger.recent = AsyncMock(side_effect=recovered)
    pool = Pool([account], ledger, True)
    assert await pool.candidates([account]) == {}
    assert not account.limits.exhausted

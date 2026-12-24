"""PostgreSQL rate limits share the admission transaction across replicas."""

import asyncio
import time
from unittest.mock import patch

from identity.token_policy import Meter, Policy
from sqlalchemy import text
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_routing import seed


async def read_window(storage):
    async with AsyncSession(storage) as session:
        return await session.scalar(text("SELECT rate_window FROM apitoken"))


async def meter_for(storage):
    async with AsyncSession(storage) as session:
        token = await session.get(db.ApiToken, db.digest("air_test"))
        workspace = await session.get(db.Workspace, "local")
        return Meter(storage, token, workspace.revision)


async def test_exact_boundary_retry_and_continuation(storage):
    await seed(storage, Policy(rpm=2))
    meter = await meter_for(storage)
    with patch("identity.token_policy.time", wraps=time) as clock:
        clock.time.return_value = 1000.25
        assert await meter.begin() is None
        clock.time.return_value = 1010.75
        assert await meter.begin() is None
        clock.time.return_value = 1020.5
        assert await meter.begin() == "token_rate_limit"
        assert meter.retry_after == 40
        assert await meter.begin(continuation=True) is None
        assert await read_window(storage) == [1000.25, 1010.75]
        clock.time.return_value = 1060.25
        assert await meter.begin() is None
        assert await read_window(storage) == [1010.75, 1060.25]


async def test_pending_budget_rolls_back_slot(storage):
    await seed(storage, Policy(rpm=2, budget=100))
    meter = await meter_for(storage)
    assert await meter.begin() is None
    first = meter.started
    assert await meter.begin() == "token_budget_pending"
    assert await read_window(storage) == [first]


async def test_concurrent_last_slot_and_disabling_limit(storage):
    await seed(storage, Policy(rpm=1))
    a, b = await meter_for(storage), await meter_for(storage)
    results = await asyncio.gather(a.begin(), b.begin())
    assert results.count(None) == results.count("token_rate_limit") == 1
    assert len(await read_window(storage)) == 1
    async with AsyncSession(storage) as session, session.begin():
        token = await session.get(db.ApiToken, db.digest("air_test"))
        token.policy = Policy().model_dump()
    meter = await meter_for(storage)
    assert await meter.begin() is None
    assert await read_window(storage) is None


async def test_clock_skew_expires_entries_anywhere_in_window(storage):
    await seed(storage, Policy(rpm=2))
    meter = await meter_for(storage)
    with patch("identity.token_policy.time", wraps=time) as clock:
        for stamp in (1010, 1000, 1060):
            clock.time.return_value = stamp
            assert await meter.begin() is None
    assert await read_window(storage) == [1010, 1060]

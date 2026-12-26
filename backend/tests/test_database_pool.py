"""Exercise real psycopg connections, including a server-side disconnect."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from storage import database as db


@pytest.fixture
async def pool(monkeypatch):
    engine = db.engine(pool_size=1, max_overflow=0)
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(db, "time", SimpleNamespace(monotonic=lambda: clock.now))
    ping = Mock(wraps=engine.dialect.do_ping)
    monkeypatch.setattr(engine.dialect, "do_ping", ping)
    try:
        yield engine, clock, ping
    finally:
        await engine.dispose()


async def backend_pid(engine):
    async with engine.connect() as conn:
        return await conn.scalar(text("SELECT pg_backend_pid()"))


async def test_hot_checkouts_do_not_extend_health_deadline(pool):
    engine, clock, ping = pool
    pid = await backend_pid(engine)
    for fraction in (0.1, 0.5, 0.9):
        clock.now = db.PING_INTERVAL * fraction
        assert await backend_pid(engine) == pid
    ping.assert_not_called()
    clock.now = db.PING_INTERVAL
    assert await backend_pid(engine) == pid
    assert await backend_pid(engine) == pid
    ping.assert_called_once()
    clock.now += 60
    assert await backend_pid(engine) == pid
    assert ping.call_count == 2


@pytest.mark.parametrize("idle", [0, 60])
async def test_terminated_connection_replaced_before_first_query(pool, idle):
    engine, clock, ping = pool
    pid = await backend_pid(engine)
    clock.now += idle
    control = db.engine()
    try:
        async with control.connect() as conn:
            assert await conn.scalar(
                text("SELECT pg_terminate_backend(:pid, 3000)"), {"pid": pid}
            )
    finally:
        await control.dispose()
    replacement = await backend_pid(engine)
    assert replacement != pid
    assert await backend_pid(engine) == replacement
    ping.assert_called_once()


def unsupported(*args):
    raise ValueError("descriptor out of range")


async def test_socket_check_failure_requires_ping(pool, monkeypatch):
    engine, _, ping = pool
    pid = await backend_pid(engine)
    monkeypatch.setattr(db, "socket_select", SimpleNamespace(select=unsupported))
    assert await backend_pid(engine) == pid
    ping.assert_called_once()


async def test_unrelated_probe_errors_propagate(pool):
    engine, clock, ping = pool
    await backend_pid(engine)
    clock.now = 60
    ping.side_effect = engine.dialect.dbapi.ProgrammingError("probe failed")
    with pytest.raises(ProgrammingError, match="probe failed"):
        await backend_pid(engine)
    ping.assert_called_once()


async def test_closed_driver_is_discarded_before_reuse(pool):
    engine, _, ping = pool
    async with engine.connect() as conn:
        pid = await conn.scalar(text("SELECT pg_backend_pid()"))
        driver = (await conn.get_raw_connection()).driver_connection
    await driver.close()
    assert await backend_pid(engine) != pid
    ping.assert_not_called()


async def test_false_health_probe_invalidates_connection(pool):
    engine, clock, ping = pool
    pid = await backend_pid(engine)
    clock.now = 60
    ping.return_value = False
    assert await backend_pid(engine) != pid
    ping.assert_called_once()


async def test_startup_retries_transient_errors_with_capped_backoff(
    storage, monkeypatch, caplog
):
    from unittest.mock import AsyncMock, call

    delay = AsyncMock()
    monkeypatch.setattr(db, "asyncio", SimpleNamespace(sleep=delay))
    attempts = [
        db.OperationalError("private statement", {}, ConnectionError("private detail")),
        *[db.PoolTimeout("private detail") for _ in range(6)],
        {"model": "ready"},
    ]
    load = AsyncMock(side_effect=attempts)
    with caplog.at_level("INFO", logger="database"):
        assert await db.wait_current(storage, load=load) == {"model": "ready"}
    assert delay.await_args_list == [call(n) for n in (1, 2, 4, 8, 16, 30, 30)]
    assert "PostgreSQL connection restored" in caplog.text
    assert "private" not in caplog.text
    assert await db.wait_current(storage) is None


async def test_schema_mismatch_is_fatal_without_retry(empty_database, monkeypatch):
    from unittest.mock import AsyncMock

    delay = AsyncMock()
    monkeypatch.setattr(db, "asyncio", SimpleNamespace(sleep=delay))
    with pytest.raises(RuntimeError, match="Database migrations required"):
        await db.wait_current(empty_database)
    delay.assert_not_called()

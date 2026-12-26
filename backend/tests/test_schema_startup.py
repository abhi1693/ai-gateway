"""Readiness and retry boundaries for the one-shot database launcher."""

import asyncio
import runpy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import migrate
import pytest
from sqlalchemy.exc import OperationalError
from storage import database as db


async def test_standalone_launcher_reports_ready_only_for_the_current_schema(
    empty_database, monkeypatch, capsys
):
    monkeypatch.setattr(db, "engine", lambda: empty_database)
    await asyncio.to_thread(runpy.run_path, migrate.__file__, run_name="__main__")
    assert capsys.readouterr().out.strip() == "Database schema ready"
    await db.require_current(empty_database)


@pytest.mark.parametrize("timeout", [False, True])
async def test_launcher_retries_connections_within_deadline_and_disposes_engine(
    storage, monkeypatch, capsys, timeout
):
    unavailable = OperationalError(None, {}, ConnectionRefusedError())
    calls = 0

    def connect():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise unavailable
        return storage.connect()

    engine = Mock(
        wraps=storage, connect=connect, dispose=AsyncMock(wraps=storage.dispose)
    )
    monkeypatch.setattr(db, "engine", lambda: engine)
    clock = Mock(side_effect=[100, 160 if timeout else 159])
    monkeypatch.setattr(migrate, "time", SimpleNamespace(monotonic=clock))
    sleep = AsyncMock()
    monkeypatch.setattr(migrate, "asyncio", SimpleNamespace(sleep=sleep))
    if timeout:
        with pytest.raises(OperationalError):
            await migrate.main()
        assert not capsys.readouterr().out
        sleep.assert_not_called()
    else:
        await migrate.main()
        sleep.assert_awaited_once_with(2)
        assert capsys.readouterr().out.strip() == "Database schema ready"
    engine.dispose.assert_awaited_once()

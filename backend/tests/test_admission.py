"""Atomic registration and visibility across independent PostgreSQL connections."""

import asyncio
from types import SimpleNamespace

import database as db
import journal
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlmodel.ext.asyncio.session import AsyncSession
from test_alias_execution import AUTH, CHAT, DIRECT, make, provider
from test_routing import seed
from token_policy import Meter, Policy


async def test_direct_request_combines_authorization_and_registration(storage):
    await seed(storage, Policy())
    statements = []

    @event.listens_for(storage.sync_engine, "before_cursor_execute")
    def observe(conn, cursor, sql, params, context, many):
        statements.append(sql)

    with TestClient(make(storage, provider([])), headers=AUTH) as client:
        response = client.post(CHAT, json=DIRECT)
        assert response.status_code == 200, response.text
    assert sum("register_request(" in sql for sql in statements) == 1
    assert not any("apitoken" in sql and "FOR UPDATE" in sql for sql in statements)


async def test_registration_sees_lease_committed_during_lock_wait(storage):
    await seed(storage, Policy())
    async with AsyncSession(storage) as reader, asyncio.TaskGroup() as tasks:
        token = await reader.get(db.ApiToken, db.digest("air_test"))
        workspace = await reader.get(db.Workspace, "local")
        meter = Meter(storage, token, workspace.revision)
        meter.connection = "a"
        meter.run = SimpleNamespace(
            project=SimpleNamespace(requests_per_minute=100, concurrency=1),
            report={"requested": "a/m", "trace_id": "waiting"},
            alias_path=[],
            lease_seconds=60,
            dedupe=None,
            snapshot=dict,
            timeline=SimpleNamespace(snapshot=dict),
        )
        pid = await reader.scalar(text("SELECT pg_backend_pid()"))
        async with AsyncSession(storage) as writer, writer.begin():
            await writer.get(db.Workspace, "local", with_for_update=True)
            pending = tasks.create_task(journal.register(reader, meter, None, "scope"))
            async with asyncio.timeout(3):
                while not await writer.scalar(
                    text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                    {"pid": pid},
                ):
                    await asyncio.sleep(0.01)
            now = await writer.scalar(
                text("SELECT extract(epoch FROM clock_timestamp())::double precision")
            )
            writer.add(
                db.AdmissionLease(
                    trace_id="first",
                    owner="local",
                    project="app",
                    created=now,
                    expires=now + 60,
                    connection="a",
                )
            )
        error, _, started = await pending
        assert started >= now
        assert error == "project_limit"
        assert await reader.get(db.AdmissionLease, "waiting") is None
        assert await reader.get(db.RequestLog, "waiting") is None


async def test_policy_paused_after_routing_rejects_before_registration(
    storage, monkeypatch
):
    await seed(storage, Policy())
    register = journal.register
    calls = []

    async def pause_then_register(session, meter, *args, **kwargs):
        async with AsyncSession(storage) as writer, writer.begin():
            await writer.get(db.Workspace, meter.owner, with_for_update=True)
            token = await writer.get(db.ApiToken, meter.digest)
            token.policy = Policy(paused=True).model_dump()
        return await register(session, meter, *args, **kwargs)

    monkeypatch.setattr(journal, "register", pause_then_register)
    with TestClient(make(storage, provider(calls)), headers=AUTH) as client:
        response = client.post(CHAT, json=DIRECT)
        assert response.status_code == 401, response.text
    assert not calls
    async with AsyncSession(storage) as session:
        assert (await session.get(db.ApiToken, db.digest("air_test"))).activity == {}
        assert await session.scalar(text("SELECT count(*) FROM admissionlease")) == 0
        assert await session.scalar(text("SELECT count(*) FROM requestlog")) == 0
        assert await session.scalar(text("SELECT count(*) FROM costcall")) == 0

"""Atomic registration and visibility across independent PostgreSQL connections."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from costs import journal
from fastapi.testclient import TestClient
from identity.token_policy import Meter, Policy
from sqlalchemy import event, text
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_alias_execution import AUTH, CHAT, DIRECT, make, provider
from test_routing import seed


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


SECOND = {"authorization": "Bearer air_second"}


async def seed_pair(storage, project="app"):
    await seed(storage, Policy())
    async with AsyncSession(storage) as s, s.begin():
        s.add(
            db.ApiToken(
                owner="local",
                issued_to="owner",
                project=project,
                digest=db.digest("air_second"),
                id="second",
                label="second",
                policy=Policy().model_dump(),
            )
        )


async def test_independent_request_completes_during_settlement(storage, monkeypatch):
    await seed_pair(storage)
    held, release = asyncio.Event(), asyncio.Event()
    settle = journal.settle_request

    async def pause(session, meter, bill):
        accepted = await settle(session, meter, bill)
        if accepted and meter.identifier == "test":
            held.set()
            await release.wait()
        return accepted

    monkeypatch.setattr(journal, "settle_request", pause)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, provider([]))),
        base_url="http://test",
        headers=AUTH,
    ) as client:
        first = asyncio.create_task(client.post(CHAT, json=DIRECT))
        second = None
        try:
            async with asyncio.timeout(5):
                await held.wait()
                async with AsyncSession(storage) as worker:
                    # PostgreSQL has already published the full settlement,
                    # even while the client is paused before session.commit().
                    token = await worker.get(
                        db.ApiToken,
                        db.digest("air_test"),
                        with_for_update={"nowait": True},
                    )
                    usage = await worker.get(
                        db.ConnectionUsage,
                        ("local", "a"),
                        with_for_update={"nowait": True},
                    )
                    assert (
                        token.activity["day"]["tokens"]
                        == usage.activity["day"]["tokens"]
                        == 10
                    )
                    assert (
                        await worker.scalar(text("SELECT expires FROM admissionlease"))
                        == 0
                    )
                    assert (
                        await worker.scalar(
                            text("SELECT tokens FROM costcall WHERE state != 'pending'")
                        )
                        == 10
                    )
                    buckets = await worker.exec(
                        text("SELECT 1 FROM costbucket FOR UPDATE NOWAIT")
                    )
                    assert len(buckets.all()) == 2

                # A subsequent uncommitted accounting update must still block rollup.
                async with (
                    AsyncSession(storage) as writer,
                    AsyncSession(storage) as worker,
                ):
                    await writer.exec(text("UPDATE costcall SET tokens = tokens"))
                    assert (
                        await worker.scalar(text("SELECT count(*) FROM costbucket"))
                        == 2
                    )
                    assert (
                        await worker.scalar(
                            text("SELECT 1 FROM costbucket FOR UPDATE SKIP LOCKED")
                        )
                        is None
                    )
                second = asyncio.create_task(
                    client.post(CHAT, json={**DIRECT, "model": "b/m"}, headers=SECOND)
                )
                # Keep the first client paused until the peer finishes.
                response = await asyncio.shield(second)
                assert response.status_code == 200, response.text
        finally:
            release.set()
            if second:
                await second
            assert (await first).status_code == 200


async def test_shared_connection_counts_both_tokens(storage):
    await seed_pair(storage)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, provider([]))),
        base_url="http://test",
    ) as client:
        results = await asyncio.gather(
            *(client.post(CHAT, json=DIRECT, headers=h) for h in [AUTH, SECOND] * 2)
        )
        assert all(r.status_code == 200 for r in results)
    async with AsyncSession(storage) as s:
        day = (await s.get(db.ConnectionUsage, ("local", "a"))).activity["day"]
        assert (day["requests"], day["tokens"]) == (4, 40)
        for key in ["air_test", "air_second"]:
            assert (await s.get(db.ApiToken, db.digest(key))).activity["day"][
                "tokens"
            ] == 20


def admission_meter(storage, token, revision, *, capacity=1, rpm=100):
    meter = Meter(storage, token, revision)
    meter.connection = "a"
    meter.capacity = capacity
    meter.run = SimpleNamespace(
        project=SimpleNamespace(requests_per_minute=rpm, concurrency=1),
        report={"requested": "a/m", "trace_id": "waiting"},
        alias_path=[],
        lease_seconds=60,
        dedupe=None,
        snapshot=dict,
        timeline=SimpleNamespace(snapshot=dict),
    )
    return meter


@pytest.mark.parametrize(
    "project, connection, created, expires, error, retry",
    [
        ("app", None, 941, 0, "project_limit", 2),  # released, still in RPM window
        ("app", "a", 940, 1000, None, 1),  # both windows end exactly now
        ("app", "b", 939, 1001, "project_limit", 1),  # long-running request
        ("other", "a", 939, 1001, "provider_busy", 1),
        ("other", "b", 999, 1001, None, 1),
    ],
)
async def test_lease_windows(
    storage, project, connection, created, expires, error, retry
):
    revision = await seed(storage, Policy())
    async with AsyncSession(storage) as session:
        token = await session.get(db.ApiToken, db.digest("air_test"))
        meter = admission_meter(storage, token, revision, rpm=1)
        session.add(
            db.AdmissionLease(
                trace_id="prior",
                owner="local",
                project=project,
                connection=connection,
                created=created,
                expires=expires,
            )
        )
        await session.flush()
        result, _, _ = await journal.register(
            session, meter, None, "scope", now=1000, activity={}
        )
        assert result == error
        assert meter.retry_after == retry


@pytest.mark.parametrize(
    "project, provider, expected",
    [
        (None, "a", "project_limit"),  # staged workspace lock
        ("app", "b", "project_limit"),
        ("other", "a", "provider_busy"),
        ("other", "b", None),
    ],
)
async def test_registration_capacity_locks(storage, project, provider, expected):
    await seed_pair(storage, project or "app")
    # Isolate capacity locks from concurrent creation of the first hourly
    # monitoring marker. Include the next hour for boundary crossings.
    async with AsyncSession(storage) as session, session.begin():
        await session.exec(text("""
            INSERT INTO monitorhour(owner, bucket)
            SELECT 'local', floor(extract(epoch FROM now()) / 3600)::bigint * 3600 + delta
            FROM (VALUES (0), (3600)) AS offsets(delta)
        """))
    async with AsyncSession(storage) as reader, asyncio.TaskGroup() as tasks:
        token = await reader.get(db.ApiToken, db.digest("air_test"))
        workspace = await reader.get(db.Workspace, "local")
        meter = admission_meter(
            storage, token, workspace.revision, capacity=1 if project else None
        )
        pid = await reader.scalar(text("SELECT pg_backend_pid()"))
        async with AsyncSession(storage) as writer, writer.begin():
            if project:
                other = await writer.get(db.ApiToken, db.digest("air_second"))
                first = Meter(storage, other, workspace.revision)
                first.connection = provider
                first.capacity = 1
                first.run = SimpleNamespace(**vars(meter.run))
                first.run.report = {"requested": f"{provider}/m", "trace_id": "first"}
                error, _, now = await journal.register(writer, first, None, "scope")
                assert error is None
            else:
                await writer.get(db.Workspace, "local", with_for_update=True)
            pending = tasks.create_task(journal.register(reader, meter, None, "scope"))
            async with asyncio.timeout(3):
                if expected is None:
                    # Independent resources must admit before the writer commits.
                    error, _, _ = await pending
                    assert error is None
                    assert await reader.get(db.AdmissionLease, "waiting")
                    return
                while not await writer.scalar(
                    text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                    {"pid": pid},
                ):
                    await asyncio.sleep(0.01)
            if not project:
                now = await writer.scalar(
                    text(
                        "SELECT extract(epoch FROM clock_timestamp())::double precision"
                    )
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
        assert error == expected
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


async def test_budget_added_after_discovery_rolls_back_atomic_registration(
    storage, monkeypatch
):
    from test_costs import budget

    await seed(storage, Policy())
    register = journal.register
    paths = []

    async def add_budget(session, meter, *args, **kwargs):
        paths.append(kwargs.get("atomic", False))
        if len(paths) == 1:
            async with AsyncSession(storage) as writer, writer.begin():
                writer.add(budget("0.00000001"))
        return await register(session, meter, *args, **kwargs)

    monkeypatch.setattr(journal, "register", add_budget)
    calls = []
    with TestClient(make(storage, provider(calls)), headers=AUTH) as client:
        reply = client.post(CHAT, json=DIRECT)
    assert paths == [True, False]
    assert reply.status_code == 429, reply.text
    assert reply.json()["error"]["code"] == "cost_budget_exhausted"
    assert not calls
    async with AsyncSession(storage) as reader:
        assert (await reader.get(db.ApiToken, db.digest("air_test"))).activity == {}
        assert await reader.scalar(text("SELECT count(*) FROM admissionlease")) == 0
        assert await reader.scalar(text("SELECT count(*) FROM requestlog")) == 0
        assert await reader.scalar(text("SELECT count(*) FROM costcall")) == 0


async def test_atomic_registration_releases_locks_before_client_commit(
    storage, monkeypatch
):
    await seed(storage, Policy())
    register = journal.register
    observed = []

    async def inspect(session, meter, *args, **kwargs):
        result = await register(session, meter, *args, **kwargs)
        async with AsyncSession(storage) as other:
            token = await other.get(
                db.ApiToken, meter.digest, with_for_update={"nowait": True}
            )
            assert token.activity["requests"] == 1
            for namespace, resource in [(40001, "local/app"), (40002, "local/a")]:
                assert await other.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:ns, hashtext(:resource))"),
                    {"ns": namespace, "resource": resource},
                )
            observed.append(
                await other.scalar(text("SELECT count(*) FROM admissionlease"))
            )
        return result

    monkeypatch.setattr(journal, "register", inspect)
    with TestClient(make(storage, provider([])), headers=AUTH) as client:
        reply = client.post(CHAT, json=DIRECT)
    assert reply.status_code == 200, reply.text
    assert observed == [1]


@pytest.mark.parametrize("second", [AUTH, SECOND])
async def test_atomic_registration_respects_shared_project_rpm(storage, second):
    await seed_pair(storage)
    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, "local")
        config = row.config
        projects = config["projects"]
        row.config = {
            **config,
            "projects": {
                **projects,
                "app": {**projects["app"], "requests_per_minute": 1},
            },
        }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make(storage, provider([]))),
        base_url="http://test",
    ) as client:
        replies = await asyncio.gather(
            *(client.post(CHAT, json=DIRECT, headers=h) for h in (AUTH, second))
        )
    assert sorted(r.status_code for r in replies) == [200, 429], [
        r.text for r in replies
    ]
    async with AsyncSession(storage) as session:
        assert await session.scalar(text("SELECT count(*) FROM admissionlease")) == 1
        assert await session.scalar(text("SELECT count(*) FROM requestlog")) == 1


async def test_atomic_settlement_rolls_back_first_use_on_day_change(storage):
    revision = await seed(storage, Policy())
    async with storage.connect() as conn:
        await conn.execution_options(isolation_level="AUTOCOMMIT")
        assert (
            await conn.scalar(
                text("""
            SELECT atomic_settle_request(
                'local', 'test', 'owner', 'a', 'm', :revision, 0, '{}', '{}', '{}'
            )
        """),
                {"revision": revision},
            )
            is None
        )
        assert await conn.scalar(text("SELECT count(*) FROM connectionusage")) == 0
        assert await conn.scalar(text("SELECT count(*) FROM costcall")) == 0


async def test_measurement_failure_rolls_back_settlement(storage, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    await seed(storage, Policy())
    async with AsyncSession(storage) as session, session.begin():
        await session.exec(
            text(
                "ALTER TABLE modelminute ADD CONSTRAINT reject_sample CHECK (requests = 0)"
            )
        )

    settle = journal.settle_request
    checked = []

    async def inspect_failure(session, meter, bill):
        try:
            return await settle(session, meter, bill)
        except IntegrityError:
            # Inspect before the outer handler records the delivery failure.
            async with AsyncSession(storage) as reader:
                token = await reader.get(db.ApiToken, meter.digest)
                assert token.activity.get("day", {}).get("tokens", 0) == 0
                assert await reader.get(db.ConnectionUsage, ("local", "a")) is None
                assert (
                    await reader.scalar(text("SELECT state FROM costcall")) == "pending"
                )
                assert (
                    await reader.scalar(text("SELECT expires FROM admissionlease")) > 0
                )
                checked.append(True)
            raise

    monkeypatch.setattr(journal, "settle_request", inspect_failure)
    with TestClient(make(storage, provider([])), headers=AUTH) as client:
        reply = client.post(CHAT, json=DIRECT)
    assert checked == [True]
    assert reply.status_code == 503

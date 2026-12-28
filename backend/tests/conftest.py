import os

import pytest
from ci_sharding import parse_shard, select_nodeids
from config.settings import Settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db


def pytest_addoption(parser):
    parser.addoption(
        "--test-shard", help="Run one deterministic pytest shard (INDEX/COUNT)"
    )


def pytest_collection_modifyitems(config, items):
    value = config.getoption("--test-shard")
    if value is None:
        return
    try:
        index, count = parse_shard(value)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc
    selected = set(select_nodeids([item.nodeid for item in items], index, count))
    if not selected:
        raise pytest.UsageError(f"test shard {value} has no collected tests")
    deselected = [item for item in items if item.nodeid not in selected]
    config.hook.pytest_deselected(items=deselected)
    items[:] = [item for item in items if item.nodeid in selected]


# Tests assign the starter workspace to these synthetic owners.
OWNERS = (
    "owner",
    "different-owner",
    "other-user",
    "verified",
    "abc",
    "abc123",
    "a" * 32,
    "a" * 64,
    "d" * 64,
)


async def own(session, workspace, who):
    org, _ = await db.create_account(session, who, name="Test organization")
    workspace.identity = org.id
    return workspace


async def member_workspace(session, who):
    org, _ = await db.create_account(session, who, name="Test organization")
    workspace = db.new_workspace(org.id)
    session.add(workspace)
    await session.flush()
    return workspace


@pytest.fixture
async def empty_database(monkeypatch, request):
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", db.Fernet.generate_key().decode())
    engine = db.engine()
    schema = "test_" + os.urandom(8).hex()
    async with engine.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
    # TestClient starts separate event loops. Never share pooled connections
    # between loops. The ASGI load profile runs on a single loop.
    responses = request.module.__name__.endswith("profile_responses")
    if responses or request.module.__name__.endswith("profile_router"):
        options = {}
    else:
        options = {"poolclass": NullPool}
    test = create_async_engine(
        engine.url, connect_args={"options": f"-c search_path={schema}"}, **options
    )
    if responses and request.module.POOL_PRE_PING:
        db.check_connections(test)
    try:
        yield test
    finally:
        await test.dispose()
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await engine.dispose()


@pytest.fixture
async def storage(empty_database):
    await db.bootstrap(empty_database)
    async with AsyncSession(empty_database) as session, session.begin():
        assert (await session.exec(select(db.Workspace))).all() == []
        for who in OWNERS:
            session.add(db.Organization(id=who, name="Test organization"))
            await session.flush()
            await db.add_member(session, who, who, "owner")
        session.add(
            db.Workspace(
                id="local",
                config=Settings(
                    accounts={"one": {}}, projects={"app": {"providers": ["codex"]}}
                ).model_dump(),
            )
        )
    await db.bootstrap(empty_database)
    return empty_database


@pytest.fixture
def ledger(storage):
    return db.ResetLedger(storage, "local")

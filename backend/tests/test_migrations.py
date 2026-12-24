"""The consolidated baseline initializes fresh databases and rejects unknown revisions."""

import time

import database as db
import pytest
from alembic.util.exc import CommandError
from sqlalchemy import text


async def test_initial_schema_seeds_cost_history(empty_database):
    await db.bootstrap(empty_database)
    await db.require_current(empty_database)
    async with empty_database.connect() as conn:
        applied = await conn.scalar(text("SELECT applied FROM costhistory"))
        assert applied is not None and abs(applied - time.time()) < 60
        assert (
            await conn.scalar(text("SELECT version_num FROM alembic_version")) == "002"
        )


@pytest.mark.parametrize("revision", ["stale", "049"])
async def test_unknown_revision_is_not_stamped(empty_database, revision):
    await db.bootstrap(empty_database)
    async with empty_database.begin() as conn:
        await conn.execute(
            text("UPDATE alembic_version SET version_num = :revision"),
            {"revision": revision},
        )
    with pytest.raises(CommandError):
        await db.bootstrap(empty_database)
    async with empty_database.connect() as conn:
        assert (
            await conn.scalar(text("SELECT version_num FROM alembic_version"))
            == revision
        )

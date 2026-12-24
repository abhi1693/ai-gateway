"""The consolidated baseline accepts the last published schema intact."""

import time

import database as db
import pytest
from alembic.util.exc import CommandError
from sqlalchemy import text


async def test_rebase_published_schema_marker_without_data_changes(empty_database):
    await db.bootstrap(empty_database)
    async with empty_database.begin() as conn:
        applied = await conn.scalar(text("SELECT applied FROM costhistory"))
        assert applied is not None and abs(applied - time.time()) < 60
        await conn.execute(text("CREATE TABLE migration_probe (value text NOT NULL)"))
        await conn.execute(text("INSERT INTO migration_probe VALUES ('keep')"))
        await conn.execute(text("UPDATE alembic_version SET version_num = '049'"))

    await db.bootstrap(empty_database)
    await db.require_current(empty_database)
    async with empty_database.connect() as conn:
        assert (
            await conn.scalar(text("SELECT version_num FROM alembic_version")) == "002"
        )
        assert await conn.scalar(text("SELECT value FROM migration_probe")) == "keep"


async def test_unknown_revision_is_not_stamped(empty_database):
    await db.bootstrap(empty_database)
    async with empty_database.begin() as conn:
        await conn.execute(text("UPDATE alembic_version SET version_num = 'stale'"))
    with pytest.raises(CommandError):
        await db.bootstrap(empty_database)
    async with empty_database.connect() as conn:
        assert (
            await conn.scalar(text("SELECT version_num FROM alembic_version"))
            == "stale"
        )

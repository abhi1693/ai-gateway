import os

import database as db
import pytest
from settings import Settings
from sqlalchemy import create_engine, text
from sqlmodel import Session, select


@pytest.fixture
def empty_database(monkeypatch):
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", db.Fernet.generate_key().decode())
    engine = db.engine()
    schema = "test_" + os.urandom(8).hex()
    with engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    test = create_engine(
        engine.url, connect_args={"options": f"-c search_path={schema}"}
    )
    try:
        yield test
    finally:
        test.dispose()
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()


@pytest.fixture
def storage(empty_database):
    db.bootstrap(empty_database)
    with Session(empty_database) as session, session.begin():
        assert session.exec(select(db.Workspace)).all() == []
        session.add(
            db.Workspace(
                id="local",
                config=Settings(
                    accounts={"one": {}}, projects={"app": {"providers": ["codex"]}}
                ).model_dump(),
            )
        )
    db.bootstrap(empty_database)
    return empty_database


@pytest.fixture
def ledger(storage):
    return db.ResetLedger(storage, "local")

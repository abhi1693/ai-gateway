import os

import database as db
import pytest
from settings import Settings
from sqlalchemy import create_engine, text
from sqlmodel import Session, select


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", db.Fernet.generate_key().decode())
    if os.getenv("TEST_POSTGRES") == "1":
        engine = db.engine()
        schema = "test_" + os.urandom(8).hex()
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
        test = create_engine(
            engine.url, connect_args={"options": f"-c search_path={schema}"}
        )
    else:
        test = create_engine(f"sqlite:///{tmp_path}/test.db")
    try:
        db.bootstrap(test)
        with Session(test) as session, session.begin():
            assert session.exec(select(db.Workspace)).all() == []
            session.add(
                db.Workspace(
                    id="local",
                    config=Settings(
                        accounts={"one": {}}, projects={"app": {"providers": ["codex"]}}
                    ).model_dump(),
                )
            )
        db.bootstrap(test)
        yield test
    finally:
        test.dispose()
        if os.getenv("TEST_POSTGRES") == "1":
            with engine.begin() as conn:
                conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            engine.dispose()


@pytest.fixture
def ledger(storage):
    return db.ResetLedger(storage, "local")

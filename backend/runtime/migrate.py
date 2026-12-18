"""One-shot PostgreSQL migration."""

import time

import database
from settings import RuntimeSettings
from sqlalchemy import text
from sqlalchemy.exc import OperationalError


def main():
    engine = database.engine()
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
                break
            except OperationalError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(2)
        database.bootstrap(engine, legacy_accounts=RuntimeSettings().codex_home)
        database.require_current(engine)
        print("Database schema ready", flush=True)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

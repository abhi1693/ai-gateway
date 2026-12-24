"""One-shot PostgreSQL migration."""

import asyncio
import time

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from storage import database


async def main() -> None:
    engine = database.engine()
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                async with engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                break
            except OperationalError:
                if time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(2)
        await database.bootstrap(engine)
        await database.require_current(engine)
        print("Database schema ready", flush=True)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())

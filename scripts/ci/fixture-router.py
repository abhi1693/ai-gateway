"""Run offline image fixtures with a disposable SQLAlchemy database."""

import asyncio
import os
import runpy
import secrets
import sys
from pathlib import Path

sys.path.insert(0, "/opt/codex")
import database
from settings import Settings

os.umask(0o077)
os.environ.setdefault(
    "CREDENTIAL_ENCRYPTION_KEY", database.Fernet.generate_key().decode()
)
# Seed the disposable fixture with a synthetic owner and project credential.
engine = database.engine()
token = Path("/tmp/token").read_text()


async def seed():
    try:
        await database.bootstrap(engine)
        async with database.AsyncSession(engine) as s, s.begin():
            if len(sys.argv) > 1:
                config = Settings(
                    providers={
                        "local": {
                            "base_url": f"http://127.0.0.1:{int(sys.argv[1])}/v1",
                            "allow_private_http": True,
                        }
                    },
                    projects={"test": {"providers": ["local"]}},
                    routes={
                        "extract": {
                            "connections": ["local"],
                            "models": ["fixture"],
                            "strategy": "strict",
                            "output_schema": {
                                "type": "object",
                                "properties": {"id": {"$ref": "#/$defs/id"}},
                                "required": ["id"],
                                "$defs": {
                                    "id": {"type": "string", "pattern": "^[a-z]+$"}
                                },
                            },
                            "send_schema": True,
                            "max_total_tokens": 100,
                        }
                    },
                )
            else:
                config = Settings(
                    accounts={"one": {}, "two": {}}, projects={"test": {"codex": True}}
                )
            row = database.Workspace(
                id=secrets.token_hex(16), config=config.model_dump()
            )
            for name in config.accounts:
                database.set_account(row, name, "sk-test-" + secrets.token_hex(24))
            s.add(row)
            row.registered_at = 1
            row.identity = database.identity("https://fixture.invalid", "test")
            await s.flush()
            project = next(iter(row.config["projects"]))
            s.add(
                database.ApiToken(
                    owner=row.id,
                    issued_to=row.identity,
                    label="fixture",
                    project=project,
                    digest=database.digest(token),
                )
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
    sys.argv = ["gateway.py", "router"]
    runpy.run_module("gateway", run_name="__main__")

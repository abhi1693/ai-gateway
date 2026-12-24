"""Export the browser client contract without a running database or secrets."""

import json
from pathlib import Path

from api.workspace import workspace_app
from identity.auth import Login
from sqlalchemy.ext.asyncio import create_async_engine

if __name__ == "__main__":
    login = Login(
        issuer="https://example.invalid",
        client_id="schema",
        origin="http://localhost:4501",
    )
    backend = Path(__file__).resolve().parent
    # No connection is opened while registering routes.
    app = workspace_app(create_async_engine("postgresql+psycopg://"), login)
    app.version = json.loads((backend / "package.json").read_text())["version"]
    schema = app.openapi()
    output = backend.parent / "frontend" / "openapi.json"
    output.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")

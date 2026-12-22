"""Export the browser client contract without a running database or secrets."""

import json
from pathlib import Path

from auth import Login
from workspace import workspace_app

if __name__ == "__main__":
    login = Login(
        issuer="https://example.invalid",
        client_id="schema",
        origin="http://localhost:4501",
    )
    backend = Path(__file__).resolve().parents[1]
    app = workspace_app(None, login)
    app.version = json.loads((backend / "package.json").read_text())["version"]
    schema = app.openapi()
    output = backend.parent / "frontend" / "openapi.json"
    output.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")

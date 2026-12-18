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
    schema = workspace_app(None, login).openapi()
    output = Path(__file__).resolve().parents[2] / "frontend" / "openapi.json"
    output.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")

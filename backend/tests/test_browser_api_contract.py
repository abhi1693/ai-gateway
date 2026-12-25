"""The exported browser contract must match common JSON error bodies."""

from api.accounts import AccountInfo
from api.errors import ErrorDetail
from api.workspace import workspace_app
from identity.auth import Login
from sqlalchemy.ext.asyncio import create_async_engine
from test_workspace import ORIGIN, IdP, app


def test_browser_openapi_declares_shared_error_shapes():
    app = workspace_app(
        create_async_engine("postgresql+psycopg://"),
        Login(
            issuer="https://example.invalid",
            client_id="schema",
            origin="http://localhost:4501",
        ),
    )
    schema = app.openapi()
    error = {"$ref": "#/components/schemas/ErrorDetail"}
    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            responses = operation["responses"]
            if path.startswith(("/api/", "/auth/accounts")) or path == "/auth/logout":
                assert (
                    responses["401"]["content"]["application/json"]["schema"] == error
                )
            if "422" in responses:
                assert (
                    responses["422"]["content"]["application/json"]["schema"] == error
                )


def test_browser_transport_endpoints_are_in_generated_contract():
    app = workspace_app(
        create_async_engine("postgresql+psycopg://"),
        Login(
            issuer="https://example.invalid",
            client_id="schema",
            origin="http://localhost:4501",
        ),
    )
    paths = app.openapi()["paths"]
    chat = paths["/api/workspace/playground/chat"]["post"]
    assert "text/event-stream" in chat["responses"]["200"]["content"]
    for path in ("/api/workspace/costs/export", "/api/account/costs/export"):
        assert "text/csv" in paths[path]["get"]["responses"]["200"]["content"]


def test_browser_contract_runtime_success_and_errors(storage):
    idp = IdP()
    with app(storage, idp) as client:
        denied = client.get("/api/account")
        assert denied.status_code == 401
        assert ErrorDetail.model_validate(denied.json()).detail

        assert idp.login(client, "contract", register=True).status_code == 303
        account = client.get("/api/account")
        assert account.status_code == 200
        assert AccountInfo.model_validate(account.json()).workspaces

        invalid = client.post(
            "/api/account/workspaces",
            headers={"origin": ORIGIN, "X-CSRF-Token": account.json()["csrf_token"]},
            json={"name": "  "},
        )
        assert invalid.status_code == 422
        assert ErrorDetail.model_validate(invalid.json()).detail == "Invalid input"

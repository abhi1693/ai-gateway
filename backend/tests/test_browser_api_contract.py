"""The exported browser contract must match common JSON error bodies."""

import runpy
from pathlib import Path

from api.accounts import AccountInfo
from api.errors import ErrorDetail
from api.workspace import workspace_app
from identity.auth import Login
from sqlalchemy.ext.asyncio import create_async_engine
from test_workspace import ORIGIN, IdP, app


def test_exported_browser_schema_matches_committed_contract(monkeypatch, tmp_path):
    backend = Path(__file__).resolve().parents[1]
    contract = backend.parent / "frontend/openapi.json"
    output = tmp_path / contract.name
    write_text = Path.write_text

    def capture_export(path, data):
        assert path == contract
        return write_text(output, data)

    with monkeypatch.context() as context:
        context.setattr(Path, "write_text", capture_export)
        runpy.run_path(str(backend / "export_openapi.py"), run_name="__main__")
    assert output.read_bytes() == contract.read_bytes()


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
            if path.startswith("/api/") or path == "/auth/logout":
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
    logout = paths["/auth/logout"]["post"]["responses"]
    assert {code for code in logout if code.startswith("2")} == {"204"}
    assert "content" not in logout["204"]
    mutations = {
        "setVideoGeneration",
        "setSubscriptionBudget",
        "createAlias",
        "updateAlias",
        "deleteAlias",
        "saveFeatures",
        "createProvider",
        "updateProvider",
        "deleteProvider",
        "saveModelRule",
        "deleteModelRule",
        "renameToken",
        "revokeToken",
    }
    for methods in paths.values():
        for operation in methods.values():
            if operation.get("operationId") not in mutations:
                continue
            mutations.remove(operation["operationId"])
            for status in ("400", "404", "409", "503"):
                assert operation["responses"][status]["content"]["application/json"][
                    "schema"
                ] == {"$ref": "#/components/schemas/ErrorDetail"}
    assert not mutations
    job = "/api/workspace/jobs/{job_id}"
    conversation = "/api/workspace/playground/chats/{chat_id}"
    for path, method, codes in (
        (job + "/result", "get", (404, 409, 410, 503)),
        (job + "/restart", "post", (400, 403, 404, 409, 410, 413, 429, 503)),
        (conversation, "get", (404, 503)),
        (conversation + "/turns/{turn_id}/cancel", "post", (404, 409, 503)),
    ):
        responses = paths[path][method]["responses"]
        for code in codes:
            assert responses[str(code)]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/ErrorDetail"
            }
    chat = paths["/api/workspace/playground/chat"]["post"]
    assert "text/event-stream" in chat["responses"]["200"]["content"]
    for path in ("/api/workspace/costs/export", "/api/account/costs/export"):
        assert "text/csv" in paths[path]["get"]["responses"]["200"]["content"]

    connection = "/api/workspace/caching/connections/{cid}"
    for method, path in (
        ("put", connection),
        ("delete", connection),
        ("post", connection + "/clear"),
    ):
        error = paths[path][method]["responses"]["404"]
        assert error["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ErrorDetail"
        }


def test_workspace_mutations_document_configuration_and_conflict_errors():
    app = workspace_app(
        create_async_engine("postgresql+psycopg://"),
        Login(
            issuer="https://example.invalid",
            client_id="schema",
            origin="http://localhost:4501",
        ),
    )
    paths = app.openapi()["paths"]
    mutations = (
        ("put", "/api/workspace/providers/{name}/video"),
        ("put", "/api/workspace/providers/{name}/quota-budget"),
        ("post", "/api/workspace/aliases/{name}"),
        ("put", "/api/workspace/aliases/{name}"),
        ("delete", "/api/workspace/aliases/{name}"),
        ("put", "/api/workspace/features/{name}"),
        ("post", "/api/workspace/providers/{name}"),
        ("put", "/api/workspace/providers/{name}"),
        ("delete", "/api/workspace/providers/{name}"),
        ("put", "/api/workspace/providers/{name}/models"),
        ("delete", "/api/workspace/providers/{name}/models"),
        ("patch", "/api/workspace/tokens/{identifier}"),
        ("delete", "/api/workspace/tokens/{identifier}"),
    )
    for method, path in mutations:
        responses = paths[path][method]["responses"]
        for status in ("400", "409"):
            assert responses[status]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/ErrorDetail"
            }, (method, path, status)


def test_provider_authorization_documents_conflicts_and_invalid_preferences():
    app = workspace_app(
        create_async_engine("postgresql+psycopg://"),
        Login(
            issuer="https://example.invalid",
            client_id="schema",
            origin="http://localhost:4501",
        ),
    )
    paths = app.openapi()["paths"]
    for path, status in (
        ("/api/workspace/xai/device/{attempt}", "409"),
        ("/api/workspace/openrouter/{name}/login", "422"),
    ):
        error = paths[path]["post"]["responses"][status]
        assert error["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ErrorDetail"
        }, (path, status)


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


def test_organization_contract_includes_membership_and_permission_errors():
    api = workspace_app(
        create_async_engine("postgresql+psycopg://"),
        Login(
            issuer="https://example.invalid",
            client_id="schema",
            origin="http://localhost:4501",
        ),
    )
    paths = api.openapi()["paths"]
    for path, method, expected in (
        ("/api/account", "get", (400, 401, 403, 404)),
        ("/api/account/invitations/{invitation_id}", "get", (403, 404, 422)),
        ("/api/account/invitations/accept", "post", (403, 404, 409, 422)),
        ("/api/accounts", "post", (201, 401, 403, 422)),
        ("/api/accounts/{account_id}/transfer", "post", (204, 403, 404, 409, 422)),
        ("/api/accounts/{account_id}/audit", "get", (403, 404, 422)),
        ("/api/workspace", "get", (400, 403, 404)),
        ("/api/account/costs/budgets", "post", (403, 409, 422)),
    ):
        responses = paths[path][method]["responses"]
        for status in expected:
            assert str(status) in responses
            if status >= 400:
                assert responses[str(status)]["content"]["application/json"][
                    "schema"
                ] == {"$ref": "#/components/schemas/ErrorDetail"}

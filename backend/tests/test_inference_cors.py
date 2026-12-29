"""Only the configured docs origin can read token API responses cross-origin."""

import pytest
from config.settings import RuntimeSettings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gateway import inference_app
from pydantic import ValidationError

ORIGIN = "http://localhost:3000"
PREFLIGHT = {
    "Origin": ORIGIN,
    "Access-Control-Request-Method": "POST",
    "Access-Control-Request-Headers": "authorization,content-type,idempotency-key",
}
ALLOW = "access-control-allow-origin"


def client(origin: str = ORIGIN) -> TestClient:
    api = FastAPI()

    @api.options("/v1/models")
    def capabilities() -> dict[str, str]:
        return {"method": "GET"}

    return TestClient(inference_app(api, RuntimeSettings(docs_origin=origin)))


def test_token_preflight_and_actual_options() -> None:
    with client() as c:
        response = c.options("/v1/chat/completions", headers=PREFLIGHT)
        assert response.status_code == 200
        assert response.headers[ALLOW] == ORIGIN
        assert "access-control-allow-credentials" not in response.headers
        assert "DELETE" in response.headers["access-control-allow-methods"]
        response = c.options("/v1/models", headers={"Origin": ORIGIN})
        assert response.json() == {"method": "GET"}
        assert response.headers[ALLOW] == ORIGIN
        assert (
            c.get("/v1/not-found", headers={"Origin": ORIGIN}).headers[ALLOW] == ORIGIN
        )


def test_no_cross_origin_access_outside_token_routes_or_when_disabled() -> None:
    with client() as c:
        for path in ("/api/account", "/auth/start", "/v10/models", "/"):
            assert ALLOW not in c.options(path, headers=PREFLIGHT).headers
        unknown = {**PREFLIGHT, "Origin": "http://localhost:3001"}
        assert ALLOW not in c.options("/v1/models", headers=unknown).headers
        assert ALLOW not in c.get("/v1/models", headers=unknown).headers
        headers = {**PREFLIGHT, "Access-Control-Request-Headers": "x-csrf-token"}
        assert c.options("/v1/models", headers=headers).status_code == 400
    with client("") as c:
        assert ALLOW not in c.options("/v1/models", headers=PREFLIGHT).headers


@pytest.mark.parametrize(
    "value", ["*", "null", "https://docs.example/path", "https://u@host"]
)
def test_docs_origin_must_be_a_single_web_origin(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("DOCS_ORIGIN", value)
    with pytest.raises(ValidationError):
        RuntimeSettings()


def test_local_and_lan_docs_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    lan = "http://192.168.1.101:3000"
    monkeypatch.setenv("DOCS_ADDITIONAL_ORIGINS", '["' + lan + '"]')
    with client() as c:
        for origin in (lan, ORIGIN):
            headers = {**PREFLIGHT, "Origin": origin}
            assert c.options("/v1/models", headers=headers).headers[ALLOW] == origin
            assert c.get("/v1/models", headers=headers).headers[ALLOW] == origin
        other = {**PREFLIGHT, "Origin": "http://192.168.1.102:3000"}
        assert ALLOW not in c.options("/v1/models", headers=other).headers
    with client("") as c:
        assert ALLOW not in c.get("/v1/models", headers={"Origin": lan}).headers
    monkeypatch.setenv("DOCS_ADDITIONAL_ORIGINS", '["*"]')
    with pytest.raises(ValidationError):
        RuntimeSettings()

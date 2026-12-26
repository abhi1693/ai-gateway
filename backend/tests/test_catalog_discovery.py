"""Discovery must never advertise a path the project cannot use."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from catalog_sync import discovery
from config.settings import Alias
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from models.capabilities import Capabilities
from test_routing import config

MODELS = "/v1/models"
CHAT = "/v1/chat/completions"
ALIAS = f"{CHAT}?model=test"


async def catalogs(selected, policy, **kwargs):
    return {"m": {target: [name] for name, target in selected.items()}}


def client_for(cfg, *, authenticated=True, discover=catalogs, snapshot=None):
    def context(request: Request):
        request.scope.update(router_project="app", token_meter=object())

    def selection(project, names, decision):
        return {k: k for k in project.providers if not names or k in names}

    def support(name, model):
        return Capabilities(speech_voices=(f"voice-{name}",))

    app = FastAPI(dependencies=[Depends(context)] if authenticated else [])
    discovery.install(
        app,
        cfg,
        {},
        selection,
        discover,
        support,
        SimpleNamespace(get=snapshot or AsyncMock(return_value={})),
        {},
    )
    return TestClient(app)


def assert_error(response, status, code):
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", [MODELS, CHAT, "/v1/systemone"])
def test_options_require_authentication(path):
    with client_for(config(), authenticated=False) as client:
        assert_error(client.options(path), 401, "invalid_api_key")


def test_ambiguous_discovery_queries_never_read_the_catalog():
    discover = AsyncMock()
    with client_for(config(), discover=discover) as client:
        assert_error(
            client.get(f"{MODELS}?purpose=chat&purpose=chat"),
            400,
            "invalid_model_purpose",
        )
        assert_error(
            client.options(ALIAS, headers={"X-AI-Provider": "a"}),
            400,
            "invalid_or_conflicting_routing_target",
        )
        assert_error(
            client.options(f"{CHAT}?model=a/m", headers={"X-AI-Provider": "b"}),
            404,
            "model_not_found",
        )
    discover.assert_not_awaited()


@pytest.mark.parametrize(
    "options",
    [
        {"strategy": "canary", "trial_percent": 0},
        {"strategy": "failover", "require_primary": True},
    ],
)
def test_alias_with_only_a_paused_or_ineligible_backup_is_hidden(options):
    cfg = config(
        targets=[{"connection": n, "model": "m"} for n in ("a", "b")], **options
    )
    cfg.projects["app"].providers = ["b"]
    with client_for(cfg) as client:
        assert_error(client.options(ALIAS), 404, "alias_not_found")
        assert_error(client.get(f"{MODELS}/test"), 404, "model_not_found")
        assert [m["id"] for m in client.get(MODELS).json()["data"]] == ["b/m"]


def test_stale_workspace_rejects_both_alias_preflight_and_direct_detail():
    snapshot = AsyncMock(side_effect=HTTPException(409, "revision changed"))
    with client_for(config(), snapshot=snapshot) as client:
        assert_error(client.options(ALIAS), 409, "workspace_changed")
        assert_error(client.get(f"{MODELS}/a/m"), 409, "workspace_changed")
    assert [call.args[1] for call in snapshot.await_args_list] == [["a", "b"], ["a"]]


def test_unavailable_catalog_is_not_a_missing_model():
    with client_for(config(), discover=AsyncMock(return_value=None)) as client:
        assert_error(
            client.options(f"{CHAT}?model=a/m"), 503, "model_catalog_unavailable"
        )
        assert_error(client.get(MODELS), 503, "model_catalog_unavailable")


def test_decision_models_advertise_only_the_decision_endpoint():
    with client_for(config()) as client:
        result = client.get(f"{MODELS}/a/m?purpose=decision")
    assert result.status_code == 200
    assert result.json()["supported_endpoints"] == ["/v1/systemone"]


def test_quality_constraints_do_not_advertise_unverified_capabilities():
    with client_for(config(min_quality=90)) as client:
        result = client.get(f"{MODELS}/test")
    assert result.status_code == 200
    assert result.json()["supported_endpoints"] == []
    assert result.json()["capabilities"] == []
    assert result.json()["pricing"] is None


def test_speech_metadata_omits_incompatible_child_in_nested_alias():
    cfg = config()
    cfg.aliases["limited"] = Alias(
        targets=[{"connection": "a", "model": "m"}],
        max_output_tokens=100,
    )
    cfg.aliases["test"] = Alias(
        strategy="failover",
        targets=[{"alias": "limited"}, {"connection": "b", "model": "m"}],
    )
    with client_for(cfg) as client:
        result = client.get(f"{MODELS}/test?purpose=speech")
    assert result.status_code == 200
    assert result.json()["voices"] == ["voice-b"]
    assert [v["voices"] for v in result.json()["capabilities"]] == [["voice-b"]]


async def test_alias_without_grants_or_a_required_prompt_never_queries_providers():
    cfg = config(strategy="intent", decision={"connection": "a", "model": "judge"})
    project = cfg.projects["app"]
    run = SimpleNamespace(
        project=project.model_copy(update={"providers": []}),
        alias=cfg.aliases["test"],
        messages=[{"role": "user", "content": "  "}],
        assessment=None,
        classifier_required=True,
        task=None,
    )
    lookup = AsyncMock()
    assert await discovery.alias_sources(cfg, run, lookup, None, preview=False) is None
    run.project = project
    with pytest.raises(HTTPException) as error:
        await discovery.alias_sources(cfg, run, lookup, None, preview=True)
    assert error.value.status_code == 400
    assert error.value.detail == "decision_prompt_required"
    lookup.assert_not_awaited()


@pytest.mark.parametrize("missing", ["alias", "project"])
async def test_alias_discovery_requires_a_complete_authorization_context(missing):
    cfg = config()
    run = SimpleNamespace(alias=cfg.aliases["test"], project=cfg.projects["app"])
    setattr(run, missing, None)
    lookup = AsyncMock()
    with pytest.raises(HTTPException) as error:
        await discovery.alias_sources(cfg, run, lookup, None, preview=False)
    assert error.value.status_code == 503
    assert error.value.detail == "configuration_unavailable"
    lookup.assert_not_awaited()

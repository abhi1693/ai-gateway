"""Authorization, eligibility and validation boundaries on public inference routes."""

from unittest.mock import AsyncMock

import httpx
import pytest
from config.settings import Settings
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from inference import completions, execution
from inference.routing import Candidate
from inference.selection import rank_candidates
from model_registry.resolve import Binding, Contract
from model_registry.schema import offering_id
from storage import database as db
from test_alias_execution import AUTH, CHAT, DATA, PREVIEW, classifier, make, provider
from test_aliases import A, B, setup
from test_embeddings import provider as embedding_provider
from test_execution_boundaries import request as execution_request
from test_rate_window import meter_for
from test_routing import config, seed_intent


def client_for(cfg, handler, *, pool=None, registered=None, **scope):
    def authorize(request: Request):
        request.scope.update(router_project="app", **scope)

    app = FastAPI(dependencies=[Depends(authorize)])
    completions.install(
        app,
        cfg,
        pool,
        (
            handler
            if isinstance(handler, httpx.MockTransport)
            else httpx.MockTransport(handler)
        ),
        registered=registered,
    )
    return TestClient(app)


def test_trace_and_feedback_require_a_meter():
    with client_for(config(), provider([])) as client:
        for response in (
            client.get("/v1/traces"),
            client.get("/v1/traces/any"),
            client.post("/v1/feedback", json={}),
        ):
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "invalid_api_key"


async def test_invalid_feedback_is_rejected_before_storage(storage):
    await setup(storage, {"test": {"targets": [A]}})
    with TestClient(make(storage, provider([])), headers=AUTH) as client:
        for size, status, code in (
            (4096, 400, "invalid_feedback"),
            (4097, 413, "request_too_large"),
        ):
            result = client.post("/v1/feedback", content=b"z" * size)
            assert result.status_code == status
            assert result.json()["error"]["code"] == code


def test_invalid_target_or_limits_never_reach_a_provider():
    def unexpected(_):
        pytest.fail("Invalid request reached provider")

    cfg = config()
    with client_for(cfg, unexpected) as client:
        for path, payload, code in (
            (CHAT, {"routing_task": "explain"}, "routing_task_requires_intent_alias"),
            (PREVIEW, {"max_tokens": 0}, "invalid_token_limit"),
            (CHAT, {"max_completion_tokens": 2**40}, "invalid_token_limit"),
            (
                CHAT,
                {"model": "a/m", "provider": "b", "tools": [{"type": "function"}]},
                "unsupported_tools",
            ),
            (
                "/v1/responses",
                {"model": "outside/m", "input": "hi"},
                "native_connection_required",
            ),
        ):
            result = client.post(
                path, json={**DATA, **payload} if path in (CHAT, PREVIEW) else payload
            )
            assert result.status_code == 400, result.text
            assert result.json()["error"]["code"] == code
        decision = client.post(
            "/v1/systemone",
            json={
                "model": "judge",
                "state": "hi",
                "questions": {"task": {"type": "score"}},
            },
        )
        assert decision.status_code == 400
        assert decision.json()["error"]["code"] == "provider_or_alias_required"


def test_codex_preview_checks_translation_without_starting_a_session():
    pool = AsyncMock()
    pool.visible_models.return_value = {"m"}
    cfg = Settings(
        accounts={"subscription": {}}, projects={"app": {"providers": ["codex"]}}
    )
    with client_for(cfg, provider([]), pool=pool) as client:
        payload = {**DATA, "model": "subscription/m"}
        good = client.post(PREVIEW, json=payload)
        assert good.json()["valid"], good.text
        invalid = client.post(PREVIEW, json={**payload, "max_tokens": 10})
        assert invalid.json()["error"] == "unsupported_codex_request"
        unsupported = client.post(
            "/v1/embeddings", json={"model": "subscription/m", "input": "hi"}
        )
        assert unsupported.status_code == 404, unsupported.text
    pool.acquire.assert_not_awaited()


def test_unimplemented_catalog_entry_cannot_be_preflighted():
    identifier = offering_id("groq", False, "m")
    contract = Contract("r", "groq", "m", identifier, "chat", False)
    binding = Binding("a", "groq", False, {identifier: contract})
    calls = []
    with client_for(config(), provider(calls), registered={"a": binding}) as client:
        result = client.post(PREVIEW, json={**DATA, "model": "a/m"})
        assert result.status_code == 404
        assert result.json()["error"]["code"] == "model_not_found"
    assert calls == []


async def test_embedding_canary_routes_identical_inputs_consistently(storage):
    await setup(
        storage,
        {"test": {"strategy": "canary", "targets": [A, B], "trial_percent": 40}},
    )
    calls = []
    hosts = []
    send = embedding_provider(calls)

    def record(request):
        if request.method == "POST":
            hosts.append(request.url.host)
        return send(request)

    with TestClient(make(storage, record), headers=AUTH) as client:
        for _ in range(2):
            result = client.post(
                "/v1/embeddings", json={"model": "test", "input": [3, 4]}
            )
            assert result.status_code == 200, result.text
            assert result.json()["model"] == "test"
    assert len(hosts) == 2
    assert hosts[0] == hosts[1]
    assert calls[0]["input"] == [3, 4]


@pytest.mark.parametrize(
    ("batch", "status", "code"),
    [(False, 503, "decision_model_unavailable"), (True, 400, "batch_unsupported")],
)
async def test_intent_alias_rejects_incomplete_execution_context(
    storage, batch, status, code
):
    await seed_intent(storage, Policy(), jev=False)
    async with db.AsyncSession(storage) as session:
        cfg = db.configuration(await session.get(db.Workspace, "local"))
    calls = []
    with client_for(
        cfg,
        classifier(calls),
        token_meter=await meter_for(storage),
        assess=None,
        batch_job=batch,
    ) as client:
        result = client.post(CHAT, json=DATA)
        assert result.status_code == status, result.text
        assert result.json()["error"]["code"] == code
    assert calls == []


async def test_classification_cannot_spend_the_last_answer_call():
    cfg = config(max_calls=1)
    run = execution.Execution(
        execution_request(), cfg.aliases["test"], DATA, None, None
    )
    run.plan(execution.DecisionCache())
    refresh = AsyncMock(return_value=({}, []))
    rank = AsyncMock(return_value=[Candidate(**A, target="a", status="selected")])

    async def classify():
        run.report["attempts"].append({"dispatched": True, "tokens": 1})
        return "routine"

    with pytest.raises(HTTPException) as denial:
        await rank_candidates(run, rank, refresh, classify=classify)
    assert denial.value.status_code == 429
    assert denial.value.detail == "alias_call_limit"
    refresh.assert_awaited_once()
    rank.assert_awaited_once()


def test_missing_meter_rejects_alias_before_any_discovery():
    with client_for(config(), lambda _: pytest.fail("unexpected discovery")) as client:
        for path in (CHAT, PREVIEW):
            result = client.post(path, json=DATA)
            assert result.status_code == 401, result.text
            assert result.json()["error"]["code"] == "invalid_api_key"


async def test_no_accessible_answer_prevents_discovery(storage):
    await setup(storage, {"test": {"targets": [A]}}, Policy(connections=["provider/b"]))
    with TestClient(
        make(storage, lambda _: pytest.fail("unexpected discovery")), headers=AUTH
    ) as client:
        result = client.post(PREVIEW, json=DATA)
        assert result.status_code == 200, result.text
        assert result.json()["error"] == "no_eligible_model"
        assert result.json()["eligible_candidates"] == 0
        denied = client.post(CHAT, json=DATA)
        assert denied.status_code == 503
        assert denied.json()["error"]["code"] == "no_eligible_model"


async def test_direct_preview_after_last_budget_is_removed(storage):
    await setup(storage, {"test": {"targets": [A]}})
    meter = await meter_for(storage)
    meter.enforced = True
    calls = []
    with client_for(config(), provider(calls), token_meter=meter) as client:
        result = client.post(PREVIEW, json={**DATA, "model": "a/m"})
        assert result.json()["valid"], result.text
    assert calls == []


async def test_unpriced_alias_explains_the_failure_without_dispatch(storage):
    from test_costs import budget

    await setup(storage, {"test": {"targets": [{"connection": "a", "model": "n"}]}})
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(budget())
    calls = []
    with TestClient(make(storage, provider(calls)), headers=AUTH) as client:
        result = client.post(PREVIEW, json=DATA)
        assert result.json()["error"] == "cost_unbounded", result.text
        assert result.json()["cost_reason"] == "missing_prices"
    assert calls == []

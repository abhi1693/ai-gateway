"""Authorization races and availability at the workspace gateway boundary."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from costs.messages import Blocked
from identity.token_policy import Policy
from inference import service
from protocols.chat_protocol import ProviderRejection
from sqlalchemy import text
from storage import database as db
from test_routing import DATA, config, seed

PATH = "/v1/chat/completions"


@pytest.fixture
async def authorized(storage):
    revision = await seed(storage, Policy())
    async with db.AsyncSession(storage) as session:
        token = await session.get(db.ApiToken, db.digest("air_test"))
    return service.Router(storage), token, service.WorkspaceVersion("local", revision)


@pytest.mark.parametrize(
    "change, status, code",
    [
        ("revision", 409, "workspace_changed"),
        ("unpublished", 409, "workspace_changed"),
        ("project", 401, "invalid_api_key"),
        ("malformed", 503, "configuration_unavailable"),
    ],
)
async def test_dispatch_rechecks_the_configuration_after_authorization(
    authorized, change, status, code
):
    router, token, row = authorized
    if change == "revision":
        async with db.AsyncSession(router.engine) as session, session.begin():
            owner = await session.get(db.Workspace, row.id)
            owner.revision += 1
    elif change == "unpublished":
        async with router.engine.begin() as conn:
            await conn.execute(text("DELETE FROM catalogstate"))
    elif change == "project":
        token.project = "removed"
    else:
        token.policy = {"rpm": -1}
    response = await router.internal_post(token, row, PATH, DATA)
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert row.id not in router.active


async def test_restricted_socket_is_closed_before_opening_a_worker(authorized):
    router, token, row = authorized
    token.policy = Policy(models=["m"]).model_dump()
    sent = []

    async def send(message):
        sent.append(message)

    await router.dispatch(
        {"type": "websocket", "headers": [], "path": "/"}, AsyncMock(), send, token, row
    )
    assert len(sent) == 1
    assert sent[0]["type"] == "websocket.close"
    assert sent[0]["code"] == 1008
    assert not router.apps


async def test_idle_admission_state_is_retired_after_the_last_response(authorized):
    router, token, row = authorized
    response = await router.internal_post(token, row, PATH, {})
    assert response.status_code == 400
    assert row.id in router.admissions
    assert row.id not in router.active
    timer = router.expiry[row.id]
    timer.cancel()
    router.expire(row.id)
    assert row.id not in router.admissions
    assert row.id not in router.expiry


async def test_gateway_eviction_retains_recently_active_workspaces(
    authorized, monkeypatch
):
    router, _, _ = authorized
    token = SimpleNamespace(catalog_revision="current")
    settings = config()
    load = AsyncMock(return_value=(settings, {}, {}, {}))
    monkeypatch.setattr(service, "load_configuration", load)
    monkeypatch.setattr(service, "gateway", lambda *_args, **_kwargs: AsyncMock())
    for i in [*range(128), 0, 128, 0, 1]:
        current = await router.application(token, service.WorkspaceVersion(str(i), 1))
        assert "app" in current.projects
    assert [call.args[2].id for call in load.await_args_list] == [
        *map(str, range(129)),
        "1",
    ]


async def test_auxiliary_budget_refusal_keeps_the_original_reset(
    authorized, monkeypatch
):
    router, token, row = authorized
    reset = int(time.time()) + 90
    response = httpx.Response(
        429,
        json={
            "error": {
                "code": "cost_budget_exhausted",
                "cost_reason": "workspace",
                "reset_at": reset,
            }
        },
    )
    monkeypatch.setattr(router, "internal_post", AsyncMock(return_value=response))
    with pytest.raises(Blocked) as denied:
        await router.auxiliary(token, row, PATH, DATA, None, "evaluator")
    assert denied.value.status_code == 429
    assert denied.value.cost_reason == "workspace"
    assert denied.value.reset_at == reset


@pytest.mark.parametrize(
    "role, public",
    [
        ("classifier", "decision_model_unavailable"),
        ("evaluator", "evaluator_unavailable"),
    ],
)
async def test_nested_provider_error_preserves_status_and_retry_without_message(
    authorized, monkeypatch, role, public
):
    router, token, row = authorized
    response = httpx.Response(
        502,
        headers={"Retry-After": "3"},
        json={
            "error": {
                "code": "provider_error",
                "message": "private",
                "provider_status": 503,
                "provider_error": {"type": "overloaded"},
            }
        },
    )
    monkeypatch.setattr(router, "internal_post", AsyncMock(return_value=response))
    with pytest.raises(ProviderRejection) as failure:
        await router.auxiliary(token, row, PATH, DATA, None, role)
    assert failure.value.detail == public
    assert failure.value.headers == {"Retry-After": "3"}
    assert failure.value.provider_status == 503
    assert failure.value.provider_error == {"type": "overloaded"}

"""A cached answer may only be served through its still-authorized route."""

from dataclasses import replace

import pytest
from caching import delivery
from caching.runtime import Exchange
from fastapi import HTTPException
from fastapi.testclient import TestClient
from inference.execution import Execution
from storage import database as db
from test_alias_execution import DATA, DIRECT, make, provider
from test_aliases import setup
from test_response_cache import BRIEF, post


@pytest.mark.parametrize(
    ("request_data", "changed"),
    [
        (DATA, {"connection": "ungranted"}),
        (DATA, {"model": "removed"}),
        (DATA, {"model": "n"}),
        (DIRECT, {"connection": "b"}),
        (DIRECT, {"model": "n"}),
    ],
)
async def test_stale_destination_cannot_supply_a_cached_response(
    storage, monkeypatch, request_data, changed
):
    await setup(storage, {"test": BRIEF})
    async with db.AsyncSession(storage) as session, session.begin():
        workspace = await session.get(db.Workspace, "local")
        workspace.cache_config = {"defaults": {"response": "on"}}
    calls = []
    pack = delivery.pack

    def old_route(answer, *args):
        route = {**answer["route"], **changed}
        return pack({**answer, "route": route}, *args)

    with TestClient(make(storage, provider(calls, "old", "current"))) as client:
        with monkeypatch.context() as patch:
            patch.setattr(delivery, "pack", old_route)
            post(client, "MISS", data=request_data)
        result = post(client, "MISS", data=request_data).json()
        assert result["choices"][0]["message"]["content"] == "current"
        assert (
            post(client, "HIT", data=request_data).json()["choices"]
            == result["choices"]
        )
    assert len(calls) == 2


@pytest.mark.parametrize("change", ["branch", "policy", "project", "exchange", "key"])
async def test_cache_rechecks_branch_and_context_at_read_time(
    storage, monkeypatch, change
):
    await setup(storage, {"test": BRIEF})
    calls = []
    stored = Exchange.stored
    policy_for = Exchange.policy_for
    rejected = []

    async def denied(*_):
        raise HTTPException(403, "branch_disabled")

    async def recheck(flow, validate, stack):
        async def while_changed(route, binding):
            with monkeypatch.context() as patch:
                if change == "branch":
                    patch.setattr(Execution, "apply_branch", denied)
                elif change == "policy":
                    patch.setattr(
                        Exchange,
                        "policy_for",
                        lambda *args: replace(policy_for(*args), response=False),
                    )
                elif change == "project":
                    patch.setattr(flow.run, "project", None)
                elif change == "exchange":
                    patch.setattr(flow.run, "reuse", None)
                else:
                    patch.setattr(flow, "key", None)
                result = await validate(route, binding)
                rejected.append(result)
                return result

        return await stored(flow, while_changed, stack)

    with TestClient(make(storage, provider(calls, "old", "fresh"))) as client:
        post(client, "MISS")
        with monkeypatch.context() as patch:
            patch.setattr(Exchange, "stored", recheck)
            result = post(client, "MISS").json()
        assert result["choices"][0]["message"]["content"] == "fresh"
        assert post(client, "HIT").json()["choices"] == result["choices"]
    assert rejected == [None]
    assert len(calls) == 2

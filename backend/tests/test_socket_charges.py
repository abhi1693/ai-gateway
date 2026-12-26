"""Keep native worker costs attached to the authorized turn and thread."""

from unittest.mock import AsyncMock

from costs import socket
from costs.models import CostCall
from identity.token_policy import Policy
from inference.pool import Account
from model_registry.resolve import Binding
from sqlmodel import select
from storage import database as db
from test_rate_window import meter_for
from test_routing import seed


async def account_socket(storage, *, api=False):
    await seed(storage, Policy())
    meter = await meter_for(storage)
    return socket.Socket(
        meter,
        Binding("conn", "openai", not api, {}),
        Account("a", "ws://worker.test", api=api),
    )


async def test_metered_turn_requires_a_model_and_a_current_grant(storage):
    ledger = await account_socket(storage, api=True)
    assert await ledger.start({"threadId": "t"}, 1) == "explicit_model_required"
    assert await ledger.start({"threadId": "t", "model": "a\nb"}, 2) == "invalid_model"
    async with db.AsyncSession(storage) as session, session.begin():
        workspace = await session.get(db.Workspace, "local")
        workspace.revision += 1
    assert await ledger.start({"threadId": "t", "model": "m"}, 3) == "workspace_changed"
    async with db.AsyncSession(storage) as session:
        assert not (await session.exec(select(CostCall))).all()


async def test_worker_error_settles_only_its_own_request(storage):
    ledger = await account_socket(storage)
    assert await ledger.start({"threadId": "one", "model": "m"}, 1) is None
    assert (
        await ledger.start({"threadId": "one", "model": "n"}, 2) == "turn_in_progress"
    )
    assert (
        await ledger.start({"threadId": "two", "model": "n"}, 1) == "turn_in_progress"
    )
    assert await ledger.start({"threadId": "two", "model": "n"}, 2) is None
    await ledger.handle({"id": 1, "error": {"code": -32000}})
    assert set(ledger.active) == {"two"}
    await ledger.close()
    async with db.AsyncSession(storage) as session:
        calls = (await session.exec(select(CostCall))).all()
        assert len(calls) == 2
        assert {call.model: call.outcome for call in calls} == {
            "m": "failed",
            "n": "interrupted",
        }


async def test_completed_searches_deduplicate_per_turn_and_ignore_late_events(storage):
    ledger = await account_socket(storage)
    assert await ledger.start({"threadId": "t", "model": "m"}, 1) is None
    for identifier in ("first", "second", "first"):
        item = {"type": "webSearch", "id": identifier}
        await ledger.handle(
            {"method": "item/completed", "params": {"threadId": "t", "item": item}}
        )
    await ledger.handle(
        {
            "method": "turn/completed",
            "params": {"threadId": "t", "turn": {"status": "completed"}},
        }
    )
    await ledger.handle(
        {
            "method": "item/completed",
            "params": {"threadId": "t", "item": {"type": "webSearch", "id": "late"}},
        }
    )
    async with db.AsyncSession(storage) as session:
        row = (await session.exec(select(CostCall))).one()
        assert row.success
        assert row.details["units"]["searches"] == 2


async def test_missing_public_price_identity_does_not_load_unrelated_feeds(
    storage, monkeypatch
):
    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "true")
    ledger = await account_socket(storage, api=True)
    load = AsyncMock()
    monkeypatch.setattr(socket, "price_id", lambda *_: None)
    monkeypatch.setattr(socket, "projected_feeds", load)
    assert await ledger.start({"threadId": "t", "model": "m"}, 1) is None
    load.assert_not_awaited()
    await ledger.close()


async def test_invalid_worker_event_does_not_discard_a_turn_or_bill_a_search(storage):
    ledger = await account_socket(storage)
    assert await ledger.start({"threadId": "t", "model": "m"}, 1) is None
    for message in (
        {"method": "item/completed", "params": ["t"]},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
        {
            "method": "item/completed",
            "params": {"threadId": "t", "item": ["webSearch"]},
        },
        {
            "method": "item/completed",
            "params": {"threadId": "t", "item": {"type": "webSearch", "id": []}},
        },
        {
            "method": "thread/tokenUsage/updated",
            "params": {"threadId": "t", "tokenUsage": ["wrong"]},
        },
    ):
        await ledger.handle(message)
    assert not ledger.active["t"].searches
    assert not ledger.active["t"].usage
    await ledger.close()

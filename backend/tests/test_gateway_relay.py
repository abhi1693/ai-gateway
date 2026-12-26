"""Exercise both directions of the websocket relay without network listeners."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import gateway
import pytest


class Channel:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.scope = {}

    def __aiter__(self):
        return self.iter_text()

    async def iter_text(self):
        while (item := await self.incoming.get()) is not None:
            yield json.dumps(item)

    async def send(self, raw):
        await self.outgoing.put(json.loads(raw))

    send_text = send

    async def send_json(self, message):
        await self.outgoing.put(message)


@pytest.mark.parametrize(
    "method,params,code",
    [
        ("thread/start", {"dynamicTools": []}, -32601),
        ("thread/start", {}, -32602),
        ("thread/start", ["invalid"], -32602),
        ("thread/start", {"model": "allowed", "config": ["invalid"]}, -32602),
        ("thread/start", {"model": ["allowed"]}, -32602),
        ("turn/start", {"threadId": []}, -32602),
        ("turn/start", ["invalid"], -32602),
        ("thread/start", {"model": "blocked"}, -32602),
        ("thread/start", {"model": "allowed", "config": {"model": "blocked"}}, -32602),
        ("turn/start", {"threadId": "foreign"}, -32602),
        ("turn/interrupt", {"threadId": "foreign"}, -32602),
        ("thread/start", {"model": "allowed", "config": {"model": ["wrong"]}}, -32602),
        (["unknown"], {}, -32601),
        ("unknown", {}, -32601),
    ],
)
async def test_invalid_client_calls_never_reach_worker(method, params, code):
    client, worker = Channel(), Channel()
    await client.incoming.put({"id": 1, "method": method, "params": params})
    await client.incoming.put(None)
    await gateway.relay(
        client, worker, AsyncMock(), AsyncMock(), None, blocked=["blocked"]
    )
    error = client.outgoing.get_nowait()
    assert error["id"] == 1
    assert error["error"]["code"] == code
    assert worker.outgoing.empty()


async def test_relay_filters_models_and_rechecks_quota_after_thread_creation():
    client, worker = Channel(), Channel()
    account = SimpleNamespace(
        checked=1, usage_until=10, budget_delay=AsyncMock(return_value=42)
    )
    costs = SimpleNamespace(
        models={}, handle=AsyncMock(), close=AsyncMock(), start=AsyncMock()
    )
    relay = asyncio.create_task(
        gateway.relay(
            client,
            worker,
            AsyncMock(),
            account,
            None,
            blocked=["blocked"],
            quota_caps={"daily": 1},
            costs=costs,
        )
    )
    try:
        async with asyncio.timeout(3):
            await client.incoming.put({"method": "model/list", "id": 1})
            assert (await worker.outgoing.get())["id"] == 1
            await worker.incoming.put(
                {"id": 1, "result": {"data": [{"model": "blocked"}, {"id": "allowed"}]}}
            )
            assert (await client.outgoing.get())["result"]["data"] == [
                {"id": "allowed"}
            ]
            await client.incoming.put(
                {"method": "thread/start", "id": 2, "params": {"model": "allowed"}}
            )
            assert (await worker.outgoing.get())["params"][
                "allowProviderModelFallback"
            ] is False
            await worker.incoming.put({"id": 2, "result": {"thread": {"id": "t"}}})
            assert (await client.outgoing.get())["id"] == 2
            assert costs.models == {"t": "allowed"}
            await client.incoming.put(
                {
                    "method": "turn/start",
                    "id": 3,
                    "params": {"threadId": "t", "input": ["hello"]},
                }
            )
            reply = await client.outgoing.get()
            assert reply["error"]["code"] == -32000
            assert "42s" in reply["error"]["message"]
            costs.start.assert_not_awaited()
            assert worker.outgoing.empty()
            await worker.incoming.put({"method": "account/rateLimits/updated"})
            await client.outgoing.get()
            assert account.checked == 0
            await worker.incoming.put(
                {
                    "method": "turn/completed",
                    "params": {"turn": {"status": "completed"}},
                }
            )
            await client.outgoing.get()
            assert account.usage_until == 0
    finally:
        await client.incoming.put(None)
        await relay
    costs.close.assert_awaited_once()


@pytest.mark.parametrize(
    "payload,error", [([], TypeError), ({"method": "item/tool/call"}, ValueError)]
)
async def test_invalid_worker_message_fails_closed(payload, error):
    client, worker = Channel(), Channel()
    await worker.incoming.put(payload)
    with pytest.raises(error):
        await gateway.relay(client, worker, AsyncMock(), AsyncMock(), None)
    assert client.outgoing.empty()


async def test_revoked_client_stops_before_dispatch():
    client, worker = Channel(), Channel()
    client.scope["router_valid"] = AsyncMock(return_value=False)
    await client.incoming.put({"method": "model/list", "id": 1})
    await asyncio.wait_for(
        gateway.relay(client, worker, AsyncMock(), AsyncMock(), None), 2
    )
    assert worker.outgoing.empty()


@pytest.mark.parametrize(
    "payload,error",
    [([], TypeError), ({"method": "thread/start", "params": {}}, ValueError)],
)
async def test_invalid_client_frames_close_the_relay_and_release_costs(payload, error):
    client, worker = Channel(), Channel()
    costs = SimpleNamespace(close=AsyncMock())
    await client.incoming.put(payload)
    with pytest.raises(error):
        await asyncio.wait_for(
            gateway.relay(client, worker, AsyncMock(), AsyncMock(), None, costs=costs),
            2,
        )
    costs.close.assert_awaited_once()
    assert worker.outgoing.empty()


@pytest.mark.parametrize("invalid_model", [False, True])
async def test_relay_never_charges_a_stale_or_invalid_thread_model(invalid_model):
    client, worker = Channel(), Channel()
    costs = SimpleNamespace(
        models={"t": "old"}, handle=AsyncMock(), start=AsyncMock(), close=AsyncMock()
    )
    relay = asyncio.create_task(
        gateway.relay(client, worker, AsyncMock(), AsyncMock(), None, costs=costs)
    )
    async with asyncio.timeout(3):
        await client.incoming.put({"id": 1, "method": "thread/start", "params": {}})
        assert (await worker.outgoing.get())["id"] == 1
        result = {"thread": {"id": "t"}}
        if invalid_model:
            result["model"] = ["invalid"]
        await worker.incoming.put({"id": 1, "result": result})
        if invalid_model:
            with pytest.raises(TypeError, match="Invalid thread model"):
                await relay
        else:
            assert (await client.outgoing.get())["id"] == 1
            assert "t" not in costs.models
            await client.incoming.put(
                {
                    "id": 2,
                    "method": "turn/start",
                    "params": {"threadId": "t", "input": []},
                }
            )
            with pytest.raises(ValueError, match="Missing turn input"):
                await relay
    assert worker.outgoing.empty()
    costs.start.assert_not_awaited()
    costs.close.assert_awaited_once()


async def test_revocation_during_turn_admission_stops_forwarding():
    client, worker = Channel(), Channel()
    client.scope["router_valid"] = AsyncMock(side_effect=[True, True, False])
    costs = SimpleNamespace(
        models={}, handle=AsyncMock(), start=AsyncMock(), close=AsyncMock()
    )
    pool = AsyncMock()
    task = asyncio.create_task(
        gateway.relay(client, worker, pool, AsyncMock(), None, costs=costs)
    )
    async with asyncio.timeout(3):
        await client.incoming.put(
            {"id": 1, "method": "thread/start", "params": {"model": "allowed"}}
        )
        assert (await worker.outgoing.get())["id"] == 1
        await worker.incoming.put({"id": 1, "result": {"thread": {"id": "t"}}})
        assert (await client.outgoing.get())["id"] == 1
        await client.incoming.put(
            {
                "id": 2,
                "method": "turn/start",
                "params": {"threadId": "t", "input": ["hi"]},
            }
        )
        await task
    pool.before_turn.assert_awaited_once()
    costs.start.assert_not_awaited()
    costs.close.assert_awaited_once()
    assert worker.outgoing.empty()


async def test_subscription_relay_requires_an_assigned_thread_and_turn_input():
    client, worker = Channel(), Channel()
    pool = AsyncMock()
    account = SimpleNamespace(budget_delay=AsyncMock(return_value=None))
    task = asyncio.create_task(
        gateway.relay(client, worker, pool, account, "one", quota_caps={"daily": 1})
    )
    async with asyncio.timeout(3):
        await client.incoming.put({"id": 1, "method": "thread/start", "params": {}})
        assert (await worker.outgoing.get())["id"] == 1
        await worker.incoming.put({"id": 1, "error": {"code": -1}})
        assert (await client.outgoing.get())["error"]["code"] == -1
        await client.incoming.put({"id": 2, "method": "thread/start"})
        assert (await worker.outgoing.get())["id"] == 2
        await worker.incoming.put({"id": 2, "result": {"thread": {"id": "t"}}})
        assert (await client.outgoing.get())["id"] == 2
        turn = {
            "id": 3,
            "method": "turn/start",
            "params": {"threadId": "t", "input": ["hi"]},
        }
        await client.incoming.put(turn)
        assert await worker.outgoing.get() == turn
        pool.before_turn.assert_not_awaited()
        account.budget_delay.assert_awaited_once_with({"daily": 1})
        await client.incoming.put({**turn, "id": 4, "params": {"threadId": "t"}})
        await client.incoming.put(None)
        with pytest.raises(ValueError, match="Missing turn input"):
            await task
    assert worker.outgoing.empty()

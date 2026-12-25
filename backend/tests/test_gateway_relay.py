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
        ("thread/start", {"model": "blocked"}, -32602),
        ("thread/start", {"model": "allowed", "config": {"model": "blocked"}}, -32602),
        ("turn/start", {"threadId": "foreign"}, -32602),
        ("turn/interrupt", {"threadId": "foreign"}, -32602),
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

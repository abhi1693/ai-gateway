"""Codex notifications can arrive before the worker acknowledges turn/start."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import codex_chat
import pytest
from pool import Limits


def event(method, **params):
    return json.dumps(
        {"method": method, "params": {"threadId": "t", "turnId": "u", **params}}
    )


def started(turn_id="u"):
    return json.dumps({"id": 3, "result": {"turn": {"id": turn_id}}})


async def test_early_events_keep_order_and_foreign_completion_does_not_end_turn():
    ws = AsyncMock()
    ws.recv.side_effect = [
        event("account/rateLimits/updated", threadId="other"),
        event("first"),
        event("turn/completed", turn={"id": "other"}),
        event("second"),
        started(),
        event("turn/completed", turn={"id": "u"}),
    ]
    account = SimpleNamespace(checked=1, usage_until=1)
    events = codex_chat._TurnEvents(ws, "t", None)
    await events.wait_for_start(None)
    for expected in ("first", "second", "turn/completed"):
        method, _ = await events.next_event(account)
        assert method == expected
    assert account.checked == account.usage_until == 0
    await events.interrupt_if_active()
    ws.send.assert_not_awaited()


@pytest.mark.parametrize("messages", [[started("")], [event("early")] * 129])
async def test_invalid_start_does_not_interrupt_an_unidentified_turn(messages):
    ws = AsyncMock()
    ws.recv.side_effect = messages
    events = codex_chat._TurnEvents(ws, "t", None)
    with pytest.raises(ValueError):
        await events.wait_for_start(None)
    await events.interrupt_if_active()
    ws.send.assert_not_awaited()


async def test_cancelled_stream_interrupts_only_the_active_turn(monkeypatch):
    socket = MagicMock()
    ws = socket.__aenter__.return_value
    ws.send = AsyncMock()
    waiting = asyncio.Event()
    messages = asyncio.Queue()
    messages.put_nowait(started())

    async def receive():
        if messages.empty():
            waiting.set()
        return await messages.get()

    ws.recv = receive
    monkeypatch.setattr(codex_chat, "connect", lambda *args, **kwargs: socket)
    monkeypatch.setattr(codex_chat, "_start_thread", AsyncMock(return_value="t"))
    account = SimpleNamespace(
        name="a", url="ws://local", home=None, active=1, limits=Limits(False)
    )
    pool = SimpleNamespace(
        acquire=AsyncMock(return_value=account), before_turn=AsyncMock()
    )
    stream = codex_chat.generate(pool, "a", {"model": "m"}, {}, {}, set())
    task = asyncio.create_task(anext(stream))
    try:
        await asyncio.wait_for(waiting.wait(), 2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    sent = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    assert [msg["method"] for msg in sent] == ["turn/start", "turn/interrupt"]
    assert sent[-1]["params"] == {"threadId": "t", "turnId": "u"}
    assert account.active == 0

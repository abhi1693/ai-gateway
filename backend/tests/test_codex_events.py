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


@pytest.mark.parametrize("payload", [None, [], "event"])
async def test_non_object_worker_message_is_rejected(payload):
    ws = AsyncMock()
    ws.recv.return_value = json.dumps(payload)
    with pytest.raises(TypeError):
        await codex_chat.receive(ws)
    ws.send.assert_not_awaited()


@pytest.mark.parametrize("thread_id", ["", None, 42])
async def test_invalid_thread_id_stops_before_turn_start(thread_id):
    ws = AsyncMock()
    result = {
        "activePermissionProfile": {"id": "restricted"},
        "thread": {"id": thread_id},
    }
    ws.recv.side_effect = [
        json.dumps({"id": 1, "result": {}}),
        json.dumps({"id": 2, "result": result}),
    ]
    with pytest.raises(ValueError):
        await codex_chat._start_thread(ws, {"permissions": "restricted"})


async def test_missing_pool_is_unavailable():
    with pytest.raises(codex_chat.Unavailable):
        await anext(codex_chat.generate(None, None, {"model": "m"}, {}, {}, set()))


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


@pytest.mark.parametrize(
    "messages",
    [[started("")], [started(42)], [started(["invalid"])], [event("early")] * 129],
)
async def test_invalid_start_does_not_interrupt_an_unidentified_turn(messages):
    ws = AsyncMock()
    ws.recv.side_effect = messages
    events = codex_chat._TurnEvents(ws, "t", None)
    with pytest.raises(ValueError):
        await events.wait_for_start(None)
    await events.interrupt_if_active()
    ws.send.assert_not_awaited()


@pytest.mark.parametrize("outcome", ["cancel", "close", "cleanup_error", "complete"])
async def test_stream_releases_account_and_interrupts_only_active_turns(
    monkeypatch, outcome
):
    socket = MagicMock()
    ws = socket.__aenter__.return_value
    ws.send = AsyncMock()
    waiting = asyncio.Event()
    messages = asyncio.Queue()
    messages.put_nowait(started())
    if outcome != "cancel":
        messages.put_nowait(
            event(
                "item/completed",
                item={
                    "type": "agentMessage",
                    "id": "answer",
                    "text": "hello",
                },
            )
        )
    if outcome == "complete":
        messages.put_nowait(
            event("turn/completed", turn={"id": "u", "status": "completed"})
        )
    if outcome == "cleanup_error":
        images = codex_chat.TurnImages(None, "t")
        images.files.add("image.png")
        monkeypatch.setattr(codex_chat, "TurnImages", lambda *_: images)
        monkeypatch.setattr(
            codex_chat, "file_io", AsyncMock(side_effect=OSError("cleanup failed"))
        )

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
    if outcome == "cancel":
        task = asyncio.create_task(anext(stream))
        try:
            await asyncio.wait_for(waiting.wait(), 2)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    else:
        assert await anext(stream) == "hello"
        assert account.active == 1
        if outcome == "complete":
            with pytest.raises(StopAsyncIteration):
                await anext(stream)
        elif outcome == "cleanup_error":
            with pytest.raises(OSError, match="cleanup failed"):
                await stream.aclose()
        else:
            await stream.aclose()
    assert account.active == 0
    socket.__aexit__.assert_awaited_once()
    sent = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    if outcome == "complete":
        assert [msg["method"] for msg in sent] == ["turn/start"]
    else:
        assert [msg["method"] for msg in sent] == ["turn/start", "turn/interrupt"]
        assert sent[-1]["params"] == {"threadId": "t", "turnId": "u"}

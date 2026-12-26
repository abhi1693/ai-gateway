"""Authorize client frames and track thread ownership for one Codex connection."""

import asyncio
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from api import console
from concurrency.async_work import complete, decode, encode
from costs import messages as cost_messages
from fastapi import WebSocket
from inference.pool import Account, Pool

if TYPE_CHECKING:
    from costs.socket import Socket
    from websockets.asyncio.client import ClientConnection

type Message = dict[str, Any]
type RequestId = str | int
TURN_START = "turn/start"
THREAD_START = "thread/start"
THREAD_METHODS = {TURN_START, "turn/interrupt", "thread/unsubscribe"}
METHODS = {
    "initialize",
    "initialized",
    "account/read",
    "account/rateLimits/read",
    "config/read",
    "model/list",
    THREAD_START,
    *THREAD_METHODS,
    "currentTime/read",
}


def _disabled(msg: Message) -> bool:
    params = msg.get("params")
    if isinstance(params, dict) and params.keys() & {"dynamicTools", "toolOutput"}:
        return True
    method = msg.get("method")
    return "method" in msg and (not isinstance(method, str) or method not in METHODS)


def _model_allowed(params: Message, method: str, blocked: Collection[str]) -> bool:
    model = params.get("model")
    if method == THREAD_START and blocked and not model:
        return False
    config = params.get("config")
    if config is not None and not isinstance(config, dict):
        return False
    choices = (model, (config or {}).get("model"))
    return all(
        value is None or (isinstance(value, str) and value not in blocked)
        for value in choices
    )


def _charge_error(reason: str, costs: "Socket") -> Message:
    block = getattr(costs.meter, "cost_denial", None)
    info = (
        cost_messages.explanation(reason, block.cost_reason, block.reset_at)
        if block
        else {}
    )
    error: Message = {"code": -32602, "message": info.pop("message", reason)}
    if reason in ("cost_unbounded", "cost_budget_exhausted"):
        error["data"] = {"code": reason, **info}
    return error


@dataclass(slots=True, repr=False)
class _Relay:
    client: WebSocket
    upstream: "ClientConnection"
    pool: Pool
    account: Account
    pin: str | None
    blocked: Collection[str]
    costs: "Socket | None"
    quota_caps: dict[str, int] | None
    valid: Callable[[], Awaitable[bool]] | None
    listings: set[RequestId | None] = field(default_factory=set)
    threads: set[str] = field(default_factory=set)
    starts: dict[RequestId, str | None] = field(default_factory=dict)

    async def _reject(self, msg: Message, code: int, message: str) -> None:
        await self.client.send_json(
            {"id": msg.get("id"), "error": {"code": code, "message": message}}
        )

    async def _prepare(self, msg: Message, raw: str) -> str | None:
        if _disabled(msg):
            await self._reject(msg, -32601, "Method disabled")
            return None
        method = msg.get("method")
        if self.blocked and method == "model/list":
            self.listings.add(msg.get("id"))
        if method != THREAD_START and method not in THREAD_METHODS:
            return raw
        params = msg.get("params", {})
        if not isinstance(params, dict):
            await self._reject(msg, -32602, "Invalid request parameters")
            return None
        if method in (THREAD_START, TURN_START) and not _model_allowed(
            params, method, self.blocked
        ):
            await self._reject(msg, -32602, "Explicit enabled model required")
            return None
        if method == THREAD_START:
            if msg.get("id") is None:
                raise ValueError("Missing request ID")
            self.starts[msg["id"]] = params.get("model")
            if self.blocked:
                params["allowProviderModelFallback"] = False
                return await encode(msg, len(raw))
            return raw
        thread_id = params.get("threadId")
        if not isinstance(thread_id, str) or thread_id not in self.threads:
            await self._reject(msg, -32602, "Unknown thread")
            return None
        return raw

    async def _at_capacity(self, msg: Message) -> bool:
        if not self.quota_caps:
            return False
        delay = await self.account.budget_delay(self.quota_caps)
        if not delay:
            return False
        await self._reject(
            msg,
            -32000,
            f"Subscription budget reached or usage unavailable. Retry in {delay}s.",
        )
        return True

    async def _charge(self, msg: Message) -> bool:
        if not self.costs:
            return True
        reason = await self.costs.start(msg["params"], msg["id"])
        if not reason:
            return True
        await self.client.send_json(
            {"id": msg["id"], "error": _charge_error(reason, self.costs)}
        )
        return False

    async def _admit(self, msg: Message) -> bool:
        """Recheck workspace access after any asynchronous quota reset."""
        inputs = msg["params"].get("input")
        if msg.get("id") is None or not isinstance(inputs, list) or not inputs:
            raise ValueError("Missing turn input")
        if not self.quota_caps:
            await self.pool.before_turn(
                self.account, self.pin, meter=self.client.scope.get("token_meter")
            )
        return not self.valid or await self.valid()

    async def inbound(self) -> None:
        async for raw in self.client.iter_text():
            if self.valid and not await self.valid():
                return
            msg = await decode(raw)
            if not isinstance(msg, dict):
                raise TypeError("Invalid client message")
            outgoing = await self._prepare(msg, raw)
            if outgoing is None:
                continue
            if msg.get("method") == TURN_START:
                if not await self._forward_turn(msg, outgoing):
                    return
            else:
                await self.upstream.send(outgoing)

    async def _forward_turn(self, msg: Message, raw: str) -> bool:
        """A denied turn leaves the connection usable unless its grant was revoked."""
        if await self._at_capacity(msg):
            return True
        if not await self._admit(msg):
            return False
        if await self._charge(msg):
            await self.upstream.send(raw)
        return True

    def _worker_event(self, reply: Message) -> None:
        method = reply.get("method")
        if method == "item/tool/call":
            raise ValueError("Unsupported client request")
        if method == "account/rateLimits/updated":
            self.account.checked = 0
        if method == "turn/started":
            console.signal("socket", "turn_started")
        if method == "turn/completed":
            if self.quota_caps:
                self.account.checked = self.account.usage_until = 0
            turn = (reply.get("params") or {}).get("turn") or {}
            result = turn.get("status")
            console.signal(
                "socket",
                (
                    "turn_" + result
                    if result in ("completed", "failed", "interrupted")
                    else "turn_ended"
                ),
            )

    def _thread_created(self, reply: Message) -> None:
        model = self.starts.pop(reply["id"])
        result = reply.get("result") or {}
        thread_id = result.get("thread", {}).get("id")
        if not isinstance(thread_id, str) or not thread_id:
            return
        self.threads.add(thread_id)
        if self.costs:
            selected = result.get("model") or model
            if selected is None:
                self.costs.models.pop(thread_id, None)
            elif isinstance(selected, str):
                self.costs.models[thread_id] = selected
            else:
                raise TypeError("Invalid thread model")

    async def _worker_result(self, reply: Message, raw: str | bytes) -> str | bytes:
        if reply.get("id") in self.listings:
            self.listings.discard(reply["id"])
            result = reply.get("result") or {}
            if "data" in result:
                result["data"] = [
                    m
                    for m in result["data"]
                    if m.get("model", m.get("id")) not in self.blocked
                ]
                raw = await encode(reply, len(raw))
        if reply.get("id") in self.starts:
            self._thread_created(reply)
        return raw

    async def outbound(self) -> None:
        async for raw in self.upstream:
            reply = await decode(raw)
            if not isinstance(reply, dict):
                raise TypeError("Invalid worker message")
            if "method" in reply:
                self._worker_event(reply)
            else:
                raw = await self._worker_result(reply, raw)
            if self.costs:
                await self.costs.handle(reply)
            await self.client.send_text(raw if isinstance(raw, str) else raw.decode())


async def relay(
    client: WebSocket,
    upstream: "ClientConnection",
    pool: Pool,
    account: Account,
    pin: str | None,
    blocked: Collection[str] = (),
    *,
    costs: "Socket | None" = None,
    quota_caps: dict[str, int] | None = None,
) -> None:
    state = _Relay(
        client,
        upstream,
        pool,
        account,
        pin,
        blocked,
        costs,
        quota_caps,
        client.scope.get("router_valid"),
    )
    tasks = [
        asyncio.create_task(state.inbound()),
        asyncio.create_task(state.outbound()),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        if costs:
            await complete(costs.close())
        for result in results:
            if isinstance(result, Exception):
                raise result

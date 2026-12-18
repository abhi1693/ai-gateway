"""Translate an authorized text chat into one isolated Codex turn."""

import asyncio
import json
import time
import uuid
from contextlib import suppress

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

ERRORS = (
    OSError,
    WebSocketException,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    RecursionError,
)


class Unavailable(Exception):
    pass


def translate(data, model):
    if data.keys() - {
        "messages",
        "model",
        "stream",
        "stream_options",
        "response_format",
        "reasoning_effort",
    }:
        raise ValueError("Unsupported Codex option")
    instructions = []
    conversation = []
    for msg in data["messages"]:
        if msg.keys() - {"role", "content"} or not isinstance(msg["content"], str):
            raise ValueError
        if msg["role"] in ("system", "developer"):
            instructions.append(msg["content"])
        elif msg["role"] in ("user", "assistant"):
            conversation.append(msg)
        else:
            raise ValueError
    if (
        not conversation
        or conversation[-1]["role"] != "user"
        or not conversation[-1]["content"].strip()
    ):
        raise ValueError
    text = (
        conversation[0]["content"]
        if len(conversation) == 1
        else (
            "Answer the last user message in this JSON conversation:\n"
            + json.dumps(conversation, ensure_ascii=False)
        )
    )
    profile = "router-" + uuid.uuid4().hex
    thread = {
        "model": model,
        "ephemeral": True,
        "approvalPolicy": "never",
        "permissions": profile,
        "config": {
            "project_doc_max_bytes": 0,
            "web_search": "disabled",
            "features": {
                "code_mode_host": False,
                "shell_tool": False,
                "multi_agent_v2": False,
            },
            "permissions": {
                profile: {"filesystem": {"/": "deny"}, "network": {"enabled": False}}
            },
        },
    }
    if instructions:
        thread["developerInstructions"] = "\n\n".join(instructions)
    turn = {"input": [{"type": "text", "text": text}]}
    if "reasoning_effort" in data:
        if data["reasoning_effort"] not in (
            "none",
            "minimal",
            "low",
            "medium",
            "high",
            "xhigh",
        ):
            raise ValueError
        turn["effort"] = data["reasoning_effort"]
    fmt = data.get("response_format", {"type": "text"})
    if not isinstance(fmt, dict):
        raise TypeError
    if fmt.get("type") == "json_schema":
        spec = fmt.get("json_schema")
        if not isinstance(spec, dict) or not isinstance(spec.get("schema"), dict):
            raise ValueError
        turn["outputSchema"] = spec["schema"]
    elif fmt.get("type") != "text":
        raise ValueError
    return thread, turn


async def receive(ws):
    msg = json.loads(await ws.recv())
    if "method" in msg and "id" in msg:
        # Never grant approvals, permissions, or interactive tool requests.
        await ws.send(
            json.dumps(
                {"id": msg["id"], "error": {"code": -32601, "message": "Disabled"}}
            )
        )
        raise ValueError
    return msg


async def rpc(ws, seq, method, params):
    await ws.send(json.dumps({"id": seq, "method": method, "params": params}))
    async with asyncio.timeout(30):
        while True:
            msg = await receive(ws)
            if msg.get("id") == seq:
                return msg["result"]


async def generate(pool, pin, thread, turn, usage):
    deadline = asyncio.get_running_loop().time() + 180
    account = await pool.acquire(pin)
    if account is None:
        raise Unavailable
    try:
        async with connect(
            account.url,
            proxy=None,
            open_timeout=5,
            close_timeout=1,
            max_size=8 * 1024**2,
        ) as ws:
            await rpc(
                ws,
                1,
                "initialize",
                {
                    "clientInfo": {"name": "ai-router", "version": "1"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            await ws.send('{"method":"initialized","params":{}}')
            result = await rpc(ws, 2, "thread/start", thread)
            permissions = result["activePermissionProfile"]
            if (
                permissions["id"] != thread["permissions"]
                or permissions.get("extends") is not None
            ):
                raise ValueError
            tid = result["thread"]["id"]
            turn["threadId"] = tid
            await pool.before_turn(account, pin)
            if not account.limits or account.limits.exhausted:
                raise Unavailable
            await ws.send(json.dumps({"id": 3, "method": "turn/start", "params": turn}))
            turn_id = None
            complete = False
            pending = []
            size = 0
            answer_ids = set()
            sent = {}
            try:
                while True:
                    async with asyncio.timeout_at(deadline):
                        msg = (
                            pending.pop() if turn_id and pending else await receive(ws)
                        )
                    if not turn_id:
                        if msg.get("id") == 3:
                            turn_id = msg["result"]["turn"]["id"]
                            pending.reverse()
                        else:
                            if len(pending) >= 128:
                                raise ValueError
                            pending.append(msg)
                        continue
                    method = msg.get("method")
                    params = msg.get("params") or {}
                    if method == "account/rateLimits/updated":
                        account.checked = 0
                    if params.get("threadId") != tid:
                        continue
                    if method == "turn/completed" and params["turn"]["id"] == turn_id:
                        complete = True
                        if params["turn"]["status"] != "completed" or not size:
                            raise ValueError
                        return
                    if params.get("turnId") != turn_id:
                        continue
                    if method == "thread/tokenUsage/updated":
                        stats = params["tokenUsage"]["total"]
                        usage.update(
                            prompt_tokens=stats["inputTokens"],
                            completion_tokens=stats["outputTokens"],
                            total_tokens=stats["totalTokens"],
                        )
                    elif method == "item/started":
                        item = params["item"]
                        if (
                            item.get("type") == "agentMessage"
                            and item.get("phase") == "final_answer"
                        ):
                            answer_ids.add(item["id"])
                    elif (
                        method == "item/agentMessage/delta"
                        and params.get("itemId") in answer_ids
                    ):
                        content = params["delta"]
                        size += len(content.encode())
                        if size > 8 * 1024**2:
                            raise ValueError
                        sent.setdefault(params["itemId"], []).append(content)
                        if content:
                            yield content
                    elif (
                        method == "item/completed"
                        and params["item"]["type"] == "agentMessage"
                    ):
                        item = params["item"]
                        if item.get("phase") == "commentary":
                            continue
                        prior = "".join(sent.pop(item["id"], []))
                        if not item["text"].startswith(prior):
                            raise ValueError
                        content = item["text"][len(prior) :]
                        size += len(content.encode())
                        if size > 8 * 1024**2:
                            raise ValueError
                        if content:
                            yield content
            finally:
                if turn_id and not complete:
                    with suppress(OSError, WebSocketException):
                        await ws.send(
                            json.dumps(
                                {
                                    "id": 4,
                                    "method": "turn/interrupt",
                                    "params": {"threadId": tid, "turnId": turn_id},
                                }
                            )
                        )
    finally:
        account.active -= 1


def metadata(alias):
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex,
        "created": int(time.time()),
        "model": alias,
    }


async def stream(first, source, meta, usage, include_usage):
    def chunk(delta, finish=None):
        data = {
            **meta,
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return "data: " + json.dumps(data) + "\n\n"

    try:
        yield chunk({"role": "assistant", "content": first})
        async for text in source:
            yield chunk({"content": text})
        yield chunk({}, "stop")
        if include_usage and usage:
            yield (
                "data: "
                + json.dumps(
                    {
                        **meta,
                        "object": "chat.completion.chunk",
                        "choices": [],
                        "usage": usage,
                    }
                )
                + "\n\n"
            )
        yield "data: [DONE]\n\n"
    except ERRORS:
        yield 'data: {"error":{"type":"upstream_error","message":"Codex turn interrupted"}}\n\n'

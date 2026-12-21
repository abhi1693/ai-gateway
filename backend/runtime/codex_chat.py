"""Translate an authorized chat into one isolated Codex turn."""

import asyncio
import json
import time
import uuid
from contextlib import suppress

import content_files
import failover
import image_inputs
import searxng
from async_work import compute, decode, encode, file_io
from chat_output import stream_error
from codex_images import OUTPUT_LIMIT, TurnImages
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.frames import CloseCode

ERRORS = (
    OSError,
    WebSocketException,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    RecursionError,
)


ERROR_MESSAGES = {
    "unsupported_reasoning_effort": "The requested reasoning_effort is unsupported. Omit it to use the model default or choose an advertised level.",
    "unsupported_output_schema": "The model rejected the response_format JSON schema. Check its supported schema keywords.",
    "context_length_exceeded": "The request exceeds the model context window. Shorten the input.",
    "codex_rate_limited": "Codex usage or rate limit reached. Retry later.",
    "codex_turn_failed": "Codex could not complete the turn.",
    "codex_image_unavailable": "Codex could not return a usable image. Check the request and account limits before retrying.",
    "web_operation_limit": "The alias web operation limit was exceeded.",
    "search_limit": "The alias search limit was exceeded.",
    "call_token_limit": "The per-call token limit was exceeded.",
    "alias_token_limit": "The alias token limit was exceeded.",
    "unverified_web_operation": "A web operation could not be counted.",
}


class Rejection(Exception):
    def __init__(self, status, code, cause=None):
        self.status = status
        self.code = code
        self.cause = "rate_limit" if code == "codex_rate_limited" else cause

    def public(self):
        return {
            "message": ERROR_MESSAGES.get(self.code)
            or content_files.FILE_ERRORS[self.code],
            "code": self.code,
            "type": self.code,
        }


def rejection(error):
    """Only fixed public messages may leave the adapter, never provider text."""
    if isinstance(error, dict):
        text = " ".join(
            str(error.get(k, ""))
            for k in ("code", "message", "codexErrorInfo", "additionalDetails", "data")
        ).lower()
        if (
            "reasoning_effort" in text
            or "reasoning.effort" in text
            or "reasoning effort" in text
        ) and ("unsupported" in text or "not supported" in text):
            return Rejection(400, "unsupported_reasoning_effort")
        if "invalid_json_schema" in text or "invalid schema" in text:
            return Rejection(400, "unsupported_output_schema")
        if "contextwindowexceeded" in text or "context_length_exceeded" in text:
            return Rejection(400, "context_length_exceeded")
        if any(
            code in text
            for code in (
                "ratelimitexceeded",
                "usagelimitexceeded",
                "rate_limit_exceeded",
                "usage_limit_reached",
            )
        ):
            return Rejection(429, "codex_rate_limited")
        status = error.get("status") or error.get("status_code")
        if type(status) is not int:
            status = (
                503
                if any(
                    term in text
                    for term in (
                        "serveroverloaded",
                        "server_overloaded",
                        "internal server error",
                        "service unavailable",
                        "server_error",
                        "internalservererror",
                    )
                )
                else 400
            )
        return Rejection(
            502, "codex_turn_failed", failover.classify(status, {"message": text})
        )
    return Rejection(502, "codex_turn_failed", "rejected")


class Unavailable(Exception):
    pass


def output_schema(schema):
    """Drop only the unsupported URI annotation, never literal JSON values."""
    if not isinstance(schema, dict):
        return schema
    result = dict(schema)
    if result.get("format") == "uri":
        del result["format"]
    for key in (
        "properties",
        "patternProperties",
        "$defs",
        "definitions",
        "dependentSchemas",
    ):
        children = schema.get(key)
        if isinstance(children, dict):
            result[key] = {
                name: output_schema(child) for name, child in children.items()
            }
    for key in (
        "items",
        "prefixItems",
        "anyOf",
        "oneOf",
        "allOf",
        "additionalProperties",
        "contains",
        "not",
        "if",
        "then",
        "else",
        "propertyNames",
        "unevaluatedProperties",
        "unevaluatedItems",
    ):
        child = schema.get(key)
        if isinstance(child, list):
            result[key] = [output_schema(item) for item in child]
        elif isinstance(child, dict):
            result[key] = output_schema(child)
    return result


FIELDS = {
    "image",
    "modalities",
    "messages",
    "model",
    "stream",
    "stream_options",
    "response_format",
    "web_search_options",
    "reasoning_effort",
}


def translate(data, model):
    if data.keys() - FIELDS:
        raise ValueError("Unsupported Codex option")
    instructions = []
    conversation = []
    images = []
    if "image" in data.get("modalities", ()):
        instructions.append(
            "Use image generation to return a finished image for this request."
        )
        if data.get("image", {}).keys() - {"action"}:
            raise ValueError("Unsupported Codex image settings")
        if guidance := image_inputs.layout(data).instructions():
            instructions.append(guidance)
    for msg in data["messages"]:
        if msg.keys() - {"role", "content"}:
            raise ValueError
        if msg["role"] == "user" and isinstance(msg["content"], list):
            parts = []
            for part in msg["content"]:
                if part["type"] == "text":
                    parts.append(part["text"])
                elif part["type"] == "image_url":
                    images.append({"type": "image", "url": part["image_url"]["url"]})
                    parts.append(f"[Image {len(images)}]")
                else:
                    raise ValueError
            msg = {**msg, "content": "\n".join(parts)}
        if not isinstance(msg["content"], str):
            raise TypeError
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
        "allowProviderModelFallback": False,
        # A chat turn needs no workspace, including repository skill discovery.
        "environments": [],
        "approvalPolicy": "never",
        "permissions": profile,
        "config": {
            "project_doc_max_bytes": 0,
            "web_search": "live" if "web_search_options" in data else "disabled",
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
    turn = {"input": [{"type": "text", "text": text}, *images]}
    if "reasoning_effort" in data:
        if data["reasoning_effort"] not in (
            "none",
            "minimal",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
            "ultra",
            "persistent",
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
        turn["outputSchema"] = output_schema(spec["schema"])
    elif fmt.get("type") != "text":
        raise ValueError
    return thread, turn


async def receive(ws):
    msg = await decode(await ws.recv())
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
                if "error" in msg:
                    raise rejection(msg["error"])
                return msg["result"]


async def confirm(meter):
    # Permission changes while connecting or waiting on quota must be visible
    # before starting a billable turn.
    from fastapi import HTTPException

    if error := await meter.recheck():
        raise HTTPException(409 if error == "workspace_changed" else 401, error)


def check_output_size(text_bytes, image_bytes):
    if text_bytes + image_bytes > OUTPUT_LIMIT:
        if image_bytes:
            raise Rejection(502, "codex_image_unavailable")
        raise ValueError


async def generate(
    pool, pin, thread, turn, usage, searches, meter=None, *, image_blocks=None
):
    deadline = asyncio.get_running_loop().time() + 180
    selected = getattr(meter, "selected_account", None)
    account = selected or await pool.acquire(pin, thread["model"])
    if account is None:
        raise Unavailable
    if meter:
        meter.connection = account.name
    try:
        image_block = (image_blocks or {}).get(account.name)
        if image_block:
            thread["developerInstructions"] = (
                thread.get("developerInstructions", "")
                + "\nReturn text only. Do not use image generation or image editing."
            ).strip()
        async with connect(
            account.url,
            proxy=None,
            open_timeout=5,
            close_timeout=1,
            max_size=OUTPUT_LIMIT,
        ) as ws:
            await rpc(
                ws,
                1,
                "initialize",
                {
                    "clientInfo": {"name": "ai-gateway", "version": "1"},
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
            if meter and not getattr(meter, "routed", False):
                await confirm(meter)
            # A scorer-selected pin must never implicitly spend reset credits.
            if not getattr(meter, "routed", False):
                await pool.before_turn(account, pin, meter=meter)
            if meter:
                await confirm(meter)
            if not account.limits:
                raise Unavailable
            if account.limits.exhausted:
                if meter:
                    meter.retry_after = max(
                        1,
                        (account.limits.reset or int(time.time()) + 20)
                        - int(time.time()),
                    )
                raise Rejection(429, "codex_rate_limited")
            if meter:
                meter.dispatch()
            await ws.send(
                await compute(
                    json.dumps, {"id": 3, "method": "turn/start", "params": turn}
                )
            )
            turn_id = None
            complete = False
            pending = []
            turn_error = None
            size = 0
            images = TurnImages(account.home, tid)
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
                            if "error" in msg:
                                if meter:
                                    meter.sent = False
                                raise rejection(msg["error"])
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
                        account.usage_until = 0
                    if params.get("threadId") != tid:
                        continue
                    if method == "turn/completed" and params["turn"]["id"] == turn_id:
                        complete = True
                        if params["turn"]["status"] != "completed":
                            raise rejection(params["turn"].get("error") or turn_error)
                        # Some workers also include the completed items in the
                        # final turn. Deduplicate them by ID within this turn.
                        for item in params["turn"].get("items") or ():
                            if item.get("type") == "imageGeneration":
                                await images.capture(item)
                        if image_block and images.attempted:
                            raise Rejection(403, image_block)
                        if images.unusable or (images.attempted and not images.urls):
                            raise Rejection(502, "codex_image_unavailable")
                        if not size and not images.urls:
                            if problem := params["turn"].get("error") or turn_error:
                                raise rejection(problem)
                            raise Rejection(502, "codex_turn_failed", "empty_response")
                        check_output_size(size, images.size)
                        if meter:
                            meter.observation.images = len(images.urls)
                            meter.observation.completed()
                        for url in images.urls:
                            yield {"type": "image_url", "image_url": {"url": url}}
                        return
                    if params.get("turnId") != turn_id:
                        continue
                    if method == "error" and not params.get("willRetry"):
                        turn_error = params.get("error")
                    if method == "thread/tokenUsage/updated":
                        stats = params["tokenUsage"]["total"]
                        usage.update(
                            prompt_tokens=stats["inputTokens"],
                            completion_tokens=stats["outputTokens"],
                            total_tokens=stats["totalTokens"],
                            **(
                                {
                                    "prompt_tokens_details": {
                                        "cached_tokens": stats["cachedInputTokens"]
                                    }
                                }
                                if "cachedInputTokens" in stats
                                else {}
                            ),
                            **(
                                {
                                    "completion_tokens_details": {
                                        "reasoning_tokens": stats[
                                            "reasoningOutputTokens"
                                        ]
                                    }
                                }
                                if "reasoningOutputTokens" in stats
                                else {}
                            ),
                        )
                        if meter and meter.run and meter.run.alias:
                            alias = meter.run.alias
                            current = usage.get("total_tokens", 0)
                            if (
                                alias.max_tokens_per_call
                                and current > alias.max_tokens_per_call
                            ):
                                raise Rejection(429, "call_token_limit")
                            charged = sum(
                                c.get("tokens") or 0
                                for c in meter.run.calls()
                                if c is not meter.call
                            )
                            if (
                                alias.max_total_tokens
                                and charged + current > alias.max_total_tokens
                            ):
                                raise Rejection(429, "alias_token_limit")
                    elif (
                        method in ("item/started", "item/completed")
                        and params["item"]["type"] == "webSearch"
                    ):
                        item = params["item"]
                        action = item.get("action")
                        identifier = item.get("id")
                        kind = action.get("type") if isinstance(action, dict) else None
                        if not isinstance(identifier, str) or not identifier:
                            if (
                                meter
                                and meter.run
                                and meter.run.alias
                                and (
                                    meter.run.alias.max_web_operations is not None
                                    or meter.run.alias.max_searches is not None
                                )
                            ):
                                raise Rejection(502, "unverified_web_operation")
                            continue
                        if meter:
                            job = meter.run
                            if identifier not in meter.operations:
                                if len(meter.operations) >= 4096:
                                    raise Rejection(429, "web_operation_limit")
                                if job:
                                    job.operations += 1
                                    if (
                                        job.alias
                                        and job.alias.max_web_operations is not None
                                        and job.operations
                                        > job.alias.max_web_operations
                                    ):
                                        meter.operations[identifier] = "excess"
                                        raise Rejection(429, "web_operation_limit")
                            # Never count both start and completion. Unknown starts
                            # reserve one search until a non-search is confirmed.
                            previous = meter.operations.get(identifier)
                            action_kind = (
                                kind
                                if kind in ("search", "openPage", "findInPage")
                                else "unknown"
                            )
                            if (
                                previous == "search"
                                or previous
                                and action_kind == "unknown"
                            ):
                                action_kind = previous
                            meter.operations[identifier] = action_kind
                            if job:
                                query = ("unknown", "search")
                                job.search_attempts += int(action_kind in query) - int(
                                    previous in query
                                )
                                if (
                                    job.alias
                                    and job.alias.max_searches is not None
                                    and job.search_attempts > job.alias.max_searches
                                ):
                                    raise Rejection(429, "search_limit")
                        if method == "item/completed" and (
                            action is None or kind == "search"
                        ):
                            searches.add(identifier)
                    elif (
                        method in ("item/started", "item/completed")
                        and params["item"]["type"] == "imageGeneration"
                    ):
                        if meter:
                            meter.operation = "image"
                        if method == "item/completed":
                            await images.capture(params["item"])
                        else:
                            images.attempted = True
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
                        check_output_size(size, images.size)
                        sent.setdefault(params["itemId"], []).append(content)
                        if content:
                            if meter:
                                meter.observation.fragment(content)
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
                        check_output_size(size, images.size)
                        if content:
                            if meter:
                                meter.observation.fragment(content)
                            yield content
            except ConnectionClosed as exc:
                # A single oversized message is rejected before its contents
                # can be decoded. Only attribute it to an observed image turn.
                if (
                    images.attempted
                    and exc.sent is not None
                    and exc.sent.code == CloseCode.MESSAGE_TOO_BIG
                ):
                    raise Rejection(502, "codex_image_unavailable") from None
                raise
            finally:
                if images.files:
                    await file_io(images.cleanup)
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
        if selected is None:
            account.active -= 1


async def stream(first, source, meta, usage, include_usage, searches, meter=None):
    async def chunk(part=None, *, initial=False, finish=None):
        delta = {"role": "assistant"} if initial else {}
        size = 0
        if isinstance(part, str):
            delta["content"] = part
            size = len(part)
        elif part is not None:
            delta["images"] = [part]
            size = len(part["image_url"]["url"])
        data = {
            **meta,
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        if finish == "stop":
            data["web_search_calls"] = len(searches)
            data.update(searxng.evidence(meter))
        return "data: " + await encode(data, size) + "\n\n"

    try:
        yield await chunk(first, initial=True)
        async for part in source:
            yield await chunk(part)
        yield await chunk(finish="stop")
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
    except Rejection as exc:
        if meter:
            meter.observation.failure = exc.cause or "rejected"
        yield stream_error(
            meter, status=exc.status, code=exc.code, message=exc.public()["message"]
        )
    except TimeoutError:
        yield stream_error(meter, status=504, code="provider_timeout")
    except ERRORS:
        yield stream_error(meter, message="Codex turn interrupted")

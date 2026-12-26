"""Translate an authorized chat into one isolated Codex turn."""

import asyncio
import json
import time
import uuid
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, suppress
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from concurrency.async_work import compute, decode, encode, file_io
from inference import failover, searxng
from media import content_files, image_inputs
from media.codex_images import OUTPUT_LIMIT, TurnImages
from protocols.chat_output import stream_error
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.frames import CloseCode

if TYPE_CHECKING:
    from identity.token_policy import Meter
    from inference.pool import Account, Pool
    from websockets.asyncio.client import ClientConnection

ITEM_STARTED = "item/started"
ITEM_COMPLETED = "item/completed"


class ImageURL(TypedDict):
    url: str


class ImagePart(TypedDict):
    type: Literal["image_url"]
    image_url: ImageURL


type Fragment = str | ImagePart
type Payload = dict[str, Any]
type Pin = str | frozenset[str] | None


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
    "subscription_quota_limit": "Subscription budget reached or usage unavailable. Check the usage windows in Budgets or choose another connection.",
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
    def __init__(self, status: int, code: str, cause: str | None = None) -> None:
        self.status = status
        self.code = code
        self.cause = "rate_limit" if code == "codex_rate_limited" else cause

    def public(self) -> dict[str, str]:
        return {
            "message": ERROR_MESSAGES.get(self.code)
            or content_files.FILE_ERRORS[self.code],
            "code": self.code,
            "type": self.code,
        }


def _failure_status(error: Payload, text: str) -> int:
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
    return status


def rejection(error: object) -> Rejection:
    """Only fixed public messages may leave the adapter, never provider text."""
    if not isinstance(error, dict):
        return Rejection(502, "codex_turn_failed", "rejected")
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
    status = _failure_status(error, text)
    return Rejection(
        502, "codex_turn_failed", failover.classify(status, {"message": text})
    )


class Unavailable(Exception):
    pass


def output_schema(schema: object) -> object:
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


def _user_message(msg: Payload, images: list[Payload]) -> Payload:
    parts = []
    for part in msg["content"]:
        if part["type"] == "text":
            parts.append(part["text"])
        elif part["type"] == "image_url":
            images.append({"type": "image", "url": part["image_url"]["url"]})
            parts.append(f"[Image {len(images)}]")
        else:
            raise ValueError
    return {**msg, "content": "\n".join(parts)}


def _conversation(data: Payload, instructions: list[str], images: list[Payload]) -> str:
    conversation: list[Payload] = []
    for msg in data["messages"]:
        if msg.keys() - {"role", "content"}:
            raise ValueError
        if msg["role"] == "user" and isinstance(msg["content"], list):
            msg = _user_message(msg, images)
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
    return (
        conversation[0]["content"]
        if len(conversation) == 1
        else (
            "Answer the last user message in this JSON conversation:\n"
            + json.dumps(conversation, ensure_ascii=False)
        )
    )


def _turn_options(data: Payload, turn: Payload) -> None:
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


def translate(data: Payload, model: str) -> tuple[Payload, Payload]:
    if data.keys() - FIELDS:
        raise ValueError("Unsupported Codex option")
    instructions = []
    images: list[Payload] = []
    if "image" in data.get("modalities", ()):
        instructions.append(
            "Use image generation to return a finished image for this request."
        )
        if data.get("image", {}).keys() - {"action"}:
            raise ValueError("Unsupported Codex image settings")
        if guidance := image_inputs.require_layout(data).instructions():
            instructions.append(guidance)
    text = _conversation(data, instructions, images)
    profile = "router-" + uuid.uuid4().hex
    thread: Payload = {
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
    turn: Payload = {"input": [{"type": "text", "text": text}, *images]}
    _turn_options(data, turn)
    return thread, turn


async def receive(ws: "ClientConnection") -> Payload:
    msg = await decode(await ws.recv())
    if not isinstance(msg, dict):
        raise TypeError
    if "method" in msg and "id" in msg:
        # Never grant approvals, permissions, or interactive tool requests.
        await ws.send(
            json.dumps(
                {"id": msg["id"], "error": {"code": -32601, "message": "Disabled"}}
            )
        )
        raise ValueError
    return msg


async def rpc(
    ws: "ClientConnection", seq: int, method: str, params: Payload
) -> Payload:
    await ws.send(json.dumps({"id": seq, "method": method, "params": params}))
    async with asyncio.timeout(30):
        while True:
            msg = await receive(ws)
            if msg.get("id") == seq:
                if "error" in msg:
                    raise rejection(msg["error"])
                result = msg["result"]
                if not isinstance(result, dict):
                    raise TypeError
                return result


async def confirm(meter: "Meter") -> None:
    # Permission changes while connecting or waiting on quota must be visible
    # before starting a billable turn.
    from fastapi import HTTPException

    if error := await meter.recheck():
        raise HTTPException(409 if error == "workspace_changed" else 401, error)


def check_output_size(text_bytes: int, image_bytes: int) -> None:
    if text_bytes + image_bytes > OUTPUT_LIMIT:
        if image_bytes:
            raise Rejection(502, "codex_image_unavailable")
        raise ValueError


def _record_usage(stats: dict[str, int], usage: Payload, meter: "Meter | None") -> None:
    # Worker updates are cumulative totals, not increments.
    usage.update(
        prompt_tokens=stats["inputTokens"],
        completion_tokens=stats["outputTokens"],
        total_tokens=stats["totalTokens"],
    )
    if "cachedInputTokens" in stats:
        usage["prompt_tokens_details"] = {"cached_tokens": stats["cachedInputTokens"]}
    if "reasoningOutputTokens" in stats:
        usage["completion_tokens_details"] = {
            "reasoning_tokens": stats["reasoningOutputTokens"]
        }

    if not (meter and meter.run and meter.run.alias):
        return
    alias = meter.run.alias
    current = usage["total_tokens"]
    if alias.max_tokens_per_call and current > alias.max_tokens_per_call:
        raise Rejection(429, "call_token_limit")
    if alias.max_total_tokens:
        charged = sum(
            call.get("tokens") or 0
            for call in meter.run.calls()
            if call is not meter.call
        )
        if charged + current > alias.max_total_tokens:
            raise Rejection(429, "alias_token_limit")


def _reserve_web_operation(meter: "Meter", identifier: str) -> None:
    job = meter.run
    alias = job.alias if job else None
    operations = meter.operations
    if identifier not in operations:
        if len(operations) >= 4096:
            raise Rejection(429, "web_operation_limit")
        if job:
            job.operations += 1
            if (
                alias
                and alias.max_web_operations is not None
                and job.operations > alias.max_web_operations
            ):
                operations[identifier] = "excess"
                raise Rejection(429, "web_operation_limit")


def _count_web_operation(meter: "Meter", identifier: str, kind: object) -> None:
    job = meter.run
    alias = job.alias if job else None
    operations = meter.operations
    _reserve_web_operation(meter, identifier)
    # An unknown start reserves one search until a non-search is confirmed.
    previous = operations.get(identifier)
    action = (
        kind
        if isinstance(kind, str) and kind in ("search", "openPage", "findInPage")
        else "unknown"
    )
    if previous == "search" or (previous and action == "unknown"):
        action = previous
    operations[identifier] = action
    if job:
        query = ("unknown", "search")
        job.search_attempts += int(action in query) - int(previous in query)
        if (
            alias
            and alias.max_searches is not None
            and job.search_attempts > alias.max_searches
        ):
            raise Rejection(429, "search_limit")


def _record_web_item(
    item: Payload, completed: bool, searches: set[str], meter: "Meter | None"
) -> None:
    identifier = item.get("id")
    if not isinstance(identifier, str) or not identifier:
        alias = meter.run.alias if meter and meter.run else None
        if alias and (
            alias.max_web_operations is not None or alias.max_searches is not None
        ):
            raise Rejection(502, "unverified_web_operation")
        return
    action = item.get("action")
    kind = action.get("type") if isinstance(action, dict) else None
    if meter:
        _count_web_operation(meter, identifier, kind)
    if completed and (action is None or kind == "search"):
        searches.add(identifier)


async def _start_thread(ws: "ClientConnection", thread: Payload) -> str:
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
    thread_id = result["thread"]["id"]
    if not isinstance(thread_id, str) or not thread_id:
        raise ValueError
    return thread_id


def _check_turn_limits(
    account: "Account", meter: "Meter | None", *, direct: bool
) -> None:
    if not account.limits:
        if direct:
            return
        raise Unavailable
    if account.limits.exhausted:
        if meter:
            meter.retry_after = max(
                1,
                (account.limits.reset or int(time.time()) + 20) - int(time.time()),
            )
        raise Rejection(429, "codex_rate_limited")


async def _admit_turn(
    pool: "Pool",
    account: "Account",
    pin: Pin,
    meter: "Meter | None",
    quota_caps: dict[str, int] | None = None,
) -> None:
    if quota_caps and (delay := await account.budget_delay(quota_caps)):
        if meter:
            meter.retry_after = delay
        raise Rejection(429, "subscription_quota_limit")
    # A scorer-selected pin must never implicitly spend reset credits.
    routed = getattr(meter, "routed", False)
    direct = (
        meter
        and not routed
        and not pool.auto_reset
        and not account.api
        and account.name == pin
    )
    if not routed and not direct and not quota_caps:
        if meter:
            await confirm(meter)
        await pool.before_turn(account, pin, meter=meter)
    if meter:
        await confirm(meter)
    _check_turn_limits(account, meter, direct=bool(direct))


class _TurnText:
    """Track streamed prefixes per answer and the byte limit across the turn."""

    def __init__(self) -> None:
        self.size = 0
        self.pending: dict[str, list[str]] = {}

    def _message(self, method: str, item: Payload) -> str | None:
        if item["type"] != "agentMessage":
            return None
        if method == ITEM_STARTED:
            if item.get("phase") == "final_answer":
                self.pending.setdefault(item["id"], [])
            return None
        if item.get("phase") == "commentary":
            return None
        # A worker can send the whole answer only at completion, or repeat
        # a streamed prefix followed by the remaining text.
        prior = "".join(self.pending.pop(item["id"], []))
        text = item["text"]
        if not isinstance(text, str):
            raise TypeError
        if not text.startswith(prior):
            raise ValueError
        return text[len(prior) :]

    def fragment(self, method: str, params: Payload, image_bytes: int) -> str | None:
        if method == "item/agentMessage/delta":
            item_id = params.get("itemId")
            if not isinstance(item_id, str):
                return None
            parts = self.pending.get(item_id)
            if parts is None:
                return None
            content = params["delta"]
        elif method in (ITEM_STARTED, ITEM_COMPLETED):
            content = self._message(method, params["item"])
            if content is None:
                return None
            parts = None
        else:
            return None

        if not isinstance(content, str):
            raise TypeError
        size = self.size + len(content.encode())
        check_output_size(size, image_bytes)
        self.size = size
        if parts is not None and content:
            parts.append(content)
        return content


async def _collect_images(
    turn: Payload, images: TurnImages, image_block: str | None
) -> None:
    # Workers may repeat images already received through item/completed.
    # TurnImages deduplicates both sources by item ID.
    for item in turn.get("items") or ():
        if item.get("type") == "imageGeneration":
            await images.capture(item)
    if image_block and images.attempted:
        raise Rejection(403, image_block)
    if images.unusable or (images.attempted and not images.urls):
        raise Rejection(502, "codex_image_unavailable")


async def _finish_turn(
    turn: Payload,
    turn_error: object,
    text_bytes: int,
    images: TurnImages,
    image_block: str | None,
    meter: "Meter | None",
) -> None:
    """Validate all output before marking the turn complete or releasing images."""
    problem = turn.get("error") or turn_error
    if turn["status"] != "completed":
        await images.discard_turn(turn.get("items"))
        raise rejection(problem)

    await _collect_images(turn, images, image_block)
    if not text_bytes and not images.urls:
        if problem:
            raise rejection(problem)
        raise Rejection(502, "codex_turn_failed", "empty_response")
    check_output_size(text_bytes, images.size)
    if meter:
        meter.observation.images = len(images.urls)
        meter.observation.completed()


class _TurnEvents:
    """Buffer early notifications and deliver only events for the active turn."""

    def __init__(
        self, ws: "ClientConnection", thread_id: str, deadline: float | None
    ) -> None:
        self.ws = ws
        self.thread_id = thread_id
        self.deadline = deadline
        self.turn_id: str | None = None
        self.pending: deque[Payload] = deque()
        self.complete = False

    def _accept_start(self, msg: Payload, meter: "Meter | None") -> None:
        if "error" in msg:
            if meter:
                meter.sent = False
            raise rejection(msg["error"])
        turn_id = msg["result"]["turn"]["id"]
        if not isinstance(turn_id, str) or not turn_id:
            raise ValueError
        self.turn_id = turn_id

    async def wait_for_start(self, meter: "Meter | None") -> None:
        async with asyncio.timeout_at(self.deadline):
            while True:
                msg = await receive(self.ws)
                if msg.get("id") == 3:
                    self._accept_start(msg, meter)
                    return
                if len(self.pending) >= 128:
                    raise ValueError
                self.pending.append(msg)

    def _matches_turn(self, method: str, params: Payload) -> bool:
        if params.get("threadId") != self.thread_id:
            return False
        if method == "turn/completed":
            if params["turn"]["id"] != self.turn_id:
                return False
            self.complete = True
        elif params.get("turnId") != self.turn_id:
            return False
        return True

    async def next_event(self, account: "Account") -> tuple[str, Payload]:
        async with asyncio.timeout_at(self.deadline):
            while True:
                msg = self.pending.popleft() if self.pending else await receive(self.ws)
                method = msg.get("method")
                params = msg.get("params") or {}
                # Quota updates apply to the account, even outside this thread.
                if not isinstance(method, str):
                    continue
                if method == "account/rateLimits/updated":
                    account.checked = 0
                    account.usage_until = 0
                if not self._matches_turn(method, params):
                    continue
                return method, params

    async def interrupt_if_active(self) -> None:
        if not self.turn_id or self.complete:
            return
        with suppress(OSError, WebSocketException):
            await self.ws.send(
                json.dumps(
                    {
                        "id": 4,
                        "method": "turn/interrupt",
                        "params": {"threadId": self.thread_id, "turnId": self.turn_id},
                    }
                )
            )


async def _item_fragment(
    method: str,
    params: Payload,
    text: _TurnText,
    images: TurnImages,
    searches: set[str],
    meter: "Meter | None",
) -> str | None:
    if method in (ITEM_STARTED, ITEM_COMPLETED):
        item = params["item"]
        completed = method == ITEM_COMPLETED
        if item["type"] == "webSearch":
            _record_web_item(item, completed, searches, meter)
            return None
        if item["type"] == "imageGeneration":
            if meter:
                meter.operation = "image"
            if completed:
                await images.capture(item)
            else:
                images.attempted = True
            return None
    content = text.fragment(method, params, images.size)
    if content and meter:
        meter.observation.fragment(content)
    return content


async def _cleanup_turn(images: TurnImages, events: _TurnEvents) -> None:
    try:
        if images.files:
            await file_io(images.cleanup)
    finally:
        await events.interrupt_if_active()


async def _turn_output(
    events: _TurnEvents,
    account: "Account",
    usage: Payload,
    searches: set[str],
    meter: "Meter | None",
    image_block: str | None,
) -> AsyncGenerator[Fragment, None]:
    turn_error = None
    text = _TurnText()
    images = TurnImages(account.home, events.thread_id)
    try:
        await events.wait_for_start(meter)
        while True:
            method, params = await events.next_event(account)
            if method == "turn/completed":
                await _finish_turn(
                    params["turn"], turn_error, text.size, images, image_block, meter
                )
                for url in images.urls:
                    yield {"type": "image_url", "image_url": {"url": url}}
                return
            if method == "error" and not params.get("willRetry"):
                turn_error = params.get("error")
            elif method == "thread/tokenUsage/updated":
                _record_usage(params["tokenUsage"]["total"], usage, meter)
            elif content := await _item_fragment(
                method, params, text, images, searches, meter
            ):
                yield content
    except ConnectionClosed as exc:
        # Only attribute an oversized WebSocket message to an observed image turn.
        if (
            images.attempted
            and exc.sent is not None
            and exc.sent.code == CloseCode.MESSAGE_TOO_BIG
        ):
            raise Rejection(502, "codex_image_unavailable") from None
        raise
    finally:
        await _cleanup_turn(images, events)


async def generate(
    pool: "Pool | None",
    pin: Pin,
    thread: Payload,
    turn: Payload,
    usage: Payload,
    searches: set[str],
    meter: "Meter | None" = None,
    *,
    image_blocks: dict[str, str] | None = None,
    quota_caps: dict[str, int] | None = None,
) -> AsyncGenerator[Fragment, None]:
    if pool is None:
        raise Unavailable
    deadline = asyncio.get_running_loop().time() + 180
    selected: Account | None = getattr(meter, "selected_account", None)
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
            tid = await _start_thread(ws, thread)
            turn["threadId"] = tid
            await _admit_turn(pool, account, pin, meter, quota_caps)
            if meter:
                meter.dispatch()
            await ws.send(
                await compute(
                    json.dumps, {"id": 3, "method": "turn/start", "params": turn}
                )
            )
            events = _TurnEvents(ws, tid, deadline)
            output = _turn_output(events, account, usage, searches, meter, image_block)
            async with aclosing(output):
                async for fragment in output:
                    yield fragment
    finally:
        if quota_caps:
            account.checked = account.usage_until = 0
        if selected is None:
            account.active -= 1


async def _stream_chunk(
    meta: Payload,
    searches: set[str],
    meter: "Meter | None",
    part: Fragment | None = None,
    *,
    initial: bool = False,
    finish: str | None = None,
) -> str:
    delta: Payload = {"role": "assistant"} if initial else {}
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


async def stream(
    first: Fragment,
    source: AsyncIterator[Fragment],
    meta: Payload,
    usage: Payload,
    include_usage: bool,
    searches: set[str],
    meter: "Meter | None" = None,
) -> AsyncGenerator[str, None]:

    try:
        yield await _stream_chunk(meta, searches, meter, first, initial=True)
        async for part in source:
            yield await _stream_chunk(meta, searches, meter, part)
        yield await _stream_chunk(meta, searches, meter, finish="stop")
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

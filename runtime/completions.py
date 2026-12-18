"""OpenAI-compatible chat routing. Each alias has one operator-selected destination."""

import asyncio
import hmac
import json
import ssl
import time
from collections import deque
from contextlib import AsyncExitStack, aclosing
from pathlib import Path

import codex_chat
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from settings import Settings

INPUT_LIMIT = 1024 * 1024
OUTPUT_LIMIT = 8 * INPUT_LIMIT
FIELDS = {
    "model",
    "messages",
    "stream",
    "stream_options",
    "max_tokens",
    "max_completion_tokens",
    "temperature",
    "top_p",
    "stop",
    "seed",
    "frequency_penalty",
    "presence_penalty",
    "response_format",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "reasoning_effort",
}


def authenticate(headers, tokens):
    auth = headers.getlist("authorization")
    supplied = auth[0].encode() if len(auth) == 1 else b""
    return next(
        (
            name
            for token, name in tokens.items()
            if hmac.compare_digest(token, supplied)
        ),
        None,
    )


def failure(status, code):
    return JSONResponse(
        {"error": {"message": code.replace("_", " "), "type": code, "code": code}},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


async def payload(request):
    body = bytearray()
    async with asyncio.timeout(15):
        async for chunk in request.stream():
            if len(body) + len(chunk) > INPUT_LIMIT:
                raise OverflowError
            body.extend(chunk)
    data = json.loads(body)
    if (
        not isinstance(data, dict)
        or data.keys() - FIELDS
        or not isinstance(data.get("model"), str)
    ):
        raise ValueError
    if type(data.get("stream", False)) is not bool:
        raise ValueError
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages or len(messages) > 1024:
        raise ValueError
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in (
            "user",
            "assistant",
            "developer",
            "system",
            "tool",
        ):
            raise ValueError
        content = message.get("content")
        if not isinstance(content, str) and not (
            content is None and message.get("tool_calls")
        ):
            raise ValueError
        if "tool_calls" in message and (
            message["role"] != "assistant"
            or not isinstance(message["tool_calls"], list)
        ):
            raise ValueError
        if message.keys() - {"role", "content", "tool_calls", "tool_call_id", "name"}:
            raise ValueError
    if "tools" in data and (
        not isinstance(data["tools"], list)
        or any(
            not isinstance(tool, dict) or tool.get("type") != "function"
            for tool in data["tools"]
        )
    ):
        raise ValueError
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    return data


async def bounded(response):
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > OUTPUT_LIMIT:
            raise ValueError
        yield chunk


def public_result(data, alias):
    if (
        not isinstance(data, dict)
        or "error" in data
        or not isinstance(data.get("choices"), list)
    ):
        raise ValueError
    result = {
        key: data[key]
        for key in (
            "id",
            "created",
            "object",
            "choices",
            "usage",
            "system_fingerprint",
            "service_tier",
        )
        if key in data
    }
    result["model"] = alias
    return result


async def events(response, alias):
    buffer = bytearray()
    try:
        async with asyncio.timeout(300):
            async for chunk in bounded(response):
                buffer.extend(chunk)
                while b"\n" in buffer:
                    line, _, buffer = buffer.partition(b"\n")
                    line = line.strip()
                    if not line or line.startswith(b":"):
                        continue
                    if not line.startswith(b"data:"):
                        raise ValueError
                    raw = line[5:].strip()
                    if raw == b"[DONE]":
                        yield b"data: [DONE]\n\n"
                        return
                    obj = public_result(json.loads(raw), alias)
                    yield (
                        b"data: " + json.dumps(obj, allow_nan=False).encode() + b"\n\n"
                    )
    except (ValueError, RecursionError, httpx.HTTPError, TimeoutError):
        pass
    yield b'data: {"error":{"message":"Upstream stream interrupted","type":"upstream_error"}}\n\n'


class Stream(StreamingResponse):
    """Keep the provider connection and both concurrency slots until disconnect."""

    def __init__(self, content, stack):
        super().__init__(
            content,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self.stack = stack

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.stack.aclose()


def install(api: FastAPI, cfg: Settings, tokens, pool, transport=None):
    bindings = {}
    project_slots = {
        name: asyncio.Semaphore(p.concurrency) for name, p in cfg.projects.items()
    }
    calls = {name: deque() for name in cfg.projects}
    for provider in cfg.providers.values():
        headers = {"Accept-Encoding": "identity"}
        if provider.api_key_file:
            key = Path(provider.api_key_file).read_text().strip()
            if not key or not key.isascii() or not key.isprintable() or " " in key:
                raise ValueError("Invalid provider secret")
            headers["Authorization"] = "Bearer " + key
        tls = ssl.create_default_context(cafile=provider.ca_file)
        slots = asyncio.Semaphore(provider.concurrency)
        for alias, model in provider.models.items():
            bindings[alias] = (
                provider.base_url.rstrip("/") + "/chat/completions",
                model,
                headers,
                tls,
                slots,
                provider.token_field,
            )

    @api.get("/v1/models")
    async def models(request: Request):
        name = authenticate(request.headers, tokens)
        if name is None:
            return failure(401, "invalid_api_key")
        return JSONResponse(
            {
                "object": "list",
                "data": [
                    {
                        "id": alias,
                        "created": 0,
                        "object": "model",
                        "owned_by": "ai-router",
                    }
                    for alias in cfg.projects[name].models
                ],
            },
            headers={"Cache-Control": "no-store"},
        )

    @api.post("/v1/chat/completions")
    async def complete(request: Request):
        name = authenticate(request.headers, tokens)
        if name is None:
            return failure(401, "invalid_api_key")
        project = cfg.projects[name]
        if (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            return failure(415, "expected_json")
        now = time.monotonic()
        recent = calls[name]
        while recent and recent[0] <= now - 60:
            recent.popleft()
        if len(recent) >= project.requests_per_minute or project_slots[name].locked():
            return failure(429, "project_limit")
        recent.append(now)
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(project_slots[name])
            try:
                data = await payload(request)
            except OverflowError:
                return failure(413, "request_too_large")
            except (ValueError, RecursionError, TimeoutError):
                return failure(400, "invalid_request")
            alias = data["model"]
            if alias not in project.models:
                return failure(404, "model_not_found")
            if alias in cfg.codex_models:
                try:
                    thread, turn = codex_chat.translate(data, cfg.codex_models[alias])
                except (TypeError, ValueError):
                    return failure(400, "unsupported_codex_request")
                usage = {}
                meta = codex_chat.metadata(alias)
                source = codex_chat.generate(pool, project.pin, thread, turn, usage)
                await stack.enter_async_context(aclosing(source))
                try:
                    first = await anext(source)
                    if data.get("stream"):
                        include = data.get("stream_options") == {"include_usage": True}
                        return Stream(
                            codex_chat.stream(first, source, meta, usage, include),
                            stack.pop_all(),
                        )
                    text = first + "".join([part async for part in source])
                    result = {
                        **meta,
                        "object": "chat.completion",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": text},
                                "finish_reason": "stop",
                            }
                        ],
                    }
                    if usage:
                        result["usage"] = usage
                    return JSONResponse(result, headers={"Cache-Control": "no-store"})
                except codex_chat.Unavailable:
                    return failure(503, "codex_unavailable")
                except TimeoutError:
                    return failure(504, "provider_timeout")
                except codex_chat.ERRORS:
                    return failure(502, "codex_turn_failed")
            url, model, headers, tls, slots, token_field = bindings[alias]
            data["model"] = model
            if "max_tokens" in data and "max_completion_tokens" in data:
                return failure(400, "conflicting_token_limits")
            limit = (
                "max_completion_tokens"
                if "max_completion_tokens" in data
                else "max_tokens"
            )
            budget = data.pop(limit, project.max_tokens)
            data[token_field] = budget
            if type(budget) is not int or not 0 < budget <= project.max_tokens:
                return failure(400, "invalid_token_limit")
            if slots.locked():
                return failure(429, "provider_busy")
            await stack.enter_async_context(slots)
            try:
                # Per-call client prevents cookie and connection state crossing projects.
                client = await stack.enter_async_context(
                    httpx.AsyncClient(
                        transport=transport,
                        verify=tls,
                        trust_env=False,
                        follow_redirects=False,
                        timeout=httpx.Timeout(90, connect=5),
                    )
                )
                async with asyncio.timeout(120):
                    upstream = await stack.enter_async_context(
                        client.stream("POST", url, json=data, headers=headers)
                    )
                    if upstream.status_code != 200:
                        if upstream.status_code in (400, 422, 429):
                            return failure(
                                upstream.status_code, "provider_rejected_request"
                            )
                        return failure(502, "provider_unavailable")
                    if (
                        upstream.headers.get("content-encoding", "identity")
                        != "identity"
                    ):
                        return failure(502, "unexpected_encoding")
                    mime = (
                        upstream.headers.get("content-type", "")
                        .split(";")[0]
                        .strip()
                        .lower()
                    )
                    if data.get("stream"):
                        if mime != "text/event-stream":
                            return failure(502, "invalid_provider_stream")
                        return Stream(events(upstream, alias), stack.pop_all())
                    if mime != "application/json":
                        return failure(502, "invalid_provider_response")
                    raw = b"".join([part async for part in bounded(upstream)])
                    return JSONResponse(
                        public_result(json.loads(raw), alias),
                        headers={"Cache-Control": "no-store"},
                    )
            except (httpx.TimeoutException, TimeoutError):
                return failure(504, "provider_timeout")
            except (httpx.HTTPError, ValueError, RecursionError, OverflowError):
                return failure(502, "invalid_provider_response")

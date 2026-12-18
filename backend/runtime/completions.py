"""OpenAI-compatible chat routing. Discover exact model IDs within project-authorized providers."""

import asyncio
import hmac
import json
import re
import time
from collections import Counter, defaultdict, deque
from contextlib import AsyncExitStack, aclosing

import codex_chat
import grok_responses
import httpx
from catalog import Cache, bounded, connection, http_models, model_id, resolve_headers
from connection_usage import header_quota
from endpoints import provider_transport
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pool import ModelMissing, matches
from providers import Capabilities
from settings import FeaturePolicy, Settings

INPUT_LIMIT = 1024 * 1024
FIELDS = {
    "model",
    "provider",
    "pool",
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
    "reasoning_effort",
    "web_search_options",
}


def qualified_model(route, model):
    prefix = route if route.startswith("pool/") else "provider/" + route
    return f"{prefix}/{model}"


def chat_target(data, headers):
    """Strip router-only fields before policy checks and upstream translation."""
    model = data["model"]
    targets = headers.getlist("x-ai-provider")
    for kind in ("provider", "pool"):
        if kind in data:
            name = data.pop(kind)
            if not isinstance(name, str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{1,48}", name
            ):
                raise ValueError
            targets.append(name if kind == "provider" else "pool/" + name)
    if len(targets) > 1:
        raise ValueError
    if model.startswith(("provider/", "pool/")):
        kind, name, raw = model.split("/", 2)
        route = name if kind == "provider" else "pool/" + name
        if targets and targets[0] != route:
            raise ValueError
        targets = [route]
        model = raw
    if not targets:
        return None
    if not re.fullmatch(r"(?:pool/)?[A-Za-z0-9_-]{1,48}", targets[0]):
        raise ValueError
    data["model"] = model_id(model)
    return targets[0]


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
        ):
            raise ValueError
        if not isinstance(message.get("content"), str) or message.keys() - {
            "role",
            "content",
            "name",
        }:
            raise ValueError
    if "web_search_options" in data and data["web_search_options"] != {}:
        raise ValueError
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    return data


def denied_feature(data, flags):
    fmt = data.get("response_format")
    requested = {
        "web_search": "web_search_options" in data,
        "structured_output": fmt is not None and fmt != {"type": "text"},
        "streaming": data.get("stream"),
        "reasoning_effort": "reasoning_effort" in data,
    }
    return next(
        (
            name + "_disabled"
            for name, used in requested.items()
            if used and not flags[name]
        ),
        None,
    )


def public_result(data, model):
    if (
        not isinstance(data, dict)
        or "error" in data
        or not isinstance(data.get("choices"), list)
    ):
        raise ValueError
    for choice in data["choices"]:
        if not isinstance(choice, dict) or choice.get("finish_reason") in (
            "tool_calls",
            "function_call",
        ):
            raise ValueError
        for part in ("message", "delta"):
            message = choice.get(part) or {}
            if (
                not isinstance(message, dict)
                or message.get("role") in ("tool", "function")
                or message.get("tool_calls")
                or message.get("function_call")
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
    result["model"] = model_id(data.get("model", model))
    return result


async def events(response, model, meter=None, hide_usage=False):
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
                    obj = public_result(json.loads(raw), model)
                    if meter and isinstance(obj.get("usage"), dict):
                        meter.stats.update(obj["usage"])
                        if hide_usage:
                            obj.pop("usage")
                            if not obj["choices"]:
                                continue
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


class Admission:
    """Event-loop local counts, checked against each request's configured limits."""

    def __init__(self):
        self.calls = defaultdict(deque)
        self.projects = Counter()
        self.providers = Counter()
        self.websockets = asyncio.Semaphore(64)

    @staticmethod
    def reserve(stack, counts, name):
        # No suspension between capacity check and reservation.
        counts[name] += 1

        def release():
            counts[name] -= 1
            if not counts[name]:
                del counts[name]

        stack.callback(release)


def install(
    api: FastAPI,
    cfg: Settings,
    tokens,
    pool,
    transport=None,
    *,
    disabled=None,
    keys=None,
):
    disabled = disabled or {}
    bindings = {}
    local_admission = Admission()
    caches = {}
    capabilities = {name: {} for name in cfg.providers}
    for provider_name, provider in cfg.providers.items():
        headers, tls = connection(provider, (keys or {}).get(provider_name))
        caches[provider_name] = Cache()
        bindings[provider_name] = (
            provider.base_url.rstrip("/") + "/chat/completions",
            headers,
            tls,
            provider.token_field,
        )

    cursors = {}
    default_policy = FeaturePolicy()

    def selection(project, targets):
        # Intersect grants and pins before exposing pool names or looking up catalogs.
        sources = [n for n in project.providers if n != "codex"]
        accounts = [
            n
            for n in cfg.accounts
            if "codex" in project.providers and matches(n, project.pin)
        ]
        sources.extend(accounts)
        return cfg.routing_targets(sources, targets)

    async def discover(selected, policy):
        async def lookup(source):
            if source in cfg.accounts:
                return await pool.visible_models(source) if pool else None
            return await caches[source].get(
                http_models,
                cfg.providers[source],
                transport,
                bindings[source][1:3],
                capabilities[source],
            )

        catalogs = await asyncio.gather(*(lookup(source) for source in selected))
        available = {
            selected[n] for n, ids in zip(selected, catalogs) if ids is not None
        }
        if set(selected.values()) - available:
            return None
        routes = {}
        for source, ids in zip(selected, catalogs):
            for model in sorted(ids or ()):
                if model in disabled.get(source, ()) or (
                    source in cfg.accounts and model in disabled.get("codex", ())
                ):
                    continue
                if policy and policy.models is not None and model not in policy.models:
                    continue
                routes.setdefault(model, {}).setdefault(selected[source], []).append(
                    source
                )
        return routes

    @api.get("/v1/models")
    async def models(request: Request):
        name = request.scope.get("router_project") or authenticate(
            request.headers, tokens
        )
        if name is None:
            return failure(401, "invalid_api_key")
        project = cfg.projects[name]
        policy = request.scope.get("token_policy")
        if policy:
            project = policy.narrow(project, cfg.accounts)
        try:
            routes = await discover(
                selection(project, request.headers.getlist("x-ai-provider")), policy
            )
        except ValueError:
            return failure(404, "provider_not_found")
        if routes is None:
            return failure(503, "model_catalog_unavailable")
        return JSONResponse(
            {
                "object": "list",
                "data": [
                    {
                        "id": qualified_model(source, model),
                        "created": 0,
                        "object": "model",
                        "owned_by": source,
                    }
                    for model, sources in routes.items()
                    for source in sources
                ],
            },
            headers={"Cache-Control": "no-store"},
        )

    @api.post("/v1/chat/completions")
    async def complete(request: Request):
        name = request.scope.get("router_project") or authenticate(
            request.headers, tokens
        )
        if name is None:
            return failure(401, "invalid_api_key")
        project = cfg.projects[name]
        policy = request.scope.get("token_policy")
        if policy:
            project = policy.narrow(project, cfg.accounts)
        if (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            return failure(415, "expected_json")
        now = time.monotonic()
        admission = request.scope.get("admission", local_admission)
        recent = admission.calls[name]
        while recent and recent[0] <= now - 60:
            recent.popleft()
        if (
            len(recent) >= project.requests_per_minute
            or admission.projects[name] >= project.concurrency
        ):
            return failure(429, "project_limit")
        recent.append(now)
        async with AsyncExitStack() as stack:
            admission.reserve(stack, admission.projects, name)
            try:
                data = await payload(request)
            except OverflowError:
                return failure(413, "request_too_large")
            except (ValueError, RecursionError, TimeoutError):
                return failure(400, "invalid_request")
            try:
                target = chat_target(data, request.headers)
            except ValueError:
                return failure(400, "invalid_or_conflicting_routing_target")
            if target is None:
                return failure(400, "provider_or_pool_required")
            model = data["model"]
            try:
                routes = await discover(selection(project, [target]), policy)
            except ValueError:
                return failure(404, "provider_not_found")
            if routes is None:
                return failure(503, "model_catalog_unavailable")
            if model not in routes:
                return failure(404, "model_not_found")
            route = target
            members = routes[model][route]
            pool_flags = (
                cfg.pool_features.get(route.removeprefix("pool/"))
                if route.startswith("pool/")
                else None
            )
            allowed = []
            errors = []
            for member in members:
                flags = cfg.features.get(member, default_policy).effective(
                    model, pool_flags
                )
                if denied := denied_feature(data, flags):
                    errors.append((403, denied))
                elif member not in cfg.accounts and (
                    unsupported := capabilities[member]
                    .get(model, Capabilities())
                    .unsupported(data, policy and policy.budget)
                ):
                    errors.append((400, unsupported))
                else:
                    allowed.append(member)
            if not allowed:
                return failure(*errors[0])
            if allowed[0] in cfg.accounts:
                pin = allowed[0] if len(allowed) == 1 else frozenset(allowed)
                source_name = "codex"
            else:
                ready = [
                    n
                    for n in allowed
                    if admission.providers[n] < cfg.providers[n].concurrency
                ]
                if not ready:
                    return failure(429, "provider_busy")
                index = cursors.get(route, 0)
                source_name = ready[index % len(ready)]
                cursors[route] = index + 1
            meter = request.scope.get("token_meter")

            async def admit():
                if meter:
                    error = await asyncio.to_thread(meter.begin)
                    if error:
                        return failure(
                            {"invalid_api_key": 401, "workspace_changed": 409}.get(
                                error, 429
                            ),
                            error,
                        )
                    stack.push_async_callback(meter.close)
                return None

            if source_name == "codex":
                try:
                    thread, turn = codex_chat.translate(data, model)
                except (TypeError, ValueError, RecursionError):
                    return failure(400, "unsupported_codex_request")
                if rejection := await admit():
                    return rejection
                usage = meter.stats if meter else {}
                meta = codex_chat.metadata(model)
                searches = set()
                source = codex_chat.generate(
                    pool, pin, thread, turn, usage, searches, meter
                )
                await stack.enter_async_context(aclosing(source))
                try:
                    first = await anext(source)
                    if meter:
                        meter.sent = True
                    if data.get("stream"):
                        include = data.get("stream_options") == {"include_usage": True}
                        return Stream(
                            codex_chat.stream(
                                first, source, meta, usage, include, searches
                            ),
                            stack.pop_all(),
                        )
                    text = first + "".join([part async for part in source])
                    result = {
                        **meta,
                        "object": "chat.completion",
                        "web_search_calls": len(searches),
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
                except ModelMissing:
                    return failure(503, "codex_model_not_listed")
                except codex_chat.Unavailable:
                    return failure(503, "codex_unavailable")
                except TimeoutError:
                    return failure(504, "provider_timeout")
                except codex_chat.ERRORS:
                    return failure(502, "codex_turn_failed")
            url, headers, tls, token_field = bindings[source_name]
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
            support = capabilities[source_name].get(model, Capabilities())
            responses = support.protocol == "responses"
            include_usage = data.get("stream_options") == {"include_usage": True}
            if responses:
                url = cfg.providers[source_name].base_url.rstrip("/") + "/responses"
                try:
                    data = grok_responses.translate(data, token_field)
                except (TypeError, KeyError, AttributeError, ValueError):
                    return failure(400, "unsupported_grok_request")
            admission.reserve(stack, admission.providers, source_name)
            if rejection := await admit():
                return rejection
            hide_usage = False
            if not responses and meter and data.get("stream") and policy.budget:
                hide_usage = data.get("stream_options") != {"include_usage": True}
                data["stream_options"] = {"include_usage": True}
            try:
                # Per-call client prevents cookie and connection state crossing projects.
                client = await stack.enter_async_context(
                    httpx.AsyncClient(
                        transport=provider_transport(
                            cfg.providers[source_name], tls, transport
                        ),
                        verify=tls,
                        trust_env=False,
                        follow_redirects=False,
                        timeout=httpx.Timeout(90, connect=5),
                    )
                )
                async with asyncio.timeout(120):
                    upstream = await stack.enter_async_context(
                        client.stream(
                            "POST",
                            url,
                            json=data,
                            headers=await resolve_headers(headers),
                        )
                    )
                    if meter and upstream.status_code in (200, 429):
                        meter.connection = source_name
                        meter.report = header_quota(upstream.headers, model)
                    if upstream.status_code != 200:
                        if upstream.status_code in (400, 422, 429):
                            return failure(
                                upstream.status_code, "provider_rejected_request"
                            )
                        return failure(502, "provider_unavailable")
                    if meter:
                        meter.sent = True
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
                    if responses and mime == "text/event-stream":
                        if data.get("stream"):
                            return Stream(
                                grok_responses.stream(
                                    upstream, model, meter, include_usage
                                ),
                                stack.pop_all(),
                            )
                        result = await grok_responses.collect(upstream, model, meter)
                        return JSONResponse(
                            result, headers={"Cache-Control": "no-store"}
                        )
                    if data.get("stream"):
                        if mime != "text/event-stream":
                            return failure(502, "invalid_provider_stream")
                        return Stream(
                            events(upstream, model, meter, hide_usage), stack.pop_all()
                        )
                    if mime != "application/json":
                        return failure(502, "invalid_provider_response")
                    raw = b"".join([part async for part in bounded(upstream)])
                    result = (
                        grok_responses.result(json.loads(raw), model)
                        if responses
                        else public_result(json.loads(raw), model)
                    )
                    if meter and isinstance(result.get("usage"), dict):
                        meter.stats.update(result["usage"])
                    return JSONResponse(
                        result,
                        headers={"Cache-Control": "no-store"},
                    )
            except (httpx.TimeoutException, TimeoutError):
                return failure(504, "provider_timeout")
            except (httpx.HTTPError, ValueError, RecursionError, OverflowError):
                return failure(502, "invalid_provider_response")

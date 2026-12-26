"""Authenticated, single-provider Realtime WebSocket sessions."""

import asyncio
import json
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urljoin
from uuid import uuid4

import httpx
from costs import budgets, ledger
from costs.models import CostCall
from costs.pricing import ZERO, Receipt
from costs.settlement import BudgetSettlement, pending
from fastapi import WebSocket, WebSocketDisconnect
from observability.usage import valid_count
from protocols.chat_protocol import direct_target
from protocols.contracts import unique_object
from providers.endpoints import pinned_address
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel.ext.asyncio.session import AsyncSession
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from catalog import Headers, resolve_headers

if TYPE_CHECKING:
    from collections.abc import Mapping
    from ssl import SSLContext
    from typing import TypedDict

    from config.settings import Project, Provider, Settings
    from costs.pricing import Pricing
    from fastapi import FastAPI
    from identity.token_policy import Meter
    from model_registry.resolve import Binding
    from providers.base import Definition
    from websockets.asyncio.client import ClientConnection

    class SocketOptions(TypedDict, total=False):
        ssl: SSLContext
        server_hostname: str


SESSION_UPDATE = "session.update"

LIMIT = 1024 * 1024
EVENTS = {
    SESSION_UPDATE,
    "input_audio_buffer.append",
    "input_audio_buffer.commit",
    "input_audio_buffer.clear",
    "conversation.item.create",
    "conversation.item.delete",
    "conversation.item.truncate",
    "conversation.item.retrieve",
    "response.create",
    "response.cancel",
    "output_audio_buffer.clear",
}


class DirectSocket(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        # Never replay credentials or reuse the pinned IP for another target.
        return exc


async def upstream(
    provider: "Provider",
    service: "Definition",
    model: str,
    binding: "tuple[str, Headers, SSLContext, str]",
) -> DirectSocket:
    base = provider.base_url.rstrip("/")
    path = service.realtime_path
    if service.id == "custom" or service.id.startswith("custom-"):
        path = "/realtime"
    if not path or provider.oauth not in (None, "openrouter"):
        raise ValueError
    if service.id == "openrouter":
        if not provider.openrouter_api:
            raise ValueError
        target = urljoin(base, path)
    else:
        target = base + path
    url, address = await pinned_address(base)
    headers = await resolve_headers(binding[1])
    secure = url.scheme == "https"
    options: SocketOptions = (
        {"ssl": binding[2], "server_hostname": url.host} if secure else {}
    )
    uri = ("wss" if secure else "ws") + target[target.index(":") :]
    if service.id != "vllm":
        uri += "?" + urlencode({"model": model})
    return DirectSocket(
        uri,
        host=address,
        proxy=None,
        additional_headers=headers,
        open_timeout=8,
        close_timeout=2,
        max_size=LIMIT,
        compression=None,
        **options,
    )


def event(raw: object) -> dict[str, Any]:
    if not isinstance(raw, str) or len(raw.encode()) > LIMIT:
        raise ValueError
    data = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise TypeError
    return data


def _session_settings(config: object, model: str, limit: int, service: str) -> None:
    if not isinstance(config, dict) or config.get("model", model) != model:
        raise ValueError
    if config.get("prompt") or config.get("input_audio_transcription"):
        raise ValueError
    audio = config.get("audio", {})
    if (
        not isinstance(audio, dict)
        or not isinstance(audio.get("input", {}), dict)
        or audio.get("input", {}).get("transcription")
    ):
        raise ValueError
    tools = config.get("tools", [])
    if not isinstance(tools, list) or any(
        not isinstance(t, dict) or t.get("type") != "function" for t in tools
    ):
        raise ValueError
    if service != "xai":
        cap = config.setdefault("max_output_tokens", limit)
        if type(cap) is not int or not 0 < cap <= limit:
            raise ValueError


def _configure(data: dict[str, Any], model: str, limit: int, service: str) -> None:
    kind = data["type"]
    if service == "vllm":
        if kind != SESSION_UPDATE or set(data) - {"type", "model", "event_id"}:
            raise ValueError
        data["model"] = model
    elif service == "mistral":
        if kind != SESSION_UPDATE or set(data) - {
            "type",
            "audio_format",
            "target_streaming_delay_ms",
            "event_id",
        }:
            raise ValueError
    else:
        key = kind.split(".")[0]
        _session_settings(data.setdefault(key, {}), model, limit, service)


def client_event(raw: object, model: str, limit: int, service: str) -> str:
    data = event(raw)
    kind = data["type"]
    if kind not in EVENTS or data.get("model", model) != model:
        raise ValueError
    if kind in (SESSION_UPDATE, "response.create"):
        _configure(data, model, limit, service)
    return json.dumps(data, allow_nan=False)


class SessionUsage:
    """Realtime counters are per response. Sum them before settling the session."""

    def __init__(self, price: "Pricing") -> None:
        self.price = price
        self.tokens: dict[str, int] = {}
        self.partial = False

    def observe(self, response: object) -> None:
        if not isinstance(response, dict) or not isinstance(
            response.get("usage"), dict
        ):
            self.partial = True
            return
        usage = response["usage"].copy()
        for side in ("input", "output"):
            detail = usage.get(side + "_token_details")
            if isinstance(detail, dict):
                usage[side + "_tokens_details"] = detail
                if side == "input" and valid_count(detail.get("cached_tokens")):
                    usage["prompt_tokens_details"] = detail
        turn = replace(self.price, counts={}, reported=None)
        turn.capture({"usage": usage})
        if turn.reported is not None:
            self.price.reported = (self.price.reported or ZERO) + turn.reported
            self.price.basis = turn.basis
        for key, value in turn.units(usage).items():
            self.price.counts[key] = self.price.counts.get(key, 0) + value
        total = usage.get("total_tokens")
        if valid_count(total):
            self.tokens["total_tokens"] = self.tokens.get("total_tokens", 0) + total


async def _inbound(
    ws: WebSocket, remote: "ClientConnection", model: str, limit: int, service: str
) -> None:
    while True:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return
        await remote.send(client_event(msg.get("text"), model, limit, service))


async def _outbound(
    ws: WebSocket, remote: "ClientConnection", usage: SessionUsage
) -> None:
    async for raw in remote:
        if not isinstance(raw, str):
            raise TypeError
        data = event(raw)
        if data["type"] == "error":
            await ws.send_json(
                {
                    "type": "error",
                    "error": {
                        "type": "provider_error",
                        "message": "Provider rejected the realtime event.",
                    },
                }
            )
            continue
        if data["type"] in {"session.created", "session.updated"}:
            session = data.get("session")
            if isinstance(session, dict) and "client_secret" in session:
                del session["client_secret"]
                raw = json.dumps(data)
        if data["type"] == "response.done":
            usage.observe(data.get("response"))
        await ws.send_text(raw)


async def _guard(ws: WebSocket) -> None:
    while True:
        await asyncio.sleep(5)
        if not await ws.scope["router_valid"]():
            raise ValueError


async def relay(
    ws: WebSocket,
    remote: "ClientConnection",
    model: str,
    limit: int,
    service: str,
    usage: SessionUsage,
) -> None:
    tasks = [
        asyncio.create_task(_inbound(ws, remote, model, limit, service)),
        asyncio.create_task(_outbound(ws, remote, usage)),
        asyncio.create_task(_guard(ws)),
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def reserve(
    meter: "Meter", name: str, model: str, binding: "Binding | None"
) -> tuple[str, SessionUsage]:
    now = time.time()
    price = ledger.calculator(binding, model, {}, "realtime", {}, "realtime", now)
    call = CostCall(
        owner=meter.owner,
        trace_id=uuid4().hex,
        ordinal=0,
        role="answer",
        created=now,
        token_id=meter.identifier,
        provider=binding.provider if binding else None,
        connection=name,
        connection_id=binding.connection_id if binding else None,
        channel=price.channel,
        model=model,
        operation="realtime",
        source="socket",
        details={},
    )
    async with AsyncSession(meter.engine) as session, session.begin():
        _, error = await meter.authorized(session)
        if error or await budgets.hold(
            session, meter, call, ZERO if price.channel == "local" else None
        ):
            raise ValueError
        return call.id, SessionUsage(price)


async def settle(
    meter: "Meter", key: str, usage: SessionUsage, connected: bool, success: bool
) -> None:
    async with AsyncSession(meter.engine) as session, session.begin():
        if item := await pending(session, key):
            bill = (
                usage.price.receipt({}, interrupted=not success or usage.partial)
                if connected
                else Receipt("free", ZERO, {"basis": "Connection failed"})
            )
            await BudgetSettlement(item, session, meter.identity).apply(
                bill, usage.tokens, success
            )


@dataclass(frozen=True, slots=True, repr=False)
class _Target:
    name: str
    model: str
    project: "Project"
    binding: "Binding | None"


@dataclass(frozen=True, slots=True, repr=False)
class _Realtime:
    cfg: "Settings"
    bindings: "Mapping[str, tuple[str, Headers, SSLContext, str]]"
    services: "dict[str, Definition]"
    disabled: dict[str, list[str]]
    registered: "dict[str, Binding]"

    def _target(self, ws: WebSocket) -> _Target | None:
        scope = ws.scope
        if (
            "token_meter" not in scope
            or set(ws.query_params) != {"model"}
            or len(ws.query_params.getlist("model")) != 1
        ):
            return None
        policy = scope["token_policy"]
        project_name = scope["router_project"]
        project = policy.narrow(self.cfg.projects[project_name], self.cfg.accounts)
        target = {"model": ws.query_params["model"]}
        try:
            name = direct_target(target, ws.headers)
        except ValueError:
            return None
        model = target["model"]
        binding = self.registered.get(name)
        contract = binding.resolve(model) if binding else None
        if (
            policy.aliases is not None
            or policy.budget
            or policy.rpm
            or name not in project.providers
            or name not in self.cfg.providers
            or model in self.disabled.get(name, ())
            or (policy.models is not None and model not in policy.models)
            or (
                contract
                and (
                    not contract.implemented
                    or contract.operation not in ("realtime", "transcription")
                )
            )
        ):
            return None
        return _Target(name, model, project, binding)

    async def _session(self, ws: WebSocket, target: _Target) -> None:
        scope = ws.scope
        name, model, project = target.name, target.model, target.project
        service = self.services[name]
        meter = scope["token_meter"]
        socket = await upstream(
            self.cfg.providers[name], service, model, self.bindings[name]
        )
        key, usage = await reserve(meter, name, model, target.binding)
        connected = success = False
        try:
            async with socket as remote:
                connected = True
                if not await scope["router_valid"]():
                    raise ValueError
                if service.id == "vllm":
                    await remote.send(
                        json.dumps({"type": SESSION_UPDATE, "model": model})
                    )
                await ws.accept()
                async with asyncio.timeout(3600):
                    await relay(
                        ws, remote, model, project.max_tokens, service.id, usage
                    )
                success = True
        finally:
            await settle(meter, key, usage, connected, success)

    async def realtime(self, ws: WebSocket) -> None:
        target = self._target(ws)
        if target is None:
            return await ws.close(1008)
        capacity = ws.scope["admission"]
        name = target.name
        provider = self.cfg.providers[name]
        async with AsyncExitStack() as stack:
            if (
                capacity.websockets.locked()
                or capacity.providers[name] >= provider.concurrency
                or capacity.reserve_project(
                    stack,
                    ws.scope["router_project"],
                    target.project,
                    time.monotonic(),
                    preview=False,
                    nested=False,
                )
            ):
                return await ws.close(1013)
            await stack.enter_async_context(capacity.websockets)
            capacity.reserve(stack, capacity.providers, name)
            try:
                await self._session(ws, target)
                code = 1000
            except (ValueError, TypeError, RecursionError):
                code = 1008
            except (
                OSError,
                httpx.HTTPError,
                WebSocketException,
                SQLAlchemyError,
                WebSocketDisconnect,
            ):
                code = 1011
            if ws.client_state.name != "DISCONNECTED":
                await ws.close(code)


def install(
    api: "FastAPI",
    cfg: "Settings",
    bindings: "Mapping[str, tuple[str, Headers, SSLContext, str]]",
    services: "dict[str, Definition]",
    disabled: dict[str, list[str]],
    registered: "dict[str, Binding]",
) -> None:
    handler = _Realtime(cfg, bindings, services, disabled, registered)
    api.websocket("/v1/realtime")(handler.realtime)

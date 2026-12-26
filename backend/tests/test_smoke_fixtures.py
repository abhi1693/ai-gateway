"""Failure signals for the offline container checks run before publication."""

import asyncio
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "ci"


@pytest.fixture
def http_smoke(monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    return runpy.run_path(str(SCRIPTS / "http-smoke.py"))


def disconnected(request):
    raise httpx.ConnectError("router offline", request=request)


def client(handler):
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://router.test"
    )


async def test_http_startup_requires_a_live_router(http_smoke):
    async with client(disconnected) as pending:
        with pytest.raises(AssertionError, match="Router did not start"):
            await http_smoke["ready"](SimpleNamespace(returncode=None), pending)
        with pytest.raises(AssertionError):
            await http_smoke["ready"](SimpleNamespace(returncode=1), pending)


async def test_drain_requires_withdrawal_or_disconnect(http_smoke):
    async with client(lambda _: httpx.Response(200)) as healthy:
        with pytest.raises(AssertionError, match="Readiness never withdrawn"):
            await http_smoke["wait_for_drain"](healthy)
    async with client(disconnected) as stopped:
        await http_smoke["wait_for_drain"](stopped)
    responses = iter([200, 503])
    async with client(lambda _: httpx.Response(next(responses))) as draining:
        await http_smoke["wait_for_drain"](draining)
    assert next(responses, None) is None


async def test_websocket_startup_stops_retrying_unavailable_accounts(monkeypatch):
    connect = Mock(side_effect=ConnectionRefusedError())
    monkeypatch.setattr("websockets.asyncio.client.connect", connect)
    ws = runpy.run_path(str(SCRIPTS / "router-smoke.py"))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    with pytest.raises(RuntimeError, match="Router failed to accept account"):
        await ws["check"](SimpleNamespace(returncode=None))
    assert connect.call_count > 1

"""Command-line catalog checks and operation-specific visibility."""

import asyncio
import json
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from config.settings import OPENAI_BASE, Provider
from inference.pool import Account
from model_registry.resolve import Binding, Contract
from model_registry.schema import offering_id
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db

import catalog


@pytest.mark.parametrize("key", ["", "invalid value", "value\n", "é"])
def test_connection_rejects_invalid_header_values(key):
    provider = Provider(base_url=OPENAI_BASE)
    with pytest.raises(ValueError, match="Invalid provider secret"):
        catalog.connection(provider, key)


async def test_unexpected_codex_page_is_not_a_valid_empty_catalog():
    account = SimpleNamespace(rpc=AsyncMock(return_value={"data": {}}))
    with pytest.raises(TypeError):
        await catalog.codex_models(account)


async def test_stale_cache_reports_background_crashes_and_allows_another_refresh():
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    event = loop.create_future()
    cache = catalog.Cache()
    lookup = AsyncMock(
        side_effect=[{"m": "listed"}, RuntimeError("lookup failed"), {"n": "listed"}]
    )
    assert await cache.get(lookup) == {"m"}
    cache.until = loop.time() - 1
    loop.set_exception_handler(lambda _, context: event.set_result(context))
    try:
        assert await cache.get(lookup, model="m") == {"m"}
        error = await asyncio.wait_for(event, timeout=3)
    finally:
        loop.set_exception_handler(previous)
    assert str(error["exception"]) == "lookup failed"
    assert "catalog refresh failed" in error["message"]
    assert await cache.get(lookup) == {"n"}


def operation_catalog(provider, binding, handler):
    return catalog.OperationCatalog(
        provider,
        httpx.MockTransport(handler),
        catalog.connection(provider),
        {},
        binding,
        5,
    )


async def test_reviewed_embedding_is_excluded_from_chat_even_without_provider_hint():
    def models(req):
        return httpx.Response(200, json={"data": [{"id": "chat"}, {"id": "vectors"}]})

    key = offering_id("openai", False, "vectors")
    contract = Contract("revision", "openai", "model", key, "embedding", True)
    binding = Binding("id", "openai", False, {key: contract})
    provider = Provider(provider_id="openai", base_url=OPENAI_BASE)
    service = operation_catalog(provider, binding, models)
    assert await service.get() == {"chat"}
    assert await service.get(purpose="embedding") == {"vectors"}


async def test_local_reranking_endpoint_does_not_offer_an_implicit_chat_route():
    def endpoint(req):
        if req.url.path == "/openapi.json":
            return httpx.Response(200, json={"paths": {"/v1/rerank": {"post": {}}}})
        assert req.url.path == "/v1/models"
        return httpx.Response(200, json={"data": [{"id": "ranker"}]})

    provider = Provider(
        provider_id="vllm", base_url="http://vllm:8000/v1", allow_private_http=True
    )
    service = operation_catalog(provider, None, endpoint)
    assert await service.get(purpose="rerank") == {"ranker"}
    assert await service.get() == set()


def test_module_rejects_unregistered_workspace(monkeypatch, storage, capsys):
    monkeypatch.setattr(db, "engine", lambda: storage)
    monkeypatch.setattr(sys, "argv", ["catalog", "--workspace", "missing", "--check"])
    with pytest.raises(SystemExit) as failure:
        runpy.run_module("catalog", run_name="__main__")
    assert failure.value.code == 2
    assert "Unknown workspace" in capsys.readouterr().err


async def test_catalog_check_requires_a_worker_and_a_visible_model(
    storage, monkeypatch, tmp_path, capsys
):
    async with AsyncSession(storage) as session, session.begin():
        workspace = await session.get(db.Workspace, "local")
        workspace.identity = "owner"
        workspace.registered_at = 1
    monkeypatch.setattr(db, "engine", lambda: storage)
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(catalog, "WORKERS", registry)
    monkeypatch.setattr(sys, "argv", ["catalog", "--workspace", "local", "--check"])
    assert await catalog.main() == 1
    assert json.loads(capsys.readouterr().out) == [
        {"source": "codex/one", "error": "worker unavailable"}
    ]
    registry.write_text(json.dumps({"local": {"one": "ws://127.0.0.1:12345"}}))
    reply = AsyncMock(return_value={"data": [{"id": "test", "isDefault": True}]})
    monkeypatch.setattr(Account, "rpc", reply)
    assert await catalog.main() == 0
    (result,) = json.loads(capsys.readouterr().out)
    assert result["models"] == {"test": "default"}
    assert result["defaults"] == ["test"]
    reply.return_value = {"data": [{"id": "test", "hidden": True}]}
    assert await catalog.main() == 1


def test_incompatible_reviewed_offering_is_absent_from_models_and_defaults():
    key = offering_id("openai", True, "test")
    contract = Contract("revision", "openai", "model", key, "embedding", False)
    binding = Binding("id", "openai", True, {key: contract})
    result = catalog._describe(
        "codex/one", {"test": "default", "m": "listed"}, binding, []
    )
    assert result["models"] == {"m": "listed"}
    assert result["defaults"] == []

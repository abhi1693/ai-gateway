import asyncio
import time
from unittest.mock import AsyncMock

import httpx
import pytest
from config.settings import OPENROUTER_BASE, Provider, Settings
from inference.pool import Account, Limits, ModelMissing, Pool

import catalog


async def test_http_pages_use_only_configured_origin_and_key(tmp_path):
    provider = Provider(base_url="https://example.org/v1/")
    calls = []

    def handler(request):
        calls.append(str(request.url))
        assert request.headers["authorization"] == "Bearer provider-key"
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "one"}],
                    "has_more": True,
                    "next": "https://evil.invalid/",
                },
            )
        return httpx.Response(200, json={"data": [{"id": "two"}]})

    assert await catalog.http_models(
        provider,
        httpx.MockTransport(handler),
        catalog.connection(provider, "provider-key"),
    ) == {
        "one": "listed",
        "two": "listed",
    }
    assert calls == [
        "https://example.org/v1/models",
        "https://example.org/v1/models?after=one",
    ]


async def test_no_redirects_or_error_body(monkeypatch):
    cfg = Settings(
        providers={"local": {"base_url": "https://example.org/v1"}},
        projects={"app": {"providers": ["local"]}},
    )
    handler = AsyncMock(
        return_value=httpx.Response(
            307, headers={"Location": "https://evil.invalid"}, text="sensitive"
        )
    )
    real = catalog.http_models
    monkeypatch.setattr(
        catalog, "http_models", lambda p: real(p, httpx.MockTransport(handler))
    )
    assert await catalog.inventory(cfg) == [
        {"source": "provider/local", "error": "catalog unavailable"}
    ]
    handler.assert_awaited_once()


async def test_codex_cursor_and_invalid_loop():
    a = Account("a", "ws://test")
    a.rpc = AsyncMock(
        side_effect=[
            {"data": [{"model": "one", "isDefault": True}], "nextCursor": "c"},
            {"data": [{"model": "two", "hidden": True}]},
        ]
    )
    assert await catalog.codex_models(a) == {"one": "default", "two": "hidden"}
    a.rpc.assert_awaited_with("model/list", {"includeHidden": True, "cursor": "c"})
    a.rpc = AsyncMock(return_value={"data": [], "nextCursor": "loop"})
    with pytest.raises(ValueError):
        await catalog.codex_models(a)


async def test_account_selection_and_pinning(ledger):
    a, b = [
        Account(n, "ws://test", limits=Limits(False), checked=time.monotonic())
        for n in ("a", "b")
    ]
    pool = Pool([a, b], ledger, True)
    a.rpc = AsyncMock(return_value={"data": [{"model": "one"}]})
    b.rpc = AsyncMock(return_value={"data": [{"model": "two"}]})
    assert await pool.acquire(None, "two") is b
    with pytest.raises(ModelMissing):
        await pool.acquire("a", "two")
    a.rpc.assert_awaited_once()
    a.cache.until = 0
    a.rpc = AsyncMock(side_effect=TimeoutError)
    assert await pool.acquire("a", "one") is None
    assert a.active == 0


async def test_inventory_lists_every_provider_and_account(monkeypatch):
    cfg = Settings(
        accounts={"primary": {}, "secondary": {}},
        providers={"local": {"base_url": "https://example.org/v1"}},
        projects={"app": {"providers": ["local", "codex"]}},
    )
    cfg.projects["app"].pin = "primary"
    monkeypatch.setattr(
        catalog, "http_models", AsyncMock(return_value={"llama3.2": "listed"})
    )
    monkeypatch.setattr(
        catalog, "codex_models", AsyncMock(return_value={"other": "default"})
    )
    results = await catalog.inventory(
        cfg, accounts=[Account("primary", "ws://one"), Account("secondary", "ws://two")]
    )
    assert [r["source"] for r in results] == [
        "provider/local",
        "codex/primary",
        "codex/secondary",
    ]
    assert results[1]["models"] == {"other": "default"}
    assert results[1]["defaults"] == ["other"]
    assert results[0]["defaults"] == []


async def test_visible_pool_refreshes_and_excludes_hidden(ledger):
    a, b = [Account(n, "ws://test") for n in ("a", "b")]
    pool = Pool([a, b], ledger, True)
    a.rpc = AsyncMock(
        side_effect=[
            {"data": [{"model": "one"}, {"model": "secret", "hidden": True}]},
            {"data": [{"model": "new"}]},
        ]
    )
    b.rpc = AsyncMock(return_value={"data": [{"model": "two"}, {"model": "one"}]})
    assert await pool.visible_models("a") == {"one"}
    b.rpc.assert_not_awaited()
    assert await pool.visible_models(None) == {"one", "two"}
    assert not await a.supports("secret")
    a.cache.until = 0
    assert await pool.visible_models("a") == {"new"}


async def test_default_is_independent_of_access():
    from types import SimpleNamespace

    account = Account("personal", "ws://test")
    account.rpc = AsyncMock(
        return_value={
            "data": [{"id": "preferred", "isDefault": True}, {"id": "standard"}]
        }
    )
    cfg = Settings(
        accounts={"personal": {}}, projects={"app": {"providers": ["codex"]}}
    )
    row = SimpleNamespace(disabled={"personal": ["preferred"]})
    (result,) = await catalog.inventory(cfg, row, [account])
    assert result["defaults"] == ["preferred"]
    assert result["models"] == {"preferred": "disabled", "standard": "listed"}


async def test_gemini_catalog_denial_is_actionable_and_redacted(monkeypatch):
    cfg = Settings(
        providers={
            "google": {
                "base_url": "https://generativelanguage.googleapis.com/v1beta/openai"
            }
        },
        projects={"app": {"providers": ["google"]}},
    )

    def denied(request):
        return httpx.Response(
            403,
            json={
                "error": {
                    "message": "sensitive",
                    "details": [
                        {
                            "reason": "API_KEY_SERVICE_BLOCKED",
                            "metadata": {"consumer": "private-project"},
                        }
                    ],
                }
            },
        )

    real = catalog.http_models
    monkeypatch.setattr(
        catalog, "http_models", lambda p: real(p, httpx.MockTransport(denied))
    )
    (result,) = await catalog.inventory(cfg)
    assert "API_KEY_SERVICE_BLOCKED" in result["error"]
    assert "sensitive" not in result["error"]
    assert "private-project" not in result["error"]


@pytest.mark.parametrize("video_status", [200, 503])
async def test_openrouter_media_catalogs_preserve_chat_models(video_status):
    provider = Provider(
        base_url=OPENROUTER_BASE, provider_id="openrouter", video_generation=True
    )
    video = {"input_modalities": ["text"], "output_modalities": ["video"]}
    calls = []

    def handler(request):
        url = str(request.url)
        calls.append(url)
        if url == OPENROUTER_BASE + "/models/user":
            return httpx.Response(200, json={"data": [{"id": "vendor/chat"}]})
        if url == OPENROUTER_BASE + "/embeddings/models":
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "vendor/vector", "pricing": {"prompt": "0.000001"}}]
                },
            )
        if url == OPENROUTER_BASE + "/audio/speech/models":
            return httpx.Response(200, json={"data": [{"id": "vendor/voice"}]})
        if url == OPENROUTER_BASE + "/images/models":
            return httpx.Response(200, json={"data": None})
        assert url == OPENROUTER_BASE + "/videos/models"
        rows = [dict(video, id=name) for name in ("vendor/chat", "vendor/clip")]
        return httpx.Response(video_status, json={"data": rows})

    caps, facts = {}, {}
    models = await catalog.http_models(
        provider,
        httpx.MockTransport(handler),
        catalog.connection(provider, "synthetic"),
        caps,
        facts,
    )
    assert len(calls) == 5
    assert facts["vendor/voice"]["output_audio"]
    assert models["vendor/vector"] == "listed"
    assert facts["vendor/vector"]["input_usd"] == 1
    assert models["vendor/chat"] == "listed"
    assert not caps["vendor/chat"].video_only
    if video_status == 200:
        assert models["vendor/clip"] == "listed"
        assert caps["vendor/clip"].video_only
        assert facts["vendor/clip"]["output_video"]
    else:
        assert "vendor/clip" not in models


async def test_inventory_keeps_embedding_facts_and_uses_last_row_as_cursor():
    provider = Provider(base_url="https://example.org/v1")

    def handler(request):
        if request.url.params:
            assert request.url.params["after"] == "vector"
            return httpx.Response(200, json={"data": [{"id": "second"}]})
        rows = [{"id": "first"}, {"id": "vector", "type": "embedding"}]
        return httpx.Response(200, json={"data": rows, "has_more": True})

    facts = {}
    models = await catalog.http_models(
        provider, httpx.MockTransport(handler), facts=facts
    )
    assert set(models) == set(facts) == {"first", "second", "vector"}


@pytest.mark.parametrize("wrapper", [None, "models", "data"])
async def test_xai_catalog_filters_backends_and_records_response_efforts(wrapper):
    from providers import GROK_PROXY

    provider = Provider(base_url=GROK_PROXY, oauth="xai")
    rows = [
        {"model": "chat", "backend": "language"},
        {"id": "vector", "api_backend": "embedding"},
        {
            "id": "reasoner",
            "apiBackend": "Responses",
            "supportedReasoningEfforts": ["high"],
        },
    ]
    payload = {wrapper: rows} if wrapper else rows
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    caps, facts = {}, {}
    models = await catalog.http_models(
        provider, transport, capabilities=caps, facts=facts
    )
    assert set(models) == {"chat", "reasoner"}
    assert caps["reasoner"].protocol == "responses"
    assert caps["reasoner"].efforts == ("high",)
    assert facts["reasoner"]["reasoning_efforts"] == ["high"]


async def test_disabled_model_stays_hidden_in_inventory_snapshot():
    import json
    from types import SimpleNamespace

    from catalog_sync.insights import inventory_payload

    account = Account("personal", "ws://test")
    account.rpc = AsyncMock(
        return_value={"data": [{"id": "secret", "hidden": True, "isDefault": True}]}
    )
    cfg = Settings(
        accounts={"personal": {}}, projects={"app": {"providers": ["codex"]}}
    )
    row = SimpleNamespace(disabled={"personal": ["secret"]})
    facts = {}
    items = await catalog.inventory(cfg, row, [account], facts=facts)
    assert items[0]["models"] == {"secret": "hidden"}
    snapshot = json.loads(inventory_payload(items, facts))["personal"]
    assert snapshot == {"models": {}, "facts": {}, "defaults": []}


async def test_inventory_scopes_credentials_and_missing_workers(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    cfg = Settings(
        accounts={"present": {}, "offline": {}, "excluded": {}},
        providers={
            name: {"base_url": "https://example.org/v1"} for name in ("first", "second")
        },
        projects={"app": {"providers": ["codex", "first", "second"]}},
    )
    row = SimpleNamespace(disabled={"first": ["default"]})
    credentials = Mock(return_value=None)
    original = {"default": "default", "hidden": "hidden"}
    lookup = AsyncMock(return_value=original)
    monkeypatch.setattr(catalog, "credential", credentials)
    monkeypatch.setattr(catalog, "http_models", lookup)
    account = Account("present", "ws://unused")
    account.rpc = AsyncMock()
    results = await catalog.inventory(cfg, row, [account], names={"first", "offline"})
    credentials.assert_called_once_with(None, row, "first")
    lookup.assert_awaited_once()
    account.rpc.assert_not_awaited()
    assert original["default"] == "default"
    assert results == [
        {
            "source": "provider/first",
            "models": {"default": "disabled", "hidden": "hidden"},
            "defaults": ["default"],
        },
        {"source": "codex/offline", "error": "worker unavailable"},
    ]


async def test_direct_catalog_refresh_coalesces_and_replaces_removed_models():
    cache = catalog.Cache()
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def fetch():
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"old": "listed", "secret": "hidden"}
        started.set()
        await release.wait()
        return {"new": "listed", "old": "hidden"}

    assert await cache.get(fetch, model="old") == {"old"}
    cache.until = asyncio.get_running_loop().time() - 1
    async with asyncio.timeout(3):
        assert await cache.get(fetch, model="old") == {"old"}
        await started.wait()
        assert (
            await asyncio.gather(*(cache.get(fetch, model="old") for _ in range(8)))
            == [{"old"}] * 8
        )
        strict = [
            asyncio.create_task(cache.get(fetch, model=m))
            for m in (None, "new", "secret")
        ]
        await asyncio.sleep(0)
        assert all(not task.done() for task in strict)
        release.set()
        assert await asyncio.gather(*strict) == [{"new"}] * 3
    assert await cache.get(fetch, model="old") == {"new"}
    assert calls == 2


async def test_direct_catalog_refresh_failure_and_hard_expiry():
    cache = catalog.Cache()
    cache.models = {"m"}
    cache.until = asyncio.get_running_loop().time() - 1
    fetch = AsyncMock(side_effect=TimeoutError)
    assert await cache.get(fetch, model="m") == {"m"}
    await cache.pending
    assert await cache.get(fetch, model="m") is None
    fetch.assert_awaited_once()
    cache.models = {"m"}
    cache.until = asyncio.get_running_loop().time() - cache.GRACE_SECONDS
    assert await cache.get(fetch, model="m") is None
    assert fetch.await_count == 2


async def test_direct_codex_discovery_and_reservation_share_refresh():
    a = Account("a", "ws://test")
    a.cache.models = {"m"}
    a.cache.until = asyncio.get_running_loop().time() - 1
    release = asyncio.Event()

    async def refresh():
        await release.wait()
        return {}

    a.load_catalog = refresh
    pool = Pool([a], None, False)
    async with asyncio.timeout(3):
        assert await pool.visible_models("a", model="m") == {"m"}
        assert await pool.acquire_direct("a", "m") is a
        release.set()
        await a.cache.pending
    with pytest.raises(ModelMissing):
        await pool.acquire_direct("a", "m")


async def test_direct_refresh_respects_workspace_disables_and_provider_removal(
    monkeypatch,
):
    from test_completions import AUTH, CHAT, SERVER, gateway

    cfg = Settings(
        providers={"server": {"base_url": "https://provider.example/v1"}},
        projects={"one": {"providers": ["server"]}},
    )
    disabled = {"server": set()}
    started, release = asyncio.Event(), asyncio.Event()
    posts = []
    listings = 0

    async def handler(req):
        nonlocal listings
        if req.method == "GET":
            listings += 1
            if listings == 1:
                return httpx.Response(200, json={"data": [{"id": "private-model"}]})
            started.set()
            await release.wait()
            return httpx.Response(200, json={"data": [{"id": "replacement"}]})
        posts.append(req.url.path)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "hi"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    cache = catalog.Cache()
    monkeypatch.setattr(catalog, "Cache", lambda minutes: cache)
    app = gateway(
        cfg,
        {AUTH["Authorization"]: "one"},
        disabled=disabled,
        transport=httpx.MockTransport(handler),
    )
    async with (
        asyncio.timeout(5),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://test",
            headers=AUTH,
        ) as client,
    ):
        assert (await client.get("/v1/models")).status_code == 200
        cache.until = asyncio.get_running_loop().time() - 1
        reply = await client.post(CHAT, json=SERVER)
        assert reply.status_code == 200, reply.text
        await started.wait()
        disabled["server"].add("private-model")
        assert (await client.post(CHAT, json=SERVER)).status_code == 404
        assert listings == 2
        disabled["server"].clear()
        release.set()
        assert (await client.get("/v1/models")).status_code == 200
        assert (await client.post(CHAT, json=SERVER)).status_code == 404
    assert len(posts) == 1


async def test_workspace_catalog_interval_and_throttled_misses():
    cache = catalog.Cache(120)
    fetch = AsyncMock(
        side_effect=[{"a": "listed"}, {"a": "listed", "b": "listed"}, TimeoutError]
    )
    now = asyncio.get_running_loop().time()
    assert await cache.get(fetch, model="a") == {"a"}
    assert cache.until >= now + 7200
    assert await cache.get(fetch, model="b") == {"a"}
    cache.miss_after = 0
    assert await cache.get(fetch, model="b") == {"a", "b"}
    assert await cache.get(fetch, model="missing") == {"a", "b"}
    assert fetch.await_count == 2
    cache.miss_after = 0
    assert await cache.get(fetch, model="missing") is None
    assert await cache.get(fetch, model="a") == {"a", "b"}
    assert fetch.await_count == 3


def test_subscription_catalog_interval_is_workspace_local():
    a, b = Account("a", "ws://test"), Account("b", "ws://test")
    first, second = Pool([a], None, False), Pool([b], None, False)
    first.configure_catalog(120)
    second.configure_catalog(15)
    original = a.cache
    first.configure_catalog(120)
    assert a.cache is original
    first.configure_catalog(10)
    assert a.cache is not original
    assert a.cache.minutes == 10
    assert b.cache.minutes == 15


async def test_speech_listing_without_capability_cache():
    provider = Provider(base_url=OPENROUTER_BASE, provider_id="openrouter")

    def handler(request):
        assert str(request.url) == OPENROUTER_BASE + "/audio/speech/models"
        return httpx.Response(200, json={"data": [{"id": "vendor/voice"}]})

    models = await catalog.http_models(
        provider, httpx.MockTransport(handler), purpose="speech"
    )
    assert models == {"vendor/voice": "listed"}

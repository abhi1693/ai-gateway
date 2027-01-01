"""Exercise the public index, provider revisions, and metered use end to end."""

import json
import time
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace

import httpx
import metadata_worker as worker
import pytest
from catalog_sync import insights
from catalog_sync.model_facts import SyncSettings
from costs import ledger
from costs.models import CostCall
from costs.rates import price_book
from model_registry import api as registry
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_alias_execution import TRACE
from test_cerebras import setup_route
from test_completions import CHAT, DATA
from test_model_registry import MODEL as REGISTERED
from test_model_registry import STANDARD, SUBSCRIPTION
from test_monitoring import observed
from test_workspace import IdP, app

ORIGIN = "https://models-api.wardnai.dev"
INDEX = "/v1/index.json"
SOURCE = "https://provider.example/models"
LABEL = "AI Model Catalog"
MODEL = "inkling-2-small"
CONFIG = SyncSettings(metadata_public_sync=True)


def listing(model=MODEL, **fields):
    return {
        "provider": "cerebras",
        "provider_name": "Cerebras",
        "upstream_id": model,
        "canonical_id": "lab/" + model,
        "name": "Inkling",
        "model_type": "chat",
        "access": "api",
        "status": "preview",
        "inputs": ["text", "image"],
        "outputs": ["text"],
        "context": 262144,
        "output_limit": 40960,
        "capabilities": {"tools": True, "reasoning": True, "streaming": False},
        "parameters": {"temperature": True, "top_k": False},
        "reasoning_efforts": ["low", "high"],
        "pricing_status": "complete",
        "has_rates": True,
        "prices": {"input": "0.19", "output": "1.50", "tiers": []},
        "source": SOURCE,
        "price_source": SOURCE,
        "replacements": [],
        **fields,
    }


class Publisher:
    """An isolated Wardn index and provider shard publisher."""

    def __init__(self, checked):
        self.calls = []
        self.etag = '"one"'
        self.index = {
            "schema_version": 1,
            "providers": {},
            "sources": [self.source(checked)],
        }
        self.files = {}

    @staticmethod
    def source(checked, url=SOURCE, stale=False):
        return {
            "name": "Source",
            "url": url,
            "checked_at": datetime.fromtimestamp(checked, UTC).isoformat(),
            "stale": stale,
        }

    def publish(self, provider, *models):
        path = f"/v1/shards/{provider}.json"
        identity = {"id": provider, "name": provider.title()}
        body = json.dumps(
            {"schema_version": 1, "provider": identity, "models": list(models)}
        ).encode()
        self.files[path] = body
        self.index["providers"][provider] = {
            **identity,
            "model_count": len(models),
            "types": ["chat"],
            "sha256": sha256(body).hexdigest(),
            "bytes": len(body),
            "path": path,
        }

    def send(self, request):
        assert not {"authorization", "cookie", "x-api-key"}.intersection(
            request.headers
        )
        assert request.method == "GET"
        assert str(request.url) == ORIGIN + request.url.path
        self.calls.append(request.url.path)
        if request.url.path == INDEX:
            if request.headers.get("If-None-Match") == self.etag:
                return httpx.Response(304)
            return httpx.Response(200, json=self.index, headers={"ETag": self.etag})
        return httpx.Response(200, content=self.files[request.url.path])

    async def sync(self, storage, settings=CONFIG):
        await worker.sync(storage, settings, httpx.MockTransport(self.send))


async def inspect_account(storage, model=MODEL, settings=CONFIG):
    async with AsyncSession(storage) as session:
        row = await session.get(db.Workspace, "local")
    (item,) = await insights.enrich(
        storage,
        row,
        [{"source": "provider/a", "models": {model: "listed"}}],
        {},
        settings,
    )
    return item["insights"][model]


async def account(storage, *models):
    await setup_route(storage)
    async with AsyncSession(storage) as session:
        row = await session.get(db.Workspace, "local")
    await insights.persist(
        storage,
        row,
        [
            {
                "source": "provider/a",
                "models": dict.fromkeys(models, "listed"),
                "defaults": [],
            }
        ],
        {"a": {model: {} for model in models}},
        int(time.time()),
    )


async def test_worker_supplies_exact_model_metadata_and_ledger_without_live_price_calls(
    storage, monkeypatch
):
    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "true")
    await account(storage, MODEL, "private/other")
    checked = int(time.time()) - 90
    server = Publisher(checked)
    server.publish("cerebras", listing())
    server.publish("foreign", listing(provider="foreign"))
    await server.sync(storage)
    assert server.calls == [INDEX, "/v1/shards/cerebras.json"]
    detail = await inspect_account(storage)
    assert detail["values"]["context"] == 262144
    assert detail["values"]["output_usd"] == 1.5
    assert detail["sources"]["input_usd"] == LABEL
    assert detail["times"][LABEL] == checked
    assert detail["catalog"]["parameters"] == ["temperature"]
    assert detail["catalog"]["capabilities"] == ["reasoning", "tools"]
    assert detail["catalog"]["status"] == "preview"
    assert detail["catalog"]["reasoning_efforts"] == ["low", "high"]
    assert (await inspect_account(storage, "private/other"))["public_prices"] is None
    assert (
        await inspect_account(
            storage, settings=SyncSettings(metadata_public_sync=False)
        )
    )["public_prices"] is None
    assert ledger.calculator(None, MODEL, detail, "chat", {}, None, checked + 90).quote(
        10_000, 2_000
    ) == Decimal("0.0049")

    def respond(request):
        if request.method == "GET" and request.url.host == "b.example":
            return httpx.Response(200, json={"data": []})
        assert request.url.host == "api.cerebras.ai"
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": MODEL}]})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 10_000,
                    "completion_tokens": 2_000,
                    "total_tokens": 12_000,
                },
            },
        )

    _, client = observed(storage, respond)
    with client:
        discovery = client.get("/v1/models/a/" + MODEL, headers=TRACE)
        assert discovery.status_code == 200, discovery.text
        assert discovery.json()["context_length"] == 262144
        assert discovery.json()["pricing"] == {
            "prompt": "0.00000019",
            "completion": "0.0000015",
        }
        reply = client.post(
            CHAT,
            headers=TRACE,
            json={**DATA, "model": "a/" + MODEL, "max_tokens": 2000},
        )
        assert reply.status_code == 200, reply.text
    async with AsyncSession(storage) as session:
        bill = (await session.exec(select(CostCall))).one()
        assert bill.state == "estimated"
        assert bill.usd == Decimal("0.0049")
        assert {line["source"] for line in bill.details["lines"]} == {LABEL}


async def test_checked_sources_not_poll_time_control_new_charges(storage, monkeypatch):
    now = int(time.time())
    await account(storage, MODEL)
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(worker, "time", clock)
    monkeypatch.setattr(insights, "time", clock)
    server = Publisher(now - 120)
    server.publish("cerebras", listing())
    await server.sync(storage)
    await server.sync(storage)
    assert len(server.calls) == 2
    now += CONFIG.metadata_catalog_seconds
    await server.sync(storage)
    assert server.calls[2:] == [INDEX]
    detail = await inspect_account(storage)
    assert (
        detail["public_prices"]["expires"]
        == now - 120 - CONFIG.metadata_catalog_seconds + CONFIG.metadata_price_seconds
    )
    assert not price_book(None, detail, detail["public_prices"]["expires"])
    server.index["sources"] = [server.source(now - 1)]
    server.etag = '"two"'
    now += CONFIG.metadata_catalog_seconds
    await server.sync(storage)
    assert server.calls[3:] == [INDEX]
    assert (await inspect_account(storage))["times"][
        LABEL
    ] == now - 1 - CONFIG.metadata_catalog_seconds
    server.publish("cerebras", listing(prices={"input": "0.25", "output": "2"}))
    server.etag = '"three"'
    now += CONFIG.metadata_catalog_seconds
    await server.sync(storage)
    assert server.calls[4:] == [INDEX, "/v1/shards/cerebras.json"]
    assert (await inspect_account(storage))["values"]["input_usd"] == 0.25


@pytest.mark.parametrize(
    "url",
    [
        "http://models.example",
        "https://key@models.example",
        "https://models.example/bad",
        "https://models.example?token=bad",
        "https://models.example/#data",
    ],
)
def test_model_catalog_origin_rejects_credentials_and_non_origins(url):
    with pytest.raises(ValueError):
        SyncSettings(model_catalog_url=url)


@pytest.mark.parametrize(
    "fault",
    [
        "index-version",
        "id",
        "path",
        "hash",
        "bytes",
        "count",
        "empty",
        "wrong-provider",
        "duplicate",
        "bad-version",
        "malformed",
        "outage",
    ],
)
async def test_corrupt_publication_never_replaces_the_prior_price(
    storage, monkeypatch, fault
):
    now = int(time.time())
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now))
    server = Publisher(now - 60)
    await account(storage, MODEL)
    server.publish("cerebras", listing())
    await server.sync(storage)
    now += CONFIG.metadata_catalog_seconds
    server.etag = '"next"'
    updated = listing(prices={"input": "9", "output": "12"})
    server.publish("cerebras", updated)
    entry = server.index["providers"]["cerebras"]
    if fault == "index-version":
        server.index["schema_version"] = 2
    elif fault == "id":
        entry["id"] = "openai"
    elif fault == "path":
        entry["path"] = "https://untrusted.example/file.json"
    elif fault == "hash":
        entry["sha256"] = "0" * 64
    elif fault == "bytes":
        entry["bytes"] += 1
    elif fault == "count":
        entry["model_count"] += 1
    elif fault == "wrong-provider":
        server.publish("cerebras", listing(provider="openai"))
    elif fault == "duplicate":
        server.publish("cerebras", updated, listing())
    elif fault == "bad-version":
        body = server.files[entry["path"]].replace(
            b'"schema_version": 1', b'"schema_version": 2'
        )
        entry["sha256"] = sha256(body).hexdigest()
        server.files[entry["path"]] = body
    elif fault == "empty":
        server.index["providers"].clear()
    elif fault == "malformed":
        server.files[entry["path"]] = b"{"
    elif fault == "outage":
        server.send = lambda req: httpx.Response(503)
    await server.sync(storage)
    detail = await inspect_account(storage)
    assert detail["values"]["input_usd"] == 0.19
    assert detail["times"][LABEL] == now - CONFIG.metadata_catalog_seconds - 60


async def test_registry_refreshes_public_details_without_changing_access_or_revision(
    storage, monkeypatch
):
    now = int(time.time())
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(worker, "time", clock)
    monkeypatch.setattr(registry, "time", clock)
    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "true")
    server = Publisher(now - 120)

    def publish(price):
        row = listing(
            REGISTERED,
            provider="openai",
            status="deprecated",
            retirement="2099-01-01",
            replacements=["new-model"],
            prices={
                "input": price,
                "output": "4",
                "cache_read": "0.3",
                "tiers": [
                    {
                        "above_tokens": 2000,
                        "input": "5",
                        "output": "7",
                        "cache_read": "0.5",
                    }
                ],
            },
        )
        server.publish("openai", row, listing("not-installed", provider="openai"))

    def fetch(client):
        response = client.get("/api/account/catalog")
        assert response.status_code == 200
        document = registry.ModelRegistry.model_validate(response.json())
        offers = {o.id: o for m in document.models for o in m.offerings}
        assert all(o.upstream_id != "not-installed" for o in offers.values())
        return document.revision, offers[STANDARD], offers[SUBSCRIPTION]

    idp = IdP()
    with app(storage, idp) as client:
        assert idp.login(client, "registry", register=True).status_code == 303
        revision, initial, subscription = fetch(client)
        publish("0.25")
        await server.sync(storage)
        current, offer, sub = fetch(client)
        assert offer.catalog.status == "deprecated"
        assert offer.catalog.checked == now - 120
        assert offer.catalog.replacements == ["new-model"]
        assert offer.public_prices.source == LABEL
        assert offer.public_prices.rates[0].usd == 0.25
        assert current == revision
        assert offer.facts == initial.facts
        assert sub == subscription
        assert sub.catalog is None
        assert sub.public_prices is None
        assert fetch(client)[1] == offer
        now += CONFIG.metadata_catalog_seconds
        publish("0.5")
        server.etag = '"next"'
        await server.sync(storage)
        assert fetch(client)[1].public_prices.rates[0].usd == 0.5
        now += CONFIG.metadata_price_seconds
        assert fetch(client)[1] == initial


async def test_native_api_turn_uses_same_catalog_before_the_legacy_rate(
    storage, monkeypatch
):
    from unittest.mock import AsyncMock

    from costs.socket import Socket
    from identity.token_policy import Policy
    from model_registry.resolve import Binding
    from price_feeds.rates import rate
    from test_routing import seed

    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "true")
    await seed(storage, Policy())
    now = int(time.time())
    server = Publisher(now - 45)
    server.publish("openai", listing("m", provider="openai"))
    async with AsyncSession(storage) as s, s.begin():
        s.add(
            db.PublicFeed(
                key="genai-prices",
                checked=now,
                data={"openai/m": [{"rates": [rate("input", 8), rate("output", 10)]}]},
            )
        )
    await server.sync(storage)
    meter = SimpleNamespace(
        engine=storage,
        owner="local",
        identifier="test",
        identity="owner",
        authorized=AsyncMock(return_value=(None, None)),
    )
    socket = Socket(
        meter, Binding("conn", "openai", False, {}), SimpleNamespace(name="a", api=True)
    )
    assert await socket.start({"threadId": "t", "model": "m"}, 1) is None
    socket.active["t"].usage.update(
        prompt_tokens=10_000, completion_tokens=2000, total_tokens=12_000
    )
    await socket.finish("t", "completed")
    async with AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        assert row.usd == Decimal("0.0049")
        assert {line["source"] for line in row.details["lines"]} == {LABEL}


@pytest.mark.parametrize(
    "bad",
    [
        {"source": []},
        {"price_source": {}},
        {"notice_source": [1]},
        {"metadata_source": 1},
        {"inputs": "text"},
        {"parameters": {"bad": "true"}},
        {"price_review": {}},
    ],
)
async def test_malformed_listing_never_enters_the_shared_snapshot(bad):
    from catalog_sync import catalog_client

    now = int(time.time())
    server = Publisher(now - 45)
    server.publish("cerebras", listing(**bad))
    async with httpx.AsyncClient(transport=httpx.MockTransport(server.send)) as client:
        with pytest.raises(ValueError):
            await catalog_client.refresh(client, ORIGIN, {}, now)


async def test_catalog_requests_never_forward_credentials_or_follow_redirects():
    from catalog_sync import catalog_client

    now = int(time.time())
    server = Publisher(now)
    server.publish("cerebras", listing())

    def respond(request):
        if request.url.path == INDEX:
            return httpx.Response(
                200,
                json=server.index,
                headers={"Set-Cookie": "tracking=abc; Path=/; Secure"},
            )
        return server.send(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        table = await catalog_client.refresh(client, ORIGIN, {}, now)
        assert "cerebras/" + MODEL in table
    seen = []

    def redirect(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://other.example"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(redirect), follow_redirects=True
    ) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await catalog_client.refresh(client, ORIGIN, {}, now)
    assert seen == [ORIGIN + INDEX]


async def test_etag_and_shard_cache_are_bound_to_the_configured_origin():
    from catalog_sync import catalog_client

    now = int(time.time())
    server = Publisher(now)
    server.publish("cerebras", listing())
    async with httpx.AsyncClient(transport=httpx.MockTransport(server.send)) as client:
        previous = await catalog_client.refresh(client, ORIGIN, {}, now)
        previous["_index"]["origin"] = "https://another.example"
        current = await catalog_client.refresh(client, ORIGIN, previous, now)
    assert server.calls == [INDEX, "/v1/shards/cerebras.json"] * 2
    assert current["_index"]["origin"] == ORIGIN


@pytest.mark.parametrize(
    "entry",
    [
        {"stale": False, "checked_at": "2030-01-01T00:00:00Z"},
        {"stale": False, "checked_at": "2026-12-01T00:00:00"},
        {"stale": "yes", "checked_at": None},
        {"stale": False, "checked_at": None},
    ],
)
async def test_invalid_source_times_reject_the_publication(entry):
    from catalog_sync import catalog_client

    now = int(datetime(2026, 12, 2, tzinfo=UTC).timestamp())
    server = Publisher(now)
    server.publish("cerebras", listing())
    server.index["sources"][0].update(entry)
    async with httpx.AsyncClient(transport=httpx.MockTransport(server.send)) as client:
        with pytest.raises(ValueError):
            await catalog_client.refresh(client, ORIGIN, {}, now)


@pytest.mark.parametrize("origin", [ORIGIN, ""])
async def test_only_configured_catalog_can_supply_public_pricing(storage, origin):
    await account(storage, MODEL)
    now = int(time.time())
    key = "cerebras/" + MODEL
    for source in (
        "models.dev",
        "genai-prices",
        "litellm",
        "portkey-cerebras",
        "llm-prices",
    ):
        await worker.save(
            storage,
            source,
            {
                key: [
                    {
                        "rates": [
                            {
                                "medium": "text",
                                "direction": side,
                                "unit": "token",
                                "usd": 7,
                            }
                            for side in ("input", "output")
                        ]
                    }
                ]
            },
            now,
        )
    calls = []

    def send(request):
        calls.append(str(request.url))
        return httpx.Response(503)

    config = SyncSettings(metadata_public_sync=True, model_catalog_url=origin)
    await worker.sync(storage, config, httpx.MockTransport(send))
    assert calls == ([ORIGIN + INDEX] if origin else [])
    item = await inspect_account(storage, settings=config)
    assert item["public_prices"] is None
    assert "input_usd" not in item["values"]


async def test_catalog_rate_limit_defers_next_poll_without_dropping_saved_prices(
    storage, monkeypatch
):
    now = int(time.time())
    await account(storage, MODEL)
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(worker, "time", clock)
    server = Publisher(now - 60)
    server.publish("cerebras", listing())
    await server.sync(storage)
    now += CONFIG.metadata_catalog_seconds
    calls = []
    retry = {}

    def limit(request):
        if request.url.host == "models-api.wardnai.dev":
            calls.append(request.url.path)
        return httpx.Response(429, headers={"Retry-After": "180"})

    async def poll():
        await worker.sync(
            storage, CONFIG, httpx.MockTransport(limit), retry_after=retry
        )

    await poll()
    now += 179
    await poll()
    assert calls == [INDEX]
    assert (await inspect_account(storage))["public_prices"]["source"] == LABEL
    now += 1
    await poll()
    assert calls == [INDEX, INDEX]


async def test_compact_changes_accelerate_only_verified_catalog_revisions(
    storage, monkeypatch
):
    now = int(time.time())
    start = now
    await account(storage, MODEL)
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now))
    server = Publisher(now - 60)
    server.publish("cerebras", listing())
    await server.sync(storage)
    server.calls.clear()
    provider = "other"

    def respond(request):
        if request.url.path != "/v1/changes":
            return server.send(request)
        assert request.url.host == "models-api.wardnai.dev"
        assert request.url.params["compact"] == "true"
        assert datetime.fromisoformat(request.url.params["since"]).timestamp() == start
        assert MODEL not in str(request.url)
        server.calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "items": [{"provider": provider, "id": 7}],
                "has_more": False,
                "latest_id": 7,
            },
        )

    delays = {}

    async def poll():
        await worker.sync(
            storage, CONFIG, httpx.MockTransport(respond), retry_after=delays
        )

    now += 300
    await poll()
    now += 60
    await poll()
    assert server.calls == ["/v1/changes"]
    now += 240
    provider = "cerebras"
    server.publish("cerebras", listing(prices={"input": "0.31", "output": "1.2"}))
    server.etag = '"two"'
    await poll()
    assert server.calls == [
        "/v1/changes",
        "/v1/changes",
        INDEX,
        "/v1/shards/cerebras.json",
    ]
    assert (await inspect_account(storage))["values"]["input_usd"] == 0.31


async def test_price_deadline_prompts_an_index_check_even_before_the_next_poll(
    storage, monkeypatch
):
    now = int(time.time())
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now))
    server = Publisher(now)
    server.publish(
        "cerebras",
        listing(valid_until=datetime.fromtimestamp(now + 60, UTC).isoformat()),
    )
    await server.sync(storage)
    server.calls.clear()
    now += 60
    await server.sync(storage)
    assert server.calls == [INDEX]
    now += 60
    await server.sync(storage)
    assert server.calls == [INDEX]


async def test_truncated_changes_trigger_an_index_check_without_trusting_the_event(
    storage, monkeypatch
):
    now = int(time.time())
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now))
    await account(storage, MODEL)
    server = Publisher(now)
    server.publish("cerebras", listing())
    await server.sync(storage)
    server.calls.clear()

    def respond(request):
        if request.url.path == "/v1/changes":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"provider": "other", "after": {"prices": {"input": "0"}}}
                    ],
                    "has_more": True,
                },
            )
        return server.send(request)

    now += 300
    await worker.sync(storage, CONFIG, httpx.MockTransport(respond))
    assert server.calls == [INDEX]
    assert (await inspect_account(storage))["values"]["input_usd"] == 0.19


async def test_monitoring_tracks_only_enabled_wardn_sync(storage):
    from observability.telemetry import Observer

    observer = Observer(storage)
    await worker.save(
        storage, LABEL, {}, int(time.time()) - CONFIG.metadata_catalog_seconds
    )
    await worker.save(storage, "openrouter", {}, 1)
    await observer.sample(CONFIG)

    def samples():
        return {
            x.labels["feed"]: x.value
            for metric in observer.signals.feeds.collect()
            for x in metric.samples
        }

    values = samples()
    assert set(values) == {LABEL}
    assert 1 <= values[LABEL] < 1.1
    await observer.sample(CONFIG.model_copy(update={"model_catalog_url": ""}))
    assert samples() == {}

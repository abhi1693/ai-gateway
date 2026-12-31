"""Public rate adapters, independent scheduling and source selection. No network."""

import asyncio
import time
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import httpx
import metadata_worker as worker
import pytest
from catalog_sync import insights
from catalog_sync.model_facts import SyncSettings, public_catalog
from costs import ledger
from costs.models import CostCall
from costs.pricing import REVIEW_TTL, price_book
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from model_registry.resolve import Binding
from model_registry.schema import offering_id
from price_feeds import FEEDS
from price_feeds.rates import effective, paired, rate
from sqlmodel import select
from storage import database as db
from test_alias_execution import CHAT, DIRECT, TRACE, make, provider
from test_routing import seed

NOW = int(datetime(2026, 12, 1, 12, tzinfo=UTC).timestamp())
CONFIG = SyncSettings(metadata_public_sync=True)
BASE = {"input_mtok": 2, "output_mtok": 10}


def dataset(*models, slug="openai"):
    units = {
        name
        + "_tokens": {
            "price_key": name + "_mtok",
            "per": 1_000_000,
            "dimensions": {"family": "tokens", "direction": name},
        }
        for name in ("input", "output")
    }
    units["cache_read_tokens"] = {
        "price_key": "cache_read_mtok",
        "per": 1_000_000,
        "dimensions": {
            "family": "tokens",
            "direction": "input",
            "token_type": "cache_read",
        },
    }
    units["requests"] = {
        "price_key": "requests_kcount",
        "per": 1000,
        "dimensions": {"family": "requests"},
    }
    units["web_searches"] = {
        "price_key": "web_searches_kcount",
        "per": 1000,
        "dimensions": {"family": "tool_calls", "tool_type": "web_search"},
    }
    return {"units": units, "providers": [{"id": slug, "models": list(models)}]}


def model(name="m", prices=BASE, **kw):
    return {"id": name, "match": {"equals": name}, "prices": prices, **kw}


def feed(data, checked=NOW):
    return SimpleNamespace(data=data, checked=checked)


def info(
    feeds,
    now=NOW,
    *,
    name="m",
    provider="openai",
    sub=False,
    native=None,
    overrides=None,
    failed=False,
):
    return insights.combine(
        provider,
        sub,
        name,
        native or {},
        SimpleNamespace(checked=now),
        feeds,
        overrides or {},
        {},
        "a",
        now,
        CONFIG,
        failed,
    )


def calc(feeds, now=NOW, **options):
    return ledger.calculator(None, "m", info(feeds, now), "chat", options, None, now)


async def test_download_does_not_round_malformed_prices_to_free():
    source = FEEDS["models.dev"]
    payload = (
        b'{"openai":{"models":{"m":{"id":"m","cost":{"input":1e-500,"output":0}}}}}'
    )

    def send(request):
        return httpx.Response(200, content=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        assert source.parse(await worker.download(client, source.url)) == {}
        payload = payload.replace(b"1e-500", b'2,"input":0')
        with pytest.raises(ValueError):
            await worker.download(client, source.url)


def test_genai_exact_keys_isolation_and_bad_units():
    d = dataset(
        model(
            match={
                "or": [
                    {"equals": "Alias-X"},
                    {"starts_with": "private-"},
                    {"regex": ".*"},
                ]
            }
        ),
        model("invalid", {**BASE, "input_mtok": -1}),
        model("unpriced", {}),
        model("unknown", {**BASE, "input_new_mtok": 2}),
        model(
            "tier",
            {**BASE, "input_mtok": {"base": 1, "tiers": [{"start": 1, "price": -2}]}},
        ),
        model(
            "bad-clock",
            [
                {"prices": BASE},
                {"constraint": {"start_time": "12:00:00Z"}, "prices": BASE},
            ],
        ),
        model("other", {"input_mtok": 0, "output_mtok": 0}),
        slug="google",
    )
    d["providers"].append({"id": "azure", "models": [model()]})
    prices = FEEDS["genai-prices"].parse(d)
    assert prices.keys() == {"gemini/m", "gemini/Alias-X", "gemini/other"}
    feeds = {"genai-prices": feed(prices)}
    for name in ("private-m", "alias-x", "unpriced", "invalid"):
        assert not info(feeds, provider="gemini", name=name)["public_prices"]
    assert (
        info(feeds, provider="gemini", name="models/Alias-X")["values"]["input_usd"]
        == 2
    )
    assert not info(feeds)["public_prices"]
    d["units"]["input_tokens"]["per"] = 1000
    with pytest.raises(ValueError):
        FEEDS["genai-prices"].parse(d)
    d = dataset(model())
    d["units"]["web_searches"]["dimensions"]["tool_type"] = "another_tool"
    with pytest.raises(ValueError):
        FEEDS["genai-prices"].parse(d)


def test_genai_context_cache_variants_and_requests():
    def tiers(a, b):
        return {"base": a, "tiers": [{"start": 100, "price": b}]}

    m = model(
        prices={
            "input_mtok": tiers(1, 2),
            "output_mtok": tiers(4, 8),
            "cache_read_mtok": tiers(0.1, 0.5),
            "requests_kcount": 2,
            "web_searches_kcount": 3,
        },
        price_variants=[
            {"when": {"processing": "batch"}, "prices": {"input_mtok": 0}},
            {
                "when": {"service_tier": "priority"},
                "prices": {"input_mtok": 9},
                "constraint": {"start_date": "2027-01-01"},
            },
            {"when": {"service_tier": "priority"}, "prices": {"input_mtok": 5}},
            {
                "when": {"service_tier": "priority"},
                "prices": {"input_mtok": 8, "output_mtok": 6},
            },
        ],
    )
    feeds = {"genai-prices": feed(FEEDS["genai-prices"].parse(dataset(m)))}
    assert info(feeds)["values"] == {"request_usd": 0.002}
    p = calc(feeds, service_tier="default")
    assert p.quote(101, 10) == Decimal("0.002282")
    assert p.calculate({"input": 100, "output": 10}).amount == Decimal("0.00214")
    receipt = p.calculate({"input": 101, "output": 10, "cache_read": 10, "searches": 1})
    assert receipt.state == "estimated"
    assert receipt.amount == Decimal("0.005267")
    assert {r["source"] for r in receipt.details["lines"]} == {"genai-prices"}
    priority = calc(feeds, service_tier="priority")
    assert priority.calculate({"input": 101, "output": 10}).amount == Decimal(
        "0.002565"
    )
    assert priority.quote(101, 10) == Decimal("0.002565")
    assert calc(feeds).quote(101, 10) == Decimal("0.002565")
    assert calc(feeds).calculate({"input": 101, "output": 10}).amount == Decimal(
        "0.002282"
    )
    api = Binding("conn", "openai", False, {})
    metered = ledger.calculator(api, "m", info(feeds), "chat", {}, None, NOW)
    metered.capture({"service_tier": "priority"})
    assert metered.calculate({"input": 101, "output": 10}).amount == Decimal("0.002565")
    custom = calc(feeds)
    custom.capture({"service_tier": "priority"})
    assert "tier" not in custom.options


@pytest.mark.parametrize(
    "variant",
    [
        {"when": {"service_tier": "bad tier"}, "prices": BASE},
        {"when": {"service_tier": "priority"}, "prices": {"unknown_mtok": 5}},
    ],
)
def test_genai_invalid_optional_tier_preserves_standard_rate(variant):
    prices = FEEDS["genai-prices"].parse(dataset(model(price_variants=[variant])))
    standard = FEEDS["genai-prices"].parse(dataset(model()))
    assert prices["openai/m"] == standard["openai/m"]


def test_genai_missing_optional_variant_list_preserves_standard_rate():
    prices = FEEDS["genai-prices"].parse(dataset(model(price_variants=None)))
    standard = FEEDS["genai-prices"].parse(dataset(model()))
    assert prices["openai/m"] == standard["openai/m"]


def test_effective_prices_across_utc_midnight_and_peaks():
    d = dataset(
        model(
            prices=[
                {"prices": BASE},
                {
                    "constraint": {"start_date": "2026-12-02"},
                    "prices": {**BASE, "input_mtok": 4},
                },
                {
                    "constraint": {"start_time": "23:00:00Z", "end_time": "02:00:00Z"},
                    "prices": {**BASE, "input_mtok": 6},
                },
            ]
        )
    )
    feeds = {"genai-prices": feed(FEEDS["genai-prices"].parse(d), NOW + 10 * 3600)}
    start = NOW + 11 * 3600
    before = info(feeds, start - 1)
    assert before["values"]["input_usd"] == 2
    assert start in before["expires"]
    assert not price_book(None, before, start)
    assert info(feeds, start)["values"]["input_usd"] == 6
    assert info(feeds, start + 2 * 3600)["values"]["input_usd"] == 6
    assert info(feeds, start + 3 * 3600)["values"]["input_usd"] == 4


def test_single_future_price_block_is_inactive():
    future = {
        "date": "2027-01-01",
        "rates": [rate("input", 2), rate("output", 10)],
    }
    rows, _ = effective([future], NOW, NOW + 86400)
    assert rows == []


def test_single_tier_price_block_keeps_its_selector():
    rows = [rate("input", 2), rate("output", 10)]
    active, _ = effective([{"tier": "priority", "rates": rows}], NOW, NOW + 86400)
    assert active == [{**row, "tier": "priority"} for row in rows]


def test_paired_thresholds_reject_duplicate_tier_prices():
    low = [
        {"tier": "priority", "rates": [rate("input", 1), rate("output", 2)]},
        {"tier": "priority", "rates": [rate("input", 3), rate("output", 4)]},
    ]
    high = [{"tier": "priority", "rates": [rate("input", 5), rate("output", 6)]}]
    joined = list(
        paired(
            [
                ("openai", "m", low, 1000, False),
                ("openai", "m", high, 1000, True),
            ]
        )
    )
    assert joined == []


def test_price_feed_rejects_non_object():
    with pytest.raises(TypeError, match="pricing feed object"):
        FEEDS["litellm"].parse([])


def test_litellm_thresholds_exact_provider_and_malformed_prices():
    model = {
        "litellm_provider": "groq",
        "mode": "chat",
        "input_cost_per_token": 0.000002,
        "output_cost_per_token": 0.00001,
        "input_cost_per_token_above_2k_tokens": 0.000009,
    }
    prices = FEEDS["litellm"].parse(
        {
            "groq/vendor/m": model,
            "another/vendor/m": model,
            "groq/invalid": {**model, "input_cost_per_token": True},
            "groq/bad-provider": {**model, "litellm_provider": []},
            "groq/variable": {**model, "input_cost_per_token_above_unknown": 1},
        }
    )
    assert set(prices) == {"groq/vendor/m"}
    detail = info({"litellm": feed(prices)}, provider="groq", name="vendor/m")
    p = ledger.calculator(None, "vendor/m", detail, "chat", {}, None, NOW)
    assert p.quote(2000, 1) == Decimal("0.00401")
    assert p.quote(2001, 1) == Decimal("0.018019")


def test_models_dev_explicit_threshold_audio_and_reasoning():
    normal = {"input": 1, "output": 2, "input_audio": 5, "reasoning": 3}
    high = {"input": 2, "output": 4, "input_audio": 8, "reasoning": 6}
    step = {**high, "tier": {"type": "context", "size": 100}}
    costs = {
        "m": {**normal, "tiers": [step], "context_over_200k": high},
        "legacy": {**normal, "context_over_200k": high},
        "partial": {**normal, "tiers": [{"tier": step["tier"], "input": 2}]},
    }
    models = {k: {"id": k, "cost": cost} for k, cost in costs.items()}
    data = FEEDS["models.dev"].parse({"openai": {"models": models}})
    assert set(data) == {"openai/m"}
    p = calc({"models.dev": feed(data)})
    assert p.quote(100, 10) == Decimal("0.00013")
    assert p.quote(101, 10) == Decimal("0.000262")
    assert p.calculate(
        {"input": 101, "audio_input": 1, "output": 10, "reasoning": 5}
    ).amount == Decimal("0.000258")


def test_fallback_priority_expiry_and_trust():
    a = feed(FEEDS["genai-prices"].parse(dataset(model())))
    b = feed(
        FEEDS["llm-prices"].parse(
            {
                "prices": [
                    {
                        "vendor": "openai",
                        "id": "m",
                        "input": 1,
                        "output": 4,
                        "input_cached": None,
                    }
                ]
            }
        )
    )
    feeds = {"llm-prices": b, "genai-prices": a}
    assert info(feeds)["values"] == {"input_usd": 2, "output_usd": 10}
    assert info(feeds, sub=True)["public_prices"] is None
    assert info(feeds, provider=None)["public_prices"] is None
    assert info(feeds, provider="openrouter", name="openai/m")["public_prices"] is None
    assert (
        info(feeds, native={"input_usd": 7, "output_usd": 8})["values"]["input_usd"]
        == 7
    )
    assert info(feeds, native={"input_usd": 7}, failed=True)["values"]["input_usd"] == 2
    override = feed({}, NOW)
    override.data = {"input_usd": 0.5}
    data = info(feeds, overrides={("a", "m"): override})
    p = ledger.calculator(None, "m", data, "chat", {}, None, NOW)
    assert p.calculate({"input": 100, "output": 10}).amount == Decimal("0.00015")
    a.checked -= CONFIG.metadata_price_seconds
    assert info(feeds)["public_prices"]["source"] == "llm-prices"
    b.checked = a.checked
    assert calc(feeds).quote(100, 1) is None


def test_reviewed_prices_take_precedence_and_flat_cannot_replace_variable():
    entry = SimpleNamespace(
        prices=[{"direction": "input", "usd": 5}],
        operation="chat",
        hints={"input_usd": 5},
        checked=NOW,
        model_id="id",
    )
    feeds = {
        "registry": {offering_id("openai", False, "m"): entry},
        "genai-prices": feed(FEEDS["genai-prices"].parse(dataset(model()))),
    }
    assert info(feeds)["values"] == {"input_usd": 5}
    entry.prices[0]["variable"] = True
    entry.hints = {}
    assert info(feeds)["public_prices"] is None
    tier = {"base": 2, "tiers": [{"start": 100, "price": 3}]}
    feeds["genai-prices"] = feed(
        FEEDS["genai-prices"].parse(
            dataset(model(prices={**BASE, "cache_read_mtok": tier}))
        )
    )
    assert info(feeds)["public_prices"] is None
    feeds["genai-prices"] = feed(
        FEEDS["genai-prices"].parse(
            dataset(model(prices={"input_mtok": tier, "output_mtok": tier}))
        )
    )
    assert calc(feeds).quote(101, 1) == Decimal("0.000306")
    entry.checked = NOW - REVIEW_TTL
    feeds["genai-prices"] = feed(FEEDS["genai-prices"].parse(dataset(model())))
    assert calc(feeds).quote(100, 1) == Decimal("0.00021")


def portkey_body():
    tokens = {"request_token": {"price": 0.0001}, "response_token": {"price": 0.0005}}
    return {
        "default": {"pricing_config": {"currency": "USD", "pay_as_you_go": tokens}},
        "m": {"pricing_config": {"pay_as_you_go": tokens}},
        "foreign": {"pricing_config": {"currency": "EUR", "pay_as_you_go": tokens}},
    }


async def test_worker_snapshots_are_independent_and_scoped(storage, monkeypatch):
    from config.settings import MonitoringSettings
    from observability.telemetry import Observer

    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: NOW))
    urls = {v.url: k for k, v in FEEDS.items()}
    requests = Counter()
    failing = set()

    def send(request):
        assert request.method == "GET"
        assert "authorization" not in request.headers
        url = str(request.url)
        if url == "https://models-api.wardnai.dev/v1/index.json":
            return httpx.Response(503)
        if url == worker.BASE:
            return httpx.Response(
                200, json={"data": [{"id": "openai/x", "context_length": 100}]}
            )
        source = urls[url]
        requests[source] += 1
        if source in failing:
            return httpx.Response(503)
        if source.startswith("portkey-"):
            body = portkey_body()
        elif source == "genai-prices":
            body = dataset(model(), model("other"))
        elif source == "litellm":
            body = {
                "m": {
                    "litellm_provider": "openai",
                    "mode": "chat",
                    "input_cost_per_token": 0.000001,
                    "output_cost_per_token": 0.000011,
                }
            }
        elif source == "models.dev":
            body = {
                "openai": {
                    "models": {"m": {"id": "m", "cost": {"input": 2, "output": 7}}}
                }
            }
        else:
            assert source == "llm-prices"
            body = {
                "prices": [{"vendor": "openai", "id": "m", "input": 2, "output": 8}]
            }
        return httpx.Response(200, json=body)

    async def sync():
        await worker.sync(storage, CONFIG, httpx.MockTransport(send))

    await asyncio.gather(sync(), sync())
    await sync()
    assert requests == dict.fromkeys(FEEDS, 1)
    async with db.AsyncSession(storage) as s, s.begin():
        portkey = await s.get(db.PublicFeed, "portkey-groq")
        assert portkey.data.keys() == {"groq/m"}
        assert [r["usd"] for r in portkey.data["groq/m"][0]["rates"]] == [1, 5]
        config = {"accounts": {"one": {"auth": "api"}}, "providers": {}}
        snap = SimpleNamespace(
            data={"models": {"m": "listed", "secret-model": "listed"}}
        )
        feeds = await insights.reference_feeds(s, config, {"one": snap}, True)
        assert set(feeds) == {
            "genai-prices",
            "models.dev",
            "litellm",
            "portkey-openai",
            "llm-prices",
        }
        assert all(set(f.data) == {"openai/m"} for f in feeds.values())
        for key in ("genai-prices", "litellm"):
            row = await s.get(db.PublicFeed, key)
            row.checked = NOW - CONFIG.metadata_price_seconds
    failing.add("genai-prices")
    await sync()
    assert requests["genai-prices"] == requests["litellm"] == 2
    async with db.AsyncSession(storage) as s:
        feeds = await insights.reference_feeds(s, config, {"one": snap}, True)
        assert feeds["genai-prices"].checked == NOW - CONFIG.metadata_price_seconds
        assert info(feeds)["public_prices"]["source"] == "litellm"
        assert info(feeds)["values"]["output_usd"] == 11
    failing.clear()
    await sync()
    assert requests["genai-prices"] == 3
    assert requests["litellm"] == 2
    observer = Observer(storage, MonitoringSettings(metrics_token="x" * 40))
    await observer.sample(CONFIG)
    labels = {
        sample.labels["feed"] for sample in observer.signals.feeds.collect()[0].samples
    }
    assert labels == set(FEEDS) | {"openrouter", "AI Model Catalog"}


async def test_price_from_worker_reaches_real_ledger(storage, monkeypatch):
    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "true")
    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        row = await s.get(db.Workspace, "local")
        config = row.config
        row.config = {
            **config,
            "providers": {
                **config["providers"],
                "a": {
                    **config["providers"]["a"],
                    "base_url": "https://api.groq.com/openai/v1",
                },
            },
        }
        snap = await s.get(db.InventorySnapshot, ("local", "a"))
        snap.data = {**snap.data, "facts": {"m": {}}}
        s.add(db.PublicFeed(key="openrouter", checked=int(time.time()), data={}))

    def send(request):
        if str(request.url) == FEEDS["genai-prices"].url:
            return httpx.Response(200, json=dataset(model(), slug="groq"))
        return httpx.Response(503)

    await worker.sync(storage, CONFIG, httpx.MockTransport(send))
    calls = []
    with TestClient(make(storage, provider(calls)), headers=TRACE) as client:
        reply = client.post(CHAT, json=DIRECT)
        assert reply.is_success, reply.text
    assert len(calls) == 1
    async with db.AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        assert row.state == "estimated"
        assert row.usd == Decimal("0.000044")
        assert {line["source"] for line in row.details["lines"]} == {"genai-prices"}


def test_paired_thresholds_are_model_prices_not_synthetic_ids():
    lo = portkey_body()["m"]
    hi = {
        "pricing_config": {
            "pay_as_you_go": {
                "request_token": {"price": 0.0002},
                "response_token": {"price": 0.001},
            }
        }
    }
    paired = FEEDS["portkey-gemini"].parse(
        {"m-lte-2k": lo, "m-gt-2k": hi, "unmatched-lte-5k": lo}
    )
    simon = FEEDS["llm-prices"].parse(
        {
            "prices": [
                {
                    "vendor": "google",
                    "id": "m",
                    "name": "Example ≤2k",
                    "input": 1,
                    "output": 5,
                },
                {
                    "vendor": "google",
                    "id": "m-2k",
                    "name": "Example >2k",
                    "input": 2,
                    "output": 10,
                },
            ]
        }
    )
    assert paired == simon
    assert set(paired) == {"gemini/m"}
    detail = info({"portkey-gemini": feed(paired)}, provider="gemini")
    p = ledger.calculator(None, "m", detail, "chat", {}, None, NOW)
    assert p.calculate({"input": 2000, "output": 1}).amount == Decimal("0.002005")
    assert p.calculate({"input": 2001, "output": 1}).amount == Decimal("0.004012")
    # A cache rate published only for long requests does not apply below
    # that threshold, even when both ordinary token prices are available.
    hi["pricing_config"]["pay_as_you_go"]["cache_read_input_token"] = {"price": 0.00001}
    data = FEEDS["portkey-gemini"].parse({"m-lte-2k": lo, "m-gt-2k": hi})
    detail = info({"portkey-gemini": feed(data)}, provider="gemini")
    p = ledger.calculator(None, "m", detail, "chat", {}, None, NOW)
    assert (
        p.calculate({"input": 2000, "output": 1, "cache_read": 10}).state == "partial"
    )
    assert p.calculate(
        {"input": 2001, "output": 1, "cache_read": 10}
    ).amount == Decimal("0.003993")


def test_litellm_alias_and_identical_reasoning_rates():
    rates = FEEDS["litellm"].parse(
        {
            "gemini/m": {
                "litellm_provider": "gemini",
                "mode": "chat",
                "input_cost_per_token": 0.000001,
                "output_cost_per_token": 0.000002,
                "output_cost_per_reasoning_token": 0.000002,
            },
            "gemini/alias": {"alias_of": "gemini/m"},
            "groq/alias": {"alias_of": "gemini/m"},
        }
    )
    assert set(rates) == {"gemini/m", "gemini/alias"}
    detail = info({"litellm": feed(rates)}, provider="gemini", name="alias")
    p = ledger.calculator(None, "alias", detail, "chat", {}, None, NOW)
    receipt = p.calculate({"input": 10, "output": 30})
    assert receipt.state == "estimated"
    assert receipt.amount == Decimal("0.00007")
    assert p.calculate({"input": 10, "output": 30, "reasoning": 31}).state == "partial"


def test_explicit_zeros_remain_distinct_from_missing_and_conflicting_rates():
    data = dataset(model(prices={"input_mtok": 0, "output_mtok": 0}))
    prices = FEEDS["genai-prices"].parse(data)
    assert (
        calc({"genai-prices": feed(prices)})
        .calculate({"input": 10, "output": 20})
        .state
        == "free"
    )
    data["providers"][0]["models"].append(model("different", match={"equals": "m"}))
    assert "openai/m" not in FEEDS["genai-prices"].parse(data)
    assert calc({}).calculate({"input": 10, "output": 20}).state == "unknown"


def test_per_request_price_is_not_mistaken_for_a_free_media_model():
    pricing = {"prompt": "0", "completion": "0", "request": "0.35"}
    body = {"data": [{"id": "vendor/m", "pricing": pricing}]}
    feeds = {"openrouter": feed(public_catalog(body))}
    detail = info(feeds, provider="openrouter", name="vendor/m")
    assert detail["values"]["request_usd"] == 0.35
    p = ledger.calculator(None, "vendor/m", detail, "chat", {}, None, NOW)
    assert p.quote(100, 10) == Decimal("0.35")
    receipt = p.calculate({"input": 100, "output": 10})
    assert receipt.state == "estimated"
    assert receipt.amount == Decimal("0.35")
    pricing["request"] = "invalid"
    assert not public_catalog(body)
    assert not FEEDS["litellm"].parse(
        {
            "gemini/m": {
                "litellm_provider": "gemini",
                "mode": "chat",
                "input_cost_per_token": 0,
                "output_cost_per_token": 0,
                "output_cost_per_image": 0.35,
            }
        }
    )
    row = {
        "id": "m",
        "cost": {"input": 0, "output": 0},
        "modalities": {"output": ["text", "audio"]},
    }
    assert not FEEDS["models.dev"].parse({"google": {"models": {"m": row}}})


async def test_native_metered_turn_reads_the_same_snapshot(storage, monkeypatch):
    from unittest.mock import AsyncMock

    from costs.socket import Socket

    monkeypatch.setenv("METADATA_PUBLIC_SYNC", "true")
    await seed(storage, Policy())
    async with db.AsyncSession(storage) as s, s.begin():
        s.add(
            db.PublicFeed(
                key="genai-prices",
                checked=int(time.time()),
                data=FEEDS["genai-prices"].parse(dataset(model())),
            )
        )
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
        prompt_tokens=10, completion_tokens=20, total_tokens=30
    )
    await socket.finish("t", "completed")
    async with db.AsyncSession(storage) as s:
        row = (await s.exec(select(CostCall))).one()
        assert row.state == "estimated"
        assert row.usd == Decimal("0.00022")
        assert row.details["lines"][0]["source"] == "genai-prices"

    assert await socket.start({"threadId": "t"}, 2) is None
    key = socket.active["t"].key
    for counts in (
        {"inputTokens": 15, "outputTokens": 22},
        {"inputTokens": 15, "outputTokens": 22},
        {"inputTokens": 11, "outputTokens": False, "totalTokens": 10**13},
    ):
        await socket.handle(
            {
                "method": "thread/tokenUsage/updated",
                "params": {"threadId": "t", "tokenUsage": {"total": counts}},
            }
        )
    await socket.close()
    async with db.AsyncSession(storage) as s:
        row = await s.get(CostCall, key)
        assert row.outcome == "interrupted"
        assert row.state == "partial"
        assert row.tokens == 7
        assert row.usd == Decimal("0.00003")


def test_turn_usage_advances_cached_and_reasoning_counters_once():
    from costs.socket import TurnUsage

    previous = {"cachedInputTokens": 3, "reasoningOutputTokens": 5}
    usage = TurnUsage()
    counts = {"cachedInputTokens": 10, "reasoningOutputTokens": 8}
    usage.observe(counts, previous)
    usage.observe(counts, previous)
    usage.observe({"cachedInputTokens": 1, "reasoningOutputTokens": 7}, previous)
    assert usage["prompt_tokens_details"] == {"cached_tokens": 7}
    assert usage["completion_tokens_details"] == {"reasoning_tokens": 3}
    usage.advance(previous)
    assert previous == counts


def test_empty_public_price_lookup_is_not_repeated_for_batch(monkeypatch):
    from unittest.mock import Mock

    select = Mock(wraps=insights.select_prices)
    monkeypatch.setattr(insights, "select_prices", select)
    assert info({})["public_prices"] is None
    select.assert_called_once()


def test_stale_provider_keeps_reviewed_prices_and_private_override():
    entry = SimpleNamespace(
        prices=[{"direction": "input", "usd": 5}],
        operation="chat",
        hints={"input_usd": 5, "output_usd": 8},
        checked=NOW,
        model_id="id",
    )
    feeds = {"registry": {offering_id("openai", False, "m"): entry}}
    result = info(
        feeds,
        native={"input_usd": 1, "output_usd": 2},
        failed=True,
        overrides={("a", "m"): feed({"output_usd": 0})},
    )
    assert result["values"] == {"input_usd": 5, "output_usd": 0}
    assert result["sources"] == {"input_usd": "Registry", "output_usd": "Override"}
    assert result["stale"] == ["Provider"]


def test_anthropic_runtime_prices_are_provider_scoped():
    model = {"id": "claude-test", "cost": {"input": 1, "output": 2}}
    prices = FEEDS["models.dev"].parse(
        {"anthropic": {"models": {"claude-test": model}}}
    )
    assert set(prices) == {"anthropic/claude-test"}

"""Prices from the public catalog must be complete and operation-specific."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from catalog_sync import catalog_client, insights
from costs import ledger
from costs.rates import price_book
from model_registry.schema import offering_id
from price_feeds.rates import rate
from test_model_catalog_sync import CONFIG, LABEL, MODEL, ORIGIN, Publisher, listing

NOW = int(datetime(2026, 12, 1, 12, tzinfo=UTC).timestamp())
KEY = "cerebras/" + MODEL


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


OBSOLETE = {
    "models.dev": feed({KEY: [{"rates": [rate("input", 7), rate("output", 9)]}]})
}


async def published(*rows, checks=None, now=NOW):
    publisher = Publisher(NOW - 60)
    publisher.publish(rows[0]["provider"], *rows)
    if checks:
        publisher.index["sources"] = checks
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(publisher.send)
    ) as client:
        return {LABEL: feed(await catalog_client.refresh(client, ORIGIN, {}, now))}


def display(feeds, **opts):
    return info(feeds, **{"provider": "cerebras", "name": MODEL, "now": NOW, **opts})


def bill(detail, **payload):
    return ledger.calculator(None, MODEL, detail, "chat", payload, None, NOW)


def unit(direction, price, **extra):
    return {
        "modality": "text",
        "direction": direction,
        "unit": "token",
        "quantity": 1_000_000,
        "price": price,
        "overrides": [],
        **extra,
    }


def rich(**fields):
    return listing(
        details={
            "rates": [
                unit("input", "0.19"),
                unit("output", "1.5"),
                {
                    "modality": "web_search",
                    "direction": "request",
                    "unit": "search",
                    "quantity": 1000,
                    "price": "5",
                    "overrides": [],
                },
            ],
            "multipliers": [],
            **fields,
        }
    )


async def test_catalog_ignores_old_feeds_and_precedes_flat_registry_prices():
    feeds = OBSOLETE | await published(rich())
    registry = SimpleNamespace(
        id="r",
        provider="cerebras",
        upstream_id=MODEL,
        model_id="published",
        operation="chat",
        checked=NOW,
        hints={"input_usd": 3, "output_usd": 10, "context": 1000},
        prices=[rate("input", 3), rate("output", 10)],
    )
    feeds["registry"] = {offering_id("cerebras", False, MODEL): registry}
    result = display(feeds)
    assert result["sources"]["input_usd"] == LABEL
    assert result["values"]["input_usd"] == 0.19
    receipt = bill(result).calculate({"input": 10_000, "output": 2000, "searches": 2})
    assert receipt.amount == Decimal("0.0149")
    assert receipt.state == "estimated"
    assert {r["source"] for r in receipt.details["lines"]} == {LABEL}
    private = SimpleNamespace(checked=NOW, data={"input_usd": 1})
    override = display(feeds, overrides={("a", MODEL): private})
    assert bill(override).calculate({"input": 10000, "output": 2000}).amount == Decimal(
        "0.013"
    )
    assert display(feeds, sub=True)["public_prices"] is None
    assert display(feeds, sub=True)["catalog"] is None
    assert display(feeds, provider=None)["catalog"] is None
    assert display(feeds, provider="groq")["catalog"] is None
    assert display(feeds, name="lab/" + MODEL)["catalog"] is None
    assert (
        display(feeds, native={"input_usd": 4, "output_usd": 5})["public_prices"]
        is None
    )


async def test_cache_and_context_boundary_apply_to_the_entire_call():
    row = rich(
        rates=[
            unit(
                "input",
                "1",
                cache={"read": "0.1"},
                overrides=[
                    {
                        "when": {"context": {"gt": 1000}},
                        "price": "3",
                        "cache": {"read": "0.4"},
                    }
                ],
            ),
            unit(
                "output",
                "4",
                overrides=[{"when": {"context": {"gt": 1000}}, "price": "7"}],
            ),
        ]
    )
    row["prices"] = {
        "input": "1",
        "output": "4",
        "cache_read": "0.1",
        "tiers": [
            {"above_tokens": 1000, "input": "3", "output": "7", "cache_read": "0.4"}
        ],
    }
    result = display(OBSOLETE | await published(row))
    assert "input_usd" not in result["values"]
    calculator = bill(result)
    assert calculator.calculate(
        {"input": 1000, "cache_read": 100, "output": 100}
    ).amount == Decimal("0.00131")
    assert calculator.calculate(
        {"input": 1001, "cache_read": 100, "output": 100}
    ).amount == Decimal("0.003443")
    assert calculator.quote(1001, 100) == Decimal("0.003703")


async def test_distinct_service_and_batch_prices_cannot_leak_into_standard_requests():
    row = rich(
        multipliers=[
            {"when": {"service_tier": {"equals": "priority"}}, "factor": "1.25"},
            {"when": {"batch": {"equals": True}}, "factor": {"text": "0.5"}},
        ]
    )
    row["provider"] = "openai"
    result = display(await published(row), provider="openai")
    usage = {"input": 10000, "output": 2000}
    assert bill(result).calculate(usage).amount == Decimal("0.0049")
    assert bill(result, service_tier="priority").calculate(usage).amount == Decimal(
        "0.006125"
    )
    assert bill(result).quote(10000, 2000) == Decimal("0.006125")
    batch = ledger.calculator(None, MODEL, result, "chat", {}, "openai_batch", NOW)
    assert batch.calculate(usage).amount == Decimal("0.00245")


@pytest.mark.parametrize(
    "row",
    [
        listing(prices={"input": "1", "output": "1e-999"}),
        listing(prices={"input": "1", "output": True}),
        listing(prices={"input": "1", "output": "0.000_002"}),
        listing(prices={"input": "0", "output": "0"}),
        listing(prices={"input": "0.2"}),
        listing(prices={"input": "0.2", "output": "1", "extra_fee": "3"}),
        listing(
            prices={
                "input": "2",
                "output": "3",
                "tiers": [{"above_tokens": 100, "input": "4"}],
            }
        ),
        listing(status="retired"),
        listing(status="missing"),
        listing(model_type="image", outputs=["image"]),
        listing(model_type="embedding", outputs=["embedding"]),
        listing(outputs=["audio"]),
        rich(rates=[unit("input", "1", quantity=100), unit("output", "2")]),
        rich(
            rates=[
                unit("input", "0.19", cache={"write": {"5m": "1", "1h": "invalid"}}),
                unit("output", "1.5"),
            ]
        ),
        rich(
            rates=[
                unit(
                    "input",
                    "0.19",
                    overrides=[{"when": {"date": {"gt": "2026-01-01"}}, "price": "3"}],
                ),
                unit("output", "1.5"),
            ]
        ),
        rich(
            rates=[unit("input", "0.19"), unit("output", "1.5"), unit("output", "2.5")]
        ),
        rich(multipliers=[{"when": {"region": {"equals": "eu"}}, "factor": "1.8"}]),
        rich(
            multipliers=[
                {
                    "when": {"service_tier": {"equals": "fast"}},
                    "factor": {"text": {"input": "2"}},
                }
            ]
        ),
    ],
)
async def test_unusable_rate_stays_unpriced_despite_cached_feeds(row):
    detail = display(OBSOLETE | await published(row))
    assert detail["public_prices"] is None
    assert bill(detail).calculate({"input": 1000, "output": 1000}).amount is None


async def test_freshness_is_independent_for_prices_metadata_and_notices():
    row = listing(
        status="deprecated",
        price_source="https://prices.example",
        metadata_source="https://models.example",
        notice_source="https://notices.example",
        retirement="2026-12-05",
        replacements=["replacement-1"],
    )
    fresh = [
        Publisher.source(NOW - 10),
        Publisher.source(NOW - 120, row["price_source"]),
        Publisher.source(NOW - 60, row["metadata_source"]),
        Publisher.source(NOW - 240, row["notice_source"]),
    ]
    feeds = await published(row, checks=fresh)
    detail = display(feeds)
    assert detail["times"][LABEL] == NOW - 120
    assert detail["catalog"]["retirement"] == "2026-12-05"
    assert detail["catalog"]["replacements"] == ["replacement-1"]
    fresh[1]["stale"] = True
    detail = display(OBSOLETE | await published(row, checks=fresh))
    assert detail["public_prices"] is None
    assert detail["catalog"]["retirement"] == "2026-12-05"
    fresh[1]["stale"] = False
    fresh[2]["stale"] = fresh[3]["stale"] = True
    detail = display(await published(row, checks=fresh))
    assert detail["public_prices"]["source"] == LABEL
    assert not detail["catalog"]["parameters"]
    assert not detail["catalog"]["replacements"]
    assert not detail["catalog"].get("retirement")
    assert display(feeds, now=NOW + CONFIG.metadata_price_seconds)["catalog"] is None


async def test_correction_never_outlives_its_review_even_in_cached_quotes():
    midnight = int(datetime(2026, 12, 2, tzinfo=UTC).timestamp())
    review = {"reviewed": "2026-12-01", "expires": "2026-12-02", "reason": "moved"}
    row = listing(price_review=review, price_source="https://provider.example/notice")
    feeds = await published(row)
    assert display(feeds, now=midnight - 1)["public_prices"] is None
    feeds = await published(
        row, checks=[Publisher.source(midnight - 300)], now=midnight - 1
    )
    detail = display(feeds, now=midnight - 1)
    assert detail["public_prices"]["expires"] == midnight
    assert price_book(None, detail, midnight - 1)
    assert not price_book(None, detail, midnight)
    assert display(feeds, now=midnight)["public_prices"] is None


async def test_uncovered_batch_never_uses_another_feed():
    row = listing(provider="openai")
    feeds = await published(row)
    feeds["genai-prices"] = feed(
        {
            "openai/"
            + MODEL: [
                {"rates": [rate("input", 7), rate("output", 9)]},
                {"tier": "batch", "rates": [rate("input", 1), rate("output", 2)]},
            ]
        },
        NOW - 600,
    )
    detail = display(feeds, provider="openai")
    usage = {"input": 10000, "output": 2000}
    assert bill(detail).calculate(usage).amount == Decimal("0.0049")
    batch = ledger.calculator(None, MODEL, detail, "chat", {}, "openai_batch", NOW)
    charge = batch.calculate(usage)
    assert charge.amount is None
    assert not batch.rates
    assert {r["source"] for r in price_book(None, detail, NOW)} == {LABEL}


async def test_an_explicitly_stale_index_invalidates_active_rates():
    feeds = await published(listing(), checks=[Publisher.source(NOW - 60, stale=True)])
    detail = display(OBSOLETE | feeds)
    assert detail["catalog"] is None
    assert detail["public_prices"] is None


@pytest.mark.parametrize(
    ("operation", "provider", "outputs"),
    [
        ("decision", "typesafe", ["decision"]),
        ("embedding", "openai", ["text"]),
    ],
)
async def test_operation_specific_catalog_prices_need_an_exact_installed_operation(
    operation, provider, outputs
):
    row = listing(
        provider=provider,
        model_type=operation,
        outputs=outputs,
        prices={"input": "0.2", "output": "0"},
    )
    feeds = await published(row)
    assert display(feeds, provider=provider)["public_prices"] is None
    entry = SimpleNamespace(
        checked=NOW, operation=operation, model_id="r", hints={}, prices=[]
    )
    feeds["registry"] = {offering_id(provider, False, MODEL): entry}
    detail = display(feeds, provider=provider)
    assert detail["public_prices"]["source"] == LABEL
    calc = ledger.calculator(None, MODEL, detail, operation, {}, None, NOW)
    assert calc.quote(1_000, 0) == Decimal("0.0002")
    assert bill(detail).quote(1_000, 100) is None


@pytest.mark.parametrize(
    "row",
    [
        rich(rates=[unit("input", "0.19")]),
        rich(multipliers=[{"when": {"batch": {"equals": 1}}, "factor": "0.5"}]),
        rich(
            multipliers=[
                {"when": {"batch": {"equals": True}}, "factor": {"unknown": "0.5"}}
            ]
        ),
        rich(
            multipliers=[
                {"when": {"batch": {"equals": True}}, "factor": "0.5", "region": "us"}
            ]
        ),
        rich(multipliers=[{"when": {"batch": {"equals": True}}, "factor": {}}]),
    ],
)
async def test_inconsistent_details_never_flatten_to_a_standard_price(row):
    assert display(OBSOLETE | await published(row))["public_prices"] is None


async def test_inclusive_context_rules_take_effect_at_the_exact_threshold():
    rules = [
        unit(
            "input",
            "0.19",
            overrides=[{"when": {"context": {"gte": 2000}}, "price": "1"}],
        ),
        unit(
            "output",
            "1.50",
            overrides=[{"when": {"context": {"gte": 2000}}, "price": "4"}],
        ),
    ]
    row = rich(
        rates=rules,
        multipliers=[
            {"when": {"service_tier": {"equals": "priority"}}, "factor": {"text": 2}}
        ],
    )
    detail = display(OBSOLETE | await published(row))
    assert detail["public_prices"]["source"] == LABEL
    assert bill(detail).calculate({"input": 1999, "output": 100}).amount == Decimal(
        "0.00052981"
    )
    assert bill(detail).calculate({"input": 2000, "output": 100}).amount == Decimal(
        "0.0024"
    )
    assert bill(detail, service_tier="priority").calculate(
        {"input": 2000, "output": 100}
    ).amount == Decimal("0.0048")


async def test_typed_tariffs_and_secondary_rate_sources_must_be_checked():
    secondary = "https://models.example/rates"
    row = listing(
        metadata_source=secondary,
        tariff={
            "currency": "USD",
            "rates": [
                unit("input", "0.19"),
                unit("output", "1.5"),
                {
                    "modality": "web_search",
                    "direction": "request",
                    "unit": "search",
                    "quantity": 1000,
                    "price": "5",
                    "source": secondary,
                },
            ],
            "multipliers": [],
        },
    )
    sources = [Publisher.source(NOW), Publisher.source(NOW - 120, secondary)]
    feeds = await published(row, checks=sources)
    detail = display(feeds)
    assert (
        detail["public_prices"]["expires"] == NOW - 120 + CONFIG.metadata_price_seconds
    )
    assert bill(detail).calculate(
        {"input": 10000, "output": 2000, "searches": 2}
    ).amount == Decimal("0.0149")
    sources[1]["stale"] = True
    fallback = display(OBSOLETE | await published(row, checks=sources))
    assert fallback["public_prices"] is None


@pytest.mark.parametrize(
    "fields",
    [
        {"tariff": {"rates": [unit("input", "2"), unit("output", "3")]}},
        {
            "tariff": {
                "rates": [unit("input", "0.19", minimum="1"), unit("output", "1.5")]
            }
        },
        {
            "tariff": {
                "rates": [unit("input", "0.19"), unit("output", "1.5")],
                "multipliers": [
                    {"when": {"region": {"equals": "eu"}}, "factor": "1.2"}
                ],
            }
        },
        {
            "tariff": {
                "rates": [unit("input", "0.19"), unit("output", "1.5")],
                "effective_until": "2026-12-01",
            }
        },
        {
            "tariff": {
                "rates": [unit("input", "0.19"), unit("output", "1.5")],
                "unknown": ["charge"],
            }
        },
        {"applied_rules": [{"batch": {"equals": True}}]},
        {"current_rates": [unit("input", "2")]},
        {
            "tariff": {"rates": [unit("input", "0.19"), unit("output", "1.5")]},
            "details": {"rates": [unit("input", "5")]},
        },
    ],
)
async def test_detailed_pricing_is_never_silently_ignored(fields):
    detail = display(OBSOLETE | await published(listing(**fields)))
    assert detail["public_prices"] is None


async def test_catalog_target_isolation_and_retirement_expiry():
    row = listing(status="deprecated", retirement="2026-12-02")
    midnight = int(datetime(2026, 12, 2, tzinfo=UTC).timestamp())
    feeds = await published(
        row, now=midnight - 1, checks=[Publisher.source(midnight - 100)]
    )
    detail = display(feeds, now=midnight - 1)
    assert detail["public_prices"]["expires"] == midnight
    assert display(feeds, now=midnight)["public_prices"] is None
    assert display(feeds, now=midnight)["catalog"]["status"] == "retired"
    assert display(feeds, now=midnight - 1)["catalog"]["status"] == "deprecated"
    feeds[LABEL].data["_index"]["origin"] = "https://other.example"
    assert display(feeds, now=midnight - 1)["catalog"] is None


async def test_only_the_catalog_can_supply_a_missing_priority_tier():
    row = listing(
        prices={
            "input": "1",
            "output": "2",
            "tiers": [{"above_tokens": 1000, "input": "2", "output": "4"}],
        }
    )
    feeds = await published(row)
    standard = {"rates": [rate("input", 7), rate("output", 9)]}
    feeds["genai-prices"] = feed(
        {KEY: [standard, {"tier": "priority", "rates": [rate("input", 1)]}]}
    )
    feeds["litellm"] = feed(
        {
            KEY: [
                standard,
                {"tier": "priority", "rates": [rate("input", 3), rate("output", 6)]},
            ]
        }
    )
    detail = display(feeds)
    usage = {"input": 2000, "output": 100}
    standard_bill = bill(detail).calculate(usage)
    assert standard_bill.amount == Decimal("0.0044")
    assert {r["source"] for r in standard_bill.details["lines"]} == {LABEL}
    priority = bill(detail, service_tier="priority").calculate(usage)
    assert priority.amount is None
    assert bill(detail).quote(2000, 100) == Decimal("0.0044")
    row["details"] = {
        "multipliers": [
            {"when": {"service_tier": {"equals": "priority"}}, "factor": "2"}
        ]
    }
    detail = display(feeds | await published(row))
    receipt = bill(detail, service_tier="priority").calculate(usage)
    assert receipt.amount == Decimal("0.0088")
    assert {r["source"] for r in receipt.details["lines"]} == {LABEL}


async def test_summary_and_secondary_audio_rates_cannot_disagree():
    row = rich(rates=[unit("input", "1", modality="audio")])
    row["prices"]["input_audio"] = "2"
    assert display(OBSOLETE | await published(row))["public_prices"] is None


async def test_stale_catalog_data_cannot_displace_fresh_limits_and_provider_hints():
    row = listing()
    feeds = await published(row)
    feeds["registry"] = {
        offering_id("cerebras", False, MODEL): SimpleNamespace(
            checked=NOW - 31 * 86400,
            operation="chat",
            model_id="r",
            hints={"context": 123},
            prices=[],
        )
    }
    assert display(feeds)["values"]["context"] == 262144
    assert display(feeds, native={"context": 8192})["values"]["context"] == 8192


async def test_native_standard_rates_do_not_mask_a_catalog_batch_offer():
    row = rich(multipliers=[{"when": {"batch": {"equals": True}}, "factor": "0.5"}])
    row["provider"] = "openai"
    detail = display(
        await published(row),
        provider="openai",
        native={"input_usd": 1, "output_usd": 2},
    )
    usage = {"input": 10_000, "output": 2000}
    assert bill(detail).calculate(usage).amount == Decimal("0.014")
    batch = ledger.calculator(None, MODEL, detail, "chat", {}, "openai_batch", NOW)
    assert batch.calculate(usage).amount == Decimal("0.00245")


async def test_openrouter_public_snapshot_cannot_fill_a_catalog_gap():
    external = feed({"x/y": {"input_usd": 6, "output_usd": 7}})
    row = listing("x/y", provider="openrouter")
    feeds = {"openrouter": external} | await published(row)
    detail = display(feeds, provider="openrouter", name="x/y")
    assert detail["sources"]["input_usd"] == LABEL
    assert bill(detail).quote(10_000, 2_000) == Decimal("0.0049")
    row.pop("prices")
    detail = display(feeds | await published(row), provider="openrouter", name="x/y")
    assert "input_usd" not in detail["values"]
    assert bill(detail).quote(10_000, 2_000) is None


def wardn(*rates, **fields):
    return listing(
        tariff={
            "currency": "USD",
            "rates": list(rates),
            "multipliers": [],
            "notes": [],
        },
        **fields,
    )


async def test_usd_tariff_works_until_its_exact_deadline():
    row = wardn(
        unit("input", "0.19"), unit("output", "1.5"), valid_until="2026-12-01T12:01:00Z"
    )
    feeds = await published(row)
    detail = display(feeds)
    assert bill(detail).quote(10000, 2000) == Decimal("0.0049")
    assert detail["public_prices"]["expires"] == NOW + 60
    assert not price_book(None, detail, NOW + 60)
    assert display(feeds, now=NOW + 60)["public_prices"] is None
    row["tariff"]["currency"] = "EUR"
    assert display(await published(row))["public_prices"] is None


async def test_input_only_embedding_without_token_summary_is_scoped_to_embeddings():
    row = wardn(
        unit("input", "0.13"),
        provider="openai",
        model_type="embedding",
        outputs=["embedding"],
        prices=None,
    )
    feeds = await published(row)
    assert display(feeds, provider="openai")["public_prices"] is None
    entry = SimpleNamespace(
        checked=NOW, operation="embedding", model_id="r", hints={}, prices=[]
    )
    feeds["registry"] = {offering_id("openai", False, MODEL): entry}
    detail = display(feeds, provider="openai")
    assert detail["public_prices"]["source"] == LABEL
    calc = ledger.calculator(None, MODEL, detail, "embedding", {}, None, NOW)
    assert calc.quote(1000, 0) == Decimal("0.00013")
    assert bill(detail).quote(1000, 100) is None


async def test_public_ttl_rates_never_invent_a_cache_duration():
    row = wardn(
        unit(
            "input",
            "0.19",
            cache={"read": "0.05", "write": {"5m": "0.25", "1h": "0.5"}},
        ),
        unit("output", "1.50"),
        prices={"input": "0.19", "output": "1.5", "cache_read": "0.05"},
    )
    detail = display(await published(row))
    assert bill(detail).calculate(
        {"input": 1000, "output": 10, "cache_read": 100}
    ).amount == Decimal("0.000191")
    partial = bill(detail).calculate({"input": 1000, "output": 10, "cache_write": 100})
    assert partial.state == "partial"
    assert partial.amount == Decimal("0.000186")
    assert partial.details["reason"] == "Missing text cache write rate"
    assert not any(
        line["item"] == "text cache write" for line in partial.details["lines"]
    )


async def test_wardn_tier_overrides_replace_standard_rates():
    batch = {"batch": {"equals": True}}
    fast = {"service_tier": {"equals": "fast"}}
    row = wardn(
        unit(
            "input",
            "0.19",
            overrides=[
                {"when": batch, "price": "0.11", "replace_cache": True, "cache": {}},
                {"when": fast, "price": "0.35"},
            ],
        ),
        unit(
            "output",
            "1.5",
            overrides=[{"when": batch, "price": "0.6"}, {"when": fast, "price": "2.1"}],
        ),
    )
    detail = display(await published(row))
    usage = {"input": 10000, "output": 2000}
    assert bill(detail).calculate(usage).amount == Decimal("0.0049")
    assert bill(detail, service_tier="fast").calculate(usage).amount == Decimal(
        "0.0077"
    )
    batch_bill = ledger.calculator(None, MODEL, detail, "chat", {}, "openai_batch", NOW)
    assert batch_bill.calculate(usage).amount == Decimal("0.0023")


async def test_old_snapshots_never_supply_missing_public_rates():
    assert display(OBSOLETE)["public_prices"] is None
    assert bill(display(OBSOLETE)).quote(1000, 1000) is None
    detail = display(
        {"openrouter": feed({"x/y": {"input_usd": 8, "output_usd": 9}})},
        provider="openrouter",
        name="x/y",
    )
    assert "input_usd" not in detail["values"]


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


@pytest.mark.parametrize(
    "fields",
    [
        {"pricing_status": "variable"},
        {"pricing_status": "unknown"},
        {"has_rates": False},
        {"valid_until": "2026-12-18T00:00:00"},
        {"valid_until": "not-a-time"},
        {"missing_components": ["text_output"]},
    ],
)
async def test_uncertain_or_expired_tariff_keeps_only_metadata(fields):
    row = listing(**fields)
    detail = display(await published(row))
    assert detail["catalog"]["status"] == "preview"
    assert detail["public_prices"] is None


async def test_image_fee_is_per_image_and_never_per_token():
    row = wardn(
        unit("input", "0.19"),
        unit("output", "1.5"),
        unit("input", "0.02", modality="image", unit="image", quantity=1),
    )
    detail = display(await published(row))
    image = {"type": "image_url", "image_url": {"url": "https://example.org/image.png"}}
    calc = bill(detail, messages=[{"role": "user", "content": [image, image]}])
    assert calc.calculate({"input": 10000, "output": 2000}).amount == Decimal("0.0449")
    row["tariff"]["rates"][-1]["quantity"] = 10
    assert display(await published(row))["public_prices"] is None


async def test_typed_context_override_inherits_cache_unless_replaced():
    row = wardn(
        unit(
            "input",
            "1",
            cache={"read": "0.1"},
            overrides=[
                {"when": {"context": {"gt": 1000}}, "price": "3"},
                {
                    "when": {"context": {"gt": 2000}},
                    "price": "5",
                    "replace_cache": True,
                    "cache": {"read": "0.5"},
                },
            ],
        ),
        unit(
            "output",
            "2",
            overrides=[
                {
                    "when": {"context": {"gt": 1000}},
                    "price": "4",
                    "replace_reasoning": True,
                }
            ],
        ),
        prices={"input": "1", "output": "2", "cache_read": "0.1"},
    )
    detail = display(await published(row))
    calc = bill(detail)
    assert calc.calculate(
        {"input": 2000, "cache_read": 1000, "output": 10}
    ).amount == Decimal("0.00314")
    assert calc.calculate(
        {"input": 2001, "cache_read": 1000, "output": 10}
    ).amount == Decimal("0.005545")


async def test_catalog_variable_rate_needs_the_same_unit_and_direction():
    row = listing()
    entry = SimpleNamespace(
        checked=NOW,
        operation="chat",
        model_id="r",
        hints={},
        prices=[{"variable": True, "direction": "output"}],
    )
    registry = {"registry": {offering_id("cerebras", False, MODEL): entry}}
    assert display(registry | await published(row))["public_prices"] is None
    row["prices"]["tiers"] = [{"above_tokens": 100, "input": "2", "output": "3"}]
    result = display(registry | await published(row))
    assert bill(result).quote(101, 1) == Decimal("0.000205")
    entry.prices = [{"variable": True, "direction": "cache_read"}]
    assert display(registry | await published(row))["public_prices"] is None


async def test_time_resolved_rates_replace_original_rates_only_until_the_next_boundary():
    row = wardn(
        unit(
            "input",
            "1",
            overrides=[{"when": {"date": {"gte": "2026-12-01"}}, "price": "0.19"}],
        ),
        unit("output", "1.5"),
        valid_until="2026-12-01T12:01:00Z",
        current_rates=[unit("input", "0.19"), unit("output", "1.5")],
        applied_rules=[{"date": {"gte": "2026-12-01"}}],
    )
    feeds = await published(row)
    detail = display(feeds)
    assert bill(detail).quote(10_000, 2000) == Decimal("0.0049")
    assert bill(detail, service_tier="priority").quote(10_000, 2000) is None
    assert not price_book(None, detail, NOW + 60)
    assert display(feeds, now=NOW + 60)["public_prices"] is None
    for fields in (
        {"valid_until": None},
        {"current_rates": []},
        {"current_rates": [unit("input", "3")]},
        {"applied_rules": [{"context": {"gt": 100}}]},
        {"applied_rules": [{"any": [{"batch": {"equals": True}}]}]},
    ):
        assert display(await published({**row, **fields}))["public_prices"] is None


@pytest.mark.parametrize("tier", ["fast", "batch"])
async def test_context_and_tier_prices_need_an_explicit_combined_rate(tier):
    context = {"context": {"gt": 1000}}
    batch = tier == "batch"
    selector = (
        {"batch": {"equals": True}} if batch else {"service_tier": {"equals": tier}}
    )
    row = wardn(
        unit(
            "input",
            "1",
            overrides=[
                {"when": context, "price": "3"},
                {"when": selector, "price": "4"},
            ],
        ),
        unit(
            "output",
            "2",
            overrides=[
                {"when": selector, "price": "5"},
                {"when": context, "price": "7"},
            ],
        ),
        prices=None,
    )

    def selected(detail):
        if batch:
            return ledger.calculator(
                None, MODEL, detail, "chat", {}, "openai_batch", NOW
            )
        return bill(detail, service_tier=tier)

    detail = display(await published(row))
    usage = {"input": 1001, "output": 100}
    assert bill(detail).calculate(usage).amount == Decimal("0.003703")
    variant = selected(detail)
    assert variant.quote(1000, 100) == Decimal("0.0045")
    assert variant.quote(1001, 100) is None
    assert variant.calculate(usage).amount is None

    for charge, price in zip(row["tariff"]["rates"], ("6", "9"), strict=True):
        charge["overrides"].append({"when": {**context, **selector}, "price": price})
    combined = selected(display(await published(row)))
    assert combined.quote(1001, 100) == Decimal("0.006906")
    assert combined.calculate(usage).amount == Decimal("0.006906")


async def test_batch_cache_override_runs_before_the_tier_multiplier():
    batch = {"batch": {"equals": True}}
    row = wardn(
        unit(
            "input",
            "1",
            cache={"read": "0.1"},
            overrides=[{"when": batch, "cache": {"read": "0.04"}}],
        ),
        unit("output", "2"),
        prices={"input": "1", "output": "2", "cache_read": "0.1"},
    )
    row["tariff"]["multipliers"] = [{"when": batch, "factor": {"text": "0.5"}}]
    detail = display(await published(row))
    usage = {"input": 1000, "cache_read": 500, "output": 100}
    assert bill(detail).calculate(usage).amount == Decimal("0.00075")
    assert ledger.calculator(
        None, MODEL, detail, "chat", {}, "openai_batch", NOW
    ).calculate(usage).amount == Decimal("0.00036")


async def test_global_catalog_prices_are_never_assumed_for_regional_requests():
    row = wardn(
        unit("input", "0.19", cache={"write": {"30m": "1", "12h": "2"}}),
        unit("output", "1.5"),
    )
    row["tariff"]["multipliers"] = [
        {"when": {"not": {"region": {"equals": "global"}}}, "factor": {"text": "1.1"}},
        {"when": {"region": {"in": ["us", "eu"]}}, "factor": {"text": "1.2"}},
        {"when": {"region": {"equals": "us"}}, "factor": {"text": "1.1"}},
        {"when": {"region": {"equals": "ap-south-1"}}, "factor": "1.3"},
        {"when": {"region": {"in": ["eu", "us", "ap-south-1"]}}, "factor": "1.2"},
    ]
    detail = display(await published(row))
    assert bill(detail).quote(10000, 2000) == Decimal("0.0049")
    assert bill(detail, region="us").quote(10000, 2000) is None
    assert bill(detail, inference_geo="us").quote(10000, 2000) is None
    row["tariff"]["multipliers"][0]["when"] = {"region": {"equals": "global"}}
    assert display(await published(row))["public_prices"] is None


@pytest.mark.parametrize(
    (
        "operation",
        "protocol",
        "medium",
        "side",
        "basis",
        "quantity",
        "usd",
        "usage",
        "expected",
    ),
    [
        (
            "image",
            "openai_images",
            "image",
            "output",
            "image",
            1,
            "0.04",
            {"images": 2},
            "0.08",
        ),
        (
            "video",
            "openrouter_video",
            "video",
            "output",
            "second",
            1,
            "0.11",
            {"seconds": 6},
            "0.66",
        ),
        (
            "transcription",
            "transcription",
            "audio",
            "input",
            "minute",
            1,
            "0.006",
            {"seconds": 30},
            "0.003",
        ),
        (
            "speech",
            "speech",
            "text",
            "input",
            "character",
            1000000,
            "12",
            {"characters": 500},
            "0.006",
        ),
    ],
)
async def test_fixed_media_prices_require_the_installed_operation_and_real_counter(
    operation, protocol, medium, side, basis, quantity, usd, usage, expected
):
    rate_row = unit(side, usd, modality=medium, unit=basis, quantity=quantity)
    row = wardn(rate_row, model_type=operation, outputs=[operation], prices=None)
    entry = SimpleNamespace(
        checked=NOW, operation=operation, model_id="r", hints={}, prices=[]
    )
    registry = {"registry": {offering_id("cerebras", False, MODEL): entry}}
    detail = display(registry | await published(row))
    assert detail["public_prices"]["operation"] == operation
    assert "input_usd" not in detail["values"]
    gateway_operation = "audio" if operation == "speech" else operation
    calc = ledger.calculator(None, MODEL, detail, gateway_operation, {}, protocol, NOW)
    receipt = calc.calculate(usage)
    assert receipt.state == "estimated"
    assert receipt.amount == Decimal(expected)
    assert receipt.details["lines"][0]["unit"] == basis
    assert calc.calculate({}).state == "unknown"
    assert not bill(detail).rates
    row["tariff"]["rates"][0]["minimum"] = "10"
    assert display(registry | await published(row))["public_prices"] is None


@pytest.mark.parametrize("field", ["pricing_status", "has_rates"])
async def test_an_undeclared_price_status_is_not_a_confirmed_tariff(field):
    row = wardn(unit("input", "0.19"), unit("output", "1.5"))
    del row[field]
    detail = display(await published(row))
    assert detail["catalog"]["status"] == "preview"
    assert detail["public_prices"] is None


async def test_primary_tier_multiplier_does_not_change_a_secondary_charge():
    secondary = "https://models.example/search"
    row = wardn(
        unit("input", "0.19"),
        unit("output", "1.5"),
        {
            "modality": "web_search",
            "direction": "request",
            "unit": "search",
            "quantity": 1000,
            "price": "5",
            "source": secondary,
        },
    )
    row["tariff"]["multipliers"] = [
        {"when": {"service_tier": {"equals": "priority"}}, "factor": "2"}
    ]
    checks = [Publisher.source(NOW), Publisher.source(NOW, secondary)]
    detail = display(await published(row, checks=checks))
    usage = {"input": 10000, "output": 2000, "searches": 2}
    assert bill(detail).calculate(usage).amount == Decimal("0.0149")
    assert bill(detail, service_tier="priority").calculate(usage).amount == Decimal(
        "0.0198"
    )


@pytest.mark.parametrize(
    ("basis", "allowance"),
    [("search", "included_monthly"), ("grounded_prompt", "included_daily")],
)
async def test_storage_and_search_allowances_are_not_per_request_token_charges(
    basis, allowance
):
    cache = {"read": "0.01", "write": "0.1"}
    row = wardn(
        unit("input", "0.1", cache={**cache, "storage": "1", "explicit": cache}),
        unit("output", "0.4"),
        *[
            {
                "modality": name,
                "direction": "request",
                "unit": basis,
                "quantity": 1000,
                "price": "14",
                allowance: 5000,
            }
            for name in ("web_search", "maps_search")
        ],
        provider="gemini",
        prices={
            "input": "0.1",
            "output": "0.4",
            "cache_read": "0.01",
            "cache_write": "0.1",
        },
    )
    detail = display(await published(row), provider="gemini")
    usage = {"input": 10000, "cache_read": 1000, "output": 2000}
    plain = bill(detail).calculate(usage)
    assert plain.state == "estimated"
    assert plain.amount == Decimal("0.00171")
    searched = bill(detail).calculate({**usage, "searches": 1})
    assert searched.state == "partial"
    assert searched.amount == plain.amount
    assert "web_search" in searched.details["reason"]
    # Without the cache kind, different rates make the charge ambiguous.
    cache["read"] = "0.02"
    assert display(await published(row), provider="gemini")["public_prices"] is None


async def test_current_schedule_does_not_reapply_a_rates_own_timed_multiplier():
    clock = {"date": {"gte": "2026-12-01"}}
    batch = {"batch": {"equals": True}}
    rules = [{"when": clock, "factor": "2"}, {"when": batch, "factor": "0.5"}]
    row = wardn(
        unit("input", "0.1", multipliers=rules),
        unit("output", "1.5"),
        valid_until="2026-12-01T12:01:00Z",
        current_rates=[
            unit("input", "0.2", multipliers=rules),
            unit("output", "1.5"),
        ],
        prices={"input": "0.2", "output": "1.5"},
        applied_rules=[clock],
    )
    detail = display(await published(row))
    assert bill(detail).quote(10000, 2000) == Decimal("0.005")
    batch_bill = ledger.calculator(None, MODEL, detail, "chat", {}, "openai_batch", NOW)
    assert batch_bill.quote(10000, 2000) is None
    rules.append({"when": {"context": {"gt": 1000}}, "factor": "3"})
    assert display(await published(row))["public_prices"] is None


async def test_resolved_clock_price_covers_only_its_matching_variable_charge():
    # A checked-in off-peak rate is variable. Wardn has resolved this hour's
    # input price. Other units and directions still need their own schedule.
    when = {
        "utc_days": {"in": ["tue"]},
        "all": [{"utc_hours": {"gte": "12:00"}}, {"utc_hours": {"lt": "13:00"}}],
    }
    row = wardn(
        unit("input", "0.1", overrides=[{"when": when, "price": "0.2"}]),
        unit("output", "1"),
        prices={"input": "0.2", "output": "1"},
        current_rates=[unit("input", "0.2"), unit("output", "1")],
        valid_until="2026-12-01T13:00:00Z",
        applied_rules=[when],
    )
    entry = SimpleNamespace(
        checked=NOW,
        operation="chat",
        model_id="r",
        hints={},
        prices=[{"direction": "input", "variable": True}],
    )
    feeds = await published(row)
    feeds["registry"] = {offering_id("cerebras", False, MODEL): entry}
    detail = display(feeds)
    assert bill(detail).quote(10000, 2000) == Decimal("0.004")
    assert detail["public_prices"]["expires"] == NOW + 3600
    assert not price_book(None, detail, NOW + 3600)
    entry.prices = [{"direction": "input", "variable": True, "unit": "character"}]
    assert display(feeds)["public_prices"] is None
    entry.prices = [{"direction": "output", "variable": True}]
    assert display(feeds)["public_prices"] is None
    entry.prices = [{"direction": "input", "variable": True}]
    for change in (
        {"when": when, "cache": {"read": "0.03"}},
        {"when": {**when, "context": {"gt": 5000}}, "price": "0.4"},
    ):
        row["tariff"]["rates"][0]["overrides"] = [change]
        other = await published(row)
        assert display({**feeds, **other})["public_prices"] is None

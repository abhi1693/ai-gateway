"""Prices from the public catalog must be complete and operation-specific."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from catalog_sync import catalog_client
from costs import ledger
from costs.rates import price_book
from model_registry.schema import offering_id
from price_feeds.rates import rate
from test_model_catalog_sync import CONFIG, LABEL, MODEL, ORIGIN, Publisher, listing
from test_price_feeds import feed, info

NOW = int(datetime(2026, 12, 1, 12, tzinfo=UTC).timestamp())
KEY = "cerebras/" + MODEL
FALLBACK = {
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


async def test_public_catalog_precedes_other_feeds_and_flat_registry_prices():
    feeds = FALLBACK | await published(rich())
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
    result = display(FALLBACK | await published(row))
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
                unit("input", "0.19", cache={"write": {"5m": "1", "1h": "2"}}),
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
async def test_unusable_rate_uses_an_entire_fallback_table(row):
    detail = display(FALLBACK | await published(row))
    assert detail["public_prices"]["source"] == "models.dev"
    assert bill(detail).calculate({"input": 1000, "output": 1000}).amount == Decimal(
        "0.016"
    )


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
    detail = display(FALLBACK | await published(row, checks=fresh))
    assert detail["public_prices"]["source"] == "models.dev"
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


async def test_fallback_batch_rate_has_its_own_provenance_and_expiry():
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
    assert charge.amount == Decimal("0.014")
    assert {r["source"] for r in charge.details["lines"]} == {"genai-prices"}
    expires = NOW - 600 + CONFIG.metadata_price_seconds
    assert expires in detail["expires"]
    assert {r["source"] for r in price_book(None, detail, expires)} == {LABEL}


async def test_an_explicitly_stale_index_invalidates_active_rates():
    feeds = await published(listing(), checks=[Publisher.source(NOW - 60, stale=True)])
    detail = display(FALLBACK | feeds)
    assert detail["catalog"] is None
    assert detail["public_prices"]["source"] == "models.dev"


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
    assert (
        display(FALLBACK | await published(row))["public_prices"]["source"]
        == "models.dev"
    )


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
    detail = display(FALLBACK | await published(row))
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
    fallback = display(FALLBACK | await published(row, checks=sources))
    assert fallback["public_prices"]["source"] == "models.dev"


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
    detail = display(FALLBACK | await published(listing(**fields)))
    assert detail["public_prices"]["source"] == "models.dev"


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


async def test_a_missing_priority_tier_falls_back_without_mixing_sources_or_billing_partial_data():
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
    assert priority.amount == Decimal("0.0066")
    assert {r["source"] for r in priority.details["lines"]} == {"litellm"}
    assert bill(detail).quote(2000, 100) == Decimal("0.0066")
    # A later complete catalog publication replaces the fallback tier as well.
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
    assert (
        display(FALLBACK | await published(row))["public_prices"]["source"]
        == "models.dev"
    )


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


async def test_openrouter_reference_feed_only_fills_an_uncovered_catalog_rate():
    external = feed({"x/y": {"input_usd": 6, "output_usd": 7}})
    row = listing("x/y", provider="openrouter")
    feeds = {"openrouter": external} | await published(row)
    detail = display(feeds, provider="openrouter", name="x/y")
    assert detail["sources"]["input_usd"] == LABEL
    assert bill(detail).quote(10_000, 2_000) == Decimal("0.0049")
    row.pop("prices")
    detail = display(feeds | await published(row), provider="openrouter", name="x/y")
    assert detail["sources"]["input_usd"] == "OpenRouter"
    assert bill(detail).quote(10_000, 2_000) == Decimal("0.074")

"""Reject ambiguous public prices while retaining unrelated model quotes."""

from decimal import Decimal

import pytest
from price_feeds import FEEDS, select_prices
from price_feeds.rates import collect, rate
from test_portkey import card, custom
from test_price_feeds import BASE, NOW, calc, dataset, feed, model


def test_genai_distinguishes_reasoning_and_media_from_plain_tokens():
    prices = {
        **BASE,
        "input_audio_tokens": 5,
        "output_reasoning_tokens": 20,
        "storage_searches": 2,
    }
    data = dataset(model(prices=prices))
    data["units"].update(
        {
            "input_audio_tokens": {
                "per": 1_000_000,
                "dimensions": {
                    "family": "tokens",
                    "direction": "input",
                    "modality": "audio",
                },
            },
            "output_reasoning_tokens": {
                "per": 1_000_000,
                "dimensions": {
                    "family": "tokens",
                    "direction": "output",
                    "token_type": "reasoning",
                },
            },
            "storage_searches": {
                "per": 1000,
                "dimensions": {"family": "tool_calls", "tool_type": "storage_search"},
            },
        }
    )
    parsed = FEEDS["genai-prices"].parse(data)
    assert parsed["openai/m"][0]["rates"] == [
        rate("input", 2),
        rate("output", 10),
        rate("input", 5, "audio"),
        rate("output", 20, "reasoning"),
    ]
    data["units"]["output_reasoning_tokens"]["price_key"] = "output_mtok"
    with pytest.raises(ValueError, match="Ambiguous unit"):
        FEEDS["genai-prices"].parse(data)


@pytest.mark.parametrize("start", ["12:00:00+02:00", "12:00:00.001Z", "14:00:00Z"])
def test_genai_drops_model_with_invalid_utc_schedule(start):
    window = {"start_time": start, "end_time": "14:00:00Z"}
    scheduled = {"prices": BASE, "constraint": window}
    data = dataset(
        model("conditional-only", [scheduled]),
        model("invalid-window", [{"prices": BASE}, scheduled]),
        model(),
    )
    assert FEEDS["genai-prices"].parse(data).keys() == {"openai/m"}


def test_variable_output_price_follows_schedule_and_expires_at_boundary():
    prices = [
        {"prices": BASE},
        {
            "prices": {**BASE, "output_mtok": 20},
            "constraint": {"start_time": "12:00Z", "end_time": "13:00Z"},
        },
    ]
    source = "genai-prices"
    feeds = {source: feed(FEEDS[source].parse(dataset(model(prices=prices))))}
    reviewed = [{"direction": "output", "variable": True}]
    selected = select_prices(feeds, "openai/m", NOW, 86400, reviewed)
    assert selected["expires"] == NOW + 3600
    assert calc(feeds).quote(100, 1) == Decimal("0.00022")
    assert calc(feeds, NOW + 3600).quote(100, 1) == Decimal("0.00021")


def test_genai_unknown_units_and_invalid_thresholds_do_not_fall_back_to_flat_rates():
    def tiered(*thresholds):
        return {
            **BASE,
            "input_mtok": {
                "base": 1,
                "tiers": [{"start": start, "price": 3} for start in thresholds],
            },
        }

    data = dataset(
        model("unrecognized", {**BASE, "compute": 1}),
        model("selector", {**BASE, "input_mtok": {"base": 1, "limit": 20}}),
        model("oversize", {**BASE, "input_mtok": 10**9 + 1}),
        model("unordered", tiered(5, 5)),
        model("excess", tiered(*range(1, 18))),
        model("limit", tiered(*range(1, 17))),
    )
    data["units"]["compute"] = {"dimensions": {"family": "compute"}}
    parsed = FEEDS["genai-prices"].parse(data)
    assert parsed.keys() == {"openai/limit"}
    assert rate("input", 3, min_context=17) in parsed["openai/limit"][0]["rates"]


def test_genai_ignores_batch_service_tier_and_unknown_conditions():
    variants = [
        {"when": {"service_tier": "batch"}, "prices": BASE},
        {"when": {"region": "global"}, "prices": BASE},
        {"when": {"service_tier": "fast"}, "prices": {}},
    ]
    data = dataset(model(price_variants=variants))
    parsed = FEEDS["genai-prices"].parse(data)
    assert parsed["openai/m"] == [{"rates": [rate("input", 2), rate("output", 10)]}]


def test_expansion_limit_counts_distinct_model_names():
    table = [{"rates": [rate("input", 2), rate("output", 10)]}]
    aliases = [("openai", f"m-{i}", table) for i in range(50_000)]
    assert len(collect([*aliases, aliases[0]])) == 50_000
    with pytest.raises(ValueError, match="Oversized price table"):
        collect([*aliases, ("openai", "one-more", table)])


def test_llm_prices_requires_complete_consistent_pairs_and_supported_units():
    base = {"vendor": "openai", "input": 1, "output": 2}
    low = {**base, "id": "dual", "name": "Dual ≤2k"}
    high = {**base, "id": "dual-2k", "name": "Dual >2k"}
    prices = [
        low,
        high,
        {**low, "output": 5},
        {**low, "id": "incomplete"},
        {**high, "id": "incomplete-2k", "output": None},
        {**high, "id": "wrong-suffix-4k"},
        {**base, "id": "image", "name": "Model image tokens"},
        {**base, "id": "invalid", "output": -1},
        {**base, "id": "unknown", "vendor": "other"},
        {**base, "id": "m"},
    ]
    assert FEEDS["llm-prices"].parse({"prices": prices}).keys() == {"openai/m"}


def test_portkey_rejects_broken_rates_and_conflicting_context_selectors():
    basic = card(0.0001, 0.0002)

    def mapped(name):
        spec = custom({"context_tiers": {"lte-1k": basic}})
        spec["context_tier_map"] = {"0": name}
        return {**basic, "custom_pricing": spec}

    data = {
        "m": basic,
        "empty": {"pricing_config": {"pay_as_you_go": []}},
        "unknown": mapped("short"),
        "wrong-size": mapped("lte-2k"),
        "nested-lte-2k": mapped("lte-1k"),
        "nested-gt-2k": mapped("lte-1k"),
    }
    assert FEEDS["portkey-openai"].parse(data).keys() == {"openai/m"}


def test_litellm_does_not_treat_embedding_rates_as_chat():
    item = {
        "litellm_provider": "openai",
        "input_cost_per_token": 0.000001,
        "output_cost_per_token": 0.000002,
    }
    data = {"m": {**item, "mode": "chat"}, "embed": {**item, "mode": "embedding"}}
    assert FEEDS["litellm"].parse(data).keys() == {"openai/m"}

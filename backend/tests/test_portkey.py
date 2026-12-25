"""Portkey prices and billing scopes. All amounts and model names are synthetic."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from costs import ledger
from model_registry.schema import offering_id
from price_feeds import FEEDS, portkey
from providers import BUILTINS
from test_price_feeds import NOW, calc, feed, info


def card(in_cents, out_cents, **extra):
    return {
        "pricing_config": {
            "pay_as_you_go": {
                "request_token": {"price": in_cents},
                "response_token": {"price": out_cents},
                **extra,
            }
        }
    }


def custom(standard, **modes):
    return {
        "regions": {"default": {"execution_modes": {"standard": standard, **modes}}}
    }


def parsed(provider, body):
    source = "portkey-" + provider
    return {source: feed(FEEDS[source].parse(body))}


def test_provider_files_scope_and_input_only_decisions():
    assert set(portkey.PROVIDERS) <= {p.id for p in BUILTINS if not p.local}
    assert (
        FEEDS["portkey-openrouter"].url
        == "https://configs.portkey.ai/pricing/openrouter.json"
    )
    assert (
        FEEDS["portkey-typesafe"].url
        == "https://configs.portkey.ai/pricing/typesafe.json"
    )
    feeds = parsed("typesafe", {"m": card(0.000004, 0)})
    data = info(feeds, provider="typesafe")
    p = ledger.calculator(None, "m", data, "decision", {}, None, NOW)
    assert p.quote(100, 0) == Decimal("0.000004")
    result = p.calculate({"decision_input": 100})
    assert result.state == "estimated"
    assert result.amount == Decimal("0.000004")
    assert not info(feeds, provider="openrouter", name="typesafe/m")["public_prices"]


def test_openrouter_explicit_free_media_reasoning_and_search_units():
    usage = {
        "input": 100,
        "audio_input": 10,
        "image_input": 20,
        "output": 40,
        "reasoning": 15,
        "searches": 2,
    }
    body = {
        "vendor/m": card(
            0.0001,
            0.0002,
            request_audio_token={"price": 0.0003},
            request_image_token={"price": 0.0004},
            reasoning_token={"price": 0.0005},
            additional_units={"web_search": {"price": 1.5}},
        ),
        "vendor/free:free": card(0, 0),
        "vendor/unpriced": card(0, 0),
        "default": card(0.5, 0.5),
    }
    feeds = parsed("openrouter", body)

    def billing(model):
        detail = info(feeds, provider="openrouter", name=model)
        return ledger.calculator(None, model, detail, "chat", {}, None, NOW)

    result = billing("vendor/m").calculate(usage)
    # 70 text + 10 audio + 20 image inputs and 25 text + 15 reasoning outputs.
    assert result.state == "estimated"
    assert result.amount == Decimal("0.030305")
    assert {line["source"] for line in result.details["lines"]} == {
        "portkey-openrouter"
    }
    assert (
        billing("vendor/free:free").calculate({"input": 20, "output": 10}).state
        == "free"
    )
    assert billing("vendor/unpriced").quote(100, 50) is None
    assert not info(feeds, provider="openrouter", name="m")["public_prices"]
    assert not info(feeds, provider="openai", name="vendor/m")["public_prices"]
    feeds["openrouter"] = feed({"vendor/m": {"input_usd": 5, "output_usd": 6}})
    assert billing("vendor/m").quote(100, 50) == Decimal("0.0008")


@pytest.mark.parametrize(
    ("low", "high", "limit"), [("lt-1k", "gte-1k", 999), ("lte-1k", "gt-1k", 1000)]
)
def test_context_boundary_modes_and_missing_high_priority(low, high, limit):
    base = card(0.0001, 0.0002)
    high_card = card(0.0003, 0.0004)
    spec = custom(
        {"context_tiers": {low: base, high: high_card}},
        priority={"context_tiers": {low: card(0.0005, 0.0006)}},
        batch={"context_tiers": {low: card(0, 0), high: card(0, 0)}},
    )
    spec["context_tier_map"] = {"0": low, "1000": high}
    data = parsed("openai", {"m": {**base, "custom_pricing": spec}})
    assert not info(data)["values"]
    normal = calc(data, service_tier="default")
    assert normal.quote(limit, 1) == Decimal(limit + 2) / 1_000_000
    assert normal.quote(limit + 1, 1) == Decimal(3 * (limit + 1) + 4) / 1_000_000
    assert calc(data).quote(limit, 1) == Decimal(5 * limit + 6) / 1_000_000
    priority = calc(data, service_tier="priority")
    assert priority.quote(limit + 1, 1) is None
    assert priority.calculate({"input": limit + 1, "output": 1}).state == "unknown"
    assert all(r.get("tier") != "batch" for r in priority.rates)
    spec["context_tier_map"]["1000"] = "unknown"
    assert not parsed("openai", {"m": {**base, "custom_pricing": spec}})[
        "portkey-openai"
    ].data


def test_invalid_optional_execution_mode_preserves_standard_price():
    base = card(0.0001, 0.0002)
    incomplete_priority = {
        "pricing_config": {"pay_as_you_go": {"request_token": {"price": 0.0003}}}
    }
    row = {**base, "custom_pricing": custom(base, priority=incomplete_priority)}
    prices = FEEDS["portkey-openai"].parse({"m": row})
    standard = FEEDS["portkey-openai"].parse(
        {"m": {**base, "custom_pricing": custom(base)}}
    )
    assert prices["openai/m"] == standard["openai/m"]


def test_paired_execution_modes_do_not_mix_schedules():
    def row(standard, flex):
        base = card(standard, standard)
        return {**base, "custom_pricing": custom(base, flex=card(flex, flex))}

    feeds = parsed(
        "gemini", {"m-lte-2k": row(0.0002, 0.0001), "m-gt-2k": row(0.0006, 0.0003)}
    )
    detail = info(feeds, provider="gemini")
    p = ledger.calculator(
        None, "m", detail, "chat", {"service_tier": "flex"}, None, NOW
    )
    assert p.quote(2000, 1) == Decimal("0.002001")
    assert p.quote(2001, 1) == Decimal("0.006006")


def test_only_fireworks_serverless_prefix_matches_short_ids():
    body = {
        "m": card(0.0001, 0.0002),
        "16b": card(0.0001, 0.0005),
        "owner/m": card(0.0002, 0.0003),
    }
    data = FEEDS["portkey-fireworks"].parse(body)
    assert data["fireworks/accounts/fireworks/models/m"] == data["fireworks/m"]
    assert "fireworks/accounts/private/models/m" not in data
    assert "fireworks/accounts/fireworks/models/owner/m" not in data
    assert "fireworks/accounts/fireworks/models/16b" not in data
    assert "fireworks/16b" not in data


def test_image_tokens_require_image_operation_and_breakdown():
    fields = {
        "request_text_token": {"price": 0.0001},
        "request_image_token": {"price": 0.0002},
        "response_image_token": {"price": 0.0005},
        "cached_image_input_token": {"price": 0.00005},
        "cache_read_image_input_token": {"price": 0.00005},
    }
    body = {"m": {"pricing_config": {"pay_as_you_go": fields}}}
    feeds = parsed("openai", body)
    assert not info(feeds)["public_prices"]
    entry = SimpleNamespace(
        prices=[], operation="image", checked=NOW, hints={}, model_id="id"
    )
    feeds["registry"] = {offering_id("openai", False, "m"): entry}
    detail = info(feeds)
    p = ledger.calculator(None, "m", detail, "image", {}, "openai_images", NOW)
    assert p.quote(300, 0) is None
    assert p.calculate({"images": 1}).state == "unknown"
    receipt = p.calculate(
        {
            "input": 300,
            "output": 500,
            "image_input": 200,
            "image_output": 500,
            "images": 1,
            "cache_read": 20,
            "image_cached": 20,
        }
    )
    assert receipt.state == "estimated"
    assert receipt.amount == Decimal("0.00297")
    fields["cached_image_input_token"]["price"] = 1
    assert not FEEDS["portkey-openai"].parse(body)

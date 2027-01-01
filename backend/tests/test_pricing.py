"""Provider billing evidence, dated rates and conservative admission quotes."""

import json
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from catalog_sync import public_models
from costs import ledger
from costs.catalog import catalog_pricing
from costs.pricing import Pricing, conditions, decimal, price_book, usd
from model_registry.schema import Price
from observability.usage import Usage
from protocols.chat_output import capture_usage
from pydantic import ValidationError


def rate(
    direction, amount, medium="text", unit="token", *, source="Registry", **selectors
):
    return dict(
        direction=direction,
        medium=medium,
        unit=unit,
        usd=amount,
        source=source,
        **selectors,
    )


TEXT = [rate("input", 2), rate("output", 10)]
TODAY = "2026-12-20"


def calc(*rates, op="chat", provider="openai", channel="api", **options):
    return Pricing(channel, provider, op, list(rates), options, TODAY)


@pytest.mark.parametrize("limit", [None, False, -1])
def test_unknown_or_invalid_bounds_cannot_be_quoted_as_zero(limit):
    price = calc(*TEXT)
    assert price.quote(limit, 0) is None
    assert price.issue == "output_limit"
    assert price.quote(0, limit) is None
    assert price.issue == "output_limit"
    assert price.quote(0, 0) == 0
    assert price.issue is None


def test_provider_receipt_once_and_only_for_trusted_channels():
    data = {
        "id": "gen-az_34",
        "provider": "Black Forest Labs",
        "messages": ["secret"],
        "usage": {
            "prompt_tokens": 120,
            "completion_tokens": 100,
            "cost": 0.4,
            "cost_details": {"upstream_inference_cost": 0.3},
        },
    }
    meter = SimpleNamespace(stats=Usage(), pricing=calc(*TEXT, provider="openrouter"))
    for _ in range(3):
        capture_usage(data, meter)
    bill = meter.pricing.receipt(meter.stats)
    assert bill.state == "reported"
    assert bill.amount == D("0.4")
    assert bill.details["reference"] == data["id"]
    assert bill.details["host"] == data["provider"]
    assert "secret" not in json.dumps(bill.details)
    for provider in (None, "openai", "custom"):
        p = calc(*TEXT, provider=provider)
        p.capture(data)
        assert p.receipt(meter.stats).amount == D("0.00124")
    p = calc(provider="openrouter")
    p.capture({"usage": {"cost": 0}})
    assert p.calculate({}).state == "free"
    p.capture({"usage": {"cost": 0, "is_byok": True}})
    assert p.calculate({}).state == "partial"
    assert p.calculate({}).amount == 0
    x = calc(provider="xai")
    x.capture({"usage": {"cost_in_usd_ticks": 123456789}})
    assert x.calculate({}).amount == D("0.0123456789")
    for invalid in ("10", 1.1, -10, True, 10**30):
        x = calc(provider="xai")
        x.capture({"usage": {"cost_in_usd_ticks": invalid}})
        assert x.calculate({}).state == "unknown"


@pytest.mark.parametrize(
    "v", [True, False, None, "NaN", float("inf"), -1, [], {}, 1e100, 1e-21, "8" * 100]
)
def test_reject_malformed_charges(v):
    assert decimal(v) is None
    p = calc(provider="openrouter")
    p.capture(
        {"id": "invalid\tdata", "provider": "confidential\nvalue", "usage": {"cost": v}}
    )
    assert p.reference is None
    assert p.host is None
    assert p.calculate({}).amount is None


def test_cache_reasoning_and_stream_counters_are_not_additive():
    p = calc(*TEXT, rate("cache_read", 0.5), rate("cache_write", 4))
    meter = SimpleNamespace(stats=Usage(), pricing=p)
    for n in (300, 600, 1000, 1000, 800):
        capture_usage(
            {
                "usage": {
                    "input_tokens": n,
                    "output_tokens": 100,
                    "input_tokens_details": {
                        "cached_tokens": 300,
                        "cache_write_tokens": 100,
                    },
                    "output_tokens_details": {"reasoning_tokens": 40},
                }
            },
            meter,
        )
    b = p.receipt(meter.stats)
    assert b.state == "estimated"
    assert b.amount == D("0.00275")
    assert b.savings == D("0.00045")
    assert p.quote(1000, 100) == D("0.005")
    # A separately priced reasoning token replaces an output token.
    p.rates.append(rate("output", 20, "reasoning"))
    assert p.receipt(meter.stats).amount == D("0.00315")
    assert p.quote(1000, 100) == D("0.006")
    assert p.receipt(meter.stats, interrupted=True).state == "partial"
    p.count("cache_write", 1001)
    assert p.receipt(meter.stats).state == "partial"
    partial = calc(*TEXT).calculate({"input": 10, "cache_read": 2, "output": 10})
    assert partial.state == "partial"
    assert partial.amount == D("0.000116")
    assert "cache read" in partial.details["reason"]


def test_coverage_selection_and_conditional_prices():
    now = 1797773000
    registry = SimpleNamespace(reviewed=now - 1, prices=TEXT)
    insight = {
        "values": {"input_usd": 8, "output_usd": 30},
        "sources": {"input_usd": "Provider", "output_usd": "OpenRouter"},
        "stale": ["OpenRouter"],
        "overrides": {"rates": [rate("input", 1, starts=TODAY, ends="2027-01-01")]},
    }
    p = calc(*price_book(registry, insight, now))
    assert p.calculate({"input": 1_000_000, "output": 1_000_000}).amount == 11
    p.day = "2027-01-01"
    assert p.calculate({"input": 1_000_000, "output": 1_000_000}).amount == 18
    assert [r["source"] for r in price_book(registry, insight, now + 31 * 86400)] == [
        "Provider",
        "Override",
    ]
    p = calc(
        *TEXT, rate("input", 20, max_context=999), rate("input", 3, min_context=1000)
    )
    assert p.quote(1100, 0) == D("0.01998")
    assert p.calculate({"input": 1100, "output": 0}).amount == D("0.0033")
    p.rates.append(rate("input", 5, min_context=1010))
    assert p.quote(1100, 0) is None
    p = calc(*TEXT, rate("input", 9, tier="priority"))
    assert p.quote(100, 50) is None
    p.capture({"service_tier": "priority"})
    assert p.calculate({"input": 100, "output": 50}).amount == D("0.0014")
    for selectors in [
        {"starts": "2026-02-30"},
        {"starts": TODAY, "ends": TODAY},
        {"max_context": 9, "min_context": 10},
    ]:
        with pytest.raises(ValidationError):
            Price(direction="input", usd=1, **selectors)


def test_media_options_and_breakdown():
    data = {
        "image": {"size": "1024x1024", "quality": "high", "mask": "secret"},
        "messages": [
            {
                "content": [
                    {"type": "image_url", "image_url": "private1"},
                    {"type": "image_url", "image_url": "private2"},
                ]
            }
        ],
    }
    opts = conditions(data, "openai_images")
    assert opts == {
        "resolution": "1024x1024",
        "quality": "high",
        "images": 2,
        "native_image": True,
    }
    p = calc(
        rate("output", 0.1, "image", "image", resolution="1024x1024", quality="high"),
        rate("input", 0.02, "image", "image"),
        op="image",
        **opts,
    )
    assert p.quote(400, 0) == D("0.14")
    assert p.calculate({"images": 1, "image_output": 8000}).amount == D("0.14")
    assert p.calculate({}).state == "partial"
    p = calc(
        rate("output", 1, "image", "megapixel"),
        op="image",
        resolution="1024x1024",
        native_image=True,
    )
    assert p.quote(0, 0) == p.calculate({"images": 1}).amount == D("1.048576")
    p = calc(
        *TEXT,
        rate("output", 50, "image"),
        rate("input", 8, "image"),
        rate("cache_read", 2, "image"),
        op="image",
        **opts,
    )
    assert p.quote(400, 0) is None
    assert p.calculate({"images": 1}).state == "unknown"
    result = p.calculate(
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
    assert result.state == "estimated"
    assert result.amount == D("0.02668")
    assert (
        p.calculate(
            {"input": 300, "output": 500, "image_input": 200, "images": 1}
        ).state
        == "partial"
    )


def test_durations_tools_and_local_costs():
    p = calc(rate("output", 0.2, "video", "second"), op="video", duration=8)
    assert p.quote(100, 200) == D("1.6")
    assert p.calculate({}).amount is None
    assert p.calculate({"seconds": 7}).amount == D("1.4")
    p = calc(*TEXT, rate("output", 0.5, "audio", "minute"), op="audio")
    assert p.calculate({"input": 100, "output": 0, "seconds": 30}).amount == D("0.2502")
    hosted = calc(
        *TEXT,
        rate("request", 0.05, "container", "request"),
        op="video",
        hosted=True,
        duration=8,
    )
    assert hosted.quote(100, 200) is None
    hosted.count("containers", 1)
    hosted.count("containers", 1)
    assert hosted.calculate(
        hosted.units({"prompt_tokens": 100, "completion_tokens": 200})
    ).amount == D("0.0522")
    p = calc(*TEXT, search=True)
    c = {"input": 100, "output": 50, "searches": 2}
    assert p.quote(100, 50) is None
    assert p.calculate(c).state == "partial"
    p.rates.append(rate("request", 10, "web_search", "search"))
    assert p.calculate(c).amount == D("0.0207")
    assert p.calculate({"input": 50, "output": 20}).state == "partial"
    p = calc(rate("input", 5), op="decision", provider="typesafe")
    assert p.calculate({"input": 100}).amount == p.quote(100, 500) == D("0.0005")
    for channel in ("subscription", "local"):
        p = calc(*TEXT, channel=channel)
        assert p.calculate(c).state == channel
        assert p.calculate(c).amount is None
        assert p.quote(100, 50, unbounded=True) == 0
    p = calc(*[{**v, "source": "Override"} for v in TEXT], channel="local")
    local = p.calculate({"input": 100, "output": 50})
    assert local.amount is None
    assert D(local.details["internal_usd"]) == D("0.0007")


def test_abandoned_stream_with_usage_and_200_headers_is_incomplete():
    meter = SimpleNamespace(
        pricing=calc(*TEXT),
        stats={"prompt_tokens": 300, "completion_tokens": 2},
        searches=set(),
        stream_requested=True,
        run=None,
        observation=SimpleNamespace(
            finished=None,
            status=499,
            provider_status=200,
            images=0,
            reported_model=None,
        ),
    )
    result = ledger.receipt(meter)
    assert result.state == "partial"
    assert result.amount == D("0.00062")
    assert usd(D("0.00000000000001"), upper=True) == D("0.000000000001")


@pytest.mark.parametrize(
    ("price", "reason"),
    [
        (calc(), "missing_prices"),
        (calc(TEXT[1]), "missing_input_price"),
        (calc(TEXT[0]), "missing_output_price"),
        (calc(*TEXT, TEXT[0]), "variable_rate"),
        (calc(*TEXT, search=True), "search"),
        (calc(*TEXT, images=2), "image_input"),
        (calc(*TEXT, audio=1), "media_input"),
        (calc(op="image", native_image=True), "image_output"),
        (
            calc(
                rate("output", 1, "image", "image", resolution="1024x1024"),
                op="image",
                native_image=True,
            ),
            "resolution",
        ),
        (calc(rate("output", 1, "video", "second"), op="video"), "duration"),
        (calc(op="video", hosted=True), "hosted"),
    ],
)
def test_actionable_budget_failure(price, reason):
    from costs.messages import explanation

    assert price.quote(128, 64) is None
    assert price.issue == reason
    message = explanation("cost_unbounded", price.issue)
    assert message["cost_reason"] == reason
    assert "bounded price" not in message["message"]
    assert "private" not in str(explanation("cost_unbounded", "private"))
    price.channel = "subscription"
    assert price.quote(128, 64) == 0
    assert price.issue is None


def test_validate_negotiated_rates_rejects_ambiguous_usage():
    from costs.pricing import valid_private_rates

    def price(**kw):
        return Price(**{"direction": "output", "usd": 0.2, **kw})

    assert valid_private_rates([price(), price(quality="high"), price(quality="low")])
    assert valid_private_rates([price(ends="2026-01-01"), price(starts="2026-01-01")])
    assert valid_private_rates([price(max_context=100), price(min_context=101)])
    assert not valid_private_rates([price(max_context=100), price(min_context=100)])
    assert not valid_private_rates([price(quality="high"), price(tier="standard")])
    assert not valid_private_rates([price(unit="page")])
    assert not valid_private_rates([price(variable=True)])
    assert not valid_private_rates(
        [
            price(medium="image", unit="image"),
            price(medium="image", direction="request", unit="request"),
        ]
    )


def test_fixed_image_charge_excludes_cached_image_tokens_from_text():
    pricing = calc(
        *TEXT,
        rate("input", 0.02, "image", "image"),
        rate("cache_read", 0.5),
        rate("cache_write", 4),
        rate("output", 15, "reasoning"),
        images=1,
    )
    units = {
        "input": 1000,
        "image_input": 200,
        "cache_read": 300,
        "image_cached": 100,
        "cache_write": 50,
        "output": 100,
        "reasoning": 20,
    }
    # A partial calculation must not leave missing rates or charges on the next receipt.
    partial = pricing.calculate({**units, "cache_read": 50})
    assert partial.state == "partial"
    assert partial.details["reason"] == "Inconsistent token breakdown"
    bill = pricing.calculate(units)
    assert bill.state == "estimated"
    assert bill.amount == D("0.0225")
    assert bill.savings == D("0.0003")
    assert [(line["item"], line["quantity"]) for line in bill.details["lines"]] == [
        ("text input", "550"),
        ("text cache read", "200"),
        ("text cache write", "50"),
        ("reasoning output", "20"),
        ("text output", "80"),
        ("image input", "1"),
    ]


def test_quote_checks_cache_coverage_across_the_entire_context_range():
    pricing = calc(
        *TEXT,
        rate("cache_read", 0.5),
        rate("cache_write", 20, min_context=1000),
        rate("output", 15, "reasoning"),
        rate("request", 0.01, unit="request"),
    )
    # The maximum input has a write price, but smaller requests can lack one.
    assert pricing.quote(1100, 100, require_cache_write=True) is None
    assert pricing.issue == "missing_cache_price"

    pricing.rates.append(rate("cache_write", 30, max_context=999))
    # The most expensive valid request is just below the threshold.
    assert pricing.quote(1100, 100, require_cache_write=True) == D("0.04147")
    assert pricing.issue is None


@pytest.mark.parametrize(
    ("provider", "field", "amounts", "basis"),
    [
        ("openrouter", "cost", ["0.5", "0.3", "bad"], "OpenRouter credits"),
        (
            "xai",
            "cost_in_usd_ticks",
            [5_000_000_000, 3_000_000_000, 10**21],
            "xAI usage",
        ),
    ],
)
def test_capture_keeps_highest_valid_charge_across_stream(
    provider, field, amounts, basis
):
    pricing = calc(provider=provider, tier="batch")
    for amount in amounts:
        pricing.capture({"service_tier": "priority", "usage": {field: amount}})
    assert pricing.reported == D("0.5")
    assert pricing.basis == basis
    assert pricing.options["tier"] == "batch"


def test_capture_merges_media_and_cache_counters_across_stream_formats():
    meter = SimpleNamespace(stats=Usage(), pricing=calc())
    for field, write, count in [
        ("prompt_tokens_details", "cache_write_tokens", 9),
        ("input_tokens_details", "cache_creation_tokens", 12),
        ("prompt_tokens_details", "cache_write_tokens", True),
        ("input_tokens_details", "cache_creation_tokens", 10**12 + 1),
    ]:
        detail = {
            write: count,
            "image_tokens": count,
            "cached_tokens_details": {"image_tokens": count},
        }
        capture_usage({"usage": {field: detail}}, meter)
    assert meter.pricing.counts == {
        "cache_write": 12,
        "image_input": 12,
        "image_cached": 12,
    }
    assert meter.stats["prompt_tokens_details"]["cache_write_tokens"] == 12


def test_mixed_media_conditions_share_input_modes_without_copying_content():
    from media import content_files

    data = {
        "service_tier": "priority",
        "web_search_options": {"provider": "searxng", "query": "private query"},
        "messages": [
            {"content": "private prompt"},
            {
                "content": [
                    {"type": "image_url", "image_url": "private image"},
                    {"type": "input_audio", "input_audio": "private audio"},
                    {"type": "text", "text": "private text"},
                ]
            },
            {
                "content": [
                    {"type": "image_url", "image_url": "another image"},
                    {"type": "video_url", "video_url": "private video"},
                ]
            },
        ],
    }
    assert content_files.requirements(data) == ({"image", "audio", "video"}, set())
    assert conditions(data, "openai_batch") == {
        "images": 2,
        "audio": 1,
        "video": 1,
        "tier": "batch",
    }


def test_decision_output_price_is_checked_in_quotes_and_receipts():
    pricing = calc(*TEXT, op="decision")
    counts = {"input": 100, "output": 50}
    assert pricing.quote(100, 50) == pricing.calculate(counts).amount == D("0.0007")

    pricing.rates.append(TEXT[1])
    assert pricing.quote(100, 50) is None
    assert pricing.issue == "variable_rate"
    assert pricing.calculate(counts).state == "partial"


def test_quote_requires_options_only_for_rates_in_range():
    pricing = calc(
        *TEXT,
        rate("input", 3, tier="premium", ends=TODAY),
        rate("input", 4, quality="high", resolution="1024x1024", min_context=101),
    )
    assert pricing.quote(100, 50) == D("0.0007")
    assert pricing.quote(101, 50) is None
    assert pricing.issue == "quality"


def test_mixed_fixed_and_token_media_share_the_input_cache():
    pricing = calc(
        *TEXT,
        rate("input", 0.02, "image", "image"),
        rate("input", 4, "audio"),
        rate("cache_read", 1, "audio"),
        rate("cache_read", 0.5),
        images=1,
        audio=1,
    )
    units = {
        "input": 1000,
        "output": 0,
        "cache_read": 300,
        "image_input": 200,
        "image_cached": 100,
        "audio_input": 300,
        "audio_cached": 120,
    }
    bill = pricing.calculate(units)
    assert bill.state == "estimated"
    assert bill.amount == D("0.02172")
    assert {line["item"]: line["quantity"] for line in bill.details["lines"]} == {
        "text input": "420",
        "text cache read": "80",
        "audio input": "180",
        "audio cache read": "120",
        "image input": "1",
    }
    partial = pricing.calculate({**units, "audio_cached": 301})
    assert partial.state == "partial"
    assert partial.amount == D("0.02")
    assert partial.details["reason"] == "Invalid cached media breakdown"


@pytest.mark.parametrize("medium", ["image", "video"])
def test_media_quote_fallback_and_mixed_rate_guard(medium):
    price = calc(
        rate("request", 0.03, medium, "request"),
        op=medium,
        native_image=medium == "image",
    )
    price.rates.append(TEXT[0])
    assert price.quote(10, 0) is None
    assert price.issue == medium + "_output"
    price.rates.pop()
    assert price.quote(10, 0) == D("0.03")
    assert price.issue is None


def test_video_quote_rounds_up_after_duration_conversion():
    price = calc(rate("output", 1, "video", "minute"), op="video", duration=1)
    assert price.quote(0, 0) == D("0.016666666667")


def test_winning_rate_is_independent_of_source_order():
    from itertools import permutations

    from costs.rates import rates_for

    registry = rate("input", 1, tier="priority", min_context=100)
    feed = rate("input", 2, source=public_models.SOURCE, public=True, tier="priority")
    provider = rate("input", 3, source="Provider")
    override = rate("input", 4, source="Override")
    conflict = rate("input", 5, source="Override")
    for rows, expected in (
        ([registry, feed], feed),
        ([registry, feed, provider], provider),
        ([provider, override, conflict], None),
        ([provider, {**override, "variable": True}], None),
        (
            [provider, override, conflict, {**override, "tier": "priority"}],
            {**override, "tier": "priority"},
        ),
    ):
        for ordered in permutations(rows):
            prices = rates_for(ordered, TODAY, 100, {"tier": "priority"})
            assert prices["text", "input"] == expected


def test_private_media_rates_allow_disjoint_request_and_output_windows():
    from costs.rates import valid_private_rates

    request = Price(
        medium="video", direction="request", unit="request", usd=1, ends=TODAY
    )
    output = Price(
        medium="video", direction="output", unit="second", usd=2, starts=TODAY
    )
    assert valid_private_rates([request, output])
    assert not valid_private_rates(
        [request, output.model_copy(update={"starts": None})]
    )


@pytest.mark.parametrize("wait, expected", [(0.5, 2), (1.5, 5)])
def test_admission_binds_quote_to_actual_start_across_midnight(wait, expected):
    from datetime import UTC, datetime

    midnight = datetime(2026, 12, 20, tzinfo=UTC).timestamp()
    meter = SimpleNamespace(
        pricing=calc(
            rate("input", 2, ends=TODAY),
            rate("input", 5, starts=TODAY),
            rate("output", 10),
        ),
        run=SimpleNamespace(
            report={"trace_id": "test"},
            alias=None,
            source="api",
            chat_id=None,
            turn_id=None,
        ),
        call={"model": "m"},
        registry={},
        connection="provider",
        owner="local",
        identifier="token",
        link={"index": 0, "alias_path": []},
        role="answer",
        input_bound=1_000_000,
        output_bound=0,
        unbounded=False,
        claim=None,
    )
    pending = ledger.prepare_intent(meter, midnight - 1)
    assert pending.reserved == 2
    assert not hasattr(meter, "cost_id")
    now = midnight - 1 + wait
    item = ledger.bind_intent(meter, pending, now)
    assert meter.cost_id == item.id
    assert item.created == now
    assert item.details["day"] == meter.pricing.day == ledger.day_at(now)
    assert item.reserved == expected


def test_catalog_pricing_units_and_tiers():
    book = calc(
        *TEXT,
        rate("input", 4, min_context=1001),
        rate("cache_read", "0.125"),
        rate("cache_write", 0),
        rate("request", "0.05", unit="request"),
        rate("request", 10, "web_search", "search"),
        rate("output", 1, tier="batch"),
    )
    base = {
        "prompt": "0.000002",
        "completion": "0.00001",
        "input_cache_read": "0.000000125",
        "input_cache_write": "0",
        "request": "0.05",
        "web_search": "0.01",
    }
    assert catalog_pricing(book, 1000) == base
    assert catalog_pricing(book) == {
        **base,
        "overrides": [{**base, "min_prompt_tokens": 1001, "prompt": "0.000004"}],
    }
    assert "web_search" not in catalog_pricing(book, provider_search=False)


def test_catalog_pricing_unknown_and_free():
    assert catalog_pricing(calc(rate("input", 2, max_context=100))) is None
    assert catalog_pricing(calc(rate("input", 2, variable=True))) is None
    assert catalog_pricing(calc(rate("input", 2, ends=TODAY))) is None
    assert catalog_pricing(calc(*TEXT, channel="subscription")) == {
        "prompt": "0",
        "completion": "0",
    }
    assert catalog_pricing(calc(*TEXT, rate("input", 3, source="Override"))) == {
        "prompt": "0.000003",
        "completion": "0.00001",
    }

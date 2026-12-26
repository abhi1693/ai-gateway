"""Conservative quotes, receipts and budgets for incomplete billing evidence."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from costs import budgets
from costs.rates import rate_amount, valid_private_rates
from model_registry.schema import Price
from test_pricing import TEXT, calc, rate


@pytest.mark.parametrize("resolution", ["auto", "0x1024", "1024x0", "010x10"])
def test_invalid_megapixel_size_cannot_settle_a_mixed_bill(resolution):
    output = rate("output", 2, "image", "megapixel")
    media = calc(output, op="image", native_image=True, resolution=resolution)
    assert media.quote(0, 0) is None
    assert media.issue == "resolution"
    mixed = calc(*TEXT, output, op="image", native_image=True, resolution=resolution)
    bill = mixed.calculate({"input": 100, "output": 0, "images": 1})
    assert bill.amount == Decimal("0.0002")
    assert bill.state == "partial"
    assert "Missing image dimensions" in bill.details["reason"]


@pytest.mark.parametrize("medium", ["image", "video"])
def test_charge_once_per_successful_media_request(medium):
    price = calc(
        rate("request", 0.4, medium, "request"),
        op=medium,
        native_image=medium == "image",
    )
    assert price.quote(0, 0) == Decimal("0.4")
    bill = price.calculate({medium + "s": 3})
    assert bill.state == "estimated"
    assert bill.amount == Decimal("0.4")
    assert price.calculate({}).state == "unknown"


@pytest.mark.parametrize(
    ("price", "issue"),
    [
        (
            calc(rate("output", 2, "image", "token"), op="image", native_image=True),
            "image_output",
        ),
        (
            calc(
                rate("output", 2, "image", "image"),
                op="image",
                native_image=True,
                images=1,
            ),
            "image_input",
        ),
        (
            calc(
                rate("output", 2, "video", "second"), op="video", duration=5, images=1
            ),
            "video_output",
        ),
        (calc(rate("output", 2, "video", "token"), op="video"), "video_output"),
        (
            calc(*TEXT, rate("request", 2, unit="request", variable=True)),
            "variable_rate",
        ),
    ],
)
def test_admission_requires_rates_for_each_billable_medium(price, issue):
    assert price.quote(10, 10) is None
    assert price.issue == issue


def test_search_counters_from_stream_formats_do_not_accumulate_twice():
    price = calc(*TEXT, rate("request", 3, "web_search", "search"))
    price.capture({"usage": {"server_tool_use": {"web_search_requests": 3}}})
    price.capture({"usage": {"web_search_calls": 2}})
    bill = price.calculate(price.units({"input_tokens": 100, "output_tokens": 20}))
    assert bill.details["units"]["searches"] == 3
    assert bill.amount == Decimal("0.0094")


def test_incomplete_provider_charges_are_never_final_estimates():
    price = calc(*TEXT, provider="openrouter")
    price.capture({"usage": {"cost": 0.5}})
    interrupted = price.calculate({}, interrupted=True)
    assert interrupted.state == "partial"
    assert interrupted.amount == Decimal("0.5")
    assert interrupted.details["reason"] == "Interrupted before final usage"
    external = calc(*TEXT, provider="openrouter", external_billing=True)
    missing = external.calculate({"input": 10, "output": 10})
    assert missing.state == "unknown"
    assert missing.amount is None
    assert "BYOK" in missing.details["reason"]


def test_different_media_can_have_independent_output_prices():
    assert valid_private_rates(
        [
            Price(direction="output", usd=1),
            Price(direction="output", usd=2, medium="image", unit="image"),
        ]
    )
    with pytest.raises(ValueError, match="Invalid rate amount"):
        rate_amount(None)


def test_exhausted_budget_skips_provider_count_even_if_another_requires_it():
    policy = SimpleNamespace(
        mode="enforce", limit_usd=1, token_counting="accurate", safety_margin_pct=10
    )
    available = SimpleNamespace(spent=0, reserved=0)
    exhausted = SimpleNamespace(spent=0, reserved=1)
    assert (
        budgets.count_margin([(policy, available), (policy, exhausted)], Decimal(1))
        is None
    )


def test_count_margin_cannot_extend_an_incomplete_rate_table():
    pricing = calc(rate("input", 2, max_context=100), TEXT[1])
    initial = pricing.quote(90, 10)
    assert initial == Decimal("0.00028")
    meter = SimpleNamespace(provider_input_tokens=100, output_bound=10, pricing=pricing)
    call = SimpleNamespace(details={})
    assert budgets.counted_quote(meter, call, initial, 5) is None
    assert call.details["quote_issue"] == "missing_input_price"

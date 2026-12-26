"""Charge corrections must be attributable, current, and fully priced."""

import time
from decimal import Decimal

import pytest
from costs import reconcile, totals
from costs.corrections import PrivateRates, ProviderEvidence
from costs.models import CostCall
from costs.pricing import Receipt
from costs.reconcile import Correction, Evidence
from fastapi import HTTPException
from identity.token_policy import Policy
from pydantic import ValidationError
from storage import database as db
from test_costs import call
from test_routing import seed


def test_unique_calls_and_generation_references_required_per_correction():
    first = Evidence(call_id="a" * 32, revision=1, reference="gen_a", usd="0.25")
    second = first.model_copy(update={"call_id": "b" * 32})
    with pytest.raises(ValidationError, match="Duplicate calls"):
        Correction(reason="provider_evidence", entries=[first, first])
    with pytest.raises(ValidationError, match="Duplicate generation"):
        Correction(reason="provider_evidence", entries=[first, second])
    with pytest.raises(ValidationError, match="provider evidence"):
        Correction(reason="confirmed_no_charge", entries=[first])
    missing = Evidence(call_id=first.call_id, revision=1)
    with pytest.raises(ValidationError, match="provider evidence"):
        Correction(
            reason="provider_evidence",
            entries=[missing],
        )


@pytest.mark.parametrize(
    ("changes", "detail"),
    [
        ({"created": 0}, "correction window"),
        ({"state": "pending"}, "settled API calls"),
        ({"channel": "subscription"}, "settled API calls"),
        ({"details": {"reference": "different"}}, "Generation reference"),
    ],
)
async def test_ineligible_entry_rejects_entire_correction_preview(
    storage, changes, detail
):
    await seed(storage, Policy())
    now = int(time.time())
    attrs = {"created": now, "state": "unknown", "details": {"reference": "gen_a"}}
    attrs.update(changes)
    bad = call(attrs.pop("created"), **attrs)
    good = call(now, state="unknown")
    entries = [
        Evidence(call_id=good.id, revision=1, usd="0.01"),
        Evidence(call_id=bad.id, revision=1, reference="gen_a", usd="0.02"),
    ]
    async with db.AsyncSession(storage) as session, session.begin():
        session.add_all([good, bad])
    body = Correction(reason="provider_evidence", entries=entries)
    with pytest.raises(HTTPException, match=detail) as exc:
        await reconcile.correct(storage, "owner", "local", body)
    assert exc.value.status_code == 409
    async with db.AsyncSession(storage) as session:
        original = await session.get(CostCall, entries[0].call_id)
        assert original.revision == 1
        assert original.usd is None
        assert original.state == "unknown"


def test_private_rates_require_settled_reservations_and_all_billable_units():
    now = int(time.time())
    row = call(
        now,
        state="partial",
        reserved=Decimal("0.1"),
        details={"units": {"input": 100, "output": 50}},
    )
    evidence = Evidence(call_id=row.id, revision=1)
    policy = PrivateRates({("c", "m"): {"input_usd": 5}})
    with pytest.raises(HTTPException, match="settled reservation"):
        policy.propose(row, evidence, now)
    row.reserved = Decimal(0)
    with pytest.raises(HTTPException, match="do not fully cover"):
        policy.propose(row, evidence, now)
    complete = PrivateRates({("c", "m"): {"input_usd": 5, "output_usd": 10}})
    assert complete.propose(row, evidence, now).amount == Decimal("0.001")
    assert row.usd is None


def test_corrections_never_convert_unknown_or_invalid_charges_to_zero():
    today = int(time.time()) // totals.DAY * totals.DAY
    row = call(today - totals.RAW_DAYS * totals.DAY, state="unknown")
    original = Evidence(call_id=row.id, revision=1)
    policy = ProviderEvidence()
    assert policy.propose(row, original, today).state == "free"
    invalid = original.model_copy(update={"usd": "-1"})
    with pytest.raises(HTTPException, match="valid USD charge") as exc:
        policy.propose(row, invalid, today)
    assert exc.value.status_code == 422
    body = Correction(reason="confirmed_no_charge", entries=[original])
    unknown = Receipt("unknown", None, {})
    with pytest.raises(HTTPException, match="known charge"):
        reconcile._proposal("local", body, [(row, unknown)])

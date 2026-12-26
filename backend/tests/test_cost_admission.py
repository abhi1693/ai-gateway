"""Guard the boundaries between admission, execution and settlement."""

import time
from decimal import Decimal
from types import SimpleNamespace

import pytest
from costs import ledger
from costs.auxiliary import answer_budget
from costs.pricing import Receipt, day_at
from costs.totals import DAY
from fastapi import HTTPException
from storage import database as db
from test_costs import call
from test_pricing import TEXT, calc
from test_routing import config


def test_answer_budget_rejects_unscoped_or_unaffordable_auxiliary_calls():
    settings = config(
        strategy="intent", decision={"connection": "a", "model": "c"}, max_cost_usd=1
    )
    run = SimpleNamespace(alias=None, cost=lambda: 0.5)
    alias = settings.aliases["test"]

    def remaining():
        return answer_budget(
            run,
            cfg=settings,
            decision=alias.decision,
            prompt="hello",
            registered={},
            rules=[],
            quote_for=lambda *a, **kw: (Decimal("0.6"), None),
        )

    with pytest.raises(ValueError, match="alias is required"):
        remaining()
    run.alias = alias
    with pytest.raises(
        HTTPException, match="auxiliary_cost_unavailable_or_exceeded"
    ) as exc:
        remaining()
    assert exc.value.status_code == 400
    assert alias.max_cost_usd == 1


def test_unpriced_meter_cannot_reuse_an_expired_quote_across_midnight():
    now = int(time.time())
    meter = SimpleNamespace(pricing=calc(*TEXT), run=None)
    with pytest.raises(ValueError, match="active execution"):
        ledger.prepare_intent(meter, now)
    previous = call(now - DAY, details={"day": day_at(now - DAY), "quote": "1"})
    unpriced = SimpleNamespace(cost_id=None)
    assert ledger.bind_intent(unpriced, previous, now) is None
    assert unpriced.cost_id is None
    assert previous.created == now - DAY


async def test_only_pending_calls_require_an_execution_and_receipt(storage):
    now = int(time.time())
    row = call(now)
    meter = SimpleNamespace(
        identity="owner",
        cost_id=None,
        observation=SimpleNamespace(dispatched=now),
        run=None,
    )

    async with db.AsyncSession(storage) as session, session.begin():
        assert await ledger.settle(session, meter, None, outcome=None) is None
        meter.cost_id = row.id
        assert await ledger.settle(session, meter, None, outcome=None) is None
        session.add(row)
        await session.flush()
        free = Receipt("free", Decimal(0), {})
        with pytest.raises(ValueError, match="active execution"):
            await ledger.settle(session, meter, free, outcome=None)
        meter.run = SimpleNamespace(cost_ids={})
        with pytest.raises(ValueError, match="requires a receipt"):
            await ledger.settle(session, meter, None, outcome=None)
        assert row.state == "pending"
        assert row.usd is None
        assert meter.run.cost_ids == {}

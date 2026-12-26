"""Monitoring and usage rollups must count the same work as the raw journal."""

import asyncio
import time

import pytest
from identity.token_policy import Policy
from observability import analytics, rollups
from observability.aggregates import Aggregate, Breakdown
from observability.measurements import Observation
from observability.timeline import Timeline
from protocols import contracts
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_routing import seed


def test_structured_fragments_are_checked_once_without_retaining_output():
    sample = Observation()
    sample.structured = True
    sample.schema = {"type": "object", "required": ["value"]}
    sample.fragment('{"val')
    sample.fragment(None)
    sample.fragment('ue":1}')
    sample.completed()
    sample.check_output()
    assert sample.valid is True
    assert sample.content is None
    assert not sample.fragments
    sample.check_output()
    assert sample.valid is True


def test_oversized_structured_response_drops_the_prefix_and_cannot_validate_a_suffix():
    sample = Observation()
    sample.structured = True
    sample.fragment(" " * contracts.MAX_OUTPUT)
    sample.fragment("x")
    sample.fragment("{}")
    sample.completed()
    sample.check_output()
    assert sample.valid is None
    assert not sample.fragments
    assert sample.content is None


def test_timeline_snapshot_is_independent_of_later_routing_resets():
    timeline = Timeline()
    timeline.reset_decisions.append("first")
    before = timeline.snapshot()
    timeline.reset_decisions.append("second")
    assert before["reset_decisions"] == ["first"]
    assert timeline.snapshot()["reset_decisions"] == ["first", "second"]


@pytest.mark.parametrize("failure", [{"retries": 1}, {"outcome": "failed"}])
def test_failed_and_retried_first_attempts_count_against_rollout(failure):
    rated = {
        "attempts": [{"step": 0}],
        "outcome": "completed",
        "feedback": {"accepted": True},
    }
    control = {**rated, "variant": "control"}
    candidate = {**rated, **failure, "variant": "candidate"}
    rows = [control, candidate] * 20
    assert analytics.regression(rows)
    assert not analytics.regression(rows[:-1])
    assert not analytics.regression([{**x, "cache": {"status": "HIT"}} for x in rows])


def test_unchecked_answers_and_auxiliary_calls_are_counted_once_per_delivery():
    totals = Aggregate()
    activity = Breakdown()
    waiting = {"outcome": "pending"}
    totals.add(waiting)
    activity.add("token", waiting, None)
    assert not activity.total
    answer = {
        "model": "a",
        "dispatched": True,
        "tokens": 6,
        "structured": True,
        "usage": {"prompt_tokens": 4, "completion_tokens": 2},
    }
    classifier = {
        "role": "classifier",
        "model": "classifier",
        "dispatched": True,
        "tokens": 1,
    }
    report = {
        "outcome": "completed",
        "attempts": [{"dispatched": False, "model": "skipped"}, answer],
        "auxiliary": [classifier],
        "total_tokens": 7,
    }
    totals.add(report)
    activity.add("token", report, None)
    data = totals.totals()
    assert data.pending == 1
    assert data.requests == 1
    assert data.calls == 2
    assert data.tokens == 7
    assert data.unchecked == 1
    assert data.final_unchecked == 1
    assert data.checked == 0
    assert activity.models["a"]["requests"] == 1
    assert activity.models["classifier"]["calls"] == 1
    assert "skipped" not in activity.models
    assert activity.tokens["token"]["tokens"] == 7


async def test_hourly_refresh_skips_locked_buckets_and_merges_connection_metrics(
    storage,
):
    await seed(storage, Policy())
    hour = rollups.HOUR
    now = int(time.time())
    start = (now // hour - 2) * hour
    row = db.RequestLog(
        trace_id="a" * 32,
        owner="local",
        token_id="test",
        scope="scope",
        requested="test",
        created=start + 60,
        data={
            "outcome": "completed",
            "elapsed_ms": 51,
            "total_tokens": 2,
            "attempts": [{"model": "m", "dispatched": True, "tokens": 2}],
        },
        monitor={"calls": [{"connection": "a", "role": "answer", "index": 0}]},
    )
    async with AsyncSession(storage) as session, session.begin():
        session.add(row)
    async with AsyncSession(storage) as session, session.begin():
        locked = (await session.exec(select(db.MonitorHour).with_for_update())).one()
        assert locked.bucket == start
        await asyncio.wait_for(rollups.refresh(storage, now), 5)
        raw, _, latest, count = await rollups.window(
            session, "local", start, start + hour, "live", hour
        )
        assert latest is None
        assert count == 0
        assert raw.connections["a"].totals().requests == 1
    await rollups.refresh(storage, now)
    async with AsyncSession(storage) as session:
        cached, series, latest, count = await rollups.window(
            session, "local", start, start + hour, "live", hour
        )
        assert latest == now
        assert count == 1
        assert cached.connections["a"].totals() == raw.connections["a"].totals()
        assert series[start].totals().tokens == 2
        assert cached.total.totals() == raw.total.totals()

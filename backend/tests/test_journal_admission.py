"""Visibility and rollback of request admission under a real token lock."""

import time

import pytest
from config.settings import CircuitBreaker
from costs import journal
from fastapi import HTTPException, Request
from identity.token_policy import Policy
from inference import circuits
from inference.execution import Execution, Feedback
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import database as db
from test_rate_window import meter_for, read_window
from test_routing import DATA, config, seed


async def execution(storage, policy):
    await seed(storage, policy)
    meter = await meter_for(storage)
    meter.connection = "a"
    meter.capacity = 1
    meter.call = {}
    meter.circuit_key = ("local", "a", "m")
    request = Request({"type": "http", "headers": [], "token_meter": meter})
    meter.run = Execution(
        request, None, DATA, None, None, project=config().projects["app"]
    )
    return meter


def breaker(meter, now):
    return db.ProviderCircuit(
        owner=meter.owner,
        connection="a",
        model="m",
        revision=meter.revision,
        retry_at=now + 60,
        reason="timeout",
        failures=3,
        updated=now,
    )


@pytest.mark.parametrize("staged", [False, True])
@pytest.mark.parametrize("missing", ["control", "timestamp"])
async def test_incomplete_registration_cannot_spend_a_slot(
    storage, monkeypatch, staged, missing
):
    meter = await execution(storage, Policy(rpm=1) if staged else Policy())
    original = journal.SQLAlchemySession.execute

    async def incomplete(session, statement, *args, **kwargs):
        if statement is journal.REGISTER or statement is journal.ATOMIC_REGISTER:
            controlled = None if missing == "control" else True
            started = None if missing == "timestamp" else time.time()
            return FakeResult(controlled, started)
        return await original(session, statement, *args, **kwargs)

    monkeypatch.setattr(journal.SQLAlchemySession, "execute", incomplete)
    with pytest.raises(HTTPException) as failure:
        await meter.begin()
    assert failure.value.status_code == 503
    assert failure.value.detail == "configuration_unavailable"
    assert not meter.started
    assert not meter.run.registered
    assert not await read_window(storage)


class FakeResult:
    def __init__(self, controlled, started):
        self.controlled = controlled
        self.started = started

    def one(self):
        return None, None, self.controlled, self.started


async def test_probe_requires_a_trace_before_changing_circuit_state(storage):
    meter = await execution(storage, Policy())
    meter.run = None
    meter.probe = breaker(meter, 100)
    with pytest.raises(HTTPException) as failure:
        circuits.claim(meter, 200)
    assert failure.value.status_code == 503
    assert meter.probe.updated == 100
    assert meter.probe.probes == {}


async def test_missing_project_cannot_use_atomic_admission(storage):
    meter = await execution(storage, Policy())
    meter.run.project = None
    with pytest.raises(HTTPException) as failure:
        await meter.begin()
    assert failure.value.status_code == 503
    assert not meter.started


def record(meter, *, created, status="in_progress", dedupe=None):
    return db.RequestLog(
        owner=meter.owner,
        token_id=meter.identifier,
        scope=journal.scope(meter),
        trace_id=meter.run.report["trace_id"],
        requested="a/m",
        created=created,
        dedupe=dedupe,
        data={"outcome": status},
    )


async def test_expired_dedupe_key_can_be_reused_without_losing_the_old_trace(storage):
    meter = await execution(storage, Policy())
    now = time.time()
    meter.run.dedupe = "key"
    previous = record(meter, created=now - 86400, dedupe="key", status="completed")
    async with AsyncSession(storage) as session, session.begin():
        session.add(previous)
        await session.flush()
        assert await journal.duplicate(session, meter.run, now - 1)
        assert not await journal.duplicate(session, meter.run, now)
        assert previous.dedupe is None
        assert previous.data == {"outcome": "completed"}


@pytest.mark.parametrize(
    "condition, denial",
    [
        ("open", "provider_cooling_down"),
        ("occupied", "provider_busy"),
        ("expired", "execution_expired"),
    ],
)
async def test_continuation_cannot_overwrite_a_lease_or_a_closed_trace(
    storage, condition, denial
):
    meter = await execution(storage, Policy())
    now = time.time()
    meter.run.registered = True
    meter.breaker = CircuitBreaker()
    async with AsyncSession(storage) as session, session.begin():
        if condition == "open":
            session.add(breaker(meter, now))
        elif condition == "occupied":
            session.add(
                db.AdmissionLease(
                    trace_id="busy",
                    owner=meter.owner,
                    project=meter.project,
                    connection=meter.connection,
                    created=now,
                    expires=now + 60,
                )
            )
    assert await meter.begin(continuation=True) == denial
    assert not meter.started
    async with AsyncSession(storage) as session:
        token = await session.get(db.ApiToken, meter.digest)
        assert token.activity == {}


async def test_incomplete_trace_rejects_feedback_and_old_grants_cannot_read_it(storage):
    meter = await execution(storage, Policy())
    trace_id = meter.run.report["trace_id"]
    async with AsyncSession(storage) as session, session.begin():
        session.add(record(meter, created=time.time()))
    vote = Feedback(trace_id=trace_id, accepted=True)
    with pytest.raises(HTTPException) as feedback:
        await journal.history(meter, feedback=vote)
    assert feedback.value.status_code == 409
    assert feedback.value.detail == "trace_not_completed"
    assert await journal.history(meter, trace_id=trace_id) == {"outcome": "in_progress"}
    async with AsyncSession(storage) as session, session.begin():
        owner = await session.get(db.Workspace, meter.owner)
        owner.revision += 1
    with pytest.raises(HTTPException) as stale:
        await journal.history(meter)
    assert stale.value.status_code == 409
    assert stale.value.detail == "workspace_changed"


async def test_direct_admission_denial_does_not_consume_the_first_call(storage):
    meter = await execution(storage, Policy())
    now = time.time()
    busy = db.AdmissionLease(
        trace_id="existing",
        owner=meter.owner,
        project=meter.project,
        connection=meter.connection,
        created=now,
        expires=now + 60,
    )
    async with AsyncSession(storage) as session, session.begin():
        session.add(busy)
    assert await meter.begin() == "provider_busy"
    assert not meter.run.registered
    assert not meter.started
    async with AsyncSession(storage) as session, session.begin():
        previous = await session.get(db.AdmissionLease, "existing")
        await session.delete(previous)
    assert await meter.begin() is None
    assert meter.run.registered
    async with AsyncSession(storage) as session:
        token = await session.get(db.ApiToken, meter.digest)
        assert token.activity["requests"] == 1

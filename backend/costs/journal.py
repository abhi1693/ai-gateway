"""Payload-free journal and PostgreSQL capacity reservation, shared by replicas."""

import hashlib
import json
import time
from functools import lru_cache
from typing import TYPE_CHECKING, Any, NamedTuple, overload

from costs import budgets, ledger
from costs.models import CostCall
from costs.pricing import decimal
from costs.settlement import SETTLE_FIELDS
from fastapi import HTTPException
from observability import measurements
from sqlalchemy import (
    JSON,
    BindParameter,
    Float,
    Insert,
    Table,
    Update,
    bindparam,
    column,
    delete,
    func,
    insert,
    literal_column,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession as SQLAlchemySession
from sqlalchemy.orm import load_only
from sqlmodel import SQLModel, col
from sqlmodel import select as model_select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import Select
from storage import database as db

if TYPE_CHECKING:
    from costs.pricing import Receipt
    from identity.token_policy import Meter
    from inference.execution import Execution, Feedback
    from sqlalchemy.ext.asyncio import AsyncEngine


# Keep SQL construction outside the workspace lock. These statements store
# only the shape of the queries. All identity and activity data is bound per call.
def _authorization(*, read: bool, activity: bool = False) -> Select[db.ApiToken, Any]:
    owner = (
        model_select(db.Workspace.id, db.Workspace.revision)
        .where(
            col(db.Workspace.id) == bindparam("owner_id"),
            col(db.Workspace.identity) == bindparam("subject"),
            col(db.Workspace.registered_at).is_not(None),
        )
        .with_for_update(read=read)
        .cte()
    )
    query = (
        model_select(db.ApiToken, owner.c.revision)
        .join(owner, owner.c.id == db.ApiToken.owner)
        .where(col(db.ApiToken.digest) == bindparam("credential"))
        .with_for_update(of=db.ApiToken, read=read)
    )
    if not activity:
        # Only admission updates rolling counters. Lock strength is independent.
        query = query.options(
            load_only(
                db.attribute(db.ApiToken.id),
                db.attribute(db.ApiToken.owner),
                db.attribute(db.ApiToken.issued_to),
                db.attribute(db.ApiToken.project),
                db.attribute(db.ApiToken.policy),
                raiseload=True,
            )
        )
    return query


AUTHORIZATION = {read: _authorization(read=read) for read in (False, True)}
ADMISSION = _authorization(read=False, activity=True).add_columns(
    literal_column("apitoken.rate_window IS NOT NULL").label("has_window")
)

# Authorization already holds the workspace and token locks. Use the same
# post-lock timestamp as budget accounting, including on a continuation.
RATE_WINDOW = text("""
    WITH live AS MATERIALIZED (
        SELECT CASE WHEN :cutoff < ALL(rate_window) THEN rate_window
        ELSE ARRAY(
            SELECT stamp FROM unnest(rate_window) WITH ORDINALITY AS r(stamp, pos)
            WHERE stamp > :cutoff ORDER BY pos
        ) END AS stamps
        FROM apitoken WHERE digest = :digest
    ), reserved AS (
        UPDATE apitoken SET rate_window = CASE
            WHEN :rpm = 0 THEN NULL
            WHEN :continuation THEN stamps
            ELSE array_append(stamps, :stamp)
        END
        FROM live WHERE digest = :digest
          AND (:rpm = 0 OR :continuation OR cardinality(stamps) < :rpm)
    )
    SELECT stamps[1] FROM live
    WHERE :rpm > 0 AND NOT :continuation AND cardinality(stamps) >= :rpm
""")

# Map the returned circuit to a managed ORM instance for observe_circuit().
ACTIVITY = select(
    column("workspace_revision"),
    column("token_activity"),
    column("connection_activity"),
    column("controlled"),
    db.ProviderCircuit,
).from_statement(
    text("""
    SELECT workspace_revision, token_activity, connection_activity, controlled, (circuit).*
    FROM lock_settlement(:owner_id, :token_id, :subject, :provider, :circuit_model)
""")
)


class SettlementActivity(NamedTuple):
    token: dict[str, Any]
    connection: dict[str, Any] | None
    controlled: bool
    circuit: db.ProviderCircuit | None


# A declined settlement must leave the minute sample untouched too.
SETTLE_REQUEST = text(
    """
    WITH settled AS MATERIALIZED (
        SELECT atomic_settle_request(
            :owner_id, :token_id, :subject, :provider, :circuit_model,
            :revision, :started, :summary, :monitor, :receipt
        ) AS elapsed
    ), measured AS (
    """
    + measurements.increment_sql("FROM settled WHERE elapsed IS NOT NULL")
    + """
    )
    SELECT elapsed FROM settled
    """
).bindparams(
    *(bindparam(key, type_=JSONB()) for key in ("summary", "monitor", "receipt"))
)


async def settle_request(
    session: AsyncSession, meter: "Meter", bill: "Receipt|None"
) -> bool:
    """Try one round trip for an ordinary, successful, final provider call."""
    run = meter.require_run()
    obs = meter.observation
    if (
        not bill
        or not meter.sent
        or not meter.connection
        or meter.report
        or not obs.success
        or not obs.finished
        or obs.failure
        or meter.persisted_intent
        or meter.probe
        or run.pin_key
        or run.replayed
        or (meter.breaker and meter.breaker.slow_call_ms)
        or not getattr(meter, "intent", None)
        or meter.intent.state != "pending"
    ):
        return False
    sample = measurements.sample(meter)
    if not sample:
        return False
    summary = run.snapshot(final=True)
    item = await ledger.preview_settlement(meter, bill, summary)
    # The receipt, counters, lease release and measurement share one statement.
    await meter._checkout(session, atomic=True)
    locked = time.monotonic()
    elapsed = await session.scalar(
        SETTLE_REQUEST,
        params={
            **sample,
            "owner_id": meter.owner,
            "token_id": meter.identifier,
            "subject": meter.identity,
            "provider": meter.connection,
            "circuit_model": meter.circuit_key[2] if meter.breaker else None,
            "revision": meter.revision,
            "started": meter.started,
            "summary": summary,
            "monitor": run.timeline.snapshot(),
            "receipt": item.model_dump(
                mode="json", include={"id", "trace_id", *SETTLE_FIELDS}
            ),
        },
    )
    if elapsed is None:
        # Return the autocommit connection before staged transactional writes.
        await session.rollback()
        return False
    run.timeline.mark("settlement_query", locked)
    summary["elapsed_ms"] = item.elapsed_ms = elapsed
    meter.intent = item
    run.cost_ids[item.id] = meter.call
    run.final_cost = True
    return True


async def locked_activity(
    s: AsyncSession, meter: "Meter"
) -> tuple[int, SettlementActivity | None]:
    """Lock the owner before reading the latest counters and circuit state."""
    locked = time.monotonic()
    revision, token, connection, controlled, circuit = (
        await SQLAlchemySession.execute(
            s,
            ACTIVITY,
            params={
                "token_id": meter.identifier,
                "provider": meter.connection,
                "circuit_model": meter.circuit_key[2] if meter.breaker else None,
                "owner_id": meter.owner,
                "subject": meter.identity,
            },
        )
    ).one()
    if meter.run:
        meter.run.timeline.mark("settlement_query", locked)
    if token is None:
        return revision, None
    return revision, SettlementActivity(token, connection, controlled, circuit)


async def observe_circuit(
    s: AsyncSession, meter: "Meter", revision: int, activity: SettlementActivity | None
) -> None:
    from inference import circuits

    if revision != meter.revision or not meter.breaker:
        return
    # A revoked token no longer joins to the provider's independent circuit.
    circuit = (
        activity.circuit
        if activity
        else await s.get(db.ProviderCircuit, meter.circuit_key)
    )
    await circuits.observe(s, meter, circuit)


def scope(meter: "Meter") -> str:
    return hashlib.sha256(
        json.dumps(
            [meter.revision, meter.project, meter.policy, meter.digest], sort_keys=True
        ).encode()
    ).hexdigest()


async def hold_candidate(meter: "Meter", requested: str, fingerprint: str) -> bool:
    from observability.analytics import regression

    async with AsyncSession(meter.engine) as s:
        rows = await s.exec(
            model_select(db.RequestLog.data)
            .where(
                col(db.RequestLog.token_id) == meter.identifier,
                col(db.RequestLog.owner) == meter.owner,
                col(db.RequestLog.scope) == scope(meter),
                col(db.RequestLog.requested) == requested,
                col(db.RequestLog.created) >= time.time() - 30 * 86400,
                # Replays must not crowd live ratings out of the safety sample.
                # Traces recorded before response caching have no cache field.
                func.coalesce(
                    col(db.RequestLog.data)["cache"]["status"].as_string(), ""
                ).not_in(("HIT", "COALESCED")),
            )
            .order_by(col(db.RequestLog.created).desc())
            .limit(500)
        )
        return regression(r for r in rows if r.get("policy_id") == fingerprint)


async def duplicate(session: AsyncSession, run: "Execution", now: float) -> bool:
    """Called under the token lock, before charging any rate or usage budget."""
    previous = (
        await session.exec(
            model_select(db.RequestLog).where(col(db.RequestLog.dedupe) == run.dedupe)
        )
    ).first()
    if not previous:
        return False
    if previous.created > now - 86400:
        return True
    previous.dedupe = None
    await session.flush()
    return False


def _table(model: type[SQLModel]) -> Table:
    return model.metadata.tables[str(model.__tablename__)]


_token = _table(db.ApiToken)
TOKEN_UPDATE = (
    update(_token)
    .where(
        _token.c.id == bindparam("credential_id"),
        _token.c.owner == bindparam("owner_id"),
        _token.c.issued_to == bindparam("subject"),
    )
    .values(activity=bindparam("token_activity"))
)

_REGISTRATION_PARAMS = (
    *(
        bindparam(key, type_=JSONB(none_as_null=True))
        for key in ("request", "policy", "monitor", "bill")
    ),
    bindparam("summary", type_=JSON()),
)
ATOMIC_REGISTER = text("""
    SELECT * FROM atomic_register_request(:request, :policy, :summary, :monitor, :bill)
""").bindparams(*_REGISTRATION_PARAMS)

REGISTER = text("""
    SELECT * FROM shared_register_request(
        :request, :policy, :activity, :summary, :monitor, :bill, :started
    )
""").bindparams(
    *_REGISTRATION_PARAMS,
    bindparam("activity", type_=JSON(none_as_null=True)),
    bindparam("started", type_=Float()),
)


class Registration(NamedTuple):
    error: str | None
    controlled: bool | None
    started: float | None

    def grant(self) -> tuple[bool, float]:
        """Never charge a slot without both the budget decision and start time."""
        if self.started is None or self.controlled is None:
            raise HTTPException(503, "configuration_unavailable")
        return self.controlled, self.started


async def register(
    session: AsyncSession,
    meter: "Meter",
    intent: CostCall | None,
    job_scope: str,
    *,
    now: float | None = None,
    activity: dict[str, Any] | None = None,
    atomic: bool = False,
) -> Registration:
    """A missing start time asks PostgreSQL to acquire and validate the grant."""
    from inference import circuits
    from inference.execution import require_project

    run = meter.require_run()
    project = require_project(run.project)
    request = {
        "owner": meter.owner,
        "subject": meter.identity,
        "digest": meter.digest,
        "token": meter.identifier,
        "revision": meter.revision,
        "project": meter.project,
        "provider": meter.connection,
        "target": run.report["requested"],
        "provider_limit": meter.capacity,
        "rpm_limit": project.requests_per_minute,
        "project_limit": project.concurrency,
        "alias_path": run.alias_path,
        "trace": run.report["trace_id"],
        "lease_seconds": run.lease_seconds,
        "scope": job_scope,
        "dedupe": run.dedupe,
        "circuit_model": (
            meter.circuit_key[2] if meter.breaker and meter.breaker.enabled else None
        ),
    }
    params = {
        "request": request,
        "policy": meter.policy if now is None else None,
        "activity": activity,
        "summary": run.snapshot(),
        "monitor": run.timeline.snapshot(),
        "bill": intent.model_dump(mode="json") if intent is not None else None,
        "started": now,
    }
    error, oldest, controlled, started = (
        await SQLAlchemySession.execute(
            session, ATOMIC_REGISTER if atomic else REGISTER, params
        )
    ).one()
    if error == "check_circuit":
        if now is None:
            return Registration("recheck", None, None)
        if error := await circuits.admit(session, meter, now):
            return Registration(error, None, now)
        request["circuit_model"] = None
        error, oldest, controlled, started = (
            await SQLAlchemySession.execute(session, REGISTER, params)
        ).one()
    if error == "project_rpm":
        meter.retry_after = max(1, int(oldest + 61 - started))
        error = "project_limit"
    return Registration(error, controlled, started)


def token_values(meter: "Meter", activity: dict[str, Any]) -> dict[str, Any]:
    return {
        "credential_id": meter.identifier,
        "owner_id": meter.owner,
        "subject": meter.identity,
        "token_activity": activity,
    }


async def _continue_reservation(
    session: AsyncSession,
    meter: "Meter",
    now: float,
    activity: dict[str, Any],
    job_scope: str,
) -> str | None:
    """Recheck provider capacity before moving an existing trace to its next call."""
    from inference import circuits

    run = meter.require_run()
    trace = run.report["trace_id"]
    table = db.AdmissionLease
    if error := await circuits.admit(session, meter, now):
        return error
    if meter.capacity is not None:
        busy = (
            await session.exec(
                model_select(func.count())
                .select_from(table)
                .where(
                    col(table.owner) == meter.owner,
                    col(table.expires) > now,
                    col(table.connection) == meter.connection,
                    col(table.trace_id) != trace,
                )
            )
        ).one()
        if busy >= meter.capacity:
            return "provider_busy"
    lease = await session.get(table, trace)
    record = await session.get(db.RequestLog, trace)
    if not lease or lease.expires <= now or not record or record.scope != job_scope:
        return "execution_expired"
    lease.connection = meter.connection
    lease.alias_path = run.alias_path
    record.data = run.snapshot()
    record.monitor = run.timeline.snapshot()
    await session.exec(TOKEN_UPDATE, params=token_values(meter, activity))
    return None


async def reserve(
    session: AsyncSession,
    meter: "Meter",
    now: float,
    activity: dict[str, Any],
    prepared: CostCall | None,
    job_scope: str,
) -> str | None:
    # Meter.begin holds the workspace and token row locks. No network work
    # occurs inside this transaction. Hold project capacity through delivery.
    run = meter.require_run()
    trace = run.report["trace_id"]
    table = db.AdmissionLease
    alias = run.report["requested"]
    # The workspace lock serializes competing admissions across replicas.
    # A continuation can change branches, but it never consumes two slots.
    if run.alias_limits:
        counts = await session.exec(
            model_select(func.jsonb_array_elements_text(table.alias_path), func.count())
            .where(
                col(table.owner) == meter.owner,
                col(table.expires) > now,
                col(table.trace_id) != trace,
            )
            .group_by(func.jsonb_array_elements_text(table.alias_path))
        )
        for key, occupied in counts:
            if key in run.alias_limits and occupied >= run.alias_limits[key]:
                return "alias_busy"
    intent = ledger.bind_intent(meter, prepared, now)
    if not run.registered:
        registration = await register(
            session, meter, intent, job_scope, now=now, activity=activity
        )
        if registration.error:
            return registration.error
        controlled, _ = registration.grant()
        if meter.claim:
            # The job was locked by authorized() in this same transaction.
            await session.exec(
                update(db.InferenceJob)
                .where(
                    col(db.InferenceJob.id) == meter.claim.id,
                    col(db.InferenceJob.owner) == meter.owner,
                    col(db.InferenceJob.token_id) == meter.identifier,
                )
                .values(
                    trace_id=trace, target=func.coalesce(db.InferenceJob.target, alias)
                )
            )
    else:
        controlled = True
        if error := await _continue_reservation(
            session, meter, now, activity, job_scope
        ):
            return error
    return await finish_reservation(session, meter, intent, now, controlled)


async def finish_reservation(
    session: AsyncSession,
    meter: "Meter",
    intent: CostCall | None,
    now: float,
    controlled: bool,
) -> str | None:
    from inference import circuits

    meter.persisted_intent = controlled
    if (
        controlled
        and intent
        and (
            denial := await budgets.hold(
                session, meter, intent, decimal(intent.details["quote"])
            )
        )
    ):
        await session.rollback()
        return denial
    circuits.claim(meter, now)
    return None


def _connection_writes() -> dict[str, Insert | Update]:
    table = _table(db.ConnectionUsage)
    owner: BindParameter[str] = bindparam("owner_id")
    name: BindParameter[str] = bindparam("connection_name")
    activity: BindParameter[dict[str, Any]] = bindparam("connection_activity")
    return {
        "insert": insert(table).values(owner=owner, name=name, activity=activity),
        "update": update(table)
        .where(table.c.owner == owner, table.c.name == name)
        .values(activity=activity),
    }


CONNECTION_WRITES = _connection_writes()


@lru_cache(maxsize=48)
def _settlement(
    *,
    final: bool,
    token: bool,
    connection: str | None,
    sample: bool,
    receipt: bool = False,
) -> Update:
    # Only cache the statement shape. All job and counter values are parameters.
    # A deleted token may have cascaded the log, so never join it to the lease.
    report = _table(db.RequestLog)
    leases = _table(db.AdmissionLease)
    trace: BindParameter[str] = bindparam("journal_trace")
    entry = (
        update(report)
        .where(report.c.trace_id == trace)
        .values(data=bindparam("summary"), monitor=bindparam("monitoring"))
    )
    release = update(leases).where(leases.c.trace_id == trace).values(connection=None)
    if final:
        release = release.values(expires=0)
    statement = release.add_cte(entry.cte())
    if receipt:
        ledger_table = _table(CostCall)
        charge = (
            update(ledger_table)
            .where(
                ledger_table.c.id == bindparam("bill_id"),
                ledger_table.c.state == "pending",
            )
            .values(
                **{
                    k: bindparam("bill_" + k, type_=ledger_table.c[k].type)
                    for k in SETTLE_FIELDS
                }
            )
        )
        statement = statement.add_cte(charge.cte())
    if token:
        statement = statement.add_cte(TOKEN_UPDATE.cte())
    if connection:
        statement = statement.add_cte(CONNECTION_WRITES[connection].cte())
    if sample:
        # A data-modifying CTE needs no result columns. The upsert runs
        # once in the same statement as the lease and accounting updates.
        statement = statement.add_cte(
            measurements.INCREMENT.columns().cte("minute_sample")
        )
    return statement


async def write(
    session: AsyncSession,
    run: "Execution",
    summary: dict[str, Any],
    *,
    final: bool,
    connection: str | None = None,
    counters: dict[str, Any] | None = None,
    sample: dict[str, Any] | None = None,
    token: dict[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
) -> None:
    statement = _settlement(
        final=final,
        token=bool(token),
        connection=connection,
        sample=bool(sample),
        receipt=bool(receipt),
    )
    if final and run.pin_key and not run.replayed:
        from inference import affinity

        await affinity.save(session, run)
    await session.exec(
        statement,
        params={
            "journal_trace": run.report["trace_id"],
            "summary": summary,
            "monitoring": run.timeline.snapshot(),
            **(counters or {}),
            **(sample or {}),
            **(token or {}),
            **(receipt or {}),
        },
    )
    if final:
        await ledger.finish(session, run)


async def close(run: "Execution") -> None:
    run.refresh_totals()
    async with AsyncSession(run.meter.engine) as s, s.begin():
        await write(s, run, run.snapshot(final=True), final=True)


async def cleanup(engine: "AsyncEngine", now: float) -> int:
    """Retire leases and distinguish interrupted work from calls in progress."""
    async with AsyncSession(engine) as s, s.begin():
        await s.exec(delete(db.SessionPin).where(col(db.SessionPin.expires) <= now))
        await s.exec(
            delete(db.ProviderCircuit).where(
                col(db.ProviderCircuit.updated) < now - 7 * 86400,
                col(db.ProviderCircuit.retry_at) < now,
            )
        )
        await s.exec(
            delete(db.OAuthRefresh).where(
                col(db.OAuthRefresh.expires) <= func.clock_timestamp()
            )
        )
        await s.exec(
            delete(db.AdmissionLease).where(
                col(db.AdmissionLease.expires) == 0,
                col(db.AdmissionLease.created) < now - 60,
            )
        )
        expired = await s.exec(
            delete(db.AdmissionLease)
            .where(
                col(db.AdmissionLease.expires) > 0,
                col(db.AdmissionLease.expires) < now - 60,
            )
            .returning(col(db.AdmissionLease.trace_id))
        )
        interrupted = [trace for (trace,) in expired]
        if interrupted:
            for row in await s.exec(
                model_select(db.RequestLog)
                .where(col(db.RequestLog.trace_id).in_(interrupted))
                .with_for_update()
            ):
                if row.data.get("outcome") == "pending":
                    row.data = {
                        **row.data,
                        "outcome": "interrupted",
                        "status": 503,
                        "total_tokens": None,
                        "usage_estimate_usd": None,
                    }
        await s.exec(
            delete(db.RequestLog).where(col(db.RequestLog.created) < now - 30 * 86400)
        )
    await ledger.recover(engine, now)
    return len(interrupted)


@overload
async def history(meter: "Meter") -> "list[dict[str, Any]]": ...


@overload
async def history(meter: "Meter", *, trace_id: str) -> "dict[str, Any]": ...


@overload
async def history(meter: "Meter", *, feedback: "Feedback") -> None: ...


async def history(
    meter: "Meter", *, trace_id: str | None = None, feedback: "Feedback | None" = None
) -> "list[dict[str, Any]] | dict[str, Any] | None":
    async with AsyncSession(meter.engine) as s, s.begin():
        _, error = await meter.authorized(s, read=True)
        if error:
            raise HTTPException(409 if error == "workspace_changed" else 401, error)
        q = model_select(db.RequestLog).where(
            col(db.RequestLog.token_id) == meter.identifier,
            col(db.RequestLog.owner) == meter.owner,
            col(db.RequestLog.scope) == scope(meter),
            col(db.RequestLog.created) >= time.time() - 30 * 86400,
        )
        if feedback:
            trace_id = feedback.trace_id
        if trace_id is None:
            rows = await s.exec(q.order_by(col(db.RequestLog.created).desc()).limit(50))
            return [row.data for row in rows]
        if len(trace_id) != 32 or not all(c in "0123456789abcdef" for c in trace_id):
            raise HTTPException(404, "trace_not_found")
        q = q.where(col(db.RequestLog.trace_id) == trace_id)
        row = (await s.exec(q.with_for_update() if feedback else q)).first()
        if not row:
            raise HTTPException(404, "trace_not_found")
        if not feedback:
            return row.data
        if row.data.get("outcome") != "completed":
            raise HTTPException(409, "trace_not_completed")
        await s.exec(
            update(CostCall)
            .where(
                col(CostCall.owner) == meter.owner,
                col(CostCall.trace_id) == feedback.trace_id,
                col(CostCall.outcome).is_not(None),
            )
            .values(accepted=feedback.accepted)
        )
        row.data = {**row.data, "feedback": feedback.model_dump(exclude={"trace_id"})}
        return None

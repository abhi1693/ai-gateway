"""Payload-free journal and PostgreSQL capacity reservation, shared by replicas."""

import hashlib
import json
import time
from functools import lru_cache
from typing import NamedTuple

import database as db
import measurements
from costs import budgets, ledger
from costs.models import CostCall
from costs.pricing import decimal
from costs.settlement import SETTLE_FIELDS
from fastapi import HTTPException
from sqlalchemy import (
    bindparam,
    case,
    column,
    delete,
    func,
    insert,
    literal_column,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.orm import load_only


# Keep SQL construction outside the workspace lock. These statements store
# only the shape of the queries. All identity and activity data is bound per call.
def _authorization(*, read, activity=False):
    owner = (
        db.select(db.Workspace.id, db.Workspace.revision)
        .where(
            db.Workspace.id == bindparam("owner_id"),
            db.Workspace.identity == bindparam("subject"),
            db.Workspace.registered_at.is_not(None),
        )
        .with_for_update(read=read)
        .cte()
    )
    query = (
        db.select(db.ApiToken, owner.c.revision)
        .join(owner, owner.c.id == db.ApiToken.owner)
        .where(db.ApiToken.digest == bindparam("credential"))
        .with_for_update(of=db.ApiToken, read=read)
    )
    if not activity:
        # Only admission updates rolling counters. Lock strength is independent.
        query = query.options(
            load_only(
                db.ApiToken.id,
                db.ApiToken.owner,
                db.ApiToken.issued_to,
                db.ApiToken.project,
                db.ApiToken.policy,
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

CONTROLLED = (
    budgets.applicable(bindparam("subject"), bindparam("owner_id"))
    .order_by(None)
    .exists()
)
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
    token: dict
    connection: dict | None
    controlled: bool
    circuit: db.ProviderCircuit | None


async def locked_activity(s, meter):
    """Lock the owner before reading the latest counters and circuit state."""
    locked = time.monotonic()
    revision, token, connection, controlled, circuit = (
        await s.exec(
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


async def observe_circuit(s, meter, revision, activity):
    import circuits

    if revision != meter.revision or not meter.breaker:
        return
    # A revoked token no longer joins to the provider's independent circuit.
    circuit = (
        activity.circuit
        if activity
        else await s.get(db.ProviderCircuit, meter.circuit_key)
    )
    await circuits.observe(s, meter, circuit)


def _admission():
    table = db.AdmissionLease
    active = table.expires > bindparam("now")
    recent = table.created > bindparam("since")
    local = table.project == bindparam("project_name")
    # One decision drives all three writes. PostgreSQL evaluates this CTE
    # after authorization has acquired the workspace and token locks in the
    # previous statement, so a waiting caller sees the last committed lease.
    busy = func.count().filter(active, table.connection == bindparam("provider"))
    rpm = func.count().filter(local, recent)
    used = func.count().filter(local, active)
    # Comparisons with a NULL limit never match (no configured limit).
    circuit = db.ProviderCircuit
    needs_probe = (
        select(circuit.model)
        .where(
            circuit.owner == bindparam("owner_id"),
            circuit.connection == bindparam("provider"),
            circuit.model == bindparam("circuit_model"),
            circuit.revision == bindparam("revision"),
            circuit.retry_at > 0,
        )
        .exists()
    )
    error = case(
        (needs_probe, "check_circuit"),
        (busy >= bindparam("provider_limit"), "provider_busy"),
        (rpm >= bindparam("rpm_limit"), "project_rpm"),
        (used >= bindparam("project_limit"), "project_limit"),
    )
    return (
        select(
            error.label("error"),
            func.min(table.created).filter(local, recent).label("oldest"),
        )
        .select_from(table)
        .where(table.owner == bindparam("owner_id"), or_(active, recent))
        .cte("admission")
    )


def scope(meter):
    return hashlib.sha256(
        json.dumps(
            [meter.revision, meter.project, meter.policy, meter.digest], sort_keys=True
        ).encode()
    ).hexdigest()


async def hold_candidate(meter, requested, fingerprint):
    from analytics import regression

    async with db.AsyncSession(meter.engine) as s:
        rows = await s.exec(
            db.select(db.RequestLog.data)
            .where(
                db.RequestLog.token_id == meter.identifier,
                db.RequestLog.owner == meter.owner,
                db.RequestLog.scope == scope(meter),
                db.RequestLog.requested == requested,
                db.RequestLog.created >= time.time() - 30 * 86400,
                # Replays must not crowd live ratings out of the safety sample.
                # Traces recorded before response caching have no cache field.
                func.coalesce(
                    db.RequestLog.data["cache"]["status"].as_string(), ""
                ).not_in(("HIT", "COALESCED")),
            )
            .order_by(db.RequestLog.created.desc())
            .limit(500)
        )
        return regression(r for r in rows if r.get("policy_id") == fingerprint)


async def duplicate(session, run, now):
    """Called under the token lock, before charging any rate or usage budget."""
    previous = (
        await session.exec(
            db.select(db.RequestLog).where(db.RequestLog.dedupe == run.dedupe)
        )
    ).first()
    if not previous:
        return False
    if previous.created > now - 86400:
        return True
    previous.dedupe = None
    await session.flush()
    return False


def _registration():
    table = db.ApiToken.__table__
    token = (
        update(table)
        .where(
            table.c.id == bindparam("credential_id"),
            table.c.owner == bindparam("owner_id"),
            table.c.issued_to == bindparam("subject"),
        )
        .values(activity=bindparam("token_activity"))
    )
    decision = _admission()
    approved = decision.c.error.is_(None)

    def guarded_insert(table, **fields):
        parameters = [
            bindparam(param, type_=table.c[col].type) for col, param in fields.items()
        ]
        return (
            insert(table)
            .from_select(list(fields), select(*parameters).where(approved))
            .cte()
        )

    lease = guarded_insert(
        db.AdmissionLease.__table__,
        trace_id="journal_trace",
        owner="owner_id",
        project="project_name",
        alias_path="alias_path",
        created="now",
        expires="lease_end",
        connection="provider",
    )
    log = guarded_insert(
        db.RequestLog.__table__,
        trace_id="journal_trace",
        owner="owner_id",
        token_id="credential_id",
        scope="job_scope",
        requested="target",
        created="now",
        dedupe="key_digest",
        data="summary",
        monitor="monitoring",
    )
    # Uncapped traffic adds the receipt to the same round trip. Policy edits
    # acquire the workspace lock first, and this is a fresh statement snapshot.
    costs = CostCall.__table__
    record = (
        insert(costs)
        .from_select(
            list(costs.c.keys()),
            select(
                *(bindparam("bill_" + col.name, type_=col.type) for col in costs.c)
            ).where(
                approved,
                ~CONTROLLED,
                bindparam("bill_id", type_=costs.c.id.type).is_not(None),
            ),
        )
        .cte()
    )
    entry = select(decision.c.error, decision.c.oldest, CONTROLLED).add_cte(
        record,
        lease,
        log,
        token.where(select(1).select_from(decision).where(approved).exists()).cte(),
    )
    return token, entry


TOKEN_UPDATE, REGISTER = _registration()


def token_values(meter, activity):
    return {
        "credential_id": meter.identifier,
        "owner_id": meter.owner,
        "subject": meter.identity,
        "token_activity": activity,
    }


async def reserve(session, meter, now, activity, prepared, job_scope):
    # Meter.begin holds the workspace and token row locks. No network work
    # occurs inside this transaction. Hold project capacity through delivery.
    import circuits

    run = meter.run
    trace = run.report["trace_id"]
    table = db.AdmissionLease
    project = run.project
    alias = run.report["requested"]
    # The workspace lock serializes competing admissions across replicas.
    # A continuation can change branches, but it never consumes two slots.
    if run.alias_limits:
        counts = await session.exec(
            db.select(func.jsonb_array_elements_text(table.alias_path), func.count())
            .where(
                table.owner == meter.owner, table.expires > now, table.trace_id != trace
            )
            .group_by(func.jsonb_array_elements_text(table.alias_path))
        )
        for key, occupied in counts:
            if key in run.alias_limits and occupied >= run.alias_limits[key]:
                return "alias_busy"
    intent = ledger.bind_intent(meter, prepared, now)
    controlled = True
    if not run.registered:
        keys = {
            **{
                "bill_" + col.name: getattr(intent, col.name, None)
                for col in CostCall.__table__.c
            },
            "owner_id": meter.owner,
            "now": now,
            "project_name": meter.project,
            "provider": meter.connection,
            "target": alias,
        }
        params = {
            **keys,
            "since": now - 60,
            "provider_limit": meter.capacity,
            "rpm_limit": project.requests_per_minute,
            "project_limit": project.concurrency,
            "alias_path": run.alias_path,
            **token_values(meter, activity),
            "journal_trace": trace,
            "lease_end": now + run.lease_seconds,
            "job_scope": job_scope,
            "key_digest": run.dedupe,
            "summary": run.snapshot(),
            "monitoring": run.timeline.snapshot(),
            "revision": meter.revision,
            "circuit_model": meter.circuit_key[2]
            if meter.breaker and meter.breaker.enabled
            else None,
        }
        error, oldest, controlled = (await session.exec(REGISTER, params=params)).one()
        if error == "check_circuit":
            # No reservation was written. Only a recovering target needs
            # another read and a probe lease under the same workspace lock.
            if error := await circuits.admit(session, meter, now):
                return error
            params["circuit_model"] = None
            error, oldest, controlled = (
                await session.exec(REGISTER, params=params)
            ).one()
        if error == "project_rpm":
            meter.retry_after = max(1, int(oldest + 61 - now))
            return "project_limit"
        if error:
            return error
        if meter.claim:
            # The job was locked by authorized() in this same transaction.
            await session.exec(
                update(db.InferenceJob)
                .where(
                    db.InferenceJob.id == meter.claim.id,
                    db.InferenceJob.owner == meter.owner,
                    db.InferenceJob.token_id == meter.identifier,
                )
                .values(
                    trace_id=trace, target=func.coalesce(db.InferenceJob.target, alias)
                )
            )
    else:
        if error := await circuits.admit(session, meter, now):
            return error
        if meter.capacity is not None:
            busy = await session.scalar(
                db.select(func.count())
                .select_from(table)
                .where(
                    table.owner == meter.owner,
                    table.expires > now,
                    table.connection == meter.connection,
                    table.trace_id != trace,
                )
            )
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


def _connection_writes():
    table = db.ConnectionUsage.__table__
    owner, name = bindparam("owner_id"), bindparam("connection_name")
    activity = bindparam("connection_activity")
    return {
        "insert": insert(table).values(owner=owner, name=name, activity=activity),
        "update": update(table)
        .where(table.c.owner == owner, table.c.name == name)
        .values(activity=activity),
    }


CONNECTION_WRITES = _connection_writes()


@lru_cache(maxsize=48)
def _settlement(*, final, token, connection, sample, receipt=False):
    # Only cache the statement shape. All job and counter values are parameters.
    # A deleted token may have cascaded the log, so never join it to the lease.
    report = db.RequestLog.__table__
    leases = db.AdmissionLease.__table__
    trace = bindparam("journal_trace")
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
        ledger_table = CostCall.__table__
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
    session,
    run,
    summary,
    *,
    final,
    connection=None,
    counters=None,
    sample=None,
    token=None,
    receipt=None,
):
    statement = _settlement(
        final=final,
        token=bool(token),
        connection=connection,
        sample=bool(sample),
        receipt=bool(receipt),
    )
    if final and run.pin_key and not run.replayed:
        import affinity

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


async def close(run):
    run.refresh_totals()
    async with db.AsyncSession(run.meter.engine) as s, s.begin():
        await write(s, run, run.snapshot(final=True), final=True)


async def cleanup(engine, now):
    """Retire leases and distinguish interrupted work from calls in progress."""
    async with db.AsyncSession(engine) as s, s.begin():
        await s.exec(delete(db.SessionPin).where(db.SessionPin.expires <= now))
        await s.exec(
            delete(db.ProviderCircuit).where(
                db.ProviderCircuit.updated < now - 7 * 86400,
                db.ProviderCircuit.retry_at < now,
            )
        )
        await s.exec(
            delete(db.OAuthRefresh).where(
                db.OAuthRefresh.expires <= func.clock_timestamp()
            )
        )
        await s.exec(
            delete(db.AdmissionLease).where(
                db.AdmissionLease.expires == 0, db.AdmissionLease.created < now - 60
            )
        )
        interrupted = (
            (
                await s.exec(
                    delete(db.AdmissionLease)
                    .where(
                        db.AdmissionLease.expires > 0,
                        db.AdmissionLease.expires < now - 60,
                    )
                    .returning(db.AdmissionLease.trace_id)
                )
            )
            .scalars()
            .all()
        )
        if interrupted:
            for row in await s.exec(
                db.select(db.RequestLog)
                .where(db.RequestLog.trace_id.in_(interrupted))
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
            delete(db.RequestLog).where(db.RequestLog.created < now - 30 * 86400)
        )
    await ledger.recover(engine, now)
    return len(interrupted)


async def history(meter, *, feedback=None):
    async with db.AsyncSession(meter.engine) as s, s.begin():
        _, error = await meter.authorized(s, read=True)
        if error:
            raise HTTPException(409 if error == "workspace_changed" else 401, error)
        q = db.select(db.RequestLog).where(
            db.RequestLog.token_id == meter.identifier,
            db.RequestLog.owner == meter.owner,
            db.RequestLog.scope == scope(meter),
            db.RequestLog.created >= time.time() - 30 * 86400,
        )
        if not feedback:
            rows = await s.exec(q.order_by(db.RequestLog.created.desc()).limit(50))
            return [row.data for row in rows]
        row = (
            await s.exec(
                q.where(db.RequestLog.trace_id == feedback.trace_id).with_for_update()
            )
        ).first()
        if not row:
            raise HTTPException(404, "trace_not_found")
        if row.data.get("outcome") != "completed":
            raise HTTPException(409, "trace_not_completed")
        await s.exec(
            update(CostCall)
            .where(
                CostCall.owner == meter.owner,
                CostCall.trace_id == feedback.trace_id,
                CostCall.outcome.is_not(None),
            )
            .values(accepted=feedback.accepted)
        )
        row.data = {**row.data, "feedback": feedback.model_dump(exclude={"trace_id"})}

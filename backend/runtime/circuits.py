"""PostgreSQL circuit breakers. Admission and settlement hold the workspace lock."""

import math
import time

import database as db
from failover import TRANSIENT
from settings import CircuitBreaker, Strict

DEFAULT = CircuitBreaker()
UNHEALTHY = TRANSIENT | {"timeout", "interrupted", "invalid_response", "slow_call"}


class Health(Strict):
    model: str | None
    state: str
    failures: int
    reason: str
    retry_at: int | None


def policy(cfg, name):
    settings = cfg.features.get(name)
    return (
        settings.circuit_breaker if settings and settings.circuit_breaker else DEFAULT
    )


def key(config, model):
    return model if config.scope == "model" else ""


def delay(row, config, now):
    if not config.enabled or not row.retry_at:
        return 0
    if row.retry_at > now:
        return math.ceil(row.retry_at - now)
    # A dead replica cannot hold a recovery slot beyond its admission lease.
    pending = [end for end in row.probes.values() if end > now]
    if len(pending) >= config.recovery_probes:
        return math.ceil(min(pending) - now)
    return 0


async def describe(s, owner, revision):
    table = db.ProviderCircuit
    result = {}
    now = time.time()
    for row in await s.exec(
        db.select(table)
        .where(table.owner == owner, table.revision == revision)
        .order_by(table.connection, table.model)
    ):
        state = (
            "open" if row.retry_at > now else "half_open" if row.retry_at else "closed"
        )
        result.setdefault(row.connection, []).append(
            Health(
                model=row.model or None,
                state=state,
                failures=row.failures,
                reason=row.reason,
                retry_at=math.ceil(row.retry_at) if row.retry_at else None,
            ).model_dump()
        )
    return result


def cooling(cfg, details):
    """Ranking snapshot only. Concurrent recovery probes are claimed in admit()."""
    now = time.time()
    return {
        (name, row.model): wait
        for name, info in details.items()
        for row in info.get("circuits", ())
        if (wait := delay(row, policy(cfg, name), now))
    }


async def admit(s, meter, now):
    config = meter.breaker
    if not config or not config.enabled:
        return None
    row = await s.get(db.ProviderCircuit, meter.circuit_key)
    if not row or row.revision != meter.revision or not row.retry_at:
        return None
    if wait := delay(row, config, now):
        meter.retry_after = wait
        meter.call["circuit"] = "open" if row.retry_at > now else "half_open"
        return "provider_cooling_down"
    # Publish the lease only after all other admission checks have succeeded.
    meter.probe = row
    return None


def claim(meter, now):
    if row := meter.probe:
        row.updated = now
        row.probes = {
            **{k: v for k, v in row.probes.items() if v > now},
            meter.run.report["trace_id"]: now + meter.run.lease_seconds,
        }
        meter.call["circuit"] = "half_open"


async def observe(s, meter, row):
    """Count upstream availability, independently of local validation and user cancellations."""
    config = meter.breaker
    if not config:
        return
    obs = meter.observation
    reason = obs.failure
    if (
        obs.finished
        and obs.dispatched
        and not reason
        and (
            config.slow_call_ms
            and 1000 * (obs.finished - obs.dispatched) > config.slow_call_ms
        )
    ):
        reason = "slow_call"
        meter.call["slow"] = True
    failed = reason in UNHEALTHY and config.enabled
    auth = reason in ("authentication", "forbidden")
    healthy = bool(obs.finished and not reason)
    if not (failed or auth or healthy or meter.probe):
        return
    now = time.time()
    if row and row.revision == meter.revision and row.retry_at:
        trace = meter.run.report["trace_id"]
        if not meter.probe or trace not in row.probes:
            # An earlier call finishing late cannot undo a newer open circuit.
            return
        row.probes = {k: v for k, v in row.probes.items() if k != trace}
    elif meter.probe:
        # Another probe has already closed or replaced this generation.
        return
    if healthy:
        if row:
            await s.delete(row)
        return
    if not failed and not auth:
        return
    if not row:
        owner, connection, model = meter.circuit_key
        row = db.ProviderCircuit(
            owner=owner,
            connection=connection,
            model=model,
            revision=meter.revision,
            updated=now,
            reason=reason,
        )
        s.add(row)
    if row.revision != meter.revision or auth:
        row.revision = meter.revision
        row.failures = row.openings = row.retry_at = 0
        row.probes = {}
    row.reason = reason
    row.updated = now
    if auth:
        # Do not route around authentication or access failures.
        return
    row.failures += 1
    if row.retry_at or row.failures >= config.failure_threshold:
        seconds = min(
            config.max_cooldown_seconds,
            config.cooldown_seconds * 2 ** min(row.openings, 17),
        )
        row.openings += 1
        row.retry_at = now + seconds
        row.probes = {}
        meter.call["circuit"] = "open"
        meter.call["cooldown_seconds"] = seconds

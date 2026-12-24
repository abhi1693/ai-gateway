"""PostgreSQL circuit breakers. Admission and settlement hold the workspace lock."""

import math
import time
from typing import TYPE_CHECKING, Any

from config.settings import CircuitBreaker, Strict
from inference.failover import TRANSIENT
from sqlmodel import col, select
from storage import database as db

if TYPE_CHECKING:
    from config.settings import Settings
    from identity.token_policy import Meter
    from sqlmodel.ext.asyncio.session import AsyncSession

DEFAULT = CircuitBreaker()
UNHEALTHY = TRANSIENT | {"timeout", "interrupted", "invalid_response", "slow_call"}


class Health(Strict):
    model: str | None
    state: str
    failures: int
    reason: str
    retry_at: int | None


def policy(cfg: "Settings", name: str) -> CircuitBreaker:
    settings = cfg.features.get(name)
    return (
        settings.circuit_breaker if settings and settings.circuit_breaker else DEFAULT
    )


def key(config: CircuitBreaker, model: str) -> str:
    return model if config.scope == "model" else ""


def delay(row: db.ProviderCircuit, config: CircuitBreaker, now: float) -> int:
    if not config.enabled or not row.retry_at:
        return 0
    if row.retry_at > now:
        return math.ceil(row.retry_at - now)
    # A dead replica cannot hold a recovery slot beyond its admission lease.
    pending = [end for end in row.probes.values() if end > now]
    if len(pending) >= config.recovery_probes:
        return math.ceil(min(pending) - now)
    return 0


async def describe(
    s: "AsyncSession", owner: str, revision: int
) -> dict[str, list[dict[str, Any]]]:
    table = db.ProviderCircuit
    result: dict[str, list[dict[str, Any]]] = {}
    now = time.time()
    for row in await s.exec(
        select(table)
        .where(table.owner == owner, table.revision == revision)
        .order_by(col(table.connection), col(table.model))
    ):
        if row.retry_at > now:
            state = "open"
        else:
            state = "half_open" if row.retry_at else "closed"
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


def cooling(
    cfg: "Settings", details: "dict[str, dict[str, Any]]"
) -> dict[tuple[str, str], int]:
    """Ranking snapshot only. Concurrent recovery probes are claimed in admit()."""
    now = time.time()
    return {
        (name, row.model): wait
        for name, info in details.items()
        for row in info.get("circuits", ())
        if (wait := delay(row, policy(cfg, name), now))
    }


async def admit(s: "AsyncSession", meter: "Meter", now: float) -> str | None:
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


def claim(meter: "Meter", now: float) -> None:
    if row := meter.probe:
        assert meter.run is not None
        row.updated = now
        row.probes = {
            **{k: v for k, v in row.probes.items() if v > now},
            meter.run.report["trace_id"]: now + meter.run.lease_seconds,
        }
        meter.call["circuit"] = "half_open"


def _failure_reason(meter: "Meter", config: CircuitBreaker) -> str | None:
    obs = meter.observation
    threshold = config.slow_call_ms
    if obs.failure or not threshold or not obs.finished or not obs.dispatched:
        return obs.failure
    if 1000 * (obs.finished - obs.dispatched) > threshold:
        meter.call["slow"] = True
        return "slow_call"
    return None


def _accept_observation(meter: "Meter", row: db.ProviderCircuit | None) -> bool:
    """Only an active recovery probe may change an open circuit."""
    if not row or row.revision != meter.revision or not row.retry_at:
        # Another probe may already have closed or replaced this generation.
        return not meter.probe
    if not meter.probe or meter.run is None:
        # A regular call started before the circuit opened.
        return False
    trace = meter.run.report["trace_id"]
    if trace not in row.probes:
        return False
    row.probes = {k: v for k, v in row.probes.items() if k != trace}
    return True


async def observe(
    s: "AsyncSession", meter: "Meter", row: db.ProviderCircuit | None
) -> None:
    """Count upstream availability independently of local validation and cancellation."""
    if not meter.breaker:
        return
    reason = _failure_reason(meter, meter.breaker)
    if not _accept_observation(meter, row):
        return
    if not reason:
        if row and meter.observation.finished:
            await s.delete(row)
        return
    auth = reason in ("authentication", "forbidden")
    if auth or (meter.breaker.enabled and reason in UNHEALTHY):
        _record_failure(s, meter, row, reason, meter.breaker, auth=auth)


def _record_failure(
    s: "AsyncSession",
    meter: "Meter",
    row: db.ProviderCircuit | None,
    reason: str,
    config: CircuitBreaker,
    *,
    auth: bool,
) -> None:
    now = time.time()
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

"""Per-credential grants narrow the current project at request time."""

import asyncio
import time
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from api import console
from concurrency.async_work import complete, compute
from config.settings import Name, Project, Settings, Strict
from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy import Row, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession as SQLAlchemySession
from sqlmodel import col
from sqlmodel.ext.asyncio.session import AsyncSession

if TYPE_CHECKING:
    from caching.runtime import Exchange
    from config.settings import CircuitBreaker
    from costs.journal import SettlementActivity
    from costs.messages import Blocked
    from costs.models import CostCall
    from costs.pricing import Pricing, Receipt
    from inference.execution import Execution
    from inference.pool import Account
    from model_registry.resolve import Binding
    from observability.timeline import CallLink
    from storage.database import ApiToken, ProviderCircuit
    from storage.job_store import Claim


class Policy(Strict):
    # None grants normal project access. An empty list after alias deletion grants nothing.
    aliases: list[Name] | None = Field(default=None, max_length=128)
    connections: list[str] | None = Field(default=None, max_length=128)
    models: list[str] | None = Field(default=None, max_length=512)
    expires: int | None = Field(default=None, gt=0, le=253402300799)
    rpm: int | None = Field(default=None, ge=1, le=10000)
    budget: int | None = Field(default=None, ge=1, le=10**12)
    period: Literal["day", "month"] = "month"
    paused: bool = False

    @model_validator(mode="after")
    def valid(self) -> "Policy":
        if self.models is not None and (
            not self.models
            or any(not 1 <= len(m) <= 256 or not m.isprintable() for m in self.models)
        ):
            raise ValueError("Invalid model selection")
        return self

    def active(self) -> bool:
        return not self.paused and (self.expires is None or self.expires > time.time())

    def restricted(self) -> bool:
        return (
            self.aliases is not None
            or self.connections is not None
            or self.models is not None
            or self.rpm is not None
            or self.budget is not None
        )

    def allows_alias(self, name: str) -> bool:
        return self.aliases is None or name in self.aliases

    def narrow(self, project: Project, accounts: Collection[str]) -> Project:
        if self.connections is None:
            return project
        allowed = set(self.connections)
        pins = frozenset(
            name
            for name in accounts
            if "codex/" + name in allowed and (not project.pin or name == project.pin)
        )
        sources = [
            name
            for name in project.providers
            if (bool(pins) if name == "codex" else "provider/" + name in allowed)
        ]
        return project.model_copy(update={"pin": pins, "providers": sources})

    def _validate_aliases(self, cfg: Settings, project: Project) -> None:
        if self.aliases is None:
            return
        if (
            not self.aliases
            or len(set(self.aliases)) != len(self.aliases)
            or set(self.aliases) - cfg.aliases.keys()
        ):
            raise ValueError("Choose existing aliases")
        allowed = self.narrow(project, cfg.accounts)
        from inference.alias_graph import leaves
        from inference.routing import grants

        names = grants(cfg, allowed)
        for key in self.aliases:
            alias = cfg.aliases[key]
            if (
                not alias.published
                or not any(
                    t.connection in names
                    and (not t.model or self.models is None or t.model in self.models)
                    for t in leaves(cfg, alias, key)
                )
                or any(
                    aux
                    and (
                        aux.connection not in names
                        or (self.models is not None and aux.model not in self.models)
                    )
                    for aux in (alias.decision, alias.evaluator)
                )
            ):
                raise ValueError("Include the alias's connections and models")

    def validate_access(self, cfg: Settings, project: str) -> None:
        p = cfg.projects[project]
        if self.expires is not None and self.expires <= time.time():
            raise ValueError("Expiration must be in the future")
        self._validate_aliases(cfg, p)
        if self.connections is not None:
            possible = {"provider/" + n for n in p.providers if n != "codex"}
            if "codex" in p.providers:
                possible.update(
                    "codex/" + n for n in cfg.accounts if not p.pin or n == p.pin
                )
            if not self.connections or set(self.connections) - possible:
                raise ValueError("Choose connections available to this project")


def window(period: str, now: float) -> str:
    return datetime.fromtimestamp(now, UTC).strftime(
        "%Y-%m-%d" if period == "day" else "%Y-%m"
    )


def until_reset(period: str, now: float) -> int:
    midnight = datetime.fromtimestamp(now, UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    if period == "day":
        end = midnight + timedelta(days=1)
    else:
        end = (midnight.replace(day=1) + timedelta(days=32)).replace(day=1)
    return int(end.timestamp()) - int(now)


def usage(activity: dict[str, Any], period: str, now: float) -> dict[str, Any]:
    return (
        activity.get(period, {})
        if activity.get(period, {}).get("window") == window(period, now)
        else {}
    )


def update_usage(
    activity: dict[str, Any], meter: "Meter", total: int, *, count_request: bool = False
) -> None:
    """Settle only windows that still contain the request's start time."""
    now = time.time()
    for period in ("day", "month"):
        key = window(period, meter.started)
        if key != window(period, now):
            continue
        old = activity.get(period, {})
        if old.get("window") != key:
            old = {}
        counters = {
            "window": key,
            "tokens": old.get("tokens", 0) + total,
            "unreported": old.get("unreported", 0) + int(meter.sent and not total),
        }
        if count_request:
            counters["requests"] = old.get("requests", 0) + 1
        activity[period] = counters


TokenState = Literal[
    "active", "expired", "paused", "no_accounts", "budget_blocked", "pending"
]


class BudgetState(NamedTuple):
    used: int
    unreported: int
    exhausted: bool
    pending: bool


def budget_state(policy: Policy, activity: dict[str, Any], now: float) -> BudgetState:
    current = usage(activity, policy.period, now)
    used = current.get("tokens", 0)
    unreported = current.get("unreported", 0)
    exhausted = bool(policy.budget and (used >= policy.budget or unreported))
    pending = bool(
        policy.budget
        and activity.get("pending")
        and window(policy.period, activity["pending"]) == window(policy.period, now)
    )
    return BudgetState(used, unreported, exhausted, pending)


def snapshot(policy: Policy, activity: dict[str, Any], now: float) -> dict[str, Any]:
    """One display status for the workspace and account token lists."""
    budget = budget_state(policy, activity, now)
    status: TokenState = "active"
    if policy.expires and policy.expires <= now:
        status = "expired"
    elif policy.paused:
        status = "paused"
    elif policy.connections == []:
        status = "no_accounts"
    elif budget.exhausted:
        status = "budget_blocked"
    elif budget.pending:
        status = "pending"
    return {
        "status": status,
        "used": budget.used,
        "unreported": budget.unreported,
        "pending": budget.pending,
    }


def describe(t: "ApiToken") -> dict[str, Any]:
    policy = Policy.model_validate(t.policy)
    return {
        "id": t.id,
        "name": t.label,
        "created": t.created,
        "project": t.project,
        "policy": policy.model_dump(),
        **snapshot(policy, t.activity, time.time()),
        "last_used": t.activity.get("last_used"),
        "requests": t.activity.get("requests", 0),
    }


class Meter:
    """Count chat requests and reported token usage, including streaming responses."""

    # Populated during routing and admission. Presence of pricing marks a priced call.
    registry: dict[str, "Binding"]
    pricing: "Pricing"
    operation: str | None
    input_bound: int
    output_bound: int | None
    unbounded: bool
    stream_requested: bool
    routed: bool
    can_count_input: bool
    provider_input_tokens: int | None
    call_start: float
    call: dict[str, Any]
    link: "CallLink"
    intent: "CostCall"
    selected_account: "Account"
    target: str
    circuit_key: tuple[str, str, str]
    persisted_intent: bool
    cost_id: str

    def __init__(
        self,
        engine: AsyncEngine,
        token: "ApiToken | Row[Any]",
        revision: int,
        *,
        claim: "Claim | None" = None,
        playground_author: str | None = None,
    ) -> None:
        self.cost_denial: Blocked | None = None
        self.claim = claim
        self.playground_author = playground_author
        self.owner = token.owner
        self.identity = token.issued_to
        self.revision = revision
        self.connection: str | None = None
        self.report: dict[str, Any] | None = None
        self.engine = engine
        self.digest = token.digest
        self.identifier = token.id
        self.policy = token.policy
        self.project = token.project
        from observability.measurements import Observation

        self.observation = Observation()
        from observability.usage import Usage

        self.stats = Usage()
        self.enforced = getattr(token, "cost_enforced", True)
        self.capacity: int | None = None
        self.run: Execution | None = None
        self.role = "answer"
        self.operations: dict[str, str] = {}
        self.searches: set[str] = set()
        self.searxng: dict[str, Any] | None = None
        self.include_search_query = True
        self.retry_after = 1
        self.started: float = 0
        self.sent = False
        self.priming = False
        self.breaker: CircuitBreaker | None = None
        self.probe: ProviderCircuit | None = None
        self.replay: Exchange | None = None

    def require_run(self) -> "Execution":
        """A token-only meter cannot own a request lease or a recovery probe."""
        if self.run is None:
            raise HTTPException(503, "configuration_unavailable")
        return self.run

    async def authorized(
        self, session: AsyncSession, *, read: bool = False, admission: bool = False
    ) -> tuple[tuple["ApiToken", Policy, bool] | None, str | None]:
        """Acquire locks in the same order as owner and permission changes."""
        from costs import journal

        row = (
            await SQLAlchemySession.execute(
                session,
                journal.ADMISSION if admission else journal.AUTHORIZATION[read],
                params={
                    "owner_id": self.owner,
                    "subject": self.identity,
                    "credential": self.digest,
                },
            )
        ).first()
        if not row:
            return None, "invalid_api_key"
        token, revision = row[:2]
        if revision != self.revision:
            return None, "workspace_changed"
        if (
            not token
            or token.id != self.identifier
            or token.owner != self.owner
            or token.issued_to != self.identity
            or token.policy != self.policy
            or token.project != self.project
        ):
            return None, "invalid_api_key"
        policy = Policy.model_validate(token.policy)
        if not policy.active():
            return None, "invalid_api_key"
        if self.claim and not await self.claim.valid(session, self, read=read):
            return None, "execution_expired"
        return (token, policy, admission and row.has_window), None

    async def recheck(self) -> str | None:
        """For adapters with a potentially slow handshake after admission."""

        async with AsyncSession(self.engine) as session:
            return (await self.authorized(session, read=True))[1]

    async def waiter_error(self, run: "Execution") -> str | None:
        """Wake-up checks never register a request, lease, or provider hold."""
        from costs import journal

        async with AsyncSession(self.engine) as s, s.begin():
            _, error = await self.authorized(s, read=True)
            if (
                not error
                and run.dedupe
                and await journal.duplicate(s, run, time.time())
            ):
                return "duplicate_request"
            return error

    async def admit_replay(self, run: "Execution", guard: "Exchange") -> str | None:
        self.run = run
        self.replay = guard
        return await self.admit()

    def reserve_activity(
        self,
        activity: dict[str, Any],
        policy: Policy,
        now: float,
        *,
        continuation: bool,
        count_only: bool = False,
    ) -> str | None:
        """Stage token counters on a copy until admission succeeds."""
        if policy.budget and not count_only:
            budget = budget_state(policy, activity, now)
            if budget.exhausted:
                self.retry_after = until_reset(policy.period, now)
                return "token_budget_exhausted"
            # A replay consumes a request slot but needs no provider hold.
            if not self.replay:
                if budget.pending:
                    return "token_budget_pending"
                activity["pending"] = now
        activity.update(
            requests=activity.get("requests", 0) + int(not continuation),
            last_used=int(now),
        )
        return None

    async def _checkout(self, session: AsyncSession, *, atomic: bool = False) -> None:
        if self.run:
            start = time.monotonic()
            options = {"isolation_level": "AUTOCOMMIT"} if atomic else None
            await session.connection(execution_options=options)
            self.run.timeline.mark("database_checkout", start)

    def can_register_directly(self, continuation: bool) -> bool:
        """Leave specialized admission checks on the staged transaction path."""
        if (
            not self.run
            or continuation
            or self.run.registered
            or self.run.dedupe
            or self.run.alias_limits
            or self.claim
            or self.replay
        ):
            return False
        policy = Policy.model_validate(self.policy)
        return not (policy.rpm or policy.budget or policy.expires or policy.paused)

    async def begin(self, continuation: bool = False) -> str | None:
        """The classifier already consumed the request slot on a continuation.
        Revalidate grants and reserve the remaining budget for the answer.
        """
        from costs import ledger

        # Only request-local work may run ahead of the authorization lock.
        prepared = None
        if self.run:
            prepared = ledger.prepare_intent(self, time.time())
            self.run.refresh_totals()
        # Commit the rate slot only after every admission check succeeds.
        async with AsyncSession(self.engine) as s:
            result = await self._reserve(s, prepared, continuation)
            if isinstance(result, str):
                return result
            await s.commit()
        self.started = result
        if self.run:
            self.run.registered = True
            console.annotate(trace=self.run.report["trace_id"])
        return None

    async def admit_count(self) -> str | None:
        """Commit a request slot without opening a generation or token hold."""

        if self.run or self.started:
            raise RuntimeError("Expected a fresh meter")
        async with AsyncSession(self.engine) as session:
            result = await self._reserve(session, None, False, count_only=True)
            if isinstance(result, str):
                return result
            await session.commit()
            return None

    async def _reserve_slot(
        self,
        s: AsyncSession,
        policy: Policy,
        has_window: bool,
        now: float,
        continuation: bool,
    ) -> str | None:
        from costs import journal

        if (
            self.run
            and self.run.dedupe
            and not self.run.registered
            and await journal.duplicate(s, self.run, now)
        ):
            return "duplicate_request"
        if policy.rpm or has_window:
            oldest = await s.scalar(
                journal.RATE_WINDOW,
                params={
                    "digest": self.digest,
                    "cutoff": now - 60,
                    "rpm": policy.rpm or 0,
                    "continuation": continuation,
                    "stamp": now,
                },
            )
            if oldest is not None:
                self.retry_after = max(1, int(oldest + 61 - now))
                return "token_rate_limit"
        return None

    async def _reserve(
        self,
        s: AsyncSession,
        prepared: "CostCall | None",
        continuation: bool,
        *,
        count_only: bool = False,
    ) -> float | str:
        """Return the reservation timestamp or a denial code."""
        from costs import journal, ledger

        job_scope = journal.scope(self)
        direct = self.can_register_directly(continuation)
        atomic = direct and not self.enforced
        await self._checkout(s, atomic=atomic)
        if direct:
            run = self.require_run()
            locked = time.monotonic()
            registration = await journal.register(
                s, self, prepared, job_scope, atomic=atomic
            )
            run.timeline.mark("authorization_query", locked)
            if not registration.error:
                controlled, now = registration.grant()
                intent = ledger.bind_intent(self, prepared, now)
                error = await journal.finish_reservation(
                    s, self, intent, now, controlled
                )
                return error or now
            if registration.error != "recheck":
                return registration.error
            # Release shared locks before taking the exclusive workspace lock.
            await s.rollback()

        return await self._reserve_staged(
            s, prepared, job_scope, continuation, count_only=count_only
        )

    async def _reserve_staged(
        self,
        s: AsyncSession,
        prepared: "CostCall | None",
        job_scope: str,
        continuation: bool,
        *,
        count_only: bool,
    ) -> float | str:
        from costs import journal

        # A changed grant, stale window, day rollover or recovering circuit
        # needs the staged checks. The combined operation made no writes.
        locked = time.monotonic()
        grant, error = await self.authorized(s, admission=True)
        if self.run:
            self.run.timeline.mark("authorization_query", locked)
        if error or grant is None:
            return error or "invalid_api_key"
        token, policy, has_window = grant
        now = time.time()
        if error := await self._reserve_slot(s, policy, has_window, now, continuation):
            return error
        activity = dict(token.activity)
        if error := self.reserve_activity(
            activity, policy, now, continuation=continuation, count_only=count_only
        ):
            return error
        if self.replay and not await self.replay.valid_for_admission(s):
            return "cache_fill_invalidated"
        if self.run:
            if error := await journal.reserve(
                s, self, now, activity, prepared, job_scope
            ):
                return error
            if self.replay and not await self.replay.owns_record():
                return "cache_fill_invalidated"
        else:
            token.activity = activity
        return now

    async def admit(self, continuation: bool = False) -> str | None:
        start = time.monotonic()
        try:
            return await complete(self.begin(True) if continuation else self.begin())
        except asyncio.CancelledError:
            # A disconnect and a shutdown may arrive together. Once the
            # transaction committed, release its reservation before unwinding.
            if self.started and not self.replay:
                await self.close()
            raise
        finally:
            if self.run:
                self.run.timeline.mark("admission", start)

    def dispatch(self) -> None:
        self.sent = True
        if self.run and self.run.reuse:
            self.run.reuse.dispatched()
        self.observation.dispatch()
        console.dispatch(self.role)

    def _activity(self, previous: dict[str, Any], total: int) -> dict[str, Any]:
        a = dict(previous)
        if a.get("pending") == self.started:
            a.pop("pending")
        update_usage(a, self, total)
        return a

    async def _connection_update(
        self,
        s: AsyncSession,
        revision: int,
        activity: "SettlementActivity | None",
        total: int,
    ) -> tuple[str | None, dict[str, Any] | None, dict[str, Any] | None]:
        from observability import measurements
        from observability.connection_usage import activity_update
        from storage import database as db

        if revision != self.revision or not self.connection:
            return None, None, None
        if not (self.sent or self.report or self.observation.dispatched):
            return None, None, None

        # Revocation removes the token and its journal entry while
        # the independent connection counters and lease still exist.
        previous = (
            activity.connection
            if activity
            else await s.scalar(
                select(col(db.ConnectionUsage.activity)).where(
                    col(db.ConnectionUsage.owner) == self.owner,
                    col(db.ConnectionUsage.name) == self.connection,
                )
            )
        )
        sample = None
        if self.run:
            sample = measurements.sample(self)
        else:
            await measurements.record(s, self)
        connection = "insert" if previous is None else "update"
        counters = {
            "owner_id": self.owner,
            "connection_name": self.connection,
            "connection_activity": activity_update(self, previous, total),
        }
        return connection, counters, sample

    async def _persist(
        self,
        s: AsyncSession,
        revision: int,
        activity: "SettlementActivity | None",
        total: int,
        bill: "Receipt | None",
        *,
        final: bool,
    ) -> None:
        from costs import journal, ledger

        token = (
            journal.token_values(self, self._activity(activity.token, total))
            if activity
            else None
        )
        connection, counters, sample = await self._connection_update(
            s, revision, activity, total
        )
        if not self.run:
            if token:
                await s.exec(journal.TOKEN_UPDATE, params=token)
            if connection:
                await s.exec(journal.CONNECTION_WRITES[connection], params=counters)
            return

        await journal.observe_circuit(s, self, revision, activity)
        summary = self.run.snapshot(final=final)
        receipt = await ledger.settle(
            s,
            self,
            bill,
            outcome=summary if final else None,
            controlled=self.persisted_intent or not activity or activity.controlled,
        )
        await journal.write(
            s,
            self.run,
            summary,
            final=final,
            connection=connection,
            counters=counters,
            receipt=receipt,
            sample=sample,
            token=token,
        )

    async def finish(self) -> None:
        from costs import journal

        if self.observation.content is not None:
            if self.observation.valid is None:
                await compute(self.observation.check_output)
            else:
                # The alias already verified the exact output.
                self.observation.content = self.observation.schema = None
        bill = None
        if self.run:
            bill = self.run.record_usage(self)
            self.run.refresh_totals()
        total = self.stats.get("total_tokens") or 0
        final = bool(self.run and self.role == "answer" and self.run.status)
        async with AsyncSession(self.engine) as s:
            if not final or not await journal.settle_request(s, self, bill):
                await self._checkout(s)
                revision, activity = await journal.locked_activity(s, self)
                await self._persist(s, revision, activity, total, bill, final=final)
            await s.commit()
        if final and self.run:
            self.run.settled = True
        if (
            self.run
            and self.run.reuse
            and self.role == "answer"
            and self.observation.dispatched is not None
        ):
            self.run.reuse.record_prompt_usage(self.stats)

    async def close(self) -> None:
        start = time.monotonic()
        try:
            await complete(self.finish())
        except SQLAlchemyError:
            # Never blindly retry a commit whose result is unknown. A budget
            # reservation stays in force. Preserve reported counters in a
            # best-effort final journal entry if PostgreSQL becomes reachable.
            if self.run:
                self.run.status = 503
                self.run.record_usage(self)
            raise
        except asyncio.CancelledError:
            if self.run:
                self.run.cancel()
                self.run.settled = False
            raise
        finally:
            if self.run:
                self.run.timeline.mark("settlement", start)

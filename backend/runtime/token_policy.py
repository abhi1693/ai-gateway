"""Per-credential grants narrow the current project at request time."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from typing import Literal, NamedTuple

import console
from async_work import complete, compute
from pydantic import Field, model_validator
from settings import Name, Strict
from sqlalchemy.exc import SQLAlchemyError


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
    def valid(self):
        if self.models is not None and (
            not self.models
            or any(not 1 <= len(m) <= 256 or not m.isprintable() for m in self.models)
        ):
            raise ValueError("Invalid model selection")
        return self

    def active(self):
        return not self.paused and (self.expires is None or self.expires > time.time())

    def restricted(self):
        return (
            self.aliases is not None
            or self.connections is not None
            or self.models is not None
            or self.rpm
            or self.budget
        )

    def allows_alias(self, name):
        return self.aliases is None or name in self.aliases

    def narrow(self, project, accounts):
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

    def validate_access(self, cfg, project):
        p = cfg.projects[project]
        if self.expires is not None and self.expires <= time.time():
            raise ValueError("Expiration must be in the future")
        if self.aliases is not None:
            if (
                not self.aliases
                or len(set(self.aliases)) != len(self.aliases)
                or set(self.aliases) - cfg.aliases.keys()
            ):
                raise ValueError("Choose existing aliases")
            allowed = self.narrow(p, cfg.accounts)
            from alias_graph import leaves
            from routing import grants

            names = grants(cfg, allowed)
            for key in self.aliases:
                alias = cfg.aliases[key]
                if (
                    not alias.published
                    or not any(
                        t.connection in names
                        and (
                            not t.model or self.models is None or t.model in self.models
                        )
                        for t in leaves(cfg, alias, key)
                    )
                    or any(
                        aux
                        and (
                            aux.connection not in names
                            or self.models is not None
                            and aux.model not in self.models
                        )
                        for aux in (alias.decision, alias.evaluator)
                    )
                ):
                    raise ValueError("Include the alias's connections and models")
        if self.connections is not None:
            possible = {"provider/" + n for n in p.providers if n != "codex"}
            if "codex" in p.providers:
                possible.update(
                    "codex/" + n for n in cfg.accounts if not p.pin or n == p.pin
                )
            if not self.connections or set(self.connections) - possible:
                raise ValueError("Choose connections available to this project")


def window(period, now):
    return datetime.fromtimestamp(now, UTC).strftime(
        "%Y-%m-%d" if period == "day" else "%Y-%m"
    )


def until_reset(period, now):
    midnight = datetime.fromtimestamp(now, UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    if period == "day":
        end = midnight + timedelta(days=1)
    else:
        end = (midnight.replace(day=1) + timedelta(days=32)).replace(day=1)
    return int(end.timestamp()) - int(now)


def usage(activity, period, now):
    return (
        activity.get(period, {})
        if activity.get(period, {}).get("window") == window(period, now)
        else {}
    )


def update_usage(activity, meter, total, *, count_request=False):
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


def budget_state(policy: Policy, activity: dict, now: float) -> BudgetState:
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


def snapshot(policy: Policy, activity: dict, now: float):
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


def describe(t):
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

    def __init__(self, engine, token, revision, *, claim=None):
        self.claim = claim
        self.owner = token.owner
        self.identity = token.issued_to
        self.revision = revision
        self.connection = None
        self.report = None
        self.engine = engine
        self.digest = token.digest
        self.identifier = token.id
        self.policy = token.policy
        self.project = token.project
        from measurements import Observation

        self.observation = Observation()
        from usage import Usage

        self.stats = Usage()
        self.enforced = getattr(token, "cost_enforced", True)
        self.capacity = None
        self.run = None
        self.role = "answer"
        self.operations = {}
        self.searches = set()
        self.searxng = None
        self.include_search_query = True
        self.retry_after = 1
        self.started = 0
        self.sent = False
        self.priming = False
        self.breaker = None
        self.probe = None
        self.replay = None

    async def authorized(self, session, *, read=False):
        """Acquire locks in the same order as owner and permission changes."""
        import journal

        row = (
            await session.exec(
                journal.AUTHORIZATION[read],
                params={
                    "owner_id": self.owner,
                    "subject": self.identity,
                    "credential": self.digest,
                },
            )
        ).first()
        if not row:
            return None, "invalid_api_key"
        token, revision = row
        if revision != self.revision:
            return None, "workspace_changed"
        if (
            not token
            or token.id != self.identifier
            or token.owner != self.owner
            or token.issued_to != self.identity
            or token.policy != self.policy
            or token.project != self.project
            or not Policy.model_validate(token.policy).active()
        ):
            return None, "invalid_api_key"
        if self.claim and not await self.claim.valid(session, self, read=read):
            return None, "execution_expired"
        return token, None

    async def recheck(self):
        """For adapters with a potentially slow handshake after admission."""
        import database as db

        async with db.AsyncSession(self.engine) as session:
            return (await self.authorized(session, read=True))[1]

    async def waiter_error(self, run):
        """Wake-up checks never register a request, lease, or provider hold."""
        import database as db
        import journal

        async with db.AsyncSession(self.engine) as s, s.begin():
            _, error = await self.authorized(s, read=True)
            if (
                not error
                and run.dedupe
                and await journal.duplicate(s, run, time.time())
            ):
                return "duplicate_request"
            return error

    async def admit_replay(self, run, guard):
        self.run = run
        self.replay = guard
        return await self.admit()

    def reserve_activity(self, activity, policy, now, *, continuation):
        """Stage token counters on a copy until admission succeeds."""
        recent = (
            [t for t in activity.get("recent", []) if t > now - 60]
            if policy.rpm
            else []
        )
        if policy.rpm and not continuation:
            if len(recent) >= policy.rpm:
                self.retry_after = max(1, int(recent[0] + 61 - now))
                return "token_rate_limit"
            recent.append(now)
        if policy.budget:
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
            recent=recent,
        )
        return None

    async def _checkout(self, session):
        if self.run:
            start = time.monotonic()
            await session.connection()
            self.run.timeline.mark("database_checkout", start)

    async def begin(self, continuation=False):
        """The classifier already consumed the request slot on a continuation.
        Revalidate grants and reserve the remaining budget for the answer.
        """
        import database as db

        async with db.AsyncSession(self.engine) as s, s.begin():
            await self._checkout(s)
            locked = time.monotonic()
            t, error = await self.authorized(s)
            if self.run:
                self.run.timeline.mark("authorization_query", locked)
            if error:
                return error
            p = Policy.model_validate(t.policy)
            now = time.time()
            if self.run and self.run.dedupe and not self.run.registered:
                from journal import duplicate

                if await duplicate(s, self.run, now):
                    return "duplicate_request"
            activity = dict(t.activity)
            if error := self.reserve_activity(
                activity, p, now, continuation=continuation
            ):
                return error
            if self.replay and not await self.replay.valid_for_admission(s):
                return "cache_fill_invalidated"
            if self.run:
                from journal import reserve

                if error := await reserve(s, self, now, activity):
                    return error
                if self.replay and not await self.replay.owns_record():
                    await s.rollback()
                    return "cache_fill_invalidated"
            else:
                t.activity = activity
        self.started = now
        if self.run:
            self.run.registered = True
            console.annotate(trace=self.run.report["trace_id"])
        return None

    async def admit(self, continuation=False):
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

    def dispatch(self):
        self.sent = True
        if self.run and self.run.reuse:
            self.run.reuse.dispatched()
        self.observation.dispatch()
        console.dispatch(self.role)

    def _activity(self, previous, total):
        a = dict(previous)
        if a.get("pending") == self.started:
            a.pop("pending")
        update_usage(a, self, total)
        return a

    async def _connection_update(self, s, revision, activity, total):
        import database as db
        import measurements
        from connection_usage import activity_update

        if revision != self.revision or not self.connection:
            return None, None, None
        if not (self.sent or self.report or self.observation.dispatched):
            return None, None, None

        # Revocation removes the token and its journal entry while
        # the independent connection counters and lease still exist.
        previous = (
            activity[1]
            if activity
            else await s.scalar(
                db.select(db.ConnectionUsage.activity).where(
                    db.ConnectionUsage.owner == self.owner,
                    db.ConnectionUsage.name == self.connection,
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

    async def finish(self):
        import database as db
        import journal

        if self.observation.content is not None:
            if self.observation.valid is None:
                await compute(self.observation.check_output)
            else:
                # The alias already verified the exact output.
                self.observation.content = self.observation.schema = None
        if self.run:
            self.run.record_usage(self)
        total = self.stats.get("total_tokens") or 0
        final = bool(self.run and self.role == "answer" and self.run.status)
        async with db.AsyncSession(self.engine) as s, s.begin():
            # Take a fresh snapshot of activity *after* acquiring the owner lock.
            # Never charge a renamed or replaced connection at the old name.
            await self._checkout(s)
            locked = time.monotonic()
            revision = await s.scalar(journal.LOCK_OWNER, {"owner_id": self.owner})
            if self.run:
                self.run.timeline.mark("settlement_query", locked)
            activity = (
                await s.exec(
                    journal.ACTIVITY,
                    params={
                        "token_id": self.identifier,
                        "provider": self.connection,
                        "circuit_model": self.circuit_key[2] if self.breaker else None,
                        "owner_id": self.owner,
                        "subject": self.identity,
                    },
                )
            ).first()
            token = (
                journal.token_values(self, self._activity(activity[0], total))
                if activity
                else None
            )
            connection, counters, sample = await self._connection_update(
                s, revision, activity, total
            )
            if self.run:
                import circuits
                from costs import ledger

                if revision == self.revision and self.breaker:
                    circuit = (
                        activity[3]
                        if activity
                        else await s.get(db.ProviderCircuit, self.circuit_key)
                    )
                    await circuits.observe(s, self, circuit)
                receipt = await ledger.settle(
                    s,
                    self,
                    final=final,
                    controlled=self.persisted_intent or not activity or activity[2],
                )
                await journal.write(
                    s,
                    self.run,
                    final=final,
                    connection=connection,
                    counters=counters,
                    receipt=receipt,
                    sample=sample,
                    token=token,
                )
            else:
                if token:
                    await s.exec(journal.TOKEN_UPDATE, params=token)
                if connection:
                    await s.exec(journal.CONNECTION_WRITES[connection], params=counters)
        if final:
            self.run.settled = True
        if (
            self.run
            and self.run.reuse
            and self.role == "answer"
            and self.observation.dispatched is not None
        ):
            self.run.reuse.record_prompt_usage(self.stats)

    async def close(self):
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

"""Coordinate exact lookup, admission and publication for a single chat request."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AsyncExitStack
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from concurrency.async_work import compute
from config.settings import Alias, Settings
from costs.pricing import COMPLETE
from fastapi import Request, Response
from inference import execution, policies
from inference.routing import Candidate
from protocols.chat_protocol import failure
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from storage import database as db

from . import delivery, keys
from .config import Cache, Snapshot, current, snapshot, tag
from .coordinator import Claim, Group, Outcome
from .policy import Effective
from .store import InspectableStore, Limits, Origin, Record

if TYPE_CHECKING:
    from identity.token_policy import Meter

type Validate = Callable[
    [Candidate, str], Awaitable[tuple[Candidate, Effective] | None]
]
STORE_ERRORS = (OSError, RuntimeError, ValueError, TimeoutError)
INVALID_RECORD = (
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    IndexError,
    RecursionError,
    ArithmeticError,
)
REUSED = ("HIT", "COALESCED")


async def prepare(request: Request, data: dict[str, Any], alias: Alias | None) -> None:
    scope = request.scope
    if scope.get("benchmark") or not (cache := scope.get("cache_service")):
        return
    opts = keys.directives(request.headers, scope.get("bypass_response_cache", False))
    token = scope["cache_token"]
    config = snapshot(
        token.owner,
        token.revision,
        token.cache_config,
        token.account_cache_revision,
        token.account_cache,
    )
    flow = Exchange(cache, config, opts, scope, alias, data)
    scope["reuse"] = flow
    if flow.policy.response and flow.eligible and not opts.bypass:
        flow.body = await compute(keys.fingerprint, data)


async def deliver(app: ASGIApp, scope: Scope, receive: Receive, send: Send) -> None:
    """Observe actual downstream writes, including the final empty streaming frame."""
    if scope["type"] != "http" or scope.get("method") != "POST":
        return await app(scope, receive, send)
    ended = False

    async def observe(message: Message) -> None:
        nonlocal ended
        await send(message)
        flow = scope.get("reuse")
        if flow and message["type"] == "http.response.body":
            flow.capture_body(message.get("body", b""))
            ended = not message.get("more_body", False)

    try:
        await app(scope, receive, observe)
    finally:
        if flow := scope.get("reuse"):
            flow.ended = ended
            if not scope.get("playground_chat"):
                await flow.finish(ended)


class Exchange:
    def __init__(
        self,
        cache: Cache,
        config: Snapshot,
        options: keys.Options,
        scope: Scope,
        alias: Alias | None,
        data: dict[str, Any],
    ) -> None:
        self.cache = cache
        self.config = config
        self.options = options
        self.scope: Scope | None = scope
        self.entry = alias.cache if alias else None
        self.policy = config.effective(cache.settings, self.entry, ttl=options.ttl)
        self.effective = self.policy
        self.catalog_revision = scope["cache_token"].catalog_revision
        self.eligible = (
            keys.text_only(data)
            and not scope.get("job_claim")
            and not scope.get("batch_job")
            and not scope.get("benchmark")
        )
        self.include_usage = data.get("stream_options") == {"include_usage": True}
        self.body: str | None = None
        self.key: str | None = None
        self.conn = cache.connection(config.workspace, self.policy.connection_id)
        self.store = cache.stores.get(self.conn.driver) if self.conn else None
        self.limits = cache.limits(
            config.owner, self.policy.connection_id, self.conn or cache.local()
        )
        self.activity = cache.stats(self.limits.bucket)
        self.coordinator = cache.coordinator
        self.claim: Claim | None = None
        self.record: Record | None = None
        self.capture: delivery.Capture | None = None
        self.route: dict[str, Any] | None = None
        self.schema: dict[str, Any] | None = None
        self.binding: str | None = None
        self.run: execution.Execution | None = None
        self.ended = False
        self.error: str | None = None
        self.status = "BYPASS"
        self.reason: str | None = "ineligible"
        self.avoided: str | None = None
        self.ttl: int | None = None
        self.age: int | None = None

    @property
    def active_run(self) -> execution.Execution:
        if self.run is None:
            raise RuntimeError("Cache exchange has no active execution")
        return self.run

    def set_status(self, status: str, reason: str | None = None) -> None:
        self.status, self.reason = status, reason
        if self.run:
            self.run.report["cache"] = {
                "status": status,
                **({"reason": reason} if reason else {}),
            }

    def decorate(self, response: Response) -> None:
        if response.status_code != 200:
            return
        response.headers["X-AI-Cache-Status"] = self.status
        response.headers["Cache-Control"] = "no-store"
        if self.status == "HIT":
            response.headers["X-AI-Cache-TTL"] = str(self.ttl)
            response.headers["X-AI-Cache-Age"] = str(self.age)

    def policy_for(self, cfg: Settings, path: list[str]) -> Effective:
        children = (cfg.aliases[k].cache for k in path[1:])
        return self.config.effective(
            self.cache.settings, self.entry, children, self.options.ttl
        )

    def dispatched(self) -> None:
        if self.claim:
            self.coordinator.dispatch(self.claim)

    def release(self, reason: str | None) -> None:
        if self.claim:
            if self.claim.group.dispatched:
                # A retry still belongs to this paid execution. If it fails, no
                # follower can safely dispatch the failed sequence a second time.
                self.capture = None
            else:
                self.coordinator.finish(self.claim, Outcome("independent"))
                self.claim = None
        self.set_status("BYPASS", reason)

    def tags(self, path: Iterable[str]) -> set[str]:
        run = self.active_run
        meter = run.meter
        tags = {
            tag(meter.owner),
            self.limits.bucket,
            tag(meter.owner, "token", meter.identifier),
        }
        if run.chat_id:
            tags.add(tag(meter.owner, "chat", run.chat_id))
        tags.update(tag(meter.owner, "alias", name) for name in path)
        return tags

    def pending_tags(self, cfg: Settings) -> set[str]:
        # Until selection completes a clear on any reachable child must
        # invalidate this fill. Afterwards only the chosen path owns it.
        run = self.active_run
        nodes = set(run.alias_path)
        pending = [run.alias] if run.alias else []
        while pending:
            for target in pending.pop().targets:
                if target.enabled and target.alias and target.alias not in nodes:
                    nodes.add(target.alias)
                    pending.append(cfg.aliases[target.alias])
        return self.tags(nodes)

    def bypass_reason(
        self, run: execution.Execution, data: dict[str, Any]
    ) -> str | None:
        if not self.eligible or run.report.get("benchmark") or not keys.text_only(data):
            self.eligible = False
            return "ineligible"
        if run.alias and (run.alias.decision or run.alias.evaluator):
            return "evaluation" if run.alias.evaluator else "classification"
        if not self.policy.response:
            return "disabled"
        if self.options.bypass:
            return "request"
        if self.options.refresh and self.policy.mode != "exact":
            return "refresh_without_storage"
        if not self.store:
            return "unavailable"
        return None

    async def lookup(
        self,
        run: execution.Execution,
        data: dict[str, Any],
        stack: AsyncExitStack,
        validate: Validate,
        cfg: Settings,
    ) -> Response | None:
        self.run = run
        if reason := self.bypass_reason(run, data):
            self.set_status("BYPASS", reason)
            return None
        self.set_status("BYPASS", "ineligible")
        if self.conn is None or self.body is None:
            return None
        self.key = self.cache.strategy.key(
            run,
            self.options,
            self.config,
            self.conn,
            self.policy,
            self.catalog_revision,
            self.body,
        )
        can_read = self.policy.mode == "exact" and not self.options.refresh
        if can_read:
            result = await self.stored(validate, stack)
            if result is not None or self.reason == "store_error":
                return result
        return await self.coordinate(cfg, validate, stack, can_read)

    async def coordinate(
        self, cfg: Settings, validate: Validate, stack: AsyncExitStack, can_read: bool
    ) -> Response | None:
        run = self.active_run
        if self.key is None:
            return None
        group_key = self.key + (":refresh" if self.options.refresh else ":fill")
        tags = self.pending_tags(cfg)
        while True:
            claim = self.coordinator.acquire(group_key, tags)
            if not claim:
                self.set_status("BYPASS", "capacity")
                return None
            self.claim = claim
            if claim.leader:
                claim.group.traces.add(run.report["trace_id"])
                return await self.lead_fill(validate, stack, can_read)

            outcome = await self.coordinator.wait(claim, hold=True)
            try:
                if error := await run.meter.waiter_error(run):
                    return admission_error(error, run.meter)
                if claim.group.invalidated or outcome.kind == "invalidated":
                    return failure(409, "cache_fill_invalidated")
                if outcome.kind == "retry":
                    continue
                return await self.follower_response(outcome, validate, stack)
            finally:
                self.coordinator.release(claim)
                self.claim = None

    async def lead_fill(
        self, validate: Validate, stack: AsyncExitStack, can_read: bool
    ) -> Response | None:
        # Another leader may have published between our first read and acquisition.
        if can_read:
            result = await self.stored(validate, stack)
            if result is not None or self.reason == "store_error":
                return result
        if self.policy.mode == "exact":
            self.set_status("REFRESH" if self.options.refresh else "MISS")
        else:
            self.set_status("BYPASS", "deduplicate_only")
        return None

    async def follower_response(
        self, outcome: Outcome, validate: Validate, stack: AsyncExitStack
    ) -> Response | None:
        if outcome.kind == "failed":
            return failure(outcome.status, outcome.code or "cache_fill_interrupted")
        if outcome.kind == "ready":
            response = await self.reuse(outcome.record, validate, stack)
            if response is not None:
                return response
        self.set_status("BYPASS", "unshareable")
        return None

    async def stored(
        self, validate: Validate, stack: AsyncExitStack
    ) -> Response | None:
        if self.store is None or self.key is None:
            return None
        try:
            async with asyncio.timeout(0.5):
                result = await self.cache.strategy.lookup(self.store, self.key)
        except STORE_ERRORS:
            self.activity.errors += 1
            self.release("store_error")
            return None
        if result is None:
            return None
        response = await self.reuse(
            result.record, validate, stack, remaining=result.remaining
        )
        if response is None:
            await self.discard_record(result.record.generation)
        return response

    async def discard_record(self, generation: int) -> None:
        if self.store is None or self.key is None:
            return
        try:
            async with asyncio.timeout(0.5):
                await self.store.delete(self.key, generation)
        except STORE_ERRORS:
            self.activity.errors += 1

    async def reuse(
        self,
        record: Record | None,
        validate: Validate,
        stack: AsyncExitStack,
        *,
        remaining: float | None = None,
    ) -> Response | None:
        run = self.run
        if (
            run is None
            or self.scope is None
            or self.key is None
            or not record
            or len(record.payload) > self.limits.entry
        ):
            return None
        try:
            answer, route = await compute(
                delivery.unpack, record, self.key, run.meter.digest
            )
        except INVALID_RECORD:
            self.activity.errors += 1
            return None
        candidate = await validate(route, answer["binding"])
        if candidate is None:
            return None
        choice, effective = candidate
        self.prepare_replay(record, choice, effective, remaining)
        if error := await run.meter.admit_replay(run, self):
            return admission_error(error, run.meter)
        trace = run.report["trace_id"]
        if self.claim:
            self.claim.group.traces.add(trace)
        if self.effective.mode == "exact":
            await self.track(trace, record.generation)
        self.avoided = answer.get("estimated_usd")
        return await delivery.replay(answer, run, self.scope, stack, self.include_usage)

    def prepare_replay(
        self,
        record: Record,
        choice: Candidate,
        effective: Effective,
        remaining: float | None,
    ) -> None:
        run = self.active_run
        self.record = record
        self.effective = effective
        if remaining is not None:
            self.set_status("HIT")
            self.ttl = math.ceil(remaining)
            self.age = max(0, effective.ttl_seconds - self.ttl)
        else:
            self.set_status("COALESCED")
        if run.alias and self.scope is not None:
            execution.select_deadline(self.scope, run.alias)
        run.replayed = True
        run.attempt(choice, run.meter)
        run.report["attempts"][-1].update(
            dispatched=False,
            success=True,
            cache_status=self.status,
            status=200,
            usage=delivery.ZERO,
            tokens=0,
            estimated_usd=0,
            usage_estimate_usd=0,
        )

    async def track(self, trace: str, generation: int) -> bool:
        if self.store is None or self.key is None:
            return False
        try:
            async with asyncio.timeout(0.5):
                return await self.store.track(trace, self.key, generation)
        except STORE_ERRORS:
            self.activity.errors += 1
            await self.discard_record(generation)
            return False

    async def fresh_limits(self, session: AsyncSession) -> Limits | None:
        now, catalog = await current(session, self.config.owner)
        if (
            not now
            or now.version != self.config.version
            or self.catalog_revision != catalog
        ):
            return None
        if not (self.entry and self.entry.response.connection_id) and (
            now.workspace.default_epoch != self.config.workspace.default_epoch
        ):
            return None
        connection = self.cache.connection(now.workspace, self.policy.connection_id)
        if not connection or not self.conn or connection.driver != self.conn.driver:
            return None
        return self.cache.limits(now.owner, self.policy.connection_id, connection)

    async def valid_for_admission(self, session: AsyncSession) -> bool:
        """Check workspace limits and session affinity under the admission locks."""
        run = self.run
        limits = await self.fresh_limits(session)
        if (
            not run
            or not self.record
            or not limits
            or len(self.record.payload) > limits.entry
        ):
            return False
        if run.pin_key:
            pin = await session.get(db.SessionPin, run.pin_key)
            current_pin = pin.target if pin and pin.expires > time.time() else None
            if current_pin != run.pinned:
                return False
        return await self.owns_record()

    async def owns_record(self) -> bool:
        """The cache generation can change independently of the database locks."""
        if self.record is None or self.store is None or self.key is None:
            return False
        if self.claim and self.claim.group.invalidated:
            return False
        if self.status == "COALESCED" and self.effective.mode == "deduplicate":
            return True
        try:
            async with asyncio.timeout(0.5):
                result = await self.store.read(self.key)
        except STORE_ERRORS:
            # The caller is already in replay admission. Never retry a paid
            # call because ownership of the record can no longer be proved.
            self.activity.errors += 1
            return False
        return bool(result and result.record.generation == self.record.generation)

    async def selected(
        self,
        cfg: Settings,
        choice: Candidate,
        data: dict[str, Any],
        destination: tuple[str | None, str],
    ) -> None:
        self.effective = self.policy_for(cfg, choice.alias_path)
        if not self.claim:
            return
        run = self.active_run
        if self.key is None or not self.effective.response or not keys.text_only(data):
            self.release("path_disabled")
            return
        if (
            choice.performance_fallback
            or run.fallback
            or run.skip_reason
            or len(run.report["attempts"]) > 1
        ):
            self.release("fallback_or_retry")
            return
        if self.effective.mode == "deduplicate":
            if self.options.refresh:
                self.release("refresh_without_storage")
                return
            self.set_status("BYPASS", "deduplicate_only")
        self.claim.group.tags = self.tags(choice.alias_path)
        self.binding = await compute(
            keys.binding, run, self.key, choice, destination, self.effective, data
        )
        self.route = choice.model_dump(
            include={
                "connection",
                "model",
                "alias_path",
                "positions",
                "reasoning_effort",
                "target",
                "subscription",
            }
        )
        self.schema = policies.generation_schema(data.get("response_format"))
        self.capture = delivery.Capture(run.timeline.streaming, self.limits.entry)

    def capture_body(self, body: bytes) -> None:
        claim = self.claim
        if not claim or not claim.leader or not body or not self.run:
            return
        if self.run.status != 200:
            if len(body) <= 16384:
                import json

                try:
                    code = json.loads(body)["error"]["code"]
                    if code in {
                        "output_validation_failed",
                        "upstream_error",
                        "alias_cost_limit",
                        "invalid_provider_response",
                        "provider_timeout",
                    }:
                        self.error = code
                except INVALID_RECORD:
                    pass
            return
        if self.capture and self.coordinator.current(claim):
            self.capture.feed(body, lambda n: self.coordinator.reserve(claim, n))

    def record_prompt_usage(self, stats: dict[str, Any]) -> None:
        """Charge the activity counters once per settled answer attempt."""
        details = stats.get("prompt_tokens_details") or {}
        self.activity.prompt_reads += details.get("cached_tokens") or 0
        self.activity.prompt_writes += details.get("cache_write_tokens") or 0

    def account(self) -> None:
        activity = self.activity
        if self.status == "HIT":
            activity.hits += 1
        elif self.status == "MISS":
            activity.misses += 1
        elif self.status == "REFRESH":
            activity.refreshes += 1
        elif self.status == "COALESCED":
            activity.coalesced += 1
        else:
            reason = self.reason or "ineligible"
            activity.bypasses[reason] = activity.bypasses.get(reason, 0) + 1
        if self.status in REUSED:
            if self.avoided is None:
                activity.unpriced += 1
            else:
                activity.avoided_usd += Decimal(str(self.avoided))
        elif self.run:
            activity.classifier_hits += int(
                self.run.report.get("decision_cache") == "hit"
            )

    async def note_hit(self) -> None:
        store: object = self.store
        if (
            self.status != "HIT"
            or not self.record
            or self.key is None
            or not isinstance(store, InspectableStore)
        ):
            return
        try:
            async with asyncio.timeout(0.5):
                await store.note_hit(self.key, self.record.generation)
        except STORE_ERRORS:
            self.activity.errors += 1

    async def finish(self, delivered: bool) -> None:
        run = self.run
        success = (
            delivered
            and self.ended
            and run is not None
            and run.status == 200
            and run.report["outcome"] == "completed"
        )
        claim = self.claim
        outcome = Outcome("failed")
        try:
            if success:
                self.account()
                if run and run.replayed:
                    outcome = Outcome("ready", self.record)
                    await self.note_hit()
                    return
            if claim and self.coordinator.current(claim):
                outcome = await self.fill_outcome(claim.group, success, delivered)
        finally:
            # Deferred playground publication is the last consumer of request state.
            self.scope = self.run = None
            # A second-read hit can still own a fill during hit accounting.
            if claim and self.coordinator.current(claim):
                self.coordinator.finish(claim, outcome)

    async def fill_outcome(
        self, group: Group, success: bool, delivered: bool
    ) -> Outcome:
        if not group.dispatched:
            return Outcome("retry")
        if success:
            try:
                return await self.publish(group)
            except (*INVALID_RECORD, *STORE_ERRORS, SQLAlchemyError):
                self.activity.errors += 1
        elif self.error and delivered and self.run:
            return Outcome("failed", code=self.error, status=self.run.status)
        return Outcome("failed")

    async def publish(self, group: Group) -> Outcome:
        run = self.run
        if (
            run is None
            or not self.capture
            or run.meter.probe
            or run.meter.operations
            or run.meter.searches
            or run.meter.observation.valid is False
            or not await compute(self.capture.valid, run, self.schema)
        ):
            return Outcome("independent")
        record = await self.pack_record(group.generation)
        async with AsyncSession(run.meter.engine) as session:
            _, error = await run.meter.authorized(session, read=True)
            if error:
                return Outcome("invalidated")
            limits = await self.fresh_limits(session)
        if not limits or not self.claim or not self.coordinator.current(self.claim):
            return Outcome("invalidated")
        if len(record.payload) > limits.entry:
            return Outcome("independent")
        if self.effective.mode == "exact":
            return await self.store_record(group, record, limits)
        return Outcome("ready", record)

    async def pack_record(self, generation: int) -> Record:
        run = self.active_run
        if (
            self.capture is None
            or self.route is None
            or self.key is None
            or self.scope is None
        ):
            raise ValueError("Incomplete cache capture")
        bill = run.report["attempts"][-1].get("cost", {})
        answer = {
            "version": 1,
            "source_trace": run.report["trace_id"],
            "route": self.route,
            "binding": self.binding,
            "frames": self.capture.frames,
            "estimated_usd": bill.get("usd") if bill.get("state") in COMPLETE else None,
        }
        origin = Origin(
            trace_id=run.report["trace_id"],
            requested=run.report["requested"],
            connection=self.route["connection"],
            model=self.route["model"],
            streaming=run.timeline.streaming,
            chat_id=run.chat_id,
            turn=self.scope.get("playground_number"),
        )
        return await compute(
            delivery.pack,
            answer,
            self.key,
            generation,
            run.meter.digest,
            origin,
            run.meter.playground_author,
        )

    async def store_record(
        self, group: Group, record: Record, limits: Limits
    ) -> Outcome:
        if self.store is None or self.key is None:
            return Outcome("invalidated")
        async with asyncio.timeout(0.5):
            published = await self.cache.strategy.write(
                self.store,
                self.key,
                record,
                self.effective.ttl_seconds,
                group.tags,
                limits,
            )
        if not published:
            return Outcome("invalidated")
        sibling = ":fill" if self.options.refresh else ":refresh"
        self.coordinator.supersede(self.key + sibling, group.generation)
        for trace in group.traces:
            if not await self.track(trace, group.generation):
                return Outcome("invalidated")
        return Outcome("ready", record)


def admission_error(error: str, meter: Meter) -> Response:
    code = {
        "invalid_api_key": 401,
        "workspace_changed": 409,
        "duplicate_request": 409,
        "execution_expired": 409,
        "cache_fill_invalidated": 409,
    }.get(error, 429)
    return failure(code, error, meter.retry_after if code == 429 else None)

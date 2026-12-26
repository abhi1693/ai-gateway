"""Request-local routing state and bounded, token-private execution summaries."""

import asyncio
import hashlib
import hmac
import json
import math
import secrets
import time
from collections import Counter, OrderedDict
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal
from weakref import WeakValueDictionary

from api import console
from concurrency.async_work import complete, compute, json_response, unpack
from config.settings import Alias, Check, Strict
from costs import ledger
from costs.journal import close, hold_candidate
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from inference import affinity, failover, policies, searxng
from observability.timeline import Timeline
from protocols.contracts import LocalValidator, ValidationLimit, document
from pydantic import Field
from starlette.types import Scope

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine

    from caching.runtime import Exchange
    from config.settings import DecisionModel, Project, Settings
    from costs.pricing import Receipt
    from fastapi import Request, Response
    from identity.token_policy import Meter
    from inference.intent import Assessment
    from inference.routing import Candidate
    from protocols.registry import Native
    from starlette.datastructures import Headers
    from starlette.types import Receive


class Feedback(Strict):
    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    accepted: bool
    score: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    reason: (
        Literal[
            "incorrect_facts",
            "format",
            "incomplete",
            "irrelevant",
            "unsupported_claim",
            "quality",
            "safety",
            "other",
        ]
        | None
    ) = None


def quality_history(rows: "list[dict[str, Any]]") -> "list[dict[str, Any]]":
    groups: dict[tuple[str, str | None, str], dict[str, Any]] = {}
    for row in rows:
        feedback = row.get("feedback")
        if not feedback or not row["attempts"]:
            continue
        last = row["attempts"][-1]
        if not last.get("success") or last.get("cache_status") in {"HIT", "COALESCED"}:
            continue
        key = row["requested"], row.get("task_id"), last["model"]
        group = groups.setdefault(
            key,
            {
                "alias": key[0],
                "task_id": key[1],
                "model": key[2],
                "rated": 0,
                "accepted": 0,
                "scores": [],
            },
        )
        group["rated"] += 1
        group["accepted"] += int(feedback["accepted"])
        if feedback.get("score") is not None:
            group["scores"].append(feedback["score"])
    for group in groups.values():
        scores = group.pop("scores")
        group["mean_score"] = sum(scores) / len(scores) if scores else None
    return list(groups.values())


class DecisionCache:
    """Each gateway has a single workspace and configuration revision."""

    def __init__(self) -> None:
        self.items: OrderedDict[bytes, tuple[float, Assessment]] = OrderedDict()
        self.locks: WeakValueDictionary[bytes, asyncio.Lock] = WeakValueDictionary()

    def lookup(self, digest: bytes) -> "Assessment | None":
        entry = self.items.get(digest)
        if entry and entry[0] > time.monotonic():
            return entry[1]
        return None

    async def get(
        self,
        digest: bytes | None,
        ttl: int,
        classify: "Callable[[], Awaitable[Assessment]]",
    ) -> "tuple[Assessment, str]":
        if not ttl:
            return await classify(), "off"
        if digest is None:
            raise ValueError("Decision caching requires a cache key")
        async with self.locks.setdefault(digest, asyncio.Lock()):
            if result := self.lookup(digest):
                self.items.move_to_end(digest)
                return result, "hit"
            result = await classify()
            self.items[digest] = (
                time.monotonic() + ttl,
                result.model_copy(update={"usage": None}),
            )
            self.items.move_to_end(digest)
            if len(self.items) > 512:
                self.items.popitem(last=False)
            return result, "miss"


def invalid(
    result: dict[str, Any],
    schemas: Sequence[LocalValidator],
    require_search: bool,
    json_object: bool,
    checks: Sequence[Check] = (),
    messages: Sequence[dict[str, Any]] = (),
) -> str | None:
    choices = result.get("choices")
    if not isinstance(choices, list) or not choices:
        return "empty_output"
    for choice in choices:
        if issue := _choice_error(choice, schemas, json_object, checks, messages):
            return issue
    if require_search and not result.get("web_search_calls"):
        return "search_missing"
    return None


def _choice_error(
    choice: object,
    schemas: Sequence[LocalValidator],
    json_object: bool,
    checks: Sequence[Check],
    messages: Sequence[dict[str, Any]],
) -> str | None:
    if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
        return "empty_output"
    message = choice["message"]
    if message.get("refusal") or choice.get("finish_reason") == "content_filter":
        return "refused"
    if choice.get("finish_reason") != "stop":
        return "incomplete_output"
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        if not (json_object or schemas or checks) and any(
            message.get(k) for k in ("audio", "images", "videos")
        ):
            return None
        return "empty_output"
    if issue := _structured_error(content, schemas, json_object):
        return issue
    if checks and not policies.check_fields(content, checks, messages):
        return "check_failed"
    return None


def _structured_error(
    content: str, schemas: Sequence[LocalValidator], json_object: bool
) -> str | None:
    if not json_object and not schemas:
        return None
    try:
        value = document(content)
        if json_object and not isinstance(value, dict):
            return "invalid_json_object"
        if any(not schema.is_valid(value) for schema in schemas):
            return "schema_mismatch"
    except ValidationLimit:
        return "validation_limit"
    except (ValueError, TypeError, RecursionError, ArithmeticError):
        return "invalid_json_object" if json_object else "schema_mismatch"
    return None


def dedupe_key(meter: "Meter", headers: "Headers") -> str | None:
    keys = headers.getlist("idempotency-key")
    if not keys:
        return None
    if (
        len(keys) != 1
        or not 1 <= len(keys[0]) <= 128
        or not keys[0].isascii()
        or not keys[0].isprintable()
        or not keys[0].strip()
    ):
        raise HTTPException(400, "invalid_idempotency_key")
    return hmac.digest(meter.digest.encode(), keys[0].encode(), "sha256").hex()


BATCH_TIMEOUT = 25 * 3600  # Provider window plus upload and result retrieval.


def timeout_seconds(alias: "Alias | None", *, batch: bool | None) -> float:
    if alias and alias.deadline_ms:
        return alias.deadline_ms / 1000
    return BATCH_TIMEOUT if batch else 3600


def require_alias(alias: Alias | None) -> Alias:
    """An alias-only operation cannot fall back to direct routing."""
    if alias is None:
        raise HTTPException(503, "configuration_unavailable")
    return alias


def require_project(project: "Project | None") -> "Project":
    if project is None:
        raise HTTPException(503, "configuration_unavailable")
    return project


class Execution:
    answer_start: float

    def __init__(
        self,
        request: "Request",
        alias: "Alias | None",
        data: "dict[str, Any]",
        task: str | None,
        schema: "dict[str, Any] | None",
        *,
        project: "Project | None" = None,
        task_id: str | None = None,
    ) -> None:
        self.native: Native | None = request.scope.get("native_request")
        self.reuse: Exchange | None = request.scope.get("reuse")
        self.replayed = False
        self.search_provider = request.scope.get("api_search_provider")
        self.batch = bool(request.scope.get("batch_job"))
        self.start = request.scope.get("execution_start", time.monotonic())
        self.timeline = request.scope.get("timeline") or Timeline()
        self.timeline.streaming = data.get("stream") is True
        self.project = project
        self.task = task or task_id
        self.messages = request.scope.get("chat_history", data.get("messages", []))
        self.alias = alias.for_task(task_id or task) if alias else None
        self.trace = request.headers.get("x-ai-trace", "").lower() == "true"
        self.meter = request.scope["token_meter"]
        self.registered = False
        self.settled = False
        self.input_tokens: int
        self.answer_info: dict[str, Any] = {}
        self.final_cost = False
        self.cost_ids: dict[str, dict[str, Any]] = {}
        self.chat_id = request.scope.get("playground_chat")
        self.pin_key: str | None = None
        self.pinned: str | None = None
        self.pin_target: str | None = None
        self.pin_hit = self.fallback = False
        self.skip_reason: str | None = None
        self.turn_id = request.scope.get("playground_turn")
        if self.chat_id:
            self.source = "playground"
        else:
            self.source = "job" if getattr(self.meter, "claim", None) else "api"
        self.dedupe = request.scope.get("job_dedupe") or dedupe_key(
            self.meter, request.headers
        )
        self.cache = (
            alias.decision_cache_seconds
            if alias
            and self.task
            and request.headers.get("x-ai-cache", "").lower() != "bypass"
            else 0
        )
        self.schemas = self._validated_schemas(data, schema)
        self.entry_schemas = self.schemas
        self._set_output_policy(alias)
        self.json_object = (
            isinstance(data.get("response_format"), dict)
            and data["response_format"].get("type") == "json_object"
        )
        self.schema = schema
        self.alias_limits: dict[str, int] = {}
        self.alias_path = [data["model"]] if alias else []
        self.attempted: set[tuple[str, str, str | None]] = set()
        self.failed_targets: set[tuple[str, str]] = set()
        self.failover_count = 0
        self.validation_attempts = 0
        self.next_step = 0
        self.assessment: Assessment | None = None
        self.lease_seconds = 60 + math.ceil(timeout_seconds(alias, batch=self.batch))
        self.status = 0
        self.abort: str | None = None
        self.operations = 0
        self.search_attempts = 0
        self.retrieval: tuple[str, dict[str, Any]] | None = None
        self._initialize_report(request, alias, data["model"], task_id)

    def _validated_schemas(
        self, data: dict[str, Any], schema: dict[str, Any] | None
    ) -> list[LocalValidator]:
        try:
            return policies.enforcement(self.alias, data, schema)
        except (ValueError, TypeError, RecursionError, ArithmeticError):
            raise HTTPException(400, "unsupported_validation_schema") from None

    def _set_output_policy(self, alias: "Alias | None") -> None:
        self.verify = bool(
            alias
            and (
                alias.validate_output
                or alias.require_search
                or self.schemas
                or alias.checks
                or alias.evaluator
                or alias.structured_output == "require"
            )
        )
        self.buffered = self.verify or policies.observe_limits(alias)

    def _initialize_report(
        self, request: "Request", alias: "Alias | None", model: str, task_id: str | None
    ) -> None:
        self.report: dict[str, Any] = {
            "trace_id": secrets.token_hex(16),
            "requested": model,
            "policy_revision": self.meter.revision,
            "created": int(time.time()),
            "strategy": self.alias.strategy if self.alias else "direct",
            "task_rule": alias is not self.alias,
            "attempts": [],
            "auxiliary": [],
            "outcome": "pending",
            "phases_ms": {},
        }
        if (
            request.scope.get("benchmark")
            or request.headers.get("x-ai-evaluation", "").lower() == "true"
        ):
            self.report["benchmark"] = True
        if self.batch:
            self.report["processing"] = "batch"
        elif (
            alias
            and alias.failover_enabled
            and alias.session_affinity
            and not self.report.get("benchmark")
        ):
            self.pin_key = affinity.digest(
                self.meter,
                model,
                self.task,
                self.chat_id,
                affinity.session(request.headers),
            )
        if self.task:
            self.report["task_id"] = hmac.digest(
                self.meter.digest.encode(), (task_id or self.task).encode(), "sha256"
            ).hex()[:32]

    async def assign(
        self, data: "dict[str, Any]", *, assignment_input: object = None
    ) -> None:
        alias = require_alias(self.alias)
        if alias.strategy != "canary":
            await affinity.load(self)
            return
        # Sticky for identical input within this policy and credential. Never
        # persist the input or use a caller-supplied flag to choose a variant.
        key = await compute(
            policies.canonical,
            [
                data["model"],
                self.task,
                data["messages"] if assignment_input is None else assignment_input,
            ],
        )
        bucket = (
            int.from_bytes(
                hmac.digest(self.meter.digest.encode(), key.encode(), "sha256")[:8],
                "big",
            )
            % 100
        )
        variant = "control"
        if bucket < alias.trial_percent:
            held = await hold_candidate(
                self.meter, data["model"], self.report["policy_id"]
            )
            variant = "held" if held else "candidate"
        self.alias = alias.rollout(variant == "candidate")
        self.report["variant"] = variant
        if self.pin_key:
            self.pin_key = hashlib.sha256((self.pin_key + variant).encode()).hexdigest()
            await affinity.load(self)
        console.annotate(variant=variant)

    def phase(self, key: str, start: float) -> None:
        self.timeline.mark(key, start)
        phases = self.report["phases_ms"]
        phases[key] = phases.get(key, 0) + round(1000 * (time.monotonic() - start))

    def plan(self, cache: DecisionCache) -> None:
        """Count mandatory calls, including cache misses, before spending anything."""
        alias = require_alias(self.alias)
        if self.batch and (alias.decision or alias.evaluator):
            raise HTTPException(400, "batch_unsupported")
        self.answer_calls = 1 + int(alias.evaluator is not None)
        self.classifier_required = alias.decision is not None
        self.cache_key: bytes | None = None
        if self.cache and self.classifier_required:
            self.cache_key = self.decision_key()
            self.classifier_required = cache.lookup(self.cache_key) is None
        minimum = self.answer_calls + int(self.classifier_required)
        if alias.max_calls and minimum > alias.max_calls:
            raise HTTPException(400, "insufficient_call_limit")

    def decision_key(self) -> bytes:
        key = (
            self.meter.digest,
            self.meter.policy,
            self.meter.revision,
            self.report["requested"],
            self.task,
        )
        return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).digest()

    async def assess(
        self,
        cache: DecisionCache,
        fn: "Callable[[Settings, DecisionModel, str, Execution], Awaitable[Assessment]]",
        cfg: "Settings",
        prompt: str | None,
    ) -> "Assessment":
        if self.assessment:
            return self.assessment
        start = time.monotonic()

        async def classify() -> "Assessment":
            # A hit observed at admission can expire while discovering catalogs.
            if error := self.budget_error(calls_needed=self.answer_calls + 1):
                raise HTTPException(429, error)
            decision = require_alias(self.alias).decision
            if decision is None:
                raise HTTPException(503, "decision_model_unavailable")
            text = self.task or prompt
            if not text:
                raise HTTPException(400, "decision_prompt_required")
            return await fn(cfg, decision, text, self)

        try:
            self.assessment, status = await cache.get(
                self.cache_key, self.cache, classify
            )
        finally:
            self.timeline.mark("classification", start)
        a = self.assessment
        self.report.update(
            decision_cache=status,
            decision_latency_ms=round(1000 * (time.monotonic() - start)),
            decision_model=a.model,
            decision_usage=a.usage,
            profile=a.task,
            confidence=a.confidence,
            explanation=a.explanation,
            weights=a.weights.model_dump(),
        )
        return a

    async def apply_branch(
        self,
        cfg: "Settings",
        root: "Alias",
        choice: "Candidate",
        data: "dict[str, Any]",
    ) -> None:
        # A flat path reuses the validated root schemas. Nested policy merging,
        # schema comparison and media inspection stay on the CPU workers.
        if (
            len(choice.alias_path) > 1
            or root.send_schema
            or "image" in data.get("modalities", ())
        ):
            await compute(self._apply_branch, cfg, root, choice, data)
            return
        self._apply_branch(cfg, root, choice, data)

    def _apply_branch(
        self, cfg: "Settings", root: Alias, choice: "Candidate", data: dict[str, Any]
    ) -> None:
        from inference import alias_graph

        self.alias_path = choice.alias_path
        self.alias_limits = {
            key: limit
            for key in self.alias_path
            if (limit := cfg.aliases[key].concurrency)
        }
        self.alias = root
        for name in self.alias_path[1:]:
            self.alias = alias_graph.combine(self.alias, cfg.aliases[name])
        policies.apply(
            self.alias,
            data,
            require_project(self.project),
            task=self.task,
            search_provider=self.search_provider,
        )
        self.schemas = (
            self._validated_schemas(data, self.schema)
            if self.alias is not root
            else self.entry_schemas
        )
        self._set_output_policy(self.alias)
        if choice.reasoning_effort:
            data["reasoning_effort"] = choice.reasoning_effort
        if self.buffered:
            data.pop("stream_options", None)
            data.pop("stream", None)

    def branch_budget_error(
        self, choice: "Candidate", data: dict[str, Any]
    ) -> str | None:
        alias = require_alias(self.alias)
        if error := self.budget_error(calls_needed=self.answer_calls):
            return error
        limit = alias.max_cost_usd
        if limit is not None and self.cost() + choice.metrics.get("cost", 0) > limit:
            return "alias_cost_limit"
        return self.search_budget_error(data)

    def retry_provider(self, choice: "Candidate", code: str) -> bool:
        alias = require_alias(self.alias)
        attempt = self.report["attempts"][-1]
        attempt.update(success=False, error=code)
        if not failover.retry(alias, self.meter, code, self.failover_count):
            return False
        observation = self.meter.observation
        if observation.dispatched is not None:
            self.failover_count += 1
        attempt["retry_reason"] = observation.failure or code
        self.failed_targets.add((choice.connection, choice.model))
        return True

    def escalate(self, choice: "Candidate", error: str) -> bool:
        alias = require_alias(self.alias)
        self.validation_attempts += 1
        if choice.step is not None:
            self.next_step = choice.step + 1
        console.annotate(validation=error)
        return (
            self.validation_attempts < alias.max_attempts
            and error not in {"refused", "validation_limit"}
            and (alias.escalate_on is None or error in alias.escalate_on)
        )

    async def validate_answer(self, result: dict[str, Any]) -> str | None:
        alias = require_alias(self.alias)
        observation = self.meter.observation
        check_start = time.monotonic()
        error = (
            await compute(
                invalid,
                result,
                self.schemas,
                alias.require_search,
                self.json_object,
                alias.checks,
                self.messages,
            )
            if self.verify
            else None
        )
        self.phase("validation", check_start)
        if self.verify:
            self.report["attempts"][-1]["validation"] = error or "passed"
            if self.schemas or self.json_object:
                observation.structured = True
                if error == "validation_limit":
                    # Avoid a second pass that would only check generation.
                    observation.content = None
                if not error or error in {
                    "schema_mismatch",
                    "invalid_json_object",
                    "check_failed",
                    "search_missing",
                }:
                    observation.valid = error not in {
                        "schema_mismatch",
                        "invalid_json_object",
                    }
        return error

    def attempt(self, choice: "Candidate", meter: "Meter") -> None:
        meter.target = choice.target
        previous = self.report["attempts"]
        now = time.monotonic()
        if previous and previous[-1].get("retry_reason"):
            previous[-1]["retry_delay_ms"] = round(1000 * (now - self.answer_start))
        self.answer_start = now
        self.attempted.add((choice.connection, choice.model, choice.reasoning_effort))
        self.report["attempts"].append(
            {
                "model": choice.model,
                "alias_path": choice.alias_path,
                "score": choice.score,
                "fallback": self.fallback,
                **({"skip_reason": self.skip_reason} if self.skip_reason else {}),
                "session_affinity": self.pin_hit,
                "reason": choice.reason,
                "effort": choice.reasoning_effort,
                "step": choice.step,
                "estimated_usd": choice.metrics.get("cost"),
                "subscription": choice.subscription,
            }
        )
        self.meter = meter

    def begin_call(self, meter: "Meter", role: str, model: str) -> None:
        meter.run = self
        meter.role = role
        meter.call_start = time.monotonic()
        if role == "answer":
            meter.call = self.report["attempts"][-1]
        else:
            meter.call = {"role": role, "model": model}
            self.report["auxiliary"].append(meter.call)
        meter.link = {
            "role": role,
            "index": len(self.report["attempts" if role == "answer" else "auxiliary"])
            - 1,
            "connection": meter.connection,
            "target": getattr(meter, "target", None),
            "alias_path": list(self.alias_path),
            "start_ms": self.timeline.offset(meter.call_start),
        }
        self.timeline.calls.append(meter.link)

    def record_usage(self, meter: "Meter") -> "Receipt | None":
        item = meter.call
        obs = meter.observation
        meter.link["connection"] = meter.connection
        if binding := getattr(meter, "registry", {}).get(meter.connection):
            binding.attach(
                meter.link, item["model"], "image" if obs.images else meter.operation
            )
        item.update(
            dispatched=obs.dispatched is not None,
            usage=dict(meter.stats),
            tokens=meter.stats.get("total_tokens") or None,
            latency_ms=round(
                1000 * ((obs.finished or time.monotonic()) - meter.call_start)
            ),
            success=obs.success,
            searches=len(meter.searches) + int("searxng" in meter.operations),
            **({"search_provider": "searxng"} if meter.searxng else {}),
            web_operations=len(meter.operations),
            operations=dict(Counter(meter.operations.values())),
            structured=obs.structured,
            schema_valid=obs.valid,
        )
        bill = ledger.describe(meter)
        self._record_provider_outcome(meter)
        return bill

    @staticmethod
    def _record_provider_outcome(meter: "Meter") -> None:
        item = meter.call
        obs = meter.observation
        if obs.failure:
            item["failure"] = obs.failure
            if (
                not meter.sent
                and not meter.stats
                and obs.failure
                in ("connection_error", "rate_limit", "model_unavailable")
            ):
                # Explicit declines and connect failures have no inference tokens.
                item["tokens"] = 0
        if obs.images:
            item["generated_images"] = obs.images
        if obs.reported_model:
            item["reported_model"] = obs.reported_model
        if obs.dispatched:
            item["dispatch_ms"] = round(1000 * (obs.dispatched - meter.call_start))
        if obs.first:
            item["first_ms"] = round(1000 * (obs.first - meter.call_start))
        if obs.provider_status is not None:
            item["provider_status"] = obs.provider_status
        if obs.status and not item.get("status"):
            item["status"] = obs.status

    def calls(self) -> list[dict[str, Any]]:
        return [*self.report["attempts"], *self.report["auxiliary"]]

    def cost(self) -> float:
        amounts: list[float] = []
        for call in self.calls():
            if call.get("dispatched"):
                amount = call.get("estimated_usd")
                if amount is None:
                    return float("inf")
                amounts.append(amount)
        return sum(amounts)

    def search_budget_error(self, data: dict[str, Any]) -> str | None:
        if self.alias is None or "web_search_options" not in data:
            return None
        if self.retrieval is not None and searxng.requested(data):
            # The validated request uses the same evidence without a new query.
            return None
        if (
            self.alias.max_searches is not None
            and self.search_attempts >= self.alias.max_searches
        ):
            return "search_limit"
        if (
            self.alias.max_web_operations is not None
            and self.operations >= self.alias.max_web_operations
        ):
            return "web_operation_limit"
        return None

    def budget_error(self, *, calls_needed: int = 0) -> str | None:
        if not self.alias:
            return None
        charged = [a.get("tokens") for a in self.calls() if a.get("dispatched")]
        if self.alias.max_calls and len(charged) + calls_needed > self.alias.max_calls:
            return "alias_call_limit"
        per_call = self.alias.max_tokens_per_call
        total = self.alias.max_total_tokens
        if per_call is None and total is None:
            return None
        if None in charged:
            return "alias_usage_unknown"
        tokens = [count for count in charged if count is not None]
        if per_call is not None and max(tokens, default=0) > per_call:
            return "call_token_limit"
        if total is not None:
            used = sum(tokens)
            if used > total or (calls_needed and used == total):
                return "alias_token_limit"
        return None

    def refresh_totals(self) -> None:
        """Aggregate request-local attempts before waiting for the workspace lock."""
        calls = [x for x in self.calls() if x.get("dispatched")]
        self.report["total_tokens"] = (
            sum(x["tokens"] for x in calls)
            if calls and all(x.get("tokens") is not None for x in calls)
            else None
        )
        self.report["estimated_usd"] = (
            sum(x["estimated_usd"] for x in calls)
            if calls and all(x.get("estimated_usd") is not None for x in calls)
            else None
        )
        if summary := ledger.summary(calls):
            ledger.record_cost(self.report, summary)
        else:
            self.report["usage_estimate_usd"] = None
        if self.replayed:
            self.report.update(
                total_tokens=0,
                estimated_usd=0,
                usage_estimate_usd=0,
                cost={
                    "usd": "0",
                    "calls": 0,
                    "metered": 0,
                    "unresolved": 0,
                    "subscription": 0,
                    "local": 0,
                },
            )
        if self.alias:
            self.report["failover"] = failover.summary(self.report["attempts"])
        self.report["retries"] = max(
            0, len([a for a in self.report["attempts"] if a.get("dispatched")]) - 1
        )

    def snapshot(self, *, final: bool = False) -> dict[str, Any]:
        """Stamp the prepared report after lock acquisition so elapsed time includes the wait."""
        self.report["elapsed_ms"] = round(1000 * (time.monotonic() - self.start))
        if not final:
            return self.report
        attempts = self.report["attempts"]
        complete = self.status == 200 and attempts and attempts[-1].get("success")
        self.report["outcome"] = self.abort or ("completed" if complete else "failed")
        self.report["status"] = self.status or 499
        return self.report

    def cancel(self, *, expired: bool = False) -> None:
        if not self.abort:
            self.abort = "deadline" if expired else "cancelled"
            self.status = 504 if expired else 499
        if self.meter:
            self.meter.observation.success = False
            self.meter.observation.status = self.status

    async def save(self) -> None:
        if not self.registered:
            return
        if not self.settled:
            start = time.monotonic()
            try:
                await complete(close(self))
            except asyncio.CancelledError:
                self.cancel()
                await complete(close(self))
                raise
            finally:
                self.timeline.mark("settlement", start)
        console.annotate(
            attempts=len(self.report["attempts"]),
            outcome=self.report["outcome"],
            tokens=(
                self.report["total_tokens"]
                if self.report["total_tokens"] is not None
                else "unknown"
            ),
        )

    async def decorate(self, response: "Response") -> "Response":
        self.status = response.status_code
        if self.reuse:
            self.reuse.decorate(response)
        if self.trace and isinstance(response, JSONResponse):
            result = await unpack(response)
            if (
                self.report["attempts"]
                and self.meter.started
                and hasattr(self.meter, "call")
                and not self.buffered
                and not self.replayed
            ):
                self.record_usage(self.meter)
            self.refresh_totals()
            result["routing"] = {
                **self.snapshot(),
                "status": self.status,
                "outcome": self.abort
                or ("completed" if self.status == 200 else "failed"),
            }
            response = await json_response(
                result,
                size=len(response.body),
                status_code=self.status,
                headers={
                    k: v for k, v in response.headers.items() if k != "content-length"
                },
            )
        if self.registered:
            response.headers["X-AI-Trace-ID"] = self.report["trace_id"]
        return response


def policy_id(alias: "Alias", graph: "dict[str, Alias]") -> str:
    """Include reachable policies so a changed child starts a new quality cohort."""
    dependencies = {}
    pending = [alias]
    while pending:
        for target in pending.pop().targets:
            key = target.alias
            if not key or key in dependencies:
                continue
            # A historical revision can reference a now-deleted alias.
            child = graph.get(key)
            dependencies[key] = child.model_dump() if child else None
            if child:
                pending.append(child)
    policy = alias.model_dump()
    if dependencies:
        policy["dependencies"] = dependencies
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()[:16]


async def buffered(
    result: dict[str, Any], include_usage: bool
) -> "AsyncGenerator[str, None]":
    chunk = {k: v for k, v in result.items() if k not in ("choices", "usage")}
    chunk["object"] = "chat.completion.chunk"
    chunk["choices"] = [
        {
            "index": c.get("index", i),
            "delta": c["message"],
            "finish_reason": c.get("finish_reason", "stop"),
        }
        for i, c in enumerate(result["choices"])
    ]
    yield "data: " + await compute(json.dumps, chunk) + "\n\n"
    if include_usage and result.get("usage"):
        yield (
            "data: "
            + json.dumps({**chunk, "choices": [], "usage": result["usage"]})
            + "\n\n"
        )
    yield "data: [DONE]\n\n"


def select_deadline(scope: Scope, alias: Alias) -> None:
    # Keep the original clock across attempts. An unused fallback must not
    # shorten the primary's lifetime, including a stream after its first byte.
    deadline = scope["execution_start"] + timeout_seconds(
        alias, batch=scope.get("batch_job")
    )
    if deadline == scope["execution_deadline"]:
        return
    timer = scope["execution_timer"]
    if timer.expired() or deadline <= time.monotonic():
        raise TimeoutError
    scope["execution_deadline"] = deadline
    timer.reschedule(deadline)


async def watched[T](
    scope: "Scope", receive: "Receive", operation: "Coroutine[Any, Any, T]"
) -> T:
    """Watch only after consuming the request body, including time to first byte."""

    async def disconnected() -> None:
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return

    work = asyncio.create_task(operation)
    monitor = asyncio.create_task(disconnected())
    try:
        async with asyncio.timeout_at(scope["execution_deadline"]) as timer:
            scope["execution_timer"] = timer
            done, _ = await asyncio.wait(
                (work, monitor), return_when=asyncio.FIRST_COMPLETED
            )
            if work in done:
                return await work
            raise HTTPException(499, "client_disconnected")
    except (asyncio.CancelledError, HTTPException, OSError) as exc:
        if isinstance(exc, HTTPException) and exc.status_code != 499:
            raise
        if job := scope.get("execution"):
            job.cancel(expired=isinstance(exc, TimeoutError))
        raise
    finally:
        monitor.cancel()
        if not work.done():
            work.cancel()
        await asyncio.gather(work, monitor, return_exceptions=True)

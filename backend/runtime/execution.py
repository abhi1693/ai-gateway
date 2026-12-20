"""Request-local routing state and bounded, token-private execution summaries."""

import asyncio
import hashlib
import hmac
import json
import secrets
import time
from collections import Counter, OrderedDict
from typing import Literal
from weakref import WeakValueDictionary

import console
import policies
from async_work import complete, compute, json_response, unpack
from contracts import ValidationLimit, document
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from journal import close, hold_candidate
from pydantic import Field
from settings import Strict
from timeline import Timeline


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


def quality_history(rows):
    groups = {}
    for row in rows:
        feedback = row.get("feedback")
        if not feedback or not row["attempts"]:
            continue
        last = row["attempts"][-1]
        if not last.get("success"):
            continue
        key = row["requested"], row.get("task_id"), last["model"]
        group = groups.setdefault(
            key,
            {
                "route": key[0],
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

    def __init__(self):
        self.items = OrderedDict()
        self.locks = WeakValueDictionary()

    def lookup(self, digest):
        entry = self.items.get(digest)
        if entry and entry[0] > time.monotonic():
            return entry[1]
        return None

    async def get(self, digest, ttl, classify):
        if not ttl:
            return await classify(), "off"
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


def invalid(result, schemas, require_search, json_object, checks=(), messages=()):
    choices = result.get("choices")
    if not choices:
        return "empty_output"
    for choice in choices:
        if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
            return "empty_output"
        if (
            choice["message"].get("refusal")
            or choice.get("finish_reason") == "content_filter"
        ):
            return "refused"
        if choice.get("finish_reason") != "stop":
            return "incomplete_output"
        content = (choice.get("message") or {}).get("content")
        if not isinstance(content, str) or not content.strip():
            if not (json_object or schemas or checks) and any(
                choice["message"].get(k) for k in ("audio", "images", "videos")
            ):
                continue
            return "empty_output"
        if json_object or schemas:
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
        if checks and not policies.check_fields(content, checks, messages):
            return "check_failed"
    if require_search and not result.get("web_search_calls"):
        return "search_missing"
    return None


def dedupe_key(meter, headers):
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


class Execution:
    def __init__(
        self, request, route, data, task, schema, *, project=None, task_id=None
    ):
        self.start = request.scope.get("execution_start", time.monotonic())
        self.timeline = request.scope.get("timeline") or Timeline()
        self.timeline.streaming = data.get("stream") is True
        self.project = project
        self.task = task or task_id
        self.messages = request.scope.get("chat_history", data.get("messages", []))
        self.route = route.for_task(task_id or task) if route else None
        self.trace = request.headers.get("x-ai-trace", "").lower() == "true"
        self.meter = request.scope["token_meter"]
        self.registered = False
        self.settled = False
        self.answer_prices = {}
        self.dedupe = request.scope.get("job_dedupe") or dedupe_key(
            self.meter, request.headers
        )
        self.cache = (
            route.decision_cache_seconds
            if route
            and self.task
            and request.headers.get("x-ai-cache", "").lower() != "bypass"
            else 0
        )
        try:
            self.schemas = policies.enforcement(self.route, data, schema)
        except (ValueError, TypeError, RecursionError, ArithmeticError):
            raise HTTPException(400, "unsupported_validation_schema") from None
        self.verify = bool(
            route
            and (
                route.validate_output
                or route.require_search
                or self.schemas
                or route.checks
                or route.evaluator
                or route.structured_output == "require"
            )
        )
        self.buffered = self.verify or policies.observe_limits(route)
        self.json_object = (
            isinstance(data.get("response_format"), dict)
            and data["response_format"].get("type") == "json_object"
        )
        self.attempted = set()
        self.next_step = 0
        self.assessment = None
        self.lease_seconds = 60 + (
            (route.deadline_ms + 999) // 1000 if route and route.deadline_ms else 3600
        )
        self.status = 0
        self.abort = None
        self.operations = 0
        self.search_attempts = 0
        self.report = {
            "trace_id": secrets.token_hex(16),
            "requested": data["model"],
            "policy_revision": self.meter.revision,
            "created": int(time.time()),
            "strategy": self.route.strategy if route else "direct",
            "task_rule": route is not self.route,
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
        if route:
            self.report["policy_id"] = policy_id(route)
        if self.task:
            self.report["task_id"] = hmac.digest(
                self.meter.digest.encode(), (task_id or self.task).encode(), "sha256"
            ).hex()[:32]

    async def assign(self, data):
        if self.route.strategy != "canary":
            return
        # Sticky for identical input within this policy and credential. Never
        # persist the input or use a caller-supplied flag to choose a variant.
        key = await compute(
            policies.canonical, [data["model"], self.task, data["messages"]]
        )
        bucket = (
            int.from_bytes(
                hmac.digest(self.meter.digest.encode(), key.encode(), "sha256")[:8],
                "big",
            )
            % 100
        )
        variant = "control"
        if bucket < self.route.trial_percent:
            held = await hold_candidate(
                self.meter, data["model"], self.report["policy_id"]
            )
            variant = "held" if held else "candidate"
        self.route = self.route.rollout(variant == "candidate")
        self.report["variant"] = variant
        console.annotate(variant=variant)

    def phase(self, key, start):
        self.timeline.mark(key, start)
        phases = self.report["phases_ms"]
        phases[key] = phases.get(key, 0) + round(1000 * (time.monotonic() - start))

    def plan(self, cache):
        """Count mandatory calls, including cache misses, before spending anything."""
        self.answer_calls = 1 + int(self.route.evaluator is not None)
        self.classifier_required = self.route.decision is not None
        self.cache_key = None
        if self.cache and self.classifier_required:
            self.cache_key = self.decision_key()
            self.classifier_required = cache.lookup(self.cache_key) is None
        minimum = self.answer_calls + int(self.classifier_required)
        if self.route.max_calls and minimum > self.route.max_calls:
            raise HTTPException(400, "insufficient_call_limit")

    def decision_key(self):
        key = (
            self.meter.digest,
            self.meter.policy,
            self.meter.revision,
            self.report["requested"],
            self.task,
        )
        return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).digest()

    async def assess(self, cache, fn, cfg, prompt):
        if self.assessment:
            return self.assessment
        start = time.monotonic()

        async def classify():
            # A hit observed at admission can expire while discovering catalogs.
            if error := self.budget_error(calls_needed=self.answer_calls + 1):
                raise HTTPException(429, error)
            return await fn(cfg, self.route.decision, self.task or prompt)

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

    def attempt(self, choice, meter):
        meter.target = choice.target
        self.answer_start = time.monotonic()
        self.attempted.add(choice.model)
        if choice.step is not None:
            self.next_step = choice.step + 1
        self.report["attempts"].append(
            {
                "model": choice.model,
                "score": choice.score,
                "reason": choice.reason,
                "effort": choice.reasoning_effort,
                "step": choice.step,
                "estimated_usd": choice.metrics.get("cost"),
                "subscription": choice.subscription,
            }
        )
        self.meter = meter

    def begin_call(self, meter, role, model):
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
            "start_ms": self.timeline.offset(meter.call_start),
        }
        self.timeline.calls.append(meter.link)

    def record_usage(self, meter):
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
            searches=len(meter.searches),
            web_operations=len(meter.operations),
            operations=dict(Counter(meter.operations.values())),
            structured=obs.structured,
            schema_valid=obs.valid,
        )
        if not item.get("subscription"):
            item["usage_estimate_usd"] = usage_cost(meter.prices, meter.stats)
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

    def calls(self):
        return self.report["attempts"] + self.report["auxiliary"]

    def cost(self):
        return sum(c["estimated_usd"] for c in self.calls() if c.get("dispatched"))

    def budget_error(self, *, calls_needed=0):
        if not self.route:
            return None
        charged = [a.get("tokens") for a in self.calls() if a.get("dispatched")]
        if self.route.max_calls and len(charged) + calls_needed > self.route.max_calls:
            return "route_call_limit"
        if self.route.max_tokens_per_call is not None:
            if not all(charged):
                return "route_usage_unknown"
            if max(charged, default=0) > self.route.max_tokens_per_call:
                return "call_token_limit"
        if self.route.max_total_tokens is not None:
            if not all(charged):
                return "route_usage_unknown"
            if (
                sum(charged) > self.route.max_total_tokens
                or calls_needed
                and sum(charged) == self.route.max_total_tokens
            ):
                return "route_token_limit"
        return None

    def summary(self):
        self.report["elapsed_ms"] = round(1000 * (time.monotonic() - self.start))
        calls = [x for x in self.calls() if x.get("dispatched")]
        self.report["total_tokens"] = (
            sum(x["tokens"] for x in calls)
            if calls and all(x.get("tokens") for x in calls)
            else None
        )
        self.report["estimated_usd"] = (
            sum(x["estimated_usd"] for x in calls)
            if calls and all(x.get("estimated_usd") is not None for x in calls)
            else None
        )
        self.report["usage_estimate_usd"] = (
            sum(x["usage_estimate_usd"] for x in calls)
            if calls and all(x.get("usage_estimate_usd") is not None for x in calls)
            else None
        )
        self.report["retries"] = max(
            0, len([a for a in self.report["attempts"] if a.get("dispatched")]) - 1
        )
        return self.report

    def outcome(self):
        attempts = self.report["attempts"]
        complete = self.status == 200 and attempts and attempts[-1].get("success")
        self.report["outcome"] = self.abort or ("completed" if complete else "failed")
        self.report["status"] = self.status or 499
        return self.summary()

    def cancel(self, *, expired=False):
        if not self.abort:
            self.abort = "deadline" if expired else "cancelled"
            self.status = 504 if expired else 499
        if self.meter:
            self.meter.observation.success = False
            self.meter.observation.status = self.status

    async def save(self):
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
            tokens=self.report["total_tokens"] or "unknown",
        )

    async def decorate(self, response):
        self.status = response.status_code
        if self.trace and isinstance(response, JSONResponse):
            result = await unpack(response)
            if (
                self.report["attempts"]
                and self.meter.started
                and hasattr(self.meter, "call")
                and not self.buffered
            ):
                self.record_usage(self.meter)
            result["routing"] = {
                **self.summary(),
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


def usage_cost(prices, usage):
    inputs = usage.get("prompt_tokens", usage.get("input_tokens"))
    outputs = usage.get("completion_tokens", usage.get("output_tokens"))
    if (
        inputs is None
        or outputs is None
        or "input_usd" not in prices
        or "output_usd" not in prices
    ):
        return None
    cached = usage.get("prompt_tokens_details", {}).get("cached_tokens", 0)
    if cached > inputs or (cached and "cache_read_usd" not in prices):
        return None
    return (
        (inputs - cached) * prices["input_usd"]
        + cached * prices.get("cache_read_usd", 0)
        + outputs * prices["output_usd"]
    ) / 1e6


def policy_id(route):
    return hashlib.sha256(
        json.dumps(route.model_dump(), sort_keys=True).encode()
    ).hexdigest()[:16]


async def buffered(result, include_usage):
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


async def watched(scope, receive, operation):
    """Watch only after consuming the request body, including time to first byte."""

    async def disconnected():
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return

    work = asyncio.create_task(operation)
    monitor = asyncio.create_task(disconnected())
    try:
        async with asyncio.timeout_at(scope["execution_deadline"]):
            done, _ = await asyncio.wait(
                (work, monitor), return_when=asyncio.FIRST_COMPLETED
            )
            if work in done:
                return await work
            raise HTTPException(499, "client_disconnected")
    except (TimeoutError, asyncio.CancelledError, HTTPException, OSError) as exc:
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

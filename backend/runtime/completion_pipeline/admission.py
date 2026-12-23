"""Price and admit a single provider call before dispatch."""

import time
from dataclasses import dataclass

import circuits
import routing
from caching import prompt as prompt_cache
from chat_protocol import (
    failure,
    rejection,
)
from costs import ledger
from settings import Settings


def _begin_call(cfg, registered, job, meter, role, original, decision):
    model = original["model"]
    meter.registry = registered
    operation = "decision" if decision else ledger.operation(original)
    meter.operation = None if operation == "chat" else operation
    job.begin_call(meter, role, model)
    name = meter.connection
    if name and not job.batch:
        meter.breaker = circuits.policy(cfg, name)
        meter.circuit_key = (
            meter.owner,
            name,
            circuits.key(meter.breaker, model),
        )


def _check_call_cost(job, meter):
    quote = meter.pricing.quote(
        meter.input_bound,
        meter.output_bound,
        unbounded=meter.unbounded,
    )
    meter.call["estimated_usd"] = float(quote) if quote is not None else None
    if job.alias and job.alias.max_cost_usd is not None:
        estimate = meter.call.get("estimated_usd")
        if estimate is None or estimate + job.cost() > job.alias.max_cost_usd:
            return failure(400, "auxiliary_cost_unavailable_or_exceeded")
    return None


def _denial(meter, error):
    if error in {"cost_unbounded", "cost_budget_exhausted"}:
        return rejection(meter.cost_denial)
    code = {
        "invalid_api_key": 401,
        "workspace_changed": 409,
        "duplicate_request": 409,
        "execution_expired": 409,
        "provider_cooling_down": 503,
    }.get(error, 429)
    return failure(
        code,
        error,
        meter.retry_after if code in (429, 503) else None,
    )


async def _admit_meter(
    meter, job, scope, original, routed, stack, counter, data, headers
):
    continuation = bool(job and job.registered)
    meter.can_count_input = counter is not None
    meter.provider_input_tokens = None
    error = await meter.admit(continuation=continuation)
    if error == "count_input":
        # The tentative reservation rolled back. No SQL locks or RPM slots
        # are held while the provider counts. Revalidate every grant afterward.
        start = time.monotonic()
        try:
            meter.provider_input_tokens = await counter(data, headers) or 0
        finally:
            job.phase("token_counting", start)
        error = await meter.admit(continuation=continuation)
    if error:
        return _denial(meter, error)
    meter.include_search_query = scope.get("include_query", True)
    meter.routed = routed
    meter.observation.model = original["model"]
    fmt = original.get("response_format")
    kind = fmt.get("type") if isinstance(fmt, dict) else None
    meter.observation.structured = kind in ("json_object", "json_schema")
    if kind == "json_schema":
        spec = fmt.get("json_schema")
        meter.observation.schema = (
            spec.get("schema", False) if isinstance(spec, dict) else False
        )
    stack.push_async_callback(meter.close)
    return None


@dataclass(frozen=True, slots=True, repr=False)
class CallAdmission:
    cfg: Settings
    registered: dict
    snapshots: routing.Snapshots

    async def call_pricing(self, job, meter, model, *, routed_answer):
        if routed_answer:
            return job.answer_info
        name = meter.connection
        if name in self.cfg.accounts and self.cfg.accounts[name].auth == "chatgpt":
            return {"subscription": True}
        details = await self.snapshots.get(meter, [name], {}, prices_only=True)
        return details[name].get("insights", {}).get(model, {})

    async def admit_call(
        self,
        call,
        scope,
        project,
        source_name,
        original,
        decision,
        data,
        *,
        protocol,
        headers=None,
        counter=None,
    ):
        """Return the admitted payload and headers, or a rejection before dispatch."""
        if call.native and call.native.count_only:
            token = scope.get("token_meter")
            if token and (error := await token.admit_count()):
                return _denial(token, error)
            return data, headers
        meter = call.meter
        if not meter:
            return data, headers
        parent = scope.get("parent_execution")
        job = parent or call.run
        routed = bool(call.run and call.run.alias)
        if source_name != "codex":
            meter.connection = source_name
            meter.capacity = self.cfg.providers[source_name].concurrency
        if job:
            role = scope.get("auxiliary_role", "answer") if parent else "answer"
            _begin_call(self.cfg, self.registered, job, meter, role, original, decision)
            routed_answer = role == "answer" and routed
            info = await self.call_pricing(
                job, meter, call.model, routed_answer=routed_answer
            )
            priced = original
            if (
                source_name != "codex"
                and not decision
                and not scope.get("native_request")
                and protocol
                not in ("embeddings", "speech", "transcription", "moderation", "rerank")
            ):
                data, headers, priced = await prompt_cache.prepare(
                    self.cfg.providers[meter.connection],
                    protocol,
                    meter,
                    info,
                    original,
                    data,
                    headers,
                )
            if job.batch and source_name != "codex":
                protocol = "openai_batch"
            await ledger.prepare(meter, call.model, info, priced, protocol, project)
            # Ranking already quoted routed answers unless prompt caching changed the input.
            needs_quote = not routed_answer or priced is not original
            if needs_quote and (denied := _check_call_cost(job, meter)):
                return denied
        if rejected := await _admit_meter(
            meter,
            job,
            scope,
            original,
            routed or parent is not None,
            call.stack,
            counter,
            data,
            headers,
        ):
            return rejected
        return data, headers

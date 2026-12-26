"""Run direct and routed completions while preserving attempt and delivery lifetimes."""

import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from api import console
from concurrency.async_work import compute, unpack
from fastapi import HTTPException
from fastapi.responses import Response
from inference import affinity, execution, routing
from protocols.chat_output import Stream
from protocols.chat_protocol import failure, qualified_model
from protocols.output import validation_view

from .dispatch import ProviderDispatch

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Any, Protocol

    from config.settings import Alias, DecisionModel, Project, Settings
    from fastapi import Request
    from identity.token_policy import Meter, Policy
    from inference.completions import Admission
    from inference.execution import Execution
    from inference.intent import Assessment
    from inference.routing import Candidate

    type Payload = dict[str, Any]
    type Dispatch = Callable[[Payload, str, AsyncExitStack], Awaitable[Response]]

    class Choose(Protocol):
        async def __call__(
            self,
            policy: Policy | None,
            meter: Meter,
            admission: Admission,
            data: Payload,
            assess: (
                Callable[
                    [Settings, DecisionModel, str, Execution], Awaitable[Assessment]
                ]
                | None
            ),
            run: Execution,
            /,
            *,
            dimensions: Sequence[tuple[int, int]],
        ) -> Candidate | list[Candidate] | None: ...


@dataclass(frozen=True, slots=True)
class _Retry:
    """Keep the provider error only until a subsequent attempt succeeds."""

    failure: Response | None = None


@dataclass(frozen=True, slots=True, repr=False)
class CompletionPipeline:
    dispatch: ProviderDispatch
    choose: "Choose"
    reuse_response: "Callable[[Execution, dict[str, Any], Policy | None, AsyncExitStack, Candidate | None], Awaitable[Response | None]]"
    cache_destination: "Callable[[Candidate,Payload],tuple[str|None,str]]"

    async def start(
        self,
        request: "Request",
        run: "Execution",
        data: "dict[str, Any]",
        policy: "Policy | None",
        stack: "AsyncExitStack",
        choice: "Candidate | None" = None,
    ) -> "Response | None":
        request.scope["execution"] = run
        stack.push_async_callback(run.save)
        return await self.reuse_response(run, data, policy, stack, choice)

    async def record_attempt(
        self, run: "Execution", choice: "Candidate", meter: "Meter", outgoing: "Payload"
    ) -> None:
        run.attempt(choice, meter)
        if run.reuse:
            await run.reuse.selected(
                self.dispatch.cfg,
                choice,
                outgoing,
                self.cache_destination(choice, outgoing),
            )

    async def run_direct(
        self,
        request: "Request",
        project: "Project",
        policy: "Policy | None",
        admission: "Admission",
        data: "dict[str, Any]",
        target: str,
        stack: "AsyncExitStack",
        *,
        decision: bool,
    ) -> "Response":
        model = data["model"]
        run = None
        if request.scope.get("token_meter") and not request.scope.get(
            "parent_execution"
        ):
            try:
                run = execution.Execution(
                    request,
                    None,
                    {**data, "model": qualified_model(target, model)},
                    None,
                    None,
                    project=project,
                )
            except HTTPException as exc:
                return failure(exc.status_code, exc.detail)
            choice = routing.Candidate(
                model=model,
                connection=target,
                target=target,
                reasoning_effort=data.get("reasoning_effort"),
            )
            response = await self.start(request, run, data, policy, stack, choice)
            if response is not None:
                return await run.decorate(response)
            await self.record_attempt(run, choice, run.meter, data)
        response = await self.dispatch.execute(
            request,
            project,
            policy,
            admission,
            data,
            target,
            stack,
            decision=decision,
            run=run,
        )
        if run:
            run.report["attempts"][-1]["status"] = response.status_code
            return await run.decorate(response)
        return response

    async def prepare_attempt(
        self,
        request: "Request",
        run: "Execution",
        root: "Alias",
        choice: "Candidate",
        meter: "Meter",
        outgoing: "Payload",
    ) -> str | None:
        await run.apply_branch(self.dispatch.cfg, root, choice, outgoing)
        alias = execution.require_alias(run.alias)
        execution.select_deadline(request.scope, alias)
        if error := run.branch_budget_error(choice, outgoing):
            return error
        affinity.record(run, choice, root, self.dispatch.cfg, alias)
        await self.record_attempt(run, choice, meter, outgoing)
        return None

    async def prime_response(
        self, response: Response, connection: str, meter: "Meter"
    ) -> Response:
        if not isinstance(response, Stream) or connection in self.dispatch.cfg.accounts:
            return response
        if await response.prime(meter):
            return response
        status = meter.observation.status
        return failure(
            status if status in (400, 422, 429, 504) else 502,
            "provider_timeout" if status == 504 else "upstream_error",
        )

    @staticmethod
    async def finish_buffered(
        request: "Request",
        run: "Execution",
        data: "Payload",
        result: "Payload",
        response: Response,
        stack: AsyncExitStack,
    ) -> Response | None:
        """Return the final response, or None when the evaluator vetoes the answer."""
        alias = execution.require_alias(run.alias)
        if alias.evaluator:
            if violation := run.budget_error(calls_needed=1):
                return failure(429, violation)
            start = time.monotonic()
            try:
                approved = await request.scope["review"](
                    alias.evaluator, run.messages, result, run
                )
            finally:
                run.phase("evaluation", start)
            if violation := run.budget_error():
                return failure(429, violation)
            if not approved:
                return None
        if data.get("stream") and not run.native:
            include = data.get("stream_options") == {"include_usage": True}
            return Stream(execution.buffered(result, include), stack)
        return response

    async def select_attempt(
        self,
        request: "Request",
        run: "Execution",
        root: "Alias",
        policy: "Policy|None",
        admission: "Admission",
        data: "Payload",
        last_failure: Response | None,
    ) -> "tuple[Candidate, Payload] | Response | None":
        """Return a prepared attempt, a terminal response, or None if retries ran out."""
        retry = bool(run.report["attempts"])
        run.alias = root
        execution.select_deadline(request.scope, root)
        if error := run.budget_error(calls_needed=run.answer_calls):
            return last_failure or failure(429, error)
        if error := run.search_budget_error(data):
            return failure(429, error)
        meter = request.scope["new_meter"]() if retry else run.meter
        choice = await self.choose(
            policy,
            meter,
            admission,
            data,
            request.scope["assess"],
            run,
            dimensions=request.scope.get("image_dimensions", ()),
        )
        if not isinstance(choice, routing.Candidate):
            return None if retry else failure(503, "no_eligible_model")
        outgoing = {**data, "model": choice.model}
        if error := await self.prepare_attempt(
            request, run, root, choice, meter, outgoing
        ):
            return failure(429, error)
        return choice, outgoing

    async def run_alias(
        self,
        request: "Request",
        project: "Project",
        policy: "Policy | None",
        admission: "Admission",
        data: "dict[str, Any]",
        run: "Execution",
        stack: "AsyncExitStack",
    ) -> "Response":
        root = execution.require_alias(run.alias)
        run.alias_limits = {data["model"]: root.concurrency} if root.concurrency else {}

        dispatch = partial(
            self.dispatch.execute, request, project, policy, admission, run=run
        )
        last_failure = None
        # Allow a bounded number of admission races independently of the
        # dispatch ceiling. Every retry still passes the normal grant and budget checks.
        for _ in range(14):
            if sum(bool(a.get("dispatched")) for a in run.report["attempts"]) >= 7:
                break
            selected = await self.select_attempt(
                request, run, root, policy, admission, data, last_failure
            )
            if selected is None:
                break
            if isinstance(selected, Response):
                return selected
            choice, outgoing = selected
            outcome = await self.run_attempt(
                request,
                dispatch,
                data,
                run,
                stack,
                choice,
                outgoing,
                recovering=last_failure is not None,
            )
            if not isinstance(outcome, _Retry):
                return outcome
            last_failure = outcome.failure
        return last_failure or failure(502, "output_validation_failed")

    @staticmethod
    async def _validate_buffered(
        run: "Execution",
        response: Response,
        choice: "Candidate",
        data: "Payload",
        alias: "Alias",
    ) -> "tuple[Payload, str | None]":
        result = await unpack(response)
        if run.native and run.verify:
            result = await compute(validation_view, result, choice.model)
        error = await run.validate_answer(result)
        if error:
            run.meter.observation.success = False
        elif not alias.evaluator and not data.get("stream"):
            # The last check has passed. Settle the accepted answer, usage
            # and project lease together, as for an unbuffered response.
            run.status = response.status_code
        return result, error

    async def run_attempt(
        self,
        request: "Request",
        dispatch: "Dispatch",
        data: "Payload",
        run: "Execution",
        stack: AsyncExitStack,
        choice: "Candidate",
        outgoing: "Payload",
        *,
        recovering: bool,
    ) -> Response | _Retry:
        meter = run.meter
        alias = execution.require_alias(run.alias)
        attempt = run.report["attempts"][-1]
        async with AsyncExitStack() as attempt_stack:
            response = await dispatch(outgoing, choice.connection, attempt_stack)
            response = await self.prime_response(response, choice.connection, meter)
            attempt["status"] = response.status_code
            if response.status_code != 200:
                code = (await unpack(response))["error"]["code"]
                return (
                    _Retry(response) if run.retry_provider(choice, code) else response
                )
            if recovering:
                console.recovered()
            if not run.buffered:
                # Settle after public delivery, including streamed chunks.
                stack.push_async_callback(attempt_stack.pop_all().aclose)
                return response
            run.record_usage(meter)
            if violation := run.budget_error():
                meter.observation.success = False
                return failure(429, violation)
            if (
                "_speech" in data
                or "_transcription" in data
                or "_moderation" in data
                or "_rerank" in data
            ):
                return response
            result, error = await self._validate_buffered(
                run, response, choice, data, alias
            )
        # Release the answer slot and settle token usage before the independent
        # evaluator starts. Evaluators can only veto, never choose a provider.
        if not error:
            final = await self.finish_buffered(
                request, run, data, result, response, stack
            )
            if final is not None:
                return final
            error = "evaluation_failed"
            attempt.update(success=False, validation=error)
        if run.escalate(choice, error):
            return _Retry()
        return failure(502, "output_validation_failed")

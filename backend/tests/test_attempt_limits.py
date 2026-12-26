"""Check cost and call ceilings at the point where each attempt could start."""

import time
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from completion_pipeline.attempts import CompletionPipeline
from fastapi import Request, Response
from identity.token_policy import Policy
from inference.completions import Admission
from inference.execution import DecisionCache, Execution, timeout_seconds
from inference.routing import Candidate
from providers.upstream import ProviderCall
from test_alias_graph import alias
from test_dispatch import dispatcher, rejected
from test_rate_window import meter_for
from test_routing import DATA, seed


def request(meter=None, **extras):
    return Request(
        {
            "type": "http",
            "headers": [],
            "token_meter": meter or SimpleNamespace(revision=1),
            **extras,
        }
    )


def target(**options):
    return Candidate(
        connection="a",
        model="m",
        target="a",
        alias_path=["test"],
        positions=[0],
        **options,
    )


async def test_bad_idempotency_header_cannot_reach_a_direct_model():
    pipeline = CompletionPipeline(dispatcher(), AsyncMock(), AsyncMock(), None)
    request_data = request(
        headers=[(b"idempotency-key", b"one"), (b"idempotency-key", b"two")]
    )
    project = pipeline.dispatch.cfg.projects["app"]
    async with AsyncExitStack() as stack:
        response = await pipeline.run_direct(
            request_data, project, None, Admission(), DATA, "a", stack, decision=False
        )
    rejected(response, 400, "invalid_idempotency_key")
    pipeline.reuse_response.assert_not_awaited()


async def test_child_estimate_over_the_remaining_budget_stops_selection():
    dispatch = dispatcher()
    root = alias(max_cost_usd=0.1)
    dispatch.cfg.aliases["test"] = root
    pipeline = CompletionPipeline(
        dispatch,
        AsyncMock(return_value=target(metrics={"cost": 0.2})),
        AsyncMock(),
        None,
    )
    start = time.monotonic()
    req = request(
        execution_start=start,
        execution_deadline=start + timeout_seconds(root, batch=False),
        assess=AsyncMock(),
    )
    run = Execution(req, root, DATA, None, None, project=dispatch.cfg.projects["app"])
    run.plan(DecisionCache())
    response = await pipeline.select_attempt(
        req, run, root, None, Admission(), DATA, None
    )
    rejected(response, 429, "alias_cost_limit")
    assert not run.report["attempts"]


@pytest.mark.parametrize("before", [True, False])
async def test_evaluation_must_fit_the_call_and_token_budget(before):
    rule = alias(
        evaluator={"connection": "b", "model": "m", "criteria": "Correct"},
        max_calls=2,
        max_total_tokens=10,
    )

    async def review(*args):
        run.report["auxiliary"].append({"dispatched": True, "tokens": 4})
        return True

    req = request(review=AsyncMock(side_effect=review))
    run = Execution(req, rule, DATA, None, None)
    run.plan(DecisionCache())
    run.report["attempts"].append({"dispatched": True, "tokens": 7})
    if before:
        run.report["auxiliary"].append({"dispatched": True, "tokens": 1})
    async with AsyncExitStack() as stack:
        response = await CompletionPipeline.finish_buffered(
            req, run, DATA, {}, Response(b"unreviewed"), stack
        )
    rejected(response, 429, "alias_call_limit" if before else "alias_token_limit")
    assert req.scope["review"].await_count == int(not before)
    assert b"unreviewed" not in response.body


async def test_seven_dispatched_attempts_do_not_allow_an_eighth_selection():
    pipeline = CompletionPipeline(dispatcher(), AsyncMock(), AsyncMock(), None)
    req = request()
    run = Execution(req, alias(), DATA, None, None)
    run.report["attempts"] = [{"dispatched": True} for _ in range(7)]
    async with AsyncExitStack() as stack:
        response = await pipeline.run_alias(
            req,
            pipeline.dispatch.cfg.projects["app"],
            None,
            Admission(),
            DATA,
            run,
            stack,
        )
    rejected(response, 502, "output_validation_failed")
    pipeline.choose.assert_not_awaited()


@pytest.fixture
async def meter(storage):
    await seed(storage, Policy())
    return await meter_for(storage)


async def test_metered_auxiliary_call_cannot_spend_above_the_alias_limit(meter):
    provider = dispatcher()
    root = alias(max_cost_usd=0)
    req = request(meter)
    parent = Execution(req, root, DATA, None, None)
    auxiliary = {"parent_execution": parent, "auxiliary_role": "classifier"}
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", meter, None, stack)
        response = await provider.calls.admit_call(
            call,
            auxiliary,
            provider.cfg.projects["app"],
            "a",
            DATA,
            True,
            DATA,
            protocol="chat",
        )
    rejected(response, 400, "auxiliary_cost_unavailable_or_exceeded")
    assert not meter.sent
    assert not parent.registered
    assert parent.report["auxiliary"][0]["role"] == "classifier"


async def test_buffered_speech_preserves_binary_audio_and_reports_usage(meter):
    pipeline = CompletionPipeline(dispatcher(), AsyncMock(), AsyncMock(), None)
    req = request(meter)
    data = {**DATA, "_speech": True}
    run = Execution(req, alias(max_searches=1), data, None, None)
    choice = target()
    run.attempt(choice, meter)
    run.begin_call(meter, "answer", "m")
    meter.observation.dispatched = time.monotonic()
    meter.stats.update(total_tokens=8)
    audio = Response(b"RIFF", media_type="audio/wav")
    async with AsyncExitStack() as stack:
        response = await pipeline.run_attempt(
            req,
            AsyncMock(return_value=audio),
            data,
            run,
            stack,
            choice,
            data,
            recovering=False,
        )
    assert response.body == audio.body
    assert response.media_type == "audio/wav"
    assert run.report["attempts"][0]["tokens"] == 8


async def test_missing_admission_context_stops_before_counting_or_generation(
    meter, monkeypatch
):
    provider = dispatcher()
    monkeypatch.setattr(meter, "admit", AsyncMock(return_value="count_input"))
    counter = AsyncMock()
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", meter, None, stack)
        response = await provider.calls.admit_call(
            call,
            {},
            provider.cfg.projects["app"],
            "a",
            DATA,
            False,
            DATA,
            protocol="chat",
            headers={},
            counter=counter,
        )
    rejected(response, 503, "configuration_unavailable")
    counter.assert_not_awaited()
    assert not meter.sent


async def test_unresolved_budget_denial_remains_a_denial(meter, monkeypatch):
    provider = dispatcher()
    monkeypatch.setattr(meter, "admit", AsyncMock(return_value="cost_budget_exhausted"))
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", meter, None, stack)
        response = await provider.calls.admit_call(
            call,
            {},
            provider.cfg.projects["app"],
            "a",
            DATA,
            False,
            DATA,
            protocol="chat",
        )
    rejected(response, 429, "cost_budget_exhausted")
    assert not meter.sent


async def test_pricing_cannot_use_an_unidentified_connection(meter):
    from fastapi import HTTPException

    run = Execution(request(meter), None, DATA, None, None)
    provider = dispatcher()
    with pytest.raises(HTTPException) as failure:
        await provider.calls.call_pricing(run, meter, "m", routed_answer=False)
    assert failure.value.status_code == 503
    assert failure.value.detail == "configuration_unavailable"


async def test_missing_provider_headers_cannot_fall_through_to_anonymous_generation(
    meter,
):
    from fastapi import HTTPException

    provider = dispatcher()
    run = Execution(request(meter), None, DATA, None, None)
    run.attempt(target(), meter)
    project = provider.cfg.projects["app"]
    async with AsyncExitStack() as stack:
        call = ProviderCall("m", meter, run, stack)
        with pytest.raises(HTTPException) as failure:
            await provider.calls.admit_call(
                call, {}, project, "a", DATA, False, DATA, protocol="chat"
            )
    assert failure.value.status_code == 503
    assert failure.value.detail == "provider_credentials_unavailable"
    assert not meter.sent

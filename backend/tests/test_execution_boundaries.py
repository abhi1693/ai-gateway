"""Request-level validation, deadline, cache and settlement invariants."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Request
from identity.token_policy import Policy
from inference import execution, intent, routing
from storage import database as db
from test_alias_graph import ROOT, A, B, alias
from test_rate_window import meter_for
from test_routing import DATA, config, seed


def request(meter=None, headers=()):
    return Request(
        {
            "type": "http",
            "headers": list(headers),
            "token_meter": meter or SimpleNamespace(revision=1),
        }
    )


def choice(content, **other):
    return {"finish_reason": "stop", "message": {"content": content, **other}}


@pytest.mark.parametrize(
    "choices", [None, [], 1, [None], [{"message": None}], [choice("ok"), choice(" ")]]
)
def test_malformed_choices_are_reported_as_empty_output(choices):
    assert execution.invalid({"choices": choices}, [], False, False) == "empty_output"


def test_text_checks_cannot_be_satisfied_by_media_only():
    body = {"choices": [choice(None, images=[{"type": "image_url"}])]}
    assert execution.invalid(body, [], False, False) is None
    assert execution.invalid(body, [], False, True) == "empty_output"
    assert (
        execution.invalid({"choices": [choice("[]")]}, [], False, True)
        == "invalid_json_object"
    )


@pytest.mark.parametrize("value", [b"  ", b"x" * 129, b"non-ascii-\xef"])
def test_invalid_idempotency_key_never_starts_execution(value):
    req = request(headers=[(b"idempotency-key", value)])
    with pytest.raises(HTTPException) as failure:
        execution.Execution(req, None, DATA, None, None)
    assert failure.value.status_code == 400
    assert failure.value.detail == "invalid_idempotency_key"


def test_a_classifier_refusal_cannot_supply_even_well_formed_probabilities():
    response = {
        "model": "judge",
        "choices": [
            choice(
                json.dumps(dict.fromkeys(intent.QUESTIONS, 0.25)), refusal="declined"
            )
        ],
    }
    with pytest.raises(HTTPException) as failure:
        intent.parse("/v1/chat/completions", response)
    assert failure.value.status_code == 502
    assert failure.value.detail == "invalid_decision_response"


async def test_lru_classifier_cache_does_not_recharge_tokens_on_a_hit():
    cache = execution.DecisionCache()
    assessment = intent.parse(
        "/v1/systemone",
        {
            "model": "judge",
            "answers": {k: {"noul": 0.5} for k in intent.QUESTIONS},
            "usage": {"total_tokens": 7},
        },
    )
    classify = AsyncMock(return_value=assessment)
    for i in range(512):
        fresh, status = await cache.get(str(i).encode(), 60, classify)
        assert status == "miss"
        assert fresh.usage == {"total_tokens": 7}
    hit, status = await cache.get(b"0", 60, classify)
    assert status == "hit"
    assert hit.usage is None
    await cache.get(b"new", 60, classify)
    assert cache.lookup(b"0") is not None
    assert cache.lookup(b"1") is None
    assert classify.await_count == 513


@pytest.mark.parametrize("limited", [False, True])
async def test_classifier_rechecks_budget_and_missing_prompt_before_dispatch(limited):
    cfg = config(
        strategy="intent", decision={"connection": "a", "model": "judge"}, max_calls=2
    )
    run = execution.Execution(request(), cfg.aliases["test"], DATA, None, None)
    cache = execution.DecisionCache()
    run.plan(cache)
    if limited:
        run.report["attempts"].append({"dispatched": True, "tokens": 1})
    classify = AsyncMock()
    with pytest.raises(HTTPException) as failure:
        await run.assess(cache, classify, cfg, "prompt" if limited else None)
    assert failure.value.status_code == (429 if limited else 400)
    assert failure.value.detail == (
        "alias_call_limit" if limited else "decision_prompt_required"
    )
    classify.assert_not_awaited()


def test_branch_rechecks_charges_before_reusing_a_candidate():
    run = execution.Execution(
        request(), alias(max_calls=2, max_cost_usd=0.25), DATA, None, None
    )
    run.plan(execution.DecisionCache())
    target = routing.Candidate(
        connection="a", target="a", model="m", metrics={"cost": 0.25}
    )
    assert run.branch_budget_error(target, DATA) is None
    run.report["auxiliary"].append({"dispatched": True, "estimated_usd": 0.02})
    assert run.branch_budget_error(target, DATA) == "alias_cost_limit"
    run.report["attempts"].append({"dispatched": True})
    assert run.branch_budget_error(target, DATA) == "alias_call_limit"


async def test_a_child_cannot_enable_validation_with_an_unsupported_schema():
    cfg = config()
    cfg.aliases.update(test=alias(ROOT), workers=alias(validate_output=True))
    root = cfg.aliases["test"]
    body = {
        **DATA,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "example", "schema": {"type": "invalid"}},
        },
    }
    run = execution.Execution(
        request(), root, body, None, None, project=cfg.projects["app"]
    )
    target = routing.Candidate(
        connection="a", target="a", model="m", alias_path=["test", "workers"]
    )
    with pytest.raises(HTTPException) as failure:
        await run.apply_branch(cfg, root, target, body)
    assert failure.value.status_code == 400
    assert failure.value.detail == "unsupported_validation_schema"


async def test_canary_uses_only_session_pins_scoped_to_its_variant(storage):
    await seed(storage, Policy())
    meter = await meter_for(storage)
    rule = alias(A, B, strategy="canary", trial_percent=0)
    req = request(meter, [(b"x-ai-session", b"example")])
    initial = execution.Execution(req, rule, DATA, None, None)
    original = initial.pin_key
    await initial.assign(DATA)
    assert initial.pin_key
    assert initial.pin_key != original
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(
            db.SessionPin(
                digest=initial.pin_key,
                token_id=meter.identifier,
                target="backup",
                expires=time.time() + 600,
            )
        )
    same = execution.Execution(req, rule, DATA, None, None)
    await same.assign(DATA)
    assert same.pinned == "backup"


async def test_expired_branch_cannot_extend_the_initial_deadline():
    timer = asyncio.timeout(0)
    signal = asyncio.Event()
    with pytest.raises(TimeoutError):
        async with timer:
            await signal.wait()
    assert timer.expired()
    scope = {
        "execution_start": time.monotonic(),
        "execution_deadline": timer.when(),
        "execution_timer": timer,
    }
    branch = alias(deadline_ms=1000)
    with pytest.raises(TimeoutError):
        execution.select_deadline(scope, branch)
    assert timer.when() == scope["execution_deadline"]


async def test_cancellation_during_settlement_releases_the_lease_and_records_499(
    storage, monkeypatch
):
    await seed(storage, Policy())
    meter = await meter_for(storage)
    run = execution.Execution(request(meter), None, DATA, None, None)
    assert run.budget_error() is None
    trace = run.report["trace_id"]
    now = time.time()
    async with db.AsyncSession(storage) as session, session.begin():
        session.add(
            db.AdmissionLease(
                trace_id=trace,
                owner=meter.owner,
                project=meter.project,
                created=now,
                expires=now + 60,
            )
        )
        session.add(
            db.RequestLog(
                trace_id=trace,
                owner=meter.owner,
                token_id=meter.identifier,
                scope="test",
                requested="test",
                created=now,
                data=run.report,
            )
        )
    run.registered = True
    started, release = asyncio.Event(), asyncio.Event()
    close = execution.close

    async def delayed_close(current):
        started.set()
        await release.wait()
        await close(current)

    monkeypatch.setattr(execution, "close", delayed_close)
    saving = asyncio.create_task(run.save())
    await asyncio.wait_for(started.wait(), timeout=5)
    saving.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await saving
    async with db.AsyncSession(storage) as session:
        lease = await session.get(db.AdmissionLease, trace)
        log = await session.get(db.RequestLog, trace)
        assert lease.expires == 0
        assert log.data["status"] == 499
        assert log.data["outcome"] == "cancelled"


async def test_classifier_must_never_cache_unkeyed_results():
    cache = execution.DecisionCache()
    classify = AsyncMock()
    with pytest.raises(ValueError, match="cache key"):
        await cache.get(None, 60, classify)
    classify.assert_not_awaited()


def test_direct_runs_reject_alias_operations_without_a_bound_policy():
    run = execution.Execution(request(), None, DATA, None, None)
    cache = execution.DecisionCache()
    with pytest.raises(HTTPException) as failure:
        run.plan(cache)
    assert failure.value.status_code == 503
    assert failure.value.detail == "configuration_unavailable"
    assert run.report["attempts"] == []


async def test_missing_classification_model_never_selects_an_implicit_provider():
    cfg = config()
    run = execution.Execution(request(), cfg.aliases["test"], DATA, None, None)
    cache = execution.DecisionCache()
    run.plan(cache)
    classify = AsyncMock()
    with pytest.raises(HTTPException) as failure:
        await run.assess(cache, classify, cfg, "test")
    assert failure.value.status_code == 503
    assert failure.value.detail == "decision_model_unavailable"
    classify.assert_not_awaited()


async def test_branch_requires_the_authorized_project_before_mutating_request_limits():
    cfg = config(max_output_tokens=5)
    root = cfg.aliases["test"]
    run = execution.Execution(request(), root, DATA, None, None)
    model = routing.Candidate(
        connection="a", target="a", model="m", alias_path=["test"]
    )
    data = dict(DATA)
    with pytest.raises(HTTPException) as failure:
        await run.apply_branch(cfg, root, model, data)
    assert failure.value.status_code == 503
    assert data == DATA

"""Offline authorization and acceptance checks for a metered alias trial."""

import asyncio
import json

import httpx
import pytest
from fastapi import HTTPException, Request
from identity.token_policy import Policy
from inference import evaluation, intent, replay_checks
from inference.service import Router
from protocols.contracts import Issue
from test_alias_execution import provider
from test_routing import DATA, config, seed


def trial(**options):
    return evaluation.Trial(revision=1, token_id="test", target="test", request=options)


async def test_workspace_trial_rechecks_ownership_and_rejects_unavailable_routing(
    storage,
):
    revision = await seed(storage, Policy())
    calls = []
    router = Router(storage, transport=httpx.MockTransport(provider(calls)))
    case = trial(messages=DATA["messages"]).model_copy(update={"revision": revision})
    user = {"identity": "owner", "owner": "local"}
    request = Request({"type": "http"}, receive=asyncio.Queue().get)
    for engine, identity, name, status in [
        (None, "owner", "test", 503),
        (router, "another", "test", 401),
        (router, "owner", "retired", 404),
    ]:
        with pytest.raises(HTTPException) as failure:
            await evaluation.trial(
                storage,
                engine,
                {**user, "identity": identity},
                name,
                case.model_copy(update={"target": name}),
                request,
            )
        assert failure.value.status_code == status
    result = await evaluation.trial(
        storage,
        router,
        user,
        "test",
        case.model_copy(update={"bypass_cache": True}),
        request,
    )
    assert result.accepted and result.status == 200
    assert not result.executed
    assert calls == []


def test_unknown_replay_format_is_rejected_before_dispatch():
    with pytest.raises(Issue, match="invalid_format"):
        replay_checks.compile_checks({"response_format": {"type": "xml"}})


@pytest.mark.parametrize(
    "options,message",
    [
        ({"response_format": {"type": "json_object"}}, {"content": "[]"}),
        (
            {"modalities": ["image"]},
            {"images": [{"type": "text", "text": "description"}]},
        ),
    ],
)
def test_successful_transport_is_not_enough_for_replay_acceptance(options, message):
    body = {"choices": [{"message": message, "finish_reason": "stop"}]}
    assert not replay_checks.accepted(body, trial(**options), [])


def test_blank_classifier_input_is_rejected_before_choosing_an_adapter():
    cfg = config(strategy="intent", decision={"connection": "a", "model": "judge"})
    with pytest.raises(HTTPException) as failure:
        intent.prepare(cfg, cfg.aliases["test"].decision, " \n")
    assert failure.value.status_code == 400
    assert failure.value.detail == "decision_prompt_required"


@pytest.mark.parametrize(
    "value", [{"accepted": 1}, {"accepted": True, "reason": "ok"}, ["yes"]]
)
def test_invalid_reviewer_response_cannot_authorize_an_answer(value):
    with pytest.raises(HTTPException) as failure:
        intent.verdict(
            {
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(value)}}
                ]
            }
        )
    assert failure.value.status_code == 502
    assert failure.value.detail == "invalid_evaluator_response"

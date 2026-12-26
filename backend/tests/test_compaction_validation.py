"""Test compaction with real gateway items and no external inference."""

import asyncio
import json
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from identity.token_policy import Meter, Policy
from inference import auto_compaction, compaction
from media import content_files
from protocols.registry import Native
from storage import database as db
from test_alias_execution import AUTH, make, provider
from test_auto_compaction import HISTORY
from test_compaction import INPUT, PATH, SUMMARY
from test_routing import seed


@pytest.fixture
def meter(storage):
    token = db.ApiToken(
        owner="local",
        issued_to="owner",
        project="app",
        digest=db.digest("air_test"),
        id="test",
        label="test",
    )
    return Meter(storage, token, 1)


def completion(text=SUMMARY, finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": text}}]}


def test_duplicate_compactions_are_rejected_without_exposing_the_first_summary(meter):
    items = compaction.compact(completion(), [], meter)["output"] * 2
    original = deepcopy(items)
    with pytest.raises(ValueError):
        compaction.restore(items, meter)
    assert items == original


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"model": "a/m", "input": [42]},
        {"model": "a/m", "input": "prompt", "instructions": False},
        {"model": "a/m", "input": [{"type": "compaction", "id": "missing"}]},
    ],
)
async def test_malformed_compaction_is_rejected_before_inference(storage, payload):
    await seed(storage, Policy())
    calls = []
    with TestClient(make(storage, provider(calls)), headers=AUTH) as client:
        response = client.post(PATH, json=payload)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_compaction_request"
    assert not calls


async def test_conversation_reference_compacts_without_mutating_the_original(storage):
    await seed(storage, Policy())
    calls = []
    with TestClient(make(storage, provider(calls, SUMMARY)), headers=AUTH) as client:
        identifier = client.post("/v1/conversations", json={"items": INPUT}).json()[
            "id"
        ]
        response = client.post(
            PATH, json={"model": "a/m", "conversation": {"id": identifier}}
        )
        assert response.status_code == 200
        assert response.json()["output"][0]["content"][0]["text"] == INPUT[0]["content"]
        assert (
            len(client.get(f"/v1/conversations/{identifier}/items").json()["data"]) == 2
        )
    assert len(calls) == 1


@pytest.mark.parametrize("mode", ["blank", "truncated", "too_large"])
async def test_bad_summary_is_a_non_retryable_failure_without_partial_data(meter, mode):
    if mode == "blank":
        message = completion(" ")
    elif mode == "truncated":
        message = completion(finish="length")
    else:
        message = completion("x" * content_files.TEXT_LIMIT)
    request = Request({"type": "http", "token_meter": meter, "compact_users": []})
    result = await compaction.respond(request, JSONResponse(message))
    assert result.status_code == 502
    assert result.headers["x-should-retry"] == "false"
    assert json.loads(result.body)["error"]["code"] == "invalid_compaction_result"


@pytest.mark.parametrize("kind", ["image", "tool", "native_call"])
async def test_automatic_compaction_does_not_summarize_non_text_entries(kind):
    summarize = AsyncMock()
    scope = {"type": "http", "compact_threshold": 1, "summarize": summarize}
    messages = deepcopy(HISTORY)
    if kind == "image":
        messages[1]["content"] = [
            {"type": "image_url", "image_url": {"url": "https://example.org/image.png"}}
        ]
    elif kind == "tool":
        messages[2]["tool_calls"] = []
    else:
        scope["native_request"] = Native(
            "responses", {"input": [{"type": "function_call"}]}, None
        )
    request = Request(scope, receive=asyncio.Queue().get)
    result = await auto_compaction.run(request, {"messages": messages}, "test", False)
    assert result.status_code == 400
    assert json.loads(result.body)["error"]["code"] == "unsupported_compaction_input"
    summarize.assert_not_awaited()


def test_only_turns_after_the_last_system_instruction_are_compacted():
    messages = [
        *HISTORY[:-1],
        {"role": "developer", "content": "Start a new topic."},
        *HISTORY[1:],
    ]
    assert auto_compaction.plan({"messages": messages}, 1, None) == (4, 6)


def test_latest_user_turn_is_preserved_without_a_completed_answer():
    messages = [
        *HISTORY[:-1],
        {"role": "developer", "content": "New topic"},
        HISTORY[-1],
    ]
    assert auto_compaction.plan({"messages": messages}, 1, None) is None

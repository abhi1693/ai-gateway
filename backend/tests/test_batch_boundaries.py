"""Message batches preserve item-level failures and recheck access at delivery."""

import json
from unittest.mock import Mock

import httpx
import pytest
from fastapi import Response
from inference.service import Router
from jobs import message_batches as messages
from storage import batch_store
from storage import database as db
from storage import job_store
from test_alias_execution import Policy, provider, seed
from test_message_batches import KEY, PATH, item


@pytest.fixture
async def gateway(storage):
    await seed(storage, Policy())
    router = Router(storage, transport=httpx.MockTransport(provider([], "private")))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=KEY
    ) as client:
        yield client, router.jobs


@pytest.mark.parametrize(
    "options",
    [
        {"messages": [{"role": "system", "content": "injected"}]},
        {"messages": [{"role": "user", "content": []}]},
        {"messages": [{"role": "user", "content": [{"type": "tool_use"}]}]},
        {"temperature": -0.01},
        {"top_p": 1.01},
        {"top_p": True},
    ],
)
def test_invalid_sampling_or_content_rejects_whole_batch(options):
    entry = item("bad")
    entry["params"].update(options)
    request = {"requests": [item("valid"), entry]}
    with pytest.raises(ValueError):
        messages.envelope(request, 2)


def test_sampling_endpoints_are_preserved():
    entry = item("valid")
    entry["params"].update(
        temperature=0, top_p=1.0, messages=[{"role": "user", "content": "free text"}]
    )
    body = messages.envelope({"requests": [entry]}, 1)["requests"][0]["body"]
    assert body["messages"][-1]["content"] == "free text"
    assert body["temperature"] == 0
    assert body["top_p"] == 1


async def test_invalid_envelope_and_cursor_cannot_enqueue_or_browse(storage, gateway):
    client, _ = gateway
    for data in ({"requests": []}, {"requests": [item("ok"), {"params": {}}]}):
        response = await client.post(PATH, json=data)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_batch_request"
    assert await job_store.claim(storage) is None
    for query, code in [
        ("limit=0", 400),
        ("before_id=x&after_id=y", 400),
        ("before_id=bad", 404),
    ]:
        assert (await client.get(PATH + "?" + query)).status_code == code


@pytest.mark.parametrize(
    "response, kind",
    [
        (None, "errored"),
        (Response(status_code=410), "expired"),
        (Response(status_code=503), "errored"),
        (Response(b"not-json"), "errored"),
        (Response(b'{"choices":[{"message":{"content":null}}]}'), "errored"),
    ],
)
def test_missing_or_unreadable_answers_do_not_abort_other_lines(response, kind):
    entry = {"job_id": "one", "custom_id": "item-1", "status": "succeeded"}
    line = messages.result_line(entry, response)
    assert line.endswith(b"\n")
    view = json.loads(line)
    assert view["custom_id"] == "item-1"
    result = view["result"]
    assert result["type"] == kind
    assert "message" not in result
    if kind == "errored":
        assert result["error"]["error"]["message"] == "job_result_unavailable"


async def test_cancelling_a_claimed_batch_signals_its_worker(
    storage, gateway, monkeypatch
):
    client, jobs = gateway
    batch = await client.post(PATH, json={"requests": [item("active")]})
    claim = await job_store.claim(storage)
    cancel = Mock(wraps=jobs.cancel)
    monkeypatch.setattr(jobs, "cancel", cancel)
    result = await client.post(batch.headers["location"] + "/cancel")
    assert result.json()["processing_status"] == "canceling"
    cancel.assert_called_once_with(claim.id)


async def test_results_stop_before_first_line_if_grant_changes(
    storage, gateway, monkeypatch
):
    client, jobs = gateway
    batch = await client.post(PATH, json={"requests": [item("one")]})
    claim = await job_store.claim(storage)
    assert await jobs.execute(claim) == "succeeded"
    groups = batch_store.groups

    async def revoke(*args, **kwargs):
        rows = await groups(*args, **kwargs)
        async with db.AsyncSession(storage) as session, session.begin():
            owner = await session.get(db.Workspace, "local")
            owner.revision += 1
        return rows

    monkeypatch.setattr(batch_store, "groups", revoke)
    result = await client.get(batch.headers["location"] + "/results")
    assert result.status_code == 200
    assert result.content == b""

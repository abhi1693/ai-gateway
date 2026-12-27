"""Failure responses must not leak private chat data or complete a failed turn."""

import pytest
from api import playground
from api.workspace_inference import WorkspaceInference
from protocols import chat_protocol
from sqlalchemy.exc import SQLAlchemyError
from storage import database as db
from storage import playground_store as store
from test_account import SCOPE
from test_playground import ALICE, CHATS, SEND, signed_in, submission

NATIVE = {"model": "first/m", "input": [{"role": "user", "content": "hello"}]}


def test_bad_playground_payloads_are_rejected_before_creating_a_chat(
    storage, monkeypatch
):
    with signed_in(storage) as (client, token):
        body = submission(token)
        invalid = [
            ({**NATIVE, "input": []}, "invalid_request"),
            ({**NATIVE, "extra": 123}, "invalid_request"),
            ({**NATIVE, "background": 1}, "invalid_request"),
            ({**NATIVE, "background": True, "stream": True}, "invalid_request"),
            (
                {**NATIVE, "text": {"format": {"type": "unknown"}}},
                "invalid_response_format",
            ),
            (
                {
                    **body["request"],
                    "output_file": {"format": "txt", "filename": "../a.txt"},
                },
                "invalid_attachment",
            ),
        ]
        for request, code in invalid:
            reply = client.post(SEND, json={**body, "request": request})
            assert reply.status_code == 400
            assert reply.json()["error"]["code"] == code
            assert reply.headers["x-should-retry"] == "false"

        monkeypatch.setattr(chat_protocol, "INPUT_LIMIT", 64)
        large = client.post(SEND, json=submission(token, prompt="x" * 65))
        assert large.status_code == 413
        assert large.json()["error"]["code"] == "request_too_large"
        assert client.get(CHATS).json()["items"] == []


async def test_unreadable_history_is_private_on_listing_detail_and_cancel(storage):
    with signed_in(storage) as (client, token):
        body = submission(token)
        result = client.post(SEND, json=body)
        assert result.status_code == 200
        chat = result.headers["x-playground-chat"]
        async with db.AsyncSession(storage) as session, session.begin():
            record = await session.get(store.Chat, chat)
            record.title = b"unreadable private title"
            turn = await session.get(store.Turn, body["turn_id"])
            turn.request = b"unreadable private turn"
        url = CHATS + "/" + chat
        for path in (CHATS, url):
            unavailable = client.get(path)
            assert unavailable.status_code == 503
            assert "no-store" in unavailable.headers["cache-control"]
            assert "private" not in unavailable.text
        cancelled = client.post(url + "/turns/" + body["turn_id"] + "/cancel")
        assert cancelled.status_code == 503
        assert "no-store" in cancelled.headers["cache-control"]
        assert "private" not in cancelled.text


@pytest.mark.parametrize("status", [429, 503])
async def test_temporary_background_failure_preserves_running_turn(
    storage, monkeypatch, status
):
    async def busy(self, *, background_id, cancel):
        assert background_id == "task-id"
        assert cancel is False
        return status, {"error": "private remote detail"}

    with signed_in(storage) as (client, token):
        owner = client.headers[SCOPE]
        body = store.SendChat.model_validate(
            submission(token, request={**NATIVE, "background": True})
        )
        chat, _ = await store.start(storage, owner, body, "first", author=ALICE)
        await store.finish(
            storage,
            owner,
            chat,
            body,
            "first",
            {"id": "task-id", "status": "queued"},
            status="running",
            http_status=200,
        )
        monkeypatch.setattr(WorkspaceInference, "background", busy)
        reply = client.get(CHATS + "/" + chat)
        assert reply.status_code == 503
        assert "private remote detail" not in reply.text
        async with db.AsyncSession(storage) as session:
            saved = await session.get(store.Turn, body.turn_id)
            assert saved.status == "running"
            assert saved.http_status == 200


def test_non_streaming_receipt_requires_a_successful_history_write(
    storage, monkeypatch
):
    async def unavailable(*args, **kwargs):
        raise SQLAlchemyError("private database details")

    monkeypatch.setattr(store, "finish", unavailable)
    with signed_in(storage) as (client, token):
        reply = client.post(SEND, json=submission(token))
        assert reply.status_code == 503
        assert "private database details" not in reply.text
        assert "A reply" not in reply.text


@pytest.mark.parametrize("stream", [True, False])
def test_oversized_output_never_completes_the_turn(storage, monkeypatch, stream):
    monkeypatch.setattr(playground, "LIMIT", 8)
    with signed_in(storage) as (client, token):
        body = submission(token, stream=stream)
        reply = client.post(SEND, json=body)
        assert reply.status_code == (200 if stream else 502)
        assert "invalid_response" in reply.text
        assert "[DONE]" not in reply.text
        assert "A reply" not in reply.text
        saved = client.get(CHATS + "/" + body["turn_id"]).json()
        assert saved["status"] == "failed"
        assert saved["response"]["error"]["code"] == "invalid_response"

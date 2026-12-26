"""Storage failures must never disclose a different or stale conversation."""

import json
import time

import pytest
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from identity.token_policy import Policy
from media import content_files
from sqlalchemy import delete, event, update
from sqlalchemy.exc import OperationalError
from sqlmodel.ext.asyncio.session import AsyncSession
from storage import conversations
from storage import database as db
from storage import playground_store as playground
from storage import response_store as store
from storage import stored_chats as chats
from test_alias_execution import AUTH, make
from test_native_api import output, setup_native, upstream
from test_rate_window import meter_for
from test_routing import DATA, seed

CONVERSATIONS = "/v1/conversations"
CHAT = "/v1/chat/completions"
DONE = b"data: [DONE]\n\n"


@pytest.fixture
async def access(storage):
    await seed(storage, Policy())
    return await meter_for(storage)


async def test_conversations_support_no_body_but_reject_ambiguous_or_oversize_requests(
    storage, monkeypatch
):
    await setup_native(storage)
    with TestClient(make(storage, upstream), headers=AUTH) as client:
        created = client.post(CONVERSATIONS)
        assert created.status_code == 200
        assert created.json()["metadata"] == {}
        assert client.get(CONVERSATIONS + "/wrong").status_code == 404
        duplicate = client.post(
            CONVERSATIONS,
            content=b'{"metadata":{},"metadata":{}}',
            headers={"Content-Type": "application/json"},
        )
        assert duplicate.status_code == 400
        assert duplicate.json()["error"]["code"] == "invalid_conversation_request"
        monkeypatch.setattr(content_files, "TEXT_LIMIT", 128)
        large = client.post(CONVERSATIONS, json={"metadata": {"key": "x" * 128}})
        assert large.status_code == 413
        assert large.json()["error"]["code"] == "request_too_large"


async def test_invalid_options_do_not_turn_into_successful_history_reads(storage):
    await setup_native(storage)
    response = "/v1/responses/resp_" + "a" * 32
    key = "chatcmpl-" + "0" * 52
    with TestClient(make(storage, upstream), headers=AUTH) as client:
        for path in (CHAT, CHAT + "/" + key, response):
            res = client.get(path, params={"extra": "x"})
            assert res.status_code == 400
            assert res.headers["x-should-retry"] == "false"
        for path in (CHAT + "/bad", CHAT + "?after=" + key):
            missing = client.get(path)
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "chat_completion_not_found"
        cancel = client.post(response + "/cancel")
        assert cancel.status_code == 400
        assert cancel.json()["error"]["code"] == "response_not_background"


async def test_chat_must_fit_both_when_expanding_and_after_output(access):
    row = store.new_row(access, "conv_" + "0" * 32)
    items = conversations.items(DATA["messages"]) * 1024
    chat = conversations.Conversation(row, {"items": items})
    row.payload = chat.pack()
    assert len(json.loads(store.decrypt(row))["items"]) == 1024
    with pytest.raises(HTTPException) as expanded:
        chat.expand({"input": "next"})
    assert expanded.value.status_code == 413
    with pytest.raises(HTTPException) as packed:
        chat.pack()
    assert packed.value.status_code == 413
    assert packed.value.detail == "conversation_too_large"


async def test_response_requires_both_authenticated_caller_and_input_snapshot(access):
    denied = await store.save(None, {}, None, None, None)
    assert denied.status_code == 401
    assert json.loads(denied.body)["error"]["code"] == "invalid_api_key"
    response = {"id": store.identifier()}
    with pytest.raises(ValueError, match="require inputs"):
        await store.commit(access, body=response)


async def test_replayed_ciphertext_cannot_cross_storage_records(storage, access):
    row = store.new_row(access, store.identifier())
    other = store.new_row(access, store.identifier())
    row.payload = store.encrypt(other, {"private": "other response"})
    async with (
        AsyncSession(storage, expire_on_commit=False) as session,
        session.begin(),
    ):
        session.add(row)
    with pytest.raises(HTTPException) as rejected:
        await store.load(access, row.id, "response")
    assert rejected.value.status_code == 503
    assert rejected.value.detail == "response_unavailable"
    with pytest.raises(HTTPException) as chat:
        chats.decode(row)
    assert chat.value.detail == "chat_storage_unavailable"


async def test_delete_wins_while_decrypting_a_response(access, monkeypatch):
    key = store.identifier()
    await store.commit(access, body={"id": key}, inputs="old request")
    compute = store.compute

    async def delete_before_return(*args):
        value = await compute(*args)
        await store.remove(access, key, "response")
        return value

    monkeypatch.setattr(store, "compute", delete_before_return)
    with pytest.raises(HTTPException) as missing:
        await store.load(access, key, "response")
    assert missing.value.status_code == 404
    assert missing.value.detail == "response_not_found"


async def test_database_failure_does_not_release_unsaved_content(access, storage):
    def fail_write(conn, cursor, statement, params, context, many):
        if statement.startswith("INSERT"):
            raise OperationalError(
                statement, params, ConnectionError("private database failure")
            )

    engine = storage.sync_engine
    event.listen(engine, "before_cursor_execute", fail_write)
    try:
        chat = await save_chat(access)
        response = await store.save(
            access, {"output": []}, store.identifier(), None, "private"
        )
    finally:
        event.remove(engine, "before_cursor_execute", fail_write)
    for result, name in [(chat, "chat"), (response, "response")]:
        assert result.status_code == 503
        assert json.loads(result.body)["error"]["code"] == name + "_storage_unavailable"
        assert b"private" not in result.body


async def save_chat(access):
    request = Request({"type": "http", "token_meter": access})
    return await chats.save(
        request,
        chats.capture(DATA.copy()),
        JSONResponse({"choices": [], "private": "content"}),
    )


async def test_grant_change_invalidates_a_pending_chat_save(access, storage):
    async with AsyncSession(storage) as session, session.begin():
        row = await session.get(db.Workspace, access.owner)
        row.revision += 1
    denied = await save_chat(access)
    assert denied.status_code == 409
    assert json.loads(denied.body)["error"]["code"] == "workspace_changed"
    assert b"private" not in denied.body


@pytest.mark.parametrize("previous", [[], [{"type": "message"}]])
def test_replay_needs_a_supported_previous_assistant_item(previous):
    saved = [{"output": previous}, []]
    with pytest.raises(HTTPException) as error:
        store.expand_input({"input": "next"}, saved, require_input=True)
    assert error.value.detail == "unsupported_previous_output"


def test_replay_validates_complete_history_and_size_after_expansion(monkeypatch):
    previous = output(False)
    with pytest.raises(HTTPException) as legacy:
        store.expand_input({"input": "next"}, previous, require_input=True)
    assert legacy.value.detail == "response_inputs_not_stored"
    saved = [previous, store.snapshot("first question")]
    with pytest.raises(ValueError):
        store.expand_input({}, saved, require_input=True)
    monkeypatch.setattr(content_files, "WIRE_LIMIT", 64)
    with pytest.raises(HTTPException) as size:
        store.expand_input({"input": "next"}, saved, require_input=True)
    assert size.value.status_code == 413


def test_invalid_history_records_are_not_returned_as_successful_responses():
    bad = json.dumps([{}, [{"id": "x", "type": "message", "content": [None]}]]).encode()
    with pytest.raises(HTTPException) as invalid:
        store.read_response(bad, None)
    assert invalid.value.status_code == 503
    with pytest.raises(HTTPException) as corrupt:
        chats.unpack(b"not json")
    assert corrupt.value.status_code == 503
    with pytest.raises(TypeError):
        chats.capture({"messages": []})


def recording(access):
    row = store.new_row(access, "chatcmpl-" + "0" * 52)
    return chats.Recording(access, row, chats.capture(DATA.copy()))


def frame(text, finish=None):
    item = {
        "index": 0,
        "delta": {"content": text, "name": "answer"},
        "finish_reason": finish,
    }
    return b"data: " + json.dumps({"choices": [item]}).encode() + b"\n\n"


@pytest.mark.parametrize("partial", [True, False])
async def test_incomplete_recordings_return_a_stream_error_and_are_not_stored(
    access, partial
):
    stream = recording(access)
    if partial:
        await stream.frame(frame("incomplete"))
    failure = await stream.frame(DONE)
    assert b"chat_storage_unavailable" in failure
    assert b"incomplete" not in failure
    assert (await chats.listing(access, {}))["data"] == []


async def test_large_chat_stream_retains_public_fields_and_message_order(access):
    stream = recording(access)
    key = stream.row.id
    text = "x" * 65536
    await stream.frame(frame(text))
    await stream.frame(frame("tail", "stop"))
    assert await stream.frame(DONE) == DONE
    _, raw = await store.load(access, key, "chat")
    body, _, _ = chats.unpack(raw)
    message = body["choices"][0]["message"]
    assert message["name"] == "answer"
    assert message["content"] == text + "tail"


def turn(**values):
    return playground.SendChat(
        revision=1,
        token_id="test",
        turn_id="a" * 32,
        request={
            "model": "test",
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "image_url", "image_url": {"url": "example"}}],
                }
            ],
        },
        **values,
    )


async def test_playground_requires_chat_for_existing_head(storage, access):
    body = turn(head="b" * 32)
    with pytest.raises(HTTPException) as error:
        await playground.start(storage, access.owner, body, "request")
    assert error.value.status_code == 400
    assert "Select the conversation" in error.value.detail


async def test_playground_stale_turn_and_title_validation(storage, access):
    owner = access.owner
    key, number = await playground.start(storage, owner, turn(), "request")
    with pytest.raises(HTTPException) as missing:
        await playground.detail(storage, owner, key, number + 1)
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as blank:
        await playground.rename(storage, owner, key, "  ")
    assert blank.value.status_code == 422
    async with AsyncSession(storage) as session, session.begin():
        await session.exec(
            update(playground.Turn)
            .where(playground.Turn.chat == key)
            .values(created=time.time() - playground.STALE - 1)
        )
    data = json.loads(await playground.detail(storage, owner, key))
    assert data["status"] == "interrupted"
    assert data["chat"]["title"] == "New chat"


@pytest.mark.parametrize("remove", [True, False])
async def test_incomplete_or_misbound_playground_history_is_unreadable(
    storage, access, remove
):
    owner = access.owner
    key, _ = await playground.start(storage, owner, turn(), "request")
    async with AsyncSession(storage) as session, session.begin():
        if remove:
            await session.exec(
                delete(playground.Message).where(playground.Message.chat == key)
            )
        else:
            row = await session.get(playground.Chat, key)
            row.title = playground.seal(
                db.cipher(), owner, "another", "title", "", "other title"
            )
    with pytest.raises(InvalidToken):
        await playground.detail(storage, owner, key)

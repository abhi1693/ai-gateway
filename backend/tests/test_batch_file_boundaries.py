"""Admission, storage and delivery failures for OpenAI-compatible batch files."""

import json
from unittest.mock import Mock

import httpx
import pytest
from identity.token_policy import Policy
from inference.service import Router
from jobs import batch_uploads
from media import content_files
from storage import batch_store
from storage import database as db
from storage import job_store, response_store
from test_batch_uploads import META, RAW
from test_batches import AUTH, PATH, item, seed
from test_retained_jobs import reply

FILES = "/v1/files"
UPLOADS = "/v1/uploads"


@pytest.fixture
async def gateway(storage):
    await seed(storage, Policy())
    router = Router(
        storage,
        transport=httpx.MockTransport(lambda _: pytest.fail("unexpected inference")),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=router), base_url="http://test", headers=AUTH
    ) as client:
        yield client, router.jobs


def denied(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert response.headers["cache-control"] == "no-store"


async def test_batch_validation_is_atomic(storage, gateway, monkeypatch):
    client, queue = gateway
    valid = item("first", "a/m")
    invalid = item("bad", "b/m")
    invalid["body"]["output_file"] = {"format": "txt", "filename": "a.pdf"}
    denied(await client.post(PATH, content=b"{}"), 415, "expected_json")
    for data in [
        {"requests": []},
        {"requests": [valid], "input_file_id": "file-any"},
        {"input_file_id": "batch_1234"},
        {"requests": [valid, {"method": "GET"}]},
    ]:
        denied(await client.post(PATH, json=data), 400, "invalid_batch_request")
    denied(
        await client.post(PATH, json={"requests": [valid, invalid]}),
        400,
        "unsupported_file_type",
    )
    monkeypatch.setattr(content_files, "WIRE_LIMIT", 8)
    denied(
        await client.post(PATH, json={"requests": [valid]}), 413, "request_too_large"
    )
    queue.stop()
    denied(
        await client.post(PATH, json={"requests": [valid]}), 503, "job_queue_stopping"
    )
    assert await job_store.claim(storage) is None


async def test_only_bounded_batch_jsonl_is_persisted(gateway, monkeypatch):
    client, _ = gateway
    denied(await client.post(FILES, json={}), 415, "invalid_batch_file")
    for purpose, raw in [("other", RAW), ("batch", b""), ("batch", b"{}\n" * 101)]:
        res = await client.post(
            FILES, data={"purpose": purpose}, files={"file": ("data.jsonl", raw)}
        )
        denied(res, 400, "invalid_batch_file")
    monkeypatch.setattr(content_files, "WIRE_LIMIT", 8)
    res = await client.post(
        FILES, data={"purpose": "batch"}, files={"file": ("data.jsonl", RAW)}
    )
    denied(res, 413, "request_too_large")
    assert (await client.get(FILES)).json()["data"] == []


async def test_openai_batch_signals_running_job_and_withholds_pending_outputs(
    storage, gateway, monkeypatch
):
    client, queue = gateway
    res = await client.post(PATH, json={"requests": [item("first", "a/m")]})
    claim = await job_store.claim(storage)
    path = FILES + "/file-out-" + res.json()["id"] + "/content"
    denied(await client.get(path), 404, "file_not_found")
    cancel = Mock(wraps=queue.cancel)
    monkeypatch.setattr(queue, "cancel", cancel)
    response = await client.post(res.headers["location"] + "/cancel")
    assert response.status_code == 200
    cancel.assert_called_once_with(claim.id)


async def test_batch_stream_rechecks_authorization_before_returning_output(
    storage, gateway, monkeypatch
):
    client, _ = gateway
    batch = await client.post(PATH, json={"requests": [item("private", "a/m")]})
    claim = await job_store.claim(storage)
    assert (
        await job_store.finish(
            storage, claim, status="succeeded", response=reply(claim), ttl=300
        )
        == "succeeded"
    )
    groups = batch_store.groups

    async def revoke(*args, **kwargs):
        rows = await groups(*args, **kwargs)
        async with db.AsyncSession(storage) as session, session.begin():
            owner = await session.get(db.Workspace, "local")
            owner.revision += 1
        return rows

    monkeypatch.setattr(batch_store, "groups", revoke)
    response = await client.get(FILES + "/file-out-" + batch.json()["id"] + "/content")
    assert response.status_code == 200
    assert response.content == b""


async def create_upload(client, size=META["bytes"]):
    made = await client.post(UPLOADS, json={**META, "bytes": size})
    assert made.status_code == 200, made.text
    return UPLOADS + "/" + made.json()["id"]


async def test_upload_count_limit_is_released_by_cancellation(gateway):
    client, _ = gateway
    paths = [await create_upload(client) for _ in range(20)]
    denied(await client.post(UPLOADS, json=META), 429, "upload_limit")
    revoked = await client.post(paths[0] + "/cancel")
    assert revoked.json()["status"] == "cancelled"
    assert await create_upload(client) not in paths


async def test_bad_parts_and_invalid_jsonl_cannot_be_published(gateway, monkeypatch):
    client, _ = gateway
    denied(await client.post(UPLOADS + "/bad/cancel"), 404, "upload_not_found")
    path = await create_upload(client, size=3)
    parts = path + "/parts"
    res = await client.post(
        parts, content=b"bad", headers={"content-type": "multipart/form-data"}
    )
    denied(res, 400, "invalid_upload")
    res = await client.post(parts, files={"data": ("part", b"bad")})
    assert res.status_code == 200
    finish = await client.post(
        path + "/complete", json={"part_ids": [res.json()["id"]]}
    )
    denied(finish, 400, "invalid_batch_file")
    assert (await client.get(FILES)).json()["data"] == []
    monkeypatch.setattr(batch_uploads, "WIRE_LIMIT", 1)
    denied(
        await client.post(parts, files={"data": ("part", b"x")}),
        413,
        "request_too_large",
    )


@pytest.mark.parametrize(
    "damage",
    ["upload", "part", "structure", "parts", "part_size", "upload_size", "identifier"],
)
async def test_corrupt_upload_cannot_create_a_file_or_expose_contents(
    storage, gateway, damage
):
    client, _ = gateway
    path = await create_upload(client)
    part = await client.post(path + "/parts", files={"data": ("part", RAW)})
    part_id = part.json()["id"]
    upload_id = path.rsplit("/", 1)[-1]
    async with db.AsyncSession(storage) as session, session.begin():
        key = part_id if damage == "part" else upload_id
        row = await session.get(db.StoredResponse, key)
        if damage in {"upload", "part"}:
            row.payload = b"unreadable"
        else:
            view, parts = json.loads(response_store.decrypt(row))
            payload = {
                "structure": ["private"],
                "parts": [view, ["private"]],
                "part_size": [view, {part_id: False}],
                "upload_size": [{**view, "bytes": None}, parts],
                "identifier": [{**view, "id": "private"}, parts],
            }
            row.payload = response_store.encrypt(row, payload[damage])
    response = await client.post(path + "/complete", json={"part_ids": [part_id]})
    denied(response, 503, "upload_unavailable")
    assert "private" not in response.text
    assert (await client.get(FILES)).json()["data"] == []
